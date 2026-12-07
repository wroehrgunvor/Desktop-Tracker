"""Tank Projection Snapshot export: date-true volumes and all specs from each tank's most recent COA.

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

from app import db  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")


class TankSnapshotExportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from app.api import app

        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_tank_snap_"))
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

    def _upload_dummy_coa(self, client, filename: str, content: str) -> int:
        res = client.post(
            "/api/documents/upload",
            data={"doc_type": "COA"},
            files=[("files", (filename, content.encode("utf-8"), "text/plain"))],
        )
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["results"][0]["document_id"]

    def test_snapshot_api_and_xlsx_date_selection_volumes_and_all_specs(self):
        with self.TestClient(self.app) as c:
            # 1. Seed physical gauges on 2026-10-31
            r = c.post("/api/gauges/batch", json={
                "gauge_date": "2026-10-31",
                "entries": [
                    {"tank_id": "200-3", "gauged_bbl": 120000.0, "notes": "Oct ME"},
                    {"tank_id": "100-14", "gauged_bbl": 65000.0, "notes": "Oct ME"},
                    {"tank_id": "30-1", "gauged_bbl": 20000.0, "notes": "Oct ME"},
                ],
            })
            self.assertEqual(r.status_code, 200, r.text)

            # 2. Firm receipt into 200-3 on 2026-11-05 (+30,000 bbl actual)
            m1 = c.post("/api/movements", json={
                "move_date": "2026-11-05",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "description": "Firm receipt into 200-3",
            }).json()
            c.post(f"/api/movements/{m1['id']}/tank-legs", json={
                "tank_id": "200-3", "planned_bbl": 30000, "actual_bbl": 30000,
            })

            # 3. Potential receipt into 200-3 on 2026-11-12 (+25,000 bbl potential)
            m2 = c.post("/api/movements", json={
                "move_date": "2026-11-12",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "is_potential": True,
                "description": "Potential receipt into 200-3",
            }).json()
            c.post(f"/api/movements/{m2['id']}/tank-legs", json={
                "tank_id": "200-3", "planned_bbl": 25000,
            })

            # 4. Future firm discharge out of 100-14 on 2026-11-20 (-15,000 bbl)
            m3 = c.post("/api/movements", json={
                "move_date": "2026-11-20",
                "movement_type": "VESSEL",
                "location": "BOSTCO",
                "description": "Planned load out of 100-14",
            }).json()
            c.post(f"/api/movements/{m3['id']}/tank-legs", json={
                "tank_id": "100-14", "planned_bbl": -15000,
            })

            # 5. File TWO COAs for Tank 200-3 (Oct 20 and Nov 10) and ONE COA for Tank 100-14 (Nov 02)
            doc_2003_old = self._upload_dummy_coa(c, "COA_200-3_Oct20.txt", "Tank 200-3 Oct 20 COA")
            r = c.post("/api/coas", json={
                "document_id": doc_2003_old,
                "tank_id": "200-3",
                "sample_date": "2026-10-20",
                "lab": "AMSPEC",
                "notes": "October composite",
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "12.5", "unit": "°API"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.41", "unit": "wt%"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "280.0", "unit": "cSt"},
                ],
            })
            self.assertEqual(r.status_code, 200, r.text)

            doc_2003_new = self._upload_dummy_coa(c, "COA_200-3_Nov10.txt", "Tank 200-3 Nov 10 COA")
            r = c.post("/api/coas", json={
                "document_id": doc_2003_new,
                "tank_id": "200-3",
                "sample_date": "2026-11-10",
                "lab": "INTERTEK",
                "notes": "=SUM(1,2) composite note",
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "11.7", "unit": "°API"},
                    {"key": "density", "label": "Density @ 15°C", "value": "987.6", "unit": "kg/m³"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "312.4", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.47", "unit": "wt%"},
                    {"key": "flash", "label": "Flash point", "value": ">200", "unit": "°F"},
                    {"key": "pour", "label": "Pour point", "value": "45", "unit": "°F"},
                    {"key": "cloud", "label": "Cloud point", "value": "18", "unit": "°C"},
                    {"key": "aluminium", "label": "Aluminium", "value": "12", "unit": "mg/kg"},
                    {"key": "silicon", "label": "Silicon", "value": "15", "unit": "mg/kg"},
                    {"key": "vanadium", "label": "Vanadium", "value": "42", "unit": "mg/kg"},
                    {"key": "h2s", "label": "H2S", "value": "<0.50", "unit": "ppm"},
                    {"key": "sbn", "label": "Solubility Blending Number (SBN)", "value": "88.5", "unit": ""},
                    {"key": "organic_chlorides", "label": "Organic Chlorides", "value": "1.2", "unit": "mg/kg"},
                    {"key": "tsp", "label": "TSP (potential total sediment)", "value": "0.03", "unit": "wt%",
                     "method": "ISO 10307-2", "procedure": "Procedure A", "sample_id": "S-1", "coa_revision": "R1"},
                    {"key": "tsp", "label": "TSP (potential total sediment)", "value": "0.04", "unit": "wt%",
                     "method": "ASTM D4870", "procedure": "Thermal", "sample_id": "S-2", "coa_revision": "R1"},
                    {"key": "x_styrene", "label": "Styrene (D7845)", "value": "14", "unit": "mg/kg"},
                ],
            })
            self.assertEqual(r.status_code, 200, r.text)

            doc_10014 = self._upload_dummy_coa(c, "COA_100-14_Nov02.txt", "Tank 100-14 Nov 02 COA")
            r = c.post("/api/coas", json={
                "document_id": doc_10014,
                "tank_id": "100-14",
                "sample_date": "2026-11-02",
                "lab": "NMK",
                "specs": [
                    {"key": "sg", "label": "Specific gravity", "value": "0.9944", "unit": ""},
                    {"key": "sulfur", "label": "Sulfur", "value": "2.94", "unit": "wt%"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "372.5", "unit": "cSt"},
                    {"key": "tsp", "label": "TSP (potential total sediment)", "value": "<0.01", "unit": "wt%",
                     "method": "ISO 10307-2", "sample_id": "HS-COMP"},
                ],
            })
            self.assertEqual(r.status_code, 200, r.text)

            # ---- Check invalid date returns 400
            bad = c.get("/api/projection/snapshot?on=2026-99-99")
            self.assertEqual(bad.status_code, 400)
            bad_x = c.get("/api/projection/snapshot.xlsx?on=not-a-date")
            self.assertEqual(bad_x.status_code, 400)

            # ---- Check historical snapshot on 2026-10-31 (gauge date):
            # Must pick Oct 20 COA for 200-3 (NOT Nov 10) and NO COA for 100-14 (sampled Nov 02)
            s_oct31 = c.get("/api/projection/snapshot?on=2026-10-31").json()
            self.assertEqual(s_oct31["as_of_date"], "2026-10-31")
            self.assertFalse(s_oct31["is_future"])
            by_id = {tk["id"]: tk for tk in s_oct31["tanks"]}
            self.assertEqual(by_id["200-3"]["volume_bbl"], 120000.0)
            self.assertTrue(by_id["200-3"]["gauged_on_date"])
            self.assertEqual(by_id["200-3"]["volume_basis"], "Physical gauge (on date)")
            self.assertEqual(by_id["200-3"]["coa"]["sample_date"], "2026-10-20")
            self.assertEqual(by_id["200-3"]["coa"]["age_days"], 11)
            self.assertEqual(by_id["200-3"]["coa"]["spec_map"]["sulfur"], "0.41")
            self.assertIsNone(by_id["100-14"]["coa"])  # Nov 02 COA is in the future relative to Oct 31
            self.assertEqual(s_oct31["totals"]["tanks_with_coa"], 1)

            # ---- Check snapshot on 2026-11-16 with include_potential=True vs False
            s_nov16 = c.get("/api/projection/snapshot?on=2026-11-16&include_potential=true").json()
            b16 = {tk["id"]: tk for tk in s_nov16["tanks"]}
            # 120k gauge + 30k firm + 25k potential = 175k
            self.assertEqual(b16["200-3"]["volume_bbl"], 175000.0)
            self.assertEqual(b16["200-3"]["firm_bbl"], 150000.0)
            self.assertEqual(b16["200-3"]["last_gauge_date"], "2026-10-31")
            self.assertEqual(b16["200-3"]["last_gauge_bbl"], 120000.0)
            self.assertEqual(b16["200-3"]["coa"]["sample_date"], "2026-11-10")
            self.assertEqual(b16["200-3"]["coa"]["filename"], "COA_200-3_Nov10.txt")
            # Potential 25k receipt on Nov 12 came after Nov 10 sample
            self.assertEqual(b16["200-3"]["coa"]["received_since"]["total_bbl"], 25000.0)
            self.assertEqual(b16["200-3"]["coa"]["received_since"]["firm_bbl"], 0.0)
            self.assertEqual(b16["200-3"]["coa"]["alsi_effective"], 27.0)  # 12 Al + 15 Si
            self.assertEqual(b16["200-3"]["coa"]["metals_total"], 69.0)    # 42 V + 27 Al+Si
            self.assertIsNotNone(b16["200-3"]["est_mass_mt"])
            # Tank 100-14 derived API from SG 0.9944 (~10.8)
            self.assertAlmostEqual(b16["100-14"]["coa"]["api"], 10.8, places=1)
            self.assertEqual(b16["100-14"]["coa"]["sg"], 0.9944)
            self.assertEqual(s_nov16["totals"]["tanks_with_coa"], 2)

            s_nov16_firm = c.get("/api/projection/snapshot?on=2026-11-16&include_potential=false").json()
            b16_firm = {tk["id"]: tk for tk in s_nov16_firm["tanks"]}
            self.assertEqual(b16_firm["200-3"]["volume_bbl"], 150000.0)
            self.assertEqual(b16_firm["200-3"]["coa"]["received_since"]["total_bbl"], 0.0)

            # ---- Check future snapshot on 2026-11-22 (after -15k load out of 100-14 on Nov 20)
            s_fut = c.get("/api/projection/snapshot?on=2026-11-22").json()
            self.assertTrue(s_fut["is_future"])
            bfut = {tk["id"]: tk for tk in s_fut["tanks"]}
            self.assertEqual(bfut["100-14"]["volume_bbl"], 50000.0)
            self.assertIn("Projected", bfut["100-14"]["volume_basis"])

            # ---- Download .xlsx on 2026-11-16 and inspect all 3 sheets thoroughly
            resp = c.get("/api/projection/snapshot.xlsx?on=2026-11-16&include_potential=true")
            self.assertEqual(resp.status_code, 200)
            self.assertIn("Tank_Snapshot_2026-11-16.xlsx", resp.headers.get("content-disposition", ""))
            wb = load_workbook(BytesIO(resp.content))
            self.assertEqual(wb.sheetnames, ["Tank Snapshot", "Specs Matrix", "All COA Readings"])

            # Verify unlocked workbook
            for sheet in wb.worksheets:
                self.assertFalse(sheet.protection.sheet)

            # Sheet 1: Tank Snapshot
            ws1 = wb["Tank Snapshot"]
            headers = [ws1.cell(4, ci).value for ci in range(1, ws1.max_column + 1)]
            col = {h: i + 1 for i, h in enumerate(headers)}
            self.assertIn("Volume (bbl)", col)
            self.assertIn("Firm Volume (bbl)", col)
            self.assertIn("API (°API)", col)
            self.assertIn("SG (60/60°F)", col)
            self.assertIn("Al+Si (ppm)", col)
            self.assertIn("Al (ppm)", col)
            self.assertIn("Si (ppm)", col)
            self.assertIn("Flash (°F)", col)
            self.assertIn("Flash (°C)", col)
            self.assertIn("Cloud (°F)", col)
            self.assertIn("Cloud (°C)", col)
            self.assertIn("Solubility Blending Number (SBN)", col)
            self.assertIn("Organic Chlorides (mg/kg)", col)
            self.assertIn("Styrene (D7845) (mg/kg)", col)

            rows_by_tank = {}
            for r_idx in range(5, ws1.max_row + 1):
                tid = ws1.cell(r_idx, 1).value
                if tid:
                    rows_by_tank[tid] = r_idx

            r2003 = rows_by_tank["200-3"]
            self.assertEqual(ws1.cell(r2003, col["Volume (bbl)"]).value, 175000.0)
            self.assertEqual(ws1.cell(r2003, col["Firm Volume (bbl)"]).value, 150000.0)
            self.assertEqual(ws1.cell(r2003, col["COA File"]).value, "COA_200-3_Nov10.txt")
            self.assertEqual(ws1.cell(r2003, col["API (°API)"]).value, 11.7)
            self.assertEqual(ws1.cell(r2003, col["Sulfur (wt%)"]).value, 0.47)
            self.assertEqual(ws1.cell(r2003, col["Al+Si (ppm)"]).value, 27.0)
            self.assertEqual(ws1.cell(r2003, col["Flash (°F)"]).value, ">200")
            self.assertEqual(ws1.cell(r2003, col["Flash (°C)"]).value, ">93.3")
            self.assertEqual(ws1.cell(r2003, col["Cloud (°C)"]).value, 18.0)
            self.assertEqual(ws1.cell(r2003, col["Cloud (°F)"]).value, 64.4)
            self.assertEqual(ws1.cell(r2003, col["H2S liq (ppm)"]).value, "<0.50")
            self.assertEqual(ws1.cell(r2003, col["Solubility Blending Number (SBN)"]).value, 88.5)
            self.assertEqual(ws1.cell(r2003, col["Organic Chlorides (mg/kg)"]).value, 1.2)
            self.assertEqual(ws1.cell(r2003, col["Styrene (D7845) (mg/kg)"]).value, 14.0)
            # Multiple TSP readings flagged clearly on Tank Snapshot
            tsp_hdr = next(h for h in headers if "(TSP)" in h)
            self.assertIn("Multiple readings", str(ws1.cell(r2003, col[tsp_hdr]).value))

            r10014 = rows_by_tank["100-14"]
            self.assertEqual(ws1.cell(r10014, col[tsp_hdr]).value, "<0.01")
            self.assertAlmostEqual(ws1.cell(r10014, col["API (°API)"]).value, 10.8, places=1)

            # Summary rows present
            self.assertIn("LSFO Total", rows_by_tank)
            self.assertIn("HSFO Total", rows_by_tank)
            self.assertIn("All Tanks Total", rows_by_tank)

            # Sheet 2: Specs Matrix
            ws2 = wb["Specs Matrix"]
            mat_headers = [ws2.cell(4, ci).value for ci in range(1, ws2.max_column + 1)]
            self.assertIn("200-3 (LSFO)", mat_headers)
            self.assertIn("100-14 (HSFO)", mat_headers)
            col_2003_m = mat_headers.index("200-3 (LSFO)") + 1
            prop_rows = {ws2.cell(r_i, 1).value: r_i for r_i in range(5, ws2.max_row + 1) if ws2.cell(r_i, 1).value}
            self.assertIn("Styrene (D7845)", prop_rows)
            self.assertEqual(ws2.cell(prop_rows["Styrene (D7845)"], 2).value, "mg/kg")
            self.assertEqual(ws2.cell(prop_rows["Styrene (D7845)"], col_2003_m).value, 14.0)
            self.assertIn("Solubility Blending Number (SBN)", prop_rows)
            self.assertIsNone(ws2.cell(prop_rows["Solubility Blending Number (SBN)"], 2).value)
            self.assertEqual(ws2.cell(prop_rows["Solubility Blending Number (SBN)"], col_2003_m).value, 88.5)
            # Formula injection safety on COA Notes starting with '='
            notes_cell = ws2.cell(prop_rows["COA Notes"], col_2003_m)
            self.assertEqual(notes_cell.value, "=SUM(1,2) composite note")
            self.assertEqual(notes_cell.data_type, "s")

            # Sheet 3: All COA Readings contains BOTH TSP readings for 200-3 with full metadata
            ws3 = wb["All COA Readings"]
            r3_headers = [ws3.cell(1, ci).value for ci in range(1, ws3.max_column + 1)]
            c3 = {h: i + 1 for i, h in enumerate(r3_headers)}
            tsp_rows_2003 = [
                {
                    "value": ws3.cell(ri, c3["Value"]).value,
                    "method": ws3.cell(ri, c3["Method"]).value,
                    "sample_id": ws3.cell(ri, c3["Sample ID"]).value,
                    "rev": ws3.cell(ri, c3["COA Revision"]).value,
                }
                for ri in range(2, ws3.max_row + 1)
                if ws3.cell(ri, c3["Tank"]).value == "200-3" and ws3.cell(ri, c3["Spec Key"]).value == "tsp"
            ]
            self.assertEqual(len(tsp_rows_2003), 2)
            self.assertEqual({x["method"] for x in tsp_rows_2003}, {"ISO 10307-2", "ASTM D4870"})
            self.assertEqual({x["sample_id"] for x in tsp_rows_2003}, {"S-1", "S-2"})

            # Firm-only filename check
            resp_firm = c.get("/api/projection/snapshot.xlsx?on=2026-11-16&include_potential=false")
            self.assertEqual(resp_firm.status_code, 200)
            self.assertIn("Tank_Snapshot_2026-11-16_Firm.xlsx", resp_firm.headers.get("content-disposition", ""))


if __name__ == "__main__":
    unittest.main()
