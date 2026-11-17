"""Sharing the tracker with a second PC: sign-in, host-only controls, who changed what, live feed, conflicts.

The "other PC" is a test client whose requests arrive from a non-loopback address. Everything runs in
a temp folder; the real local DB, settings and OneDrive are never touched.
"""
import logging
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, db, sharing  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
PASSCODE = "barge-3806"
HOST = ("127.0.0.1", 50001)
OTHER_PC = ("10.105.103.21", 50002)
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # this PC, never the company web proxy


class SharingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from app.api import app

        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_share_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"), "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"), "FOT_TODAY": "2026-11-16", "FOT_NO_AUTO_BACKUP": "1",
        })
        db.set_active_path(os.environ["FOT_DB_PATH"])
        cls.app = app
        cls.saved_state = {k: getattr(app.state, k, None) for k in ("hosting", "port", "stop_requested")}
        cls.TestClient = TestClient

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.saved_state.items():
            setattr(cls.app.state, key, value)
        for key, value in cls.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        db._active_path = cls.saved_db
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def client(self, address, window):
        return self.TestClient(self.app, client=address, headers={"X-FOT-Client": window})

    # -- pure helpers ---------------------------------------------------------

    def test_1_passcode_and_cookie(self):
        stored = sharing.hash_passcode(PASSCODE)
        self.assertNotIn(PASSCODE, stored)
        self.assertTrue(sharing.verify_passcode(f" {PASSCODE} ", stored))
        self.assertFalse(sharing.verify_passcode("barge-3807", stored))
        self.assertFalse(sharing.verify_passcode(PASSCODE, "not-a-hash"))

        settings = {"host_secret": "s" * 64, "host_passcode_hash": stored}
        token = sharing.make_token("Mark", settings, now=1_000_000)
        self.assertEqual(sharing.read_token(token, settings, now=1_000_000 + 86400), "Mark")
        self.assertIsNone(sharing.read_token(token, settings, now=1_000_000 + 31 * 86400))  # expired
        self.assertIsNone(sharing.read_token(token[:-1] + ("0" if token[-1] != "0" else "1"), settings, now=1_000_000))
        changed = {**settings, "host_passcode_hash": sharing.hash_passcode("another-passcode")}
        self.assertIsNone(sharing.read_token(token, changed, now=1_000_000))  # new passcode signs everybody out
        self.assertIsNone(sharing.read_token(None, settings))

    def test_2_feed(self):
        feed = sharing.ChangeFeed(keep=3)
        will = sharing.Caller(is_host=True, name="Will", client="w1")
        mark = sharing.Caller(is_host=False, name="Mark", client="m1")
        first = feed.poll(-1, "", will)
        self.assertEqual((first["rev"], first["changes"], first["reset"], first["others"]), (0, [], False, []))
        feed.add(mark, "update", {7, 3})
        got = feed.poll(0, first["boot"], will)
        self.assertEqual([(c["by"], c["client"], c["movements"], c["kind"]) for c in got["changes"]],
                         [("Mark", "m1", [3, 7], "update")])
        feed.poll(1, first["boot"], mark)
        self.assertEqual(feed.poll(1, first["boot"], will)["others"], [{"name": "Mark", "is_host": False}])
        self.assertEqual(feed.poll(1, first["boot"], sharing.Caller(name="Will", client="w2"))["others"],
                         [{"name": "Mark", "is_host": False}])  # Will's own second window is not "someone else"
        for _ in range(5):
            feed.add(mark, "update", {1})
        self.assertTrue(feed.poll(1, first["boot"], will)["reset"])        # too far behind to be told what changed
        self.assertTrue(feed.poll(6, "previous-run", will)["reset"])       # the tracker was restarted

    def test_3_settings_rules(self):
        with self.assertRaises(ValueError):
            config.save_settings({"host_enabled": True, "host_user_name": "Will"})        # no passcode yet
        with self.assertRaises(ValueError):
            config.save_settings({"host_enabled": True, "host_passcode_hash": sharing.hash_passcode(PASSCODE)})
        with self.assertRaises(ValueError):
            config.save_settings({"host_port": 80})

    # -- the whole flow -------------------------------------------------------

    def test_4_two_people(self):
        app = self.app
        app.state.hosting = False
        with self.client(HOST, "will-window") as host, self.client(OTHER_PC, "mark-window") as other:
            # Not shared yet: everything behaves as before and nothing is asked of the host.
            s = host.get("/api/session").json()
            self.assertEqual((s["sharing"], s["is_host"], s["signed_in"]), (False, True, True))
            self.assertEqual(host.get("/openapi.json").status_code, 404)

            r = host.put("/api/settings", json={"host_enabled": True, "host_user_name": "Will", "host_passcode": "abc"})
            self.assertEqual(r.status_code, 400)  # passcode too short
            r = host.put("/api/settings", json={"host_enabled": True, "host_user_name": "Will",
                                                "host_passcode": PASSCODE, "host_port": 8765})
            self.assertEqual(r.status_code, 200, r.text)
            shown = r.json()
            self.assertNotIn("host_passcode_hash", shown)
            self.assertNotIn("host_secret", shown)
            self.assertNotIn(PASSCODE, r.text)
            self.assertTrue(shown["host_passcode_set"])
            self.assertEqual((shown["restart_required"], shown["restart_reasons"]), (True, ["start sharing"]))
            self.assertTrue(shown["host_addresses"]["by_name"].endswith(":8765/"))
            self.assertNotIn(PASSCODE, (Path(os.environ["FOT_HOME"]) / "settings.json").read_text(encoding="utf-8"))

            # The launcher starts the next run on the network.
            app.state.hosting, app.state.port = True, 8765
            self.assertEqual(host.get("/api/settings").json()["restart_required"], False)

            # --- the other PC before signing in: the page loads, the data does not
            self.assertEqual(other.get("/").status_code, 200)
            for path in ("/api/board", "/api/meta", "/api/movements/1", "/api/documents", "/api/changes",
                         "/api/export/download", "/api/health"):
                r = other.get(path)
                self.assertEqual((r.status_code, r.json().get("sign_in")), (401, True), path)
            self.assertEqual(other.post("/api/movements", json={"move_date": "2026-11-20", "movement_type": "BARGE"})
                             .status_code, 401)
            s = other.get("/api/session").json()
            self.assertEqual((s["sharing"], s["is_host"], s["signed_in"], s["host_user"]), (True, False, False, "Will"))

            self.assertEqual(other.post("/api/session", json={"name": "Mark", "passcode": "wrong-one"}).status_code, 401)
            self.assertEqual(other.post("/api/session", json={"name": "", "passcode": PASSCODE}).status_code, 422)
            r = other.post("/api/session", json={"name": "  Mark   Godinich ", "passcode": PASSCODE})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual((r.json()["signed_in"], r.json()["name"]), (True, "Mark Godinich"))
            self.assertIn("httponly", r.headers["set-cookie"].lower())
            self.assertEqual(other.get("/api/session").json()["name"], "Mark Godinich")
            self.assertEqual(other.get("/api/board").status_code, 200)
            self.assertNotIn("db", other.get("/api/health").json())

            # --- host-only controls
            for method, path in (("get", "/api/settings"), ("put", "/api/settings"), ("get", "/api/backup/snapshots"),
                                 ("post", "/api/backup/restore"), ("post", "/api/host/stop"),
                                 ("post", "/api/export/open"), ("post", "/api/documents/1/open"),
                                 ("post", "/api/documents/1/reveal")):
                r = getattr(other, method)(path, **({} if method == "get" else {"json": {}}))
                self.assertEqual(r.status_code, 403, f"{method} {path}: {r.text}")
            self.assertFalse(app.state.stop_requested)

            # A page on another site cannot post through either browser.
            r = host.post("/api/movements", json={"move_date": "2026-11-20", "movement_type": "BARGE"},
                          headers={"Origin": "http://evil.example"})
            self.assertEqual(r.status_code, 403)

            # --- who changed what, and the feed each window polls
            start = host.get("/api/changes").json()
            m = host.post("/api/movements", json={"move_date": "2026-11-20", "movement_type": "BARGE",
                                                  "transport": "TBN"},
                          headers={"Origin": "http://testserver"}).json()
            self.assertEqual(m["updated_by"], "Will")
            seen = other.get(f"/api/changes?since={start['rev']}&boot={start['boot']}").json()
            self.assertEqual([(c["kind"], c["by"], c["client"], c["movements"]) for c in seen["changes"]],
                             [("create", "Will", "will-window", [m["id"]])])
            self.assertEqual(seen["others"], [{"name": "Will", "is_host": True}])

            m2 = other.post(f"/api/movements/{m['id']}/deals", json={"side": "SELL", "counterparty": "Shell",
                                                                     "contract_qty": 20}).json()
            self.assertEqual(m2["updated_by"], "Mark Godinich")
            deal = m2["deals"][0]
            leg = other.post(f"/api/movements/{m['id']}/tank-legs", json={"tank_id": "200-3", "planned_bbl": -20000}
                             ).json()["tank_legs"][0]
            news = host.get(f"/api/changes?since={seen['rev']}&boot={seen['boot']}").json()
            self.assertEqual([(c["by"], c["movements"]) for c in news["changes"]],
                             [("Mark Godinich", [m["id"]]), ("Mark Godinich", [m["id"]])])
            self.assertEqual(news["others"], [{"name": "Mark Godinich", "is_host": False}])
            # Reading does not count as a change.
            other.get("/api/board")
            self.assertEqual(host.get(f"/api/changes?since={news['rev']}&boot={news['boot']}").json()["changes"], [])

            # --- both edit the same field: the second save is stopped and shown both values
            url = f"/api/movements/{m['id']}"
            self.assertEqual(other.put(url, json={"transport": "KIRBY 28750", "_was": {"transport": "TBN"}}).status_code, 200)
            r = host.put(url, json={"transport": "GM 3806", "_was": {"transport": "TBN"}})
            self.assertEqual(r.status_code, 409, r.text)
            conflict = r.json()["conflict"]
            self.assertEqual((conflict["field"], conflict["current"], conflict["yours"], conflict["by"]),
                             ("transport", "KIRBY 28750", "GM 3806", "Mark Godinich"))
            self.assertIn("Mark Godinich changed the transport", r.json()["detail"])
            self.assertEqual(host.get(url).json()["transport"], "KIRBY 28750")  # nothing was overwritten
            # "Use mine": the same save without the check.
            self.assertEqual(host.put(url, json={"transport": "GM 3806"}).json()["transport"], "GM 3806")
            # Not conflicts: a different field, the same value, or a value that only differs by spacing.
            self.assertEqual(other.put(url, json={"linkage": "048922FUO", "_was": {"linkage": None}}).status_code, 200)
            self.assertEqual(other.put(url, json={"transport": "GM 3806", "_was": {"transport": "KIRBY 28750"}}).status_code, 200)
            self.assertEqual(host.put(url, json={"notes": "call terminal", "_was": {"notes": ""}}).status_code, 200)
            self.assertEqual(other.put(url, json={"notes": "done", "_was": {"notes": " call terminal "}}).status_code, 200)

            # Deal and tank legs are guarded the same way.
            self.assertEqual(host.put(f"/api/deals/{deal['id']}", json={"contract_qty": 25, "_was": {"contract_qty": 20}}
                                      ).status_code, 200)
            r = other.put(f"/api/deals/{deal['id']}", json={"contract_qty": 30, "_was": {"contract_qty": 20}})
            self.assertEqual((r.status_code, r.json()["conflict"]["current"], r.json()["conflict"]["by"]), (409, 25.0, "Will"))
            self.assertEqual(other.put(f"/api/tank-legs/{leg['id']}", json={"actual_bbl": -19950.5, "_was": {"actual_bbl": None}}
                                       ).status_code, 200)
            r = host.put(f"/api/tank-legs/{leg['id']}", json={"actual_bbl": -20010, "_was": {"actual_bbl": None}})
            self.assertEqual((r.status_code, r.json()["conflict"]["label"]), (409, "the actual volume"))

            # --- two new movements at the same moment never get the same code
            codes = {c.post("/api/movements", json={"move_date": "2026-11-21", "movement_type": "RAIL"}).json()["move_code"]
                     for c in (host, other, host, other)}
            self.assertEqual(len(codes), 4)

            # --- documents and the Excel snapshot reach the other PC as downloads
            r = other.post("/api/documents/upload", data={"movement_id": str(m["id"])},
                           files=[("files", ("COA 200-3.pdf", b"%PDF-1.4 test", "application/pdf"))])
            doc_id = r.json()["results"][0]["document_id"]
            r = other.get(f"/api/documents/{doc_id}/file")
            self.assertEqual((r.status_code, r.content), (200, b"%PDF-1.4 test"))
            self.assertIn("inline", r.headers["content-disposition"])
            self.assertIn("COA%20200-3.pdf", r.headers["content-disposition"])
            self.assertEqual(other.get("/api/documents/99999/file").status_code, 404)
            r = other.get("/api/export/download")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.content[:2], b"PK")

            # --- deleting, and a restore, reach the other window as such
            mark = other.get("/api/changes").json()
            other.delete(f"/api/movements/{m['id']}")
            kinds = [(c["kind"], c["movements"]) for c in
                     host.get(f"/api/changes?since={mark['rev']}&boot={mark['boot']}").json()["changes"]]
            self.assertEqual(kinds, [("delete", [m["id"]])])

            # --- changing the passcode signs the other PC out; switching sharing off shuts it out
            self.assertEqual(host.put("/api/settings", json={"host_passcode": "new-passcode-1"}).status_code, 200)
            self.assertEqual(other.get("/api/board").status_code, 401)
            self.assertEqual(other.post("/api/session", json={"name": "Mark", "passcode": PASSCODE}).status_code, 401)
            self.assertEqual(other.post("/api/session", json={"name": "Mark", "passcode": "new-passcode-1"}).status_code, 200)
            self.assertEqual(other.get("/api/board").status_code, 200)
            self.assertEqual(other.delete("/api/session").status_code, 200)
            other.cookies.clear()
            self.assertEqual(other.get("/api/board").status_code, 401)
            other.post("/api/session", json={"name": "Mark", "passcode": "new-passcode-1"})

            for _ in range(6):
                other.post("/api/session", json={"name": "Mark", "passcode": "guess"})
            self.assertEqual(other.post("/api/session", json={"name": "Mark", "passcode": "new-passcode-1"}).status_code, 429)

            self.assertEqual(host.put("/api/settings", json={"host_enabled": False}).json()["restart_reasons"], ["stop sharing"])
            self.assertEqual(other.get("/api/board").status_code, 403)
            self.assertEqual(other.get("/api/session").json()["sharing"], False)
            self.assertEqual(host.get("/api/board").status_code, 200)

            # --- quitting is the host's call
            self.assertEqual(host.post("/api/host/stop").json(), {"stopping": True})
            self.assertTrue(app.state.stop_requested)

    def test_6_tanks_are_edited_from_settings_on_the_host(self):
        app = self.app
        app.state.hosting = False
        third_pc = ("10.105.103.22", 50003)  # not the address locked out by the wrong guesses above
        with self.client(HOST, "will-window") as host, self.client(third_pc, "mark-window") as other:
            tank = lambda c, tid: next(t for t in c.get("/api/meta").json()["tanks"] if t["id"] == tid)  # noqa: E731
            strip = lambda tid: next(t for t in host.get("/api/board").json()["tanks"] if t["id"] == tid)  # noqa: E731
            self.assertEqual((tank(host, "30-1")["grade"], tank(host, "30-1")["gross_safe_fill"]), ("LSFO", 28470))

            # Reassign a tank and change its limits; the board follows.
            r = host.put("/api/tanks/30-1", json={"grade": "HSFO", "gross_safe_fill": 29000, "min_circ": 5500,
                                                  "rate_strip": None})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual((r.json()["grade"], r.json()["gross_safe_fill"], r.json()["net_safe_fill"],
                              r.json()["min_circ"], r.json()["rate_strip"]), ("HSFO", 29000, 27800, 5500, None))
            self.assertEqual((strip("30-1")["grade"], strip("30-1")["ullage_bbl"]),
                             ("HSFO", 29000 - strip("30-1")["current_bbl"]))
            # An HSFO purchase with no tank is now offered the regraded tank's family.
            m = host.post("/api/movements", json={"move_date": "2026-11-22", "movement_type": "BARGE"}).json()
            m = host.post(f"/api/movements/{m['id']}/deals", json={"side": "BUY", "grade": "HSFO", "contract_qty": 5,
                                                                   "contract_unit": "KB"}).json()
            hsfo = {t["id"] for t in host.get("/api/meta").json()["tanks"] if t["grade"] == "HSFO"}
            self.assertIn("30-1", hsfo)
            self.assertIn(m["provisional"]["tank_id"], hsfo)

            # Refused: nonsense, and limits that contradict each other. Nothing is half-saved.
            for body in ({"grade": "VLSFO"}, {"gross_safe_fill": "lots"}, {"gross_safe_fill": 0}, {"min_circ": -1},
                         {"net_safe_fill": None}, {"gross_safe_fill": 20000}, {"min_circ": 29000}, {"id": "30-9"},
                         {"grade": "LSFO", "net_safe_fill": 30000}):
                self.assertEqual(host.put("/api/tanks/30-1", json=body).status_code, 422, body)
            self.assertEqual(host.put("/api/tanks/99-9", json={"grade": "LSFO"}).status_code, 404)
            self.assertEqual((tank(host, "30-1")["grade"], tank(host, "30-1")["gross_safe_fill"]), ("HSFO", 29000))

            # While shared: the other PC cannot change tanks, and is told to reload the tank list when the host does.
            host.put("/api/settings", json={"host_enabled": True})
            app.state.hosting = True
            self.assertEqual(other.post("/api/session", json={"name": "Mark", "passcode": "new-passcode-1"}).status_code, 200)
            self.assertEqual(other.put("/api/tanks/30-1", json={"grade": "LSFO"}).status_code, 403)
            mark = other.get("/api/changes").json()
            self.assertEqual(host.put("/api/tanks/30-1", json={"grade": "LSFO", "gross_safe_fill": 28470,
                                                               "min_circ": 6000, "rate_strip": 1500}).status_code, 200)
            self.assertEqual([c["kind"] for c in other.get(f"/api/changes?since={mark['rev']}&boot={mark['boot']}")
                              .json()["changes"]], ["tanks"])
            self.assertEqual(tank(other, "30-1")["grade"], "LSFO")
            host.put("/api/settings", json={"host_enabled": False})
            app.state.hosting = False

    def test_5_schema_upgrade_adds_updated_by(self):
        path = self.tmp / "schema2.db"
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        db.init_db(conn)
        conn.execute("INSERT INTO movements (move_code, move_date, movement_type, location) "
                     "VALUES ('FO-2611-001', '2026-11-05', 'BARGE', 'BOSTCO')")
        conn.commit()
        conn.execute("ALTER TABLE movements DROP COLUMN updated_by")  # as schema 2 left it
        conn.commit()
        self.assertEqual(db.pending_upgrades(conn), ["updated_by"])
        db.init_db(conn)
        self.assertEqual(db.pending_upgrades(conn), [])
        row = conn.execute("SELECT move_code, updated_by FROM movements").fetchone()
        self.assertEqual((row["move_code"], row["updated_by"]), ("FO-2611-001", None))
        self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
        conn.close()
        copies = list((self.tmp / "PreUpgrade").glob(f"schema2_before_schema{db.SCHEMA_VERSION}_*.db"))
        self.assertEqual(len(copies), 1)  # the pre-upgrade copy sits next to the database, on local disk

    def test_5b_schema_upgrade_adds_deal_leg_order(self):
        path = self.tmp / "schema3.db"
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        db.init_db(conn)
        conn.execute("INSERT INTO movements (id, move_code, move_date, movement_type, location) "
                     "VALUES (1, 'FO-2611-001', '2026-11-05', 'BARGE', 'BOSTCO')")
        conn.execute("INSERT INTO deal_legs (movement_id, side, counterparty) VALUES (1, 'SELL', 'Buyer Co'), (1, 'BUY', 'Seller Co')")
        conn.commit()
        conn.execute("ALTER TABLE deal_legs DROP COLUMN sort_order")  # as schema 3 left it
        conn.commit()
        self.assertEqual(db.pending_upgrades(conn), ["deal_order"])
        db.init_db(conn)
        self.assertEqual(db.pending_upgrades(conn), [])
        self.assertEqual([(r["side"], r["counterparty"], r["sort_order"]) for r in conn.execute("SELECT * FROM deal_legs ORDER BY id")],
                         [("SELL", "Buyer Co", None), ("BUY", "Seller Co", None)])
        from app import domain
        self.assertEqual([d["side"] for d in domain.load(conn).deals[1]], ["BUY", "SELL"])  # nothing dragged: buys first
        conn.close()
        self.assertEqual(len(list((self.tmp / "PreUpgrade").glob(f"schema3_before_schema{db.SCHEMA_VERSION}_*.db"))), 1)

    def test_5c_schema_upgrade_puts_metric_tons_back_in_single_tons(self):
        from app import domain
        path = self.tmp / "schema5.db"
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        db.init_db(conn)
        conn.execute("INSERT INTO movements (id, move_code, move_date, movement_type, location) "
                     "VALUES (1, 'FO-2611-001', '2026-11-05', 'BARGE', 'BOSTCO')")
        conn.execute("INSERT INTO deal_legs (movement_id, side, grade, contract_qty, contract_unit, est_bbl_per_unit) VALUES "
                     "(1, 'SELL', 'LSFO', 7, 'MT', 6.65), (1, 'SELL', 'HSFO', 35.5, 'MT', 6.35), "
                     "(1, 'BUY', 'LSFO', 47, 'KB', 1000), (1, 'SELL', 'LSFO', 7000, 'MT', 6.65), (1, 'SELL', NULL, NULL, 'MT', NULL)")
        for older in ("3", "4"):  # before schema 5 metric tons were already one by one: nothing to convert
            db.set_meta(conn, "schema_version", older)
            self.assertEqual(db.pending_upgrades(conn), [])
        db.set_meta(conn, "schema_version", "5")  # as schema 5 left it: metric tons in thousands
        self.assertEqual(db.pending_upgrades(conn), ["mt_single_tons"])
        db.init_db(conn)
        legs = [dict(r) for r in conn.execute("SELECT * FROM deal_legs ORDER BY id")]
        self.assertEqual([(d["contract_qty"], d["est_bbl_per_unit"]) for d in legs],
                         [(7000.0, 6.65), (35500.0, 6.35), (47.0, 1000.0), (7000.0, 6.65), (None, None)])  # a 7,000 typed in tons is left
        self.assertEqual([domain.deal_bbl(d) for d in legs[:4]], [46550.0, 225425.0, 47000.0, 46550.0])
        self.assertEqual((db.pending_upgrades(conn), db.get_meta(conn, "schema_version")), ([], str(db.SCHEMA_VERSION)))
        db.init_db(conn)  # and it never runs twice
        self.assertEqual(conn.execute("SELECT contract_qty FROM deal_legs WHERE id = 1").fetchone()[0], 7000.0)
        conn.close()
        self.assertEqual(len(list((self.tmp / "PreUpgrade").glob(f"schema5_before_schema{db.SCHEMA_VERSION}_*.db"))), 1)


class FakeWindow:
    """Stands in for the Edge app window the launcher opens."""

    def __init__(self):
        self.closed = False

    def poll(self):
        return 0 if self.closed else None


class LauncherTest(unittest.TestCase):
    """run_tracker.pyw: where it listens, and what closing the window does with and without sharing.

    The real server is started, but always on 127.0.0.1 (the address the launcher asked for is recorded
    instead), and no browser window is opened."""

    @classmethod
    def setUpClass(cls):
        from importlib.machinery import SourceFileLoader
        from importlib.util import module_from_spec, spec_from_loader

        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_launch_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"), "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"), "FOT_TODAY": "2026-11-16", "FOT_NO_AUTO_BACKUP": "1",
        })
        loader = SourceFileLoader("run_tracker_under_test", str(ROOT / "run_tracker.pyw"))
        cls.launcher = module_from_spec(spec_from_loader(loader.name, loader))
        loader.exec_module(cls.launcher)
        cls.launcher.HANDOFF_THRESHOLD_S = 0  # a window that closes at once still counts as closed by the user
        cls.saved_logging = (logging.root.handlers[:], logging.root.level)

    @classmethod
    def tearDownClass(cls):
        from app.api import app

        for handler in logging.root.handlers[:]:
            if handler not in cls.saved_logging[0]:
                logging.root.removeHandler(handler)
                handler.close()
        logging.root.setLevel(cls.saved_logging[1])
        app.state.hosting, app.state.port, app.state.stop_requested = False, None, False
        for key, value in cls.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        db._active_path = cls.saved_db
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def start(self):
        """Run the launcher's main() in a thread; returns (thread, window, what uvicorn was asked for)."""
        import uvicorn

        asked = {}
        real_config = uvicorn.Config

        def loopback_only(app, **kwargs):
            asked.update(kwargs)
            return real_config(app, **{**kwargs, "host": "127.0.0.1"})

        window = FakeWindow()
        self.launcher.launch_window = lambda url: window
        patcher = mock.patch.object(uvicorn, "Config", loopback_only)
        patcher.start()
        self.addCleanup(patcher.stop)
        thread = threading.Thread(target=self.launcher.main, daemon=True)
        thread.start()
        deadline = time.monotonic() + 30
        while "port" not in asked or not self.healthy(asked["port"]):
            self.assertTrue(thread.is_alive() and time.monotonic() < deadline, "the launcher did not start serving")
            time.sleep(0.1)
        return thread, window, asked

    @staticmethod
    def healthy(port):
        try:
            with DIRECT.open(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                return r.status == 200
        except OSError:
            return False

    def test_1_not_shared_listens_on_this_pc_only_and_stops_with_the_window(self):
        from app.api import app

        thread, window, asked = self.start()
        self.assertEqual(asked["host"], "127.0.0.1")
        self.assertFalse(asked["proxy_headers"])
        self.assertFalse(app.state.hosting)
        self.assertTrue(self.launcher.server_file().exists())
        window.closed = True
        thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.healthy(asked["port"]))
        self.assertFalse(self.launcher.server_file().exists())

    def test_2_shared_listens_on_the_network_and_outlives_the_window(self):
        from app.api import app

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        config.save_settings({"host_enabled": True, "host_user_name": "Will", "host_port": port,
                              "host_passcode_hash": sharing.hash_passcode(PASSCODE)})
        thread, window, asked = self.start()
        self.assertEqual((asked["host"], asked["port"]), ("0.0.0.0", port))  # reachable from the other PC, fixed port
        self.assertTrue(app.state.hosting)
        self.assertEqual(self.launcher.existing_server(), port)  # the shortcut opens a window on the running tracker
        window.closed = True
        time.sleep(2.5)
        self.assertTrue(thread.is_alive())
        self.assertTrue(self.healthy(port))  # still there for the other PC

        def post(path, body):
            request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body.encode(), method="POST",
                                             headers={"Content-Type": "application/json"})
            with DIRECT.open(request, timeout=5) as r:
                self.assertEqual(r.status, 200)

        post("/api/movements", '{"move_date": "2026-11-20", "movement_type": "BARGE"}')  # an edit not yet backed up
        post("/api/host/stop", "{}")
        thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.healthy(port))
        self.assertTrue((self.tmp / "cloud" / "Backups" / "tracker_latest.db").exists())  # backed up on the way out

    def test_3_port_taken_falls_back_to_this_pc_only(self):
        from app.api import app

        with socket.socket() as busy:
            busy.bind(("0.0.0.0", 0))
            busy.listen()
            config.save_settings({"host_enabled": True, "host_user_name": "Will", "host_port": busy.getsockname()[1],
                                  "host_passcode_hash": sharing.hash_passcode(PASSCODE)})
            thread, window, asked = self.start()
            self.assertEqual(asked["host"], "127.0.0.1")
            self.assertNotEqual(asked["port"], busy.getsockname()[1])
            self.assertFalse(app.state.hosting)
            self.assertIn("already in use", app.state.share_error)
            window.closed = True
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
