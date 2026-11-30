"""Sharing the tracker with a second PC on the company network.

One PC (the host) holds the database and serves the app. The other PC opens it in a browser and signs
in with a name and a shared passcode. This module holds the parts that do not touch the database:

* passcode hashing and the signed sign-in cookie,
* who is asking, for the request being handled (the host PC itself, or a signed-in person elsewhere),
* a short in-memory feed of recent changes, so every open window notices what the other person did.

Traffic is plain HTTP inside the company network: the passcode keeps other people out of the data,
it does not encrypt it.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import threading
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from . import config

LOOPBACK = frozenset({"127.0.0.1", "::1"})
COOKIE = "fot_session"
SESSION_DAYS = 30
PASSCODE_MIN = 6
PBKDF2_ROUNDS = 200_000
NAME_MAX = 40


def compute_app_version() -> str:
    """Short fingerprint of backend + frontend code so open browsers know when an update was deployed."""
    explicit = os.environ.get("FOT_APP_VERSION", "").strip()
    if explicit:
        return explicit[:40]
    root = Path(__file__).resolve().parent.parent
    h = hashlib.sha256()
    candidates: list[Path] = []
    app_dir = root / "app"
    static_dir = root / "static"
    if app_dir.is_dir():
        candidates.extend(app_dir.rglob("*.py"))
    if static_dir.is_dir():
        for ext in ("*.html", "*.js", "*.css", "*.webmanifest"):
            candidates.extend(static_dir.rglob(ext))
    for p in sorted(candidates, key=lambda x: x.relative_to(root).as_posix()):
        try:
            h.update(p.relative_to(root).as_posix().encode("utf-8"))
            h.update(p.read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:12]


APP_VERSION = compute_app_version()


# --------------------------------------------------------------------------- passcode and sign-in cookie

def hash_passcode(passcode: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", passcode.strip().encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_passcode(passcode: str, stored: str) -> bool:
    try:
        scheme, rounds, salt, digest = stored.split("$")
        if scheme != "pbkdf2":
            return False
        candidate = hashlib.pbkdf2_hmac("sha256", passcode.strip().encode("utf-8"), bytes.fromhex(salt), int(rounds))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(candidate.hex(), digest)


def _sign(body: str, settings: dict, *, admin: bool = False) -> str:
    # The passcode hash is part of the key, so changing a passcode signs out cookies issued with it.
    pw_hash = (
        settings.get("admin_passcode_hash") or settings.get("host_passcode_hash", "")
        if admin
        else settings.get("host_passcode_hash", "")
    )
    key = f"{settings.get('host_secret', '')}|{pw_hash}".encode("utf-8")
    return hmac.new(key, body.encode("ascii"), hashlib.sha256).hexdigest()


def make_token(name: str, settings: dict, now: float | None = None, *, admin: bool = False) -> str:
    expires = int((now if now is not None else time.time()) + SESSION_DAYS * 86400)
    payload: dict[str, object] = {"n": name, "x": expires}
    if admin:
        payload["a"] = 1
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{body}.{_sign(body, settings, admin=admin)}"


def read_session_token(token: str | None, settings: dict, now: float | None = None) -> tuple[str, bool] | None:
    """(name, token_admin) for a valid cookie, or None if missing, altered, expired or invalidated."""
    if not token or not settings.get("host_secret"):
        return None
    body, _, signature = token.partition(".")
    if not signature:
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        name, expires = str(data["n"]), int(data["x"])
        admin = bool(data.get("a"))
    except (ValueError, KeyError, TypeError):
        return None
    required_hash = (
        settings.get("admin_passcode_hash") or settings.get("host_passcode_hash")
        if admin
        else settings.get("host_passcode_hash")
    )
    if not required_hash:
        return None
    if not hmac.compare_digest(_sign(body, settings, admin=admin), signature):
        return None
    if expires < (now if now is not None else time.time()) or not name:
        return None
    return name, admin


def read_token(token: str | None, settings: dict, now: float | None = None) -> str | None:
    """The signed-in person's name, or None if the cookie is missing, altered, expired or outdated."""
    parsed = read_session_token(token, settings, now=now)
    return parsed[0] if parsed else None


def bootstrap_server_auth() -> dict:
    """Seed server passcodes from FOT_PASSCODE / FOT_ADMIN_PASSCODE env vars when not yet set (or when reset is requested)."""
    settings = config.load_settings()
    force_reset = os.environ.get("FOT_RESET_PASSCODE", "").strip().lower() in ("1", "true", "yes", "on")
    env_pass = os.environ.get("FOT_PASSCODE", "").strip()
    env_admin = os.environ.get("FOT_ADMIN_PASSCODE", "").strip()
    updates: dict[str, object] = {}

    if env_pass and (not settings.get("host_passcode_hash") or force_reset):
        if len(env_pass) < PASSCODE_MIN:
            raise ValueError(f"FOT_PASSCODE must be at least {PASSCODE_MIN} characters")
        updates["host_passcode_hash"] = hash_passcode(env_pass)

    if env_admin and (not settings.get("admin_passcode_hash") or force_reset):
        if len(env_admin) < PASSCODE_MIN:
            raise ValueError(f"FOT_ADMIN_PASSCODE must be at least {PASSCODE_MIN} characters")
        updates["admin_passcode_hash"] = hash_passcode(env_admin)

    has_any_hash = bool(
        updates.get("host_passcode_hash")
        or updates.get("admin_passcode_hash")
        or settings.get("host_passcode_hash")
        or settings.get("admin_passcode_hash")
    )
    if has_any_hash and not settings.get("host_secret"):
        updates["host_secret"] = secrets.token_hex(32)

    if updates:
        return config.save_settings(updates)
    return settings


class SignInGuard:
    """Slows down passcode guessing: a few wrong tries from one PC and it has to wait."""

    def __init__(self, tries: int = 6, window_s: float = 300.0):
        self.tries, self.window_s = tries, window_s
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def locked(self, peer: str) -> bool:
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._failures.get(peer, []) if now - t < self.window_s]
            self._failures[peer] = recent
            return len(recent) >= self.tries

    def failed(self, peer: str) -> None:
        with self._lock:
            self._failures.setdefault(peer, []).append(time.monotonic())

    def passed(self, peer: str) -> None:
        with self._lock:
            self._failures.pop(peer, None)


# --------------------------------------------------------------------------- who is asking

@dataclass
class Caller:
    is_host: bool = True            # the request comes from the PC that runs the tracker
    is_admin: bool = True           # allowed to manage settings, tanks, lists, and backup restore
    name: str | None = None         # the host's own name, or the name the other person signed in with
    client: str = ""                # one id per open window, so a window can skip its own changes
    touched: set[int] = field(default_factory=set)  # movements this request changed


_caller: ContextVar[Caller | None] = ContextVar("fot_caller", default=None)


def enter(who: Caller):
    return _caller.set(who)


def leave(token) -> None:
    _caller.reset(token)


def caller() -> Caller:
    return _caller.get() or Caller()


# --------------------------------------------------------------------------- what changed, and who is here

class ChangeFeed:
    """Recent changes, held in memory. A restart starts a new feed, which every window treats as
    'reload everything'."""

    def __init__(self, keep: int = 300, present_s: float = 15.0):
        self.boot = secrets.token_hex(6)
        self.version = APP_VERSION
        self.rev = 0
        self.present_s = present_s
        self._items: deque[dict] = deque(maxlen=keep)
        self._seen: dict[str, tuple[str | None, bool, float]] = {}
        self._lock = threading.Lock()

    def add(self, who: Caller, kind: str, movement_ids=()) -> int:
        with self._lock:
            self.rev += 1
            self._items.append({
                "rev": self.rev, "kind": kind, "by": who.name, "client": who.client,
                "movements": sorted(movement_ids), "at": config.now_local().isoformat(timespec="seconds"),
            })
            return self.rev

    def seen(self, who: Caller) -> None:
        if who.client:
            with self._lock:
                self._seen[who.client] = (who.name, who.is_host, time.monotonic())

    def others(self, who: Caller) -> list[dict]:
        """Other people with the tracker open right now (a second window of your own does not count)."""
        now = time.monotonic()
        with self._lock:
            for client in [c for c, (_, _, at) in self._seen.items() if now - at > 120]:
                del self._seen[client]
            people = {(name or ("Host PC" if is_host else "Someone"), is_host)
                      for client, (name, is_host, at) in self._seen.items()
                      if client != who.client and now - at <= self.present_s
                      and (name, is_host) != (who.name, who.is_host)}
        return [{"name": name, "is_host": is_host} for name, is_host in sorted(people)]

    def poll(self, since: int, boot: str, who: Caller) -> dict:
        self.seen(who)
        with self._lock:
            items = list(self._items)
            rev = self.rev
        oldest = items[0]["rev"] if items else rev + 1
        # A window that was away too long (or talking to a previous run) cannot be told what it missed.
        reset = bool(boot) and (boot != self.boot or since > rev or (0 <= since < oldest - 1))
        changes = [] if since < 0 or reset else [c for c in items if c["rev"] > since]
        return {
            "boot": self.boot,
            "version": self.version,
            "rev": rev,
            "reset": reset,
            "changes": changes,
            "others": self.others(who),
        }


# --------------------------------------------------------------------------- where the other PC finds it

def host_name() -> str:
    return socket.gethostname()


def addresses(port: int) -> dict:
    name = host_name()
    try:
        ips = sorted({ip for ip in socket.gethostbyname_ex(name)[2] if not ip.startswith(("127.", "169.254."))})
    except OSError:
        ips = []
    return {"by_name": f"http://{name}:{port}/", "by_ip": [f"http://{ip}:{port}/" for ip in ips]}


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True
