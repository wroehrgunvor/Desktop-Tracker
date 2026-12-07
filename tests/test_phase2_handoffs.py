"""Physical handoffs on invented movements only; all persistence paths are isolated before app import."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class PhysicalHandoffs(unittest.TestCase):
    day = "2026-12-10"

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="fot_handoffs_")))
        self.enterContext(patch.dict(os.environ, {
            "FOT_HOME": str(root / "home"), "FOT_DB_PATH": str(root / "home" / "tracker.db"),
            "FOT_CLOUD_ROOT": str(root / "cloud"), "FOT_STORAGE_ROOT": str(root / "cloud"),
            "FOT_TODAY": "2026-12-03", "FOT_NO_AUTO_BACKUP": "1",
        }))
        from app import db
        self.enterContext(patch.object(db, "_active_path", root / "home" / "tracker.db"))
        from app.api import app
        from fastapi.testclient import TestClient
        self.c = self.enterContext(TestClient(app))

    def post(self, url, **body):
        r = self.c.post("/api/" + url, json=body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def move(self, kind="BARGE", **fields):
        return self.post("movements", move_date=self.day, movement_type=kind, location="BOSTCO", **fields)["id"]

    def leg(self, mid, tid, planned, **more):
        return self.post(f"movements/{mid}/tank-legs", tank_id=tid, planned_bbl=planned, **more)

    def test_exact_term_handoff_and_attach_retry(self):
        stem = self.post("terms", term_stem="ZS260120001", counterparty="Synthetic", side="SELL", grade="LSFO")["term_stem"]
        req = {"move_date": self.day, "term_lifting_no": 8, "trade_number": f"{stem}.008"}
        m = self.post(f"terms/{stem}/schedule", **req)
        for duplicate in [req, {**req, "trade_number": None}, {**req, "term_lifting_no": 10}]:
            r = self.c.post(f"/api/terms/{stem}/schedule", json=duplicate)
            self.assertEqual(r.status_code, 409)
            self.assertEqual(r.json()["detail"]["movement_id"], m["id"])
        other = self.move()
        self.post(f"terms/{stem}/attach", movement_id=other, term_lifting_no=9)
        self.assertEqual(self.c.post(f"/api/terms/{stem}/attach", json={"movement_id": other}).status_code, 409)
        self.assertEqual(len(self.c.get(f"/api/movements/{other}").json()["deals"]), 1)

    def test_intraday_preview_actuals_split_deals_and_stale_apply(self):
        a, b = "30-1", "200-3"
        receipt, load, late = self.move(), self.move(), self.move()
        self.leg(receipt, a, 720, actual_bbl=600)
        self.leg(load, a, -45, actual_bbl=-40, bol_bbl=-44)
        self.leg(load, b, -150, bol_bbl=-147, measured_sg=.94, notes="operator's BOL")
        for qty in [90, 110]:
            self.post(f"movements/{load}/deals", side="SELL", grade="LSFO", incoterm="FOB",
                      contract_qty=qty, contract_unit="BBL")
        self.leg(late, a, 300)
        self.post("gauges/batch", gauge_date=self.day, entries=[{"tank_id": a, "gauged_bbl": 999}])
        m = self.c.get(f"/api/movements/{load}").json()
        context = m["tank_context"][a]
        self.assertEqual([context[k] for k in ("before_bbl", "after_bbl", "eod_bbl")], [600, 560, 999])
        self.post("movements/order", date=self.day, order=[late, receipt, load])
        reordered = self.c.get(f"/api/movements/{load}").json()["tank_context"][a]
        self.assertEqual([reordered[k] for k in ("before_bbl", "after_bbl", "eod_bbl")], [900, 860, 999])
        ctx = self.c.get(f"/api/charybdis/context?on={self.day}&exclude_movement_id={load}").json()
        self.assertEqual(next(tk["projected_bbl"] for tk in ctx["tanks"] if tk["id"] == a), 900)
        req = {"target_movement_id": load, "push_mode": "allocate_existing", "blend": {
            "name": "Split sale", "target_date": self.day, "movement_id": load, "components": [
                {"source_kind": "TANK", "tank_id": t, "volume_bbl": q} for t, q in [(a, 40), (b, 160)]]}}
        preview = self.post("charybdis/calc/allocation-preview", **req)
        self.assertFalse(preview["conflicts"])
        self.assertEqual(preview["rows"][0], {"tank_id": a, "old_plan": 0, "new_plan": 0, "actual": -40})
        ids = [l["id"] for l in m["tank_legs"]]
        self.c.put(f"/api/tank-legs/{ids[1]}", json={"bol_bbl": -149})
        stale = self.c.post("/api/charybdis/push", json={**req, "preview_token": preview["token"]})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(len(self.c.get("/api/blends").json()["blends"]), 0)
        preview = self.post("charybdis/calc/allocation-preview", **req)
        applied = self.post("charybdis/push", **req, preview_token=preview["token"])["movement"]
        self.assertEqual(applied["id"], load)
        self.assertEqual(applied["deals"], m["deals"])
        fixed, edited = applied["tank_legs"]
        self.assertEqual([fixed["id"], fixed["actual_bbl"], fixed["planned_bbl"], fixed["bol_bbl"]], [ids[0], -40, -45, -44])
        self.assertEqual([edited["id"], edited["planned_bbl"], edited["bol_bbl"], edited["measured_sg"], edited["notes"]],
                         [ids[1], -160, -149, .94, "operator's BOL"])
        req["blend"]["components"][0]["volume_bbl"] = 50
        self.assertTrue(self.post("charybdis/calc/allocation-preview", **req)["conflicts"])
        self.assertEqual(self.c.post("/api/charybdis/push", json=req).status_code, 409)
        # A recipe for the remaining tank doesn't remove or subtract a finished draw elsewhere.
        req["blend"]["components"].pop(0)
        req["blend"]["components"][0]["volume_bbl"] = 170
        applied = self.post("charybdis/push", **req)["movement"]
        self.assertEqual([(l["actual_bbl"], l["planned_bbl"]) for l in applied["tank_legs"]], [(-40, -45), (None, -170)])

    def test_two_step_and_transfer_projection_is_not_an_actual_certificate(self):
        load = self.move()
        req = {"target_movement_id": load, "push_mode": "two_step_platts", "blend": {
            "name": "Day before", "target_date": self.day, "receiving_tank_id": "200-3", "target_total_bbl": 450,
            "components": [{"source_kind": "TANK", "tank_id": "30-1", "volume_bbl": 250},
                           {"source_kind": "HEEL", "tank_id": "200-3", "volume_bbl": 200}]}}
        p = self.post("charybdis/calc/allocation-preview", **req)
        self.assertEqual([(r["tank_id"], r["new_plan"]) for r in p["rows"]], [("200-3", -450)])
        res = self.post("charybdis/push", **req, preview_token=p["token"])
        self.assertEqual(res["movement"]["id"], load)
        pre = res["pre_blend_movement"]
        self.assertEqual(res["movement"]["depends_on_id"], pre["id"])
        self.assertEqual(pre["move_date"], "2026-12-09")
        self.assertTrue(pre["delivery_units"][0]["predicted"])
        self.assertFalse(pre["unit_coa_api"])
        req.update(target_movement_id=pre["id"], push_mode="allocate_existing")
        req["blend"]["components"][0]["volume_bbl"] = 260
        new = self.post("charybdis/push", **req)["movement"]
        self.assertEqual(new["id"], pre["id"])
        self.assertEqual({l["tank_id"]: l["planned_bbl"] for l in new["tank_legs"]}, {"30-1": -260, "200-3": 260})
        self.assertEqual([u["id"] for u in new["delivery_units"]], [pre["delivery_units"][0]["id"]])
        req.update(target_movement_id=load, push_mode="two_step_platts")
        self.assertEqual(self.c.post("/api/charybdis/push", json=req).status_code, 409)
        self.assertEqual(len(self.c.get("/api/board").json()["movements"]), 2)

    def test_quality_by_parcel_tank_sample_date_and_bookout(self):
        mid = self.move("RAIL", transport="CUT 110 / CUT 111")
        self.leg(mid, "200-3", 12000)
        specs = [{"key": "h2s_vapor", "label": "H2S (vapor)", "value": "5", "unit": "ppm"}]
        doc_id = self.c.post("/api/documents/upload", data={"movement_id": str(mid), "doc_type": "COA"},
                             files=[("files", ("cut-110.txt", b"synthetic cut 110", "text/plain"))]).json()["results"][0]["document_id"]
        m = self.post(f"movements/{mid}/units", name="CUT 110", unit_type="RAIL", document_id=doc_id,
                      sample_date="2026-12-03", specs=specs)
        gate = next(g for g in m["bostco_check"]["gates"] if g["key"] == "h2s")
        self.assertEqual(gate["status"], "todo")
        first, second = gate["evidence"]
        self.assertEqual((first["name"], first["document_id"], first["reading"]), ("CUT 110", doc_id, "5 ppm"))
        self.assertEqual(second["name"], "CUT 111")
        self.assertIn("COA", second["missing"])
        m = self.post(f"movements/{mid}/units", name="CUT 111", unit_type="RAIL",
                      specs=[{"key": "h2s", "label": "H2S", "value": "3", "unit": "mg/kg"}])
        gate = next(g for g in m["bostco_check"]["gates"] if g["key"] == "h2s")
        self.assertIn("vapour", next(e for e in gate["evidence"] if e["name"] == "CUT 111")["missing"])
        out = self.move()
        self.post(f"movements/{out}/deals", side="SELL", incoterm="FOB", grade="LSFO", is_platts_window=True)
        from app import db
        with db.session() as conn, conn:
            for i, day in enumerate(["2026-12-02", "2026-12-11"]):
                did = conn.execute("INSERT INTO documents (doc_type,filename,rel_path,sha256) VALUES ('COA',?,?,?)",
                                   (f"tank-{i}.txt", f"Documents/tank-{i}.txt", f"fake-{i}")).lastrowid
                conn.execute("INSERT INTO coas(document_id,tank_id,sample_date,specs) VALUES (?,'200-3',?,?)",
                             (did, day, json.dumps([{"key": "sulfur", "value": "0.4", "unit": "wt%"}])))
        sale = self.leg(out, "200-3", -100)
        src = sale["platts_check"]["legs"][0]["source_tanks"][0]
        self.assertEqual(src["sample_date"], "2026-12-02")
        self.assertEqual(src["freshness"]["scheduled_bbl"], 12000)
        reminder = next(i for i in sale["reminders"][0]["items"] if i["key"] == "coa")
        self.assertEqual(reminder["evidence"][0]["document_id"], src["document_id"])
        self.assertFalse(reminder["ok"])
        paper = self.c.get(f"/api/movements/{self.move('BOOKOUT')}").json()
        self.assertFalse(paper["platts_check"])
        self.assertFalse(paper["reminders"])
