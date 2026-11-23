"""Smoke tests: Excel balance reconciliation, atomic backup/restore, API guardrails, vault, export.

Run:  .venv\\Scripts\\python.exe -m unittest discover -s tests -v
Everything runs in a temp folder; the real local DB and OneDrive are never touched.
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="fot_test_"))
os.environ["FOT_HOME"] = str(TMP / "home")
os.environ["FOT_CLOUD_ROOT"] = str(TMP / "cloud")
os.environ["FOT_DB_PATH"] = str(TMP / "home" / "tracker.db")
os.environ["FOT_TODAY"] = "2026-11-16"
os.environ["FOT_NO_AUTO_BACKUP"] = "1"

import importer  # noqa: E402
from app import backup, config, db, domain, export_xlsx  # noqa: E402

SOURCE = Path(importer.DEFAULT_SOURCE)


@unittest.skipUnless(SOURCE.exists(), f"sample workbook not found at {SOURCE}")
class TrackerSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_path = Path(os.environ["FOT_DB_PATH"])
        db.set_active_path(cls.db_path)
        cls.sheet = importer.read_workbook(SOURCE)
        conn = db.connect()
        db.init_db(conn)
        importer.write_to_db(conn, cls.sheet, SOURCE)
        conn.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(TMP, ignore_errors=True)

    def test_1_daily_balances_match_excel(self):
        with db.session() as conn:
            problems = importer.verify(conn, self.sheet)
        self.assertEqual(problems, [], "\n".join(problems[:20]))
        self.assertGreater(len(self.sheet.excel_eod), 90)
        self.assertEqual(len(self.sheet.gauges), 18)  # Aug, Sep, Oct month-end x 6 tanks

    def test_1b_cell_conventions(self):
        with db.session() as conn:
            planned_only = conn.execute(
                "SELECT COUNT(*) FROM tank_legs WHERE actual_bbl IS NULL AND planned_bbl IS NOT NULL").fetchone()[0]
            actualized = conn.execute("SELECT COUNT(*) FROM movements WHERE stage = 'Actualized'").fetchone()[0]
            sep_gauge = conn.execute(
                "SELECT gauged_bbl FROM gauges WHERE gauge_date = '2026-09-30' AND tank_id = '30-1'").fetchone()[0]
            ds = domain.load(conn)
        self.assertGreater(planned_only, 10)
        self.assertGreater(actualized, 50)
        self.assertAlmostEqual(sep_gauge, 26388.12, places=2)
        proj = domain.project(ds, domain.parse_date("2026-10-31"))
        prior = proj.prior_book[(domain.parse_date("2026-09-30"), "30-1")]
        self.assertAlmostEqual(26388.12 - prior, -378.98, places=2)

    def test_2_backup_is_atomic_and_restorable(self):
        engine = backup.BackupEngine(exporter=lambda: export_xlsx.write_snapshot())
        folder = Path(os.environ["FOT_CLOUD_ROOT"]) / "Backups"
        folder.mkdir(parents=True, exist_ok=True)
        stale = folder / "tracker_2020-01-01.db"
        stale.write_bytes(b"old")
        engine.mark_dirty()
        status = engine.run("test")
        self.assertFalse(status["dirty"])
        latest = folder / "tracker_latest.db"
        dated = list(folder.glob("tracker_20??-??-??.db"))
        self.assertTrue(latest.exists())
        self.assertEqual(len(dated), 1, "stale daily backup should be pruned")
        self.assertFalse(stale.exists())
        self.assertFalse(list(folder.glob("*.tmp")), "no temp files left behind")
        backup.validate_snapshot(latest)
        snap = sqlite3.connect(latest)
        self.assertEqual(snap.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        n_snap = snap.execute("SELECT COUNT(*) FROM movements").fetchone()[0]
        snap.close()
        self.assertTrue((Path(os.environ["FOT_CLOUD_ROOT"]) / export_xlsx.EXPORT_NAME).exists())

        with db.session() as conn:
            with conn:
                conn.execute("DELETE FROM movements WHERE id IN (SELECT id FROM movements LIMIT 5)")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM movements").fetchone()[0], n_snap - 5)
        result = engine.restore("tracker_latest.db")
        self.assertTrue(Path(result["safety_backup"]).exists())
        with db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM movements").fetchone()[0], n_snap)
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with self.assertRaises(ValueError):
            engine.restore("..\\..\\evil.db")

    def test_3_api_guardrails_vault_export(self):
        from fastapi.testclient import TestClient
        from app.api import app

        with TestClient(app) as c:
            board = c.get("/api/board").json()
            self.assertEqual([t["id"] for t in board["tanks"]], ["30-1", "30-2", "100-14", "100-16", "200-3", "200-7"])
            t2007 = next(t for t in board["tanks"] if t["id"] == "200-7")
            # Limits are measured against GROSS safe fill: after the imported PMI 185kb the tank is above
            # its net safe fill (186,500) but still inside gross (192,116), so it is not a breach.
            self.assertGreater(t2007["current_bbl"], t2007["net_safe_fill"])
            self.assertLess(t2007["current_bbl"], t2007["gross_safe_fill"])
            self.assertIsNone(t2007["worst_breach"])
            self.assertAlmostEqual(t2007["ullage_bbl"], t2007["gross_safe_fill"] - t2007["current_bbl"])
            # Board day rows carry the end-of-day balance per tank (the Excel T:Y running balance)
            eod_today = board["eod"]["2026-11-16"]
            self.assertAlmostEqual(eod_today["200-7"]["bbl"], t2007["current_bbl"])
            self.assertIsNone(eod_today["200-7"]["state"])
            self.assertIsNone(eod_today["30-1"]["state"])
            self.assertTrue(all(m["move_date"] in board["eod"] for m in board["movements"]))

            # Booked BOSTCO sale with no tank legs -> Unallocated guardrail + 1-click provisional leg
            m = c.post("/api/movements", json={"move_date": "2026-11-25", "movement_type": "BARGE",
                                                 "location": "BOSTCO", "description": "Test sale 7kt LSFO"}).json()
            m = c.post(f"/api/movements/{m['id']}/deals", json={
                "side": "SELL", "trade_number": "ZS261199999.004", "counterparty": "Test",
                "grade": "LSFO", "incoterm": "FOB", "contract_qty": 7000, "contract_unit": "MT",
                "is_platts_window": True}).json()
            self.assertEqual(m["deals"][0]["est_bbl_per_unit"], 6.7482)  # the API table at 20 API
            self.assertAlmostEqual(m["deals"][0]["bbl_equiv"], 47237.4)
            self.assertEqual(m["deals"][0]["term_stem"], "ZS261199999")
            self.assertEqual(m["deals"][0]["term_lifting_no"], 4)
            codes = {w["code"] for w in m["warnings"]}
            self.assertIn("unallocated", codes)
            fob = m["reminders"][0]
            self.assertEqual(fob["incoterm"], "FOB")
            self.assertEqual(fob["items"][0]["due"], "2026-11-22")  # 72h pre-laycan for Platts
            m = c.post(f"/api/movements/{m['id']}/provisional-leg", json={}).json()
            self.assertEqual(m["stage"], "Planned")
            self.assertAlmostEqual(m["tank_legs"][0]["planned_bbl"], -47237.4)
            self.assertNotIn("unallocated", {w["code"] for w in m["warnings"]})

            # A movement with both a buy and a sell needs no tank, and the buy is listed above the sell
            # even though the sell was entered first. The two sides are flagged while they are more than 5% apart.
            b2b = c.post("/api/movements", json={"move_date": "2026-11-27", "movement_type": "BARGE",
                                                   "location": "BOSTCO", "description": "Back to back"}).json()
            b2b = c.post(f"/api/movements/{b2b['id']}/deals", json={
                "side": "SELL", "counterparty": "Buyer Co", "contract_qty": 7000, "contract_unit": "MT"}).json()
            self.assertEqual({w["code"] for w in b2b["warnings"]}, {"unallocated"})  # a sell alone still needs a tank
            b2b = c.post(f"/api/movements/{b2b['id']}/deals", json={
                "side": "BUY", "counterparty": "Seller Co", "contract_qty": 40, "contract_unit": "KB"}).json()
            self.assertEqual([d["side"] for d in b2b["deals"]], ["BUY", "SELL"])
            off = [w for w in b2b["warnings"] if w["code"] == "unbalanced"]
            self.assertEqual({w["code"] for w in b2b["warnings"]}, {"unbalanced"})  # 40,000 bought, 47,237 sold
            self.assertEqual((off[0]["gap_bbl"], off[0]["detail"]),
                             (7237, "In 40,000 bbl (bought 40,000), out 47,237 bbl (sold 47,237): 7,237 bbl apart (15%)"))
            buy_leg = next(d for d in b2b["deals"] if d["side"] == "BUY")
            b2b = c.put(f"/api/deals/{buy_leg['id']}", json={"contract_qty": 47}).json()
            self.assertEqual(b2b["warnings"], [])  # 47 kb against 7,000 mt: 237 bbl apart
            # a tank on the same side as the buy puts it out again; taking the same barrels out of another tank does not
            b2b = c.post(f"/api/movements/{b2b['id']}/tank-legs", json={"tank_id": "30-1", "planned_bbl": -3000}).json()
            self.assertEqual([w["gap_bbl"] for w in b2b["warnings"] if w["code"] == "unbalanced"], [2763])
            b2b = c.post(f"/api/movements/{b2b['id']}/tank-legs", json={"tank_id": "30-2", "planned_bbl": 3000}).json()
            self.assertNotIn("unbalanced", {w["code"] for w in b2b["warnings"]})
            for leg in b2b["tank_legs"]:
                c.delete(f"/api/tank-legs/{leg['id']}")
            b2b = c.get(f"/api/movements/{b2b['id']}").json()
            planned = next(s for s in b2b["checklist"] if s["stage"] == "Planned")
            self.assertTrue(all(item["ok"] for item in planned["items"]))
            on_board = next(x for x in c.get("/api/board").json()["movements"] if x["id"] == b2b["id"])
            self.assertEqual([d["side"] for d in on_board["deals"]], ["BUY", "SELL"])

            # The legs can be dragged into an order of the user's own, which is then kept.
            order_url = f"/api/movements/{b2b['id']}/deals/order"
            legs = lambda mv: [(d["side"], d["counterparty"]) for d in mv["deals"]]  # noqa: E731
            buy, sell = (d["id"] for d in b2b["deals"])
            b2b = c.post(order_url, json={"order": [sell, buy]}).json()
            self.assertEqual(legs(b2b), [("SELL", "Buyer Co"), ("BUY", "Seller Co")])
            on_board = next(x for x in c.get("/api/board").json()["movements"] if x["id"] == b2b["id"])
            self.assertEqual([d["side"] for d in on_board["deals"]], ["SELL", "BUY"])
            # a leg added afterwards goes to the end; a duplicate of the movement keeps the order
            b2b = c.post(f"/api/movements/{b2b['id']}/deals", json={"side": "BUY", "counterparty": "Late Co"}).json()
            self.assertEqual(legs(b2b), [("SELL", "Buyer Co"), ("BUY", "Seller Co"), ("BUY", "Late Co")])
            twin = c.post(f"/api/movements/{b2b['id']}/duplicate").json()
            self.assertEqual(legs(twin), legs(b2b))
            self.assertEqual(c.delete(f"/api/movements/{twin['id']}").status_code, 200)
            # dragging them back to buys-then-sells returns the movement to automatic: a new buy joins the buys
            late = b2b["deals"][2]["id"]
            b2b = c.post(order_url, json={"order": [buy, late, sell]}).json()
            b2b = c.post(f"/api/movements/{b2b['id']}/deals", json={"side": "BUY", "counterparty": "Later Co"}).json()
            self.assertEqual(legs(b2b), [("BUY", "Seller Co"), ("BUY", "Late Co"), ("BUY", "Later Co"), ("SELL", "Buyer Co")])
            # an order that does not name exactly this movement's legs is refused and changes nothing
            for bad in ([buy, sell], [buy, buy, late, sell], [buy, late, sell, 999999], "x"):
                self.assertIn(c.post(order_url, json={"order": bad}).status_code, (409, 422), bad)
            self.assertEqual(c.post("/api/movements/999999/deals/order", json={"order": []}).status_code, 404)
            self.assertEqual(len(c.get(f"/api/movements/{b2b['id']}").json()["deals"]), 4)
            self.assertEqual(c.delete(f"/api/movements/{b2b['id']}").status_code, 200)

            # Over-allocation -> the sides no longer balance; overfill -> Tank Limit Breach
            leg_tank = m["tank_legs"][0]["tank_id"]
            c.post(f"/api/movements/{m['id']}/tank-legs", json={"tank_id": leg_tank, "planned_bbl": -20000})
            m = c.get(f"/api/movements/{m['id']}").json()
            self.assertIn("unbalanced", {w["code"] for w in m["warnings"]})
            # once Actualized it is no longer flagged: delivered barrels rarely match the nomination
            done = c.put(f"/api/movements/{m['id']}", json={"stage": "Actualized"}).json()
            self.assertNotIn("unbalanced", {w["code"] for w in done["warnings"]})
            m = c.put(f"/api/movements/{m['id']}", json={"stage": m["stage"]}).json()
            self.assertIn("unbalanced", {w["code"] for w in m["warnings"]})

            big = c.post("/api/movements", json={"move_date": "2026-11-26", "movement_type": "VESSEL",
                                                   "location": "BOSTCO"}).json()
            big = c.post(f"/api/movements/{big['id']}/tank-legs", json={"tank_id": "30-2", "planned_bbl": 50000}).json()
            breach = [w for w in big["warnings"] if w["code"] == "tank_limit"]
            self.assertEqual(breach[0]["severity"], "danger")

            # Gauged stage: actual recorded, planned preserved, outturn vs BOL computed
            leg_id = big["tank_legs"][0]["id"]
            big = c.put(f"/api/tank-legs/{leg_id}", json={"bol_bbl": 50000, "actual_bbl": 49800}).json()
            leg = big["tank_legs"][0]
            self.assertEqual(leg["planned_bbl"], 50000)
            self.assertAlmostEqual(leg["outturn_pct"], -0.4)

            # Document vault: SHA-256 dedupe + relative paths + auto-match
            pdf = b"%PDF-1.4 test COQ 048845FUO"
            r = c.post("/api/documents/upload", data={"movement_id": str(m["id"])},
                       files=[("files", ("COQ 200-3.pdf", pdf, "application/pdf"))]).json()
            self.assertEqual(r["results"][0]["status"], "added")
            coq_id = r["results"][0]["document_id"]
            rel = r["results"][0]["rel_path"]
            coq_path = Path(os.environ["FOT_CLOUD_ROOT"]) / rel
            self.assertFalse(Path(rel).is_absolute())
            self.assertTrue(coq_path.exists())
            r = c.post("/api/documents/upload", files=[("files", ("copy.pdf", pdf, "application/pdf"))]).json()
            self.assertEqual(r["results"][0]["status"], "duplicate")

            # Unlinking a report while it is open in a PDF viewer / locked by OneDrive on Windows still succeeds
            # without creating stray duplicate copies in _Unassigned.
            with open(coq_path, "rb"):
                unlinked = c.put(f"/api/documents/{coq_id}", json={"movement_id": None})
                self.assertEqual(unlinked.status_code, 200, unlinked.text)
                self.assertIsNone(unlinked.json()["movement_id"])
            unassigned_files = list((Path(os.environ["FOT_CLOUD_ROOT"]) / "Documents" / "_Unassigned").glob("COQ 200-3*"))
            self.assertLessEqual(len(unassigned_files), 1)
            relinked = c.put(f"/api/documents/{coq_id}", json={"movement_id": m["id"]})
            self.assertEqual(relinked.status_code, 200, relinked.text)
            self.assertEqual(relinked.json()["movement_id"], m["id"])

            eml = (b"Subject: BOL for KME-GUN-FUELOIL-114-PTO\r\nContent-Type: text/plain\r\n\r\n"
                   b"Please find attached, linkage 048845FUO\r\n")
            r = c.post("/api/documents/upload", files=[("files", ("nomination.eml", eml, "message/rfc822"))]).json()
            self.assertEqual(r["results"][0]["status"], "added")
            matches = c.post("/api/documents/auto-match").json()["results"]
            hit = next(x for x in matches if x["filename"] == "nomination.eml")
            self.assertTrue(hit["candidates"])
            target = hit["candidates"][0]
            self.assertIn("linkage: 048845FUO", target["hits"])
            doc = c.put(f"/api/documents/{hit['document_id']}", json={"movement_id": target["movement_id"]}).json()
            self.assertIn("048845FUO", doc["rel_path"])
            self.assertTrue(doc["rel_path"].startswith("Documents/2026-11/"))

            # Projection, gauges, terms, paperwork, export
            proj = c.get("/api/projection?start=2026-11-01&end=2026-11-30").json()
            self.assertEqual(len(proj["days"]), 30)
            book = c.get("/api/gauges/book?on=2026-10-31").json()
            self.assertAlmostEqual(next(t for t in book["tanks"] if t["tank_id"] == "30-1")["book_bbl"], 20504.12, places=2)
            terms = c.get("/api/terms").json()
            self.assertTrue(any(t["term_stem"] == "ZS260619454" for t in terms))
            paperwork = c.get("/api/paperwork").json()
            self.assertTrue(all(p["move_date"] < "2026-11-16" for p in paperwork))
            r = c.post("/api/export")
            self.assertEqual(r.status_code, 200, r.text)
            status = c.get("/api/backup/status").json()
            self.assertTrue(status["dirty"])

            # Validation
            self.assertEqual(c.post("/api/movements", json={"move_date": "2026-11-20", "movement_type": "BLIMP"}).status_code, 422)
            self.assertEqual(c.put("/api/settings", json={"db_path": str(Path(os.environ.get("OneDrive", "C:/OneDrive")) / "x.db")}).status_code, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
