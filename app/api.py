"""HTTP API + static frontend."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import tempfile
import time
from collections import defaultdict
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import (
    blending, bostco, bostco_dock_log, bostco_topology, coa, config, db, domain,
    export_xlsx, import_review as ir, intake, lists, mailread, platts_specs, pooling, sharing, vault,
)
from .backup import BackupEngine
from .blend_math import SEDIMENT_LABELS, VISC_TEMP_KEYS, synthetic_sediment
from .constants import (
    API_MAX, API_MIN, BLEND_MODES, BLEND_SOURCE_KINDS, BLEND_STATUSES, BLEND_UNITS, BOSTCO_CORRIDOR_IDS,
    DELAY_CATEGORIES, DELAY_CATEGORY_LABELS, INCOTERM_INFO, SIDES, STAGES, UNIT_TYPES, UNITS,
    api_from_sg, bbl_per_mt, default_bbl_per_unit, default_nominal_shell, default_unit_type,
    inspector_list, linkage_list, location_list, parse_term, primary_location, t4_list,
)

log = logging.getLogger("tracker.api")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
NO_DIRTY_PREFIXES = ("/api/backup", "/api/export", "/api/heartbeat", "/api/settings",
                     "/api/documents/auto-match", "/api/session", "/api/host/", "/api/charybdis/calc/")
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")

engine = BackupEngine(exporter=lambda: export_xlsx.write_snapshot())
feed = sharing.ChangeFeed()
sign_in_guard = sharing.SignInGuard()


def today() -> date:
    override = os.environ.get("FOT_TODAY")
    return date.fromisoformat(override) if override else config.today_local()


def server_mode() -> bool:
    return config.is_server_mode()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if server_mode():
        sharing.bootstrap_server_auth()
    settings = config.load_settings()
    db.set_active_path(settings["db_path"])
    with db.session() as conn:
        db.init_db(conn)
        with conn:
            bostco_dock_log.ensure_dock_log_table(conn)
    app.state.last_heartbeat = time.monotonic()
    app.state.live_windows = {}
    if not os.environ.get("FOT_NO_AUTO_BACKUP"):
        engine.start()
    yield
    engine.shutdown()


# No interactive API pages: once the tracker is shared they would be open to anyone on the network.
app = FastAPI(title="Scylla", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# The launcher sets these for a real run; on their own they describe a tracker only this PC can reach.
app.state.hosting = False
app.state.port = None
app.state.share_error = None
app.state.stop_requested = False


def on_network() -> bool:
    """True when reachable from other PCs (either server mode or desktop sharing enabled at start-up)."""
    return server_mode() or bool(getattr(app.state, "hosting", False))


def _desktop_only(path: str) -> bool:
    """Actions that open local OS programs, Explorer, or the Windows clipboard on a desktop PC."""
    return (path.startswith("/api/host/")
            or path == "/api/export/open"
            or path.endswith(("/open", "/reveal", "/copy")))


def _admin_only(path: str) -> bool:
    """Settings, backup snapshots/restore, tank limits/grades, and custom dropdown lists."""
    return (path == "/api/settings"
            or path.startswith(("/api/backup/restore", "/api/backup/snapshots", "/api/tanks/", "/api/lists/")))


def _host_only(path: str) -> bool:
    """Things that act on the host PC itself: its settings, its backups, opening/copying files on its screen."""
    return _desktop_only(path) or _admin_only(path)


def _is_https(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    fwd = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return fwd == "https"


def _resolve_server_admin(settings: dict, name: str | None, token_admin: bool) -> bool:
    if not name:
        return False
    if settings.get("admin_passcode_hash"):
        return bool(token_admin)
    env_admins = config.admin_names_from_env()
    if env_admins:
        return " ".join(name.split()).lower() in env_admins
    return True


def _change_kind(method: str, path: str) -> str:
    if path == "/api/movements" or path.endswith("/duplicate"):
        return "create"
    if method == "DELETE" and path.startswith("/api/movements/"):
        return "delete"
    if path.startswith(("/api/tanks/", "/api/lists/")):
        return "tanks"  # other windows reload the tanks and the drop-down lists as well as the schedule
    if path.startswith("/api/blends"):
        return "blend"
    return "update"


def _refuse(status: int, detail: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail, **extra})


@app.middleware("http")
async def gatekeeper(request: Request, call_next):
    """Works out who is asking, keeps other PCs out until they have signed in, and records what changed."""
    path = request.url.path
    is_api = path.startswith("/api/")
    peer = request.client.host if request.client else ""
    in_server_mode = server_mode()
    is_desktop_host = (not in_server_mode) and (not on_network() or peer in sharing.LOOPBACK)
    who = sharing.Caller(
        is_host=is_desktop_host,
        is_admin=is_desktop_host,
        client=request.headers.get("x-fot-client", "")[:40],
    )
    if is_api:
        if in_server_mode:
            # Allow container / load-balancer health probes without a cookie while hiding internal paths.
            if path == "/api/health" and request.method == "GET":
                pass
            else:
                settings = config.load_settings()
                configured = bool(settings["host_passcode_hash"] or settings.get("admin_passcode_hash"))
                if not configured:
                    if path != "/api/session":
                        return _refuse(503, "Server passcode is not configured yet. Set FOT_PASSCODE on the server and restart.")
                else:
                    parsed = sharing.read_session_token(request.cookies.get(sharing.COOKIE), settings)
                    if parsed:
                        who.name, token_admin = parsed
                        who.is_admin = _resolve_server_admin(settings, who.name, token_admin)
                    if path != "/api/session":
                        if who.name is None:
                            return _refuse(401, "Sign in with the Scylla passcode", sign_in=True)
                        if _desktop_only(path):
                            return _refuse(403, "This desktop-only action is disabled on the server; use browser open or download instead")
                        if _admin_only(path) and not who.is_admin:
                            return _refuse(403, "Admin access is required for settings, tanks, lists, and backup restore")
        else:
            settings = config.load_settings()
            if who.is_host:
                who.name = settings["host_user_name"] or None
            elif not settings["host_enabled"]:
                if path != "/api/session":
                    return _refuse(403, "Sharing is switched off on the host PC")
            else:
                who.name = sharing.read_token(request.cookies.get(sharing.COOKIE), settings)
                if path != "/api/session":
                    if who.name is None:
                        return _refuse(401, "Sign in with the Scylla passcode", sign_in=True)
                    if _host_only(path):
                        return _refuse(403, "That can only be done on the host PC")
        # A web page somewhere else must not be able to post to the tracker through this browser.
        origin = request.headers.get("origin")
        if request.method in WRITE_METHODS and origin:
            origin_host = urlsplit(origin).netloc.lower()
            allowed_hosts = {(request.headers.get("host") or "").lower()}
            if in_server_mode:
                fwd_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip().lower()
                if fwd_host:
                    allowed_hosts.add(fwd_host)
            if origin_host not in allowed_hosts:
                return _refuse(403, "Request refused: it did not come from the Scylla window")

    token = sharing.enter(who)
    try:
        response = await call_next(request)
    finally:
        sharing.leave(token)

    if is_api and request.method in WRITE_METHODS and response.status_code < 400:
        if not path.startswith(NO_DIRTY_PREFIXES) and not path.endswith(("/open", "/reveal", "/copy")):
            engine.mark_dirty()
            feed.add(who, _change_kind(request.method, path), who.touched)
        elif path == "/api/backup/restore":
            feed.add(who, "restore")
        elif path == "/api/settings":
            feed.add(who, "settings")
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


class EditConflict(Exception):
    """Somebody else changed the same field after this window last loaded it."""

    def __init__(self, info: dict):
        super().__init__(info["label"])
        self.info = info


@app.exception_handler(EditConflict)
async def edit_conflict_handler(request: Request, exc: EditConflict):
    who = exc.info.get("by") or "Someone else"
    return JSONResponse(status_code=409, content={
        "detail": f"{who} changed {exc.info['label']} while you had this open", "conflict": exc.info})


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(sqlite3.IntegrityError)
async def integrity_error_handler(request: Request, exc: sqlite3.IntegrityError):
    return JSONResponse(status_code=409, content={"detail": f"Database constraint: {exc}"})


# --------------------------------------------------------------------------- validation

def _enum(values, nullable=True):
    """One of a fixed list of values, or (given a name) of a list the desk can add to in Settings."""
    return ("enum", values, nullable)


def _enum_list(values, nullable=True):
    """One or more entries of a Settings list, stored together as 'A / B'."""
    return ("enum_list", values, nullable)


FIELDS = {
    "movements": {
        "move_date": ("date", None, False),
        "window_start": ("date", None, True),
        "window_end": ("date", None, True),
        "stage": _enum(STAGES, False),
        "is_potential": ("bool", None, False),
        "movement_type": _enum("movement_types", False),
        "location": _enum_list("locations", False),
        "description": ("text", None, True),
        "transport": ("text", None, True),
        "t4_number": ("t4s", None, True),
        "linkage": ("linkages", None, True),
        "inspector": _enum_list("inspectors"),
        "notes": ("text", None, True),
        "corridor_id": _enum(BOSTCO_CORRIDOR_IDS, True),
        "depends_on_id": ("int", None, True),
        "nominated_at": ("datetime", None, True),
        "terminal_cleared_at": ("datetime", None, True),
        "tendered_at": ("datetime", None, True),
        "berthed_at": ("datetime", None, True),
        "commenced_at": ("datetime", None, True),
        "completed_at": ("datetime", None, True),
        "departed_at": ("datetime", None, True),
        "hose_off_at": ("datetime", None, True),
        "line_cleared_at": ("datetime", None, True),
        "pause_hours": ("float", None, True),
        "pause_reason": ("text", None, True),
        "backload_first": ("bool", None, False),
        "multi_grade": ("bool", None, False),
        "bostco_order_nbr": ("int", None, True),
        "vessel_loa_ft": ("float", None, True),
        "vessel_beam_ft": ("float", None, True),
        "vessel_rate_cap_bph": ("float", None, True),
        "sort_order": ("int", None, False),
    },
    "deal_legs": {
        "side": _enum(SIDES, False),
        "trade_number": ("upper", None, True),
        "counterparty": ("text", None, True),
        "grade": _enum("grades"),
        "incoterm": _enum("incoterms"),
        "contract_qty": ("float", None, True),
        "contract_unit": _enum(UNITS, False),
        "est_bbl_per_unit": ("float", None, True),
        "is_platts_window": ("bool", None, False),
        "platts_spec": _enum(platts_specs.PLATTS_SPEC_CODES),
        "term_stem": ("upper", None, True),
        "term_lifting_no": ("int", None, True),
        "notes": ("text", None, True),
        "api_gravity": ("float", None, True),
        "api_slider": ("bool", None, False),
        "visc_slider": ("bool", None, False),
        "flash_slider": ("bool", None, False),
        "term_month": ("month", None, True),
    },
    "tank_legs": {
        "tank_id": ("text", None, False),
        "planned_bbl": ("float", None, True),
        "bol_bbl": ("float", None, True),
        "actual_bbl": ("float", None, True),
        "measured_sg": ("float", None, True),
        "notes": ("text", None, True),
    },
    "documents": {
        "movement_id": ("int", None, True),
        "doc_type": _enum("doc_types", False),
        "notes": ("text", None, True),
    },
    "delivery_units": {
        "movement_id": ("int", None, False),
        "unit_type": _enum(UNIT_TYPES, False),
        "name": ("text", None, False),
        "volume_bbl": ("float", None, True),
        "sample_date": ("date", None, True),
        "lab": ("text", None, True),
        "document_id": ("int", None, True),
        "notes": ("text", None, True),
        "sort_order": ("int", None, False),
    },
    "movement_delays": {
        "movement_id": ("int", None, True),
        "location": ("upper", None, True),
        "move_label": ("text", None, True),
        "date_window": ("text", None, True),
        "category": _enum(DELAY_CATEGORIES, False),
        "lost_hours": ("float", None, False),
        "started_at": ("datetime", None, True),
        "ended_at": ("datetime", None, True),
        "h2s_ppm": ("float", None, True),
        "bostco_order_text": ("text", None, True),
        "tanks_text": ("text", None, True),
        "corridor_id": _enum(BOSTCO_CORRIDOR_IDS, True),
        "tsa_clause": ("text", None, True),
        "cost_exposure_usd": ("float", None, True),
        "summary": ("text", None, False),
        "planning_rule": ("text", None, True),
    },
}


def clean(table: str, data: dict, required=()) -> dict:
    spec = FIELDS[table]
    out = {}
    for key, value in data.items():
        if key not in spec:
            raise HTTPException(422, f"Unknown field '{key}'")
        kind, values, nullable = spec[key]
        if isinstance(value, str):
            value = value.strip()
            if value == "":
                value = None
        if value is None:
            if not nullable:
                raise HTTPException(422, f"'{key}' is required")
            out[key] = None
            continue
        try:
            if kind == "date":
                value = date.fromisoformat(str(value)[:10]).isoformat()
            elif kind == "datetime":
                value = bostco.norm_dt_iso(str(value))
            elif kind == "month":
                m_str = str(value)
                if len(m_str) != 7 or m_str[4] != "-":
                    raise ValueError
                date.fromisoformat(f"{m_str}-01")
                value = m_str
            elif kind == "float":
                value = float(str(value).replace(",", ""))
            elif kind == "int":
                value = int(value)
            elif kind == "bool":
                value = 1 if value in (True, 1, "1", "true", "True", "yes") else 0
            elif kind == "upper":
                value = str(value).upper()
            elif kind == "t4s":  # as many T4 nomination numbers as the movement needs, kept as "A / B / C"
                value = " / ".join(t4_list(value)) or None
            elif kind == "linkages":  # as many numbers as the movement needs, kept as "A / B / C"
                value = " / ".join(linkage_list(value)) or None
            elif kind == "enum_list":
                items = location_list(value) if values == "locations" else inspector_list(value)
                if not items:
                    if not nullable:
                        raise HTTPException(422, f"'{key}' is required")
                    value = None
                else:
                    for item in items:
                        if not (lists.allowed(values, item) if isinstance(values, str) else item in values):
                            raise ValueError
                    value = " / ".join(items)
            elif kind == "enum":
                value = str(value) if values in (STAGES, DELAY_CATEGORIES) or values in lists.KEEPS_CASE else str(value).upper()
                if not (lists.allowed(values, value) if isinstance(values, str) else value in values):
                    raise ValueError
            else:
                value = str(value)
        except (TypeError, ValueError):
            raise HTTPException(422, f"Invalid value for '{key}': {data[key]!r}") from None
        out[key] = value
    for key in required:
        if out.get(key) is None:
            raise HTTPException(422, f"'{key}' is required")
    return out


def _update(conn, table: str, row_id: int, values: dict) -> None:
    if not values:
        return
    cols = ", ".join(f"{k} = ?" for k in values)
    cur = conn.execute(f"UPDATE {table} SET {cols} WHERE id = ?", (*values.values(), row_id))
    if cur.rowcount == 0:
        raise HTTPException(404, f"{table} {row_id} not found")


def _insert(conn, table: str, values: dict) -> int:
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    return conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values())).lastrowid


def _stamp() -> dict:
    """When, and by whom when the tracker knows (the name set for sharing, or the signed-in operator)."""
    return {"updated_at": config.now_local().isoformat(timespec="seconds"), "updated_by": sharing.caller().name}


def _touch(conn, movement_id: int) -> None:
    stamp = _stamp()
    conn.execute("UPDATE movements SET updated_at = ?, updated_by = ? WHERE id = ?",
                 (stamp["updated_at"], stamp["updated_by"], movement_id))
    sharing.caller().touched.add(movement_id)


@contextmanager
def _writing(conn):
    """One write at a time: the write lock is taken before anything is read, so two people saving at the
    same moment cannot both act on the same 'before' picture (same next move code, same old value)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


FIELD_LABELS = {
    "move_date": "the date", "window_start": "the laycan start", "window_end": "the laycan end", "stage": "the stage",
    "is_potential": "the potential flag", "movement_type": "the type", "location": "the location",
    "description": "the description", "transport": "the transport", "t4_number": "the T4 #", "linkage": "the linkage",
    "inspector": "the inspector", "notes": "the notes", "side": "the side", "trade_number": "the trade #",
    "counterparty": "the counterparty", "grade": "the grade", "incoterm": "the incoterm",
    "contract_qty": "the quantity", "contract_unit": "the unit", "est_bbl_per_unit": "the bbl per unit",
    "is_platts_window": "the Platts window flag", "platts_spec": "the Platts specification",
    "term_stem": "the term contract #",
    "term_lifting_no": "the lifting #", "tank_id": "the tank", "planned_bbl": "the planned volume",
    "bol_bbl": "the BOL volume", "actual_bbl": "the actual volume", "measured_sg": "the SG",
    "api_gravity": "the API gravity", "api_slider": "the API slider box", "visc_slider": "the viscosity slider box",
    "flash_slider": "the flash slider box",
    "term_month": "the quota month", "unit_type": "the carrier type", "name": "the vessel / barge name",
    "volume_bbl": "the parcel volume", "sample_date": "the sample date", "lab": "the lab",
    "document_id": "the linked certificate",
    "corridor_id": "the dock and line", "depends_on_id": "the predecessor movement",
    "nominated_at": "the nomination timestamp", "terminal_cleared_at": "the terminal clearance timestamp",
    "tendered_at": "the arrival / NOR timestamp", "berthed_at": "the berthed timestamp",
    "commenced_at": "the commenced timestamp", "completed_at": "the completed timestamp",
    "departed_at": "the vessel departure timestamp", "hose_off_at": "the hose-off timestamp",
    "line_cleared_at": "the line cleared timestamp", "pause_hours": "the mid-op pause hours",
    "pause_reason": "the pause reason", "backload_first": "the backload flag",
    "multi_grade": "the multi-grade flag", "bostco_order_nbr": "the BOSTCO portal order #",
    "vessel_loa_ft": "the ship's length overall", "vessel_beam_ft": "the ship's beam",
    "vessel_rate_cap_bph": "the vessel or terminal pumping rate cap",
}


def _same(a, b) -> bool:
    def norm(v):
        if isinstance(v, str):
            v = v.strip()
        if v == "":
            return None
        return float(v) if isinstance(v, (int, float)) else v
    a, b = norm(a), norm(b)
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) < 1e-9
    return a == b


def _guard(table: str, row, values: dict, was, movement) -> None:
    """Refuse to overwrite a field that somebody else changed since this window last loaded it.

    `was` is what the window believed each field held before the edit. If the stored value is neither that
    nor the value being saved, the other person got there first and the user is asked which one to keep."""
    if not isinstance(was, dict):
        return
    for name, new in values.items():
        if name not in was or name not in FIELDS[table]:
            continue
        try:
            before = clean(table, {name: was[name]})[name]
        except HTTPException:
            continue
        now = row[name]
        if _same(now, before) or _same(now, new):
            continue
        by = movement["updated_by"]
        raise EditConflict({
            "field": name, "label": FIELD_LABELS.get(name, name), "current": now, "yours": new,
            # The last person to touch the movement; if that is the asker, it was another window of theirs.
            "by": by if by != sharing.caller().name else None, "at": movement["updated_at"],
        })


def _movement_or_404(conn, movement_id: int) -> dict:
    row = conn.execute("SELECT * FROM movements WHERE id = ?", (movement_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"Movement {movement_id} not found")
    return dict(row)


def _check_tank(conn, tank_id):
    if tank_id is not None and not conn.execute("SELECT 1 FROM tanks WHERE id = ?", (tank_id,)).fetchone():
        raise HTTPException(422, f"Unknown tank '{tank_id}'")


# --------------------------------------------------------------------------- meta & board

@app.get("/api/health")
def health():
    return {"ok": True, "db": str(db.active_path())} if sharing.caller().is_host else {"ok": True}


@app.post("/api/heartbeat")
def heartbeat(request: Request, popout: int = 0):
    now = time.monotonic()
    request.app.state.last_heartbeat = now
    cid = request.headers.get("x-fot-client", "")[:40] or request.query_params.get("client", "")[:40]
    if cid:
        wins = getattr(request.app.state, "live_windows", None)
        if wins is None:
            wins = {}
            request.app.state.live_windows = wins
        wins[cid] = {"ts": now, "popout": bool(popout)}
        stale = [
            k for k, v in wins.items()
            if now - (v["ts"] if isinstance(v, dict) else float(v)) > 60
        ]
        for k in stale:
            wins.pop(k, None)
    return {"ok": True}


@app.post("/api/heartbeat/bye")
async def heartbeat_bye(request: Request):
    cid = request.query_params.get("client", "")[:40]
    if not cid:
        try:
            cid = (await request.body()).decode("utf-8", errors="ignore").strip()[:40]
        except Exception:
            cid = ""
    wins = getattr(request.app.state, "live_windows", None)
    if cid and isinstance(wins, dict):
        wins.pop(cid, None)
    return {"ok": True}


# --------------------------------------------------------------------------- sharing with a second PC

def _session(who: sharing.Caller, settings: dict) -> dict:
    in_server_mode = server_mode()
    configured = bool(settings["host_passcode_hash"] or settings.get("admin_passcode_hash"))
    return {
        "sharing": True if in_server_mode else (on_network() and bool(settings["host_enabled"])),
        "server_mode": in_server_mode,
        "setup_required": in_server_mode and not configured,
        "admin_passcode_set": bool(settings.get("admin_passcode_hash")),
        "is_host": who.is_host,
        "is_admin": who.is_admin,
        "signed_in": who.is_host or who.name is not None,
        "name": who.name,
        "host_pc": sharing.host_name(),
        "host_user": None if in_server_mode else (settings["host_user_name"] or None),
        "share_error": getattr(app.state, "share_error", None) if who.is_host else None,
        "version": feed.version,
    }


@app.get("/api/session")
def session_info():
    return _session(sharing.caller(), config.load_settings())


@app.post("/api/session")
def sign_in(request: Request, response: Response, payload: dict = Body(...)):
    who = sharing.caller()
    settings = config.load_settings()
    in_server_mode = server_mode()
    if not in_server_mode and who.is_host:
        return _session(who, settings)
    if in_server_mode:
        if not (settings["host_passcode_hash"] or settings.get("admin_passcode_hash")):
            raise HTTPException(503, "Server passcode is not configured yet. Set FOT_PASSCODE on the server and restart.")
    elif not settings["host_enabled"]:
        raise HTTPException(403, "Sharing is switched off on the host PC")

    peer = request.client.host if request.client else ""
    if sign_in_guard.locked(peer):
        raise HTTPException(429, "Too many wrong passcodes. Wait a few minutes and try again.")
    raw_name = payload.get("name")
    if (raw_name is None or str(raw_name).strip() == "") and who.name:
        name = who.name
    else:
        name = " ".join(str(raw_name or "").split())[:sharing.NAME_MAX]
    if not name:
        raise HTTPException(422, "Enter your name")

    raw_pass = str(payload.get("passcode") or "")
    admin_hash = settings.get("admin_passcode_hash") or ""
    team_hash = settings.get("host_passcode_hash") or ""
    matched_admin = bool(in_server_mode and admin_hash and sharing.verify_passcode(raw_pass, admin_hash))
    matched_team = bool(team_hash and sharing.verify_passcode(raw_pass, team_hash))
    if not matched_admin and not matched_team:
        sign_in_guard.failed(peer)
        log.warning("Wrong tracker passcode from %s", peer)
        raise HTTPException(401, "Wrong passcode")

    sign_in_guard.passed(peer)
    log.info("%s signed in from %s%s", name, peer, " (admin)" if matched_admin else "")
    response.set_cookie(
        sharing.COOKIE,
        sharing.make_token(name, settings, admin=matched_admin),
        max_age=sharing.SESSION_DAYS * 86400,
        httponly=True,
        secure=_is_https(request),
        samesite="strict",
        path="/",
    )
    who.name = name
    who.is_admin = _resolve_server_admin(settings, name, matched_admin) if in_server_mode else False
    return _session(who, settings)


@app.delete("/api/session")
def sign_out(response: Response):
    response.delete_cookie(sharing.COOKIE, path="/")
    return {"signed_in": False}


@app.get("/api/changes")
def changes(since: int = -1, boot: str = ""):
    """What other windows changed since `since`, and who else has the tracker open. Polled every few seconds."""
    return feed.poll(since, boot, sharing.caller())


@app.post("/api/host/stop")
def host_stop(request: Request):
    """Quit the tracker on the host PC (while sharing, closing the window alone leaves it running)."""
    request.app.state.stop_requested = True
    return {"stopping": True}


@app.get("/api/meta")
def meta():
    with db.session() as conn:
        tanks = [
            {**dict(r), "critical_heel": domain.tank_critical_heel(dict(r))}
            for r in conn.execute("SELECT * FROM tanks ORDER BY sort_order")
        ]
        added = lists.added(conn)
    # Each list is its built-in entries followed by what the desk added in Settings.
    merged = {name: list(spec[1]) + added[name] for name, spec in lists.LISTS.items()}
    return {
        "today": today().isoformat(),
        "stages": STAGES, "sides": SIDES, "units": UNITS, "unit_types": UNIT_TYPES,
        **merged, "added": added, "tanks": tanks,
        "incoterm_info": INCOTERM_INFO,
        "platts_specs": platts_specs.PLATTS_PROFILE_META,
        "blend_profiles": blending.BLEND_PROFILE_META,
        "blend_custom_catalog": blending.CUSTOM_RULE_CATALOG,
        "bostco_corridors": bostco.CORRIDOR_CATALOG,
        "delay_categories": [[k, DELAY_CATEGORY_LABELS[k]] for k in DELAY_CATEGORIES],
        "default_bbl_per_unit": {
            u: {g: default_bbl_per_unit(u, g) for g in merged["grades"]} for u in UNITS
        },
    }


@app.post("/api/lists/{name}")
def add_list_entry(name: str, payload: dict = Body(...)):
    """Add an entry to a drop-down list (a location, an inspection company, ...). Done from Settings on the host PC."""
    try:
        with db.session() as conn:
            with _writing(conn):
                value = lists.add(conn, name, payload.get("value"))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"list": name, "value": value}


@app.post("/api/lists/{name}/remove")
def remove_list_entry(name: str, payload: dict = Body(...)):
    """Take an added entry off a list. Refused while a movement, deal leg or document still uses it."""
    try:
        with db.session() as conn:
            with _writing(conn):
                lists.remove(conn, name, payload.get("value"))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"list": name, "removed": payload.get("value")}


TANK_GRADES = ("LSFO", "HSFO")
TANK_NUMBERS = {  # field: (label, may be left blank)
    "gross_safe_fill": ("gross safe fill", False), "net_safe_fill": ("net safe fill", False),
    "min_circ": ("min circulation", False), "critical_heel": ("critical heel", True),
    "rate_in": ("rate in", True), "rate_out": ("rate out", True),
    "rate_strip": ("strip rate", True),
    "nominal_shell_bbl": ("nominal shell capacity", True),
    "mwc_usd": ("monthly MWC", True),
}


@app.put("/api/tanks/{tank_id}")
def update_tank(tank_id: str, payload: dict = Body(...)):
    """Change what a tank holds (LSFO / HSFO) or its limits and rates. Done from Settings on the host PC."""
    values = {}
    if "grade" in payload:
        if payload["grade"] not in TANK_GRADES:
            raise HTTPException(422, f"A tank holds {' or '.join(TANK_GRADES)}")
        values["grade"] = payload["grade"]
    for name, (label, blank_ok) in TANK_NUMBERS.items():
        if name not in payload:
            continue
        raw = payload[name]
        if raw in (None, ""):
            if not blank_ok:
                raise HTTPException(422, f"Tank {tank_id}: enter the {label}")
            values[name] = None
            continue
        try:
            number = float(raw)
        except (TypeError, ValueError):
            raise HTTPException(422, f"Tank {tank_id}: the {label} is not a number") from None
        if isinstance(raw, bool) or number != number or number < 0 or (number == 0 and name not in ("min_circ", "critical_heel", "mwc_usd")):
            raise HTTPException(422, f"Tank {tank_id}: the {label} must be more than zero")
        values[name] = number
    if "is_active_lease" in payload:
        values["is_active_lease"] = 1 if payload["is_active_lease"] in (True, 1, "1", "true", "True") else 0
    for txt_col in ("lease_end", "notice_deadline"):
        if txt_col in payload:
            v = str(payload[txt_col]).strip() if payload[txt_col] is not None else ""
            values[txt_col] = v or None
    if "notice_days" in payload:
        if payload["notice_days"] in (None, ""):
            values["notice_days"] = None
        else:
            try:
                values["notice_days"] = max(0, int(payload["notice_days"]))
            except (TypeError, ValueError):
                raise HTTPException(422, f"Tank {tank_id}: notice days must be an integer") from None
    unknown = set(payload) - set(values)
    if unknown:
        raise HTTPException(422, f"Unknown tank field: {', '.join(sorted(unknown))}")
    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM tanks WHERE id = ?", (tank_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Tank {tank_id} not found")
            merged = {**dict(row), **values}
            if merged["net_safe_fill"] > merged["gross_safe_fill"]:
                raise HTTPException(422, f"Tank {tank_id}: net safe fill cannot be more than gross safe fill")
            if merged["min_circ"] >= merged["gross_safe_fill"]:
                raise HTTPException(422, f"Tank {tank_id}: min circulation must be below gross safe fill")
            if merged.get("critical_heel") is not None:
                if "critical_heel" in payload:
                    if merged["critical_heel"] >= merged["gross_safe_fill"]:
                        raise HTTPException(422, f"Tank {tank_id}: critical heel must be below gross safe fill")
                    if merged["critical_heel"] > merged["min_circ"]:
                        raise HTTPException(422, f"Tank {tank_id}: critical heel cannot exceed min circulation")
                elif merged["critical_heel"] > merged["min_circ"]:
                    values["critical_heel"] = merged["min_circ"]
            if values:
                _update(conn, "tanks", tank_id, values)
        updated_row = dict(conn.execute("SELECT * FROM tanks WHERE id = ?", (tank_id,)).fetchone())
        return {**updated_row, "critical_heel": domain.tank_critical_heel(updated_row)}


@app.get("/api/board")
def board():
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
        try:
            pot_blends_count = conn.execute(
                "SELECT COUNT(*) FROM blends WHERE status IN ('potential', 'template')"
            ).fetchone()[0]
        except sqlite3.OperationalError:
            pot_blends_count = 0
    warnings, proj = domain.analyze(ds, t, config.load_settings())
    # End-of-day tank balances for every day shown on the board (the Excel T:Y running balance).
    eod = {}
    for iso in sorted({m["move_date"] for m in ds.movements.values()} | {t.isoformat()}):
        day = domain.parse_date(iso)
        if day < proj.start:
            continue
        eod[iso] = {
            tid: {"bbl": proj.balance(day, tid),
                  "state": domain.limit_state(ds.tank_by_id[tid], proj.balance(day, tid))}
            for tid in proj.tank_ids
        }
    cur_terms = domain.term_summary(ds, t.isoformat()[:7], include_archived=False)
    counterparties = sorted({
        *(r["counterparty"].strip() for r in ds.terms.values() if r.get("counterparty") and r["counterparty"].strip()),
        *(d["counterparty"].strip() for dl in ds.deals.values() for d in dl if d.get("counterparty") and d["counterparty"].strip()),
    }, key=str.lower)
    unit_names = sorted({
        *(u["name"].strip() for ul in ds.units.values() for u in ul if u.get("name") and u["name"].strip()),
        *(
            n
            for m in ds.movements.values()
            if m["movement_type"] in ("VESSEL", "BARGE", "RAIL", "TRUCK") and m.get("transport")
            for n in coa.split_transport_names(m["transport"])
        ),
    }, key=str.lower)
    terminal_alerts_count = 0
    for m in ds.movements.values():
        if m.get("stage") in ("Gauged", "Actualized"):
            continue
        mday = domain.parse_date(m["move_date"])
        if mday < t - timedelta(days=3):
            continue
        bc = getattr(ds, "bostco_checks", {}).get(m["id"], {})
        terminal_alerts_count += len(bc.get("lockouts", [])) + sum(
            1 for x in bc.get("tsa", []) if x.get("severity") != "ok"
        )
    months_set = (
        {m["move_date"][:7] for m in ds.movements.values()}
        | {t.isoformat()[:7]}
        | {g["gauge_date"][:7] for g in ds.gauges}
        | set(ds.month_ends.keys())
        | set(ds.month_end_docs.keys())
    )
    month_ends = {ym: domain.month_end_summary(ds, proj, ym) for ym in sorted(months_set)}
    return {
        "today": t.isoformat(),
        "movements": [domain.movement_summary(ds, m, warnings.get(m["id"], [])) for m in ds.movements.values()],
        "tanks": domain.tank_strip(ds, proj, t),
        "eod": eod,
        "month_ends": month_ends,
        "unassigned_docs": len(ds.unassigned_docs),
        "potential_blends_count": pot_blends_count,
        "terminal_alerts_count": terminal_alerts_count,
        "counterparties": counterparties,
        "unit_names": unit_names,
        "term_stems": sorted({
            *(s for s, row in ds.terms.items() if not row.get("archived")),
            *(d["term_stem"] for dl in ds.deals.values() for d in dl if d.get("term_stem")),
        }),
        "term_choices": [
            {
                "term_stem": tc["term_stem"],
                "has_deal_stem": tc["has_deal_stem"],
                "display_stem": tc["display_stem"],
                "title": tc["title"],
                "side": tc["side"],
                "counterparty": tc["counterparty"],
                "grade": tc["grade"],
                "incoterm": tc["incoterm"],
                "monthly_qty": tc["monthly_qty"],
                "monthly_unit": tc["monthly_unit"],
                "period_status": tc["period_status"],
                "start_month": tc["start_month"],
                "end_month": tc["end_month"],
                "next_lifting_no": tc["next_lifting_no"],
                "next_trade_number": tc["next_trade_number"],
            }
            for tc in cur_terms
        ],
    }


def _coa_api(conn, tank_ids) -> list[dict]:
    """The API gravity on each tank's latest certificate, offered when a metric-ton leg is given its API.
    A certificate that gives a specific gravity but no API has it worked out from that."""
    def number(value):
        try:
            return float(str(value).lstrip("<>").replace(",", ""))
        except ValueError:
            return None

    out = []
    for tank_id in tank_ids:
        row = conn.execute("SELECT sample_date, specs FROM coas WHERE tank_id = ? "
                           "ORDER BY sample_date DESC, id DESC LIMIT 1", (tank_id,)).fetchone()
        if not row:
            continue
        specs = {s.get("key"): s.get("value") for s in json.loads(row["specs"] or "[]")}
        api, source = number(specs.get("api")), "API"
        if api is None:
            sg = number(specs.get("sg"))
            if sg and 0.6 < sg < 1.3:
                api, source = api_from_sg(sg), "SG"
        if api is not None and API_MIN <= api <= API_MAX:
            out.append({"tank_id": tank_id, "api": round(api, 1), "sample_date": row["sample_date"], "from": source})
    return out


def _unit_detail_view(u: dict, docs_by_id: dict[int, dict]) -> dict:
    specs = json.loads(u.get("specs") or "[]") if isinstance(u.get("specs"), str) else list(u.get("specs") or [])
    api_val, sg_val, api_src = coa.api_and_sg(specs)
    mb = coa.metals_breakdown(specs)
    by_key = {s.get("key"): s.get("value") for s in specs if isinstance(s, dict)}
    visc_val = None
    visc_key = None
    for vk in ("visc50", "visc100", "visc40", "visc"):
        num = coa.spec_number(by_key.get(vk))
        if num is not None:
            visc_val = num
            visc_key = vk
            break
    doc = docs_by_id.get(u.get("document_id")) if u.get("document_id") else None
    return {
        **u,
        "specs": specs,
        "filename": doc["filename"] if doc else None,
        "doc_type": doc["doc_type"] if doc else None,
        "api": round(api_val, 2) if api_val is not None else None,
        "sg": round(sg_val, 4) if sg_val is not None else None,
        "api_source": api_src,
        "visc": visc_val,
        "visc_key": visc_key,
        "alsi_effective": mb["alsi_effective"],
        "metals_total": mb["metals_total"],
    }


def movement_detail(conn, movement_id: int) -> dict:
    _movement_or_404(conn, movement_id)
    t = today()
    ds = domain.load(conn)
    settings = config.load_settings()
    warnings, proj = domain.analyze(ds, t, settings)
    m = ds.movements[movement_id]
    out = domain.movement_summary(ds, m, warnings.get(movement_id, []))
    out["documents"] = ds.docs.get(movement_id, [])
    docs_by_id = {
        d["id"]: d
        for d in [*(x for dl in ds.docs.values() for x in dl), *ds.unassigned_docs]
    }
    from . import quality_evidence
    units = [{**_unit_detail_view(u, docs_by_id), "predicted": quality_evidence.predicted(u)}
             for u in ds.units.get(movement_id, [])]
    measured = [u for u in units if not u["predicted"]]
    out["delivery_units"] = units
    out["unit_composite"] = coa.composite_summary(measured) if len(measured) >= 2 else None

    unit_offers = []
    for u in measured:
        if u["api"] is not None and API_MIN <= u["api"] <= API_MAX:
            unit_offers.append({
                "unit_id": u["id"],
                "unit_type": u["unit_type"],
                "name": u["name"],
                "label": u["name"],
                "api": round(u["api"], 1),
                "sample_date": u.get("sample_date") or m["move_date"],
                "from": u["api_source"] or "API",
            })
    if len(unit_offers) >= 2 and out["unit_composite"] and out["unit_composite"].get("api") is not None:
        comp_api = out["unit_composite"]["api"]
        if API_MIN <= comp_api <= API_MAX:
            unit_offers.append({
                "unit_id": None,
                "unit_type": "COMPOSITE",
                "name": "Composite",
                "label": f"Composite ({len(unit_offers)})",
                "api": round(comp_api, 1),
                "sample_date": m["move_date"],
                "from": "weighted SG",
            })
    out["unit_coa_api"] = unit_offers

    existing_unit_names = {u["name"].strip().upper() for u in units if u.get("name")}
    out["transport_unit_candidates"] = [
        n for n in coa.split_transport_names(m.get("transport"))
        if n.upper() not in existing_unit_names
    ]

    out["checklist"] = domain.stage_checklist(ds, m)
    out["stage_gaps"] = domain.stage_gaps(ds, m)
    tasks = domain.todo(ds, t, warnings, domain.parse_date(settings.get("paperwork_since")) or date.min,
                        movement_id=movement_id)
    out["next_action"] = domain.next_action(tasks)
    out["open_actions"] = [x for x in tasks if domain.unresolved_action(x)]
    out["reminders"] = domain.incoterm_reminders(ds, m)
    out["position"] = domain.deal_position(ds, movement_id)
    out["provisional"] = domain.suggest_provisional_leg(ds, m, proj)
    out["platts_check"] = ds.platts_checks.get(movement_id)
    out["bostco_check"] = ds.bostco_checks.get(movement_id)
    out["delays"] = ds.delays_by_move.get(movement_id, [])
    try:
        out["portal_events"] = [
            dict(r) for r in conn.execute(
                "SELECT * FROM bostco_line_events WHERE movement_id = ? ORDER BY event_iso, id",
                (movement_id,),
            )
        ]
    except sqlite3.OperationalError:
        out["portal_events"] = []
    out["coa_api"] = _coa_api(conn, list(dict.fromkeys(leg["tank_id"] for leg in ds.legs.get(movement_id, []))))
    day = domain.parse_date(m["move_date"])
    out["tank_context"] = {}
    for leg in ds.legs.get(movement_id, []):
        tid = leg["tank_id"]
        after = proj.after[(movement_id, tid)]
        ctx = out["tank_context"].setdefault(tid, {
            "before_bbl": after, "after_bbl": after, "eod_bbl": proj.balance(day, tid),
            "grade": ds.tank_by_id[tid]["grade"],
            "state": domain.limit_state(ds.tank_by_id[tid], proj.balance(day, tid)),
            "after_state": domain.limit_state(ds.tank_by_id[tid], after),
        })
        ctx["before_bbl"] -= domain.effective_bbl(leg)
    if m["movement_type"] != "BOOKOUT":
        for tid, ctx in out["tank_context"].items():
            sample = quality_evidence.tank_sample(ds, tid, m["move_date"])
            if sample:
                ctx["shore_coa"] = {k: sample.get(k) for k in ("id", "document_id", "sample_date", "lab")}
                doc = conn.execute("SELECT filename FROM documents WHERE id=?", (sample["document_id"],)).fetchone()
                ctx["shore_coa"]["filename"] = doc["filename"] if doc else None
                ctx["shore_coa"]["freshness"] = platts_specs._tank_receipts_between(
                    ds, tid, sample["sample_date"], m["move_date"], movement_id, t)
        for reminder in out["reminders"]:
            for item in reminder["items"]:
                if item["key"] == "coa":
                    item["evidence"] = quality_evidence.nomination_sources(reminder, out)
    return out


# --------------------------------------------------------------------------- movements

@app.get("/api/movements/{movement_id}")
def get_movement(movement_id: int):
    with db.session() as conn:
        return movement_detail(conn, movement_id)


@app.post("/api/movements")
def create_movement(payload: dict = Body(...)):
    payload = dict(payload)
    payload.setdefault("stage", "Booked")
    payload.setdefault("location", "BOSTCO")
    values = clean("movements", payload, required=("move_date", "movement_type", "location"))
    with db.session() as conn:
        with _writing(conn):
            values["move_code"] = domain.next_move_code(conn, values["move_date"])
            values["updated_by"] = sharing.caller().name
            values.setdefault("sort_order", _end_of_day(conn, values["move_date"]))
            mid = _insert(conn, "movements", values)
            sharing.caller().touched.add(mid)
        return movement_detail(conn, mid)


def _end_of_day(conn, day: str) -> int:
    """The place after the last movement of a day: where a new row, or one moved in from another day, goes."""
    return conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM movements WHERE move_date = ?", (day,)).fetchone()[0]


@app.post("/api/movements/order")
def order_movements(payload: dict = Body(...)):
    """The movements of one day dragged into a new order, to show the order the operations happen in.
    `order` may hold only some of the day's movements (the board can be filtered): those take the places they
    had between them, in the new order, and the day's other movements stay where they are."""
    try:
        day = date.fromisoformat(str(payload.get("date"))[:10]).isoformat()
        order = [int(x) for x in payload.get("order") or []]
    except (TypeError, ValueError):
        raise HTTPException(422, "'date' and 'order', a list of movement ids, are required") from None
    with db.session() as conn:
        with _writing(conn):
            current = [r["id"] for r in conn.execute(
                "SELECT id FROM movements WHERE move_date = ? ORDER BY sort_order, id", (day,))]
            given = set(order)
            if not order or len(given) != len(order) or not given <= set(current):
                raise HTTPException(409, "The movements on this day have changed. Look again, then reorder.")
            moved = iter(order)
            new = [next(moved) if mid in given else mid for mid in current]
            for position, mid in enumerate(new, start=1):
                conn.execute("UPDATE movements SET sort_order = ? WHERE id = ?", (position, mid))
    return {"date": day, "order": new}


@app.put("/api/movements/{movement_id}")
def update_movement(movement_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    was = payload.pop("_was", None)
    values = clean("movements", payload)
    with db.session() as conn:
        with _writing(conn):
            row = _movement_or_404(conn, movement_id)
            if "depends_on_id" in values and values["depends_on_id"] is not None:
                if values["depends_on_id"] == movement_id:
                    raise HTTPException(422, "A movement cannot depend on itself")
                _movement_or_404(conn, values["depends_on_id"])
            _guard("movements", row, values, was, row)
            if values.get("move_date", row["move_date"]) != row["move_date"] and "sort_order" not in values:
                values["sort_order"] = _end_of_day(conn, values["move_date"])  # moved to another day: after that day's rows
            values.update(_stamp())
            _update(conn, "movements", movement_id, values)
            integration = None
            if "bostco_order_nbr" in values and row.get("bostco_order_nbr") != values["bostco_order_nbr"]:
                old, new = row.get("bostco_order_nbr"), values["bostco_order_nbr"]
                if old and conn.execute("SELECT 1 FROM bostco_line_events WHERE order_nbr=? AND movement_id=?",
                                        (old, movement_id)).fetchone():
                    conn.execute("UPDATE bostco_line_events SET movement_id=NULL WHERE order_nbr=? AND movement_id=?",
                                 (old, movement_id))
                    conn.execute("INSERT OR IGNORE INTO bostco_unlinked_orders VALUES(?)", (old,))
                # Typing a number before its first CSV arrives is a supported explicit match.
                if new and conn.execute("SELECT 1 FROM bostco_line_events WHERE order_nbr=?", (new,)).fetchone():
                    other = conn.execute("SELECT m.id,m.move_code FROM bostco_line_events e JOIN movements m "
                                         "ON m.id=e.movement_id WHERE e.order_nbr=? AND m.id!=? LIMIT 1",
                                         (new, movement_id)).fetchone()
                    if other:
                        integration = ir.result()
                        ir.linked(conn, integration, ir.source("line", new, f"Order {new}", other))
                        integration["review"].append({**ir.source("line", new, f"Order {new} · already linked to {other['move_code']}"),
                                                      "candidates": [{"movement_id": movement_id, "move_code": row["move_code"],
                                                                      "reason": "Also carries this order number"}]})
                    else:
                        integration = bostco.link_portal_order(conn, new, movement_id, fill_milestones=False)["integration"]
            sharing.caller().touched.add(movement_id)
        detail = movement_detail(conn, movement_id)
        if integration:
            detail["integration"] = integration
        return detail


@app.delete("/api/movements/{movement_id}")
def delete_movement(movement_id: int):
    with db.session() as conn:
        _movement_or_404(conn, movement_id)
        docs = [dict(r) for r in conn.execute("SELECT * FROM documents WHERE movement_id = ?", (movement_id,))]
        # A certificate filed on the COAs tab stays a tank's certificate: it goes with the tank's others, not to Unassigned.
        filed = {r["document_id"]: r["tank_id"] for r in conn.execute("SELECT document_id, tank_id FROM coas")}
        with conn:
            for d in docs:
                folder = _coa_folder(filed[d["id"]]) if d["id"] in filed else vault.folder_for(None)
                new_rel = vault.relocate(d["rel_path"], folder)
                conn.execute("UPDATE documents SET movement_id = NULL, rel_path = ? WHERE id = ?", (new_rel, d["id"]))
            conn.execute("DELETE FROM movements WHERE id = ?", (movement_id,))
        sharing.caller().touched.add(movement_id)
    return {"deleted": movement_id, "documents_unassigned": sum(1 for d in docs if d["id"] not in filed)}


@app.post("/api/movements/{movement_id}/duplicate")
def duplicate_movement(movement_id: int):
    with db.session() as conn:
        with _writing(conn):
            src = _movement_or_404(conn, movement_id)
            copy = {k: src[k] for k in ("move_date", "window_start", "window_end", "is_potential", "movement_type",
                                        "location", "description", "transport", "inspector", "notes")}
            copy["stage"] = "Booked"
            copy["sort_order"] = _end_of_day(conn, src["move_date"])
            copy["move_code"] = domain.next_move_code(conn, src["move_date"])
            copy["updated_by"] = sharing.caller().name
            new_id = _insert(conn, "movements", copy)
            sharing.caller().touched.add(new_id)
            for d in conn.execute("SELECT * FROM deal_legs WHERE movement_id = ?", (movement_id,)).fetchall():
                row = {k: d[k] for k in d.keys()
                       if k not in ("id", "movement_id", "trade_number", "term_lifting_no", "term_month")}
                row["movement_id"] = new_id
                _insert(conn, "deal_legs", row)
            for t in conn.execute("SELECT * FROM tank_legs WHERE movement_id = ?", (movement_id,)).fetchall():
                _insert(conn, "tank_legs", {"movement_id": new_id, "tank_id": t["tank_id"],
                                            "planned_bbl": domain.effective_bbl(dict(t))})
        return movement_detail(conn, new_id)


# --------------------------------------------------------------------------- deal legs

def _deal_defaults(values: dict, existing: dict | None, payload: dict) -> dict:
    merged = {**(existing or {}), **values}
    typed = values.get("est_bbl_per_unit")  # before a default is filled in below
    if "trade_number" in values and "term_stem" not in payload:
        stem, lifting = parse_term(values["trade_number"])
        # Keep a manually linked term_stem when a spot-shaped trade number is edited; only replace or clear
        # when the new trade # carries a .NNN suffix or the old stem came from the old .NNN trade #.
        if stem is not None or existing is None or parse_term(existing.get("trade_number"))[0] == existing.get("term_stem"):
            values["term_stem"] = stem
            if "term_lifting_no" not in payload:
                values["term_lifting_no"] = lifting
    if existing is None and values.get("est_bbl_per_unit") is None:
        values["est_bbl_per_unit"] = default_bbl_per_unit(merged.get("contract_unit") or "BBL", merged.get("grade"))
    elif existing is not None and ("contract_unit" in values or "grade" in values) and "est_bbl_per_unit" not in payload:
        old_default = default_bbl_per_unit(existing.get("contract_unit"), existing.get("grade"))
        # a figure for the old unit means nothing for a new one; a figure typed in by hand survives a change of grade
        if merged.get("contract_unit") != existing.get("contract_unit") or existing.get("est_bbl_per_unit") in (None, old_default):
            values["est_bbl_per_unit"] = default_bbl_per_unit(merged.get("contract_unit"), merged.get("grade"))
    return _deal_api(values, existing, typed)


def _deal_api(values: dict, existing: dict | None, typed) -> dict:
    """A metric-ton leg given an API takes its bbl per metric ton from the API table instead of the default.
    `typed` is the bbl per unit this request itself gave, if it gave one."""
    merged = {**(existing or {}), **values}
    api = merged.get("api_gravity")
    if "api_gravity" in values and api is not None and not API_MIN <= api <= API_MAX:
        raise HTTPException(422, f"The API gravity is between {API_MIN:g} and {API_MAX:g}")
    if merged.get("contract_unit") != "MT":
        if api is not None:
            values["api_gravity"] = None  # an API only converts metric tons
    elif typed is not None:
        if api is not None and "api_gravity" not in values:
            values["api_gravity"] = None  # a figure typed by hand is no longer the table's
    elif api is not None:
        if existing is None or {"api_gravity", "contract_unit", "grade", "est_bbl_per_unit"} & set(values):
            values["est_bbl_per_unit"] = bbl_per_mt(api)
    elif "api_gravity" in values and existing is not None and existing.get("api_gravity") is not None:
        values["est_bbl_per_unit"] = default_bbl_per_unit("MT", merged.get("grade"))  # the API was cleared
    return values


@app.post("/api/movements/{movement_id}/deals")
def create_deal(movement_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    payload.setdefault("side", "BUY")
    payload.setdefault("contract_unit", "KB")
    values = clean("deal_legs", payload, required=("side",))
    with db.session() as conn:
        with conn:
            _movement_or_404(conn, movement_id)
            values = _deal_defaults(values, None, payload)
            values["movement_id"] = movement_id
            _insert(conn, "deal_legs", values)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.put("/api/deals/{deal_id}")
def update_deal(deal_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    was = payload.pop("_was", None)
    adjust_tank = bool(payload.pop("adjust_planned_tank", False))
    values = clean("deal_legs", payload)
    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (deal_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Deal leg {deal_id} not found")
            existing = dict(row)
            _guard("deal_legs", row, values, was, _movement_or_404(conn, row["movement_id"]))
            # If this leg sits on an auto-stemmed (Counterparty+Grade) contract and is now given its first .NNN trade #,
            # promote the contract's stem to that real deal stem automatically.
            cur_stem = existing.get("term_stem")
            if domain.is_auto_stem(cur_stem) and "trade_number" in values and values["trade_number"]:
                p_stem, p_lift = parse_term(values["trade_number"])
                if p_stem and not _term_exists(conn, p_stem):
                    _rename_term_stem(conn, cur_stem, p_stem)
                    existing["term_stem"] = p_stem
                    values["term_stem"] = p_stem
                    payload["term_stem"] = p_stem
                    if "term_lifting_no" not in payload and existing.get("term_lifting_no") is None and p_lift is not None:
                        values["term_lifting_no"] = p_lift
                        payload["term_lifting_no"] = p_lift
            values = _deal_defaults(values, existing, payload)
            old_bbl = domain.deal_bbl(existing)
            new_bbl = domain.deal_bbl({**existing, **values})
            _update(conn, "deal_legs", deal_id, values)
            if adjust_tank and old_bbl is not None and new_bbl is not None:
                _adjust_single_planned_tank(conn, row["movement_id"], {**existing, **values}["side"], new_bbl - old_bbl)
            _touch(conn, row["movement_id"])
        return movement_detail(conn, row["movement_id"])


@app.post("/api/movements/{movement_id}/deals/order")
def order_deals(movement_id: int, payload: dict = Body(...)):
    """Deal legs dragged into a new order. Dragging them back to buys-then-sells returns the movement to automatic."""
    try:
        order = [int(x) for x in payload.get("order") or []]
    except (TypeError, ValueError):
        raise HTTPException(422, "'order' must be a list of deal leg ids") from None
    with db.session() as conn:
        with _writing(conn):
            _movement_or_404(conn, movement_id)
            automatic = [r["id"] for r in conn.execute(
                f"SELECT id FROM deal_legs WHERE movement_id = ? ORDER BY {domain.DEAL_AUTO_ORDER}", (movement_id,))]
            if sorted(order) != sorted(automatic):
                raise HTTPException(409, "The deal legs on this movement have changed. Look again, then reorder.")
            for position, deal_id in enumerate(order):
                conn.execute("UPDATE deal_legs SET sort_order = ? WHERE id = ?",
                             (None if order == automatic else position, deal_id))
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


def _append_note(existing: str | None, line: str | None) -> str | None:
    line = (line or "").strip()
    if not line:
        return existing
    base = (existing or "").rstrip()
    return f"{base}\n{line}" if base else line


@app.post("/api/deals/{deal_id}/split-term")
def split_term_deal(deal_id: int, payload: dict = Body(...)):
    """Split a movement's term deal leg into two legs on the same movement (for example finishing .007 and
    putting the balance onto .008, or counting part of a barge toward one quota month and the rest toward the next)."""
    raw_first = payload.get("first_qty")
    try:
        first_qty = float(str(raw_first).replace(",", ""))
    except (TypeError, ValueError):
        raise HTTPException(422, "Enter the quantity to keep on the first deal leg") from None
    if isinstance(raw_first, bool) or not 0 < first_qty < float("inf"):
        raise HTTPException(422, "The first leg's quantity must be more than zero")

    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (deal_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Deal leg {deal_id} not found")
            d = dict(row)
            m = _movement_or_404(conn, d["movement_id"])
            stem = (str(payload.get("term_stem") or d.get("term_stem") or "").strip().upper()) or None
            if not stem:
                raise HTTPException(422, "This deal leg is not linked to a term contract")
            total = d.get("contract_qty")
            if total is None or total <= 0:
                raise HTTPException(422, "Enter a total quantity on the deal leg before splitting it")
            if first_qty >= float(total) - 1e-9:
                raise HTTPException(422, f"The first leg must be less than the total ({total:g} {d['contract_unit'].lower()})")
            second_qty = round(float(total) - first_qty, 4)

            first_month = _opt_month(payload.get("first_term_month"), "first_term_month") if "first_term_month" in payload else d.get("term_month")
            if first_month == m["move_date"][:7]:
                first_month = None
            second_month = _opt_month(payload.get("second_term_month"), "second_term_month")
            if second_month == m["move_date"][:7]:
                second_month = None

            second_trade = (str(payload.get("second_trade_number") or "").strip().upper()) or None
            raw_lift = payload.get("second_lifting_no")
            if raw_lift in (None, ""):
                _, parsed_lift = parse_term(second_trade)
                second_lift = parsed_lift
            else:
                if isinstance(raw_lift, bool):
                    raise HTTPException(422, "Invalid lifting #")
                try:
                    second_lift = int(raw_lift)
                except (TypeError, ValueError):
                    raise HTTPException(422, "Invalid lifting #") from None

            note = (payload.get("note") or "").strip()
            unit_lbl = d["contract_unit"].lower()
            leg1_label = f"#{d['term_lifting_no']}" if d.get("term_lifting_no") is not None else (d.get("trade_number") or f"leg {deal_id}")
            leg2_label = f"#{second_lift}" if second_lift is not None else (second_trade or "split leg")
            note_1 = _append_note(d.get("notes"), note or f"Split: {first_qty:g} {unit_lbl} here, {second_qty:g} {unit_lbl} on {leg2_label}")
            note_2 = note or f"Split from {leg1_label} ({second_qty:g} {unit_lbl})"

            _update(conn, "deal_legs", deal_id, {
                "contract_qty": round(first_qty, 4),
                "term_stem": stem,
                "term_month": first_month,
                "notes": note_1,
            })

            sort_order = None
            if d.get("sort_order") is not None:
                sort_order = int(d["sort_order"]) + 1
                conn.execute(
                    "UPDATE deal_legs SET sort_order = sort_order + 1 WHERE movement_id = ? AND sort_order >= ?",
                    (d["movement_id"], sort_order),
                )

            _insert(conn, "deal_legs", {
                "movement_id": d["movement_id"],
                "side": d["side"],
                "trade_number": second_trade,
                "counterparty": d.get("counterparty"),
                "grade": d.get("grade"),
                "incoterm": d.get("incoterm"),
                "contract_qty": second_qty,
                "contract_unit": d["contract_unit"],
                "est_bbl_per_unit": d.get("est_bbl_per_unit"),
                "is_platts_window": d.get("is_platts_window", 0),
                "platts_spec": d.get("platts_spec"),
                "term_stem": stem,
                "term_lifting_no": second_lift,
                "notes": note_2,
                "sort_order": sort_order,
                "api_gravity": d.get("api_gravity"),
                "api_slider": d.get("api_slider", 0),
                "visc_slider": d.get("visc_slider", 0),
                "flash_slider": d.get("flash_slider", 0),
                "term_month": second_month,
            })
            _touch(conn, d["movement_id"])
        return movement_detail(conn, d["movement_id"])


@app.delete("/api/deals/{deal_id}")
def delete_deal(deal_id: int):
    with db.session() as conn:
        row = conn.execute("SELECT movement_id FROM deal_legs WHERE id = ?", (deal_id,)).fetchone()
        if not row:
            raise HTTPException(404, f"Deal leg {deal_id} not found")
        with conn:
            conn.execute("DELETE FROM deal_legs WHERE id = ?", (deal_id,))
            _touch(conn, row["movement_id"])
        return movement_detail(conn, row["movement_id"])


# --------------------------------------------------------------------------- tank legs

@app.post("/api/movements/{movement_id}/tank-legs")
def create_tank_leg(movement_id: int, payload: dict = Body(...)):
    values = clean("tank_legs", payload, required=("tank_id",))
    with db.session() as conn:
        _check_tank(conn, values["tank_id"])
        with conn:
            _movement_or_404(conn, movement_id)
            values["movement_id"] = movement_id
            _insert(conn, "tank_legs", values)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.post("/api/movements/{movement_id}/provisional-leg")
def create_provisional_leg(movement_id: int, payload: dict = Body(default={})):
    with db.session() as conn:
        _movement_or_404(conn, movement_id)
        ds = domain.load(conn)
        proj = domain.project(ds, domain.horizon(ds, today()))
        suggestion = domain.suggest_provisional_leg(ds, ds.movements[movement_id], proj)
        if not suggestion:
            raise HTTPException(422, "Deal legs need a quantity (and must not net to zero) to estimate barrels")
        tank_id = payload.get("tank_id") or suggestion["tank_id"]
        _check_tank(conn, tank_id)
        with conn:
            _insert(conn, "tank_legs", {"movement_id": movement_id, "tank_id": tank_id,
                                        "planned_bbl": suggestion["planned_bbl"],
                                        "notes": "Provisional from deal legs"})
            m = ds.movements[movement_id]
            if m["stage"] == "Booked":
                conn.execute("UPDATE movements SET stage = 'Planned' WHERE id = ?", (movement_id,))
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.put("/api/tank-legs/{leg_id}")
def update_tank_leg(leg_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    was = payload.pop("_was", None)
    values = clean("tank_legs", payload)
    with db.session() as conn:
        if "tank_id" in values:
            _check_tank(conn, values["tank_id"])
        with _writing(conn):
            row = conn.execute("SELECT * FROM tank_legs WHERE id = ?", (leg_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Tank leg {leg_id} not found")
            _guard("tank_legs", row, values, was, _movement_or_404(conn, row["movement_id"]))
            _update(conn, "tank_legs", leg_id, values)
            _touch(conn, row["movement_id"])
        return movement_detail(conn, row["movement_id"])


@app.delete("/api/tank-legs/{leg_id}")
def delete_tank_leg(leg_id: int):
    with db.session() as conn:
        row = conn.execute("SELECT movement_id FROM tank_legs WHERE id = ?", (leg_id,)).fetchone()
        if not row:
            raise HTTPException(404, f"Tank leg {leg_id} not found")
        with conn:
            conn.execute("DELETE FROM tank_legs WHERE id = ?", (leg_id,))
            _touch(conn, row["movement_id"])
        return movement_detail(conn, row["movement_id"])


# --------------------------------------------------------------------------- projection & gauges

@app.get("/api/projection")
def projection(start: str | None = None, end: str | None = None, include_potential: bool = True):
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
    s = domain.parse_date(start) or (t - timedelta(days=30))
    e = domain.parse_date(end) or domain.horizon(ds, t)
    proj = domain.project(ds, max(e, t), include_potential=include_potential)
    moves_by_day: dict[str, list] = {}
    for m in ds.movements.values():
        if m["is_potential"] and not include_potential:
            continue
        if ds.legs.get(m["id"]):
            moves_by_day.setdefault(m["move_date"], []).append(
                {"id": m["id"], "code": m["move_code"], "potential": bool(m["is_potential"]),
                 "after_bbl": {leg["tank_id"]: proj.after[(m["id"], leg["tank_id"])]
                               for leg in ds.legs[m["id"]] if (m["id"], leg["tank_id"]) in proj.after},
                 "description": m.get("description")})
    gauges: dict[str, dict] = {}
    for g in ds.gauges:
        d = domain.parse_date(g["gauge_date"])
        prior = proj.prior_book.get((d, g["tank_id"]))
        gauges.setdefault(g["gauge_date"], {})[g["tank_id"]] = {
            "gauged_bbl": g["gauged_bbl"],
            "prior_book_bbl": prior if d > proj.start else None,
            "variance_bbl": g["gauged_bbl"] - prior if prior is not None and d > proj.start else None,
        }
    days = []
    day = s
    while day <= e:
        bal = {tid: proj.balance(day, tid) for tid in proj.tank_ids}
        iso = day.isoformat()
        days.append({
            "date": iso,
            "balances": bal,
            "states": {tid: domain.limit_state(ds.tank_by_id[tid], v) for tid, v in bal.items()},
            "lsfo": sum(v for tid, v in bal.items() if ds.tank_by_id[tid]["grade"] == "LSFO"),
            "hsfo": sum(v for tid, v in bal.items() if ds.tank_by_id[tid]["grade"] == "HSFO"),
            "moves": moves_by_day.get(iso, []),
            "gauges": gauges.get(iso),
        })
        day += timedelta(days=1)
    return {"today": t.isoformat(), "start": s.isoformat(), "end": e.isoformat(),
            "include_potential": include_potential, "tanks": ds.tanks, "days": days}


def _parse_snapshot_date(on: str | None, fallback: date) -> date:
    if not on or not str(on).strip():
        return fallback
    try:
        parsed = domain.parse_date(str(on).strip())
    except ValueError:
        raise HTTPException(400, "Invalid date; expected YYYY-MM-DD") from None
    return parsed or fallback


@app.get("/api/projection/snapshot")
def projection_snapshot(on: str | None = None, include_potential: bool = True):
    """Per-tank end-of-day volume and all specs from each tank's most recent COA on or before `on`."""
    t = today()
    as_of = _parse_snapshot_date(on, t)
    with db.session() as conn:
        return export_xlsx.build_tank_snapshot_data(
            conn, on=as_of, today=t, include_potential=include_potential
        )


@app.get("/api/projection/snapshot.xlsx")
def projection_snapshot_xlsx(on: str | None = None, include_potential: bool = True):
    """Download an unlocked Excel workbook with each tank's volume and all latest COA specs as of `on`."""
    t = today()
    as_of = _parse_snapshot_date(on, t)
    with db.session() as conn:
        snap = export_xlsx.build_tank_snapshot_data(
            conn, on=as_of, today=t, include_potential=include_potential
        )
    xlsx_bytes = export_xlsx.build_tank_snapshot_workbook(snap)
    suffix = "" if include_potential else "_Firm"
    fname = f"Tank_Snapshot_{as_of.isoformat()}{suffix}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/api/gauges")
def list_gauges():
    with db.session() as conn:
        ds = domain.load(conn)
    if not ds.gauges:
        return []
    last = max(domain.parse_date(g["gauge_date"]) for g in ds.gauges)
    proj = domain.project(ds, last)
    out = []
    for g in reversed(ds.gauges):
        d = domain.parse_date(g["gauge_date"])
        prior = proj.prior_book.get((d, g["tank_id"])) if d > proj.start else None
        out.append({**g, "prior_book_bbl": prior,
                    "variance_bbl": g["gauged_bbl"] - prior if prior is not None else None})
    return out


@app.get("/api/gauges/book")
def gauge_book(on: str):
    d = domain.parse_date(on)
    with db.session() as conn:
        ds = domain.load(conn)
    same_day = {g["id"] for g in ds.gauges if g["gauge_date"] == d.isoformat()}
    proj = domain.project(ds, d, skip_gauge_ids=same_day)
    existing = {g["tank_id"]: g for g in ds.gauges if g["id"] in same_day}
    return {
        "date": d.isoformat(),
        "tanks": [
            {"tank_id": t["id"], "grade": t["grade"], "book_bbl": proj.balance(d, t["id"]),
             "existing": existing.get(t["id"])}
            for t in ds.tanks
        ],
    }


@app.post("/api/gauges/batch")
def save_gauges(payload: dict = Body(...)):
    d = domain.parse_date(payload.get("gauge_date"))
    if not d:
        raise HTTPException(422, "gauge_date is required")
    entries = payload.get("entries") or []
    with db.session() as conn:
        with conn:
            for e in entries:
                _check_tank(conn, e.get("tank_id"))
                value = e.get("gauged_bbl")
                if value in (None, ""):
                    conn.execute("DELETE FROM gauges WHERE gauge_date = ? AND tank_id = ?", (d.isoformat(), e["tank_id"]))
                    continue
                conn.execute(
                    "INSERT INTO gauges (gauge_date, tank_id, gauged_bbl, notes) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(gauge_date, tank_id) DO UPDATE SET gauged_bbl = excluded.gauged_bbl, "
                    "notes = excluded.notes",
                    (d.isoformat(), e["tank_id"], float(str(value).replace(",", "")), e.get("notes") or None),
                )
    return list_gauges()


@app.delete("/api/gauges/{gauge_id}")
def delete_gauge(gauge_id: int):
    with db.session() as conn:
        with conn:
            conn.execute("DELETE FROM gauges WHERE id = ?", (gauge_id,))
    return list_gauges()


# --------------------------------------------------------------------------- month-end reconciliation

def _parse_month(month: str) -> tuple[str, date]:
    try:
        ym = str(month or "").strip()
        end_day = domain.month_last_day(ym)
        return ym, end_day
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def _month_end_detail(conn, ym: str) -> dict:
    ds = domain.load(conn)
    end_day = domain.month_last_day(ym)
    proj_end = max(domain.horizon(ds, today()), end_day)
    proj = domain.project(ds, proj_end, include_potential=True)
    summary = domain.month_end_summary(ds, proj, ym)
    for d in summary["documents"]:
        try:
            d["exists"] = vault.abs_path(d["rel_path"]).exists()
        except ValueError:
            d["exists"] = False
    return summary


@app.get("/api/month-ends/{month}")
def get_month_end(month: str):
    ym, _ = _parse_month(month)
    with db.session() as conn:
        return _month_end_detail(conn, ym)


@app.put("/api/month-ends/{month}")
def update_month_end(month: str, payload: dict = Body(...)):
    ym, _ = _parse_month(month)
    allowed = {"reconciled", "notes", "lsfo_linkage", "hsfo_linkage"}
    unknown = set(payload.keys()) - allowed
    if unknown:
        raise HTTPException(422, f"Unknown field(s): {', '.join(sorted(unknown))}")
    stamp = _stamp()
    with db.session() as conn:
        existing = conn.execute("SELECT * FROM month_ends WHERE month = ?", (ym,)).fetchone()
        reconciled = bool(existing["reconciled"]) if existing else False
        reconciled_at = existing["reconciled_at"] if existing else None
        lsfo_linkage = existing["lsfo_linkage"] if existing else None
        hsfo_linkage = existing["hsfo_linkage"] if existing else None
        notes = existing["notes"] if existing else None
        if "reconciled" in payload:
            want = payload["reconciled"] in (True, 1, "1", "true", "True", "yes")
            if want and not reconciled:
                reconciled_at = stamp["updated_at"]
            elif not want:
                reconciled_at = None
            reconciled = want
        if "lsfo_linkage" in payload:
            lsfo_linkage = " / ".join(linkage_list(payload["lsfo_linkage"])) or None
        if "hsfo_linkage" in payload:
            hsfo_linkage = " / ".join(linkage_list(payload["hsfo_linkage"])) or None
        if "notes" in payload:
            raw_notes = payload["notes"]
            notes = str(raw_notes).strip() if raw_notes is not None and str(raw_notes).strip() else None
        with conn:
            conn.execute(
                """INSERT INTO month_ends (month, reconciled, reconciled_at, lsfo_linkage, hsfo_linkage, notes, updated_at, updated_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(month) DO UPDATE SET
                       reconciled = excluded.reconciled,
                       reconciled_at = excluded.reconciled_at,
                       lsfo_linkage = excluded.lsfo_linkage,
                       hsfo_linkage = excluded.hsfo_linkage,
                       notes = excluded.notes,
                       updated_at = excluded.updated_at,
                       updated_by = excluded.updated_by""",
                (ym, 1 if reconciled else 0, reconciled_at, lsfo_linkage, hsfo_linkage, notes, stamp["updated_at"], stamp["updated_by"]),
            )
        return _month_end_detail(conn, ym)


@app.post("/api/month-ends/{month}/gauges")
def save_month_end_gauges(month: str, payload: dict = Body(...)):
    ym, end_day = _parse_month(month)
    end_iso = end_day.isoformat()
    entries = payload.get("entries") or []
    partial = bool(payload.get("partial"))
    stamp = _stamp()
    with db.session() as conn:
        with conn:
            for e in entries:
                tid = e.get("tank_id")
                _check_tank(conn, tid)
                if partial and "gauged_bbl" not in e:
                    if "notes" in e:
                        cur = conn.execute("UPDATE gauges SET notes = ? WHERE gauge_date = ? AND tank_id = ?",
                                           ((str(e["notes"] or "").strip() or None), end_iso, tid))
                        if not cur.rowcount:
                            raise HTTPException(409, f"No saved gauge for {tid}; reload before adding a gauge note.")
                    continue
                value = e.get("gauged_bbl")
                if value in (None, ""):
                    conn.execute("DELETE FROM gauges WHERE gauge_date = ? AND tank_id = ?", (end_iso, tid))
                    continue
                try:
                    num = float(str(value).replace(",", ""))
                except (TypeError, ValueError):
                    raise HTTPException(422, f"Invalid gauge value for {tid}: {value!r}") from None
                if partial and "notes" not in e:
                    cur = conn.execute(
                        "SELECT notes FROM gauges WHERE gauge_date = ? AND tank_id = ?", (end_iso, tid)
                    ).fetchone()
                    note_val = cur["notes"] if cur else None
                else:
                    raw_n = e.get("notes")
                    note_val = str(raw_n).strip() if raw_n is not None and str(raw_n).strip() else None
                conn.execute(
                    "INSERT INTO gauges (gauge_date, tank_id, gauged_bbl, notes) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(gauge_date, tank_id) DO UPDATE SET gauged_bbl = excluded.gauged_bbl, "
                    "notes = excluded.notes",
                    (end_iso, tid, num, note_val),
                )
            conn.execute(
                "UPDATE month_ends SET updated_at = ?, updated_by = ? WHERE month = ?",
                (stamp["updated_at"], stamp["updated_by"], ym),
            )
        return _month_end_detail(conn, ym)


# --------------------------------------------------------------------------- terms & paperwork

def _todo(conn) -> dict:
    t = today()
    ds = domain.load(conn)
    settings = config.load_settings()
    warnings, _ = domain.analyze(ds, t, settings)
    lines = domain.todo(ds, t, warnings, domain.parse_date(settings.get("paperwork_since")) or date.min)
    return {"today": t.isoformat(), "items": [x for x in lines if not x["done"]],
            "done": [x for x in lines if x["done"]]}


@app.get("/api/todo")
def todo():
    """Every open action in the order it is needed (the To Do tab), and the lines ticked off by hand."""
    with db.session() as conn:
        return _todo(conn)


def _todo_line(payload: dict) -> tuple[int, str]:
    movement_id, line = payload.get("movement_id"), payload.get("line")
    if isinstance(movement_id, bool) or not isinstance(movement_id, int) or not isinstance(line, str) or not line:
        raise HTTPException(422, "Say which line: its movement_id and line")
    return movement_id, line


@app.post("/api/todo/done")
def todo_done(payload: dict = Body(...)):
    """Tick a line off the To Do list by hand. It stays off for that movement until it is put back."""
    movement_id, line = _todo_line(payload)
    with db.session() as conn:
        with _writing(conn):
            _movement_or_404(conn, movement_id)
            lines = _todo(conn)
            if not any(x["movement_id"] == movement_id and x["line"] == line for x in lines["items"] + lines["done"]):
                raise HTTPException(404, "That line is no longer on the To Do list")
            stamp = _stamp()
            conn.execute(  # ticked twice: the first tick stands, with who made it and when
                "INSERT INTO todo_done (movement_id, line, done_at, done_by) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(movement_id, line) DO NOTHING", (movement_id, line, stamp["updated_at"], stamp["updated_by"]))
        return _todo(conn)


@app.post("/api/todo/reopen")
def todo_reopen(payload: dict = Body(...)):
    """Put a ticked-off line back on the To Do list."""
    movement_id, line = _todo_line(payload)
    with db.session() as conn:
        with _writing(conn):
            cur = conn.execute("DELETE FROM todo_done WHERE movement_id = ? AND line = ?", (movement_id, line))
            if cur.rowcount == 0:
                raise HTTPException(404, "That line was not ticked off")
        return _todo(conn)


def _check_month(month: str | None, label: str = "month") -> str:
    m = str(month or "").strip()
    try:
        if len(m) != 7 or m[4] != "-":
            raise ValueError
        date.fromisoformat(f"{m}-01")
    except ValueError:
        raise HTTPException(422, f"Not a {label}: {month!r} (use YYYY-MM)") from None
    return m


def _opt_month(value, label: str = "month") -> str | None:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    return _check_month(str(value), label)


def _check_stem(raw: str | None) -> str:
    stem = str(raw or "").strip().upper()
    if not stem or "/" in stem:
        raise HTTPException(422, "Enter a term contract # (without '/')")
    return stem


def _term_exists(conn, stem: str) -> bool:
    return bool(
        conn.execute("SELECT 1 FROM term_contracts WHERE term_stem = ?", (stem,)).fetchone()
        or conn.execute("SELECT 1 FROM deal_legs WHERE term_stem = ?", (stem,)).fetchone()
    )


def _clean_term_fields(payload: dict, existing: dict | None = None) -> dict:
    """Validate and merge fields for `term_contracts`."""
    cur = dict(existing or {})
    out: dict = {
        "side": cur.get("side"),
        "counterparty": cur.get("counterparty"),
        "grade": cur.get("grade"),
        "incoterm": cur.get("incoterm"),
        "monthly_qty": cur.get("monthly_qty"),
        "monthly_unit": cur.get("monthly_unit") or "KB",
        "tolerance_pct": cur.get("tolerance_pct"),
        "start_month": cur.get("start_month"),
        "end_month": cur.get("end_month"),
        "archived": int(bool(cur.get("archived", 0))),
        "notes": cur.get("notes"),
    }
    if "side" in payload:
        s = str(payload["side"] or "").strip().upper() or None
        if s is not None and s not in ("BUY", "SELL"):
            raise HTTPException(422, "Term contract side must be BUY or SELL")
        out["side"] = s
    if "counterparty" in payload:
        out["counterparty"] = str(payload["counterparty"] or "").strip() or None
    if "grade" in payload:
        g = str(payload["grade"] or "").strip().upper() or None
        if g is not None and not lists.allowed("grades", g):
            raise HTTPException(422, f"Invalid grade {payload['grade']!r}")
        out["grade"] = g
    if "incoterm" in payload:
        inco = str(payload["incoterm"] or "").strip().upper() or None
        if inco is not None and not lists.allowed("incoterms", inco):
            raise HTTPException(422, f"Invalid incoterm {payload['incoterm']!r}")
        out["incoterm"] = inco
    if "monthly_unit" in payload and payload["monthly_unit"] not in (None, ""):
        unit = str(payload["monthly_unit"]).strip().upper()
        if unit not in UNITS:
            raise HTTPException(422, f"The unit is one of {', '.join(UNITS)}")
        out["monthly_unit"] = unit
    if "monthly_qty" in payload:
        raw = payload.get("monthly_qty")
        if raw in (None, ""):
            out["monthly_qty"] = None
        else:
            if isinstance(raw, bool):
                raise HTTPException(422, "The monthly volume must be more than zero")
            try:
                qty = float(str(raw).replace(",", ""))
            except ValueError:
                raise HTTPException(422, "The monthly volume is not a number") from None
            if not 0 < qty < float("inf"):
                raise HTTPException(422, "The monthly volume must be more than zero")
            out["monthly_qty"] = qty
    if "tolerance_pct" in payload:
        raw_tol = payload.get("tolerance_pct")
        if raw_tol in (None, ""):
            out["tolerance_pct"] = None
        else:
            if isinstance(raw_tol, bool):
                raise HTTPException(422, "Invalid tolerance %")
            try:
                tol = float(str(raw_tol).replace(",", ""))
            except ValueError:
                raise HTTPException(422, "Tolerance % is not a number") from None
            if not 0 <= tol <= 100:
                raise HTTPException(422, "Tolerance % must be between 0 and 100")
            out["tolerance_pct"] = tol
    if "start_month" in payload:
        out["start_month"] = _opt_month(payload.get("start_month"), "start month")
    if "end_month" in payload:
        out["end_month"] = _opt_month(payload.get("end_month"), "end month")
    if out["start_month"] and out["end_month"] and out["start_month"] > out["end_month"]:
        raise HTTPException(422, "Start month cannot be after end month")
    if "archived" in payload:
        out["archived"] = 1 if payload["archived"] in (True, 1, "1", "true", "True", "yes") else 0
    if "notes" in payload:
        out["notes"] = str(payload["notes"] or "").strip() or None
    return out


def _make_auto_stem(conn, counterparty: str | None, grade: str | None) -> str:
    """Generate a unique internal key `TC-<COUNTERPARTY>-<GRADE>` when a contract is created without a deal #."""
    parts = [re.sub(r"[^A-Z0-9]+", "-", (x or "").upper()).strip("-") for x in (counterparty, grade)]
    slug = "-".join(p for p in parts if p)[:30].strip("-") or "TERM"
    base = f"{domain.AUTO_STEM_PREFIX}{slug}"
    stem = base
    n = 2
    while _term_exists(conn, stem):
        stem = f"{base}-{n}"
        n += 1
    return stem


def _rename_term_stem(conn, old_stem: str, new_stem: str) -> None:
    """Cascade-rename a term contract stem across `term_contracts`, `term_months`, and `deal_legs`."""
    if old_stem == new_stem:
        return
    for r in conn.execute("SELECT DISTINCT movement_id FROM deal_legs WHERE term_stem = ?", (old_stem,)):
        _touch(conn, r["movement_id"])
    row = conn.execute("SELECT * FROM term_contracts WHERE term_stem = ?", (old_stem,)).fetchone()
    if row:
        fields = {k: row[k] for k in row.keys() if k != "term_stem"}
        _upsert_term_contract(conn, new_stem, fields)
        conn.execute("DELETE FROM term_contracts WHERE term_stem = ?", (old_stem,))
    conn.execute("UPDATE deal_legs SET term_stem = ? WHERE term_stem = ?", (new_stem, old_stem))
    conn.execute("UPDATE term_months SET term_stem = ? WHERE term_stem = ?", (new_stem, old_stem))


def _upsert_term_contract(conn, stem: str, fields: dict) -> None:
    cols = ["term_stem", *fields.keys()]
    placeholders = ", ".join("?" for _ in cols)
    updates = ", ".join(f"{k} = excluded.{k}" for k in fields)
    conn.execute(
        f"INSERT INTO term_contracts ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT(term_stem) DO UPDATE SET {updates}",
        (stem, *fields.values()),
    )


@app.get("/api/terms")
def terms(month: str | None = None, include_archived: bool = False):
    """Term contracts with their liftings, and for one month (this month unless given as YYYY-MM) lifted vs. volume."""
    m = _check_month(month) if month is not None else today().isoformat()[:7]
    with db.session() as conn:
        ds = domain.load(conn)
    return domain.term_summary(ds, m, include_archived=include_archived)


@app.post("/api/terms")
def create_term(payload: dict = Body(...)):
    """Manually add a term contract — identified by Counterparty & Grade (with an optional Deal / Contract #)."""
    raw_stem = str(payload.get("term_stem") or "").strip()
    fields = _clean_term_fields(payload, None)
    month = _opt_month(payload.get("month")) or today().isoformat()[:7]
    with db.session() as conn:
        with _writing(conn):
            if raw_stem:
                stem = _check_stem(raw_stem)
                if _term_exists(conn, stem):
                    raise HTTPException(409, f"Term contract {stem} already exists")
            else:
                if not fields["counterparty"] and not fields["grade"]:
                    raise HTTPException(422, "Enter a Counterparty (or Deal / Contract #) for the term contract")
                stem = _make_auto_stem(conn, fields["counterparty"], fields["grade"])
            _upsert_term_contract(conn, stem, fields)
        ds = domain.load(conn)
    summary = next((t for t in domain.term_summary(ds, month, include_archived=True) if t["term_stem"] == stem), None)
    return summary or {"term_stem": stem, **fields}


@app.put("/api/terms/{term_stem}")
def set_term_volume(term_stem: str, payload: dict = Body(...)):
    """Update a term contract's monthly volume or contract details; a blank quantity clears the default volume."""
    stem = _check_stem(term_stem)
    with db.session() as conn:
        with _writing(conn):
            if not _term_exists(conn, stem):
                raise HTTPException(404, f"No term contract {stem}")
            existing_row = conn.execute("SELECT * FROM term_contracts WHERE term_stem = ?", (stem,)).fetchone()
            existing = dict(existing_row) if existing_row else None
            fields = _clean_term_fields(payload, existing)

            if "new_stem" in payload:
                raw_new = str(payload.get("new_stem") or "").strip()
                if raw_new:
                    new_stem = _check_stem(raw_new)
                elif not domain.is_auto_stem(stem):
                    new_stem = _make_auto_stem(conn, fields["counterparty"], fields["grade"])
                else:
                    new_stem = stem
            else:
                new_stem = stem

            if new_stem != stem:
                if conn.execute("SELECT 1 FROM term_contracts WHERE term_stem = ?", (new_stem,)).fetchone():
                    raise HTTPException(409, f"Term contract {new_stem} already exists")
                _rename_term_stem(conn, stem, new_stem)

            has_meta = any(
                fields[k] is not None for k in ("side", "counterparty", "grade", "incoterm", "tolerance_pct",
                                                "start_month", "end_month", "notes")
            ) or bool(fields["archived"])
            has_legs = bool(conn.execute("SELECT 1 FROM deal_legs WHERE term_stem = ?", (new_stem,)).fetchone())

            # If a contract came solely from deal legs, has no extra metadata, and its monthly volume was cleared,
            # remove the empty row (unless it was created manually with 0 legs, in which case keep the contract).
            if fields["monthly_qty"] is None and not has_meta and has_legs:
                conn.execute("DELETE FROM term_contracts WHERE term_stem = ?", (new_stem,))
            else:
                _upsert_term_contract(conn, new_stem, fields)
    qty = fields["monthly_qty"]
    return {"term_stem": new_stem, "monthly_qty": qty, "monthly_unit": fields["monthly_unit"] if qty is not None else None}


@app.delete("/api/terms/{term_stem}")
def delete_term(term_stem: str):
    """Remove a term contract and detach any deal legs linked to it (movements themselves stay on the schedule)."""
    stem = _check_stem(term_stem)
    with db.session() as conn:
        with _writing(conn):
            if not _term_exists(conn, stem):
                raise HTTPException(404, f"No term contract {stem}")
            mids = [r["movement_id"] for r in conn.execute(
                "SELECT DISTINCT movement_id FROM deal_legs WHERE term_stem = ?", (stem,)
            )]
            cur = conn.execute(
                "UPDATE deal_legs SET term_stem = NULL, term_lifting_no = NULL, term_month = NULL WHERE term_stem = ?",
                (stem,),
            )
            for mid in mids:
                _touch(conn, mid)
            conn.execute("DELETE FROM term_months WHERE term_stem = ?", (stem,))
            conn.execute("DELETE FROM term_contracts WHERE term_stem = ?", (stem,))
    return {"deleted": stem, "detached_legs": cur.rowcount}


@app.put("/api/terms/{term_stem}/months/{month}")
def set_term_month(term_stem: str, month: str, payload: dict = Body(...)):
    """Set or clear a single month's target volume override or note for a term contract."""
    stem = _check_stem(term_stem)
    m = _check_month(month)
    raw = payload.get("target_qty")
    qty = None
    if raw not in (None, ""):
        if isinstance(raw, bool):
            raise HTTPException(422, "The target volume is not a number")
        try:
            qty = float(str(raw).replace(",", ""))
        except ValueError:
            raise HTTPException(422, "The target volume is not a number") from None
        if not 0 <= qty < float("inf"):
            raise HTTPException(422, "The target volume cannot be negative")
    unit = str(payload.get("target_unit") or "KB").strip().upper()
    if unit not in UNITS:
        raise HTTPException(422, f"The unit is one of {', '.join(UNITS)}")
    notes = str(payload.get("notes") or "").strip() or None
    with db.session() as conn:
        with _writing(conn):
            if not _term_exists(conn, stem):
                raise HTTPException(404, f"No term contract {stem}")
            if qty is None and notes is None:
                conn.execute("DELETE FROM term_months WHERE term_stem = ? AND month = ?", (stem, m))
            else:
                conn.execute(
                    "INSERT INTO term_months (term_stem, month, target_qty, target_unit, notes) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(term_stem, month) DO UPDATE SET target_qty = excluded.target_qty, "
                    "target_unit = excluded.target_unit, notes = excluded.notes",
                    (stem, m, qty, unit if qty is not None else None, notes),
                )
    return {"term_stem": stem, "month": m, "target_qty": qty, "target_unit": unit if qty is not None else None, "notes": notes}


def _adjust_single_planned_tank(conn, movement_id: int, side: str, bbl_delta: float) -> bool:
    """When a deal leg's volume shifts and its movement has a single un-gauged planned tank leg in that direction,
    nudge `planned_bbl` by the same barrel delta so the movement stays balanced."""
    if side not in ("BUY", "SELL") or abs(bbl_delta) < 1e-6:
        return False
    sign = 1.0 if side == "BUY" else -1.0
    legs = [dict(r) for r in conn.execute("SELECT * FROM tank_legs WHERE movement_id = ?", (movement_id,))]
    matching = [leg for leg in legs if (leg.get("planned_bbl") or 0) * sign > 0]
    if len(matching) != 1 or matching[0].get("actual_bbl") is not None:
        return False
    new_planned = round(float(matching[0]["planned_bbl"]) + sign * bbl_delta, 2)
    conn.execute("UPDATE tank_legs SET planned_bbl = ? WHERE id = ?", (new_planned, matching[0]["id"]))
    return True


@app.post("/api/terms/{term_stem}/shift")
def shift_term_volume(term_stem: str, payload: dict = Body(...)):
    """Shift volume from one deal leg in a term contract onto another existing deal leg (or a newly scheduled lifting)."""
    stem = _check_stem(term_stem)
    from_id = payload.get("from_deal_id")
    if isinstance(from_id, bool) or not isinstance(from_id, int):
        raise HTTPException(422, "'from_deal_id' is required")
    create_to = bool(payload.get("create_to"))
    to_id = payload.get("to_deal_id")
    if not create_to:
        if isinstance(to_id, bool) or not isinstance(to_id, int):
            raise HTTPException(422, "Choose a destination deal leg (or create a new lifting)")
        if to_id == from_id:
            raise HTTPException(422, "Choose a different destination deal leg")

    raw_qty = payload.get("qty")
    if isinstance(raw_qty, bool) or raw_qty in (None, ""):
        raise HTTPException(422, "Enter the volume to shift")
    try:
        qty = float(str(raw_qty).replace(",", ""))
    except ValueError:
        raise HTTPException(422, "The volume to shift is not a number") from None
    if not 0 < qty < float("inf"):
        raise HTTPException(422, "The volume to shift must be more than zero")

    adjust_tank = bool(payload.get("adjust_planned_tank"))
    custom_note = str(payload.get("note") or "").strip() or None

    with db.session() as conn:
        with _writing(conn):
            src_row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (from_id,)).fetchone()
            if not src_row:
                raise HTTPException(404, f"Deal leg {from_id} not found")
            src = dict(src_row)
            if src.get("term_stem") != stem:
                raise HTTPException(422, f"Deal leg {from_id} does not belong to {stem}")
            if src.get("contract_qty") is None:
                raise HTTPException(422, "Enter a quantity on the source deal before shifting volume from it")
            src_mov = _movement_or_404(conn, src["movement_id"])

            unit = str(payload.get("unit") or src["contract_unit"]).strip().upper()
            if unit not in UNITS:
                raise HTTPException(422, f"The unit is one of {', '.join(UNITS)}")

            src_factor = float(src.get("est_bbl_per_unit") or default_bbl_per_unit(src["contract_unit"], src.get("grade")))
            if unit == src["contract_unit"]:
                delta_src = qty
                shifted_bbl = qty * src_factor
            else:
                shifted_bbl = domain.contract_bbl(qty, unit, src.get("grade"))
                delta_src = round(shifted_bbl / src_factor, 4)

            new_src_qty = round(float(src["contract_qty"]) - delta_src, 4)
            if new_src_qty < -1e-6:
                raise HTTPException(
                    422,
                    f"Cannot shift {qty:g} {unit.lower()}: source deal only has {src['contract_qty']:g} {src['contract_unit'].lower()}",
                )
            new_src_qty = max(0.0, new_src_qty)

            if create_to:
                ds = domain.load(conn)
                t_info = next((t for t in domain.term_summary(ds, None, include_archived=True) if t["term_stem"] == stem), None)
                move_date_raw = payload.get("new_move_date") or today().isoformat()
                move_date = clean("movements", {"move_date": move_date_raw})["move_date"]
                new_t_month = _opt_month(payload.get("new_term_month"), "quota month")
                if new_t_month == move_date[:7]:
                    new_t_month = None
                next_no = t_info["next_lifting_no"] if t_info else 1
                next_trade = t_info["next_trade_number"] if t_info else None
                cp = src.get("counterparty") or (t_info["counterparty"] if t_info else None)
                fallback_who = cp or (t_info["title"] if t_info else stem)
                verb = "Buy" if src["side"] == "BUY" else "Sell"
                desc = f"{verb} {qty:g} {unit.lower()} {src.get('grade') or ''} {'from' if src['side'] == 'BUY' else 'to'} {fallback_who}".replace("  ", " ").strip()
                to_mid = _insert(conn, "movements", {
                    "move_code": domain.next_move_code(conn, move_date),
                    "move_date": move_date,
                    "stage": "Booked",
                    "is_potential": 0,
                    "movement_type": src_mov["movement_type"],
                    "location": src_mov["location"],
                    "description": desc,
                    "sort_order": _end_of_day(conn, move_date),
                    "updated_by": sharing.caller().name,
                })
                src_label = f"#{src['term_lifting_no']}" if src.get("term_lifting_no") is not None else (src.get("trade_number") or f"leg {src['id']}")
                to_label = f"#{next_no}" if next_no is not None else (next_trade or "new lifting")
                to_id = _insert(conn, "deal_legs", {
                    "movement_id": to_mid,
                    "side": src["side"],
                    "trade_number": next_trade,
                    "counterparty": cp,
                    "grade": src.get("grade"),
                    "incoterm": src.get("incoterm"),
                    "contract_qty": round(qty, 4),
                    "contract_unit": unit,
                    "est_bbl_per_unit": src_factor if unit == src["contract_unit"] else default_bbl_per_unit(unit, src.get("grade")),
                    "is_platts_window": src.get("is_platts_window", 0),
                    "platts_spec": src.get("platts_spec"),
                    "term_stem": stem,
                    "term_lifting_no": next_no,
                    "term_month": new_t_month,
                    "notes": custom_note or f"+{qty:g} {unit.lower()} shifted from {src_label}",
                    "api_gravity": src.get("api_gravity") if unit == "MT" else None,
                    "api_slider": src.get("api_slider", 0),
                    "visc_slider": src.get("visc_slider", 0),
                    "flash_slider": src.get("flash_slider", 0),
                })
                _touch(conn, to_mid)
            else:
                dst_row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (to_id,)).fetchone()
                if not dst_row:
                    raise HTTPException(404, f"Deal leg {to_id} not found")
                dst = dict(dst_row)
                if dst.get("term_stem") != stem:
                    raise HTTPException(422, f"Deal leg {to_id} does not belong to {stem}")
                _movement_or_404(conn, dst["movement_id"])
                dst_factor = float(
                    dst.get("est_bbl_per_unit")
                    or default_bbl_per_unit(dst["contract_unit"], dst.get("grade") or src.get("grade"))
                )
                delta_dst = qty if unit == dst["contract_unit"] else round(shifted_bbl / dst_factor, 4)
                new_dst_qty = round(float(dst.get("contract_qty") or 0.0) + delta_dst, 4)

                src_label = f"#{src['term_lifting_no']}" if src.get("term_lifting_no") is not None else (src.get("trade_number") or f"leg {src['id']}")
                to_label = f"#{dst['term_lifting_no']}" if dst.get("term_lifting_no") is not None else (dst.get("trade_number") or f"leg {dst['id']}")
                dst_note = _append_note(dst.get("notes"), custom_note or f"+{qty:g} {unit.lower()} shifted from {src_label}")
                _update(conn, "deal_legs", to_id, {"contract_qty": new_dst_qty, "notes": dst_note})
                if adjust_tank and dst["movement_id"] != src["movement_id"]:
                    _adjust_single_planned_tank(conn, dst["movement_id"], dst["side"], shifted_bbl)
                to_mid = dst["movement_id"]
                _touch(conn, to_mid)

            src_note = _append_note(src.get("notes"), custom_note or f"−{qty:g} {unit.lower()} shifted to {to_label}")
            _update(conn, "deal_legs", from_id, {"contract_qty": new_src_qty, "notes": src_note})
            if adjust_tank and (create_to or to_mid != src["movement_id"]):
                _adjust_single_planned_tank(conn, src["movement_id"], src["side"], -shifted_bbl)
            _touch(conn, src["movement_id"])

    return {
        "term_stem": stem,
        "from_deal_id": from_id,
        "to_deal_id": to_id,
        "from_movement_id": src["movement_id"],
        "to_movement_id": to_mid,
        "shifted_bbl": round(shifted_bbl, 2),
    }


def _check_lifting_identity(conn, stem, lift_no, trade_no, except_deal=None):
    row = conn.execute(
        "SELECT m.id, m.move_code, d.id AS deal_id FROM deal_legs d JOIN movements m ON m.id=d.movement_id "
        "WHERE d.id != ? AND ((d.term_stem=? AND d.term_lifting_no=?) "
        "OR (? != '' AND upper(trim(d.trade_number))=?)) ORDER BY m.id LIMIT 1",
        (except_deal or -1, stem, lift_no, (trade_no or "").strip().upper(), (trade_no or "").strip().upper()),
    ).fetchone()
    if row:
        raise HTTPException(409, {"movement_id": row["id"], "move_code": row["move_code"], "deal_id": row["deal_id"],
                                  "message": f"This lifting or trade already exists on {row['move_code']}."})


@app.post("/api/terms/{term_stem}/schedule")
def schedule_term_lifting(term_stem: str, payload: dict = Body(...)):
    """Create a new scheduled movement pre-populated from a term contract (next .NNN trade # and nominated qty)."""
    stem = _check_stem(term_stem)
    with db.session() as conn:
        with _writing(conn):
            ds = domain.load(conn)
            month_hint = _opt_month(payload.get("term_month")) or today().isoformat()[:7]
            t = next((x for x in domain.term_summary(ds, month_hint, include_archived=True) if x["term_stem"] == stem), None)
            if not t:
                raise HTTPException(404, f"No term contract {stem}")

            default_date = today().isoformat() if today().isoformat()[:7] == month_hint else f"{month_hint}-01"
            mov_in = {
                "move_date": payload.get("move_date") or default_date,
                "window_start": payload.get("window_start"),
                "window_end": payload.get("window_end"),
                "stage": "Booked",
                "is_potential": payload.get("is_potential", False),
                "movement_type": payload.get("movement_type") or t["default_movement_type"] or "BARGE",
                "location": payload.get("location") or t["default_location"] or "BOSTCO",
                "transport": payload.get("transport"),
                "description": payload.get("description"),
            }
            mov_vals = clean("movements", mov_in, required=("move_date", "movement_type", "location"))

            side = payload.get("side") or t["explicit_side"] or (t["side"] if t["side"] in ("BUY", "SELL") else "SELL")
            cp = payload["counterparty"] if "counterparty" in payload else t["counterparty"]
            grade = payload["grade"] if "grade" in payload else (
                t["explicit_grade"] or (t["grade"].split(", ")[0] if t["grade"] else None)
            )
            incoterm = payload["incoterm"] if "incoterm" in payload else t["incoterm"]
            unit = payload.get("contract_unit") or t["month_detail"]["effective_unit"] or t["monthly_unit"] or "KB"
            lift_no = payload["term_lifting_no"] if "term_lifting_no" in payload else t["next_lifting_no"]
            trade_no = payload["trade_number"] if "trade_number" in payload else t["next_trade_number"]
            t_month = _opt_month(payload.get("term_month"), "quota month")
            if t_month == mov_vals["move_date"][:7]:
                t_month = None

            if domain.is_auto_stem(stem) and trade_no:
                p_stem, p_lift = parse_term(str(trade_no).strip().upper())
                if p_stem and not _term_exists(conn, p_stem):
                    _rename_term_stem(conn, stem, p_stem)
                    stem = p_stem
                    if "term_lifting_no" not in payload and p_lift is not None:
                        lift_no = p_lift

            deal_in = {
                "side": side,
                "trade_number": trade_no,
                "counterparty": cp,
                "grade": grade,
                "incoterm": incoterm,
                "contract_qty": payload.get("contract_qty"),
                "contract_unit": unit,
                "term_stem": stem,
                "term_lifting_no": lift_no,
                "term_month": t_month,
                "notes": payload.get("notes"),
            }
            deal_vals = clean("deal_legs", deal_in, required=("side",))
            deal_vals = _deal_defaults(deal_vals, None, deal_in)
            _check_lifting_identity(conn, stem, deal_vals.get("term_lifting_no"), deal_vals.get("trade_number"))

            if not mov_vals.get("description"):
                verb = "Buy" if deal_vals["side"] == "BUY" else "Sell"
                q_txt = (
                    f"{deal_vals['contract_qty']:g} {deal_vals['contract_unit'].lower()}"
                    if deal_vals.get("contract_qty") is not None else ""
                )
                who_txt = f"{'from' if deal_vals['side'] == 'BUY' else 'to'} {cp or t['title']}"
                mov_vals["description"] = " ".join(p for p in (verb, q_txt, deal_vals.get("grade"), who_txt) if p)

            mov_vals["move_code"] = domain.next_move_code(conn, mov_vals["move_date"])
            mov_vals["sort_order"] = _end_of_day(conn, mov_vals["move_date"])
            mov_vals["updated_by"] = sharing.caller().name
            mid = _insert(conn, "movements", mov_vals)
            deal_vals["movement_id"] = mid
            _insert(conn, "deal_legs", deal_vals)
            sharing.caller().touched.add(mid)
        return movement_detail(conn, mid)


@app.post("/api/terms/{term_stem}/attach")
def attach_to_term(term_stem: str, payload: dict = Body(...)):
    """Link an existing deal leg (or an existing movement with no deal legs yet) to a term contract."""
    stem = _check_stem(term_stem)
    deal_id = payload.get("deal_id")
    movement_id = payload.get("movement_id")
    with db.session() as conn:
        with _writing(conn):
            ds = domain.load(conn)
            t = next((x for x in domain.term_summary(ds, None, include_archived=True) if x["term_stem"] == stem), None)
            if not t:
                raise HTTPException(404, f"No term contract {stem}")
            lift_no = payload.get("term_lifting_no")
            if lift_no in (None, ""):
                lift_no = t["next_lifting_no"]
            else:
                if isinstance(lift_no, bool):
                    raise HTTPException(422, "Invalid lifting #")
                try:
                    lift_no = int(lift_no)
                except (TypeError, ValueError):
                    raise HTTPException(422, "Invalid lifting #") from None

            t_month = _opt_month(payload.get("term_month"), "quota month")
            fill_trade = bool(payload.get("assign_trade_number"))

            if deal_id is not None:
                if isinstance(deal_id, bool) or not isinstance(deal_id, int):
                    raise HTTPException(422, "Invalid 'deal_id'")
                row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (deal_id,)).fetchone()
                if not row:
                    raise HTTPException(404, f"Deal leg {deal_id} not found")
                d = dict(row)
                m = _movement_or_404(conn, d["movement_id"])
                if d.get("term_stem"):
                    if d["term_stem"] == stem:
                        return movement_detail(conn, d["movement_id"])
                if "expected_term_stem" in payload and payload["expected_term_stem"] != d.get("term_stem"):
                    raise HTTPException(409, "This leg's contract changed; review it before relinking.")
                cand_trade = str(payload["trade_number"]).strip().upper() if payload.get("trade_number") else d.get("trade_number")
                if domain.is_auto_stem(stem) and cand_trade:
                    p_stem, p_lift = parse_term(cand_trade)
                    if p_stem and not _term_exists(conn, p_stem):
                        _rename_term_stem(conn, stem, p_stem)
                        stem = p_stem
                        if payload.get("term_lifting_no") in (None, "") and p_lift is not None:
                            lift_no = p_lift
                updates: dict = {
                    "term_stem": stem,
                    "term_lifting_no": lift_no,
                    "term_month": None if t_month == m["move_date"][:7] else t_month,
                }
                if "trade_number" in payload and payload["trade_number"]:
                    updates["trade_number"] = str(payload["trade_number"]).strip().upper()
                elif fill_trade and not d.get("trade_number") and t["next_trade_number"]:
                    updates["trade_number"] = f"{stem}.{lift_no:03d}" if lift_no is not None else t["next_trade_number"]
                if not d.get("counterparty") and t["counterparty"]:
                    updates["counterparty"] = t["counterparty"]
                if not d.get("grade") and t["explicit_grade"]:
                    updates["grade"] = t["explicit_grade"]
                _check_lifting_identity(conn, stem, lift_no, updates.get("trade_number", d.get("trade_number")), deal_id)
                _update(conn, "deal_legs", deal_id, updates)
                _touch(conn, d["movement_id"])
                target_mid = d["movement_id"]
            elif movement_id is not None:
                if isinstance(movement_id, bool) or not isinstance(movement_id, int):
                    raise HTTPException(422, "Invalid 'movement_id'")
                m = _movement_or_404(conn, movement_id)
                if ds.deals.get(movement_id):
                    raise HTTPException(409, f"{m['move_code']} now has deal legs. Choose the existing leg to link.")
                side = t["explicit_side"] or (t["side"] if t["side"] in ("BUY", "SELL") else "SELL")
                unit = t["monthly_unit"] or "KB"
                grade = t["explicit_grade"] or (t["grade"].split(", ")[0] if t["grade"] else None)
                trade_no = (
                    str(payload["trade_number"]).strip().upper()
                    if payload.get("trade_number")
                    else (f"{stem}.{lift_no:03d}" if fill_trade and t["next_trade_number"] and lift_no is not None else None)
                )
                _check_lifting_identity(conn, stem, lift_no, trade_no)
                _insert(conn, "deal_legs", {
                    "movement_id": movement_id,
                    "side": side,
                    "trade_number": trade_no,
                    "counterparty": t["counterparty"],
                    "grade": grade,
                    "incoterm": t["incoterm"],
                    "contract_unit": unit,
                    "est_bbl_per_unit": default_bbl_per_unit(unit, grade),
                    "term_stem": stem,
                    "term_lifting_no": lift_no,
                    "term_month": None if t_month == m["move_date"][:7] else t_month,
                })
                _touch(conn, movement_id)
                target_mid = movement_id
            else:
                raise HTTPException(422, "Provide either 'deal_id' or 'movement_id'")
        return movement_detail(conn, target_mid)


@app.get("/api/paperwork")
def paperwork():
    with db.session() as conn:
        ds = domain.load(conn)
    warnings, _ = domain.analyze(ds, today(), config.load_settings())
    out = []
    for m in ds.movements.values():
        for w in warnings.get(m["id"], []):
            if w["code"] == "paperwork":
                out.append({"movement_id": m["id"], "move_code": m["move_code"], "move_date": m["move_date"],
                            "description": m.get("description"), "stage": m["stage"],
                            "movement_type": m["movement_type"], "missing": w["missing"]})
    out.sort(key=lambda x: x["move_date"])
    return out


# --------------------------------------------------------------------------- documents

def _doc_or_404(conn, doc_id: int) -> dict:
    row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"Document {doc_id} not found")
    return dict(row)


@app.get("/api/documents")
def list_documents(unassigned: bool = False):
    with db.session() as conn:
        # "Unassigned" = waiting to be linked to a movement; certificates filed on COAs or month-end paperwork are not.
        where = (
            " WHERE movement_id IS NULL"
            " AND id NOT IN (SELECT document_id FROM coas)"
            " AND id NOT IN (SELECT document_id FROM month_end_docs)"
            if unassigned else ""
        )
        sql = "SELECT * FROM documents" + where + " ORDER BY added_at DESC"
        docs = [dict(r) for r in conn.execute(sql)]
        me_map = {r["document_id"]: r["month"] for r in conn.execute("SELECT document_id, month FROM month_end_docs")}
    for d in docs:
        d["month_end"] = me_map.get(d["id"])
        try:
            d["exists"] = vault.abs_path(d["rel_path"]).exists()
        except ValueError:
            d["exists"] = False
    return docs


@app.post("/api/documents/upload")
def upload_documents(files: list[UploadFile] = File(...), movement_id: int | None = Form(None),
                     doc_type: str | None = Form(None), month_end: str | None = Form(None)):
    if doc_type and not lists.allowed("doc_types", doc_type):
        raise HTTPException(422, f"Invalid doc_type {doc_type!r}")
    if movement_id and month_end:
        raise HTTPException(422, "Cannot link a document to both a movement and a month-end")
    me_ym = _parse_month(month_end)[0] if month_end else None
    results = []
    with db.session() as conn:
        movement = _movement_or_404(conn, movement_id) if movement_id else None
        for upload in files:
            filename = os.path.basename(upload.filename or "document")
            fd, tmp_name = tempfile.mkstemp(dir=vault.staging_dir(), suffix=".upload")
            tmp = Path(tmp_name)
            h = hashlib.sha256()
            try:
                with os.fdopen(fd, "wb") as out:
                    for chunk in iter(lambda: upload.file.read(1024 * 1024), b""):
                        h.update(chunk)
                        out.write(chunk)
                digest = h.hexdigest()
                existing = conn.execute("SELECT * FROM documents WHERE sha256 = ?", (digest,)).fetchone()
                if existing:
                    existing = dict(existing)
                    existing_me = conn.execute(
                        "SELECT month FROM month_end_docs WHERE document_id = ?", (existing["id"],)
                    ).fetchone()
                    existing_coa = conn.execute(
                        "SELECT 1 FROM coas WHERE document_id = ?", (existing["id"],)
                    ).fetchone()
                    if existing["movement_id"] is None and not existing_me and movement:
                        new_rel = vault.relocate(existing["rel_path"], vault.folder_for(movement))
                        with conn:
                            conn.execute("UPDATE documents SET movement_id = ?, rel_path = ? WHERE id = ?",
                                         (movement["id"], new_rel, existing["id"]))
                            _touch(conn, movement["id"])
                        results.append({"filename": filename, "status": "linked", "document_id": existing["id"]})
                    elif existing["movement_id"] is None and not existing_me and not existing_coa and me_ym:
                        new_rel = vault.relocate(existing["rel_path"], vault.folder_for_month_end(me_ym))
                        with conn:
                            conn.execute("UPDATE documents SET rel_path = ? WHERE id = ?", (new_rel, existing["id"]))
                            conn.execute(
                                "INSERT INTO month_end_docs (month, document_id) VALUES (?, ?) "
                                "ON CONFLICT(document_id) DO UPDATE SET month = excluded.month",
                                (me_ym, existing["id"]),
                            )
                        results.append({"filename": filename, "status": "linked", "document_id": existing["id"]})
                    else:
                        where = None
                        if existing["movement_id"]:
                            mv = conn.execute("SELECT move_code FROM movements WHERE id = ?",
                                              (existing["movement_id"],)).fetchone()
                            where = mv["move_code"] if mv else None
                        elif existing_me:
                            where = f"Month End {existing_me['month']}"
                        results.append({"filename": filename, "status": "duplicate", "document_id": existing["id"],
                                        "existing_filename": existing["filename"], "linked_to": where})
                    continue
                target_folder = vault.folder_for_month_end(me_ym) if me_ym else vault.folder_for(movement)
                rel = vault.place_file(tmp, target_folder, filename)
                guessed = vault.guess_doc_type(filename)
                chosen_type = doc_type or ("Reconciliation" if me_ym and guessed == "Other" else guessed)
                with conn:
                    doc_id = _insert(conn, "documents", {
                        "movement_id": movement["id"] if movement else None,
                        "doc_type": chosen_type,
                        "filename": filename, "rel_path": rel, "sha256": digest,
                    })
                    if movement:
                        _touch(conn, movement["id"])
                    if me_ym:
                        conn.execute(
                            "INSERT INTO month_end_docs (month, document_id) VALUES (?, ?)",
                            (me_ym, doc_id),
                        )
                results.append({"filename": filename, "status": "added", "document_id": doc_id, "rel_path": rel})
            finally:
                tmp.unlink(missing_ok=True)
    return {"results": results}


@app.put("/api/documents/{doc_id}")
def update_document(doc_id: int, payload: dict = Body(...)):
    has_me = "month_end" in payload
    raw_me = payload.get("month_end")
    clean_payload = {k: v for k, v in payload.items() if k != "month_end"}
    values = clean("documents", clean_payload)
    me_ym = _parse_month(raw_me)[0] if (has_me and raw_me not in (None, "")) else None
    if me_ym and values.get("movement_id") is not None:
        raise HTTPException(422, "Cannot link a document to both a movement and a month-end")
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
        old_me_row = conn.execute("SELECT month FROM month_end_docs WHERE document_id = ?", (doc_id,)).fetchone()
        old_me = old_me_row["month"] if old_me_row else None
        filed = conn.execute("SELECT tank_id FROM coas WHERE document_id = ?", (doc_id,)).fetchone()

        if has_me and me_ym:
            values["movement_id"] = None
            values["rel_path"] = vault.relocate(doc["rel_path"], vault.folder_for_month_end(me_ym))
        elif has_me and me_ym is None and old_me is not None and not values.get("movement_id"):
            folder = _coa_folder(filed["tank_id"]) if filed else vault.folder_for(None)
            values["rel_path"] = vault.relocate(doc["rel_path"], folder)
        elif "movement_id" in values and values["movement_id"] != doc["movement_id"]:
            movement = _movement_or_404(conn, values["movement_id"]) if values["movement_id"] else None
            # Unlinked from its movement, a tank's certificate goes back with the tank's others.
            folder = _coa_folder(filed["tank_id"]) if filed and not movement else vault.folder_for(movement)
            values["rel_path"] = vault.relocate(doc["rel_path"], folder)

        with conn:
            if values:
                _update(conn, "documents", doc_id, values)
            if has_me:
                if me_ym:
                    conn.execute(
                        "INSERT INTO month_end_docs (month, document_id) VALUES (?, ?) "
                        "ON CONFLICT(document_id) DO UPDATE SET month = excluded.month",
                        (me_ym, doc_id),
                    )
                else:
                    conn.execute("DELETE FROM month_end_docs WHERE document_id = ?", (doc_id,))
            elif values.get("movement_id") is not None and old_me is not None:
                conn.execute("DELETE FROM month_end_docs WHERE document_id = ?", (doc_id,))

            if "movement_id" in values and values["movement_id"] != doc["movement_id"] and doc["movement_id"] is not None:
                conn.execute("UPDATE delivery_units SET document_id = NULL WHERE document_id = ? AND movement_id = ?",
                             (doc_id, doc["movement_id"]))
            for mid in {doc["movement_id"], values.get("movement_id")} - {None}:
                _touch(conn, mid)
        out = _doc_or_404(conn, doc_id)
        cur_me = conn.execute("SELECT month FROM month_end_docs WHERE document_id = ?", (doc_id,)).fetchone()
        out["month_end"] = cur_me["month"] if cur_me else None
        return out


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int):
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
        unit_moves = [r["movement_id"] for r in conn.execute(
            "SELECT DISTINCT movement_id FROM delivery_units WHERE document_id = ?", (doc_id,))]
        with conn:
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            conn.execute("DELETE FROM coas WHERE document_id = ?", (doc_id,))
            conn.execute("DELETE FROM month_end_docs WHERE document_id = ?", (doc_id,))
            conn.execute("UPDATE delivery_units SET document_id = NULL WHERE document_id = ?", (doc_id,))
            for mid in ({doc["movement_id"], *unit_moves} - {None}):
                _touch(conn, mid)
    vault.remove_file(doc["rel_path"])
    return {"deleted": doc_id}


INLINE_TYPES = (".pdf", ".txt", ".png", ".jpg", ".jpeg", ".gif")


@app.get("/api/documents/{doc_id}/file")
def document_file(doc_id: int):
    """The file itself, for a browser on another PC ("Open" on the host PC launches it there instead)."""
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
    try:
        path = vault.abs_path(doc["rel_path"])
    except ValueError:
        raise HTTPException(404, "The document's path is outside the document vault") from None
    if not path.is_file():
        msg = (
            "The file is missing from server storage"
            if server_mode()
            else "The file is not on the host PC (OneDrive may not have downloaded it yet)"
        )
        raise HTTPException(404, msg)
    inline = path.suffix.lower() in INLINE_TYPES
    return FileResponse(path, filename=doc["filename"], content_disposition_type="inline" if inline else "attachment")


@app.post("/api/documents/{doc_id}/open")
def open_document(doc_id: int):
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
    try:
        vault.open_native(doc["rel_path"])
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"ok": True}


@app.post("/api/documents/{doc_id}/reveal")
def reveal_document(doc_id: int):
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
    vault.reveal(doc["rel_path"])
    return {"ok": True}


@app.post("/api/documents/{doc_id}/copy")
def copy_document(doc_id: int):
    """Put the document file onto the host PC's Windows clipboard (CF_HDROP) so Ctrl+V pastes it into Outlook."""
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
    try:
        copied = vault.copy_file_to_clipboard(doc["rel_path"], doc["filename"])
    except ValueError:
        raise HTTPException(404, "The document's path is outside the document vault") from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    except OSError as exc:
        raise HTTPException(500, f"Could not copy file to the Windows clipboard: {exc}") from None
    return {"ok": True, "filename": copied.name}


@app.post("/api/documents/auto-match")
def auto_match():
    with db.session() as conn:
        ds = domain.load(conn)
    index = vault.build_index(ds)
    return {"results": [vault.match_document(d, ds, index) for d in ds.unassigned_docs]}


# --------------------------------------------------------------------------- certificates of analysis

def _coa_folder(tank_id) -> str:
    return f"Documents/COA/{vault.sanitize(tank_id) if tank_id else '_No tank'}"


def _coa_text(doc: dict):
    """(text, sent, sender, problem) for a filed certificate: PDF / email text, or spreadsheet cells."""
    try:
        message = _message_for(doc)
    except mailread.Unreadable as exc:
        return "", None, "", str(exc)
    if message is not None:
        return message.full_text(), (message.sent if message.is_mail else None), message.sender_email, None
    try:
        return vault.extract_text(vault.abs_path(doc["rel_path"])), None, "", None
    except ValueError:
        return "", None, "", "The document's path is outside the document vault."


def _coa_view(row: dict, t: date) -> dict:
    out = dict(row)
    out["specs"] = json.loads(row["specs"] or "[]")
    out["age_days"] = (t - domain.parse_date(row["sample_date"])).days
    return out


def _movements_for_coa(ds: domain.Dataset) -> list[dict]:
    out = []
    for mid, m in sorted(ds.movements.items(), key=lambda kv: (kv[1]["move_date"], kv[0]), reverse=True):
        m_deals = ds.deals.get(mid, [])
        cps = list(dict.fromkeys(d["counterparty"] for d in m_deals if d.get("counterparty")))
        grades = list(dict.fromkeys(d["grade"] for d in m_deals if d.get("grade")))
        sides = list(dict.fromkeys(d["side"] for d in m_deals if d.get("side") and d["side"] != "INTERNAL"))
        out.append({
            "id": mid,
            "move_code": m["move_code"],
            "move_date": m["move_date"],
            "movement_type": m["movement_type"],
            "transport": m.get("transport") or "",
            "location": m["location"],
            "description": (m.get("description") or "").split("\n")[0],
            "counterparty": " / ".join(cps),
            "grade": "/".join(grades),
            "side": "/".join(sides),
            "units": [{"id": u["id"], "name": u["name"], "unit_type": u["unit_type"]} for u in ds.units.get(mid, [])],
        })
    return out


@app.get("/api/coas")
def list_coas():
    """Every filed certificate (newest first), the latest one per tank, delivery vessel/barge COAs, and COA files waiting."""
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
        rows = [dict(r) for r in conn.execute(
            "SELECT c.*, d.filename, d.doc_type, d.movement_id, d.added_at FROM coas c "
            "JOIN documents d ON d.id = c.document_id ORDER BY c.sample_date DESC, c.id DESC")]
        waiting = [dict(r) for r in conn.execute(
            f"SELECT id, filename, doc_type, movement_id, added_at FROM documents WHERE doc_type IN {db._in(coa.COA_DOC_TYPES)} "
            "AND id NOT IN (SELECT document_id FROM coas) "
            "AND id NOT IN (SELECT document_id FROM delivery_units WHERE document_id IS NOT NULL) "
            "ORDER BY added_at DESC, id DESC")]
    code = lambda mid: ds.movements[mid]["move_code"] if mid in ds.movements else None  # noqa: E731
    coas, latest, counts = [], {}, {}
    for row in rows:
        view = _coa_view(row, t)
        view["move_code"] = code(row["movement_id"])
        tank_id = row["tank_id"]
        view["latest"] = bool(tank_id) and tank_id not in latest
        if tank_id:
            counts[tank_id] = counts.get(tank_id, 0) + 1
            if view["latest"]:
                # What has come into the tank since: the reason a certificate stops describing it.
                view["since"] = coa.received_since(ds, tank_id, row["sample_date"], t)
                latest[tank_id] = view
        coas.append(view)
    for d in waiting:
        d["move_code"] = code(d["movement_id"])

    unit_records = export_xlsx.domain_unit_records(ds)
    unit_records.sort(key=lambda r: (r["effective_date"], r["move_date"], r["id"]), reverse=True)

    return {
        "today": t.isoformat(),
        "catalog": coa.CATALOG,
        "tanks": [{"id": tk["id"], "grade": tk["grade"], "latest": latest.get(tk["id"]), "count": counts.get(tk["id"], 0)}
                  for tk in ds.tanks],
        "coas": coas,
        "waiting": waiting,
        "delivery_units": unit_records,
        "movements": _movements_for_coa(ds),
    }


@app.get("/api/coas/read/{document_id}")
def read_coa(document_id: int):
    """What the file says: tank, date and specs for the user to check. Nothing is written."""
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
        doc = _doc_or_404(conn, document_id)
        existing = conn.execute("SELECT * FROM coas WHERE document_id = ?", (document_id,)).fetchone()
        tank_ids = [tk["id"] for tk in ds.tanks]
    text, sent, sender, problem = _coa_text(doc)
    return {
        "document": {k: doc[k] for k in ("id", "filename", "doc_type", "movement_id")},
        "existing": _coa_view(dict(existing), t) if existing else None,
        "problem": problem,
        "catalog": coa.CATALOG,
        "movements": _movements_for_coa(ds),
        **coa.propose(doc["filename"], text, tank_ids, t, sent, sender),
    }


def _specs_mode(payload):
    mode = payload.get("specs_mode", "auto")
    if mode not in ("auto", "revision", "replace"):
        raise HTTPException(422, "specs_mode must be auto, revision or replace")
    return mode


def _revised_lab_specs(reports, incoming, doc_id, mode, *, editing=False):
    """Carry matching sample rows, never merely a tank/hull's last chemistry.

    An ordinary edit of the same certificate is a full list (deletions are intentional).
    A new file/re-read can supply only some tests; each retained row keeps its own source document.
    """
    if mode == "replace" or not incoming:
        return incoming
    own_rows = [s for s in incoming if not s.get("source_document_id") or s["source_document_id"] == doc_id]
    samples = {}
    for s in own_rows:
        if s.get("sample_id"):
            rev = coa._revision_order(s.get("coa_revision", ""))
            samples.setdefault(s["sample_id"], []).append(rev)
    inherited = []
    for report in reports:
        old_doc = report["document_id"]
        same_doc = doc_id is not None and doc_id == old_doc
        old = json.loads(report["specs"] or "[]")
        for s in old:
            sid = s.get("sample_id")
            revs = samples.get(sid, [])
            prev = coa._revision_order(s.get("coa_revision", ""))
            known = [r for r in revs if prev and r and prev[0] == r[0]]
            if same_doc and mode == "revision":
                # Identified draws cannot bleed into a different draw from a combined report.
                eligible = (not samples and not sid) or sid in samples
            elif editing and same_doc:
                # A higher-numbered report attached to this document is a revision; ordinary manual edits are not.
                eligible = bool(known and max(known) > prev)
            else:
                # Same lab and physical scope checked by caller. Across files require a sample ID.
                eligible = sid in samples and (mode == "revision" or not known or max(known) >= prev)
            if eligible:
                inherited.append({**s, **({"source_document_id": s.get("source_document_id") or old_doc} if old_doc else {})})
    if not inherited:
        return incoming
    # One physical sample can have several preceding reports. Fold in revision order so protected
    # overrides and genuinely newer measurements have the merge utility's normal precedence.
    inherited.sort(key=lambda s: coa._revision_order(s.get("coa_revision", "")) or ("",))
    try:
        old = []
        for reading in inherited:
            old = coa.merge_revised_specs(old, [reading])
        new = [{**s, **({"source_document_id": s.get("source_document_id") or doc_id} if doc_id else {})} for s in incoming]
        return coa.merge_revised_specs(old, new)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.post("/api/coas")
def save_coa(payload: dict = Body(...)):
    """File a document as a tank's certificate (or change one already filed): tank, date, lab, specs, and optional movement link."""
    try:
        document_id = int(payload.get("document_id"))
    except (TypeError, ValueError):
        raise HTTPException(422, "document_id is required") from None
    mode = _specs_mode(payload)
    tank_id = payload.get("tank_id") or None
    has_movement_id = "movement_id" in payload
    target_mid = None
    if has_movement_id and payload.get("movement_id") not in (None, ""):
        try:
            target_mid = int(payload["movement_id"])
        except (TypeError, ValueError):
            raise HTTPException(422, "movement_id must be an integer or null") from None
    try:
        sample_date = date.fromisoformat(str(payload.get("sample_date") or ""))
    except ValueError:
        raise HTTPException(422, "Enter the date the sample was taken") from None
    if sample_date > today() + timedelta(days=1):
        raise HTTPException(422, "The sample date is in the future")
    try:
        specs = coa.clean_specs(payload.get("specs") or [])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    values = {
        "tank_id": tank_id, "sample_date": sample_date.isoformat(),
        "lab": " ".join(str(payload.get("lab") or "").split())[:60] or None,
        "notes": (str(payload.get("notes") or "").strip()[:2000] or None),
        "specs": json.dumps(specs, ensure_ascii=False),
        **_stamp(),
    }
    with db.session() as conn:
        _check_tank(conn, tank_id)
        with _writing(conn):
            doc = _doc_or_404(conn, document_id)
            old_mid = doc["movement_id"]
            target_m = _movement_or_404(conn, target_mid) if (has_movement_id and target_mid is not None) else None
            existing = conn.execute("SELECT * FROM coas WHERE document_id = ?", (document_id,)).fetchone()
            if tank_id and values["lab"] and mode != "replace":
                scope = (tank_id, values["sample_date"], values["lab"].strip())
                if existing:
                    reports = [existing] if (existing["tank_id"], existing["sample_date"], (existing["lab"] or "").strip().casefold()) == (
                        tank_id, values["sample_date"], scope[2].casefold()) else []
                else:
                    reports = conn.execute("SELECT document_id,specs FROM coas WHERE tank_id=? AND sample_date=? "
                                           "AND TRIM(lab)=? COLLATE NOCASE ORDER BY id", scope)
                values["specs"] = json.dumps(_revised_lab_specs(reports, specs, document_id, mode, editing=bool(existing)), ensure_ascii=False)
            if existing:
                _update(conn, "coas", existing["id"], values)
                coa_id = existing["id"]
            else:
                coa_id = _insert(conn, "coas", {"document_id": document_id, **values})

            if has_movement_id and target_mid != old_mid:
                folder = vault.folder_for(target_m) if target_m else _coa_folder(tank_id)
                changes = {
                    "movement_id": target_mid,
                    "rel_path": vault.relocate(doc["rel_path"], folder),
                }
                if not target_m and doc["doc_type"] not in coa.COA_DOC_TYPES:
                    changes["doc_type"] = "COA"
                _update(conn, "documents", document_id, changes)
                if old_mid is not None:
                    conn.execute(
                        "UPDATE delivery_units SET document_id = NULL WHERE document_id = ? AND movement_id = ?",
                        (document_id, old_mid),
                    )
                for mid_touch in ({old_mid, target_mid} - {None}):
                    _touch(conn, mid_touch)
            elif doc["movement_id"] is None:
                # Not on a movement: keep it with the tank's other certificates instead of _Unassigned.
                changes = {"rel_path": vault.relocate(doc["rel_path"], _coa_folder(tank_id))}
                if doc["doc_type"] not in coa.COA_DOC_TYPES:
                    changes["doc_type"] = "COA"
                _update(conn, "documents", document_id, changes)
        row = conn.execute("SELECT c.*, d.filename, d.doc_type, d.movement_id, d.added_at FROM coas c "
                           "JOIN documents d ON d.id = c.document_id WHERE c.id = ?", (coa_id,)).fetchone()
        view = _coa_view(dict(row), today())
        if row["movement_id"]:
            mv = conn.execute("SELECT move_code FROM movements WHERE id = ?", (row["movement_id"],)).fetchone()
            view["move_code"] = mv["move_code"] if mv else None
        else:
            view["move_code"] = None
        return view


@app.delete("/api/coas/{coa_id}")
def delete_coa(coa_id: int):
    """Remove a certificate from the COAs tab. Its file goes too, unless it is also filed on a movement."""
    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM coas WHERE id = ?", (coa_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Certificate {coa_id} not found")
            doc = conn.execute("SELECT * FROM documents WHERE id = ?", (row["document_id"],)).fetchone()
            conn.execute("DELETE FROM coas WHERE id = ?", (coa_id,))
            file_kept = bool(doc and doc["movement_id"])
            if doc and not file_kept:
                conn.execute("DELETE FROM documents WHERE id = ?", (doc["id"],))
    if doc and not file_kept:
        vault.remove_file(doc["rel_path"])
    return {"deleted": coa_id, "file_kept": file_kept}


# --------------------------------------------------------------------------- per-delivery vessels & barges (delivery_units)

def _unit_or_404(conn, unit_id: int) -> dict:
    row = conn.execute("SELECT * FROM delivery_units WHERE id = ?", (unit_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"Delivery unit {unit_id} not found")
    return dict(row)


def _joined_unit_names(conn, movement_id: int) -> str:
    rows = conn.execute(
        "SELECT name FROM delivery_units WHERE movement_id = ? ORDER BY sort_order, id",
        (movement_id,),
    ).fetchall()
    seen: set[str] = set()
    names: list[str] = []
    for r in rows:
        nm = " ".join(str(r["name"] or "").split())
        if not nm or nm.upper() in ("TBN", "TBD"):
            continue
        if nm.upper() not in seen:
            seen.add(nm.upper())
            names.append(nm)
    return " / ".join(names)


def _sync_movement_transport(conn, movement_id: int, previous_joined: str) -> None:
    """Keep movements.transport in step with its vessel/barge units unless a custom transport string was typed."""
    m = conn.execute("SELECT transport FROM movements WHERE id = ?", (movement_id,)).fetchone()
    if not m:
        return
    cur = " ".join(str(m["transport"] or "").split())
    new_joined = _joined_unit_names(conn, movement_id)
    if new_joined:
        if not cur or cur.upper() in ("TBN", "TBD") or (previous_joined and cur == previous_joined):
            conn.execute("UPDATE movements SET transport = ? WHERE id = ?", (new_joined, movement_id))
    elif previous_joined and cur == previous_joined:
        conn.execute("UPDATE movements SET transport = NULL WHERE id = ?", (movement_id,))


def _attach_unit_document(conn, doc_id: int | None, movement: dict, moving_unit_id: int | None = None) -> None:
    """Ensure a certificate attached to a vessel/barge exists and is filed on the target delivery's movement."""
    if doc_id is None:
        return
    doc = _doc_or_404(conn, doc_id)
    old_doc_mid = doc["movement_id"]
    if old_doc_mid == movement["id"]:
        return
    if old_doc_mid is not None:
        # Only leave the file on old_doc_mid if another delivery_unit on old_doc_mid still shares this certificate
        still_used = conn.execute(
            "SELECT COUNT(*) FROM delivery_units WHERE document_id = ? AND movement_id = ? AND (? IS NULL OR id != ?)",
            (doc_id, old_doc_mid, moving_unit_id, moving_unit_id),
        ).fetchone()[0]
        if still_used > 0:
            return
    changes: dict = {
        "movement_id": movement["id"],
        "rel_path": vault.relocate(doc["rel_path"], vault.folder_for(movement)),
    }
    if doc["doc_type"] == "Other":
        changes["doc_type"] = "COA"
    _update(conn, "documents", doc_id, changes)
    if old_doc_mid is not None:
        _touch(conn, old_doc_mid)


def _validate_unit_sample_date(sample_date: str | None) -> None:
    if sample_date and date.fromisoformat(sample_date) > today() + timedelta(days=1):
        raise HTTPException(422, "The sample date is in the future")


@app.get("/api/delivery-units/read/{document_id}")
def read_delivery_unit_coa(document_id: int, movement_id: int | None = None):
    """Read a COA/COQ/report file and propose vessel/barge name, volume, sample date, lab and specs."""
    t = today()
    with db.session() as conn:
        doc = _doc_or_404(conn, document_id)
        eff_mid = movement_id if movement_id is not None else doc["movement_id"]
        known: list[str] = []
        move_info = None
        if eff_mid is not None:
            mv = conn.execute("SELECT * FROM movements WHERE id = ?", (eff_mid,)).fetchone()
            if mv:
                move_info = dict(mv)
                u_rows = conn.execute(
                    "SELECT id, name, unit_type FROM delivery_units WHERE movement_id = ? ORDER BY sort_order, id",
                    (eff_mid,),
                ).fetchall()
                known.extend(r["name"] for r in u_rows if r["name"])
                known.extend(coa.split_transport_names(mv["transport"]))
        all_known = [r["name"] for r in conn.execute("SELECT DISTINCT name FROM delivery_units WHERE name IS NOT NULL")]
        for n in all_known:
            if n not in known:
                known.append(n)
        tank_ids = [r["id"] for r in conn.execute("SELECT id FROM tanks ORDER BY sort_order")]
        existing_units = [dict(r) for r in conn.execute(
            "SELECT * FROM delivery_units WHERE document_id = ? ORDER BY id", (document_id,))]
    text, sent, sender, problem = _coa_text(doc)
    proposed = coa.propose_unit(doc["filename"], text, tank_ids, t, sent=sent, sender=sender, known_units=known)
    if move_info and not proposed.get("unit_name"):
        cands = coa.split_transport_names(move_info.get("transport"))
        if len(cands) == 1:
            proposed["unit_name"] = cands[0]
    if move_info and not proposed.get("unit_name"):
        proposed["unit_type"] = default_unit_type(move_info["movement_type"])
    return {
        "document": {k: doc[k] for k in ("id", "filename", "doc_type", "movement_id")},
        "movement_id": eff_mid,
        "existing_units": [
            {**u, "specs": json.loads(u["specs"] or "[]")}
            for u in existing_units
        ],
        "problem": problem,
        "catalog": coa.CATALOG,
        **proposed,
    }


def _unit_revision_specs(old, values, specs, mode):
    doc = values.get("document_id", old["document_id"])
    sample_date = values.get("sample_date", old["sample_date"])
    lab = (values.get("lab", old["lab"]) or "").strip().casefold()
    same_lab = lab == (old["lab"] or "").strip().casefold()
    if (mode == "replace" or sample_date != old["sample_date"] or not same_lab or
            (doc != old["document_id"] and not lab)):
        return specs
    return _revised_lab_specs([old], specs, doc, mode, editing=True)


@app.post("/api/movements/{movement_id}/units")
def create_delivery_unit(movement_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    mode = _specs_mode(payload)
    payload.pop("specs_mode", None)
    raw_specs = payload.pop("specs", None)
    multi_names = payload.pop("names", None)
    try:
        specs = coa.clean_specs(raw_specs or [])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    with db.session() as conn:
        with _writing(conn):
            m = _movement_or_404(conn, movement_id)
            payload.setdefault("unit_type", default_unit_type(m["movement_type"]))
            if multi_names and isinstance(multi_names, list):
                clean_list = [" ".join(str(x).split())[:80] for x in multi_names if str(x or "").strip()]
            else:
                clean_list = []
            if clean_list and "name" not in payload:
                payload["name"] = clean_list[0]
            values = clean("delivery_units", payload, required=("unit_type", "name"))
            values["name"] = " ".join(values["name"].split())[:80]
            if values.get("lab"):
                values["lab"] = " ".join(values["lab"].split())[:60]
            _validate_unit_sample_date(values.get("sample_date"))
            prev_joined = _joined_unit_names(conn, movement_id)
            _attach_unit_document(conn, values.get("document_id"), m)
            specs_str = json.dumps(specs, ensure_ascii=False)
            stamp = _stamp()

            if len(clean_list) >= 2:
                # Multi-barge composite COA: update matching hull names on this delivery and create any missing ones
                from . import quality_evidence
                existing_by_name = {r["name"].strip().upper(): r for r in conn.execute(
                    "SELECT * FROM delivery_units WHERE movement_id = ?", (movement_id,))
                    if r["name"] and not quality_evidence.predicted(dict(r))}
                per_vol = round(values["volume_bbl"] / len(clean_list), 2) if values.get("volume_bbl") else None
                next_order = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) FROM delivery_units WHERE movement_id = ?",
                    (movement_id,),
                ).fetchone()[0]
                for idx, nm in enumerate(clean_list, start=1):
                    old = existing_by_name.get(nm.upper())
                    if old:
                        patch = {
                            "unit_type": values["unit_type"],
                            **{k: values[k] for k in ("sample_date", "lab", "document_id") if k in values},
                            **stamp,
                        }
                        if raw_specs is not None or ("document_id" in values and old["document_id"] != values["document_id"]):
                            patch["specs"] = json.dumps(_unit_revision_specs(old, values, specs, mode), ensure_ascii=False)
                        if per_vol is not None:
                            patch["volume_bbl"] = per_vol
                        if values.get("notes"):
                            patch["notes"] = values["notes"]
                        _update(conn, "delivery_units", old["id"], patch)
                    else:
                        _insert(conn, "delivery_units", {
                            "movement_id": movement_id,
                            "unit_type": values["unit_type"],
                            "name": nm,
                            "volume_bbl": per_vol,
                            "sample_date": values.get("sample_date"),
                            "lab": values.get("lab"),
                            "document_id": values.get("document_id"),
                            "notes": values.get("notes"),
                            "specs": specs_str,
                            "sort_order": next_order + idx,
                            **stamp,
                        })
            else:
                if "sort_order" not in values or values["sort_order"] is None:
                    values["sort_order"] = conn.execute(
                        "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM delivery_units WHERE movement_id = ?",
                        (movement_id,),
                    ).fetchone()[0]
                values["movement_id"] = movement_id
                values["specs"] = specs_str
                values.update(stamp)
                _insert(conn, "delivery_units", values)

            _sync_movement_transport(conn, movement_id, prev_joined)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.post("/api/movements/{movement_id}/units/from-transport")
def seed_units_from_transport(movement_id: int):
    """Create vessel/barge objects from the names already typed in the movement's Transport field."""
    with db.session() as conn:
        with _writing(conn):
            m = _movement_or_404(conn, movement_id)
            names = coa.split_transport_names(m.get("transport"))
            if not names:
                raise HTTPException(422, "Enter a vessel or barge name in Transport first (not TBN)")
            existing = {
                r["name"].strip().upper()
                for r in conn.execute("SELECT name FROM delivery_units WHERE movement_id = ?", (movement_id,))
                if r["name"]
            }
            to_add = [n for n in names if n.upper() not in existing]
            if not to_add:
                return movement_detail(conn, movement_id)

            ds = domain.load(conn)
            tank_bbl = sum(abs(domain.effective_bbl(l)) for l in ds.legs.get(movement_id, []))
            deal_bbls = [domain.deal_bbl(d) for d in ds.deals.get(movement_id, []) if domain.deal_bbl(d) is not None]
            total_bbl = tank_bbl if tank_bbl > 0 else (max(deal_bbls) if deal_bbls else None)
            per_unit_bbl = round(total_bbl / len(to_add), 2) if (not existing and total_bbl and len(to_add) >= 1) else None

            default_type = default_unit_type(m["movement_type"])
            next_order = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) FROM delivery_units WHERE movement_id = ?",
                (movement_id,),
            ).fetchone()[0]
            prev_joined = _joined_unit_names(conn, movement_id)
            for idx, nm in enumerate(to_add, start=1):
                unit_type = "VESSEL" if re.search(r"\b(?:M/?T|M/?V)\b", nm, re.I) else default_type
                _insert(conn, "delivery_units", {
                    "movement_id": movement_id,
                    "unit_type": unit_type,
                    "name": nm[:80],
                    "volume_bbl": per_unit_bbl,
                    "specs": "[]",
                    "sort_order": next_order + idx,
                    **_stamp(),
                })
            _sync_movement_transport(conn, movement_id, prev_joined)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.put("/api/delivery-units/{unit_id}")
def update_delivery_unit(unit_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    mode = _specs_mode(payload)
    payload.pop("specs_mode", None)
    was = payload.pop("_was", None)
    has_specs = "specs" in payload
    raw_specs = payload.pop("specs", None)
    specs_json = None
    if has_specs:
        try:
            specs_json = json.dumps(coa.clean_specs(raw_specs or []), ensure_ascii=False)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    values = clean("delivery_units", payload)
    if "name" in values and values["name"] is not None:
        values["name"] = " ".join(values["name"].split())[:80]
    if "lab" in values and values["lab"] is not None:
        values["lab"] = " ".join(values["lab"].split())[:60]
    if "sample_date" in values:
        _validate_unit_sample_date(values["sample_date"])

    with db.session() as conn:
        with _writing(conn):
            row = _unit_or_404(conn, unit_id)
            old_mid = row["movement_id"]
            old_m = _movement_or_404(conn, old_mid)
            _guard("delivery_units", row, values, was, old_m)
            new_mid = values.get("movement_id", old_mid)
            moving = new_mid != old_mid
            target_m = _movement_or_404(conn, new_mid) if moving else old_m

            old_prev_joined = _joined_unit_names(conn, old_mid)
            new_prev_joined = _joined_unit_names(conn, new_mid) if moving else old_prev_joined

            if moving and "sort_order" not in values:
                values["sort_order"] = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM delivery_units WHERE movement_id = ?",
                    (new_mid,),
                ).fetchone()[0]

            eff_doc_id = values["document_id"] if "document_id" in values else row["document_id"]
            if eff_doc_id is not None and (moving or "document_id" in values):
                _attach_unit_document(conn, eff_doc_id, target_m, moving_unit_id=unit_id)

            if specs_json is not None:
                values["specs"] = specs_json if moving else json.dumps(
                    _unit_revision_specs(row, values, json.loads(specs_json), mode), ensure_ascii=False)
            values.update(_stamp())
            _update(conn, "delivery_units", unit_id, values)
            _sync_movement_transport(conn, old_mid, old_prev_joined)
            _touch(conn, old_mid)
            if moving:
                _sync_movement_transport(conn, new_mid, new_prev_joined)
                _touch(conn, new_mid)
        return movement_detail(conn, new_mid)


@app.delete("/api/delivery-units/{unit_id}")
def delete_delivery_unit(unit_id: int):
    with db.session() as conn:
        with _writing(conn):
            row = _unit_or_404(conn, unit_id)
            mid = row["movement_id"]
            prev_joined = _joined_unit_names(conn, mid)
            conn.execute("DELETE FROM delivery_units WHERE id = ?", (unit_id,))
            _sync_movement_transport(conn, mid, prev_joined)
            _touch(conn, mid)
        return movement_detail(conn, mid)


@app.post("/api/movements/{movement_id}/units/order")
def order_delivery_units(movement_id: int, payload: dict = Body(...)):
    try:
        order = [int(x) for x in payload.get("order") or []]
    except (TypeError, ValueError):
        raise HTTPException(422, "'order', a list of unit ids, is required") from None
    with db.session() as conn:
        with _writing(conn):
            _movement_or_404(conn, movement_id)
            current = [r["id"] for r in conn.execute(
                "SELECT id FROM delivery_units WHERE movement_id = ? ORDER BY sort_order, id", (movement_id,))]
            if set(order) != set(current) or len(order) != len(current):
                raise HTTPException(409, "The units on this movement have changed. Look again, then reorder.")
            prev_joined = _joined_unit_names(conn, movement_id)
            for position, uid in enumerate(order, start=1):
                conn.execute("UPDATE delivery_units SET sort_order = ? WHERE id = ?", (position, uid))
            _sync_movement_transport(conn, movement_id, prev_joined)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


def _filter_unit_records(
    records: list[dict],
    q: str = "",
    counterparty: str = "",
    grade: str = "",
    side: str = "",
    unit_type: str = "",
    date_from: str = "",
    date_to: str = "",
    only_with_specs: bool = False,
) -> tuple[list[dict], str]:
    q_norm = q.strip().lower()
    cp_norm = counterparty.strip().lower()
    grade_norm = grade.strip().upper()
    side_norm = side.strip().upper()
    type_norm = unit_type.strip().upper()
    d_from = date_from.strip()[:10]
    d_to = date_to.strip()[:10]

    out = []
    for r in records:
        if only_with_specs and not r.get("specs"):
            continue
        if cp_norm and not any(cp_norm in c.lower() for c in r.get("counterparties", [])) and cp_norm not in (r.get("description") or "").lower():
            continue
        if grade_norm and grade_norm not in [g.upper() for g in r.get("grades", [])]:
            continue
        if side_norm and side_norm not in [s.upper() for s in r.get("sides", [])]:
            continue
        if type_norm and r.get("unit_type", "").upper() != type_norm:
            continue
        eff = r.get("effective_date") or r.get("move_date") or ""
        if d_from and eff < d_from:
            continue
        if d_to and eff > d_to:
            continue
        if q_norm:
            hay = " ".join([
                r.get("name") or "",
                r.get("counterparty") or "",
                r.get("move_code") or "",
                r.get("trade_number") or "",
                " ".join(r.get("term_stems") or []),
                r.get("grade") or "",
                r.get("location") or "",
                r.get("description") or "",
                r.get("lab") or "",
                r.get("notes") or "",
            ]).lower()
            if not all(tok in hay for tok in q_norm.split()):
                continue
        out.append(r)

    parts = []
    if counterparty.strip():
        parts.append(f"Counterparty: {counterparty.strip()}")
    if grade_norm:
        parts.append(f"Grade: {grade_norm}")
    if side_norm:
        parts.append(f"Side: {side_norm}")
    if type_norm:
        parts.append(f"Carrier: {type_norm}")
    if d_from or d_to:
        parts.append(f"Dates: {d_from or 'start'} to {d_to or 'latest'}")
    if q.strip():
        parts.append(f"Search: '{q.strip()}'")
    return out, " · ".join(parts)


@app.get("/api/delivery-units")
def query_delivery_units(
    q: str = "",
    counterparty: str = "",
    grade: str = "",
    side: str = "",
    unit_type: str = "",
    date_from: str = "",
    date_to: str = "",
    only_with_specs: bool = False,
):
    with db.session() as conn:
        ds = domain.load(conn)
    records = export_xlsx.domain_unit_records(ds)
    filtered, label = _filter_unit_records(
        records, q=q, counterparty=counterparty, grade=grade, side=side,
        unit_type=unit_type, date_from=date_from, date_to=date_to, only_with_specs=only_with_specs,
    )
    filtered.sort(key=lambda r: (r["effective_date"], r["move_date"], r["id"]), reverse=True)
    return {
        "units": filtered,
        "summary": coa.composite_summary(filtered),
        "filter_label": label,
    }


@app.get("/api/delivery-units/export")
def export_delivery_units_xlsx(
    q: str = "",
    counterparty: str = "",
    grade: str = "",
    side: str = "",
    unit_type: str = "",
    date_from: str = "",
    date_to: str = "",
    only_with_specs: bool = False,
):
    """Download an unlocked, analyst-ready Excel Cargo Quality Tracking Sheet for the matching vessels/barges."""
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
    records = export_xlsx.domain_unit_records(ds)
    filtered, label = _filter_unit_records(
        records, q=q, counterparty=counterparty, grade=grade, side=side,
        unit_type=unit_type, date_from=date_from, date_to=date_to, only_with_specs=only_with_specs,
    )
    summary = coa.composite_summary(filtered)
    xlsx_bytes = export_xlsx.build_quality_tracking_workbook(filtered, summary, filter_label=label)

    slug_src = counterparty.strip() or q.strip() or grade.strip() or "All_Deliveries"
    slug = re.sub(r"[^A-Za-z0-9]+", "_", slug_src).strip("_")[:32] or "Deliveries"
    filename = f"Quality_Tracking_{slug}_{t.isoformat()}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# --------------------------------------------------------------------------- reading emails

_parsed_mail: dict[str, mailread.Message] = {}  # by content hash; a dialog reads the same file several times


def _message_for(doc: dict) -> mailread.Message | None:
    """The parsed email behind a document, or None when the file type is not one that is read."""
    cached = _parsed_mail.get(doc["sha256"])
    if cached is not None:
        return cached
    try:
        path = vault.abs_path(doc["rel_path"])
    except ValueError:
        raise mailread.Unreadable("The document's path is outside the document vault.") from None
    if not path.exists():
        msg = (
            "The file is missing from server storage."
            if server_mode()
            else "The file is not on this PC (OneDrive may not have downloaded it yet)."
        )
        raise mailread.Unreadable(msg)
    message = mailread.read(path)
    if message is None:
        return None
    if not message.is_mail:
        message.subject = Path(doc["filename"]).stem
    while len(_parsed_mail) >= 12:
        _parsed_mail.pop(next(iter(_parsed_mail)))
    _parsed_mail[doc["sha256"]] = message
    return message


def _movement_choice(value):
    if value in (None, "", "auto"):
        return None
    if value == "new":
        return "new"
    try:
        return int(value)
    except (TypeError, ValueError):
        raise HTTPException(422, f"Invalid movement {value!r}") from None


def _doc_plan(conn, doc, p, movement):
    """Compare against raw values, not formatted dates/quantities. Preserve deliberate keep choices."""
    ref = ir.document(doc, movement)
    if not movement:
        return [c.public() for c in p.changes], [], []
    changes = []
    for c in p.changes:
        snapshot, overwrites = [], False
        for op in c.ops:
            action = op[0]
            if action == "movement":
                row, fields = movement, op[1]
            elif action in ("deal_update", "leg_update", "leg_delete"):
                table = "deal_legs" if action == "deal_update" else "tank_legs"
                row = dict(conn.execute(f"SELECT * FROM {table} WHERE id=?", (op[1],)).fetchone())
                fields = op[2] if action != "leg_delete" else dict.fromkeys(row)
            else:
                continue
            for k, v in fields.items():
                snapshot.append((k, row.get(k)))
                if (row.get(k) not in (None, "", v) and k != "stage" and
                        not (k == "contract_unit" and row.get("contract_qty") is None)):
                    overwrites = True
        entry = ir.item(ref, c.id, c.label, c.before, c.after, [doc["sha256"], p.kind, c.ops, snapshot])
        if not ir.kept(conn, entry):
            changes.append({**c.public(), **entry, "checked": c.checked and not overwrites,
                            "conflict": overwrites, "kind": p.kind})
    fills, conflicts = ir.reconcile(conn, ref, movement, p.milestones, write=False)
    return changes, fills, conflicts


@app.get("/api/documents/{doc_id}/read")
def read_document(doc_id: int, movement_id: str | None = None, kind: str | None = None):
    """Read a filed email and say what it would change. Nothing is written."""
    choice = _movement_choice(movement_id)
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
        try:
            message = _message_for(doc)
        except mailread.Unreadable as exc:
            return {"readable": False, "reason": str(exc), "document": doc}
        if message is None:
            return {"readable": False, "reason": "Only .msg, .eml, .pdf and .txt files are read.", "document": doc}
        ds = domain.load(conn)
        p = intake.propose(message, ds, kind=kind, choice=choice, linked_id=doc["movement_id"], today=today())
        target = ds.movements.get(p.movement_id) if p.mode == "existing" else None
        changes, fills, conflicts = _doc_plan(conn, doc, p, target)
        integration = ir.result()
        if target and target["id"] == doc["movement_id"]:
            ir.linked(conn, integration, ir.document(doc, target))
            integration["review"] = [c for c in changes if c.get("conflict")] + [{**e, "kind": p.kind} for e in conflicts]
    doc_type = p.doc_type or doc["doc_type"]
    return {
        "readable": True,
        "document": doc,
        "kind": p.kind,
        "kinds": [[k, label] for k, label in intake.KIND_LABELS.items()],
        "mail": {
            "subject": message.subject,
            "from": " ".join(x for x in (message.sender_name, f"<{message.sender_email}>" if message.sender_email
                                         and message.sender_email != message.sender_name else "") if x),
            "sent": message.sent.isoformat(timespec="minutes") if message.sent else None,
            "attachments": [a.name for a in message.attachments],
            "is_mail": message.is_mail,
            "pages": message.pages,
        },
        "facts": p.facts,
        "doc_type": doc_type,
        "target": {
            "mode": p.mode,
            "movement_id": target["id"] if target else None,
            "move_code": target["move_code"] if target else None,
            "label": intake.movement_label(target) if target else None,
            "stage": target["stage"] if target else None,
            "reason": p.reason,
        },
        "candidates": p.candidates,
        "allow_new": p.allow_new,
        "new_movement": p.new_movement,
        "changes": changes,
        "milestones": {i["field"]: i["incoming"] for i in fills},
        "milestone_fills": fills,
        "milestone_review": conflicts,
        "integration": integration,
        "notes": p.notes,
        # Already filed where it belongs and nothing to change: the dialog has nothing to ask.
        "nothing_to_do": bool(target and not changes and not fills and not conflicts and doc["movement_id"] == target["id"]
                              and doc["doc_type"] == doc_type),
    }


def _apply_operation(conn, movement_id: int, op: tuple) -> None:
    action = op[0]
    if action == "movement":
        _update(conn, "movements", movement_id, clean("movements", dict(op[1])))
    elif action == "deal_insert":
        payload = dict(op[1])
        values = _deal_defaults(clean("deal_legs", payload, required=("side",)), None, payload)
        values["movement_id"] = movement_id
        _insert(conn, "deal_legs", values)
    elif action == "deal_update":
        row = conn.execute("SELECT * FROM deal_legs WHERE id = ? AND movement_id = ?", (op[1], movement_id)).fetchone()
        if not row:
            raise HTTPException(409, "The deal leg changed while the email was open — read it again")
        payload = dict(op[2])
        _update(conn, "deal_legs", op[1], _deal_defaults(clean("deal_legs", payload), dict(row), payload))
    elif action == "leg_insert":
        values = clean("tank_legs", dict(op[1]), required=("tank_id",))
        _check_tank(conn, values["tank_id"])
        values["movement_id"] = movement_id
        _insert(conn, "tank_legs", values)
    elif action == "leg_update":
        cur = conn.execute("SELECT 1 FROM tank_legs WHERE id = ? AND movement_id = ?", (op[1], movement_id)).fetchone()
        if not cur:
            raise HTTPException(409, "The tank leg changed while the email was open — read it again")
        _update(conn, "tank_legs", op[1], clean("tank_legs", dict(op[2])))
    elif action == "leg_delete":
        conn.execute("DELETE FROM tank_legs WHERE id = ? AND movement_id = ?", (op[1], movement_id))
    else:  # pragma: no cover - guards against a new operation being added in intake.py only
        raise HTTPException(500, f"Unknown operation {action!r}")


@app.post("/api/documents/{doc_id}/apply")
def apply_document(doc_id: int, payload: dict = Body(...)):
    """File the email on a movement and apply the changes the user ticked (none = file only)."""
    choice = _movement_choice(payload.get("movement_id"))
    selected = {str(c) for c in (payload.get("changes") or [])}
    doc_type = payload.get("doc_type") or None
    if doc_type and not lists.allowed("doc_types", doc_type):
        raise HTTPException(422, f"Invalid doc_type {doc_type!r}")
    if choice is None:
        raise HTTPException(422, "Pick the movement this email belongs to")
    with db.session() as conn, _writing(conn):
        doc = _doc_or_404(conn, doc_id)
        try:
            message = _message_for(doc)
        except mailread.Unreadable as exc:
            raise HTTPException(422, str(exc)) from None
        if message is None:
            raise HTTPException(422, "Only .msg, .eml, .pdf and .txt files are read")
        if (("expected_link" in payload or choice == "new") and payload.get("expected_link") != doc["movement_id"]
                and doc["movement_id"] != choice):
            raise HTTPException(409, "This document's link changed. Read it again before applying.")
        if isinstance(choice, int):
            _movement_or_404(conn, choice)
        ds = domain.load(conn)
        # Worked out again from the data as it is now; only the ids the user ticked are applied.
        p = intake.propose(message, ds, kind=payload.get("kind"), choice=choice, linked_id=doc["movement_id"],
                           today=today())
        if choice == "new" and p.kind == "recap" and not p.allow_new:
            raise HTTPException(409, "This trade is already on the schedule. Review the matching movement before filing.")
        applied, integration = [], ir.result()
        if p.mode in ("new", "existing"):
            if p.mode == "new":
                if not (p.allow_new and p.new_movement):
                    raise HTTPException(422, "This kind of email cannot create a movement")
                fields = {k: p.new_movement.get(k) for k in
                          ("move_date", "movement_type", "location", "description", "window_start", "window_end", "notes")}
                overrides = payload.get("new_movement") or {}
                fields.update({k: overrides[k] for k in ("move_date", "movement_type", "location", "description")
                               if k in overrides})
                fields["stage"] = "Booked"
                values = clean("movements", fields, required=("move_date", "movement_type", "location"))
                values["move_code"] = domain.next_move_code(conn, values["move_date"])
                movement_id = _insert(conn, "movements", values)
                todo = p.changes
            elif p.mode == "existing":
                movement_id = p.movement_id
                entries, fills, _ = _doc_plan(conn, doc, p, ds.movements[movement_id])
                offered = {e["id"]: e for e in entries}
                keep_tokens = set(payload.get("keep_tokens") or [])
                expected = payload.get("expected") or {}
                if any(k in expected and k in offered and expected[k] != offered[k]["token"] for k in selected):
                    raise HTTPException(409, "A reviewed field changed. Read the document again before applying.")
                todo = [c for c in p.changes if c.id in selected and c.id in offered]
                for e in entries + fills:
                    if e["token"] in keep_tokens and e.get("id") not in selected:
                        ir.keep(conn, e)
                integration["review"].extend(e for e in entries if e["conflict"] and e["id"] not in selected
                                             and e["token"] not in keep_tokens)
            movement = _movement_or_404(conn, movement_id)
            ref = ir.document(doc, movement)
            ir.linked(conn, integration, ref, doc["movement_id"] != movement_id)
            for change in todo:
                if change.id == "report.stage" and conn.execute(
                        "SELECT 1 FROM tank_legs WHERE movement_id=? AND actual_bbl IS NULL", (movement_id,)).fetchone():
                    continue  # Some proposed actuals were not selected; this movement is not gauged yet.
                for op in change.ops:
                    _apply_operation(conn, movement_id, op)
                applied.append(change.label)
                integration["changed"].append(ir.item(ref, change.id, change.label, change.before, change.after))
            movement = _movement_or_404(conn, movement_id)
            save_times = payload.get("apply_milestones", True)
            fills, conflicts = ir.reconcile(conn, ref, movement, p.milestones, write=save_times)
            integration["review"].extend({**e, "kind": p.kind} for e in conflicts)
            if save_times:
                integration["changed"].extend(fills)
            filing = {}
            if doc["movement_id"] != movement_id:
                filing["movement_id"] = movement_id
                filing["rel_path"] = vault.relocate(doc["rel_path"], vault.folder_for(movement))
                conn.execute("DELETE FROM month_end_docs WHERE document_id=?", (doc_id,))
                conn.execute("UPDATE delivery_units SET document_id=NULL WHERE document_id=? AND movement_id=?",
                             (doc_id, doc["movement_id"]))
            final_type = doc_type or p.doc_type
            if final_type and final_type != doc["doc_type"]:
                filing["doc_type"] = final_type
            _update(conn, "documents", doc_id, filing)
            if filing or integration["changed"]:
                for mid in {movement_id, doc["movement_id"]} - {None}:
                    _touch(conn, mid)
        else:
            raise HTTPException(422, "Pick the movement this document belongs to")
        return {"movement_id": movement_id, "move_code": movement["move_code"], "created": p.mode == "new",
                "applied": applied, "filed": bool(filing), "integration": integration,
                "movement": movement_detail(conn, movement_id)}


# --------------------------------------------------------------------------- Charybdis blending & potential blends

_SHORTHAND_ALIASES = {
    "api": ("api", "API gravity", "°API"),
    "sg": ("sg", "Specific gravity", ""),
    "dens": ("density", "Density @ 15°C", "kg/m³"),
    "density": ("density", "Density @ 15°C", "kg/m³"),
    "visc": ("visc", "Viscosity", "cSt"),
    "visc50": ("visc50", "Viscosity @ 50°C", "cSt"),
    "visc50c": ("visc50", "Viscosity @ 50°C", "cSt"),
    "v50": ("visc50", "Viscosity @ 50°C", "cSt"),
    "visc40": ("visc40", "Viscosity @ 40°C", "cSt"),
    "visc40c": ("visc40", "Viscosity @ 40°C", "cSt"),
    "v40": ("visc40", "Viscosity @ 40°C", "cSt"),
    "visc100": ("visc100", "Viscosity @ 100°C", "cSt"),
    "visc100c": ("visc100", "Viscosity @ 100°C", "cSt"),
    "v100": ("visc100", "Viscosity @ 100°C", "cSt"),
    "s": ("sulfur", "Sulfur", "wt%"),
    "sulf": ("sulfur", "Sulfur", "wt%"),
    "sulfur": ("sulfur", "Sulfur", "wt%"),
    "sulphur": ("sulfur", "Sulfur", "wt%"),
    "flash": ("flash", "Flash point", "°F"),
    "fp": ("flash", "Flash point", "°F"),
    "pour": ("pour", "Pour point", "°F"),
    "pp": ("pour", "Pour point", "°F"),
    "cloud": ("cloud", "Cloud point", "°F"),
    "aniline": ("aniline", "Aniline point", "°F"),
    "alsi": ("alsi", "Aluminium + silicon", "mg/kg"),
    "al+si": ("alsi", "Aluminium + silicon", "mg/kg"),
    "catfines": ("alsi", "Aluminium + silicon", "mg/kg"),
    "mcr": ("carbon", "Carbon residue", "wt%"),
    "ccr": ("carbon", "Carbon residue", "wt%"),
    "carbon": ("carbon", "Carbon residue", "wt%"),
    "tsp": ("tsp", "Total sediment potential (TSP)", "wt%"),
    "tsa": ("tsa", "Total sediment accelerated (TSA)", "wt%"),
    "tse": ("tse", "Total sediment existent (TSE)", "wt%"),
    "nparaffins": ("n_paraffins", "n-Paraffins", "wt%"),
    "saturates": ("saturates", "Saturates (SARA)", "wt%"),
    "totalsaturates": ("saturates", "Saturates (SARA)", "wt%"),
    "sat": ("saturates", "Saturates (SARA)", "wt%"),
    "aromatics": ("aromatics", "Aromatics", "wt%"),
    "arom": ("aromatics", "Aromatics", "wt%"),
    "resins": ("resins", "Resins", "wt%"),
    "sbn": ("sbn", "Solubility Blending Number (SBN)", ""),
    "in": ("in_num", "Insolubility Number (IN)", ""),
    "innum": ("in_num", "Insolubility Number (IN)", ""),
    "sval": ("s_value", "S-value (ASTM D7157)", ""),
    "svalue": ("s_value", "S-value (ASTM D7157)", ""),
    "pval": ("p_value", "P-value (Shell stability)", ""),
    "pvalue": ("p_value", "P-value (Shell stability)", ""),
    "spot": ("spot_test", "Spot test (ASTM D4740)", "rating"),
    "spottest": ("spot_test", "Spot test (ASTM D4740)", "rating"),
    "spotrating": ("spot_test", "Spot test (ASTM D4740)", "rating"),
    "d4740": ("spot_test", "Spot test (ASTM D4740)", "rating"),
    "bmci": ("bmci", "BMCI (aromaticity index)", ""),
    "watsonk": ("watson_k", "Watson K factor", ""),
    "uopk": ("watson_k", "Watson K factor", ""),
    "kw": ("watson_k", "Watson K factor", ""),
    "c5": ("asphaltenes_c5", "C5 asphaltenes", "wt%"),
    "asphaltenesc5": ("asphaltenes_c5", "C5 asphaltenes", "wt%"),
    "c5asphaltenes": ("asphaltenes_c5", "C5 asphaltenes", "wt%"),
    "c7": ("asphaltenes_c7", "C7 asphaltenes", "wt%"),
    "asphaltenesc7": ("asphaltenes_c7", "C7 asphaltenes", "wt%"),
    "c7asphaltenes": ("asphaltenes_c7", "C7 asphaltenes", "wt%"),
    "sed": ("sediment", "Sediment", "wt%"),
    "sediment": ("sediment", "Sediment", "wt%"),
    "water": ("water", "Water", "vol%"),
    "bsw": ("bsw", "BS&W", "vol%"),
    "bs&w": ("bsw", "BS&W", "vol%"),
    "ash": ("ash", "Ash", "wt%"),
    "v": ("vanadium", "Vanadium", "mg/kg"),
    "vanadium": ("vanadium", "Vanadium", "mg/kg"),
    "ni": ("nickel", "Nickel", "mg/kg"),
    "nickel": ("nickel", "Nickel", "mg/kg"),
    "na": ("sodium", "Sodium", "mg/kg"),
    "sodium": ("sodium", "Sodium", "mg/kg"),
    "fe": ("iron", "Iron", "mg/kg"),
    "iron": ("iron", "Iron", "mg/kg"),
    "ca": ("calcium", "Calcium", "mg/kg"),
    "zn": ("zinc", "Zinc", "mg/kg"),
    "p": ("phosphorus", "Phosphorus", "mg/kg"),
    "asph": ("asphaltenes", "Asphaltenes", "wt%"),
    "asphaltenes": ("asphaltenes", "Asphaltenes", "wt%"),
    "h2s": ("h2s", "H2S", "mg/kg"),
    "tan": ("tan", "Acid number", "mg KOH/g"),
    "ccai": ("ccai", "CCAI", ""),
}

_SHORTHAND_TOKEN_RE = re.compile(
    r"^\s*(?P<k>[A-Za-z0-9+&/_ °-]+?)\s*(?:[:=]\s*|\s+)"
    r"(?:#\s*)?(?P<v>(?:<=|>=|[<>≤≥])?\s*[+-]?(?:\d+(?:\.\d+)?|\.\d+)|pending|(?:n\.?d\.?|not detected)"
    r"(?:\s*\(\s*[<≤]\s*(?:\d+(?:\.\d+)?|\.\d+)\s*\))?)\s*"
    r"(?P<u>°?\s*[CF]|wt%|vol%|ppm|mg/kg|cst|°api|kg/m3|%m/m|rating)?\s*$",
    re.I,
)


def _parse_shorthand_specs(text: str) -> list[dict]:
    """Parse analyst shorthand like 'API 21.4, Visc 50C 4.1, S 0.14, Flash 158F, Pour 15F, Al+Si 8'."""
    by_key: dict[str, dict] = {}
    for chunk in re.split(r"[,;\n\r|]+", text or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        m = _SHORTHAND_TOKEN_RE.match(chunk)
        if not m:
            continue
        raw_k = re.sub(r"[\s°@_.\-]+", "", m.group("k").lower())
        entry = _SHORTHAND_ALIASES.get(raw_k) or _SHORTHAND_ALIASES.get(m.group("k").strip().lower())
        if not entry:
            continue
        key, label, def_unit = entry
        if key in coa.SPECS:
            label = coa.SPECS[key][0]
        val = m.group("v").strip()
        if not re.search(r"[a-z]", val, re.I):
            val = val.replace(" ", "")
        raw_u = (m.group("u") or "").strip()
        unit = def_unit
        if raw_u:
            up_u = raw_u.replace("°", "").strip().upper()
            if up_u in ("C", "F"):
                unit = f"°{up_u}"
            else:
                unit = {"CST": "cSt", "API": "°API", "KG/M3": "kg/m³"}.get(up_u, raw_u.lower())
        by_key[key] = {"key": key, "label": label, "value": val, "unit": unit,
                       **({"reported_label": m.group("k").strip(), **coa._result_fields(val)}
                          if key in SEDIMENT_LABELS else {})}
    return list(by_key.values())


def _stream_intake_specs(text, report_rows):
    chunks = [c.strip() for c in re.split(r"[,;\n\r|]+", text or "") if c.strip()]
    short = _parse_shorthand_specs(text)
    if short and len(chunks) == len(short):
        # A certificate reader expects one property per line. Its last-number heuristic
        # cannot safely interpret an entire comma-separated quick-entry recipe.
        return short
    result = list(report_rows or [])
    present = {s.get("key") for s in result}
    return result + [s for s in short if s["key"] not in present]


def _tank_freshness_on(
    ds: domain.Dataset,
    tank_id: str,
    sample_date: str,
    target_iso: str,
    t: date,
    exclude_movement_ids: set[int] | tuple[int, ...] = (),
) -> dict:
    excl = set(exclude_movement_ids) if exclude_movement_ids else set()
    received_bbl = 0.0
    scheduled_bbl = 0.0
    moves = []
    for m in ds.movements.values():
        if m["id"] in excl or m["is_potential"]:
            continue
        d_str = m["move_date"]
        if not (sample_date < d_str <= target_iso):
            continue
        bbl = 0.0
        for leg in ds.legs.get(m["id"], []):
            if leg["tank_id"] == tank_id:
                eff = domain.effective_bbl(leg)
                if eff > 0:
                    bbl += eff
                    if leg.get("actual_bbl") is None:
                        scheduled_bbl += eff
                    else:
                        received_bbl += eff
        if bbl > 0:
            moves.append({"move_code": m["move_code"], "move_date": d_str, "bbl": round(bbl, 1)})
    return {
        "total_bbl": round(received_bbl + scheduled_bbl, 1),
        "received_bbl": round(received_bbl, 1),
        "scheduled_bbl": round(scheduled_bbl, 1),
        "moves": moves,
    }


def _select_tank_coa_on(ds: domain.Dataset, tank_id: str, target_iso: str) -> tuple[dict | None, str]:
    """Return (coa_row, basis) for `tank_id` as of `target_iso` (never preferring a future lab sample over an on/before sample)."""
    hist = ds.tank_coas_by_tank.get(tank_id)
    if not hist:
        c = ds.tank_coas.get(tank_id)
        if not c:
            return None, "none"
        hist = [c]
    on_or_before = next((c for c in hist if (c.get("sample_date") or "") <= target_iso), None)
    if on_or_before is not None:
        return on_or_before, "lab_coa"
    return None, "none"


def _tank_context_map(
    ds: domain.Dataset,
    target_day: date,
    t: date,
    exclude_movement_id: int | None = None,
) -> dict[str, dict]:
    """Date-true shore tank balances AND latest lab COA specs as of `target_day`.

    - Balances are EOD for a standalone study, or immediately before a linked movement on its date
      (excluding that movement, later same-day movements, and the closing gauge).
    - Tank specs always come directly from each tank's latest lab COA sampled on or before `target_day`
      (never overwritten with modeled/projected specs), with `freshness` reporting any post-sample receipts.
    """
    excl_ids = {int(exclude_movement_id)} if exclude_movement_id not in (None, "") else set()
    target_iso = target_day.isoformat()
    linked = ds.movements.get(next(iter(excl_ids), None))
    before_move = linked and linked["move_date"] == target_iso
    if before_move:
        key = (linked.get("sort_order") or 0, linked["id"])
        excl_ids.update(m["id"] for m in ds.movements.values() if m["move_date"] == target_iso
                        and (m.get("sort_order") or 0, m["id"]) >= key)
    skip_gauges = [g["id"] for g in ds.gauges if before_move and g["gauge_date"] == target_iso]
    proj_end = max(target_day, t)
    proj = domain.project(ds, proj_end, include_potential=True, exclude_movement_ids=excl_ids, skip_gauge_ids=skip_gauges)
    proj_firm = domain.project(ds, proj_end, include_potential=False, exclude_movement_ids=excl_ids, skip_gauge_ids=skip_gauges)
    prev_day = target_day - timedelta(days=1)

    out: dict[str, dict] = {}
    for tk in ds.tanks:
        tid = tk["id"]
        bal = proj.balance(target_day, tid)
        firm_bal = proj_firm.balance(target_day, tid)
        open_bal = proj.balance(prev_day, tid)
        coa_row, coa_basis = _select_tank_coa_on(ds, tid, target_iso)
        specs = list(coa_row["specs_list"]) if coa_row else []
        has_any_specs = bool(specs)

        fresh = (
            _tank_freshness_on(ds, tid, coa_row["sample_date"], target_iso, t, exclude_movement_ids=excl_ids)
            if coa_row
            else {
                "total_bbl": 0.0,
                "received_bbl": 0.0,
                "scheduled_bbl": 0.0,
                "moves": [],
            }
        )
        fresh["modeled_bbl"] = 0.0
        fresh["modeled_moves"] = []
        fresh["unmodeled_bbl"] = fresh["total_bbl"]
        fresh["unmodeled_moves"] = list(fresh["moves"])

        props = blending._extract_stream_props(specs) if has_any_specs else None
        api_v, sg_v, _ = coa.api_and_sg(specs) if has_any_specs else (None, None, None)
        by_k = {s.get("key"): s.get("value") for s in specs if isinstance(s, dict)}
        crit_heel = domain.tank_critical_heel(tk)
        above_circ = max(0.0, bal - tk["min_circ"])
        drainable = max(0.0, bal - crit_heel)
        strip_zone = max(0.0, min(max(0.0, bal), tk["min_circ"]) - crit_heel)
        unpump_heel = min(max(0.0, bal), crit_heel)
        out[tid] = {
            **tk,
            "critical_heel": round(crit_heel, 1),
            "as_of_date": target_iso,
            "opening_bbl": round(open_bal, 1),
            "same_day_net_bbl": round(bal - open_bal, 1),
            "projected_bbl": round(bal, 1),
            "firm_bbl": round(firm_bal, 1),
            "pumpable_bbl": round(drainable, 1),
            "above_min_circ_bbl": round(above_circ, 1),
            "strip_zone_bbl": round(strip_zone, 1),
            "unpumpable_heel_bbl": round(unpump_heel, 1),
            "ullage_bbl": round(max(0.0, tk["gross_safe_fill"] - bal), 1),
            "limit_state": domain.limit_state(tk, bal),
            "coa": {
                "id": coa_row["id"],
                "document_id": coa_row["document_id"],
                "sample_date": coa_row["sample_date"],
                "lab": coa_row.get("lab") or "Lab COA",
                "is_projected": False,
                "coa_basis": coa_basis,
                "specs": specs,
                "lab_specs": specs,
                "api": round(api_v if api_v is not None else props["api"], 2) if props else None,
                "sg": round(sg_v if sg_v is not None else props["sg"], 4) if props else None,
                "dens15": round(props["dens15"], 1) if props else None,
                "visc50": round(props["visc50"], 2) if (props and props["visc50"] is not None) else coa.spec_number(by_k.get("visc50")),
                "sulfur": coa.spec_number(by_k.get("sulfur")),
                "flash_f": props["flash_f"] if props else None,
                "pour_f": props["pour_f"] if props else None,
                "alsi": coa.metals_breakdown(specs)["alsi_effective"],
                "freshness": fresh,
            } if coa_row else None,
        }
    return out


@app.get("/api/charybdis/context")
def charybdis_context(on: str | None = None, exclude_movement_id: int | None = None):
    """Date-aware shore tanks, cargo/parcels, counterparty composites, and movements for Charybdis."""
    t = today()
    target_day = domain.parse_date(on) or t
    with db.session() as conn:
        ds = domain.load(conn)
        tank_coas_hist = [
            {
                "id": r["id"],
                "tank_id": r["tank_id"],
                "sample_date": r["sample_date"],
                "lab": r["lab"],
                "filename": r["filename"],
                "specs": json.loads(r["specs"] or "[]"),
            }
            for r in conn.execute(
                "SELECT c.id, c.tank_id, c.sample_date, c.lab, c.specs, d.filename "
                "FROM coas c JOIN documents d ON d.id = c.document_id "
                "ORDER BY c.sample_date DESC, c.id DESC LIMIT 80"
            )
        ]

    tanks_map = _tank_context_map(ds, target_day, t, exclude_movement_id=exclude_movement_id)
    unit_records = export_xlsx.domain_unit_records(ds)
    from . import quality_evidence
    for r in unit_records:
        r["predicted"] = quality_evidence.predicted(r)
    unit_records.sort(key=lambda r: (r["effective_date"], r["move_date"], r["id"]), reverse=True)

    # Also surface scheduled physical movements (e.g. upcoming RAIL, BARGE, VESSEL, TRUCK) that have no delivery_units yet
    unit_move_ids = {r["movement_id"] for r in unit_records}
    ununitized_moves = []
    for mid, m in sorted(ds.movements.items(), key=lambda kv: (kv[1]["move_date"], kv[0]), reverse=True):
        if mid in unit_move_ids or m["movement_type"] == "BOOKOUT":
            continue
        if m["stage"] == "Actualized" and m["move_date"] < (t - timedelta(days=30)).isoformat():
            continue
        m_deals = ds.deals.get(mid, [])
        m_tlegs = ds.legs.get(mid, [])
        vol_est = sum(abs(domain.effective_bbl(l)) for l in m_tlegs) or sum(
            domain.deal_bbl(d) or 0.0 for d in m_deals if d.get("side") != "INTERNAL"
        )
        cps = [d["counterparty"] for d in m_deals if d.get("counterparty")]
        grades = [d["grade"] for d in m_deals if d.get("grade")]
        sides = [d["side"] for d in m_deals if d.get("side")]
        ununitized_moves.append({
            "movement_id": mid,
            "move_code": m["move_code"],
            "move_date": m["move_date"],
            "movement_type": m["movement_type"],
            "unit_type": default_unit_type(m["movement_type"]),
            "transport": m.get("transport") or "",
            "description": m.get("description") or "",
            "counterparty": " / ".join(dict.fromkeys(cps)),
            "grade": "/".join(dict.fromkeys(grades)),
            "side": "/".join(dict.fromkeys(sides)),
            "is_potential": bool(m["is_potential"]),
            "volume_bbl": round(vol_est, 1) if vol_est > 0 else None,
        })

    # Build Counterparty + Grade historical quality composites for TBN parcel planning
    cp_groups: dict[tuple[str, str], list[dict]] = {}
    for r in unit_records:
        if not r.get("specs") or r["predicted"]:
            continue
        cp = (r.get("counterparty") or "").split("/")[0].strip()
        gr = (r.get("grade") or "").split("/")[0].strip() or "ANY"
        if cp:
            cp_groups.setdefault((cp, gr), []).append(r)

    cp_composites = []
    for (cp, gr), grp in sorted(cp_groups.items(), key=lambda kv: (-len(kv[1]), kv[0][0].lower())):
        comp_sp = platts_specs._composite_specs_from_units(grp)
        if not comp_sp:
            continue
        summ = coa.composite_summary(grp)
        cp_composites.append({
            "key": f"{cp}::{gr}",
            "counterparty": cp,
            "grade": None if gr == "ANY" else gr,
            "count": len(grp),
            "label": f"{cp}{f' · {gr}' if gr != 'ANY' else ''} (avg of {len(grp)})",
            "api": summ.get("api"),
            # The displayed headline must match the synthetic COA actually added to Studio.
            "visc50": next((coa.spec_number(s.get("value")) for s in comp_sp if s.get("key") == "visc50"), None),
            "visc_basis": "vol",
            "sulfur": summ.get("sulfur"),
            "alsi": summ.get("alsi"),
            "specs": comp_sp,
        })

    allocatable = []
    for mid, m in sorted(ds.movements.items(), key=lambda kv: (kv[1]["move_date"], kv[1].get("sort_order") or 0, kv[0])):
        if m["stage"] == "Actualized" or m["movement_type"] == "BOOKOUT":
            continue
        m_deals = ds.deals.get(mid, [])
        m_tlegs = ds.legs.get(mid, [])
        sell_legs = [d for d in m_deals if d["side"] == "SELL"]
        deal_vol = sum(domain.deal_bbl(d) or 0.0 for d in (sell_legs or m_deals))
        allocatable.append({
            "id": mid,
            "move_code": m["move_code"],
            "move_date": m["move_date"],
            "stage": m["stage"],
            "is_potential": bool(m["is_potential"]),
            "movement_type": m["movement_type"],
            "location": m["location"],
            "transport": m.get("transport"),
            "description": m.get("description"),
            "deal_bbl": round(deal_vol, 1) if deal_vol > 0 else None,
            "deals": [
                {
                    "id": d["id"],
                    "side": d["side"],
                    "counterparty": d.get("counterparty"),
                    "grade": d.get("grade"),
                    "contract_qty": d.get("contract_qty"),
                    "contract_unit": d.get("contract_unit"),
                    "contract_bbl": domain.deal_bbl(d),
                    "is_platts_window": bool(d.get("is_platts_window")),
                    "platts_spec": d.get("platts_spec"),
                    "api_slider": bool(d.get("api_slider")),
                    "visc_slider": bool(d.get("visc_slider")),
                    "flash_slider": bool(d.get("flash_slider")),
                }
                for d in m_deals
            ],
            "tank_legs": [
                {"tank_id": l["tank_id"], "effective_bbl": domain.effective_bbl(l)}
                for l in m_tlegs
            ],
        })

    return {
        "today": t.isoformat(),
        "target_date": target_day.isoformat(),
        "excluded_movement_id": int(exclude_movement_id) if exclude_movement_id not in (None, "") else None,
        "tanks": list(tanks_map.values()),
        "delivery_units": unit_records[:160],
        "ununitized_movements": ununitized_moves[:80],
        "counterparty_composites": cp_composites[:40],
        "allocatable_movements": allocatable,
        "tank_coas_history": tank_coas_hist,
        "profiles": blending.BLEND_PROFILE_META,
        "counterparty_overlays": blending.COUNTERPARTY_OVERLAYS,
        "custom_catalog": blending.CUSTOM_RULE_CATALOG,
        "spec_catalog": coa.CATALOG,
    }


@app.get("/api/charybdis/from-movement/{movement_id}")
def charybdis_from_movement(movement_id: int):
    """Build an initial Charybdis blend workbench state from an existing scheduled movement."""
    t = today()
    with db.session() as conn:
        _movement_or_404(conn, movement_id)
        ds = domain.load(conn)
    m = ds.movements[movement_id]
    target_day = domain.parse_date(m["move_date"]) or t
    # Exclude `movement_id` itself so shore tank balances/pumpable caps/heels reflect the pre-movement tank state on `move_date`
    tanks_map = _tank_context_map(ds, target_day, t, exclude_movement_id=movement_id)
    m_deals = ds.deals.get(movement_id, [])
    m_legs = ds.legs.get(movement_id, [])
    m_units = ds.units.get(movement_id, [])

    sell_deal = next((d for d in m_deals if d["side"] == "SELL"), None)
    primary_deal = sell_deal or (m_deals[0] if m_deals else None)
    profile_code = "USGC_MF_05"
    if primary_deal:
        profile_code, _, _ = platts_specs.resolve_profile(primary_deal)

    is_transfer = m["movement_type"] == "TANK TRANSFER"
    recv_tank_id = None
    components = []

    if is_transfer:
        in_legs = [l for l in m_legs if domain.effective_bbl(l) > 0]
        if in_legs:
            recv_tank_id = in_legs[0]["tank_id"]
            rt = tanks_map.get(recv_tank_id)
            if rt and rt["projected_bbl"] > 0:
                heel_bbl = max(0.0, rt["projected_bbl"])
                if heel_bbl > 0:
                    components.append({
                        "source_kind": "HEEL",
                        "tank_id": recv_tank_id,
                        "coa_id": rt["coa"]["id"] if rt.get("coa") else None,
                        "label": f"Tank {recv_tank_id} Heel",
                        "volume_bbl": round(heel_bbl, 1),
                        "input_qty": round(heel_bbl, 1),
                        "input_unit": "BBL",
                        "is_fixed": True,
                        "specs": rt["coa"]["specs"] if rt.get("coa") else [],
                    })

    for leg in m_legs:
        eff = domain.effective_bbl(leg)
        if eff < 0:
            tk = tanks_map.get(leg["tank_id"])
            components.append({
                "source_kind": "TANK",
                "tank_id": leg["tank_id"],
                "coa_id": tk["coa"]["id"] if (tk and tk.get("coa")) else None,
                "label": f"Tank {leg['tank_id']}",
                "volume_bbl": round(abs(eff), 1),
                "input_qty": round(abs(eff), 1),
                "input_unit": "BBL",
                "max_bbl": tk["pumpable_bbl"] if tk else None,
                "is_fixed": False,
                "specs": tk["coa"]["specs"] if (tk and tk.get("coa")) else [],
            })

    for u in m_units:
        # Loaded parcels and predicted transfer product aren't additional source streams.
        if is_transfer or sell_deal:
            continue
        sp = json.loads(u["specs"] or "[]") if isinstance(u.get("specs"), str) else list(u.get("specs") or [])
        if sp or not components:
            vol = float(u["volume_bbl"] or 25000.0)
            components.append({
                "source_kind": u["unit_type"],
                "delivery_unit_id": u["id"],
                "label": u["name"],
                "volume_bbl": round(vol, 1),
                "input_qty": round(vol, 1),
                "input_unit": "BBL",
                "is_fixed": False,
                "specs": sp,
            })

    target_vol = sum(c["volume_bbl"] for c in components)
    if target_vol <= 0 and primary_deal:
        target_vol = sum(domain.deal_bbl(d) or 0 for d in m_deals if d["side"] == primary_deal["side"]) or 50000.0

    return {
        "name": f"{m['move_code']} · {m.get('description') or (primary_deal.get('counterparty') if primary_deal else 'Blend')}",
        "blend_mode": "in_tank" if is_transfer else "inline_out",
        "target_date": m["move_date"],
        "location": primary_location(m["location"]),
        "target_grade": primary_deal.get("grade") if primary_deal else "LSFO",
        "spec_profile": profile_code,
        "receiving_tank_id": recv_tank_id,
        "include_heel": bool(recv_tank_id),
        "target_total_bbl": round(target_vol, 1),
        "movement_id": movement_id,
        "move_code": m["move_code"],
        "components": components,
    }


@app.post("/api/charybdis/calc/evaluate")
def charybdis_evaluate(payload: dict = Body(...)):
    """Live blend calculation with the requested recipe sensitivity or the legacy pair sweep."""
    t = today()
    target_day = domain.parse_date(payload.get("target_date")) or t
    recv_id = payload.get("receiving_tank_id")
    excl_mid = payload.get("movement_id")
    blend_mode = str(payload.get("blend_mode") or "in_tank")
    raw_comps = _study_components(payload.get("components") or [])
    has_tank_comp = any(str(c.get("source_kind") or "").upper() in ("TANK", "HEEL") and c.get("tank_id") for c in raw_comps)

    recv_tank = None
    similar_blends = None
    want_similar = bool(payload.get("include_similar"))
    if recv_id or has_tank_comp or want_similar:
        with db.session() as conn:
            if recv_id or has_tank_comp:
                ds = domain.load(conn)
                tanks_map = _tank_context_map(ds, target_day, t, exclude_movement_id=excl_mid)
                if recv_id:
                    recv_tank = tanks_map.get(recv_id)
                _apply_study_tank_context(raw_comps, tanks_map, blend_mode)
            if want_similar:
                similar_blends = _find_similar_blends(
                    conn, raw_comps, exclude_blend_id=payload.get("exclude_blend_id") or payload.get("blend_id"),
                )
    out = _evaluate_studio_draft(payload, raw_comps, recv_tank, blend_mode)
    if similar_blends is not None:
        out["similar_blends"] = similar_blends
    return out


_STABILITY_HISTORY_KEYS = ("tsp", "tsa", "tse", "sediment", "spot_test", "p_value", "s_value")


def _stream_tokens(label: str) -> set[str]:
    stop = {"tank", "barge", "rail", "truck", "heel", "stream", "blend", "fuel", "oil", "fo", "bostco", "lbc", "imtt"}
    return {tok for tok in re.findall(r"[a-z0-9]{3,}", (label or "").lower()) if tok not in stop}


def _normalize_recipe_for_match(streams: list[dict]) -> list[dict]:
    items = []
    for s in streams or []:
        if not isinstance(s, dict):
            continue
        raw_vol = s.get("volume_bbl")
        if raw_vol is None:
            raw_vol = s.get("actual_pct") if s.get("actual_pct") is not None else s.get("input_qty")
        try:
            vol = max(0.0, float(raw_vol or 0.0))
        except (TypeError, ValueError):
            vol = 0.0
        if vol <= 0:
            continue
        items.append({
            "vol": vol,
            "label": str(s.get("label") or "").strip(),
            "tank_id": str(s.get("tank_id") or "").strip(),
            "source_lot": str(s.get("source_lot") or "").strip().casefold(),
            "feedstock_family": str(s.get("feedstock_family") or s.get("modeled_feedstock_family") or "").strip().upper(),
            "solvency_role": blending.clean_solvency_role(s.get("solvency_role") or s.get("solvency_role_effective")),
            "tokens": _stream_tokens(str(s.get("label") or "")),
        })
    tot = sum(x["vol"] for x in items)
    if tot <= 0:
        return []
    for x in items:
        x["share"] = x["vol"] / tot
    return items


def _find_similar_blends(conn, raw_comps: list[dict], *, exclude_blend_id: int | None = None, limit: int = 5) -> list[dict]:
    """Find saved blends with measured sediment/stability lab results whose stream mix resembles the current draft."""
    draft = _normalize_recipe_for_match(raw_comps)
    if not draft:
        return []

    sql = (
        "SELECT r.id AS report_id, r.blend_id, r.revision, r.recorded_at, r.snapshot, "
        "b.blend_code, b.name, b.target_date, b.spec_profile, b.predicted_specs "
        "FROM blend_reports r "
        "JOIN blends b ON b.id = r.blend_id "
        "WHERE r.id IN (SELECT MAX(id) FROM blend_reports GROUP BY blend_id, series_key) "
    )
    params: list = []
    if exclude_blend_id is not None:
        sql += "AND r.blend_id != ? "
        params.append(int(exclude_blend_id))
    sql += "ORDER BY r.id DESC"
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        return []

    blend_ids = sorted({r["blend_id"] for r in rows})
    placeholders = ",".join("?" for _ in blend_ids)
    comp_map: dict[int, list[dict]] = defaultdict(list)
    for c in conn.execute(
        f"SELECT * FROM blend_components WHERE blend_id IN ({placeholders}) ORDER BY sort_order, id",
        blend_ids,
    ):
        comp_map[c["blend_id"]].append(dict(c))

    scored: list[dict] = []
    for r in rows:
        try:
            snap = json.loads(r["snapshot"] or "{}")
        except (TypeError, ValueError):
            continue
        measured = [s for s in (snap.get("measured_specs") or []) if isinstance(s, dict) and s.get("key")]
        lab_results: dict[str, dict] = {}
        for s in measured:
            k = s["key"]
            if k in _STABILITY_HISTORY_KEYS and not _not_measured(s):
                lab_results[k] = {
                    "value": s.get("value"),
                    "unit": s.get("unit") or "",
                    "qualifier": s.get("qualifier") or "",
                }
        if not lab_results:
            continue

        hist_raw = snap.get("actual_recipe") or comp_map.get(r["blend_id"]) or []
        hist = _normalize_recipe_for_match(hist_raw)
        if not hist:
            continue

        total_score = 0.0
        matched_hist_indices: set[int] = set()
        reasons: list[str] = []
        for d in draft:
            best_score = 0.0
            best_idx = -1
            best_reason = ""
            for hi, h in enumerate(hist):
                affinity = 0.0
                reason = ""
                if d["source_lot"] and d["source_lot"] == h["source_lot"]:
                    affinity = 1.0
                    reason = f"Same lot ({d['source_lot']})"
                elif d["tank_id"] and d["tank_id"] == h["tank_id"]:
                    affinity = 0.85
                    reason = f"Same tank ({d['tank_id']})"
                else:
                    fam_hit = bool(d["feedstock_family"] and d["feedstock_family"] != "OTHER" and d["feedstock_family"] == h["feedstock_family"])
                    role_hit = bool(d["solvency_role"] and d["solvency_role"] == h["solvency_role"])
                    tok_hit = bool(d["tokens"] and h["tokens"] and (d["tokens"] & h["tokens"]))
                    if fam_hit and role_hit:
                        affinity = 0.68
                        reason = f"Same {d['feedstock_family']}/{d['solvency_role']}"
                    elif fam_hit:
                        affinity = 0.55
                        reason = f"Same family ({d['feedstock_family']})"
                    elif role_hit:
                        affinity = 0.50
                        reason = f"Same role ({d['solvency_role']})"
                    elif tok_hit:
                        affinity = 0.42
                        reason = f"Matching stream ({sorted(d['tokens'] & h['tokens'])[0]})"
                if affinity <= 0:
                    continue
                ratio_prox = min(d["share"], h["share"]) / max(d["share"], h["share"], 1e-6)
                cand = affinity * (0.45 + 0.55 * ratio_prox)
                if cand > best_score:
                    best_score = cand
                    best_idx = hi
                    best_reason = reason
            if best_score > 0:
                total_score += d["share"] * best_score
                if best_idx >= 0:
                    matched_hist_indices.add(best_idx)
                if best_reason and best_reason not in reasons:
                    reasons.append(best_reason)

        if len(matched_hist_indices) >= 2:
            total_score = min(1.0, total_score + 0.12)
        score_pct = round(100.0 * min(1.0, total_score))
        if score_pct < 15:
            continue

        # Extract predicted TSP baseline (if recorded) for spike comparison
        pred_tsp = None
        for drow in (snap.get("deltas") or []):
            if drow.get("key") == "tsp" and drow.get("predicted") is not None:
                pred_tsp = drow.get("predicted")
                break
        if pred_tsp is None:
            for ps in json.loads(r["predicted_specs"] or "[]"):
                if isinstance(ps, dict) and ps.get("key") == "tsp":
                    try:
                        pred_tsp = float(ps["value"])
                    except (TypeError, ValueError):
                        pass
                    break
        tsp_spike = None
        if pred_tsp is not None and "tsp" in lab_results and not lab_results["tsp"].get("qualifier"):
            try:
                tsp_spike = round(float(lab_results["tsp"]["value"]) - float(pred_tsp), 3)
            except (TypeError, ValueError):
                tsp_spike = None

        recipe_summary = " + ".join(
            f"{round(100.0 * h['share']):g}% {h['label'] or h['tank_id'] or h['feedstock_family'] or 'Stream'}"
            for h in sorted(hist, key=lambda x: x["share"], reverse=True)[:4]
        )
        scored.append({
            "blend_id": r["blend_id"],
            "blend_code": r["blend_code"],
            "name": r["name"],
            "report_id": r["report_id"],
            "sample_type": snap.get("sample_type") or "unknown",
            "sample_date": snap.get("sample_date") or r["target_date"] or (r["recorded_at"] or "")[:10],
            "match_score": score_pct,
            "match_reasons": reasons[:3],
            "recipe_summary": recipe_summary,
            "lab_results": lab_results,
            "predicted_tsp_baseline": pred_tsp,
            "tsp_spike": tsp_spike,
        })

    scored.sort(key=lambda x: (x["match_score"], x["sample_date"] or ""), reverse=True)
    return scored[:max(1, min(int(limit), 20))]


@app.post("/api/charybdis/calc/similar-blends")
def charybdis_similar_blends(payload: dict = Body(...)):
    """Look up historical blends with measured sediment/spot/P-value lab results resembling the draft recipe."""
    raw_comps = _study_components(payload.get("components") or [])
    excl_id = payload.get("exclude_blend_id") or payload.get("blend_id")
    limit = int(payload.get("limit") or 5)
    with db.session() as conn:
        matches = _find_similar_blends(conn, raw_comps, exclude_blend_id=excl_id, limit=limit)
    return {"matches": matches}


def _apply_study_tank_context(components, tanks_map, blend_mode):
    if blend_mode != "what_if":
        for c in components:
            if str(c.get("source_kind") or "").upper() in ("TANK", "HEEL") and c.get("tank_id") in tanks_map:
                tank = tanks_map[c["tank_id"]]
                for k in ("above_min_circ_bbl", "projected_bbl", "min_circ", "critical_heel", "pumpable_bbl"):
                    c[f"_{k}"] = tank[k]


def _evaluate_studio_draft(payload, comps, recv_tank, blend_mode, *, legacy_export=False):
    settings = dict(
        model_config=payload.get("model_config"),
        spec_profile=payload.get("spec_profile"),
        custom_limits=payload.get("custom_limits"),
        blend_mode=blend_mode,
        target_total_bbl=payload.get("target_total_bbl"),
        sell_price_per_bbl=payload.get("sell_price_per_bbl"),
        receiving_tank=recv_tank,
        sliders=payload.get("sliders"),
    )
    if not legacy_export:
        settings.update(forbid_h2s_scavenger=bool(payload.get("forbid_h2s_scavenger", False)),
                        delivery_temp_f=payload.get("delivery_temp_f"), econ_sliders=payload.get("econ_sliders"))
    pred = _predict_study(comps, **settings)
    if payload.get("sensitivity") is not None:
        if not isinstance(payload["sensitivity"], dict):
            raise HTTPException(422, "sensitivity must be an object")
        chart = blending.recipe_sensitivity(
            comps, payload["sensitivity"], current_prediction=pred,
            whole_railcars=bool(payload.get("whole_railcars", True)), **settings)
        # A priced-stream subtotal is not a whole-recipe cost. Keep the current
        # Studio summary / Blend Sheet consistent with the new chart even for an
        # unpriced fraction below the legacy evaluator's 1 bbl tolerance.
        econ = pred.get("economics")
        if econ is not None:
            point = chart.get("current")
            if point:
                covered = point["by_key"]["cost_per_bbl"]["coverage_pct"]
                for k in ("net_sell_per_bbl", "slider_adj_per_bbl", "margin_per_bbl"):
                    econ[k] = point["values"][k]
                if econ["margin_per_bbl"] is None:
                    econ["margin_total_usd"] = None
            else:
                volumes = [blending.resolve_component_bbl(c, b, settings["target_total_bbl"])
                           for c, b in zip(comps, pred["components"])]
                missing = [v for c, v in zip(comps, volumes) if v > 0 and c.get("cost_per_bbl") in (None, "")]
                covered = min(math.nextafter(100., 0.), 100 * (1 - sum(missing) / sum(volumes))) if missing else 100.
            if covered < 100:
                econ.update(all_costed=False, costed_pct=max(0., covered), priced_subtotal_usd=econ["total_cost_usd"],
                            total_cost_usd=None, avg_cost_per_bbl=None, avg_cost_per_mt=None,
                            margin_per_bbl=None, margin_total_usd=None)
        return {**pred, "sensitivity": chart}

    sweep_cfg = payload.get("sweep")
    sweep = None
    if len(comps) >= 2:
        idx_a = int(sweep_cfg.get("comp_a_idx", 0)) if isinstance(sweep_cfg, dict) else 0
        idx_b = int(sweep_cfg.get("comp_b_idx", 1)) if isinstance(sweep_cfg, dict) else 1
        if idx_a == idx_b:
            idx_b = 1 if idx_a == 0 else 0
        if 0 <= idx_a < len(comps) and 0 <= idx_b < len(comps):
            sweep = blending.sweep_two_components(
                comps,
                comp_a_idx=idx_a,
                comp_b_idx=idx_b,
                total_bbl=payload.get("target_total_bbl"),
                model_config=payload.get("model_config"),
                spec_profile=payload.get("spec_profile"),
                custom_limits=payload.get("custom_limits"),
            )
    return {**pred, "sweep": sweep}


@app.post("/api/charybdis/calc/export.xlsx")
def charybdis_export_xlsx(payload: dict = Body(...)):
    """Generate and download an unlocked Excel Blend Sheet (.xlsx) for the active Charybdis blend or Hub."""
    t = today()
    target_day = domain.parse_date(payload.get("target_date")) or t
    hub_only = bool(payload.get("hub_only"))
    excl_mid = payload.get("movement_id")
    recv_id = payload.get("receiving_tank_id")
    legacy_export = payload.get("sensitivity") is None
    blend_mode = str(payload.get("blend_mode") or ("inline_out" if legacy_export else "in_tank"))
    raw_comps = _study_components(payload.get("components") or [])

    with db.session() as conn:
        ds = domain.load(conn)
        b_rows = [dict(r) for r in conn.execute("SELECT * FROM blends ORDER BY pinned DESC, updated_at DESC, id DESC")]
        saved_views = [_blend_view(conn, r, ds, t) for r in b_rows]
    tanks_map = _tank_context_map(ds, target_day, t, exclude_movement_id=excl_mid)
    recv_tank = tanks_map.get(recv_id) if recv_id else None

    eval_res: dict = {}
    if not hub_only:
        _apply_study_tank_context(raw_comps, tanks_map, blend_mode)
        eval_res = _evaluate_studio_draft(payload, raw_comps, recv_tank, blend_mode, legacy_export=legacy_export)

    xlsx_bytes = export_xlsx.build_charybdis_blend_workbook(
        draft={**payload, "target_date": target_day.isoformat()},
        eval_res=eval_res,
        tanks=list(tanks_map.values()),
        saved_blends=[b for b in saved_views if b.get("status") != "archived"],
        hub_only=hub_only,
    )
    slug_base = "Charybdis_Hub" if hub_only else (payload.get("blend_code") or payload.get("name") or "Blend_Study")
    slug = re.sub(r"[^A-Za-z0-9]+", "_", str(slug_base)).strip("_")[:36] or "Charybdis_Blend"
    filename = f"Charybdis_{slug}_{target_day.isoformat()}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/charybdis/calc/solve-ratio")
def charybdis_solve_ratio(payload: dict = Body(...)):
    """2-stream algebraic target solver (MechCodex / Refutas / OMS index inversion)."""
    comps = _study_components(payload.get("components") or [])
    try:
        res = blending.solve_two_component_target(
            comps,
            comp_a_idx=int(payload.get("comp_a_idx", 0)),
            comp_b_idx=int(payload.get("comp_b_idx", 1)),
            target_key=str(payload.get("target_key") or "visc50"),
            target_value=float(payload.get("target_value")),
            total_bbl=payload.get("target_total_bbl"),
            model_config=payload.get("model_config"),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from None
    eval_out = charybdis_evaluate({**payload, "components": res["components"]})
    return {**res, "evaluation_result": eval_out}


@app.post("/api/charybdis/calc/optimize")
def charybdis_optimize(payload: dict = Body(...)):
    """First-principles multi-stream & optional tank-pool optimizer with sister strategy alternatives."""
    t = today()
    target_day = domain.parse_date(payload.get("target_date")) or t
    recv_id = payload.get("receiving_tank_id")
    excl_mid = payload.get("movement_id")
    blend_mode = str(payload.get("blend_mode") or "in_tank")
    cfg_clean = blending.clean_model_config(payload.get("model_config"))
    use_min_circ = cfg_clean.get("drain_floor_mode") == "min_circ"
    raw_comps = _study_components(payload.get("components") or [])

    with db.session() as conn:
        ds = domain.load(conn)
    tanks_map = _tank_context_map(ds, target_day, t, exclude_movement_id=excl_mid)
    recv_tank = tanks_map.get(recv_id) if recv_id else None

    def tank_cap_bbl(tk_info: dict) -> float:
        return float(tk_info["above_min_circ_bbl"] if use_min_circ else tk_info["pumpable_bbl"])

    # Enforce shore tank drainable availability on `target_day` unless running unconstrained What-If Lab
    for c in raw_comps:
        if str(c.get("source_kind") or "").upper() in ("TANK", "HEEL") and c.get("tank_id") in tanks_map:
            tk_info = tanks_map[c["tank_id"]]
            if not c.get("grade") and tk_info.get("grade"):
                c["grade"] = tk_info["grade"]
            if blend_mode != "what_if" and str(c.get("source_kind") or "").upper() == "TANK":
                pump = tank_cap_bbl(tk_info)
                cur_max = c.get("max_bbl")
                if cur_max in (None, "") or float(cur_max) > pump:
                    c["max_bbl"] = pump

    # Optional Shore Tank Pool Discovery: append eligible candidate shore tanks (excluding receiving tank in in_tank mode)
    allow_pool = bool(payload.get("allow_candidate_tanks", False))
    excluded_tanks = {str(tid) for tid in (payload.get("excluded_tank_ids") or [])}
    existing_tanks = {
        str(c.get("tank_id"))
        for c in raw_comps
        if str(c.get("source_kind") or "").upper() in ("TANK", "HEEL") and c.get("tank_id")
    }
    if allow_pool:
        for tid, tk in tanks_map.items():
            if tid in existing_tanks or tid in excluded_tanks:
                continue
            if blend_mode == "in_tank" and recv_id and tid == recv_id:
                continue
            tk_coa = tk.get("coa")
            if not tk_coa or not tk_coa.get("specs"):
                continue
            cap_v = None if blend_mode == "what_if" else tank_cap_bbl(tk)
            if cap_v is not None and cap_v <= 1.0:
                continue
            raw_comps.append({
                "source_kind": "TANK",
                "tank_id": tid,
                "grade": tk.get("grade"),
                "coa_id": tk_coa.get("id"),
                "label": f"Tank {tid} ({tk['grade']})",
                "volume_bbl": 0.0,
                "input_qty": 0.0,
                "input_unit": "BBL",
                "max_bbl": cap_v,
                "is_fixed": False,
                "specs": copy.deepcopy(tk_coa["specs"]),
                "_is_candidate": True,
            })

    common_kwargs = dict(
        volume_mode=payload.get("volume_mode"),
        target_total_bbl=payload.get("target_total_bbl"),
        min_total_bbl=payload.get("min_total_bbl"),
        max_total_bbl=payload.get("max_total_bbl"),
        whole_railcars=bool(payload.get("whole_railcars", True)),
        min_active_bbl=payload.get("min_active_bbl"),
        max_active_streams=payload.get("max_active_streams"),
        prefer_fewer_streams=bool(payload.get("prefer_fewer_streams", True)),
        grade_economics=bool(payload.get("grade_economics", True)),
        price_basis=str(payload.get("price_basis") or "bbl"),
        sell_price_per_bbl=payload.get("sell_price_per_bbl"),
        sell_price_per_mt=payload.get("sell_price_per_mt"),
        unpriced_mode=str(payload.get("unpriced_mode") or "zero"),
        conserve_indices=payload.get("conserve_indices"),
        burn_indices=payload.get("burn_indices"),
        custom_weights=payload.get("custom_weights"),
        giveaway_spec=payload.get("giveaway_spec"),
        headroom_pct=payload.get("headroom_pct"),
        spec_aims=payload.get("spec_aims"),
        soft_specs=payload.get("soft_specs"),
        missing_spec_policy=payload.get("missing_spec_policy"),
        model_config=payload.get("model_config"),
        spec_profile=payload.get("spec_profile"),
        custom_limits=payload.get("custom_limits"),
        receiving_tank=recv_tank,
        blend_mode=blend_mode,
        forbid_h2s_scavenger=bool(payload.get("forbid_h2s_scavenger", False)),
        delivery_temp_f=payload.get("delivery_temp_f"),
        econ_sliders=payload.get("econ_sliders"),
    )

    req_obj = str(payload.get("objective") or "min_change")
    try:
        opt = blending.optimize_blend(raw_comps, objective=req_obj, **common_kwargs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    def extract_clean_components(opt_dict: dict) -> tuple[list[dict], list[str]]:
        solved_list = opt_dict["prediction"]["components"]
        out_comps: list[dict] = []
        added_tids: list[str] = []
        for orig_c, solved_c in zip(raw_comps, solved_list):
            v_b = float(solved_c.get("volume_bbl") or 0.0)
            if orig_c.get("_is_candidate") and v_b <= 1e-2:
                continue
            merged = copy.deepcopy(orig_c)
            merged.pop("_is_candidate", None)
            merged["volume_bbl"] = solved_c["volume_bbl"]
            merged["input_qty"] = solved_c["input_qty"]
            merged["input_unit"] = solved_c["input_unit"]
            if orig_c.get("_is_candidate") and orig_c.get("tank_id"):
                added_tids.append(str(orig_c["tank_id"]))
            out_comps.append(merged)
        return out_comps, added_tids

    new_comps, added_tanks = extract_clean_components(opt)
    eval_out = charybdis_evaluate({**payload, "components": new_comps})

    # An LP-optimal alternative can still require a blend lab test; keep both verdicts.
    alternatives: list[dict] = []
    if payload.get("include_alternatives", True):
        def sig_of(comp_list: list[dict]) -> dict[str, float]:
            return {
                f"{c.get('source_kind')}:{c.get('tank_id') or c.get('label') or idx}": float(c.get("volume_bbl") or 0.0)
                for idx, c in enumerate(comp_list)
                if float(c.get("volume_bbl") or 0.0) > 1.0
            }

        seen_sigs = [sig_of(new_comps)]
        has_any_cost = any(c.get("cost_per_bbl") not in (None, "") for c in raw_comps)
        has_prev_vol = any(not c.get("_is_candidate") and float(c.get("volume_bbl") or 0.0) > 0 for c in raw_comps)
        clim = blending.clean_custom_limits(payload.get("custom_limits"))
        first_max_spec = next((k for k, b in clim.items() if "max" in b and k not in SEDIMENT_LABELS), None)
        if not first_max_spec:
            rules = blending.build_effective_profile(payload.get("spec_profile"), clim)["rules"]
            first_max_spec = next((r["key"] for r in rules if r.get("max") is not None and r["key"] not in SEDIMENT_LABELS), None)

        sister_specs: list[tuple[str, str, dict]] = []
        if req_obj != "min_change" and has_prev_vol:
            sister_specs.append(("Closest to Current", "min_change", {}))
        if req_obj != "min_cost" and has_any_cost:
            sister_specs.append(("Lowest Cost", "min_cost", {}))
        if first_max_spec and req_obj not in ("min_giveaway", "min_sulfur_giveaway"):
            g_lbl = {"sulfur": "Max Sulfur (Min Giveaway)", "visc50": "Max Visc (Min Giveaway)", "alsi": "Max Al+Si"}.get(
                first_max_spec, f"Tight {first_max_spec.upper()}"
            )
            sister_specs.append((g_lbl, "min_giveaway", {"giveaway_spec": first_max_spec}))
        if req_obj != "max_volume":
            sister_specs.append(("Max Modeled Volume", "max_volume", {"volume_mode": "free", "target_total_bbl": None}))

        for alt_lbl, alt_obj, overrides in sister_specs:
            if len(alternatives) >= 3:
                break
            try:
                alt_kw = {**common_kwargs, **overrides}
                alt_res = blending.optimize_blend(raw_comps, objective=alt_obj, **alt_kw)
                if alt_res["solver_status"] != "optimal":
                    continue
                alt_comps, alt_added = extract_clean_components(alt_res)
                alt_sig = sig_of(alt_comps)
                all_keys = set().union(alt_sig.keys(), *(s.keys() for s in seen_sigs))
                is_distinct = all(
                    max((abs(alt_sig.get(k, 0.0) - prev_s.get(k, 0.0)) for k in all_keys), default=0.0) >= 150.0
                    for prev_s in seen_sigs
                )
                if not is_distinct:
                    continue
                seen_sigs.append(alt_sig)
                alt_pred = alt_res["prediction"]
                alternatives.append({
                    "label": alt_lbl,
                    "solver_status": alt_res["solver_status"],
                    "status": alt_res["status"],
                    "unverified_specs": alt_res["unverified_specs"],
                    "sediment_evidence": alt_pred["sediment_evidence"],
                    "objective": alt_obj,
                    "volume_mode": alt_res["volume_mode"],
                    "total_bbl": alt_pred["total_bbl"],
                    "cost_per_bbl": (alt_pred.get("economics") or {}).get("avg_cost_per_bbl"),
                    "headline": alt_pred["headline"],
                    "binding_specs": alt_res["binding_specs"],
                    "bottlenecks": alt_res["bottlenecks"],
                    "added_tanks": alt_added,
                    "components": alt_comps,
                })
            except ValueError:  # an infeasible sister strategy is optional
                continue

    return {
        "engine_version": 2,
        "status": opt["status"],
        "solver_status": opt["solver_status"],
        "unverified_specs": opt["unverified_specs"],
        "sediment_evidence": eval_out["sediment_evidence"],
        "objective": opt["objective"],
        "volume_mode": opt["volume_mode"],
        "headroom_pct": opt["headroom_pct"],
        "effective_aims": opt["effective_aims"],
        "buffer_flexed": opt["buffer_flexed"],
        "active_streams": opt.get("active_streams", 0),
        "streams_consolidated": opt.get("streams_consolidated", 0),
        "target_grade": opt.get("target_grade"),
        "hsfo_in_lsfo_bbl": opt.get("hsfo_in_lsfo_bbl", 0.0),
        "lsfo_in_hsfo_bbl": opt.get("lsfo_in_hsfo_bbl", 0.0),
        "message": opt["message"],
        "violated_specs": opt["violated_specs"],
        "infeasibility_details": opt["infeasibility_details"],
        "soft_missed": opt["soft_missed"],
        "binding_specs": opt["binding_specs"],
        "bottlenecks": opt["bottlenecks"],
        "missing_cost_streams": opt["missing_cost_streams"],
        "added_tanks": added_tanks,
        "alternatives": alternatives,
        "evaluation_result": eval_out,
    }


def _enrich_staged_plan_with_live_tanks(payload: dict) -> dict:
    """Fill missing shore-tank capacities, drain floors, opening balances, and COAs from live terminal state."""
    enriched = copy.deepcopy(payload)
    pools = enriched.get("pools") or []
    parcel = enriched.get("parcel") if isinstance(enriched.get("parcel"), dict) else {}
    parcels = enriched.get("parcels") if isinstance(enriched.get("parcels"), list) else []
    first_parcel = parcels[0] if (parcels and isinstance(parcels[0], dict)) else parcel
    target_day = domain.parse_date(
        enriched.get("target_date") or parcel.get("target_date") or first_parcel.get("target_date")
    ) or today()
    need_live = any(
        isinstance(p, dict) and p.get("tank_id") and (
            p.get("use_live_tank")
            or p.get("gross_safe_fill") is None
            or not p.get("opening_specs")
        )
        for p in pools
    )
    if not need_live:
        return enriched
    with db.session() as conn:
        ds = domain.load(conn)
    tanks_map = _tank_context_map(ds, target_day, today())
    for p in pools:
        if not isinstance(p, dict):
            continue
        tid = str(p.get("tank_id") or "")
        tk = tanks_map.get(tid)
        if not tk:
            continue
        if p.get("gross_safe_fill") is None and tk.get("gross_safe_fill") is not None:
            p["gross_safe_fill"] = tk["gross_safe_fill"]
        if p.get("critical_heel") is None and tk.get("critical_heel") is not None:
            p["critical_heel"] = tk["critical_heel"]
        if p.get("min_circ") is None and tk.get("min_circ") is not None:
            p["min_circ"] = tk["min_circ"]
        if p.get("opening_bbl") is None and tk.get("projected_bbl") is not None:
            p["opening_bbl"] = max(0.0, float(tk["projected_bbl"]))
        if not p.get("grade") and tk.get("grade"):
            p["grade"] = tk["grade"]
        if not p.get("opening_specs") and tk.get("coa") and tk["coa"].get("specs"):
            p["opening_specs"] = copy.deepcopy(tk["coa"]["specs"])
            p["coa_id"] = tk["coa"].get("id")
    return enriched


@app.post("/api/charybdis/staged/evaluate")
def charybdis_staged_evaluate(payload: dict = Body(...)):
    """Evaluate a multi-stage pooling plan (incoming streams -> intermediate tanks -> 1..K outgoing parcels)."""
    try:
        enriched = _enrich_staged_plan_with_live_tanks(payload)
        return pooling.evaluate_staged_plan(enriched)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.post("/api/charybdis/staged/optimize")
def charybdis_staged_optimize(payload: dict = Body(...)):
    """Jointly optimize receipts, optional bypass, and intermediate draws across 1..K outgoing parcels."""
    try:
        enriched = _enrich_staged_plan_with_live_tanks(payload)
        return pooling.optimize_staged_plan(
            enriched,
            objective=str(payload.get("objective") or "max_margin"),
            giveaway_spec=str(payload.get("giveaway_spec") or "sulfur"),
            avoid_high_compat_risk=bool(payload.get("avoid_high_compat_risk", False)),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.post("/api/charybdis/staged/materialize")
def charybdis_staged_materialize(payload: dict = Body(...)):
    """Save a Staged Plan into the Blends Library as linked Stage 1 In-Tank blends + 1..K Stage 2 Inline Out parcels."""
    t = today()
    enriched = _enrich_staged_plan_with_live_tanks(payload)
    plan = pooling.normalize_staged_plan(enriched)
    ev = pooling.evaluate_staged_plan(plan)
    if ev["summary"]["parcel_gross_bbl"] <= 1e-6:
        raise HTTPException(422, "Set positive tank draws or shore-loop volumes before saving linked blends.")
    if ev["ledger_issues"]:
        raise HTTPException(422, ev["ledger_issues"][0])

    base_name = plan["name"] or "Staged Blend Plan"
    default_date = plan["target_date"] or t.isoformat()
    status = str(payload.get("status") or "potential").strip().lower()
    if status not in BLEND_STATUSES:
        status = "potential"

    feeds = plan["feeds"]
    pools = plan["pools"]
    parcels = plan["parcels"]
    receipts = plan["flows"]["receipts"]
    bypass = plan["flows"]["bypass"]
    draws = plan["flows"]["draws"]

    saved_intermediates: list[dict] = []
    pool_link_meta: dict[int, dict] = {}
    saved_parcel_ids: list[int] = []

    with db.session() as conn:
        with _writing(conn):
            for l, p in enumerate(pools):
                pr = ev["pools"][l]
                if pr["receipts_bbl"] <= 0 and pr["draw_bbl"] <= 0:
                    continue
                is_real_tank = bool(conn.execute("SELECT 1 FROM tanks WHERE id=?", (p["tank_id"],)).fetchone())
                stage1_comps: list[dict] = []
                if p["opening_bbl"] > 1e-6:
                    stage1_comps.append({
                        "source_kind": "HEEL" if is_real_tank else "ADHOC",
                        "tank_id": p["tank_id"] if is_real_tank else None,
                        "coa_id": p.get("coa_id") if is_real_tank else None,
                        "label": f"{p['label']} Heel",
                        "volume_bbl": round(p["opening_bbl"], 2),
                        "input_qty": round(p["opening_bbl"], 2),
                        "input_unit": "BBL",
                        "is_fixed": True,
                        "cost_per_bbl": p["opening_cost_per_bbl"],
                        "solvency_role": p["opening_solvency_role"],
                        "specs": copy.deepcopy(p["opening_specs"]),
                    })
                for i, f in enumerate(feeds):
                    x_il = receipts[i][l]
                    if x_il > 1e-6:
                        stage1_comps.append({
                            "source_kind": f["source_kind"],
                            "tank_id": f.get("tank_id"),
                            "delivery_unit_id": f.get("delivery_unit_id"),
                            "coa_id": f.get("coa_id"),
                            "source_blend_id": f.get("source_blend_id"),
                            "source_forecast_id": f.get("source_forecast_id"),
                            "source_evidence": f.get("source_evidence"),
                            "label": f["label"],
                            "volume_bbl": round(x_il, 2),
                            "input_qty": round(x_il, 2),
                            "input_unit": "BBL",
                            "cost_per_bbl": f["cost_per_bbl"],
                            "solvency_role": f["solvency_role"],
                            "specs": copy.deepcopy(f["specs"]),
                        })

                inter_payload = {
                    "name": f"{base_name} · Stage 1 ({p['label']})"[:100],
                    "status": status,
                    "blend_mode": "in_tank" if is_real_tank else "what_if",
                    "target_date": default_date,
                    "location": plan["location"],
                    "receiving_tank_id": p["tank_id"] if is_real_tank else None,
                    "target_grade": p.get("grade") or parcels[0].get("target_grade"),
                    "spec_profile": parcels[0]["spec_profile"],
                    "custom_limits": parcels[0]["custom_limits"],
                    "target_total_bbl": round(pr["post_receipt_gross_bbl"], 2),
                    "model_config": plan["model_config"],
                    "delivery_temp_f": parcels[0]["delivery_temp_f"],
                    "notes": (
                        f"Staged Plan intermediate pool {p['label']}. Drawable: {pr['drawable_bbl']:,.0f} bbl · "
                        f"Total planned draw: {pr['draw_bbl']:,.0f} bbl · Ending stock: {pr['ending_bbl']:,.0f} bbl."
                    ),
                    "components": stage1_comps,
                }
                vals, comps, pred = _clean_blend_payload(conn, inter_payload)
                vals["blend_code"] = domain.next_blend_code(conn, vals["target_date"])
                bid = _insert(conn, "blends", vals)
                for c in comps:
                    c_row = {k: v for k, v in c.items() if not k.startswith("_")}
                    c_row["blend_id"] = bid
                    _insert(conn, "blend_components", c_row)
                _capture_forecast(conn, bid, vals, pred, timing="saved")
                latest_f = _latest_forecast(conn, bid)
                fid = latest_f["id"] if latest_f else None
                saved_intermediates.append({
                    "id": bid,
                    "blend_code": vals["blend_code"],
                    "name": vals["name"],
                    "tank_id": p["tank_id"],
                })
                pool_link_meta[l] = {
                    "bid": bid,
                    "fid": fid,
                    "blend_code": vals["blend_code"],
                    "label": p["label"],
                    "drawable_bbl": pr["drawable_bbl"],
                    "delivered_cost_per_bbl": pr["delivered_cost_per_bbl"],
                    "predicted_specs": pred["predicted_specs"],
                }

            # Stage 2: Create an Inline Out blend for each active outgoing parcel j
            for j, pr_cfg in enumerate(parcels):
                pe = ev["parcels"][j]
                if pe["gross_bbl"] <= 1e-6:
                    continue
                parcel_comps: list[dict] = []
                used_codes: list[str] = []
                for l, p in enumerate(pools):
                    y_lj = draws[l][j]
                    if y_lj > 1e-6 and l in pool_link_meta:
                        meta = pool_link_meta[l]
                        other_draws = sum(draws[l][m] for m in range(len(parcels)) if m != j)
                        avail_for_j = max(y_lj, meta["drawable_bbl"] - other_draws)
                        used_codes.append(meta["blend_code"])
                        parcel_comps.append({
                            "source_kind": "BLEND",
                            "source_blend_id": meta["bid"],
                            "source_forecast_id": meta["fid"],
                            "source_evidence": "predicted",
                            "label": f"{meta['blend_code']} · {meta['label']}",
                            "volume_bbl": round(y_lj, 2),
                            "input_qty": round(y_lj, 2),
                            "input_unit": "BBL",
                            "max_bbl": round(avail_for_j, 2),
                            "cost_per_bbl": meta["delivered_cost_per_bbl"],
                            "specs": copy.deepcopy(meta["predicted_specs"]),
                        })

                for i, f in enumerate(feeds):
                    z_ij = bypass[i][j]
                    if z_ij > 1e-6:
                        other_byp = sum(bypass[i][m] for m in range(len(parcels)) if m != j) + sum(receipts[i])
                        avail_byp = max(z_ij, f["avail_bbl"] - other_byp)
                        parcel_comps.append({
                            "source_kind": f["source_kind"],
                            "tank_id": f.get("tank_id"),
                            "delivery_unit_id": f.get("delivery_unit_id"),
                            "coa_id": f.get("coa_id"),
                            "source_blend_id": f.get("source_blend_id"),
                            "source_forecast_id": f.get("source_forecast_id"),
                            "source_evidence": f.get("source_evidence"),
                            "label": f"{f['label']} (Shore loop)",
                            "volume_bbl": round(z_ij, 2),
                            "input_qty": round(z_ij, 2),
                            "input_unit": "BBL",
                            "max_bbl": round(avail_byp, 2),
                            "cost_per_bbl": f["cost_per_bbl"],
                            "solvency_role": f["solvency_role"],
                            "specs": copy.deepcopy(f["specs"]),
                        })

                suffix = "Final Parcel" if (len(parcels) == 1 and pr_cfg["name"] == base_name) else pr_cfg["name"]
                parcel_payload = {
                    "name": f"{base_name} · {suffix}"[:100],
                    "status": status,
                    "blend_mode": "inline_out",
                    "target_date": pr_cfg["target_date"] or default_date,
                    "location": pr_cfg["location"] or plan["location"],
                    "target_grade": pr_cfg.get("target_grade"),
                    "spec_profile": pr_cfg["spec_profile"],
                    "custom_limits": pr_cfg["custom_limits"],
                    "target_total_bbl": round(pe["gross_bbl"], 2),
                    "sell_price_per_bbl": pr_cfg["sell_price_per_bbl"],
                    "sell_price_per_mt": pr_cfg["sell_price_per_mt"],
                    "delivery_temp_f": pr_cfg["delivery_temp_f"],
                    "econ_sliders": pr_cfg["econ_sliders"],
                    "model_config": pr_cfg["model_config"],
                    "notes": (
                        f"Staged Plan outgoing parcel ({pr_cfg['name']}) linked to {', '.join(used_codes) or 'shore-loop supplies'}. "
                        f"Ending intermediate stock: {ev['summary']['total_ending_bbl']:,.0f} bbl."
                    ),
                    "components": parcel_comps,
                }
                p_vals, p_comps, p_pred = _clean_blend_payload(conn, parcel_payload)
                p_vals["blend_code"] = domain.next_blend_code(conn, p_vals["target_date"])
                p_bid = _insert(conn, "blends", p_vals)
                for c in p_comps:
                    c_row = {k: v for k, v in c.items() if not k.startswith("_")}
                    c_row["blend_id"] = p_bid
                    _insert(conn, "blend_components", c_row)
                _capture_forecast(conn, p_bid, p_vals, p_pred, timing="saved")
                saved_parcel_ids.append(p_bid)

        ds = domain.load(conn)
        parcel_views = []
        for p_bid in saved_parcel_ids:
            p_row = dict(conn.execute("SELECT * FROM blends WHERE id = ?", (p_bid,)).fetchone())
            parcel_views.append(_blend_view(conn, p_row, ds, t))

    return {
        "intermediates": saved_intermediates,
        "parcel_blends": parcel_views,
        "parcel_blend": parcel_views[0] if parcel_views else None,
    }


@app.post("/api/charybdis/calc/parse-coa")
async def charybdis_parse_coa(file: UploadFile = File(...)):
    """Parse an ad-hoc spot offer COA (PDF, .msg, .eml, .xlsx, .txt) into stream specs without filing in vault."""
    raw_bytes = await file.read()
    fname = file.filename or "spot_coa.pdf"
    suffix = Path(fname).suffix or ".pdf"
    with tempfile.TemporaryDirectory(prefix="charybdis_coa_") as tmpdir:
        tmp_path = Path(tmpdir) / f"upload{suffix}"
        tmp_path.write_bytes(raw_bytes)
        text = ""
        sent = None
        sender = ""
        try:
            msg = mailread.read(tmp_path)
            if msg is not None:
                text = msg.full_text()
                sent = msg.sent if msg.is_mail else None
                sender = msg.sender_email or ""
        except Exception:
            msg = None
        if not text:
            try:
                text = vault.extract_text(tmp_path)
            except Exception:
                text = raw_bytes.decode("utf-8", errors="ignore")

    with db.session() as conn:
        tank_ids = [r["id"] for r in conn.execute("SELECT id FROM tanks ORDER BY sort_order")]
    prop = coa.propose_unit(fname, text, tank_ids, today(), sent=sent, sender=sender)
    specs = _stream_intake_specs(text, prop.get("specs"))
    label = prop.get("unit_name") or (f"Tank {prop['tank_id']}" if prop.get("tank_id") else Path(fname).stem[:40])
    return {
        "label": label,
        "unit_type": prop.get("unit_type") or "ADHOC",
        "volume_bbl": prop.get("volume_bbl"),
        "sample_date": prop.get("sample_date"),
        "lab": prop.get("lab"),
        "specs": specs,
    }


@app.post("/api/charybdis/calc/parse-text")
def charybdis_parse_text(payload: dict = Body(...)):
    """Parse pasted lab text or quick shorthand ('API 21.4, Visc 50C 4.1, S 0.14, Flash 158F') into stream specs."""
    text = str(payload.get("text") or "").strip()
    if not text:
        raise HTTPException(422, "Paste COA text or shorthand figures first")
    with db.session() as conn:
        tank_ids = [r["id"] for r in conn.execute("SELECT id FROM tanks ORDER BY sort_order")]
    prop = coa.propose_unit("pasted.txt", text, tank_ids, today())
    specs = _stream_intake_specs(text, prop.get("specs"))
    if not specs:
        raise HTTPException(422, "Could not recognize any COA specs — try e.g. 'API 21.4, Visc 50C 4.1, S 0.14, Flash 158F'")
    return {
        "label": str(payload.get("label") or "").strip() or prop.get("unit_name") or "Spot Parcel",
        "volume_bbl": prop.get("volume_bbl"),
        "specs": specs,
    }


# --------------------------------------------------------------------------- Saved Blends Library CRUD & Push

def _would_create_blend_cycle(conn, blend_id: int | None, source_blend_id: int) -> bool:
    """Return True if referencing `source_blend_id` from `blend_id` would create a direct or indirect cycle."""
    if blend_id is None:
        return False
    if source_blend_id == blend_id:
        return True
    visited: set[int] = set()
    stack = [source_blend_id]
    while stack:
        cur_id = stack.pop()
        if cur_id == blend_id:
            return True
        if cur_id in visited:
            continue
        visited.add(cur_id)
        for row in conn.execute(
            "SELECT source_blend_id FROM blend_components WHERE blend_id = ? AND source_blend_id IS NOT NULL",
            (cur_id,),
        ):
            nxt = row["source_blend_id"]
            if nxt is not None and nxt not in visited:
                stack.append(int(nxt))
    return False


def _specs_fingerprint(specs: list[dict]) -> dict[tuple, tuple]:
    """Compact fingerprint of numeric/qualifier COA specs for saved-blend drift checks."""
    out = {}
    for s in specs or []:
        if not isinstance(s, dict):
            continue
        k = str(s.get("key") or s.get("name") or "").strip().lower()
        if not k:
            continue
        val = s.get("value")
        try:
            num = float(val) if val not in (None, "") else None
        except (TypeError, ValueError):
            num = str(val).strip()
        qual = str(s.get("qualifier") or "").strip()
        identity = (k, *(str(s.get(f) or "") for f in ("method", "procedure", "sample_id", "replicate_id")))
        out[identity] = (num, qual, s.get("unit"), s.get("evidence"), s.get("coverage_mass_pct"))
    return out


def _component_specs(raw):
    """Keep provenance, unknown properties and old explicit keys (notably untyped sediment)."""
    out = []
    for spec in blending._parse_specs_list(raw):
        if not isinstance(spec, dict):
            continue
        try:
            clean_row = coa.clean_specs([spec])
        except ValueError:
            clean_row = []
        # A trace discarded by clean_specs no longer describes the edited reading.
        s = {**{k: v for k, v in spec.items() if k not in coa.VISC_TRACE_FIELDS},
             **(clean_row[0] if clean_row else {})}
        if spec.get("key"):
            s["key"] = spec["key"]
        out.append(s)
    return out


def _assumed_study_reading(s):
    viscosity = s.get("key") == "visc" or s.get("key") in VISC_TEMP_KEYS.values()
    return {**{k: v for k, v in s.items() if k not in coa.VISC_TRACE_FIELDS},
            "_override": True, "evidence": "assumed",
            **({"coverage_volume_pct": 0.0} if viscosity else {}),
            **({"coverage_mass_pct": 0.0} if s.get("key") in SEDIMENT_LABELS or viscosity and "coverage_mass_pct" in s else {})}


def _predict_study(components, **settings):
    pred = blending.predict_blend(components, **settings)
    # The physical model discards coverage from synthetic overrides; retain the input's
    # explicit assumption label in the returned/exported component, not a new "baseline".
    for c in pred["components"]:
        c["specs"] = [_assumed_study_reading(s) if s.get("_override") else s for s in c["specs"]]
    return pred


def _inherited_specs(rows, reference=None, *, versioned_reference=True):
    """Keep a saved baseline's coverage only on its actual value, never a desk edit."""
    original = defaultdict(list)
    for r in reference or []:
        if isinstance(r, dict):
            original[r.get("key")].append(r)

    def signature(s):
        value = str(s.get("value", "")).strip()
        op = re.match(r"^(<=|>=|[<>≤≥=])\s*", value)
        qualifier = op[1] if op else (s.get("qualifier") or "")
        if op:
            value = value[op.end():]
        try:
            value = float(value)
        except ValueError:
            pass
        return value, {"<=": "≤", ">=": "≥", "=": ""}.get(qualifier, qualifier), str(s.get("unit") or "").strip().lower()

    result = []
    for s in rows:
        group = original[s.get("key")]
        old = group[0] if len(group) == 1 else next((r for r in group if all(
            r.get(k) == s.get(k) for k in ("method", "procedure", "sample_id", "replicate_id")) and signature(r) == signature(s)), None)
        if platts_specs._sediment_assumption(s):
            result.append(_assumed_study_reading(s))
        elif reference is not None and (not old or signature(old) != signature(s)):
            result.append(_assumed_study_reading({k: s[k] for k in ("key", "label", "value", "unit") if k in s}))
        elif old and platts_specs._sediment_assumption(old):
            result.append(_assumed_study_reading(s))
        elif s.get("key") in SEDIMENT_LABELS:
            # A client cannot inflate (or accidentally strip) coverage when copying a saved row.
            if old and versioned_reference:
                fields = ("evidence", "coverage_mass_pct", "bound_kind")
                s = {**{k: v for k, v in s.items() if k not in fields}, **{k: old[k] for k in fields if k in old}}
            result.extend(synthetic_sediment([s]))
        else:
            result.append(s)
    return result


def _source_forecast_specs(conn, bid, fid):
    """Only a named forecast of this source can supply evidence to a carried snapshot."""
    if not fid:
        return None
    row = conn.execute("SELECT snapshot FROM blend_forecasts WHERE blend_id=? AND id=?", (bid, fid)).fetchone()
    return json.loads(row["snapshot"]).get("predicted_specs") if row else None


def _study_components(components):
    """Validate copied prediction evidence before evaluation/optimization, not only on a save."""
    comps = copy.deepcopy(components)
    for c in comps:
        rows = blending._parse_specs_list(c.get("specs") if c.get("specs") is not None else c.get("specs_snapshot"))
        if any(isinstance(s, dict) and "visc_trace_for" in s for s in rows):
            # Recheck the trace's bound value, unit and reported temperature just as a persisted save does.
            c["specs"] = [_component_specs([s])[0] if isinstance(s, dict) and "visc_trace_for" in s else s for s in rows]
    if not any(c.get("source_blend_id") or c.get("predicted") or c.get("source_evidence") in
               ("predicted", "historical_average") for c in comps):
        return comps
    with db.session() as conn:
        for c in comps:
            bid = c.get("source_blend_id")
            if not (bid or c.get("predicted") or c.get("source_evidence") in ("predicted", "historical_average")):
                continue
            ref = None
            versioned_reference = True
            if bid:
                ref = _source_forecast_specs(conn, bid, c.get("source_forecast_id"))
                versioned_reference = ref is not None
                if ref is None and c.get("id"):
                    prior = conn.execute("SELECT specs_snapshot FROM blend_components WHERE id=? AND source_blend_id=? "
                                         "AND source_forecast_id IS NULL",
                                         (c["id"], bid)).fetchone()
                    if prior:
                        ref = json.loads(prior["specs_snapshot"] or "[]")
            elif c.get("delivery_unit_id"):
                r = conn.execute("SELECT specs FROM delivery_units WHERE id=?", (c["delivery_unit_id"],)).fetchone()
                if r:
                    ref = json.loads(r["specs"] or "[]")
            rows = blending._parse_specs_list(c.get("specs", c.get("specs_snapshot")))
            c["specs"] = _inherited_specs(rows, ref, versioned_reference=versioned_reference)
    return comps


def _ref(value):
    return str(value).strip()[:250] if value not in (None, "") else None


def _clean_blend_payload(conn, payload: dict, existing: dict | None = None) -> tuple[dict, list[dict], dict]:
    cur = dict(existing or {})
    name = " ".join(str(payload.get("name", cur.get("name") or "")).split())[:100]
    if not name:
        raise HTTPException(422, "Enter a name for this blend")

    status = str(payload.get("status", cur.get("status") or "potential")).strip().lower()
    if status not in BLEND_STATUSES:
        raise HTTPException(422, f"Invalid blend status {status!r}")

    blend_mode = str(payload.get("blend_mode", cur.get("blend_mode") or "in_tank")).strip().lower()
    if blend_mode not in BLEND_MODES:
        raise HTTPException(422, f"Invalid blend mode {blend_mode!r}")

    raw_date = payload.get("target_date", cur.get("target_date"))
    target_date = date.fromisoformat(str(raw_date)[:10]).isoformat() if raw_date else today().isoformat()

    location = str(payload.get("location", cur.get("location") or "BOSTCO")).strip().upper() or "BOSTCO"
    target_grade = str(payload.get("target_grade", cur.get("target_grade") or "")).strip().upper() or None

    spec_profile = str(payload.get("spec_profile", cur.get("spec_profile") or "USGC_MF_05")).strip().upper()
    if spec_profile not in blending.BLEND_PROFILES:
        spec_profile = "USGC_MF_05"

    custom_limits = blending.clean_custom_limits(
        payload["custom_limits"] if "custom_limits" in payload else cur.get("custom_limits")
    )
    model_config = blending.clean_model_config(
        payload["model_config"] if "model_config" in payload else cur.get("model_config")
    )

    recv_tank = payload.get("receiving_tank_id", cur.get("receiving_tank_id")) or None
    if recv_tank:
        _check_tank(conn, recv_tank)

    include_heel = 1 if payload.get("include_heel", cur.get("include_heel", 1)) in (True, 1, "1", "true") else 0
    pinned = 1 if payload.get("pinned", cur.get("pinned", 0)) in (True, 1, "1", "true") else 0

    def opt_float(key):
        val = payload[key] if key in payload else cur.get(key)
        if val in (None, ""):
            return None
        return float(str(val).replace(",", ""))

    target_total_bbl = opt_float("target_total_bbl")
    entry_unit = payload.get("quantity_entry_unit", cur.get("quantity_entry_unit"))
    if entry_unit not in (None, "BBL", "KB", "MT", "PCT"):
        raise HTTPException(422, "Invalid Studio quantity-entry unit")
    sell_price = opt_float("sell_price_per_bbl")

    movement_id = payload["movement_id"] if "movement_id" in payload else cur.get("movement_id")
    if movement_id in ("", None):
        movement_id = None
    else:
        movement_id = int(movement_id)
        _movement_or_404(conn, movement_id)

    actual_coa_id = payload["actual_coa_id"] if "actual_coa_id" in payload else cur.get("actual_coa_id")
    actual_coa_id = int(actual_coa_id) if actual_coa_id not in (None, "") else None

    notes = str(payload.get("notes", cur.get("notes") or "")).strip()[:4000] or None

    raw_comps = payload.get("components")
    cleaned_comps: list[dict] = []
    if raw_comps is not None:
        # Older Studio clients do not send provenance fields. Preserve them only for
        # an unambiguous unchanged source, never by position across a recipe reorder.
        prior_sources = defaultdict(list)
        lineage_keys = ("source_kind", "tank_id", "delivery_unit_id", "source_blend_id", "coa_id", "label")
        if cur.get("id"):
            for old in conn.execute("SELECT * FROM blend_components WHERE blend_id=?", (cur["id"],)):
                prior_sources[tuple(old[k] for k in lineage_keys)].append(old)
        for idx, rc in enumerate(raw_comps):
            sk = str(rc.get("source_kind") or "TANK").strip().upper()
            if sk not in BLEND_SOURCE_KINDS:
                sk = "ADHOC"
            tid = rc.get("tank_id") or None
            if tid:
                _check_tank(conn, tid)
            uid = int(rc["delivery_unit_id"]) if rc.get("delivery_unit_id") not in (None, "") else None
            if uid is not None:
                exists_u = conn.execute("SELECT 1 FROM delivery_units WHERE id = ?", (uid,)).fetchone()
                if not exists_u:
                    uid = None
            src_bid = int(rc["source_blend_id"]) if rc.get("source_blend_id") not in (None, "") else None
            src_blend_row = None
            if src_bid is not None:
                if _would_create_blend_cycle(conn, cur.get("id") if cur else None, src_bid):
                    raise HTTPException(422, "Cannot use a blend as an input to itself (circular blend reference).")
                src_blend_row = conn.execute(
                    "SELECT id, blend_code, name, predicted_specs FROM blends WHERE id = ?",
                    (src_bid,),
                ).fetchone()
                if not src_blend_row:
                    src_bid = None
            coa_id = int(rc["coa_id"]) if rc.get("coa_id") not in (None, "") else None
            lbl = " ".join(str(rc.get("label") or tid or (f"{src_blend_row['blend_code']} · {src_blend_row['name']}" if src_blend_row else f"Stream {idx + 1}")).split())[:80]
            i_unit = str(rc.get("input_unit") or "BBL").strip().upper()
            if i_unit not in BLEND_UNITS:
                i_unit = "BBL"
            raw_sp = rc.get("specs") if "specs" in rc else rc.get("specs_snapshot")
            parsed_sp = blending._parse_specs_list(raw_sp)
            candidates = prior_sources.get((sk, tid, uid, src_bid, coa_id, lbl), [])
            matched = next((r for r in candidates if r["id"] == rc.get("id")), None)
            if not matched and len(candidates) == 1:
                matched = candidates[0]
            provenance = {key: _ref(rc.get(key, matched[key] if matched else None)) for key in db.COMPONENT_PROVENANCE}
            reference = None
            versioned_reference = True
            if sk == "BLEND" and src_blend_row:
                # Only pick the current source by default when actually loading its values.
                # An existing or supplied snapshot is not identified by coincident numbers.
                fid = provenance["source_forecast_id"]
                if fid and "source_forecast_id" not in rc and matched and raw_sp is not None and (
                        _specs_fingerprint(parsed_sp) != _specs_fingerprint(json.loads(matched["specs_snapshot"] or "[]"))):
                    provenance["source_forecast_id"] = fid = None
                if not fid and not matched and raw_sp is None:
                    latest = _latest_forecast(conn, src_bid)
                    if latest:
                        provenance["source_forecast_id"] = fid = latest["id"]
                    else:
                        parsed_sp = blending._parse_specs_list(src_blend_row["predicted_specs"])
                reference = _source_forecast_specs(conn, src_bid, fid)
                versioned_reference = reference is not None
                if reference is None and matched and (not matched["source_forecast_id"] or "source_forecast_id" not in rc):
                    reference = json.loads(matched["specs_snapshot"] or "[]")
                if raw_sp is None:
                    if matched and _ref(fid) == _ref(matched["source_forecast_id"]):
                        parsed_sp = json.loads(matched["specs_snapshot"] or "[]")
                    elif reference is not None:
                        parsed_sp = reference
            sp_clean = _component_specs(parsed_sp)
            if sk == "BLEND":
                provenance["source_evidence"] = "predicted"
            elif sk == "COUNTERPARTY_AVG":
                provenance["source_evidence"] = "historical_average"
            elif rc.get("predicted"):
                provenance["source_evidence"] = "predicted"
            elif rc.get("_customSpecsEdited") and provenance.get("source_evidence") not in {"predicted", "historical_average"}:
                provenance["source_evidence"] = "study_input"
            elif not provenance.get("source_evidence") or (matched and "source_evidence" not in rc and
                    _specs_fingerprint(sp_clean) != _specs_fingerprint(json.loads(matched["specs_snapshot"] or "[]"))):
                source = None
                if uid:
                    source = conn.execute("SELECT specs,lab,notes FROM delivery_units WHERE id=?", (uid,)).fetchone()
                elif coa_id:
                    source = conn.execute("SELECT specs,lab,notes FROM coas WHERE id=?", (coa_id,)).fetchone()
                if source and sp_clean and _specs_fingerprint(json.loads(source["specs"])) == _specs_fingerprint(sp_clean):
                    from . import quality_evidence
                    provenance["source_evidence"] = "predicted" if quality_evidence.predicted(dict(source)) else "reported"
                else:
                    provenance["source_evidence"] = "unknown"
            if provenance["source_evidence"] in {"predicted", "historical_average"}:
                if uid and sk != "BLEND":
                    u = conn.execute("SELECT specs FROM delivery_units WHERE id=?", (uid,)).fetchone()
                    if u:
                        reference = json.loads(u["specs"] or "[]")
                sp_clean = _inherited_specs(sp_clean, reference, versioned_reference=versioned_reference)

            props = blending._extract_stream_props(sp_clean, model_config["censored_mode"])
            car_size = rc.get("bbl_per_unit", matched["bbl_per_unit"] if matched else None)
            if car_size not in (None, ""):
                try:
                    car_size = float(car_size)
                    if not math.isfinite(car_size) or car_size <= 0:
                        raise ValueError
                except (TypeError, ValueError):
                    raise HTTPException(422, "Barrels per car must be a positive number") from None
            else:
                car_size = None
            vol_bbl = blending.resolve_component_bbl({**rc, "bbl_per_unit": car_size}, props, target_total_bbl)
            i_qty = float(rc["input_qty"]) if rc.get("input_qty") not in (None, "") else (vol_bbl if i_unit == "BBL" else None)

            cleaned_comps.append({
                **provenance,
                "source_kind": sk,
                "tank_id": tid,
                "delivery_unit_id": uid,
                "source_blend_id": src_bid,
                "coa_id": coa_id,
                "label": lbl,
                "volume_bbl": round(vol_bbl, 2),
                "input_qty": i_qty,
                "input_unit": i_unit,
                "bbl_per_unit": car_size,
                "min_bbl": float(rc["min_bbl"]) if rc.get("min_bbl") not in (None, "") else None,
                "max_bbl": float(rc["max_bbl"]) if rc.get("max_bbl") not in (None, "") else None,
                "is_fixed": 1 if rc.get("is_fixed") in (True, 1, "1", "true") else 0,
                "cost_per_bbl": float(rc["cost_per_bbl"]) if rc.get("cost_per_bbl") not in (None, "") else None,
                "specs_snapshot": json.dumps(sp_clean, ensure_ascii=False),
                "sort_order": idx + 1,
                "_specs_list": sp_clean,
            })

    # Recompute predicted_specs whenever components or model settings are saved
    eval_comps = cleaned_comps if raw_comps is not None or not cur else [
        {**dict(r), "specs": json.loads(r["specs_snapshot"] or "[]")}
        for r in conn.execute("SELECT * FROM blend_components WHERE blend_id = ? ORDER BY sort_order, id", (cur["id"],))
    ]
    pred = blending.predict_blend(
        [{**c, "specs": c.get("_specs_list") or c.get("specs") or []} for c in eval_comps],
        model_config=model_config,
        spec_profile=spec_profile,
        custom_limits=custom_limits,
        blend_mode=blend_mode,
        target_total_bbl=target_total_bbl,
        sell_price_per_bbl=sell_price,
    )

    row_vals = {
        "name": name,
        "status": status,
        "blend_mode": blend_mode,
        "target_date": target_date,
        "location": location,
        "target_grade": target_grade,
        "spec_profile": spec_profile,
        "custom_limits": json.dumps(custom_limits, ensure_ascii=False),
        "model_config": json.dumps(model_config, ensure_ascii=False),
        "receiving_tank_id": recv_tank,
        "include_heel": include_heel,
        # A Studio recipe with an explicitly cleared target must keep its no-target
        # percentage basis when reopened. Older callers still get the inferred target.
        "target_total_bbl": target_total_bbl if entry_unit else (target_total_bbl or round(pred["total_bbl"], 2)),
        "quantity_entry_unit": entry_unit,
        "sell_price_per_bbl": sell_price,
        "movement_id": movement_id,
        "actual_coa_id": actual_coa_id,
        "predicted_specs": json.dumps(pred["predicted_specs"], ensure_ascii=False),
        "pinned": pinned,
        "notes": notes,
        **_stamp(),
    }
    return row_vals, cleaned_comps, pred


def _latest_forecast(conn, bid):
    return conn.execute("SELECT * FROM blend_forecasts WHERE blend_id=? ORDER BY version DESC LIMIT 1", (bid,)).fetchone()


@lru_cache(maxsize=1)
def _forecast_model_version():
    # Identifies the deployed prediction/normalization code even between named releases.
    from . import blend_math, constants
    h = hashlib.sha256()
    for module in (blending, blend_math, coa, platts_specs, constants):
        h.update(Path(module.__file__).read_bytes().replace(b"\r\n", b"\n"))
    return f"Charybdis/{h.hexdigest()[:16]}"


def _capture_forecast(conn, bid, vals, pred, *, timing="saved"):
    recipe = []
    raw = conn.execute("SELECT * FROM blend_components WHERE blend_id=? ORDER BY sort_order,id", (bid,))
    for row, comp in zip(raw, pred["components"], strict=True):
        r = {k: row[k] for k in ("source_kind", "tank_id", "delivery_unit_id", "source_blend_id", "coa_id",
                                  "label", "input_qty", "input_unit", *db.COMPONENT_PROVENANCE)}
        r.update({k: comp.get(k) for k in ("volume_bbl", "mass_mt", "vol_pct", "mass_pct", "sg")})
        if row["bbl_per_unit"] is not None:
            r["bbl_per_unit"] = row["bbl_per_unit"]
        r["specs"] = json.loads(row["specs_snapshot"] or "[]")
        r["modeled_feedstock_family"] = comp.get("feedstock_family")
        # These are model weights; do not represent calculated tonnes or default density as billet/lab measurements.
        r["input_basis"] = "mass" if r["input_unit"] == "MT" else ("count" if r["input_unit"] == "CARS" else "volume")
        src = None
        if r["coa_id"]:
            src = conn.execute("SELECT c.document_id,c.sample_date,c.lab,d.filename,d.sha256 FROM coas c "
                               "LEFT JOIN documents d ON d.id=c.document_id WHERE c.id=?", (r["coa_id"],)).fetchone()
        elif r["delivery_unit_id"]:
            src = conn.execute("SELECT u.movement_id,u.document_id,u.sample_date,u.lab,d.filename,d.sha256 "
                               "FROM delivery_units u LEFT JOIN documents d ON d.id=u.document_id WHERE u.id=?",
                               (r["delivery_unit_id"],)).fetchone()
        r["source_certificate"] = dict(src) if src else None
        recipe.append(r)
    snap = {k: vals[k] for k in ("spec_profile", "blend_mode", "target_total_bbl", "target_date", "receiving_tank_id")}
    snap.update(model_config=pred["model_config"], custom_limits=json.loads(vals["custom_limits"]),
                recipe=recipe, predicted_specs=pred["predicted_specs"], coverage=pred.get("coverage"))
    # Keep assay evidence, bands and flags even when the model gains new result fields.
    # Scheduling capacity and scenario economics are not prediction inputs for lab comparison.
    snap.update({k: v for k, v in pred.items() if k not in
                 {"components", "predicted_specs", "economics", "hydraulics", "delivery_temp_check"}})
    packed = json.dumps(snap, sort_keys=True, ensure_ascii=False)
    latest = _latest_forecast(conn, bid)
    model_version = _forecast_model_version()
    if latest and latest["model_version"] == model_version and latest["snapshot"] == packed:
        return
    version = latest["version"] + 1 if latest else 1
    conn.execute("INSERT INTO blend_forecasts (blend_id,version,model_version,timing,coa_high_water,document_high_water,snapshot) "
                 "VALUES (?,?,?,?,(SELECT COALESCE(MAX(id),0) FROM coas),(SELECT COALESCE(MAX(id),0) FROM documents),?)",
                 (bid, version, model_version, timing, packed))


def _forecast_view(row):
    return {**json.loads(row["snapshot"]), **{k: row[k] for k in ("id", "version", "model_version", "timing", "captured_at")}}


def _not_measured(s):
    evidence = str(s.get("evidence") or "").strip().lower()
    return platts_specs._sediment_assumption(s) or evidence in ("predicted", "baseline", "inherited", "estimated", "estimate")


def _report_deltas(predicted, measured, sample_ref=None):
    pred = {s["key"]: s for s in predicted if isinstance(s, dict) and s.get("key")}
    readings = defaultdict(list)
    for s in measured:
        if isinstance(s, dict) and s.get("key"):
            readings[s["key"]].append(s)
    # Don't turn a multisample certificate into a synthetic set of "last row wins" measurements.
    lab = {}
    for key, group in readings.items():
        if sample_ref and any(s.get("sample_id") for s in group):
            group = [s for s in group if str(s.get("sample_id", "")).casefold() == sample_ref.casefold()]
        group = [s for s in group if not _not_measured(s)] or group
        if len(group) == 1:
            lab[key] = group[0]
    actuals = [s for s in lab.values() if not _not_measured(s)]
    deltas = {r["key"]: r for r in blending.compute_backcast_deltas(list(pred.values()), actuals)}
    for k in ("saturates", "n_paraffins", "aromatics", "resins", "asphaltenes_c5", "asphaltenes_c7"):
        p, a = pred.get(k, {}), lab.get(k, {})
        if not (p or a):
            continue
        def exact(row):
            try:
                num = float(row["value"])
            except (TypeError, ValueError, KeyError):
                return None
            return num if math.isfinite(num) and not row.get("qualifier") else None
        pn, an = exact(p), exact(a)
        pu, au = p.get("unit", ""), a.get("unit", "")
        # Only like-for-like units and uncensored observations are numeric residuals.
        unit = au or pu
        comparable = (pu == au and pu.strip().lower() in {"wt%", "mass%", "% m/m", "%mass", "%(m/m)"})
        deltas[k] = {"key": k, "label": (a or p).get("label", k),
                     "unit": unit, "predicted": pn, "actual": an,
                     "delta": round(an - pn, 6) if comparable and pn is not None and an is not None else None}
    for k in ("spot_test", "p_value", "s_value", "sbn", "in_num"):
        a = lab.get(k)
        if a and k not in deltas:
            try:
                an = float(a["value"]) if not a.get("qualifier") else None
            except (TypeError, ValueError, KeyError):
                an = None
            deltas[k] = {
                "key": k,
                "label": a.get("label") or (coa.SPECS[k][0] if k in coa.SPECS else k),
                "unit": a.get("unit") or (coa.SPECS[k][1] if k in coa.SPECS else ""),
                "predicted": None,
                "actual": an if (an is not None and math.isfinite(an)) else None,
                "delta": None,
            }
    for k in ("tsp", "tsa", "tse", "sediment"):
        if k not in deltas and (k in pred or k in readings):
            deltas[k] = {"key": k, "label": (lab.get(k) or pred.get(k) or readings[k][0]).get("label", k),
                         "unit": "wt%", "actual": None, "predicted": None, "delta": None}
    for k, row in deltas.items():
        p, a = pred.get(k, {}), lab.get(k, {})
        row.update(predicted_raw=p.get("value"), actual_raw=a.get("value"),
                   predicted_unit=p.get("unit"), actual_unit=a.get("unit"), evidence=p.get("evidence"),
                   coverage_mass_pct=p.get("coverage_mass_pct"))
        if any(s.get("qualifier") not in (None, "", "=") or re.match(r"\s*[<>≤≥]", str(s.get("value", ""))) for s in (p, a)):
            row["delta"] = None
        if _not_measured(a):
            row["actual"] = row["actual_raw"] = row["delta"] = None
            row["comparison_note"] = "Source reading is not a measured result"
        if k in readings and k not in lab:
            row["actual"] = row["delta"] = None
            row["comparison_note"] = "No unique matching sample and method"
    return list(deltas.values())


# Within-basis conversions only: litres and kilograms. bbl is the 42-US-gallon petroleum barrel.
_ACTUAL_RECIPE_FACTORS = {
    "volume": {"bbl": 158.987294928, "BBL": 158.987294928, "L": 1, "l": 1, "mL": .001, "ml": .001},
    "mass": {"g": .001, "kg": 1, "KG": 1, "MT": 1000, "mt": 1000},
}


def _clean_actual_recipe(basis, rows):
    if basis not in ("mass", "volume", "unknown"):
        raise HTTPException(422, "Actual recipe basis must be mass, volume or unknown")
    if not isinstance(rows, list) or len(rows) > 160:
        raise HTTPException(422, "Enter actual recipe components as a list")
    if rows and basis == "unknown":
        raise HTTPException(422, "Choose the mass or volume basis of the actual recipe")

    def number(value, field):
        try:
            n = float(value)
            if isinstance(value, bool) or not math.isfinite(n) or n < 0:
                raise ValueError
            return n
        except (ValueError, TypeError, OverflowError):
            raise HTTPException(422, f"Actual recipe {field} must be a finite nonnegative number") from None

    recipe, amounts = [], []
    for r in rows:
        if not isinstance(r, dict) or not _ref(r.get("label")):
            raise HTTPException(422, "Each actual recipe component needs a name")
        line = {"label": _ref(r["label"]), "source_lot": _ref(r.get("source_lot"))}
        if r.get("pct") not in (None, ""):
            line["pct"] = number(r["pct"], "percentage")
            if line["pct"] > 100:
                raise HTTPException(422, "Actual recipe percentages cannot exceed 100%")
        if r.get("input_qty") not in (None, "") or r.get("input_unit") not in (None, ""):
            qty, unit = number(r.get("input_qty"), "quantity"), str(r.get("input_unit") or "").strip()
            factor = _ACTUAL_RECIPE_FACTORS[basis].get(unit)
            if factor is None:
                raise HTTPException(422, f"Choose a {basis} unit for every measured quantity")
            amount = qty * factor
            if not math.isfinite(amount) or qty > 0 and amount == 0:
                raise HTTPException(422, "Actual recipe quantity is outside the supported numeric range")
            line.update(input_qty=qty, input_unit=unit)  # Keep the as-entered unit, not the conversion unit.
            amounts.append(amount)
        elif "pct" not in line:
            raise HTTPException(422, "Enter a percentage or a measured quantity and unit for each actual source")
        recipe.append(line)
    if amounts:
        if len(amounts) != len(recipe):
            raise HTTPException(422, "Use measured quantities for every actual source, or use percentages for every source")
        total = sum(amounts)
        if not math.isfinite(total) or total <= 0:
            raise HTTPException(422, "Total measured quantity must be positive and finite")
        for line, amount in zip(recipe, amounts):
            pct = round((amount / total) * 100, 8)
            if "pct" in line and not math.isclose(line["pct"], pct, abs_tol=0.000001):
                raise HTTPException(422, "Actual recipe percentage conflicts with the measured quantities")
            line["pct"] = pct
    elif recipe and abs(sum(r["pct"] for r in recipe) - 100) > 0.1:
        raise HTTPException(422, "Actual recipe percentages must total 100%")
    return recipe


def _record_report(conn, bid, data):
    """Append a revision to a physical sample, never rewriting its forecast or earlier measurements."""
    cid = data.get("coa_id") or None
    lab = {}
    if cid:
        rec = conn.execute("SELECT c.id,c.tank_id,c.document_id,c.lab,c.notes,c.sample_date,c.specs,d.filename,d.sha256 "
                           "FROM coas c LEFT JOIN documents d ON d.id=c.document_id WHERE c.id=?", (cid,)).fetchone()
        if not rec:
            raise HTTPException(422, "The selected lab COA no longer exists")
        lab = dict(rec)
        from . import quality_evidence
        if quality_evidence.predicted(lab):
            raise HTTPException(422, "A Charybdis prediction is not a measured lab report")
        lab.pop("notes")
        cid = lab.pop("id")
        measured = json.loads(lab.pop("specs"))
    else:
        try:
            measured = coa.clean_specs(data.get("measured_specs") or [])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if data.get("spot_test") not in (None, ""):
        try:
            st_num = float(str(data["spot_test"]).lstrip("#").strip())
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, "Spot test rating must be a number from 1 to 5") from exc
        if not (1.0 <= st_num <= 5.0):
            raise HTTPException(422, "Spot test rating must be between 1 and 5")
        st_str = str(int(st_num)) if st_num == int(st_num) else f"{st_num:g}"
        measured = [s for s in measured if s.get("key") != "spot_test"]
        measured.append({
            "key": "spot_test",
            "label": coa.SPECS["spot_test"][0],
            "value": st_str,
            "unit": "rating",
            "method": "ASTM D4740",
        })
    if not cid and not measured:
        raise HTTPException(422, "Select a filed COA or enter measured results")
    # A report revision and a physical replicate are different. Only the former supersedes a reading.
    prior = None
    if data.get("revises_id"):
        prior = conn.execute("SELECT * FROM blend_reports WHERE blend_id=? AND id=?", (bid, data["revises_id"])).fetchone()
        if not prior:
            raise HTTPException(422, "Select a report revision belonging to this blend")
    sample_ref = _ref(data.get("sample_ref"))
    cert_ref = _ref(data.get("certificate_ref"))
    if not cid and not (sample_ref or cert_ref or prior):
        raise HTTPException(422, "Enter a sample or certificate reference for manual results")
    def identity(meta):
        return tuple((_ref(meta.get(k)) or "").casefold() for k in ("lot_ref", "sample_ref", "replicate_ref"))

    match = {}
    lot, sample, replicate = identity(data)
    for r in conn.execute("SELECT * FROM blend_reports WHERE blend_id=? ORDER BY id DESC", (bid,)):
        saved = json.loads(r["snapshot"])
        old_lot, old_sample, old_rep = identity(saved)
        # A document can cover several physical samples. And SQLite row IDs can be reused
        # after deletion, so do not equate historical certificates by integer ID alone.
        same_cert = (cid and cid == r["coa_id"] and lab.get("document_id") == saved.get("document_id")
                     and lab.get("sha256") == saved.get("sha256"))
        same_draw = (sample and sample == old_sample and lot == old_lot and replicate == old_rep
                     and (lot or not cid and not r["coa_id"]))
        same_manual_cert = (not cid and not r["coa_id"] and cert_ref and
                            cert_ref.casefold() == (saved.get("certificate_ref") or "").casefold() and
                            (lot, sample, replicate) == (old_lot, old_sample, old_rep))
        if (same_draw or same_manual_cert or (same_cert and (not sample or not old_sample or sample == old_sample)
                and (not lot or not old_lot or lot == old_lot) and (not replicate or not old_rep or replicate == old_rep))):
            match.setdefault(r["series_key"], r)
    if prior:
        if match and prior["series_key"] not in match:
            raise HTTPException(409, "That sample already belongs to a different report series")
    elif len(match) > 1:
        raise HTTPException(422, "This certificate covers multiple samples; select the sample to revise")
    elif match:
        prior = next(iter(match.values()))
    key = prior["series_key"] if prior else uuid4().hex
    last = conn.execute("SELECT * FROM blend_reports WHERE blend_id=? AND series_key=? ORDER BY revision DESC LIMIT 1",
                        (bid, key)).fetchone()
    old = json.loads(last["snapshot"]) if last else {}
    meta = {k: _ref(data.get(k, old.get(k))) for k in (
        "sample_ref", "certificate_ref", "lot_ref", "replicate_ref", "revision_ref", "sample_date", "lab")}
    meta.update(lab)
    sample = (meta.get("sample_ref") or "").casefold()
    scoped = [s for s in measured if not sample or not s.get("sample_id") or str(s["sample_id"]).casefold() == sample]
    if measured and all(_not_measured(s) for s in (scoped or measured)):
        raise HTTPException(422, "Estimated or modeled readings are not a measured lab result")
    sample_type = data.get("sample_type", old.get("sample_type", "unknown"))
    if sample_type not in ("unknown", "hand_blend", "level_sample", "final_composite"):
        raise HTTPException(422, "Choose a sample type")
    basis = data.get("actual_basis", old.get("actual_basis", "unknown"))
    if "actual_recipe" not in data and old.get("actual_recipe") and basis != old.get("actual_basis"):
        raise HTTPException(422, "Re-enter the actual recipe when changing its mass or volume basis")
    recipe = _clean_actual_recipe(basis, data.get("actual_recipe", old.get("actual_recipe", [])))
    if last:
        fid, timing = last["forecast_id"], last["timing"]
        if data.get("forecast_id") and data["forecast_id"] != fid:
            raise HTTPException(422, "A revised report must retain the original forecast")
        forecast = conn.execute("SELECT * FROM blend_forecasts WHERE id=?", (fid,)).fetchone()
    else:
        if data.get("forecast_id"):
            forecast = conn.execute("SELECT * FROM blend_forecasts WHERE blend_id=? AND id=?", (bid, data["forecast_id"])).fetchone()
            if not forecast:
                raise HTTPException(422, "Select a forecast belonging to this blend")
        else:
            forecast = None
            if cid:
                forecast = conn.execute("SELECT * FROM blend_forecasts WHERE blend_id=? AND timing='saved' "
                                        "AND coa_high_water<? AND document_high_water<? ORDER BY version DESC LIMIT 1",
                                        (bid, cid, lab["document_id"])).fetchone()
            if not forecast:
                forecast = _latest_forecast(conn, bid)
        fid = forecast["id"] if forecast else None
        if not forecast or forecast["timing"] != "saved":
            timing = forecast["timing"] if forecast else "historical_unknown"
        elif cid:
            if forecast["document_high_water"] is None:
                timing = "before_link_only"
            else:
                timing = ("before_coa_filing" if cid > forecast["coa_high_water"] and lab["document_id"] > forecast["document_high_water"]
                          else "coa_already_filed")
        else:
            timing = "before_link_only"
    predicted = json.loads(forecast["snapshot"]).get("predicted_specs") if forecast else []
    # A partial amendment may add TSP without reprinting TSA. Keep the actual
    # certificate untouched and label prior results separately in the comparison.
    # Do not carry readings across unidentified/different draws or a sample-type correction.
    carried = []
    if (last and sample and sample == (old.get("sample_ref") or "").casefold()
            and sample_type == old.get("sample_type") and meta.get("lot_ref") == old.get("lot_ref")
            and meta.get("replicate_ref") == old.get("replicate_ref")):
        incoming = {s["key"] for s in scoped}
        carried = [s for s in (*old.get("carried_sediment", []), *(
            {**s, "from_report_revision": last["revision"]} for s in old.get("measured_specs", [])
        )) if s.get("key") in SEDIMENT_LABELS and s["key"] not in incoming
            and (not s.get("sample_id") or s["sample_id"].casefold() == sample)]
    snap = {**meta, "sample_type": sample_type, "actual_basis": basis, "actual_recipe": recipe,
            "measured_specs": measured, **({"carried_sediment": carried} if carried else {}),
            "deltas": _report_deltas(predicted or [], [*measured, *carried], meta.get("sample_ref"))}
    if last and snap == old and cid == last["coa_id"]:
        rid = last["id"]
    else:
        if last and prior and prior["id"] != last["id"]:
            raise HTTPException(409, "This report has been revised; select its current revision")
        rid = _insert(conn, "blend_reports", {"blend_id": bid, "forecast_id": fid, "series_key": key,
                      "revision": (last["revision"] + 1) if last else 1, "timing": timing, "coa_id": cid,
                      "snapshot": json.dumps(snap, ensure_ascii=False)})
    conn.execute("UPDATE blends SET actual_coa_id=?,active_report_id=? WHERE id=?", (cid, rid, bid))


def _blend_view(conn, row: dict, ds: domain.Dataset, t: date, *, history_detail=True) -> dict:
    bid = row["id"]
    comp_rows = [
        dict(r) for r in conn.execute(
            "SELECT * FROM blend_components WHERE blend_id = ? ORDER BY sort_order, id", (bid,)
        )
    ]
    comps_out = []
    drift_items = []
    target_iso = row.get("target_date") or t.isoformat()
    target_day = domain.parse_date(target_iso) or t
    excl_mid = row.get("movement_id")
    tanks_on_date = _tank_context_map(ds, target_day, t, exclude_movement_id=excl_mid)

    for cr in comp_rows:
        sp = json.loads(cr["specs_snapshot"] or "[]")
        tid = cr.get("tank_id")
        src_bid = cr.get("source_blend_id")
        src_blend_code = None
        drift = None
        if tid and cr["source_kind"] in ("TANK", "HEEL"):
            tk_ctx = tanks_on_date.get(tid)
            live_coa = tk_ctx.get("coa") if tk_ctx else None
            if live_coa:
                fresh = live_coa.get("freshness") or {"total_bbl": 0.0, "unmodeled_bbl": 0.0}
                if cr.get("coa_id") and live_coa.get("id") and live_coa["id"] != cr["coa_id"]:
                    drift = f"Tank {tid} has a newer COA on/before {target_iso} ({live_coa['sample_date']})"
                elif fresh.get("total_bbl", 0.0) > 0:
                    drift = f"Tank {tid} received +{fresh['total_bbl']:,.0f} bbl since COA {live_coa['sample_date']}"
                if drift:
                    drift_items.append({"tank_id": tid, "reason": drift, "latest_coa_id": live_coa.get("id")})
        elif src_bid:
            sb_row = conn.execute(
                "SELECT id, blend_code, name, predicted_specs FROM blends WHERE id = ?",
                (src_bid,),
            ).fetchone()
            if sb_row:
                src_blend_code = sb_row["blend_code"]
                live_sp = json.loads(sb_row["predicted_specs"] or "[]")
                if live_sp and _specs_fingerprint(live_sp) != _specs_fingerprint(sp):
                    drift = f"Saved blend {sb_row['blend_code']} ({sb_row['name']}) specs changed since pulled"
                    drift_items.append({
                        "source_blend_id": src_bid,
                        "blend_code": sb_row["blend_code"],
                        "reason": drift,
                    })
        comps_out.append({
            **cr,
            "is_fixed": bool(cr["is_fixed"]),
            "source_blend_code": src_blend_code,
            "specs": sp,
            "drift": drift,
        })

    model_cfg = blending.clean_model_config(row.get("model_config"))
    custom_lim = blending.clean_custom_limits(row.get("custom_limits"))
    recv_id = row.get("receiving_tank_id")
    recv_tank = tanks_on_date.get(recv_id) if recv_id else None

    pred = blending.predict_blend(
        comps_out,
        model_config=model_cfg,
        spec_profile=row.get("spec_profile"),
        custom_limits=custom_lim,
        blend_mode=row.get("blend_mode") or "in_tank",
        target_total_bbl=row.get("target_total_bbl"),
        sell_price_per_bbl=row.get("sell_price_per_bbl"),
        receiving_tank=recv_tank,
    )

    mv = ds.movements.get(row["movement_id"]) if row.get("movement_id") else None
    if history_detail:
        forecasts = [_forecast_view(r) for r in conn.execute(
            "SELECT * FROM blend_forecasts WHERE blend_id=? ORDER BY version", (bid,))]
        report_rows = conn.execute("SELECT * FROM blend_reports WHERE blend_id=? ORDER BY id", (bid,))
    else:
        # Library cards only need the latest results and version labels. Load frozen source
        # certificates and superseded revisions on opening the study, not for every library row.
        forecasts = [dict(r) for r in conn.execute("SELECT id,version,model_version,timing,captured_at FROM blend_forecasts "
                                                    "WHERE blend_id=? ORDER BY version", (bid,))]
        report_rows = conn.execute("SELECT * FROM blend_reports WHERE id IN (SELECT MAX(id) FROM blend_reports "
                                   "WHERE blend_id=? GROUP BY series_key) ORDER BY id", (bid,))
    by_id = {f["id"]: f for f in forecasts}
    reports = []
    current_by_series = {}
    for r in report_rows:
        snap = json.loads(r["snapshot"])
        f = by_id.get(r["forecast_id"]) or {}
        if "deltas" not in snap:  # migrated records: compare only the values that actually survived
            saved_specs = f.get("predicted_specs")
            if not history_detail and f:
                saved_specs = json.loads(conn.execute("SELECT snapshot FROM blend_forecasts WHERE id=?",
                                                     (f["id"],)).fetchone()[0]).get("predicted_specs")
            snap["deltas"] = _report_deltas(saved_specs or [], snap.get("measured_specs") or [])
        if not history_detail:
            snap.pop("measured_specs", None)
            snap.pop("actual_recipe", None)
        report = {**snap, **{k: r[k] for k in ("id", "coa_id", "series_key", "revision", "timing", "forecast_id", "recorded_at")},
                  "forecast_version": f.get("version"), "model_version": f.get("model_version"),
                  "comparable_property_count": sum(d.get("delta") is not None for d in snap["deltas"])}
        current_by_series[r["series_key"]] = r["id"]
        reports.append(report)
    for r in reports:
        r["is_current_revision"] = current_by_series[r["series_key"]] == r["id"]
    backcast = next((r for r in reports if r["id"] == row.get("active_report_id")), None)

    return {
        **pred,
        **row,
        "include_heel": bool(row["include_heel"]),
        "pinned": bool(row["pinned"]),
        "custom_limits": custom_lim,
        "model_config": model_cfg,
        "predicted_specs": json.loads(row["predicted_specs"] or "[]"),
        "current_prediction_specs": pred["predicted_specs"],
        "current_model_version": _forecast_model_version(),
        "forecast_versions": forecasts,
        "history_detail": history_detail,
        "latest_forecast_id": forecasts[-1]["id"] if forecasts else None,
        "backcast_history": reports,
        "identified_lot_count": len({r["lot_ref"].casefold() for r in reports if r["is_current_revision"] and r.get("lot_ref")}),
        "headline": pred["headline"],
        "evaluation": pred["evaluation"],
        "economics": pred["economics"],
        "hydraulics": pred["hydraulics"],
        "total_bbl": pred["total_bbl"],
        "total_mt": pred["total_mt"],
        "profile": pred["profile"],
        "components": [{**c, "specs": raw["specs"], "modeled_feedstock_family": c.get("feedstock_family"), **{k: raw.get(k) for k in db.COMPONENT_PROVENANCE}}
                       for c, raw in zip(pred["components"], comps_out)],
        "raw_components": comps_out,
        "drift_items": drift_items,
        "has_drift": bool(drift_items),
        "move_code": mv["move_code"] if mv else None,
        "move_stage": mv["stage"] if mv else None,
        "move_is_potential": bool(mv["is_potential"]) if mv else None,
        "backcast": backcast,
    }


@app.get("/api/blends")
def list_blends(status: str = ""):
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
        sql = "SELECT * FROM blends"
        params: tuple = ()
        if status and status in BLEND_STATUSES:
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY pinned DESC, updated_at DESC, id DESC"
        rows = [dict(r) for r in conn.execute(sql, params)]
        return {"today": t.isoformat(), "blends": [_blend_view(conn, r, ds, t, history_detail=False) for r in rows]}


@app.get("/api/blends/{blend_id}")
def get_blend(blend_id: int):
    t = today()
    with db.session() as conn:
        row = conn.execute("SELECT * FROM blends WHERE id = ?", (blend_id,)).fetchone()
        if not row:
            raise HTTPException(404, f"Blend {blend_id} not found")
        ds = domain.load(conn)
        return _blend_view(conn, dict(row), ds, t)


@app.post("/api/blends")
def create_blend(payload: dict = Body(...)):
    t = today()
    with db.session() as conn:
        with _writing(conn):
            vals, comps, pred = _clean_blend_payload(conn, payload)
            vals["blend_code"] = domain.next_blend_code(conn, vals["target_date"])
            bid = _insert(conn, "blends", vals)
            for c in comps:
                c_row = {k: v for k, v in c.items() if not k.startswith("_")}
                c_row["blend_id"] = bid
                _insert(conn, "blend_components", c_row)
            _capture_forecast(conn, bid, vals, pred, timing="with_result" if vals["actual_coa_id"] else "saved")
            if vals["actual_coa_id"]:
                _record_report(conn, bid, {"coa_id": vals["actual_coa_id"]})
        ds = domain.load(conn)
        row = dict(conn.execute("SELECT * FROM blends WHERE id = ?", (bid,)).fetchone())
        return _blend_view(conn, row, ds, t)


@app.put("/api/blends/{blend_id}")
def update_blend(blend_id: int, payload: dict = Body(...)):
    t = today()
    with db.session() as conn:
        with _writing(conn):
            existing = conn.execute("SELECT * FROM blends WHERE id = ?", (blend_id,)).fetchone()
            if not existing:
                raise HTTPException(404, f"Blend {blend_id} not found")
            vals, comps, pred = _clean_blend_payload(conn, payload, dict(existing))
            changed_forecast = bool(payload.keys() & {"components", "model_config", "custom_limits", "spec_profile",
                                                      "target_total_bbl", "target_date", "receiving_tank_id", "blend_mode"})
            if not changed_forecast:
                vals["predicted_specs"] = existing["predicted_specs"]
            _update(conn, "blends", blend_id, vals)
            if "actual_coa_id" in payload:
                # Full blend saves echo the current link. Only a link change (or the explicit
                # legacy link command) should snapshot a revised certificate or clear a manual report.
                explicit_link = payload.keys() <= {"actual_coa_id", "status"}
                if vals["actual_coa_id"] and (vals["actual_coa_id"] != existing["actual_coa_id"] or explicit_link):
                    _record_report(conn, blend_id, {"coa_id": vals["actual_coa_id"]})
                elif not vals["actual_coa_id"] and (existing["actual_coa_id"] or explicit_link):
                    _update(conn, "blends", blend_id, {"active_report_id": None})
            if "components" in payload:
                conn.execute("DELETE FROM blend_components WHERE blend_id = ?", (blend_id,))
                for c in comps:
                    c_row = {k: v for k, v in c.items() if not k.startswith("_")}
                    c_row["blend_id"] = blend_id
                    _insert(conn, "blend_components", c_row)
            if changed_forecast:
                _capture_forecast(conn, blend_id, vals, pred)
        ds = domain.load(conn)
        row = dict(conn.execute("SELECT * FROM blends WHERE id = ?", (blend_id,)).fetchone())
        return _blend_view(conn, row, ds, t)


@app.post("/api/blends/{blend_id}/duplicate")
def duplicate_blend(blend_id: int, payload: dict = Body(default={})):
    t = today()
    scale_bbl = float(payload["target_total_bbl"]) if payload.get("target_total_bbl") not in (None, "") else None
    with db.session() as conn:
        with _writing(conn):
            src = conn.execute("SELECT * FROM blends WHERE id = ?", (blend_id,)).fetchone()
            if not src:
                raise HTTPException(404, f"Blend {blend_id} not found")
            src_d = dict(src)
            old_comps = [dict(r) for r in conn.execute(
                "SELECT * FROM blend_components WHERE blend_id = ? ORDER BY sort_order, id", (blend_id,)
            )]
            old_tot = sum(float(c["volume_bbl"] or 0.0) for c in old_comps) or 1.0
            ratio = (scale_bbl / old_tot) if (scale_bbl and scale_bbl > 0) else 1.0

            new_vals = {
                k: src_d[k]
                for k in (
                    "blend_mode", "target_date", "location", "target_grade", "spec_profile",
                    "custom_limits", "model_config", "receiving_tank_id", "include_heel",
                    "sell_price_per_bbl", "predicted_specs", "notes", "quantity_entry_unit",
                )
            }
            new_vals["name"] = str(payload.get("name") or f"{src_d['name']} (Copy)")[:100]
            new_vals["status"] = "potential"
            new_vals["target_total_bbl"] = (scale_bbl or src_d["target_total_bbl"] or
                                            (None if src_d["quantity_entry_unit"] else round(old_tot, 2)))
            new_vals["blend_code"] = domain.next_blend_code(conn, new_vals["target_date"] or t.isoformat())
            new_vals["pinned"] = 0
            new_vals.update(_stamp())
            new_id = _insert(conn, "blends", new_vals)
            for oc in old_comps:
                nc = {k: oc[k] for k in oc if k not in ("id", "blend_id")}
                nc["blend_id"] = new_id
                nc["volume_bbl"] = round(float(oc["volume_bbl"] or 0.0) * ratio, 2)
                if scale_bbl and oc["input_qty"] is not None:
                    nc["input_qty"] = (100 * nc["volume_bbl"] / scale_bbl if oc["input_unit"] == "PCT"
                                       else float(oc["input_qty"]) * ratio)
                _insert(conn, "blend_components", nc)
            new_vals, _, pred = _clean_blend_payload(conn, {}, {**new_vals, "id": new_id})
            _update(conn, "blends", new_id, {"predicted_specs": new_vals["predicted_specs"]})
            _capture_forecast(conn, new_id, new_vals, pred)
        ds = domain.load(conn)
        row = dict(conn.execute("SELECT * FROM blends WHERE id = ?", (new_id,)).fetchone())
        return _blend_view(conn, row, ds, t)


@app.post("/api/blends/{blend_id}/backcasts")
def record_blend_report(blend_id: int, payload: dict = Body(...)):
    with db.session() as conn:
        with _writing(conn):
            if not conn.execute("SELECT 1 FROM blends WHERE id=?", (blend_id,)).fetchone():
                raise HTTPException(404, "Blend not found")
            _record_report(conn, blend_id, payload)
            # Hand blends/level samples aren't proof the study was executed.
            updates = {"status": "executed"} if payload.get("sample_type") == "final_composite" else {}
            _update(conn, "blends", blend_id, {**updates, **_stamp()})
        row = dict(conn.execute("SELECT * FROM blends WHERE id=?", (blend_id,)).fetchone())
        return _blend_view(conn, row, domain.load(conn), today())


@app.post("/api/blends/{blend_id}/refresh-live")
def refresh_blend_live_specs(blend_id: int):
    """Update a saved blend's component snapshots from the shore tank balances & specs as of the blend's `target_date`."""
    t = today()
    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM blends WHERE id = ?", (blend_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Blend {blend_id} not found")
            row_d = dict(row)
            ds = domain.load(conn)
            b_day = domain.parse_date(row_d.get("target_date")) or t
            tanks_on_date = _tank_context_map(ds, b_day, t, exclude_movement_id=row_d.get("movement_id"))
            comps = [dict(r) for r in conn.execute(
                "SELECT * FROM blend_components WHERE blend_id = ? ORDER BY sort_order, id", (blend_id,)
            )]
            updated_comps = []
            for c in comps:
                sp = json.loads(c["specs_snapshot"] or "[]")
                coa_id = c["coa_id"]
                vol_bbl = c["volume_bbl"]
                inp_qty = c["input_qty"]
                max_bbl = c["max_bbl"]
                min_bbl = c["min_bbl"]
                if c["tank_id"] and c["source_kind"] in ("TANK", "HEEL") and c["tank_id"] in tanks_on_date:
                    tk_ctx = tanks_on_date[c["tank_id"]]
                    live_c = tk_ctx.get("coa")
                    if live_c:
                        sp = live_c["specs"]
                        coa_id = live_c.get("id")
                        c["source_evidence"] = "reported"
                    if c["source_kind"] == "HEEL":
                        max_bbl = max(float(vol_bbl or 0.0), round(max(0.0, tk_ctx["projected_bbl"]), 2))
                    elif row_d.get("blend_mode") != "what_if":
                        max_bbl = tk_ctx["pumpable_bbl"]
                elif c["delivery_unit_id"]:
                    u_row = conn.execute("SELECT specs FROM delivery_units WHERE id = ?", (c["delivery_unit_id"],)).fetchone()
                    if u_row:
                        sp = json.loads(u_row["specs"] or "[]")
                        c["source_evidence"] = None
                elif c.get("source_blend_id"):
                    latest = _latest_forecast(conn, c["source_blend_id"])
                    if latest:
                        sp = json.loads(latest["snapshot"]).get("predicted_specs") or []
                        c["source_forecast_id"] = latest["id"]
                updated_comps.append({
                    **c,
                    "coa_id": coa_id,
                    "volume_bbl": vol_bbl,
                    "input_qty": inp_qty,
                    "min_bbl": min_bbl,
                    "max_bbl": max_bbl,
                    "specs": sp,
                })
            vals, clean_c, pred = _clean_blend_payload(conn, {"components": updated_comps}, row_d)
            _update(conn, "blends", blend_id, vals)
            conn.execute("DELETE FROM blend_components WHERE blend_id = ?", (blend_id,))
            for c in clean_c:
                c_row = {k: v for k, v in c.items() if not k.startswith("_")}
                c_row["blend_id"] = blend_id
                _insert(conn, "blend_components", c_row)
            _capture_forecast(conn, blend_id, vals, pred)
        ds2 = domain.load(conn)
        out_row = dict(conn.execute("SELECT * FROM blends WHERE id = ?", (blend_id,)).fetchone())
        return _blend_view(conn, out_row, ds2, t)


@app.delete("/api/blends/{blend_id}")
def delete_blend(blend_id: int):
    with db.session() as conn:
        with _writing(conn):
            cur = conn.execute("DELETE FROM blends WHERE id = ?", (blend_id,))
            if cur.rowcount == 0:
                raise HTTPException(404, f"Blend {blend_id} not found")
    return {"deleted": blend_id}


@app.post("/api/charybdis/calc/allocation-preview")
def charybdis_allocation_preview(payload: dict = Body(...)):
    from . import allocation
    with db.session() as conn:
        data = payload.get("blend") or {}
        bid = payload.get("blend_id") or data.get("id")
        existing = conn.execute("SELECT * FROM blends WHERE id=?", (bid,)).fetchone() if bid else None
        vals, comps, _ = _clean_blend_payload(conn, data, dict(existing) if existing else None)
        if existing and "components" not in data:
            comps = conn.execute("SELECT * FROM blend_components WHERE blend_id=?", (bid,))
        preview, _ = allocation.plan(conn, int(payload.get("target_movement_id") or 0), payload.get("push_mode"),
                                     allocation.draws(comps), vals["receiving_tank_id"], vals["target_total_bbl"])
        return preview


@app.post("/api/charybdis/push")
def charybdis_push_to_schedule(payload: dict = Body(...)):
    """Save the blend (if needed) and push its physical tank legs / movement to Scylla's main schedule.

    Modes:
      - 'potential_transfer' / 'firm_transfer': Creates a TANK TRANSFER movement (source tanks -, receiving tank +)
        and attaches a TRANSFER delivery_unit carrying Charybdis's predicted post-blend specs.
      - 'potential_outbound' / 'firm_outbound': Creates a BARGE / VESSEL / RAIL / TRUCK outbound movement with
        SELL (or INTERNAL) deal leg and negative tank_legs for each shore tank stream.
      - 'allocate_existing': Writes outbound shore-tank draws onto `target_movement_id`.
      - 'two_step_platts': Schedules a prior-day TANK TRANSFER into `receiving_tank_id`, then allocates a clean
        single-tank draw onto `target_movement_id` (satisfying Platts USGC 0.5%S Marine Fuel MOC hand-blend rules).
    """
    t = today()
    from . import allocation
    mode = str(payload.get("push_mode") or "potential_transfer").strip().lower()
    blend_data = dict(payload.get("blend") or {})
    blend_id = payload.get("blend_id") or blend_data.get("id")

    with db.session() as conn:
        with _writing(conn):
            # 1. Persist or update the blend record first so the schedule row and Charybdis stay linked
            if blend_id:
                existing = conn.execute("SELECT * FROM blends WHERE id = ?", (int(blend_id),)).fetchone()
                if not existing:
                    raise HTTPException(404, f"Blend {blend_id} not found")
                vals, comps, pred = _clean_blend_payload(conn, blend_data, dict(existing))
                bid = int(blend_id)
                _update(conn, "blends", bid, vals)
                if "components" in blend_data:
                    conn.execute("DELETE FROM blend_components WHERE blend_id = ?", (bid,))
                    for c in comps:
                        cr = {k: v for k, v in c.items() if not k.startswith("_")}
                        cr["blend_id"] = bid
                        _insert(conn, "blend_components", cr)
            else:
                vals, comps, pred = _clean_blend_payload(conn, blend_data)
                vals["blend_code"] = domain.next_blend_code(conn, vals["target_date"])
                bid = _insert(conn, "blends", vals)
                for c in comps:
                    cr = {k: v for k, v in c.items() if not k.startswith("_")}
                    cr["blend_id"] = bid
                    _insert(conn, "blend_components", cr)

            cid = vals["actual_coa_id"]
            if blend_id and cid and cid != existing["actual_coa_id"]:
                _record_report(conn, bid, {"coa_id": cid})
            elif blend_id and not cid and existing["actual_coa_id"]:
                _update(conn, "blends", bid, {"active_report_id": None})
            _capture_forecast(conn, bid, vals, pred, timing="with_result" if not blend_id and cid else "saved")
            if not blend_id and cid:
                _record_report(conn, bid, {"coa_id": cid})
            b_row = dict(conn.execute("SELECT * FROM blends WHERE id = ?", (bid,)).fetchone())
            c_rows = [dict(r) for r in conn.execute(
                "SELECT * FROM blend_components WHERE blend_id = ? ORDER BY sort_order, id", (bid,)
            )]
            tank_draws = allocation.draws(c_rows)

            move_date = b_row["target_date"] or t.isoformat()
            loc = b_row["location"] or "BOSTCO"
            recv_tank = b_row.get("receiving_tank_id")
            created_mid = None
            secondary_mid = None

            if mode in ("potential_transfer", "firm_transfer"):
                if not recv_tank:
                    raise HTTPException(422, "Choose a Receiving Shore Tank before pushing an In-Tank Transfer")
                if not tank_draws:
                    raise HTTPException(422, "Add at least one source Shore Tank stream with positive barrels to transfer")
                # Exclude self-transfer if user also listed receiving tank as a TANK draw instead of HEEL
                net_draws = {tid: v for tid, v in tank_draws.items() if tid != recv_tank}
                if not net_draws:
                    raise HTTPException(422, "Source tank(s) must differ from the receiving tank")
                tot_xfer = round(sum(net_draws.values()), 2)
                is_pot = 1 if mode == "potential_transfer" else 0
                src_desc = " + ".join(f"{tid} ({v / 1000.0:g}kb)" for tid, v in net_draws.items())
                mv_vals = clean("movements", {
                    "move_date": move_date,
                    "stage": "Booked",
                    "is_potential": is_pot,
                    "movement_type": "TANK TRANSFER",
                    "location": loc,
                    "description": f"Charybdis blend {b_row['blend_code']}: {src_desc} → {recv_tank}",
                    "inspector": "N/A",
                    "notes": f"Created from Charybdis ({b_row['name']})",
                    "sort_order": _end_of_day(conn, move_date),
                }, required=("move_date", "movement_type", "location"))
                mv_vals["move_code"] = domain.next_move_code(conn, move_date)
                mv_vals["updated_by"] = sharing.caller().name
                created_mid = _insert(conn, "movements", mv_vals)
                _insert(conn, "deal_legs", {
                    "movement_id": created_mid,
                    "side": "INTERNAL",
                    "grade": b_row.get("target_grade") or "LSFO",
                    "incoterm": "N/A",
                    "contract_qty": round(tot_xfer / 1000.0, 3),
                    "contract_unit": "KB",
                    "est_bbl_per_unit": 1000.0,
                })
                for tid, v in net_draws.items():
                    _insert(conn, "tank_legs", {"movement_id": created_mid, "tank_id": tid, "planned_bbl": -round(v, 2)})
                _insert(conn, "tank_legs", {"movement_id": created_mid, "tank_id": recv_tank, "planned_bbl": tot_xfer})
                # Attach predicted post-blend specs as a TRANSFER unit object!
                _insert(conn, "delivery_units", {
                    "movement_id": created_mid,
                    "unit_type": "TRANSFER",
                    "name": f"Blend → {recv_tank} ({b_row['blend_code']})",
                    "volume_bbl": round(float(b_row["target_total_bbl"] or tot_xfer), 2),
                    "sample_date": None,
                    "lab": "CHARYBDIS PREDICTED",
                    "specs": b_row["predicted_specs"],
                    "notes": f"Predicted blend quality from Charybdis ({b_row['name']})",
                    "sort_order": 1,
                    **_stamp(),
                })
                _touch(conn, created_mid)

            elif mode in ("potential_outbound", "firm_outbound"):
                if not tank_draws:
                    raise HTTPException(422, "Add at least one Shore Tank stream to push an outbound tank draw")
                is_pot = 1 if mode == "potential_outbound" else 0
                mtype = str(payload.get("movement_type") or "BARGE").strip().upper()
                if not lists.allowed("movement_types", mtype):
                    mtype = "BARGE"
                cp = str(payload.get("counterparty") or "").strip() or None
                tot_out = round(sum(tank_draws.values()), 2)
                mv_vals = clean("movements", {
                    "move_date": move_date,
                    "stage": "Booked",
                    "is_potential": is_pot,
                    "movement_type": mtype,
                    "location": loc,
                    "transport": str(payload.get("transport") or "TBN").strip() or "TBN",
                    "description": f"{cp + ' · ' if cp else ''}{b_row['name']} ({b_row['blend_code']})",
                    "sort_order": _end_of_day(conn, move_date),
                }, required=("move_date", "movement_type", "location"))
                mv_vals["move_code"] = domain.next_move_code(conn, move_date)
                mv_vals["updated_by"] = sharing.caller().name
                created_mid = _insert(conn, "movements", mv_vals)
                prof_code = b_row.get("spec_profile")
                in_platts = prof_code in platts_specs.PLATTS_PROFILES
                _insert(conn, "deal_legs", {
                    "movement_id": created_mid,
                    "side": "SELL",
                    "counterparty": cp,
                    "grade": b_row.get("target_grade") or "LSFO",
                    "incoterm": str(payload.get("incoterm") or "FOB").strip().upper(),
                    "contract_qty": round(tot_out / 1000.0, 3),
                    "contract_unit": "KB",
                    "est_bbl_per_unit": 1000.0,
                    "is_platts_window": 1 if (payload.get("is_platts_window") and in_platts) else 0,
                    "platts_spec": prof_code if (payload.get("is_platts_window") and in_platts) else None,
                })
                for tid, v in tank_draws.items():
                    _insert(conn, "tank_legs", {"movement_id": created_mid, "tank_id": tid, "planned_bbl": -round(v, 2)})
                _touch(conn, created_mid)

            elif mode == "allocate_existing":
                target_mid = int(payload.get("target_movement_id") or 0)
                allocation.apply(conn, target_mid, mode, tank_draws, recv_tank, b_row["target_total_bbl"],
                                 payload, f"Charybdis {b_row['blend_code']}")
                if _movement_or_404(conn, target_mid)["movement_type"] == "TANK TRANSFER":
                    from . import quality_evidence
                    prior = [dict(r) for r in conn.execute(
                        "SELECT * FROM delivery_units WHERE movement_id=? AND unit_type='TRANSFER' AND document_id IS NULL",
                        (target_mid,)) if quality_evidence.predicted(dict(r))]
                    prediction = {
                        "name": f"Blend → {recv_tank} ({b_row['blend_code']})",
                        "sample_date": None, "volume_bbl": b_row["target_total_bbl"],
                        "specs": b_row["predicted_specs"], "lab": "CHARYBDIS PREDICTED",
                        "notes": f"Predicted blend quality from Charybdis ({b_row['name']})", **_stamp(),
                    }
                    same = next((r for r in prior if b_row["blend_code"] in r["name"]), None)
                    existing = same or (prior[0] if len(prior) == 1 else None)
                    if existing:
                        _update(conn, "delivery_units", existing["id"], prediction)
                    else:
                        _insert(conn, "delivery_units", {**prediction, "movement_id": target_mid, "unit_type": "TRANSFER"})
                created_mid = target_mid
                _touch(conn, target_mid)

            elif mode == "two_step_platts":
                # Step 1: Prior-day TANK TRANSFER into receiving_tank_id; Step 2: Single-tank draw on target (or newly created) outbound move
                if not recv_tank:
                    raise HTTPException(422, "Choose a Receiving Tank for the pre-load tank blend")
                net_draws = {tid: v for tid, v in tank_draws.items() if tid != recv_tank}
                if not net_draws:
                    raise HTTPException(422, "Add at least one source tank distinct from the receiving tank")
                load_vol = round(float(b_row["target_total_bbl"] or sum(net_draws.values())), 2)
                raw_target = int(payload.get("target_movement_id") or 0)
                if raw_target > 0:
                    target_m = _movement_or_404(conn, raw_target)
                    target_mid = raw_target
                    out_date = target_m["move_date"]
                    out_loc = target_m["location"]
                    out_pot = int(bool(target_m["is_potential"]))
                    out_code = target_m["move_code"]
                    previous = conn.execute(
                        "SELECT move_code FROM movements WHERE movement_type='TANK TRANSFER' "
                        "AND (notes=? OR (description LIKE ? AND notes=?)) LIMIT 1",
                        (f"Charybdis pre-load transfer for movement {target_mid}",
                         f"Pre-blend for {out_code} (%) → %",
                         "Pre-load in-tank blend to certify shore tank COA (Platts USGC 0.5%S MOC rule)"),
                    ).fetchone()
                    if previous:
                        raise HTTPException(409, f"{out_code} already has pre-blend {previous['move_code']}. "
                                            "Open that transfer to revise its allocation.")
                else:
                    m_type = str(payload.get("movement_type") or "BARGE").strip().upper()
                    cp = str(payload.get("counterparty") or "").strip() or None
                    out_date = move_date
                    out_loc = loc
                    out_pot = 1 if payload.get("is_potential", True) else 0
                    out_vals = clean("movements", {
                        "move_date": out_date,
                        "stage": "Booked",
                        "is_potential": out_pot,
                        "movement_type": m_type,
                        "location": out_loc,
                        "description": str(payload.get("description") or f"{b_row['name']} ({b_row['blend_code']})").strip(),
                        "transport": str(payload.get("transport") or "").strip() or None,
                        "notes": b_row.get("notes"),
                        "sort_order": _end_of_day(conn, out_date),
                    }, required=("move_date", "movement_type", "location"))
                    out_vals["move_code"] = domain.next_move_code(conn, out_date)
                    out_vals["updated_by"] = sharing.caller().name
                    target_mid = _insert(conn, "movements", out_vals)
                    out_code = out_vals["move_code"]
                    prof_code = b_row.get("spec_profile")
                    in_platts = prof_code in platts_specs.PLATTS_PROFILES
                    _insert(conn, "deal_legs", {
                        "movement_id": target_mid,
                        "side": "SELL",
                        "counterparty": cp,
                        "grade": b_row.get("target_grade") or "LSFO",
                        "incoterm": str(payload.get("incoterm") or "FOB").strip().upper(),
                        "contract_qty": round(load_vol / 1000.0, 3),
                        "contract_unit": "KB",
                        "est_bbl_per_unit": 1000.0,
                        "is_platts_window": 1 if (payload.get("is_platts_window") and in_platts) else 0,
                        "platts_spec": prof_code if (payload.get("is_platts_window") and in_platts) else None,
                    })

                xfer_day = (domain.parse_date(out_date) - timedelta(days=1)).isoformat()
                tot_xfer = round(sum(net_draws.values()), 2)
                mv_vals = clean("movements", {
                    "move_date": xfer_day,
                    "stage": "Booked",
                    "is_potential": out_pot,
                    "movement_type": "TANK TRANSFER",
                    "location": out_loc,
                    "description": f"Pre-blend for {out_code} ({b_row['blend_code']}) → {recv_tank}",
                    "inspector": "N/A",
                    "notes": f"Charybdis pre-load transfer for movement {target_mid}",
                    "sort_order": _end_of_day(conn, xfer_day),
                }, required=("move_date", "movement_type", "location"))
                mv_vals["move_code"] = domain.next_move_code(conn, xfer_day)
                mv_vals["updated_by"] = sharing.caller().name
                secondary_mid = _insert(conn, "movements", mv_vals)
                _insert(conn, "deal_legs", {
                    "movement_id": secondary_mid,
                    "side": "INTERNAL",
                    "grade": b_row.get("target_grade") or "LSFO",
                    "incoterm": "N/A",
                    "contract_qty": round(tot_xfer / 1000.0, 3),
                    "contract_unit": "KB",
                    "est_bbl_per_unit": 1000.0,
                })
                for tid, v in net_draws.items():
                    _insert(conn, "tank_legs", {"movement_id": secondary_mid, "tank_id": tid, "planned_bbl": -round(v, 2)})
                _insert(conn, "tank_legs", {"movement_id": secondary_mid, "tank_id": recv_tank, "planned_bbl": tot_xfer})
                _insert(conn, "delivery_units", {
                    "movement_id": secondary_mid,
                    "unit_type": "TRANSFER",
                    "name": f"{b_row['blend_code']} → {recv_tank}",
                    "volume_bbl": tot_xfer,
                    "sample_date": None,
                    "lab": "CHARYBDIS PREDICTED",
                    "specs": b_row["predicted_specs"],
                    "notes": f"Predicted post-blend specs for {b_row['name']}",
                    "sort_order": 1,
                    **_stamp(),
                })
                _touch(conn, secondary_mid)

                # Step 2: Single-tank outbound draw on target_mid
                allocation.apply(conn, target_mid, mode, tank_draws, recv_tank, load_vol, payload,
                                 f"Single-tank load after {mv_vals['move_code']} ({b_row['blend_code']})")
                # The load follows the actual scheduled transfer. Don't displace
                # a predecessor the operator has already selected for this lifting.
                conn.execute("UPDATE movements SET depends_on_id=? WHERE id=? AND depends_on_id IS NULL",
                             (secondary_mid, target_mid))
                created_mid = target_mid
                _touch(conn, target_mid)
            else:
                raise HTTPException(422, f"Unknown push_mode {mode!r}")

            _update(conn, "blends", bid, {
                "movement_id": created_mid,
                "status": "scheduled" if b_row["status"] == "potential" else b_row["status"],
                **_stamp(),
            })

        ds = domain.load(conn)
        updated_blend = _blend_view(conn, dict(conn.execute("SELECT * FROM blends WHERE id = ?", (bid,)).fetchone()), ds, t)
        return {
            "blend": updated_blend,
            "movement": movement_detail(conn, created_mid),
            "pre_blend_movement": movement_detail(conn, secondary_mid) if secondary_mid else None,
        }


# --------------------------------------------------------------------------- Terminal & Delays / BOSTCO Intelligence

def _extract_movement_doc_milestones(conn, movement_id: int, ds) -> dict:
    """Scan all filed emails/PDFs on a movement and fill blank milestone timestamps."""
    row = _movement_or_404(conn, movement_id)
    tank_ids = [t["id"] for t in ds.tanks]
    inspectors = ds.added.get("inspectors", ())
    out = ir.result()
    for doc in ds.docs.get(movement_id, []):
        try:
            msg = _message_for(doc)
        except Exception:
            continue
        if msg is None:
            continue
        kind = intake.detect(msg, tank_ids, inspectors)
        if kind == "t4":
            tn = intake.parse_t4(msg, tank_ids, inspectors)
            ms = {"nominated_at": tn.created_at.strftime("%Y-%m-%dT%H:%M")} if tn.created_at else {}
        else:
            ms = intake.extract_milestones(msg, tank_ids)
        if not ms:
            continue
        ref = ir.document(doc, row)
        ir.linked(conn, out, ref)
        fills, conflicts = ir.reconcile(conn, ref, row, ms)
        row.update({e["field"]: e["incoming"] for e in fills})
        out["changed"].extend(fills)
        out["review"].extend({**e, "kind": "t4" if kind == "t4" else "inspector"} for e in conflicts)
    if out["changed"]:
        _touch(conn, movement_id)
    return out


@app.post("/api/movements/{movement_id}/extract-milestones")
def extract_movement_milestones(movement_id: int):
    with db.session() as conn:
        ds = domain.load(conn)
        with _writing(conn):
            out = _extract_movement_doc_milestones(conn, movement_id, ds)
        return {"movement_id": movement_id, "integration": out, "applied": {e["field"]: e["incoming"] for e in out["changed"]},
                "movement": movement_detail(conn, movement_id)}


@app.post("/api/terminal/backfill-milestones")
def backfill_all_milestones():
    """Scan filed emails/PDFs across movements and backfill any blank operational timestamps."""
    updated_moves = 0
    fields_filled = 0
    results = []
    with db.session() as conn:
        ds = domain.load(conn)
        with _writing(conn):
            for mid in list(ds.docs.keys()):
                if mid not in ds.movements:
                    continue
                applied = _extract_movement_doc_milestones(conn, mid, ds)
                results.append(applied)
                if applied["changed"]:
                    updated_moves += 1
                    fields_filled += len(applied["changed"])
    return {"movements_updated": updated_moves, "fields_filled": fields_filled, "integration": ir.merge(*results)}


@app.post("/api/movements/{movement_id}/delays")
def create_movement_delay(movement_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    payload["movement_id"] = movement_id
    payload.setdefault("category", "terminal_qa")
    payload.setdefault("lost_hours", 0.0)
    values = clean("movement_delays", payload, required=("category", "summary"))
    with db.session() as conn:
        with _writing(conn):
            m = _movement_or_404(conn, movement_id)
            ds = domain.load(conn)
            ex = bostco.movement_execution(ds, m, today=today())
            values.setdefault("location", m["location"])
            values.setdefault(
                "move_label",
                f"{m['move_code']} · {m.get('transport') or m.get('description') or m['movement_type']}",
            )
            values.setdefault(
                "tanks_text",
                ", ".join(dict.fromkeys(l["tank_id"] for l in ds.legs.get(movement_id, []))) or None,
            )
            if not values.get("corridor_id") and ex.get("corridor_id"):
                values["corridor_id"] = ex["corridor_id"]
            if not values.get("bostco_order_text") and m.get("bostco_order_nbr"):
                values["bostco_order_text"] = str(m["bostco_order_nbr"])
            values.update(_stamp())
            did = _insert(conn, "movement_delays", values)
            _touch(conn, movement_id)
        return {"delay_id": did, "movement": movement_detail(conn, movement_id)}


@app.post("/api/delays")
def create_delay(payload: dict = Body(...)):
    payload = dict(payload)
    mid = payload.get("movement_id")
    if mid not in (None, ""):
        return create_movement_delay(int(mid), payload)
    payload.setdefault("category", "terminal_qa")
    payload.setdefault("location", "BOSTCO")
    payload.setdefault("lost_hours", 0.0)
    values = clean("movement_delays", payload, required=("category", "summary"))
    with db.session() as conn:
        with _writing(conn):
            values.update(_stamp())
            did = _insert(conn, "movement_delays", values)
            row = dict(conn.execute("SELECT * FROM movement_delays WHERE id = ?", (did,)).fetchone())
    return {"delay": row}


@app.put("/api/delays/{delay_id}")
def update_delay(delay_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    payload.pop("_was", None)
    values = clean("movement_delays", payload)
    with db.session() as conn:
        with _writing(conn):
            existing = conn.execute("SELECT * FROM movement_delays WHERE id = ?", (delay_id,)).fetchone()
            if not existing:
                raise HTTPException(404, f"Delay {delay_id} not found")
            if "movement_id" in values and values["movement_id"] is not None:
                _movement_or_404(conn, values["movement_id"])
            values.update(_stamp())
            _update(conn, "movement_delays", delay_id, values)
            for mid in {existing["movement_id"], values.get("movement_id")} - {None}:
                _touch(conn, mid)
            updated = dict(conn.execute("SELECT * FROM movement_delays WHERE id = ?", (delay_id,)).fetchone())
        mid_out = updated.get("movement_id")
        return {"delay": updated, "movement": movement_detail(conn, mid_out) if mid_out else None}


@app.delete("/api/delays/{delay_id}")
def delete_delay(delay_id: int):
    with db.session() as conn:
        with _writing(conn):
            existing = conn.execute("SELECT * FROM movement_delays WHERE id = ?", (delay_id,)).fetchone()
            if not existing:
                raise HTTPException(404, f"Delay {delay_id} not found")
            mid = existing["movement_id"]
            conn.execute("DELETE FROM movement_delays WHERE id = ?", (delay_id,))
            if mid is not None and conn.execute("SELECT 1 FROM movements WHERE id = ?", (mid,)).fetchone():
                _touch(conn, mid)
        return {"deleted": delay_id, "movement": movement_detail(conn, mid) if mid else None}


@app.post("/api/bostco/seed-postmortems")
def seed_bostco_postmortems():
    with db.session() as conn:
        ds = domain.load(conn)
        with _writing(conn):
            inserted = bostco.seed_nov_2026_postmortems(conn, ds, updated_by=sharing.caller().name)
    return {"inserted": inserted}


@app.post("/api/bostco/line-segments/import")
async def import_bostco_line_segments(
    request: Request,
    files: list[UploadFile] | None = File(default=None),
):
    """Import one or more Kinder Morgan BOSTCO Line Segment CSV exports (multipart upload or JSON text)."""
    csv_items: list[tuple[str, str]] = []
    if files:
        for f in files:
            raw_bytes = await f.read()
            text = raw_bytes.decode("utf-8-sig", errors="replace")
            csv_items.append((f.filename or "Line Segment.csv", text))
    else:
        body = await request.json()
        text = str(body.get("csv_text") or "")
        fname = str(body.get("filename") or "Line Segment.csv")
        csv_items.append((fname, text))

    if not csv_items:
        raise HTTPException(422, "Provide at least one Line Segment CSV file")

    results = []
    with db.session() as conn:
        with _writing(conn):
            ds = domain.load(conn)
            for fname, text in csv_items:
                if not bostco.is_line_segment_csv(fname, text):
                    raise HTTPException(
                        422,
                        f"{fname} does not look like a BOSTCO Line Segment export (expected columns 'Line Segment' and 'ORDER_NBR')",
                    )
                res = bostco.import_line_segment_csv(
                    conn,
                    text,
                    source_file=fname,
                    ds=ds,
                    imported_by=sharing.caller().name,
                    auto_link=True,
                )
                for mid in {e["movement_id"] for e in res["integration"]["changed"] + [
                        e for e in res["integration"]["linked"] if e["new"]]}:
                    _touch(conn, mid)
                results.append(res)
                ds = domain.load(conn)
    return {
        "results": results,
        "integration": ir.merge(*(r["integration"] for r in results)),
        "rows_updated": sum(r["rows_updated"] for r in results),
        "rows_inserted": sum(r["rows_inserted"] for r in results),
        "rows_skipped": sum(r["rows_skipped"] for r in results),
        "auto_linked_orders": sum(r["auto_linked_orders"] for r in results),
    }


@app.post("/api/bostco/orders/{order_nbr}/link")
def link_bostco_order(order_nbr: int, payload: dict = Body(...)):
    raw_mid = payload.get("movement_id")
    mid = None if raw_mid in (None, "") else int(raw_mid)
    with db.session() as conn:
        with _writing(conn):
            if mid is not None:
                _movement_or_404(conn, mid)
            try:
                res = bostco.link_portal_order(conn, order_nbr, mid, fill_milestones=bool(payload.get("fill_milestones", True)))
            except ValueError as exc:
                raise HTTPException(404, str(exc)) from None
            if mid is not None:
                _touch(conn, mid)
    return res


@app.post("/api/bostco/dock-log/import")
async def import_bostco_dock_log(request: Request):
    ctype = (request.headers.get("content-type") or "").lower()
    raw_text = ""
    auto_link = True
    apply_to_movements = True
    if "multipart/form-data" in ctype:
        form = await request.form()
        auto_link = str(form.get("auto_link") or "true").lower() not in ("0", "false", "no")
        apply_to_movements = str(form.get("apply_to_movements") or "true").lower() not in ("0", "false", "no")
        chunks: list[str] = []
        if form.get("text"):
            chunks.append(str(form.get("text")))
        for item in form.getlist("files"):
            if hasattr(item, "read"):
                raw = await item.read()
                try:
                    chunks.append(raw.decode("utf-8-sig"))
                except UnicodeDecodeError:
                    chunks.append(raw.decode("cp1252", errors="replace"))
        raw_text = "\n".join(chunks)
    else:
        body = await request.json()
        raw_text = str(body.get("text") or "")
        if "auto_link" in body:
            auto_link = bool(body.get("auto_link"))
        if "apply_to_movements" in body:
            apply_to_movements = bool(body.get("apply_to_movements"))

    if not raw_text.strip() or not bostco_dock_log.is_bostco_dock_scheduler_text(raw_text):
        raise HTTPException(
            422,
            "Text does not look like a BOSTCO Historical Dock Scheduler copy-paste (expected tab-delimited Barge/Ship & Dock columns)",
        )

    with db.session() as conn:
        with _writing(conn):
            bostco_dock_log.ensure_dock_log_table(conn)
            res = bostco_dock_log.import_dock_scheduler_text(
                conn,
                raw_text,
                auto_link=auto_link,
                apply_to_movements=apply_to_movements,
            )
            for m_item in res.get("matches") or []:
                if m_item.get("applied_fields") and m_item.get("movement_id"):
                    _touch(conn, int(m_item["movement_id"]))
    return {
        **res,
        "unmatched_rows": res.get("unmatched", []),
    }


@app.post("/api/bostco/dock-log/{log_id}/link")
def link_bostco_dock_log(log_id: int, payload: dict = Body(...)):
    raw_mid = payload.get("movement_id")
    mid = None if raw_mid in (None, "") else int(raw_mid)
    apply_to_movement = bool(payload.get("apply_to_movement", True))
    with db.session() as conn:
        with _writing(conn):
            bostco_dock_log.ensure_dock_log_table(conn)
            if mid is not None:
                _movement_or_404(conn, mid)
            try:
                res = bostco_dock_log.link_dock_log(conn, log_id, mid, apply_to_movement=apply_to_movement)
            except ValueError as exc:
                raise HTTPException(404, str(exc)) from None
            if mid is not None:
                _touch(conn, mid)
    return res


def _import_source_review(conn, source, sid, kind=None):
    """Rebuild discrepancies from current evidence. Neither client-supplied values nor stale links are trusted."""
    out, ops = ir.result(), {}
    if source == "dock":
        row = conn.execute("SELECT * FROM bostco_dock_logs WHERE id=?", (sid,)).fetchone()
        if not row:
            raise HTTPException(404, "Dock visit not found")
        entry = bostco_dock_log._hydrate_dock_row(dict(row))
        mid = entry["movement_id"]
        if not mid:
            out["review"].append({**bostco_dock_log.dock_ref(sid, entry),
                                  "candidates": bostco_dock_log.score_movement_candidates(conn, entry)})
            return out, ops
        m = _movement_or_404(conn, mid)
        ref = bostco_dock_log.dock_ref(sid, entry, m)
        values = bostco_dock_log.dock_observations(entry, m)
    elif source == "line":
        try:
            events, values = bostco.order_observations(conn, sid)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from None
        mids = {e["movement_id"] for e in events if e["movement_id"]}
        if len(mids) != 1:
            ds = domain.load(conn)
            order = next(o for o in bostco.portal_orders_rollup(conn, ds) if o["order_nbr"] == sid)
            out["review"].append({**ir.source("line", sid, f"Order {sid}"), "candidates": order["candidates"]})
            return out, ops
        m = _movement_or_404(conn, mids.pop())
        ref = ir.source("line", sid, f"Order {sid}", m)
    elif source == "document":
        doc = _doc_or_404(conn, sid)
        if not doc["movement_id"]:
            return out, ops
        m = _movement_or_404(conn, doc["movement_id"])
        ref = ir.document(doc, m)
        try:
            message = _message_for(doc)
        except mailread.Unreadable as exc:
            raise HTTPException(422, str(exc)) from None
        if not message:
            raise HTTPException(422, "Document cannot be read")
        p = intake.propose(message, domain.load(conn), choice=m["id"], kind=kind, today=today())
        changes, _, conflicts = _doc_plan(conn, doc, p, m)
        out["review"].extend(e for e in changes if e["conflict"])
        out["review"].extend({**e, "kind": p.kind} for e in conflicts)
        ops = {c.id: c.ops for c in p.changes}
        ir.linked(conn, out, ref)
        return out, ops
    else:
        raise HTTPException(422, "Unknown evidence source")
    ir.linked(conn, out, ref)
    _, out["review"] = ir.reconcile(conn, ref, m, values, write=False)
    return out, ops


@app.get("/api/import-review/{source}/{sid}")
def review_import_source(source: str, sid: int, kind: str | None = None):
    with db.session() as conn:
        out, _ = _import_source_review(conn, source, sid, kind)
        return {"integration": out}


@app.post("/api/import-review/{source}/{sid}")
def resolve_import_source(source: str, sid: int, payload: dict = Body(...)):
    decision = payload.get("decision")
    if decision not in ("keep", "use"):
        raise HTTPException(422, "Choose Keep current or Use source")
    with db.session() as conn, _writing(conn):
        out, ops = _import_source_review(conn, source, sid, payload.get("kind"))
        row = next((e for e in out["review"] if e.get("token") and e["token"] == payload.get("token")), None)
        if not row:
            raise HTTPException(409, "This comparison has changed. Reopen Review for the current values.")
        if decision == "keep":
            ir.keep(conn, row)
        elif row["field"] in ops:
            for op in ops[row["field"]]:
                _apply_operation(conn, row["movement_id"], op)
        else:
            ir.apply_field(conn, row)
        _touch(conn, row["movement_id"])
        fresh, _ = _import_source_review(conn, source, sid, payload.get("kind"))
        if decision == "use":
            fresh["changed"].append(row)
        return {"integration": fresh}


@app.get("/api/terminal/overview")
def terminal_overview(month: str | None = None, horizon_days: int = 21, past_days: int = 14):
    t = today()
    target_month = (month or t.isoformat()[:7])[:7]
    horizon_days = max(3, min(90, int(horizon_days)))
    past_days = max(0, min(90, int(past_days)))
    start_day = t - timedelta(days=past_days)
    end_day = t + timedelta(days=horizon_days)

    with db.session() as conn:
        ds = domain.load(conn)
        warnings, proj = domain.analyze(ds, t, config.load_settings())
        delay_data = bostco.delay_ledger_and_analytics(conn, ds, today=t)
        orders = bostco.portal_orders_rollup(conn, ds)
        dock_logs = bostco_dock_log.dock_logs_rollup(conn)
        congestion = bostco.congestion_thermometer(orders)
        throughput = bostco.prepaid_throughput_summary(ds, target_month, today=t)
        try:
            batches = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM bostco_import_batches ORDER BY id DESC LIMIT 12"
                )
            ]
        except sqlite3.OperationalError:
            batches = []

    gantt_items = []
    active_alerts = []
    for mid, m in ds.movements.items():
        if m["movement_type"] == "BOOKOUT":
            continue
        chk = ds.bostco_checks.get(mid) or {}
        ex = chk.get("execution") or {}
        m_day = domain.parse_date(m["move_date"])
        has_alert = bool(chk.get("lockouts") or [x for x in (chk.get("tsa") or []) if x["severity"] != "ok"])
        if start_day <= m_day <= end_day or (has_alert and m_day >= t - timedelta(days=3)):
            deals = ds.deals.get(mid, [])
            legs = ds.legs.get(mid, [])
            own_tanks = [l["tank_id"] for l in legs if l.get("tank_id")]
            blob_txt = f"{m.get('transport') or ''} {m.get('description') or ''}"
            peer_tanks = [
                tk for tk in dict.fromkeys(re.findall(r"\b(?:9|20|30|50|100|150|200|300|320)-\d{1,2}\b", blob_txt))
                if tk not in own_tanks and tk not in {x["id"] for x in ds.tanks}
            ]
            tank_grade_map = {x["id"]: x.get("grade") for x in ds.tanks}
            move_grades = list(dict.fromkeys(
                [*(d["grade"] for d in deals if d.get("grade")), *(tank_grade_map.get(tid) for tid in own_tanks if tank_grade_map.get(tid))]
            ))
            gantt_items.append({
                "id": mid,
                "move_code": m["move_code"],
                "move_date": m["move_date"],
                "stage": m["stage"],
                "is_potential": bool(m["is_potential"]),
                "location": m["location"],
                "movement_type": m["movement_type"],
                "transport": m.get("transport"),
                "description": m.get("description"),
                "counterparty": ", ".join(dict.fromkeys(d["counterparty"] for d in deals if d.get("counterparty"))),
                "deal_sides": sorted({d["side"] for d in deals if d.get("side")}),
                "grades": move_grades,
                "tanks": own_tanks,
                "leg_deltas": [
                    {"tank_id": l["tank_id"], "bbl": round(domain.effective_bbl(l), 1)}
                    for l in legs if l.get("tank_id")
                ],
                "peer_tanks": peer_tanks,
                "depends_on_id": m.get("depends_on_id"),
                "bostco_order_nbr": m.get("bostco_order_nbr"),
                "backload_first": bool(m.get("backload_first")),
                "multi_grade": bool(m.get("multi_grade")),
                "status": chk.get("status", "ok"),
                "execution": ex,
                "h2s": chk.get("h2s") or {},
                "lockouts": chk.get("lockouts") or [],
                "tsa": chk.get("tsa") or [],
                "advisories": chk.get("advisories") or [],
                "gates": chk.get("gates") or [],
                "vessel_loa_ft": m.get("vessel_loa_ft"),
                "vessel_beam_ft": m.get("vessel_beam_ft"),
                "vessel_rate_cap_bph": m.get("vessel_rate_cap_bph"),
            })
        if m_day >= t - timedelta(days=3) and m["stage"] not in ("Gauged", "Actualized"):
            for lk in chk.get("lockouts") or []:
                active_alerts.append({
                    "movement_id": mid,
                    "move_code": m["move_code"],
                    "move_date": m["move_date"],
                    "location": m["location"],
                    "kind": "lockout",
                    "severity": lk["severity"],
                    "rule": lk["rule"],
                    "title": lk["title"],
                    "detail": lk["detail"],
                })
            for ts in chk.get("tsa") or []:
                if ts["severity"] == "ok":
                    continue
                active_alerts.append({
                    "movement_id": mid,
                    "move_code": m["move_code"],
                    "move_date": m["move_date"],
                    "location": m["location"],
                    "kind": "tsa",
                    "severity": ts["severity"],
                    "rule": ts["rule"],
                    "clause": ts.get("clause"),
                    "title": ts["title"],
                    "detail": ts["detail"],
                })

    sev_rank = {"danger": 0, "warning": 1, "info": 2}
    active_alerts.sort(key=lambda a: (sev_rank.get(a["severity"], 9), a["move_date"], a["move_code"]))
    gantt_items.sort(key=lambda g: (g["execution"].get("window_start") or g["move_date"], g["move_code"]))

    tank_days = {
        d.isoformat(): {tid: round(float(bal or 0), 1) for tid, bal in bals.items()}
        for d, bals in proj.eod.items()
        if start_day <= d <= end_day
    }

    return {
        "today": t.isoformat(),
        "month": target_month,
        "window": {"start": start_day.isoformat(), "end": end_day.isoformat(), "past_days": past_days, "horizon_days": horizon_days},
        "corridors": bostco.CORRIDOR_CATALOG,
        "topology": bostco_topology.topology_payload(),
        "strip_observed": bostco.strip_observations(ds),
        "tanks": domain.tank_strip(ds, proj, t),
        "tank_days": tank_days,
        "gantt_movements": gantt_items,
        "active_alerts": active_alerts,
        "delay_analytics": delay_data,
        "portal_orders": orders,
        "dock_logs": dock_logs,
        "congestion": congestion,
        "throughput": throughput,
        "import_batches": batches,
    }


@app.get("/api/terminal/export.xlsx")
def export_terminal_delays_xlsx(month: str | None = None):
    t = today()
    with db.session() as conn:
        xlsx_bytes = export_xlsx.build_delay_workbook_bytes(conn, today=t, month=month)
    fname = f"Scylla_Terminal_Delay_Evidence_{t.isoformat()}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# --------------------------------------------------------------------------- backup / export / settings

@app.get("/api/backup/status")
def backup_status():
    return engine.status()


@app.post("/api/backup/now")
def backup_now():
    try:
        return engine.run("manual")
    except Exception as exc:
        raise HTTPException(500, f"Backup failed: {exc}") from None


@app.get("/api/backup/snapshots")
def backup_snapshots():
    return engine.list_snapshots()


@app.post("/api/backup/restore")
def backup_restore(payload: dict = Body(...)):
    result = engine.restore(str(payload.get("name") or ""))
    return {**result, "status": engine.status()}


@app.post("/api/export")
def export_now():
    try:
        path = export_xlsx.write_snapshot()
    except PermissionError as exc:
        raise HTTPException(423, str(exc)) from None
    return {"path": str(path)}


@app.post("/api/export/open")
def export_open():
    path = export_xlsx.export_path()
    if not path.exists():
        raise HTTPException(404, "No snapshot yet — export first")
    os.startfile(str(path))  # type: ignore[attr-defined]
    return {"ok": True}


@app.get("/api/export/download")
def export_download():
    """A fresh Excel snapshot as a download, for a browser on another PC."""
    try:
        path = export_xlsx.write_snapshot()
    except PermissionError as exc:
        raise HTTPException(423, str(exc)) from None
    return FileResponse(path, filename=path.name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


SECRET_SETTINGS = ("host_passcode_hash", "admin_passcode_hash", "host_secret")
SERVER_LOCKED_SETTINGS = ("db_path", "cloud_root", "host_enabled", "host_port", "host_user_name")


@app.get("/api/settings")
def get_settings():
    s = config.load_settings()
    in_server_mode = server_mode()
    sharing_now = True if in_server_mode else on_network()
    reasons = []
    if not in_server_mode:
        if Path(s["db_path"]).resolve() != db.active_path().resolve():
            reasons.append("use the new database path")
        if bool(s["host_enabled"]) != sharing_now:
            reasons.append("start sharing" if s["host_enabled"] else "stop sharing")
        elif sharing_now and getattr(app.state, "port", s["host_port"]) != s["host_port"]:
            reasons.append("use the new sharing port")
    return {
        **{k: v for k, v in s.items() if k not in SECRET_SETTINGS},
        "server_mode": in_server_mode,
        "active_db_path": str(db.active_path()),
        "restart_required": bool(reasons),
        "restart_reasons": reasons,
        "detected_cloud_root": str(config.detect_cloud_root()),
        "app_home": str(config.app_home()),
        "host_passcode_set": bool(s["host_passcode_hash"]),
        "admin_passcode_set": bool(s.get("admin_passcode_hash")),
        "passcode_min": sharing.PASSCODE_MIN,
        "sharing_now": sharing_now,
        "share_error": getattr(app.state, "share_error", None),
        "host_pc": sharing.host_name(),
        "host_addresses": sharing.addresses(int(s["host_port"])),
    }


@app.put("/api/settings")
def put_settings(request: Request, response: Response, payload: dict = Body(...)):
    in_server_mode = server_mode()
    payload = {k: v for k, v in dict(payload).items() if k not in SECRET_SETTINGS}
    if in_server_mode:
        for locked in SERVER_LOCKED_SETTINGS:
            payload.pop(locked, None)

    passcode = payload.pop("host_passcode", None)
    if passcode not in (None, ""):
        passcode = str(passcode).strip()
        if len(passcode) < sharing.PASSCODE_MIN:
            raise ValueError(f"The passcode needs at least {sharing.PASSCODE_MIN} characters")
        payload["host_passcode_hash"] = sharing.hash_passcode(passcode)

    admin_passcode = payload.pop("admin_passcode", None)
    clear_admin = bool(payload.pop("clear_admin_passcode", False))
    if in_server_mode:
        if clear_admin:
            payload["admin_passcode_hash"] = ""
        elif admin_passcode not in (None, ""):
            admin_passcode = str(admin_passcode).strip()
            if len(admin_passcode) < sharing.PASSCODE_MIN:
                raise ValueError(f"The admin passcode needs at least {sharing.PASSCODE_MIN} characters")
            payload["admin_passcode_hash"] = sharing.hash_passcode(admin_passcode)

    saved = config.save_settings(payload)
    who = sharing.caller()
    if in_server_mode and who.name and ("host_passcode_hash" in payload or "admin_passcode_hash" in payload):
        # Keep the admin who rotated the passcode signed in while invalidating everyone else's old cookies.
        response.set_cookie(
            sharing.COOKIE,
            sharing.make_token(who.name, saved, admin=bool(saved.get("admin_passcode_hash"))),
            max_age=sharing.SESSION_DAYS * 86400,
            httponly=True,
            secure=_is_https(request),
            samesite="strict",
            path="/",
        )
    return get_settings()


# --------------------------------------------------------------------------- frontend

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
