"""Local paths and user settings.

Settings and the live database live under %LOCALAPPDATA%; only backups, documents
and the Excel snapshot go to the OneDrive cloud root.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import threading
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

APP_NAME = "FuelOilOpsTracker"
_lock = threading.RLock()
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})

DEFAULTS = {
    "db_path": "",
    "cloud_root": "",
    "backup_debounce_s": 60,
    "backup_retention_days": 30,
    "paperwork_since": "",
    # Sharing with a second PC on the company network (see sharing.py). Off unless switched on in Settings.
    "host_enabled": False,
    "host_port": 8765,
    "host_user_name": "",
    "host_passcode_hash": "",   # never the passcode itself
    "admin_passcode_hash": "",  # optional separate admin passcode in server mode
    "host_secret": "",          # signs sign-in cookies
}


def is_server_mode() -> bool:
    """True when running as a headless multi-user server rather than a desktop app on a user's PC."""
    return os.environ.get("FOT_SERVER_MODE", "").strip().lower() in _TRUE_VALUES


def now_local() -> datetime:
    """Current naive timestamp in the configured desk timezone (or host OS local time)."""
    tz_name = os.environ.get("FOT_TIMEZONE", "").strip()
    if tz_name:
        try:
            return datetime.now(ZoneInfo(tz_name)).replace(tzinfo=None)
        except ZoneInfoNotFoundError:
            pass
    return datetime.now()


def today_local() -> date:
    return now_local().date()


def admin_names_from_env() -> set[str]:
    raw = os.environ.get("FOT_ADMINS", "")
    return {" ".join(part.split()).lower() for part in raw.split(",") if part.strip()}


def app_home() -> Path:
    base = os.environ.get("FOT_HOME")
    if base:
        home = Path(base)
    elif sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        home = Path(local) / APP_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        home = Path(xdg) / APP_NAME
    home.mkdir(parents=True, exist_ok=True)
    return home


def onedrive_roots() -> list[Path]:
    roots = []
    for var in ("OneDriveCommercial", "OneDrive", "OneDriveConsumer"):
        value = os.environ.get(var)
        if value:
            roots.append(Path(value))
    return roots


def is_inside_onedrive(path) -> bool:
    p = Path(path).expanduser().resolve()
    for root in onedrive_roots():
        try:
            p.relative_to(root.resolve())
            return True
        except ValueError:
            pass
    return any(part.lower().startswith("onedrive") for part in p.parts)


def detect_cloud_root() -> Path:
    for var in ("OneDriveCommercial", "OneDrive"):
        value = os.environ.get(var)
        if value and Path(value).is_dir():
            return Path(value) / APP_NAME
    return app_home() / "CloudFallback"


def _settings_file() -> Path:
    return app_home() / "settings.json"


def _write_json_atomic(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_settings() -> dict:
    with _lock:
        data = dict(DEFAULTS)
        f = _settings_file()
        if f.exists():
            try:
                data.update(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        changed = False
        if not data["db_path"]:
            data["db_path"] = str(app_home() / "tracker.db")
            changed = True
        if not data["cloud_root"]:
            data["cloud_root"] = str(detect_cloud_root())
            changed = True
        if not data["paperwork_since"]:
            data["paperwork_since"] = today_local().replace(day=1).isoformat()
            changed = True
        if changed or not f.exists():
            _write_json_atomic(f, data)
        # Environment overrides (used by tests and server deployments) are never persisted.
        if os.environ.get("FOT_DB_PATH"):
            data["db_path"] = os.environ["FOT_DB_PATH"]
        storage_override = os.environ.get("FOT_CLOUD_ROOT") or os.environ.get("FOT_STORAGE_ROOT")
        if storage_override:
            data["cloud_root"] = storage_override
        return data


def save_settings(updates: dict) -> dict:
    with _lock:
        current = load_settings()
        merged = dict(current)
        for key, value in updates.items():
            if key not in DEFAULTS:
                raise ValueError(f"Unknown setting: {key}")
            merged[key] = value

        db_path = Path(str(merged["db_path"]).strip()).expanduser()
        if not db_path.suffix:
            raise ValueError("Database path must point to a .db file")
        if not is_server_mode() and is_inside_onedrive(db_path):
            raise ValueError("The live database must stay on local disk, not inside OneDrive")
        merged["db_path"] = str(db_path)

        cloud = str(merged["cloud_root"]).strip()
        if not cloud:
            raise ValueError("Cloud root is required")
        merged["cloud_root"] = str(Path(cloud).expanduser())

        debounce = int(merged["backup_debounce_s"])
        if not 10 <= debounce <= 3600:
            raise ValueError("Backup debounce must be between 10 and 3600 seconds")
        merged["backup_debounce_s"] = debounce

        retention = int(merged["backup_retention_days"])
        if not 1 <= retention <= 365:
            raise ValueError("Backup retention must be between 1 and 365 days")
        merged["backup_retention_days"] = retention

        merged["paperwork_since"] = date.fromisoformat(str(merged["paperwork_since"])).isoformat()

        merged["host_enabled"] = bool(merged["host_enabled"])
        port = int(merged["host_port"])
        if not 1024 <= port <= 65535:
            raise ValueError("The sharing port must be between 1024 and 65535")
        merged["host_port"] = port
        merged["host_user_name"] = str(merged["host_user_name"] or "").strip()[:40]
        merged["admin_passcode_hash"] = str(merged.get("admin_passcode_hash") or "")
        if merged["host_enabled"]:
            if not merged["host_user_name"]:
                raise ValueError("Enter your name before sharing Scylla")
            if not merged["host_passcode_hash"]:
                raise ValueError("Set a passcode before sharing Scylla")
            if not merged["host_secret"]:
                merged["host_secret"] = secrets.token_hex(32)
        elif (merged["host_passcode_hash"] or merged["admin_passcode_hash"]) and not merged["host_secret"]:
            merged["host_secret"] = secrets.token_hex(32)

        persisted = {k: merged[k] for k in DEFAULTS}
        _write_json_atomic(_settings_file(), persisted)
        return load_settings()


def load_state() -> dict:
    """Runtime state (last backup time etc.), kept outside the DB so it never dirties it."""
    with _lock:
        f = app_home() / "state.json"
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
        return {}


def update_state(**values) -> dict:
    with _lock:
        state = load_state()
        state.update(values)
        _write_json_atomic(app_home() / "state.json", state)
        return state
