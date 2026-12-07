"""Reconcile real HTTP inputs against isolated FOT homes. Never open a live tracker."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import bostco_dock_log as dock, db
from test_intake import eml, make_pdf


class ImportReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="fot_review_")))
        self.enterContext(patch.dict(os.environ, FOT_HOME=str(tmp/"home"), FOT_CLOUD_ROOT=str(tmp/"cloud"),
                                    FOT_DB_PATH=str(tmp/"home"/"tracker.db"), FOT_TODAY="2026-11-02",
                                    FOT_NO_AUTO_BACKUP="1"))
        self.enterContext(patch.object(db, "_active_path", tmp/"home"/"tracker.db"))
        from app.api import app
        self.c = self.enterContext(TestClient(app))

    def post(self, url, **kw):
        r = self.c.post("/api/" + url, **kw)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def move(self, **kw):
        return self.post("movements", json={"move_date": "2026-11-02", "movement_type": "BARGE",
                                             "location": "BOSTCO", "transport": "Kirby 28750", **kw})["id"]

    def movement(self, mid):
        return self.c.get(f"/api/movements/{mid}").json()

    def decide(self, row, which):
        return self.post(f"import-review/{row['source']}/{row['source_id']}", json={
            "token": row["token"], "decision": which, "kind": row.get("kind")})["integration"]

    def test_dock_ambiguity_manual_decisions_and_changed_evidence(self):
        m1 = self.move(berthed_at="2026-11-02T15:00", departed_at="2026-11-03T02:25", inspector="SGS")
        m2 = self.move()
        self.post(f"movements/{m1}/delays", json={"category": "weather", "summary": "Rain", "lost_hours": 1})
        raw = next(x for x in dock.SEED_DOCK_SCHEDULER_TEXT.splitlines() if "\t84372\t" in x)
        imp = lambda text: self.post("bostco/dock-log/import", json={"text": text})
        first = imp(raw)
        self.assertFalse(first["integration"]["linked"])
        unmatched, = first["integration"]["review"]
        self.assertEqual({e["movement_id"] for e in unmatched["candidates"]}, {m1, m2})
        path = f"bostco/dock-log/{unmatched['source_id']}/link"
        manual = self.post(path, json={"movement_id": m1})["integration"]
        self.assertEqual(len(manual["delays"]), 1)
        obs = {e["field"]: e for e in manual["review"]}
        self.decide(obs["berthed_at"], "keep")
        self.decide(obs["inspector"], "use")
        again = imp(raw)
        self.assertEqual((again["rows_skipped"], again["auto_linked"], again["movements_updated"]), (1, 0, 0))
        self.assertEqual((again["integration"]["changed"], again["integration"]["review"]), ([], []))
        m = self.movement(m1)
        self.assertEqual((m["inspector"], m["berthed_at"]), ("AMSPEC", "2026-11-02T15:00"))
        self.assertEqual((m["departed_at"], m["hose_off_at"]), ("2026-11-03T02:25", "2026-11-03T02:25"))
        self.assertIsNone(self.movement(m2)["hose_off_at"])
        corrected = imp(raw.replace("11/02/2026 16:10", "11/02/2026 16:12"))
        review, = corrected["integration"]["review"]
        self.assertEqual((review["field"], review["incoming"]), ("berthed_at", "2026-11-02T16:12"))
        self.assertEqual(self.c.post(f"/api/import-review/dock/{review['source_id']}", json={
            "token": obs["berthed_at"]["token"], "decision": "use"}).status_code, 409)
        self.decide(review, "use")
        self.post(path, json={"movement_id": None})
        self.assertEqual(imp(raw)["integration"]["linked"], [])
        self.assertEqual(len(self.movement(m1)["delays"]), 1)

    def test_csv_explicit_order_duplicate_match_partial_files_and_both_choices(self):
        m1 = self.move(bostco_order_nbr=1234, line_cleared_at="2026-11-02T12:15")
        m2 = self.move(bostco_order_nbr=1234, is_potential=True)
        header = "Date,Line Segment,Volume,Container,After Status,ORDER_NBR\n"
        row = "11/02/2026 14:36,BD1B BRIDGE 5 TO END,647,30-1,EMPTY,1234\n"
        imp = lambda s: self.post("bostco/line-segments/import", json={"csv_text": header+s})
        start = imp(row)
        self.assertEqual(start["integration"]["linked"], [])
        self.assertEqual({c["movement_id"] for c in start["integration"]["review"][0]["candidates"]}, {m1, m2})
        link = self.post("bostco/orders/1234/link", json={"movement_id": m1})["integration"]
        self.assertTrue(link["linked"][0]["new"])
        discrepancy, = link["review"]
        self.assertEqual(discrepancy["field"], "line_cleared_at")
        self.decide(discrepancy, "keep")
        self.assertEqual(imp(row)["integration"]["review"], [])
        revised = imp(row.replace("14:36", "14:39"))
        self.assertEqual(revised["rows_updated"], 1)
        self.decide(revised["integration"]["review"][0], "use")
        extra = imp(row.replace("14:36", "14:39").replace("BD1B BRIDGE 5 TO END", "BRIDGE 5 TO MANIFOLD 3"))
        self.assertEqual(extra["rows_inserted"], 1)
        with db.session() as conn:
            self.assertEqual({r[0] for r in conn.execute("SELECT movement_id FROM bostco_line_events")}, {m1})
        self.assertEqual(self.movement(m1)["line_cleared_at"], "2026-11-02T14:39")
        self.assertIsNone(self.movement(m1)["departed_at"])
        self.post("bostco/orders/1234/link", json={"movement_id": None})
        self.assertEqual(imp(row)["integration"]["linked"], [])
        self.c.put(f"/api/movements/{m2}", json={"bostco_order_nbr": 5678})
        new = imp(row.replace("1234", "5678").replace("BD1B BRIDGE 5 TO END", "NO LINE"))
        self.assertEqual(new["integration"]["linked"][0]["movement_id"], m2)
        self.assertIsNone(self.movement(m2)["line_cleared_at"])

    def test_email_pdf_before_and_after_completion_repeat_and_stale_review(self):
        for typ, stage, potential in (("eml", "Booked", True), ("pdf", "Actualized", False)):
            with self.subTest(typ=typ):
                mid = self.move(stage=stage, is_potential=potential, commenced_at="2026-11-02T07:30")
                body = ("11/02/2026 08:00 Commenced loading\n11/02/2026 14:00 Completed loading\n"
                        "11/02/2026 14:25 Cargo hoses disconnected\n11/02/2026 15:10 Vessel departed\n"
                        "11/02/2026 17:00 Shore line strip completed")
                raw = eml("FINAL REPORT", body, "ops@amspecgroup.com") if typ == "eml" else make_pdf([body])
                file = (f"FINAL REPORT.{typ}", raw)
                doc = self.post("documents/upload", data={"movement_id": mid}, files={"files": file})["results"][0]["document_id"]
                read = lambda: self.c.get(f"/api/documents/{doc}/read").json()
                before = read()
                self.assertFalse(before["nothing_to_do"])
                self.assertEqual(before["milestone_review"][0]["field"], "commenced_at")
                self.assertEqual(before["milestones"]["hose_off_at"], "2026-11-02T14:25")
                self.post(f"movements/{mid}/delays", json={"category": "weather", "summary": "Rain"})
                payload = {"movement_id": mid, "kind": "inspector", "changes": [c["id"] for c in before["changes"] if c["checked"]]}
                receipt = self.post(f"documents/{doc}/apply", json=payload)["integration"]
                self.assertEqual(len(receipt["delays"]), 1)
                self.assertEqual(self.movement(mid)["departed_at"], "2026-11-02T15:10")
                self.assertEqual(self.movement(mid)["line_cleared_at"], "2026-11-02T17:00")
                self.decide(receipt["review"][0], "keep")
                self.assertTrue(read()["nothing_to_do"])
                self.assertEqual(self.post("documents/upload", files={"files": file})["results"][0]["status"], "duplicate")
                repeat = self.post(f"documents/{doc}/apply", json=payload)["integration"]
                self.assertEqual((repeat["review"], repeat["changed"], len(repeat["delays"])), ([], [], 1))
                self.assertEqual(self.post(f"movements/{mid}/extract-milestones")["integration"]["review"], [])
                self.c.put(f"/api/movements/{mid}", json={"commenced_at": "2026-11-02T07:40"})
                reopened = read()["milestone_review"][0]
                self.decide(reopened, "use")
                self.assertEqual(self.movement(mid)["commenced_at"], "2026-11-02T08:00")

    def test_hose_only_is_neither_departure_nor_clearance(self):
        from app import intake, mailread
        msg = mailread.Message(body="11/2/26 15:10 Hoses disconnected\n11/2/26 15:30 Final inspection completed")
        self.assertEqual(intake.extract_milestones(msg), {"hose_off_at": "2026-11-02T15:10"})

    def test_explicit_document_skip_survives_backfill_and_other_sources_can_still_fill(self):
        mid = self.move()
        raw = eml("Inspector update", "11/02/2026 10:00 Hose off", "ops@amspecgroup.com")
        d = self.post("documents/upload", data={"movement_id": mid}, files={"files": ("visit.eml", raw)})["results"][0]["document_id"]
        read = self.c.get(f"/api/documents/{d}/read").json()
        fill, = read["milestone_fills"]
        self.post(f"documents/{d}/apply", json={"movement_id": mid, "apply_milestones": False,
                                               "keep_tokens": [fill["token"]]})
        self.assertEqual(self.c.get(f"/api/documents/{d}/read").json()["milestones"], {})
        self.assertIsNone(self.post(f"movements/{mid}/extract-milestones")["movement"]["hose_off_at"])
        raw = eml("Confirmed update", "11/02/2026 10:05 Hose off", "ops@amspecgroup.com")
        d2 = self.post("documents/upload", data={"movement_id": mid}, files={"files": ("visit2.eml", raw)})["results"][0]["document_id"]
        self.assertEqual(self.post(f"documents/{d2}/apply", json={"movement_id": mid})["movement"]["hose_off_at"],
                         "2026-11-02T10:05")

    def test_document_value_and_stale_blank_fill(self):
        from test_intake import BROKER_RECAP
        mid = self.move()
        deal = self.post(f"movements/{mid}/deals", json={"side": "SELL", "trade_number": "33990001",
                         "contract_qty": 23, "contract_unit": "KB"})["deals"][0]
        raw = eml("SELLER CONFIRM", BROKER_RECAP, "ops@example.com")
        d = self.post("documents/upload", data={"movement_id": mid}, files={"files": ("recap.eml", raw)})["results"][0]["document_id"]
        read = lambda: self.c.get(f"/api/documents/{d}/read").json()
        p = {e["id"]: e for e in read()["changes"]}
        self.assertFalse(p["deal.quantity"]["checked"])
        reviewed = p["deal.grade"]
        self.assertTrue(reviewed["checked"])
        self.c.put(f"/api/deals/{deal['id']}", json={"grade": "HSFO"})
        stale = self.c.post(f"/api/documents/{d}/apply", json={"movement_id": mid, "changes": ["deal.grade"],
                                                               "expected": {"deal.grade": reviewed["token"]}})
        self.assertEqual(stale.status_code, 409)
        out = self.post(f"documents/{d}/apply", json={"movement_id": mid})["integration"]
        review = {e["field"]: e for e in out["review"]}
        self.decide(review["deal.quantity"], "keep")
        self.decide(review["deal.grade"], "use")
        remaining = {e["id"] for e in read()["changes"]}
        self.assertFalse({"deal.quantity", "deal.grade"} & remaining)
        self.assertEqual((self.movement(mid)["deals"][0]["contract_qty"], self.movement(mid)["deals"][0]["grade"]),
                         (23, "LSFO"))

    def test_schema_upgrade_never_infers_historical_departure(self):
        with db.session() as conn:
            conn.execute("INSERT INTO movements(id,move_code,move_date,movement_type,location,departed_at) "
                         "VALUES(1,'LEGACY','2026-11-02','BARGE','BOSTCO','2026-11-03T02:25')")
            conn.execute("ALTER TABLE movements DROP COLUMN hose_off_at")
            conn.execute("DROP TABLE import_review_choices")
            conn.execute("UPDATE meta SET value='18' WHERE key='schema_version'")
            conn.commit()
            db.init_db(conn)
            db.init_db(conn)
            self.assertEqual(tuple(conn.execute("SELECT departed_at,hose_off_at FROM movements").fetchone()),
                             ("2026-11-03T02:25", None))
            self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
