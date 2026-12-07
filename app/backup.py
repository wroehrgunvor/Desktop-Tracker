"""Atomic SQLite backups into the OneDrive cloud root, plus restore.

Snapshots are always produced with sqlite3.Connection.backup() into a temp file inside the
Backups folder and then swapped in with os.replace(), so OneDrive only ever sees complete files.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import config, db

log = logging.getLogger("tracker.backup")

LATEST = "tracker_latest.db"
DATED_RE = re.compile(r"^tracker_(\d{4}-\d{2}-\d{2})\.db$")
REQUIRED_TABLES = {"tanks", "movements", "deal_legs", "tank_legs", "gauges", "documents"}


def backups_dir() -> Path:
    return Path(config.load_settings()["cloud_root"]) / "Backups"


def _replace_with_retry(src: Path, dst: Path, attempts=8) -> None:
    # OneDrive briefly locks files while uploading; retry instead of failing the backup.
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.25 * (i + 1))


def _staging_tmp(name: str) -> Path:
    stage = config.app_home() / "staging"
    stage.mkdir(parents=True, exist_ok=True)
    return stage / f".{name}.{os.getpid()}.{threading.get_ident()}.tmp"


def _snapshot(live_path: Path, dest: Path) -> None:
    # Stage the SQLite backup on local disk first so SQLite never opens a write lock on an SMB/NFS share,
    # then atomically swap the completed single-file snapshot into Backups/.
    local_tmp = _staging_tmp(dest.name)
    dest_tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    local_tmp.unlink(missing_ok=True)
    dest_tmp.unlink(missing_ok=True)
    try:
        src = db.connect(live_path)
        try:
            dst = sqlite3.connect(local_tmp)
            try:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode = DELETE")  # single self-contained file in storage
                ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
                if ok != "ok":
                    raise RuntimeError(f"Snapshot integrity check failed: {ok}")
            finally:
                dst.close()
        finally:
            src.close()
        shutil.copyfile(local_tmp, dest_tmp)
        _replace_with_retry(dest_tmp, dest)
    finally:
        local_tmp.unlink(missing_ok=True)
        dest_tmp.unlink(missing_ok=True)


def prune(folder: Path, retention_days: int, today: date | None = None) -> list[str]:
    today = today or config.today_local()
    cutoff = today - timedelta(days=retention_days - 1)
    removed = []
    for f in folder.glob("tracker_*.db"):
        m = DATED_RE.match(f.name)
        if m and date.fromisoformat(m.group(1)) < cutoff:
            try:
                f.unlink()
                removed.append(f.name)
            except OSError as exc:
                log.warning("Could not prune %s: %s", f, exc)
    return removed


def validate_snapshot(path: Path) -> None:
    uri = "file:" + path.resolve().as_posix() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise ValueError(f"Snapshot failed integrity check: {ok}")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        missing = REQUIRED_TABLES - tables
        if missing:
            raise ValueError("Not a Scylla database (missing " + ", ".join(sorted(missing)) + ")")
    finally:
        conn.close()


class BackupEngine:
    def __init__(self, exporter=None):
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._write_seq = 0
        self._backed_seq = 0
        self._last_write = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.exporter = exporter

    # -- dirty tracking -------------------------------------------------------
    def mark_dirty(self) -> None:
        with self._state_lock:
            self._write_seq += 1
            self._last_write = time.monotonic()

    @property
    def dirty(self) -> bool:
        return self._write_seq != self._backed_seq

    # -- background loop ------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="backup-debounce", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(2.0):
            try:
                debounce = int(config.load_settings()["backup_debounce_s"])
                if self.dirty and time.monotonic() - self._last_write >= debounce:
                    self.run("auto")
            except Exception:  # keep the loop alive; status already records the error
                log.exception("Auto backup failed")

    def shutdown(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        if self.dirty:
            try:
                self.run("shutdown")
            except Exception:
                log.exception("Shutdown backup failed")

    # -- backup ---------------------------------------------------------------
    def run(self, reason: str = "manual") -> dict:
        with self._lock:
            seq = self._write_seq
            settings = config.load_settings()
            folder = Path(settings["cloud_root"]) / "Backups"
            started = config.now_local()
            try:
                folder.mkdir(parents=True, exist_ok=True)
                live = db.active_path()
                _snapshot(live, folder / LATEST)
                _snapshot(live, folder / f"tracker_{started:%Y-%m-%d}.db")
                removed = prune(folder, int(settings["backup_retention_days"]), started.date())
            except Exception as exc:
                config.update_state(last_error=str(exc), last_error_at=started.isoformat(timespec="seconds"))
                log.exception("Backup failed")
                raise
            with self._state_lock:
                self._backed_seq = max(self._backed_seq, seq)
            export_error = None
            if self.exporter:
                try:
                    self.exporter()
                except Exception as exc:
                    export_error = str(exc)
                    log.warning("Excel snapshot export failed: %s", exc)
            config.update_state(
                last_success_at=started.isoformat(timespec="seconds"),
                last_reason=reason,
                last_error=None,
                last_export_error=export_error,
            )
            log.info("Backup (%s) complete; pruned %s", reason, removed)
            return self.status()

    def status(self) -> dict:
        settings = config.load_settings()
        state = config.load_state()
        debounce = int(settings["backup_debounce_s"])
        due_in = None
        if self.dirty:
            due_in = max(0, round(debounce - (time.monotonic() - self._last_write)))
        last_ok = state.get("last_success_at")
        last_err_at = state.get("last_error_at")
        failing = bool(state.get("last_error")) and (not last_ok or (last_err_at or "") > last_ok)
        cloud_root = Path(settings["cloud_root"])
        return {
            "last_success_at": last_ok,
            "last_reason": state.get("last_reason"),
            "last_error": state.get("last_error") if failing else None,
            "last_export_error": state.get("last_export_error"),
            "last_export_at": state.get("last_export_at"),
            "dirty": self.dirty,
            "auto_due_in_s": due_in,
            "cloud_root": str(cloud_root),
            "cloud_in_onedrive": config.is_inside_onedrive(cloud_root),
            "server_mode": config.is_server_mode(),
        }

    # -- restore --------------------------------------------------------------
    def list_snapshots(self) -> list[dict]:
        folder = backups_dir()
        if not folder.exists():
            return []
        out = []
        for f in folder.glob("tracker_*.db"):
            if f.name != LATEST and not DATED_RE.match(f.name):
                continue
            st = f.stat()
            out.append({
                "name": f.name,
                "size": st.st_size,
                "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                "kind": "latest" if f.name == LATEST else "daily",
            })
        latest = [x for x in out if x["kind"] == "latest"]
        daily = sorted((x for x in out if x["kind"] == "daily"), key=lambda x: x["name"], reverse=True)
        return latest + daily

    def restore(self, name: str) -> dict:
        names = {s["name"] for s in self.list_snapshots()}
        if name not in names:
            raise ValueError(f"Unknown snapshot: {name}")
        snapshot = backups_dir() / name
        local_copy = _staging_tmp(f"restore_{name}")
        local_copy.unlink(missing_ok=True)
        try:
            shutil.copyfile(snapshot, local_copy)
            validate_snapshot(local_copy)
            with self._lock:
                safety_dir = backups_dir() / "PreRestore"
                safety_dir.mkdir(parents=True, exist_ok=True)
                safety = safety_dir / f"tracker_pre_restore_{config.now_local():%Y%m%d_%H%M%S}.db"
                _snapshot(db.active_path(), safety)

                uri = "file:" + local_copy.resolve().as_posix() + "?mode=ro"
                src = sqlite3.connect(uri, uri=True)
                dst = db.connect()
                try:
                    src.backup(dst)
                    dst.execute("PRAGMA journal_mode = WAL")
                    # A snapshot taken by an older version is brought up to the current schema straight away
                    # (the pre-restore copy above already covers the way back).
                    db.init_db(dst, safety_copy=False)
                finally:
                    src.close()
                    dst.close()
        finally:
            local_copy.unlink(missing_ok=True)
        self.mark_dirty()
        return {"restored": name, "safety_backup": str(safety)}
