"""Tests for month-end BOSTCO ending gauges & reconciliation paperwork."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class MonthEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fot_me_test_"))
        self.prev_env = {k: os.environ.get(k) for k in ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")}
        os.environ["FOT_HOME"] = str(self.tmp / "home")
        os.environ["FOT_CLOUD_ROOT"] = str(self.tmp / "cloud")
        os.environ["FOT_DB_PATH"] = str(self.tmp / "home" / "tracker.db")
        os.environ["FOT_TODAY"] = "2026-11-16"
        os.environ["FOT_NO_AUTO_BACKUP"] = "1"
        from app import db
        db.set_active_path(self.tmp / "home" / "tracker.db")
        with db.session() as conn:
            db.init_db(conn)

    def tearDown(self):
        for k, v in self.prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_month_last_day(self):
        from datetime import date
        from app import domain

        self.assertEqual(domain.month_last_day("2026-01"), date(2026, 1, 31))
        self.assertEqual(domain.month_last_day("2026-02"), date(2026, 2, 28))
        self.assertEqual(domain.month_last_day("2028-02"), date(2028, 2, 29))
        self.assertEqual(domain.month_last_day("2026-04"), date(2026, 4, 30))
        self.assertEqual(domain.month_last_day("2026-10"), date(2026, 10, 31))
        self.assertEqual(domain.month_last_day("2026-12"), date(2026, 12, 31))
        with self.assertRaises(ValueError):
            domain.month_last_day("2026-13")
        with self.assertRaises(ValueError):
            domain.month_last_day("bad")

    def test_gauges_reconciliation_paperwork_and_export(self):
        from fastapi.testclient import TestClient
        from app import db, export_xlsx
        from app.api import app

        with TestClient(app) as c:
            # Seed an October movement on Oct 15 and Oct 31, plus a November movement on Nov 5
            m1 = c.post("/api/movements", json={
                "move_date": "2026-10-15", "movement_type": "BARGE", "location": "BOSTCO",
                "description": "Oct receipt",
            }).json()
            c.post(f"/api/movements/{m1['id']}/tank-legs", json={
                "tank_id": "30-1", "planned_bbl": 20000, "actual_bbl": 20000,
            })
            c.post(f"/api/movements/{m1['id']}/tank-legs", json={
                "tank_id": "100-14", "planned_bbl": 50000, "actual_bbl": 50000,
            })
            m2 = c.post("/api/movements", json={
                "move_date": "2026-10-31", "movement_type": "BARGE", "location": "BOSTCO",
                "description": "Oct 31 lift",
            }).json()
            c.post(f"/api/movements/{m2['id']}/tank-legs", json={
                "tank_id": "30-1", "planned_bbl": -5000, "actual_bbl": -5000,
            })
            m3 = c.post("/api/movements", json={
                "move_date": "2026-11-05", "movement_type": "BARGE", "location": "BOSTCO",
                "description": "Nov receipt",
            }).json()
            c.post(f"/api/movements/{m3['id']}/tank-legs", json={
                "tank_id": "30-1", "planned_bbl": 4000, "actual_bbl": 4000,
            })

            # Before gauges are entered, board month_ends has 2026-10 and 2026-11 with book balances
            board = c.get("/api/board").json()
            self.assertIn("2026-10", board["month_ends"])
            self.assertIn("2026-11", board["month_ends"])
            me_oct = board["month_ends"]["2026-10"]
            self.assertEqual(me_oct["end_date"], "2026-10-31")
            self.assertFalse(me_oct["has_gauges"])
            self.assertAlmostEqual(me_oct["tanks"]["30-1"]["book_bbl"], 15000.0)
            self.assertIsNone(me_oct["tanks"]["30-1"]["gauged_bbl"])

            # Save BOSTCO ending gauges for 2026-10 (batch)
            r = c.post("/api/month-ends/2026-10/gauges", json={
                "entries": [
                    {"tank_id": "30-1", "gauged_bbl": 14850.5, "notes": "KM Oct gauge"},
                    {"tank_id": "100-14", "gauged_bbl": 50100.0},
                ],
            })
            self.assertEqual(r.status_code, 200)
            me = r.json()
            self.assertTrue(me["has_gauges"])
            self.assertEqual(me["gauged_count"], 2)
            self.assertAlmostEqual(me["tanks"]["30-1"]["gauged_bbl"], 14850.5)
            self.assertAlmostEqual(me["tanks"]["30-1"]["book_bbl"], 15000.0)
            self.assertAlmostEqual(me["tanks"]["30-1"]["variance_bbl"], -149.5)
            self.assertAlmostEqual(me["tanks"]["100-14"]["variance_bbl"], 100.0)
            self.assertAlmostEqual(me["lsfo_variance_bbl"], -149.5)
            self.assertAlmostEqual(me["hsfo_variance_bbl"], 100.0)
            self.assertAlmostEqual(me["net_variance_bbl"], -49.5)

            # Downstream Nov 5 balance now starts from the Oct 31 BOSTCO ending gauge (14850.5 + 4000 = 18850.5)
            board2 = c.get("/api/board").json()
            self.assertAlmostEqual(board2["eod"]["2026-11-05"]["30-1"]["bbl"], 18850.5)

            # Partial inline edit on Tank 30-1 preserves its note and doesn't touch Tank 100-14
            r = c.post("/api/month-ends/2026-10/gauges", json={
                "partial": True,
                "entries": [{"tank_id": "30-1", "gauged_bbl": 14900.0}],
            })
            self.assertEqual(r.status_code, 200)
            me = r.json()
            self.assertAlmostEqual(me["tanks"]["30-1"]["gauged_bbl"], 14900.0)
            self.assertEqual(me["tanks"]["30-1"]["gauge_notes"], "KM Oct gauge")
            self.assertAlmostEqual(me["tanks"]["100-14"]["gauged_bbl"], 50100.0)
            # Editing only the note after tracing does not re-submit a stale displayed gauge.
            r = c.post("/api/month-ends/2026-10/gauges", json={
                "partial": True, "entries": [{"tank_id": "30-1", "notes": "Variance traced"}]})
            self.assertEqual(r.status_code, 200)
            self.assertEqual((r.json()["tanks"]["30-1"]["gauged_bbl"], r.json()["tanks"]["30-1"]["gauge_notes"]),
                             (14900.0, "Variance traced"))

            # Reconciliation notes, LSFO & HSFO adjustment linkages, & status toggle
            r = c.put("/api/month-ends/2026-10", json={
                "notes": "Matched KM BOSTCO Oct statement",
                "lsfo_linkage": "048845fuo",
                "hsfo_linkage": "048846fuo",
                "reconciled": True,
            })
            self.assertEqual(r.status_code, 200)
            me = r.json()
            self.assertTrue(me["reconciled"])
            self.assertIsNotNone(me["reconciled_at"])
            self.assertEqual(me["lsfo_linkage"], "048845FUO")
            self.assertEqual(me["hsfo_linkage"], "048846FUO")
            self.assertEqual(me["notes"], "Matched KM BOSTCO Oct statement")
            board_me = c.get("/api/board").json()["month_ends"]["2026-10"]
            self.assertEqual(board_me["lsfo_linkage"], "048845FUO")
            self.assertEqual(board_me["hsfo_linkage"], "048846FUO")

            # Upload month-end paperwork directly onto 2026-10
            pdf1 = b"%PDF-1.4\nBOSTCO Oct 2026 Ending Gauge Report\n%%EOF"
            up = c.post(
                "/api/documents/upload",
                data={"month_end": "2026-10"},
                files=[("files", ("BOSTCO_Oct2026_Month_End_Gauges.pdf", pdf1, "application/pdf"))],
            ).json()
            self.assertEqual(up["results"][0]["status"], "added")
            doc_id = up["results"][0]["document_id"]
            self.assertIn("Documents/2026-10/Month-End/", up["results"][0]["rel_path"])

            # Verify it is NOT unassigned and IS attached to 2026-10 with auto-guessed doc type
            self.assertEqual(c.get("/api/board").json()["unassigned_docs"], 0)
            self.assertEqual(c.get("/api/documents?unassigned=true").json(), [])
            me_detail = c.get("/api/month-ends/2026-10").json()
            self.assertEqual(me_detail["doc_count"], 1)
            self.assertEqual(me_detail["documents"][0]["doc_type"], "Month-End Gauge")
            self.assertTrue(me_detail["documents"][0]["exists"])

            # Duplicate upload reports Month End 2026-10
            dup = c.post(
                "/api/documents/upload",
                data={"month_end": "2026-10"},
                files=[("files", ("copy.pdf", pdf1, "application/pdf"))],
            ).json()
            self.assertEqual(dup["results"][0]["status"], "duplicate")
            self.assertEqual(dup["results"][0]["linked_to"], "Month End 2026-10")

            # Upload an unassigned file, then link it to 2026-10 via PUT /api/documents/{id}
            pdf2 = b"%PDF-1.4\nOct Reconciliation Sheet\n%%EOF"
            up2 = c.post(
                "/api/documents/upload",
                files=[("files", ("Oct_Reconciliation.pdf", pdf2, "application/pdf"))],
            ).json()
            doc2_id = up2["results"][0]["document_id"]
            self.assertEqual(c.get("/api/board").json()["unassigned_docs"], 1)

            linked = c.put(f"/api/documents/{doc2_id}", json={"month_end": "2026-10"}).json()
            self.assertEqual(linked["month_end"], "2026-10")
            self.assertIn("Documents/2026-10/Month-End/", linked["rel_path"])
            self.assertEqual(c.get("/api/board").json()["unassigned_docs"], 0)
            self.assertEqual(c.get("/api/month-ends/2026-10").json()["doc_count"], 2)

            # Unlink doc2 -> returns to _Unassigned
            unlinked = c.put(f"/api/documents/{doc2_id}", json={"month_end": None}).json()
            self.assertIsNone(unlinked["month_end"])
            self.assertIn("Documents/_Unassigned/", unlinked["rel_path"])
            self.assertEqual(c.get("/api/board").json()["unassigned_docs"], 1)

            # Re-link doc2 for Excel export check
            c.put(f"/api/documents/{doc2_id}", json={"month_end": "2026-10"})

            # Verify Excel export includes MONTH END row & Documents owner label
            with db.session() as conn:
                wb = export_xlsx.build_workbook(conn)
            sched_rows = list(wb["Schedule"].iter_rows(min_row=2, values_only=True))
            me_rows = [row for row in sched_rows if row[3] == "MONTH END"]
            self.assertEqual(len(me_rows), 1)
            self.assertEqual(me_rows[0][1], "Reconciled")
            self.assertIn("MONTH END GAUGE", me_rows[0][4])
            self.assertEqual(me_rows[0][10], "LS: 048845FUO / HS: 048846FUO")
            self.assertIn("2 reconciliation docs", me_rows[0][-2])
            self.assertEqual(me_rows[0][-1], "ME-2026-10")

            doc_rows = list(wb["Documents"].iter_rows(min_row=2, values_only=True))
            self.assertEqual(len(doc_rows), 2)
            self.assertTrue(all(r[0] == "MONTH-END 2026-10" for r in doc_rows))

            # Clear a gauge via partial=True -> falls back to book
            r = c.post("/api/month-ends/2026-10/gauges", json={
                "partial": True,
                "entries": [{"tank_id": "30-1", "gauged_bbl": None}],
            })
            self.assertEqual(r.status_code, 200)
            self.assertIsNone(r.json()["tanks"]["30-1"]["gauged_bbl"])
            self.assertAlmostEqual(c.get("/api/board").json()["eod"]["2026-11-05"]["30-1"]["bbl"], 19000.0)

            # Delete doc -> cleans up month_end_docs
            self.assertEqual(c.delete(f"/api/documents/{doc_id}").status_code, 200)
            self.assertEqual(c.get("/api/month-ends/2026-10").json()["doc_count"], 1)

    def test_existing_month_ends_table_upgrades_with_linkage_columns(self):
        from app import db

        # Simulate a DB created before lsfo_linkage / hsfo_linkage were added to month_ends
        with db.session() as conn:
            conn.executescript("""
                DROP TABLE month_ends;
                CREATE TABLE month_ends (
                    month TEXT PRIMARY KEY,
                    reconciled INTEGER NOT NULL DEFAULT 0,
                    reconciled_at TEXT,
                    notes TEXT,
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
                    updated_by TEXT
                );
                INSERT INTO month_ends (month, reconciled, notes) VALUES ('2026-09', 1, 'ok');
            """)
            self.assertIn("month_end_linkages", db.pending_upgrades(conn))
            db.init_db(conn, safety_copy=False)
            self.assertEqual(db.pending_upgrades(conn), [])
            cols = {r[1] for r in conn.execute("PRAGMA table_info(month_ends)")}
            self.assertTrue({"lsfo_linkage", "hsfo_linkage"} <= cols)
            row = conn.execute("SELECT * FROM month_ends WHERE month = '2026-09'").fetchone()
            self.assertEqual(row["notes"], "ok")
            self.assertIsNone(row["lsfo_linkage"])
            self.assertIsNone(row["hsfo_linkage"])


if __name__ == "__main__":
    unittest.main()
