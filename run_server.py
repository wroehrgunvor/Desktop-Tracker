"""Headless server launcher for Scylla (Linux, Docker, or Windows Server).

Runs FastAPI/Uvicorn as a single-worker multi-user web service (`FOT_SERVER_MODE=1`) without
opening a local browser window or relying on desktop OS helpers. Local desktop mode
(`run_tracker.bat` / `run_tracker.pyw`) remains unchanged.

Examples:
    # Seed passcodes via environment variables (recommended for Docker / systemd):
    FOT_PASSCODE="desk-passcode" FOT_ADMIN_PASSCODE="admin-passcode" python run_server.py

    # Or configure passcodes once on the server disk, then start:
    python run_server.py --set-passcode "desk-passcode" --set-admin-passcode "admin-passcode"
    python run_server.py --host 127.0.0.1 --port 8765
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app import config, sharing  # noqa: E402

log = logging.getLogger("tracker.server")


def setup_logging() -> RotatingFileHandler:
    logs = config.app_home() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(logs / "server.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    handlers: list[logging.Handler] = [
        file_handler,
        logging.StreamHandler(sys.stdout),
    ]
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    return file_handler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Scylla in headless multi-user server mode.")
    parser.add_argument(
        "--host",
        default=os.environ.get("FOT_HOST", "0.0.0.0"),
        help="Bind address (default: FOT_HOST or 0.0.0.0; use 127.0.0.1 behind a same-host reverse proxy)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("FOT_PORT", "8765")),
        help="Bind port (default: FOT_PORT or 8765)",
    )
    parser.add_argument(
        "--trusted-proxies",
        default=os.environ.get("FOT_TRUSTED_PROXIES", "127.0.0.1,::1"),
        help="Comma-separated proxy IPs allowed to set X-Forwarded-* headers, or '*' inside container networks",
    )
    parser.add_argument(
        "--set-passcode",
        metavar="PASSCODE",
        help="Set or rotate the team sign-in passcode in settings.json and exit (unless --serve is also given)",
    )
    parser.add_argument(
        "--set-admin-passcode",
        metavar="PASSCODE",
        help="Set or rotate the optional admin passcode in settings.json and exit (unless --serve is also given)",
    )
    parser.add_argument(
        "--clear-admin-passcode",
        action="store_true",
        help="Remove the separate admin passcode in settings.json",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Continue starting the HTTP server after applying --set-passcode / --set-admin-passcode",
    )
    parser.add_argument(
        "--allow-unconfigured",
        action="store_true",
        help="Start the server even if no passcode is configured yet (shows setup instructions in browser)",
    )
    return parser.parse_args(argv)


def apply_cli_passcodes(args: argparse.Namespace) -> bool:
    """Apply any CLI passcode flags. Returns True if CLI changes were made."""
    updates: dict[str, object] = {}
    if args.set_passcode is not None:
        pw = args.set_passcode.strip()
        if len(pw) < sharing.PASSCODE_MIN:
            raise ValueError(f"Team passcode must be at least {sharing.PASSCODE_MIN} characters")
        updates["host_passcode_hash"] = sharing.hash_passcode(pw)
    if args.clear_admin_passcode:
        updates["admin_passcode_hash"] = ""
    elif args.set_admin_passcode is not None:
        apw = args.set_admin_passcode.strip()
        if len(apw) < sharing.PASSCODE_MIN:
            raise ValueError(f"Admin passcode must be at least {sharing.PASSCODE_MIN} characters")
        updates["admin_passcode_hash"] = sharing.hash_passcode(apw)
    if not updates:
        return False
    config.save_settings(updates)
    log.info("Saved passcode settings in %s", config.app_home() / "settings.json")
    return True


def main(argv: list[str] | None = None) -> int:
    os.environ.setdefault("FOT_SERVER_MODE", "1")
    os.environ.setdefault("FOT_TIMEZONE", "America/Chicago")
    args = parse_args(argv)
    file_handler = setup_logging()
    try:
        try:
            changed = apply_cli_passcodes(args)
            if changed and not args.serve:
                return 0
            settings = sharing.bootstrap_server_auth()
        except ValueError as exc:
            log.error("Configuration error: %s", exc)
            return 2

        configured = bool(settings.get("host_passcode_hash") or settings.get("admin_passcode_hash"))
        if not configured and not args.allow_unconfigured:
            log.error(
                "No server passcode is configured yet. Set FOT_PASSCODE (min %s chars) in the environment "
                "or run: python run_server.py --set-passcode \"<your-passcode>\"",
                sharing.PASSCODE_MIN,
            )
            return 2

        import uvicorn
        from app.api import app

        app.state.hosting = True
        app.state.port = args.port

        log.info(
            "Starting Scylla server (version %s) on %s:%s | db=%s | storage=%s | tz=%s",
            sharing.APP_VERSION,
            args.host,
            args.port,
            settings["db_path"],
            settings["cloud_root"],
            os.environ.get("FOT_TIMEZONE", "local"),
        )

        # IMPORTANT: Must run with workers=1 because ChangeFeed, BackupEngine, and SignInGuard
        # coordinate live state in process memory alongside SQLite WAL.
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            workers=1,
            proxy_headers=True,
            forwarded_allow_ips=args.trusted_proxies,
            log_level="info",
            access_log=False,
        )
        return 0
    finally:
        logging.getLogger().removeHandler(file_handler)
        file_handler.close()


if __name__ == "__main__":
    sys.exit(main())
