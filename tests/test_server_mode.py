"""Headless server mode (FOT_SERVER_MODE=1): reverse-proxy loopback safety, team vs. admin passcodes,
locked server filesystem paths, HTTPS proxy headers, desktop-only guards, and CLI bootstrap.
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import run_server  # noqa: E402
from app import db  # noqa: E402

ENV_KEYS = (
    "FOT_SERVER_MODE",
    "FOT_HOME",
    "FOT_CLOUD_ROOT",
    "FOT_STORAGE_ROOT",
    "FOT_DB_PATH",
    "FOT_TODAY",
    "FOT_TIMEZONE",
    "FOT_PASSCODE",
    "FOT_ADMIN_PASSCODE",
    "FOT_ADMINS",
    "FOT_RESET_PASSCODE",
    "FOT_NO_AUTO_BACKUP",
)

TEAM_PASS = "centalion-ops"
ADMIN_PASS = "centalion-admin"
LOOPBACK_PROXY = ("127.0.0.1", 51001)
LAN_CLIENT = ("10.105.20.44", 51002)


class ServerModeTest(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app.api import app, feed, sign_in_guard

        self.tmp = Path(tempfile.mkdtemp(prefix="fot_srv_"))
        self.saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        self.saved_db = db._active_path
        self.app = app
        self.feed = feed
        self.sign_in_guard = sign_in_guard
        self.saved_state = {k: getattr(app.state, k, None) for k in ("hosting", "port", "stop_requested")}
        sign_in_guard._failures.clear()
        feed._seen.clear()

        for k in ENV_KEYS:
            os.environ.pop(k, None)
        os.environ.update({
            "FOT_SERVER_MODE": "1",
            "FOT_HOME": str(self.tmp / "home"),
            "FOT_STORAGE_ROOT": str(self.tmp / "storage"),
            "FOT_DB_PATH": str(self.tmp / "db" / "tracker.db"),
            "FOT_TODAY": "2026-11-16",
            "FOT_TIMEZONE": "America/Chicago",
            "FOT_NO_AUTO_BACKUP": "1",
        })
        db.set_active_path(os.environ["FOT_DB_PATH"])
        self.TestClient = TestClient

    def tearDown(self):
        self.sign_in_guard._failures.clear()
        self.feed._seen.clear()
        for k, v in self.saved_state.items():
            setattr(self.app.state, k, v)
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        db._active_path = self.saved_db
        shutil.rmtree(self.tmp, ignore_errors=True)

    def client(self, address=LOOPBACK_PROXY, window="win-1", base_url="http://testserver"):
        return self.TestClient(self.app, base_url=base_url, client=address, headers={"X-FOT-Client": window})

    def test_1_loopback_reverse_proxy_never_bypasses_auth_and_health_probe_works(self):
        os.environ["FOT_PASSCODE"] = TEAM_PASS
        os.environ["FOT_ADMIN_PASSCODE"] = ADMIN_PASS

        # Even when Nginx/IIS forwards from 127.0.0.1 over internal HTTP while terminating external HTTPS,
        # nobody is auto-trusted as desktop host.
        with self.client(LOOPBACK_PROXY, "op-win") as op, self.client(LAN_CLIENT, "admin-win") as adm:
            # Unauthenticated health probe works for Docker / load balancers without leaking DB paths.
            h = op.get("/api/health")
            self.assertEqual((h.status_code, h.json()), (200, {"ok": True}))
            self.assertEqual(op.get("/static/manifest.webmanifest").status_code, 200)

            s = op.get("/api/session").json()
            self.assertEqual(
                (s["server_mode"], s["is_host"], s["is_admin"], s["signed_in"], s["admin_passcode_set"]),
                (True, False, False, False, True),
            )
            for protected in ("/api/board", "/api/meta", "/api/changes", "/api/settings"):
                r = op.get(protected)
                self.assertEqual((r.status_code, r.json().get("sign_in")), (401, True), protected)

            # Verify X-Forwarded-Proto: https sets the Secure cookie attribute behind a TLS-terminating proxy.
            with self.client(LOOPBACK_PROXY, "https-win", base_url="https://scylla.centalion.internal") as tls_client:
                r_tls = tls_client.post(
                    "/api/session",
                    json={"name": "Sarah", "passcode": TEAM_PASS},
                    headers={"Host": "127.0.0.1:8765", "X-Forwarded-Proto": "https",
                             "X-Forwarded-Host": "scylla.centalion.internal",
                             "Origin": "https://scylla.centalion.internal"},
                )
                self.assertEqual(r_tls.status_code, 200, r_tls.text)
                self.assertIn("secure", r_tls.headers["set-cookie"].lower())
                self.assertEqual(tls_client.get("/api/board").status_code, 200)

            # Team operator signs in -> non-admin role.
            r_login = op.post(
                "/api/session",
                json={"name": "Mark", "passcode": TEAM_PASS},
                headers={"X-Forwarded-Host": "scylla.centalion.internal",
                         "Origin": "http://scylla.centalion.internal"},
            )
            self.assertEqual(r_login.status_code, 200, r_login.text)
            self.assertEqual((r_login.json()["signed_in"], r_login.json()["is_admin"]), (True, False))

            # Operator can work on the schedule using forwarded Host header, while cross-origin is still blocked.
            r_mv = op.post(
                "/api/movements",
                json={"move_date": "2026-11-20", "movement_type": "BARGE", "transport": "KIRBY 28100"},
                headers={"X-Forwarded-Host": "scylla.centalion.internal", "Origin": "http://scylla.centalion.internal"},
            )
            self.assertEqual(r_mv.status_code, 200, r_mv.text)
            self.assertEqual(r_mv.json()["updated_by"], "Mark")

            r_evil = op.post(
                "/api/movements",
                json={"move_date": "2026-11-20", "movement_type": "BARGE"},
                headers={"X-Forwarded-Host": "scylla.centalion.internal", "Origin": "https://evil.example"},
            )
            self.assertEqual(r_evil.status_code, 403)

            # Team operator is blocked from admin routes (settings, tanks, lists, restore) and desktop OS routes.
            for method, path in (
                ("get", "/api/settings"),
                ("put", "/api/settings"),
                ("put", "/api/tanks/30-1"),
                ("post", "/api/lists/locations"),
                ("get", "/api/backup/snapshots"),
                ("post", "/api/backup/restore"),
                ("post", "/api/host/stop"),
                ("post", "/api/export/open"),
            ):
                resp = getattr(op, method)(path, **({} if method == "get" else {"json": {}}))
                self.assertEqual(resp.status_code, 403, f"{method} {path}: {resp.text}")

            # Team operator CAN trigger a backup snapshot and check backup status (no false OneDrive local warning).
            b_now = op.post("/api/backup/now")
            self.assertEqual(b_now.status_code, 200, b_now.text)
            self.assertTrue(b_now.json()["server_mode"])
            self.assertTrue((self.tmp / "storage" / "Backups" / "tracker_latest.db").is_file())

            # Admin signs in with ADMIN_PASS -> unlocks Settings, Tanks, Lists, and Backup Restore.
            r_adm = adm.post("/api/session", json={"name": "Will", "passcode": ADMIN_PASS})
            self.assertEqual(r_adm.status_code, 200, r_adm.text)
            self.assertEqual((r_adm.json()["signed_in"], r_adm.json()["is_admin"], r_adm.json()["is_host"]),
                             (True, True, False))

            # ChangeFeed carries app version and live presence across server sessions.
            feed_poll = adm.get("/api/changes").json()
            self.assertTrue(len(feed_poll["version"]) >= 8)

            # Admin can update tanks, lists, and settings, while server disk paths cannot be overwritten from web UI.
            self.assertEqual(adm.put("/api/tanks/30-1", json={"min_circ": 5800}).status_code, 200)
            self.assertEqual(adm.post("/api/lists/locations", json={"value": "GALVESTON"}).status_code, 200)

            orig_db = adm.get("/api/settings").json()["db_path"]
            orig_cloud = adm.get("/api/settings").json()["cloud_root"]
            r_set = adm.put("/api/settings", json={
                "db_path": "/tmp/hacked.db",
                "cloud_root": "/tmp/hacked_cloud",
                "host_port": 9999,
                "backup_debounce_s": 120,
            })
            self.assertEqual(r_set.status_code, 200, r_set.text)
            self.assertEqual(r_set.json()["db_path"], orig_db)
            self.assertEqual(r_set.json()["cloud_root"], orig_cloud)
            self.assertEqual(r_set.json()["backup_debounce_s"], 120)

            # Even Admin cannot invoke desktop OS helpers (/host/stop, /export/open, /open, /reveal, /copy) on server.
            up = adm.post(
                "/api/documents/upload",
                files=[("files", ("COA_30-1.pdf", b"%PDF-1.4 server test", "application/pdf"))],
            ).json()["results"][0]
            doc_id = up["document_id"]
            self.assertEqual(adm.get(f"/api/documents/{doc_id}/file").status_code, 200)
            for desk_path in (
                "/api/host/stop",
                "/api/export/open",
                f"/api/documents/{doc_id}/open",
                f"/api/documents/{doc_id}/reveal",
                f"/api/documents/{doc_id}/copy",
            ):
                self.assertEqual(adm.post(desk_path, json={}).status_code, 403, desk_path)

            # Admin can list snapshots and restore cleanly on the server.
            snaps = adm.get("/api/backup/snapshots").json()
            self.assertTrue(any(s["name"] == "tracker_latest.db" for s in snaps))
            self.assertEqual(adm.post("/api/backup/restore", json={"name": "tracker_latest.db"}).status_code, 200)

            # Rotating the team passcode from Settings keeps the Admin signed in while signing Mark out.
            self.assertEqual(adm.put("/api/settings", json={"host_passcode": "new-team-pass"}).status_code, 200)
            self.assertEqual(adm.get("/api/board").status_code, 200)
            self.assertEqual(op.get("/api/board").status_code, 401)
            self.assertEqual(op.post("/api/session", json={"name": "Mark", "passcode": "new-team-pass"}).status_code, 200)

            # Operator Mark can elevate to Admin in-place by entering ADMIN_PASS.
            r_elev = op.post("/api/session", json={"passcode": ADMIN_PASS})
            self.assertEqual((r_elev.status_code, r_elev.json()["name"], r_elev.json()["is_admin"]), (200, "Mark", True))

    def test_2_single_passcode_bootstrap_and_cli_flags(self):
        # Unconfigured server fails fast in run_server.main unless configured, and reports setup_required via API.
        self.assertEqual(run_server.main([]), 2)
        with self.client() as c:
            s = c.get("/api/session").json()
            self.assertTrue(s["setup_required"])
            self.assertEqual(c.get("/api/board").status_code, 503)

        # Configure team passcode via CLI flag; without a separate admin passcode, signed-in user can open Settings
        # and later opt into an admin passcode from the UI.
        self.assertEqual(run_server.main(["--set-passcode", TEAM_PASS]), 0)
        with self.client() as will, self.client(LAN_CLIENT, "mark-win") as mark:
            r1 = will.post("/api/session", json={"name": "Will", "passcode": TEAM_PASS})
            r2 = mark.post("/api/session", json={"name": "Mark", "passcode": TEAM_PASS})
            self.assertTrue(r1.json()["is_admin"])
            self.assertTrue(r2.json()["is_admin"])

            # Will sets an admin passcode in Settings -> Will keeps admin, Mark drops to standard operator without losing schedule access!
            r_lock = will.put("/api/settings", json={"admin_passcode": ADMIN_PASS})
            self.assertEqual(r_lock.status_code, 200, r_lock.text)
            self.assertTrue(r_lock.json()["admin_passcode_set"])
            self.assertTrue(will.get("/api/session").json()["is_admin"])
            self.assertEqual(mark.get("/api/board").status_code, 200)
            self.assertFalse(mark.get("/api/session").json()["is_admin"])
            self.assertEqual(mark.get("/api/settings").status_code, 403)


if __name__ == "__main__":
    unittest.main()
