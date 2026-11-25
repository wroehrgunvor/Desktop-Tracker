"""Desktop launcher: serves the tracker on 127.0.0.1 and opens a chromeless Edge --app window.

Closing the window stops the server, which triggers a final cloud backup.
When sharing is switched on in Settings, the server also listens on the company network on a fixed
port and keeps running after the window is closed, until "Quit tracker" is used.
Run with --console (via run_tracker.bat --console) to see logs in a terminal.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402

EDGE_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
]
HEARTBEAT_GRACE_S = 45
HANDOFF_THRESHOLD_S = 8
log = logging.getLogger("tracker.launcher")


def setup_logging(console: bool) -> None:
    logs = config.app_home() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        RotatingFileHandler(logs / "tracker.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    ]
    if console:
        handlers.append(logging.StreamHandler(sys.stderr))
    else:
        # pythonw has no console; anything written to stdout/stderr goes to the log instead of crashing
        stream = open(logs / "stdout.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers, force=True)


def server_file() -> Path:
    return config.app_home() / "server.json"


def existing_server() -> int | None:
    f = server_file()
    if not f.exists():
        return None
    try:
        port = int(json.loads(f.read_text(encoding="utf-8"))["port"])
        # Straight to this PC, never through the company web proxy.
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with direct.open(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as r:
            if r.status == 200:
                return port
    except Exception:
        pass
    return None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_edge() -> Path | None:
    for p in EDGE_CANDIDATES:
        if p.is_file():
            return p
    return None


def launch_window(url: str) -> subprocess.Popen | None:
    edge = find_edge()
    if not edge:
        log.warning("Microsoft Edge not found; opening default browser")
        webbrowser.open(url)
        return None
    profile = config.app_home() / "EdgeProfile"
    args = [
        str(edge), f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
        "--no-default-browser-check", "--disable-features=Translate", "--window-size=1680,1000",
    ]
    return subprocess.Popen(args, close_fds=True)


def main() -> int:
    console = "--console" in sys.argv
    setup_logging(console)

    port = existing_server()
    if port:
        log.info("Tracker already running on port %s; opening another window", port)
        launch_window(f"http://127.0.0.1:{port}/")
        return 0

    import uvicorn
    from app import sharing
    from app.api import app

    # Sharing with a second PC (Settings): listen on the company network on a fixed port, and keep
    # running after the window is closed. Otherwise only this PC can reach it, on a port picked now.
    settings = config.load_settings()
    hosting = bool(settings["host_enabled"] and settings["host_passcode_hash"])
    share_error = None
    if hosting and not sharing.port_is_free(int(settings["host_port"])):
        share_error = f"Port {settings['host_port']} is already in use on this PC, so sharing did not start."
        log.error(share_error)
        hosting = False
    port = int(settings["host_port"]) if hosting else free_port()
    app.state.hosting = hosting
    app.state.port = port
    app.state.share_error = share_error
    app.state.stop_requested = False
    app.state.live_windows = {}

    server_file().parent.mkdir(parents=True, exist_ok=True)
    server_file().write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0" if hosting else "127.0.0.1", port=port,
                                           log_level="warning", log_config=None, access_log=False,
                                           proxy_headers=False))
    thread = threading.Thread(target=server.run, name="uvicorn", daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            log.error("Server failed to start")
            server_file().unlink(missing_ok=True)
            return 1
        time.sleep(0.02)
    url = f"http://127.0.0.1:{port}/"
    log.info("Tracker serving %s (db %s)%s", url, settings["db_path"],
             f"; shared with other PCs at {sharing.addresses(port)['by_name']}" if hosting else "")

    def stopping() -> bool:
        return bool(app.state.stop_requested)

    def active_popout_windows() -> bool:
        now = time.monotonic()
        wins = getattr(app.state, "live_windows", None)
        if not isinstance(wins, dict):
            return False
        for k in [
            cid for cid, entry in wins.items()
            if now - (entry["ts"] if isinstance(entry, dict) else float(entry)) > HEARTBEAT_GRACE_S
        ]:
            wins.pop(k, None)
        return any(isinstance(v, dict) and v.get("popout") for v in wins.values())

    try:
        proc = launch_window(url)
        opened = time.monotonic()
        while proc is not None and proc.poll() is None and not stopping():
            time.sleep(0.5)
        if not stopping() and (proc is None or time.monotonic() - opened < HANDOFF_THRESHOLD_S):
            # Edge handed the window to an already-running instance: track the page heartbeat instead.
            log.info("Watching window heartbeat")
            app.state.last_heartbeat = time.monotonic()
            while time.monotonic() - app.state.last_heartbeat < HEARTBEAT_GRACE_S and not stopping():
                time.sleep(3)
        elif not stopping() and active_popout_windows():
            log.info("Detached Charybdis pop-out window still open; watching window heartbeats")
            while active_popout_windows() and not stopping():
                time.sleep(1.5)
        if hosting and not stopping():
            # The other PC may still be working: stay up until "Quit tracker" (Settings) or Windows shuts down.
            log.info("Window closed; still sharing on port %s", port)
            while not stopping():
                time.sleep(1)
        log.info("Quit requested; shutting down" if stopping() else "Window closed; shutting down")
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        thread.join(timeout=60)
        try:
            server_file().unlink(missing_ok=True)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
