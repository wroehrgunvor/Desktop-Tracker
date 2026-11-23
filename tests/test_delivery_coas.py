"""Per-delivery Vessel & Barge objects, cargo COA reading + manual entry, MT deal API offers,
and the analyst Cargo Quality Tracking Sheet (.xlsx) export (e.g. Marathon turnaround barges).

Everything runs in an isolated temp folder; the live database and OneDrive folder are never touched.
"""
from io import BytesIO
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import coa, constants, db, export_xlsx  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")

MARATHON_BARGE_COA = """AmSpec LLC                         CERTIFICATE OF ANALYSIS
Report Date: November 11, 2026        Job No: 440-0098801
Barge: KIRBY 28150                    Terminal: Galveston Bay / Marathon
Sample Date: 11/10/2026               Parcel Volume: 45,000 bbl
Product: High Sulfur Fuel Oil (Turnaround Stream)

Test                               Method         Units       Specification   Result
API Gravity @ 60 F                 ASTM D4052     °API                        10.8
Specific Gravity 60/60 F           ASTM D4052                                 0.9944
Viscosity, Kinematic @ 50 C        ASTM D445      cSt         380.0 max       372.5
Sulfur                             ASTM D4294     wt%         3.50 max        2.94
Micro Carbon Residue (MCR)         ASTM D4530     wt%         18.0 max        15.20
Vanadium                           IP 501         mg/kg                       158
Nickel                             IP 501         mg/kg                       46
Sodium                             IP 501         mg/kg                       22
Iron                               IP 501         mg/kg                       19
Aluminium                          IP 501         mg/kg                       14
Silicon                            IP 501         mg/kg                       16
Aluminium + Silicon                IP 501         mg/kg       60 max          30
Calcium                            IP 501         mg/kg                       8
Zinc                               IP 501         mg/kg                       4
Flash Point (PMCC)                 ASTM D93       °F          140 min         198
Water by Distillation              ASTM D95       vol%        0.50 max        0.15
Hydrogen Sulfide (H2S) in liquid   IP 570         mg/kg       2.00 max        <0.50
"""


class DeliveryCoaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from app.api import app

        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_deliv_coa_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"),
            "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"),
            "FOT_TODAY": "2026-11-16",
            "FOT_NO_AUTO_BACKUP": "1",
        })
        db.set_active_path(os.environ["FOT_DB_PATH"])
        cls.app = app
        cls.saved_hosting = getattr(app.state, "hosting", False)
        app.state.hosting = False
        cls.TestClient = TestClient

    @classmethod
    def tearDownClass(cls):
        cls.app.state.hosting = cls.saved_hosting
        for key, value in cls.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        db._active_path = cls.saved_db
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_1_multi_barge_delivery_pdf_and_manual_specs_and_mt_api_offers(self):
        with self.TestClient(self.app) as c:
            # Create a 2-barge Marathon purchase in MT with API & Viscosity sliders
            m = c.post("/api/movements", json={
                "move_date": "2026-11-12",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "transport": "KIRBY 28150 / KIRBY 28152",
                "description": "Buy HSFO from Marathon",
            }).json()
            mid = m["id"]
            self.assertEqual(m["transport_unit_candidates"], ["KIRBY 28150", "KIRBY 28152"])

            m = c.post(f"/api/movements/{mid}/deals", json={
                "side": "BUY",
                "counterparty": "Marathon",
                "grade": "HSFO",
                "incoterm": "FOB",
                "contract_qty": 14000,
                "contract_unit": "MT",
                "api_slider": True,
                "visc_slider": True,
            }).json()
            deal_id = m["deals"][0]["id"]
            c.post(f"/api/movements/{mid}/tank-legs", json={"tank_id": "100-14", "planned_bbl": 90000})

            # 1-click seed barges from Transport: splits the 90,000 bbl across both barges
            seeded = c.post(f"/api/movements/{mid}/units/from-transport").json()
            self.assertEqual(
                [(u["name"], u["unit_type"], u["volume_bbl"]) for u in seeded["delivery_units"]],
                [("KIRBY 28150", "BARGE", 45000.0), ("KIRBY 28152", "BARGE", 45000.0)],
            )
            self.assertEqual(seeded["transport_unit_candidates"], [])
            u1_id, u2_id = [u["id"] for u in seeded["delivery_units"]]

            # Upload COA for barge 1 ( initially unassigned ) and verify reader extracts barge, volume, MCR & metals
            up = c.post(
                "/api/documents/upload",
                files=[("files", ("COA_Kirby_28150.txt", MARATHON_BARGE_COA.encode("utf-8"), "text/plain"))],
                data={"doc_type": "COA"},
            ).json()["results"][0]
            doc_id = up["document_id"]

            read = c.get(f"/api/delivery-units/read/{doc_id}?movement_id={mid}").json()
            self.assertEqual(
                (read["unit_name"], read["unit_type"], read["volume_bbl"], read["sample_date"], read["lab"]),
                ("KIRBY 28150", "BARGE", 45000.0, "2026-11-10", "AMSPEC"),
            )
            spec_vals = {s["key"]: s["value"] for s in read["specs"]}
            self.assertEqual(spec_vals["api"], "10.8")
            self.assertEqual(spec_vals["carbon"], "15.20")
            self.assertEqual(spec_vals["vanadium"], "158")
            self.assertEqual(spec_vals["alsi"], "30")
            self.assertEqual(spec_vals["h2s"], "<0.50")

            # Attach & save specs onto Barge 1 (auto-links the unassigned COA file onto the movement!)
            r1 = c.put(f"/api/delivery-units/{u1_id}", json={
                "document_id": doc_id,
                "sample_date": read["sample_date"],
                "lab": read["lab"],
                "specs": read["specs"],
            })
            self.assertEqual(r1.status_code, 200, r1.text)
            self.assertEqual(c.get("/api/board").json()["unassigned_docs"], 0)
            self.assertEqual(c.get("/api/coas").json()["waiting"], [])

            # Enter specs on Barge 2 MANUALLY without any file, using trader/analyst shorthand labels (MCR, V, Ni, Al+Si)
            r2 = c.put(f"/api/delivery-units/{u2_id}", json={
                "sample_date": "2026-11-11",
                "lab": "AMSPEC",
                "notes": "2nd barge in tow — turnaround improving",
                "specs": [
                    {"label": "API", "value": "12.0"},
                    {"label": "Visc 50C", "value": "335.5"},
                    {"label": "Sulfur", "value": "2.76"},
                    {"label": "MCR", "value": "13.80"},
                    {"label": "V", "value": "132"},
                    {"label": "Ni", "value": "38"},
                    {"label": "Na", "value": "16"},
                    {"label": "Fe", "value": "15"},
                    {"label": "Al+Si", "value": "22"},
                ],
            })
            self.assertEqual(r2.status_code, 200, r2.text)
            detail = r2.json()

            # Verify metals_total does NOT double-count Al (14) + Si (16) + Al+Si (30) on Barge 1:
            # 158 + 46 + 22 + 19 + 30 + 8 + 4 = 287.0 ppm
            b1, b2 = detail["delivery_units"]
            self.assertEqual(b1["metals_total"], 287.0)
            # Barge 2: 132 + 38 + 16 + 15 + 22 = 223.0 ppm
            self.assertEqual(b2["metals_total"], 223.0)

            # Verify delivery composite across the 2 equal-volume barges
            comp = detail["unit_composite"]
            self.assertEqual((comp["count"], comp["with_specs"], comp["total_bbl"]), (2, 2, 90000.0))
            self.assertAlmostEqual(comp["visc50"], 354.0, places=1)
            self.assertAlmostEqual(comp["sulfur"], 2.85, places=3)
            self.assertAlmostEqual(comp["carbon"], 14.5, places=2)
            self.assertEqual(comp["metals_total"]["avg"], 255.0)

            # Verify MT deal leg receives API offers from both barges + the weighted composite
            self.assertEqual(
                [(o["label"], o["api"]) for o in detail["unit_coa_api"]],
                [("KIRBY 28150", 10.8), ("KIRBY 28152", 12.0), ("Composite (2)", 11.4)],
            )
            # Apply the composite API to the MT deal leg
            updated = c.put(f"/api/deals/{deal_id}", json={"api_gravity": 11.4}).json()
            self.assertEqual(updated["deals"][0]["est_bbl_per_unit"], constants.bbl_per_mt(11.4))

            # Renaming a unit keeps movements.transport synced automatically
            renamed = c.put(f"/api/delivery-units/{u2_id}", json={"name": "KIRBY 28154"}).json()
            self.assertEqual(renamed["transport"], "KIRBY 28150 / KIRBY 28154")

            # Deleting the COA file clears document_id on Barge 1 WITHOUT losing its verified specs
            self.assertEqual(c.delete(f"/api/documents/{doc_id}").status_code, 200)
            after_del = c.get(f"/api/movements/{mid}").json()["delivery_units"][0]
            self.assertIsNone(after_del["document_id"])
            self.assertEqual(after_del["api"], 10.8)

    def test_2_marathon_turnaround_filtering_and_analyst_xlsx_export(self):
        with self.TestClient(self.app) as c:
            # Add an earlier Marathon barge (Nov 03) and a Valero barge (Nov 08) to test filtering & chronological export
            m_early = c.post("/api/movements", json={
                "move_date": "2026-11-03",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "description": "Early Marathon turnaround barge",
            }).json()
            c.post(f"/api/movements/{m_early['id']}/deals", json={
                "side": "BUY", "counterparty": "Marathon", "grade": "HSFO", "contract_qty": 45, "contract_unit": "KB",
            })
            c.post(f"/api/movements/{m_early['id']}/units", json={
                "unit_type": "BARGE",
                "name": "HIGMAN 401",
                "volume_bbl": 45000,
                "sample_date": "2026-11-02",
                "lab": "CAMIN",
                "specs": [
                    {"label": "API", "value": "9.8"},
                    {"label": "Visc 50C", "value": "410.0"},
                    {"label": "Sulfur", "value": "3.12"},
                    {"label": "MCR", "value": "16.40"},
                    {"label": "V", "value": "175"},
                    {"label": "Ni", "value": "52"},
                    {"label": "Al+Si", "value": "35"},
                ],
            })

            m_other = c.post("/api/movements", json={
                "move_date": "2026-11-08",
                "movement_type": "VESSEL",
                "location": "HOFTI",
                "description": "Valero LSFO parcel",
            }).json()
            c.post(f"/api/movements/{m_other['id']}/deals", json={
                "side": "BUY", "counterparty": "Valero", "grade": "LSFO", "contract_qty": 120, "contract_unit": "KB",
            })
            c.post(f"/api/movements/{m_other['id']}/units", json={
                "unit_type": "VESSEL",
                "name": "MT NORD",
                "volume_bbl": 120000,
                "sample_date": "2026-11-08",
                "specs": [
                    {"label": "API", "value": "16.5"},
                    {"label": "Sulfur", "value": "0.45"},
                    {"label": "MCR", "value": "8.10"},
                ],
            })

            # Filter delivery units to Counterparty = Marathon
            q_res = c.get("/api/delivery-units?counterparty=Marathon").json()
            self.assertEqual(len(q_res["units"]), 3)
            self.assertEqual({u["name"] for u in q_res["units"]}, {"HIGMAN 401", "KIRBY 28150", "KIRBY 28154"})
            self.assertEqual(q_res["summary"]["total_bbl"], 135000.0)
            self.assertAlmostEqual(q_res["summary"]["carbon"], (16.40 + 15.20 + 13.80) / 3, places=2)

            # Export the filtered Marathon Quality Tracking Sheet (.xlsx)
            exp = c.get("/api/delivery-units/export?counterparty=Marathon")
            self.assertEqual(exp.status_code, 200)
            self.assertIn("Quality_Tracking_Marathon_2026-11-16.xlsx", exp.headers.get("content-disposition", ""))

            wb = load_workbook(BytesIO(exp.content))
            ws = wb["Quality Tracker"]
            # Analyst sheet must be unlocked for immediate charting & analysis
            self.assertFalse(ws.protection.sheet)
            self.assertIn("Counterparty: Marathon", ws["A1"].value)

            # Row 8 is the header row; Rows 9..11 are the 3 Marathon barges in chronological order (oldest -> newest)
            headers = [ws.cell(8, col).value for col in range(1, ws.max_column + 1)]
            col_of = {h: idx + 1 for idx, h in enumerate(headers)}
            for expected_col in (
                "Vessel / Barge", "API (°API)", "Visc 50°C (cSt)", "Sulfur (wt%)",
                "MCR (wt%)", "Metals Total (ppm)", "V (ppm)", "Ni (ppm)", "Al+Si (ppm)",
            ):
                self.assertIn(expected_col, col_of)

            barge_order = [ws.cell(r, col_of["Vessel / Barge"]).value for r in (9, 10, 11)]
            self.assertEqual(barge_order, ["HIGMAN 401", "KIRBY 28150", "KIRBY 28154"])

            # MCR trend across turnaround rows is written as real floats (16.4 -> 15.2 -> 13.8)
            mcr_trend = [ws.cell(r, col_of["MCR (wt%)"]).value for r in (9, 10, 11)]
            self.assertEqual(mcr_trend, [16.4, 15.2, 13.8])
            # Censored H2S (<0.50) stays a text limit rather than a misleading zero
            self.assertEqual(ws.cell(10, col_of["H2S (ppm)"]).value, "<0.50")
            # Weighted average row (Row 4) has numeric MCR average 15.13
            self.assertAlmostEqual(ws.cell(4, col_of["MCR (wt%)"]).value, 15.13, places=2)

            # Main HELM team snapshot workbook also carries the "Vessel & Barge COAs" sheet with all 4 units
            with db.session() as conn:
                snap = export_xlsx.build_workbook(conn)
            self.assertIn("Vessel & Barge COAs", snap.sheetnames)
            self.assertEqual(snap["Vessel & Barge COAs"].max_row, 5)  # header + 4 units

    def test_3_existing_schema_11_database_gains_delivery_units_without_rebuild_copy(self):
        path = self.tmp / "schema11.db"
        conn = db.connect(path)
        db.init_db(conn, safety_copy=False)
        conn.execute("DROP TABLE delivery_units")
        conn.execute("UPDATE meta SET value = '11' WHERE key = 'schema_version'")
        conn.commit()
        conn.close()

        conn = db.connect(path)
        db.init_db(conn, safety_copy=True)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        ver = db.get_meta(conn, "schema_version")
        conn.close()
        self.assertIn("delivery_units", tables)
        self.assertEqual(ver, str(db.SCHEMA_VERSION))
        self.assertEqual(list(self.tmp.glob("**/schema11_before_*")), [])


if __name__ == "__main__":
    unittest.main()
