"""Per-delivery Cargo / Parcel objects (vessel, barge, rail, truck & transfer), cargo COA reading + manual entry,
MT deal API offers, and the analyst Cargo & Parcel Quality Tracking Sheet (.xlsx) export (e.g. Marathon turnaround barges).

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
                "Cargo / Parcel", "API (°API)", "Visc 50°C (cSt)", "Sulfur (wt%)",
                "MCR (wt%)", "Metals Total (ppm)", "V (ppm)", "Ni (ppm)", "Al+Si (ppm)",
            ):
                self.assertIn(expected_col, col_of)

            barge_order = [ws.cell(r, col_of["Cargo / Parcel"]).value for r in (9, 10, 11)]
            self.assertEqual(barge_order, ["HIGMAN 401", "KIRBY 28150", "KIRBY 28154"])

            # MCR trend across turnaround rows is written as real floats (16.4 -> 15.2 -> 13.8)
            mcr_trend = [ws.cell(r, col_of["MCR (wt%)"]).value for r in (9, 10, 11)]
            self.assertEqual(mcr_trend, [16.4, 15.2, 13.8])
            # Censored H2S (<0.50) stays a text limit rather than a misleading zero
            self.assertEqual(ws.cell(10, col_of["H2S liq (ppm)"]).value, "<0.50")
            # Weighted average row (Row 4) has numeric MCR average 15.13
            self.assertAlmostEqual(ws.cell(4, col_of["MCR (wt%)"]).value, 15.13, places=2)

            # Main Scylla team snapshot workbook also carries the "Cargo & Parcel COAs" sheet with all 4 units
            with db.session() as conn:
                snap = export_xlsx.build_workbook(conn)
            self.assertIn("Cargo & Parcel COAs", snap.sheetnames)
            self.assertEqual(snap["Cargo & Parcel COAs"].max_row, 5)  # header + 4 units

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

    def test_4_real_world_lab_coa_formats_and_multi_barge_composite_split(self):
        from datetime import date
        today = date(2026, 11, 23)

        # 1. AmSpec 2-barge composite ("Vessel / Object: Kirby Inland Marine - KIRBY 27771 (1233326)...",
        #    single-line °C flash/pour, both IP 570 liquid H2S and ASTM D5705 vapor H2S, chlorides, nitrogen, copper)
        amspec_barge = """AmSpec LLC - Destrehan, LA
Vessel / Object: Kirby Inland Marine - KIRBY 27771 (1233326), Kirby Inland Marine - KIRBY 29701B
(1116749)
Sample Date: Nov 7, 2026
ASTM D4052 API Gravity @ 60 °F 21.5 °API
ASTM D4052 Density @ 15 °C 924.2 kg/m3
ASTM D445 Kinematic Viscosity @ 50 °C 156.1 cSt
ASTM D4294 Sulfur 0.322 wt%
ASTM D93B Flash Point (Fuel Oil) > 110.0 °C
ASTM D97 Pour Point 0 °C
ASTM D95 Water % (V/V) < 0.05 % v/v
ASTM D611 Aniline Point 96.9 °C
IP 570 Hydrogen Sulfide < 0.40 mg/kg
ASTM D5705 Hydrogen Sulfide in Vapor Phase < 5 ppm v/v
ASTM D4530 Micro Carbon Residue 2.93 wt%
IP 501 Vanadium 1.9 mg/kg
IP 501 Sodium 1.7 mg/kg
IP 501 Aluminium < 1 mg/kg
IP 501 Silicon < 1 mg/kg
IP 501 Calcium < 3 mg/kg
IP 501 Nickel 4.2 mg/kg
IP 501 Iron 6.2 mg/kg
IP 501 Copper < 1 ppmw
ASTM D4929B Organic Halogens as Chloride < 2 mg/kg
ASTM D5762 Nitrogen 2,300 ppmw
"""
        r1 = coa.propose_unit("170-26-08268_KIRBY 27771_29701B_COA.pdf", amspec_barge, [], today)
        self.assertEqual((r1["unit_type"], r1["unit_name"], r1["unit_names"], r1["sample_date"], r1["lab"]),
                         ("BARGE", "KIRBY 27771 / KIRBY 29701B", ["KIRBY 27771", "KIRBY 29701B"], "2026-11-07", "AMSPEC"))
        s1 = {x["key"]: (x["value"], x["unit"]) for x in r1["specs"]}
        self.assertEqual(s1["flash"], (">110.0", "°C"))
        self.assertEqual(s1["pour"], ("0", "°C"))
        self.assertEqual(s1["h2s"], ("<0.40", "mg/kg"))
        self.assertEqual(s1["h2s_vapor"], ("<5", "ppm"))
        self.assertEqual(s1["organic_chlorides"], ("<2", "mg/kg"))
        self.assertNotIn("chlorides", s1)  # D4929 is not a total-chloride test
        self.assertEqual(s1["nitrogen"], ("2300", "mg/kg"))
        # Censored non-detect metals (<1, <3) are NOT summed into metals_total
        self.assertEqual(coa.metals_breakdown(r1["specs"])["metals_total"], 14.0)

        # 2. AmSpec ocean vessel ("Vessel / Object: ADVANTAGE PIONEER (9577070)", "(calc)" pour point, potassium & chlorides)
        amspec_vessel = """AmSpec LLC - Freeport, TX
Vessel / Object: ADVANTAGE PIONEER (9577070)
Sample Date: 11/12/2026
ASTM D4052 API Gravity 14.7 °API
ASTM D445 Kinematic Viscosity @ 50°C 58.00 cSt
ASTM D4294 Sulfur Content 3.56 wt%
ASTM D93B Flash Point, PMCC
Flash Point 54.5 °C
ASTM D97 Pour Point 5.0 °F (calc)
IP 501 Vanadium 130 ppmw
IP 501 Aluminum + Silicon 34 ppmw
ASTM D5185 Potassium Content 7.000 ppmw
ASTM D4929 Organic Chloride Concentration 8.3 ppmw
"""
        r2 = coa.propose_unit("Advantage Pioneer Composite CoA.pdf", amspec_vessel, [], today)
        self.assertEqual((r2["unit_type"], r2["unit_name"], r2["sample_date"]), ("VESSEL", "ADVANTAGE PIONEER", "2026-11-12"))
        s2 = {x["key"]: (x["value"], x["unit"]) for x in r2["specs"]}
        self.assertEqual(s2["flash"], ("54.5", "°C"))
        self.assertEqual(s2["pour"], ("5.0", "°F"))
        self.assertEqual(s2["potassium"], ("7.000", "mg/kg"))
        self.assertEqual(s2["organic_chlorides"], ("8.3", "mg/kg"))

        # 3. Bureau Veritas 2-barge Marathon HSFO ("MMLP 327 / MMLP 328", 6-line split mm / ²/ / s cell for Viscosity)
        bv_barge = """Bureau Veritas Commodities and Trade Inc.
Date Sampled
20-Nov-2026
Barge MMLP 327
Barge MMLP 328
MMLP 327 / MMLP 328 Composite After Loading
API Gravity at 60°F
ASTM D4052
°API
8.3
Kinematic Viscosity at 50°C
**
ASTM D445
mm
²/
s
527.2
Sulfur Content
ASTM D4294
wt%
1.67
Micro Carbon Residue
ASTM D4530
wt%
21.5
Aluminum + Silicon
IP 501
mg/kg
81
Hydrogen Sulfide in Vapor Phase
ASTM D5705
ppm v/v
7
"""
        r3 = coa.propose_unit("COA_MMLP 327+328_GB-1531.PDF", bv_barge, [], today)
        self.assertEqual((r3["unit_type"], r3["unit_name"], r3["unit_names"], r3["sample_date"], r3["lab"]),
                         ("BARGE", "MMLP 327 / MMLP 328", ["MMLP 327", "MMLP 328"], "2026-11-20", "BUREAU VERITAS"))
        s3 = {x["key"]: (x["value"], x["unit"]) for x in r3["specs"]}
        self.assertEqual(s3["visc50"], ("527.2", "cSt"))
        self.assertEqual(s3["carbon"], ("21.5", "wt%"))
        self.assertEqual(s3["h2s_vapor"], ("7", "ppm"))

        # 4. Camin Cargo 2-barge ("VESSEL\n:\nWEB - 222 & 224", date before "Sampled at", dual Sulfur 3123 mg/kg + 0.312 Mass %,
        #    trailing '0' status column, dual temp "@ 50 °C / 122 °F", and multi-line "H2S\nAfter Load\nSample N° :\n7" banner)
        camin_barge = """CERTIFICATE OF ANALYSIS
VESSEL
:
WEB - 222 & 224
29
-OCT-
2026
Sampled at
22:30
www.camincargo.com
ASTM D4052
API Gravity @ 60°F
27.8
°API
0
ASTM D445
Viscosity @ 50 °C / 122 °F
31.90
cSt
0
ASTM D4294
Sulfur
3123
mg/kg(ppm)
0
ASTM D4294
Sulfur
0.312
Mass %
0
H2S
After Load
Sample N° :
7
ASTM D5705
Hydrogen Sulfide in Vapor (60°C / 140°F)
<5
ppm vol.
0
"""
        r4 = coa.propose_unit("3330499 - Final COA - web 222 224.pdf", camin_barge, [], today)
        self.assertEqual((r4["unit_type"], r4["unit_name"], r4["unit_names"], r4["sample_date"], r4["lab"]),
                         ("BARGE", "WEB 222 / WEB 224", ["WEB 222", "WEB 224"], "2026-10-29", "CAMIN"))
        s4 = {x["key"]: (x["value"], x["unit"]) for x in r4["specs"]}
        self.assertEqual(s4["visc50"], ("31.90", "cSt"))
        self.assertEqual(s4["sulfur"], ("0.312", "wt%"))
        self.assertNotIn("h2s", s4)  # Sample N° : 7 banner is ignored
        self.assertEqual(s4["h2s_vapor"], ("<5", "ppm"))

        # 5. Camin Colombia ocean vessel ("REFERENCE NO. : 195009924 MT CECH MOVEMENT : Load",
        #    "VESSEL : CECH SAMPLING DATE : 11-Nov-2026 00:00", unicode superscripts ⁽⁵⁾, trailing '0' status column)
        camin_vessel = """Camin Cargo Control
REFERENCE NO. : 195009924 MT CECH MOVEMENT : Load
VESSEL : CECH SAMPLING DATE : 11-Nov-2026 00:00
⁽⁵⁾ ASTM D4052 API Gravity @ 60°F °API 13.0 0
⁽¹¹⁾ ASTM D93 Flash Point PMCC °C 73.0 0
⁽12⁾ ASTM D97 Pour Point °C -9 0
ISO 8217 CCAI 833 0
"""
        r5 = coa.propose_unit("CoA Vessel Composite - CECH.pdf", camin_vessel, [], today)
        self.assertEqual((r5["unit_type"], r5["unit_name"], r5["sample_date"]), ("VESSEL", "MT CECH", "2026-11-11"))
        s5 = {x["key"]: (x["value"], x["unit"]) for x in r5["specs"]}
        self.assertEqual(s5["api"], ("13.0", "°API"))
        self.assertEqual(s5["flash"], ("73.0", "°C"))
        self.assertEqual(s5["pour"], ("-9", "°C"))
        self.assertEqual(s5["ccai"], ("833", ""))

        # 6. Intertek 2-barge ("EMS 3031/3032 Composite After Load", "Gonzales, Louisiana" city, "Vessel/Sample Point: 2026-GONZ-...",
        #    "Sample Representing: 08-Oct-2026", full "Calculated Carbon Aromaticity Index")
        intertek_barge = """Intertek Caleb Brett - Gonzales, Louisiana
EMS 3031/3032 Composite After Load
Vessel/Sample Point: 2026-GONZ-001336-005
Sample Representing: 08-Oct-2026
API Gravity ASTM D4052 °API 21.4
Kinematic Viscosity @ 50°C ASTM D445 cSt 154.3
Sulfur ASTM D4294 mass% 0.345
Flash Point PMCC ASTM D93 Proc B °C >110.0
Calculated Carbon Aromaticity Index ISO 8217 796
"""
        r6 = coa.propose_unit("26-001336-005 US200-0066729 LSFO Gunvor.pdf", intertek_barge, [], today)
        self.assertEqual((r6["unit_type"], r6["unit_name"], r6["unit_names"], r6["sample_date"], r6["lab"]),
                         ("BARGE", "EMS 3031 / EMS 3032", ["EMS 3031", "EMS 3032"], "2026-10-08", "INTERTEK"))
        s6 = {x["key"]: (x["value"], x["unit"]) for x in r6["specs"]}
        self.assertEqual(s6["ccai"], ("796", ""))

        # 7. NMK Resources ASTM D-7845 2-column GC-MS chemical contaminants certificate (captures positive detections, skips <50)
        nmk_gcms = """CERTIFICATE OF ANALYSIS
Date Sampled:
Date Reported:
Vessel / Tank:
Client:
10/31/26
11/01/26
Submitted
Amspec
Rev. 05/01/20
www.nmkresources.com
Method: ASTM D-7845
Benzene mg/kg 92
Toluene mg/kg <50
Naphthalene mg/kg 4785
2-Phenylethanol mg/kg 1610
"""
        r7 = coa.propose_unit("F 004-26-01341-COA-Amspec-Submitted Sample.pdf", nmk_gcms, [], today)
        self.assertEqual((r7["sample_date"], r7["lab"], r7["unit_name"]), ("2026-10-31", "NMK", None))
        s7 = {x["key"]: (x["value"], x["unit"]) for x in r7["specs"]}
        self.assertEqual(s7, {
            "x_benzene": ("92", "mg/kg"),
            "x_naphthalene": ("4785", "mg/kg"),
            "x_2_phenylethanol": ("1610", "mg/kg"),
        })

        # Multi-barge composite save via API: updates pre-seeded barges ("MMLP 327", "MMLP 328") in one atomic POST
        with self.TestClient(self.app) as c:
            mv = c.post("/api/movements", json={
                "move_date": "2026-11-20",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "transport": "MMLP 327 / MMLP 328",
                "description": "Marathon Galveston Bay HSFO",
            }).json()
            mid = mv["id"]
            c.post(f"/api/movements/{mid}/units/from-transport")
            res = c.post(f"/api/movements/{mid}/units", json={
                "unit_type": "BARGE",
                "names": r3["unit_names"],
                "volume_bbl": 60000,
                "sample_date": "2026-11-15",
                "lab": r3["lab"],
                "specs": r3["specs"],
            })
            self.assertEqual(res.status_code, 200, res.text)
            units = res.json()["delivery_units"]
            self.assertEqual([(u["name"], u["volume_bbl"], u["api"]) for u in units], [
                ("MMLP 327", 30000.0, 8.3),
                ("MMLP 328", 30000.0, 8.3),
            ])

    def test_5_manually_adjust_linked_movement_for_unit_and_shore_tank_coas(self):
        with self.TestClient(self.app) as c:
            m_wrong = c.post("/api/movements", json={
                "move_date": "2026-11-14",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "description": "Initial wrong delivery",
            }).json()
            m_right = c.post("/api/movements", json={
                "move_date": "2026-11-15",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "description": "Actual target delivery",
            }).json()

            # 1) Upload COA onto m_wrong and file a barge unit there
            up = c.post(
                "/api/documents/upload",
                data={"movement_id": str(m_wrong["id"]), "doc_type": "COA"},
                files=[("files", ("COA_WEB_222.txt", MARATHON_BARGE_COA.encode("utf-8"), "text/plain"))],
            ).json()["results"][0]
            doc_id = up["document_id"]
            created = c.post(f"/api/movements/{m_wrong['id']}/units", json={
                "unit_type": "BARGE",
                "name": "WEB 222",
                "volume_bbl": 30000,
                "sample_date": "2026-11-10",
                "lab": "CAMIN",
                "document_id": doc_id,
                "specs": [{"label": "API", "value": "27.8"}, {"label": "Sulfur", "value": "0.312"}],
            }).json()
            uid = created["delivery_units"][0]["id"]
            self.assertEqual(created["transport"], "WEB 222")

            # Manually adjust linked movement from m_wrong -> m_right via PUT /api/delivery-units/{uid}
            moved = c.put(f"/api/delivery-units/{uid}", json={
                "movement_id": m_right["id"],
                "unit_type": "BARGE",
                "name": "WEB 222",
                "volume_bbl": 30000,
                "sample_date": "2026-11-10",
                "lab": "CAMIN",
                "document_id": doc_id,
                "specs": [{"label": "API", "value": "27.8"}, {"label": "Sulfur", "value": "0.312"}],
            })
            self.assertEqual(moved.status_code, 200, moved.text)
            right_detail = moved.json()
            wrong_detail = c.get(f"/api/movements/{m_wrong['id']}").json()
            self.assertEqual([u["name"] for u in right_detail["delivery_units"]], ["WEB 222"])
            self.assertEqual(right_detail["transport"], "WEB 222")
            self.assertEqual(wrong_detail["delivery_units"], [])
            self.assertIsNone(wrong_detail["transport"])
            # Linked COA document moved cleanly to m_right as well
            self.assertEqual([d["id"] for d in right_detail["documents"]], [doc_id])
            self.assertEqual(wrong_detail["documents"], [])

            # 2) Shore tank COA: link to m_right, switch to m_wrong, and unlink back to None via POST /api/coas
            up_tank = c.post(
                "/api/documents/upload",
                data={"doc_type": "COA"},
                files=[("files", ("Tank_100-14_COA.txt", MARATHON_BARGE_COA.encode("utf-8"), "text/plain"))],
            ).json()["results"][0]
            tank_doc_id = up_tank["document_id"]
            read_resp = c.get(f"/api/coas/read/{tank_doc_id}").json()
            self.assertTrue(any(mv["id"] == m_right["id"] for mv in read_resp["movements"]))

            saved_linked = c.post("/api/coas", json={
                "document_id": tank_doc_id,
                "tank_id": "100-14",
                "movement_id": m_right["id"],
                "sample_date": "2026-11-10",
                "lab": "AMSPEC",
                "specs": [{"label": "API gravity", "value": "10.8"}],
            }).json()
            self.assertEqual((saved_linked["movement_id"], saved_linked["move_code"]), (m_right["id"], m_right["move_code"]))

            saved_switched = c.post("/api/coas", json={
                "document_id": tank_doc_id,
                "tank_id": "100-14",
                "movement_id": m_wrong["id"],
                "sample_date": "2026-11-10",
                "lab": "AMSPEC",
                "specs": [{"label": "API gravity", "value": "10.8"}],
            }).json()
            self.assertEqual((saved_switched["movement_id"], saved_switched["move_code"]), (m_wrong["id"], m_wrong["move_code"]))

            saved_unlinked = c.post("/api/coas", json={
                "document_id": tank_doc_id,
                "tank_id": "100-14",
                "movement_id": None,
                "sample_date": "2026-11-10",
                "lab": "AMSPEC",
                "specs": [{"label": "API gravity", "value": "10.8"}],
            }).json()
            self.assertIsNone(saved_unlinked["movement_id"])
            self.assertIsNone(saved_unlinked["move_code"])

    def test_6_copy_coa_pdf_to_windows_clipboard_for_outlook(self):
        import ctypes
        from ctypes import wintypes
        from unittest import mock
        from app import vault

        captured: list[list[Path]] = []
        with mock.patch.object(vault, "_clipboard_writer", side_effect=lambda paths: captured.append(list(paths))):
            with self.TestClient(self.app) as c:
                m = c.post("/api/movements", json={
                    "move_date": "2026-11-15",
                    "movement_type": "BARGE",
                    "location": "BOSTCO",
                    "description": "Clipboard COA test",
                }).json()
                pdf_bytes = b"%PDF-1.4\n%Mock COA PDF\n%%EOF\n"
                up1 = c.post(
                    "/api/documents/upload",
                    data={"movement_id": str(m["id"]), "doc_type": "COA"},
                    files=[("files", ("COA_KIRBY_27771.pdf", pdf_bytes, "application/pdf"))],
                ).json()["results"][0]
                doc_id = up1["document_id"]

                # Copy endpoint succeeds without marking DB dirty and hands the exact PDF path to the clipboard writer
                r_copy = c.post(f"/api/documents/{doc_id}/copy")
                self.assertEqual(r_copy.status_code, 200, r_copy.text)
                self.assertEqual(r_copy.json(), {"ok": True, "filename": "COA_KIRBY_27771.pdf"})
                self.assertEqual(len(captured), 1)
                copied_path = captured[0][0]
                self.assertTrue(copied_path.is_file())
                self.assertEqual(copied_path.name, "COA_KIRBY_27771.pdf")

                # If a second distinct PDF with the same filename gets stored as "COA_KIRBY_27771 (2).pdf",
                # copy_file_to_clipboard stages it under the clean original filename for Outlook attachment.
                up2 = c.post(
                    "/api/documents/upload",
                    data={"movement_id": str(m["id"]), "doc_type": "COA"},
                    files=[("files", ("COA_KIRBY_27771.pdf", pdf_bytes + b"%v2\n", "application/pdf"))],
                ).json()["results"][0]
                r_copy2 = c.post(f"/api/documents/{up2['document_id']}/copy")
                self.assertEqual(r_copy2.status_code, 200, r_copy2.text)
                self.assertEqual(r_copy2.json()["filename"], "COA_KIRBY_27771.pdf")
                self.assertEqual(captured[-1][0].name, "COA_KIRBY_27771.pdf")
                self.assertEqual(captured[-1][0].read_bytes(), pdf_bytes + b"%v2\n")

                # Verify Windows shell32 DragQueryFileW decodes our CF_HDROP DROPFILES payload cleanly on Win32
                if sys.platform == "win32":
                    drop_bytes = vault._build_dropfiles_bytes([copied_path])
                    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
                    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
                    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
                    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
                    kernel32.GlobalLock.restype = wintypes.LPVOID
                    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
                    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
                    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
                    shell32.DragQueryFileW.restype = wintypes.UINT

                    hmem = kernel32.GlobalAlloc(0x0042, len(drop_bytes))
                    try:
                        ptr = kernel32.GlobalLock(hmem)
                        ctypes.memmove(ptr, drop_bytes, len(drop_bytes))
                        kernel32.GlobalUnlock(hmem)
                        count = shell32.DragQueryFileW(hmem, 0xFFFFFFFF, None, 0)
                        self.assertEqual(count, 1)
                        buf = ctypes.create_unicode_buffer(512)
                        shell32.DragQueryFileW(hmem, 0, buf, 512)
                        self.assertEqual(Path(buf.value), copied_path.resolve())
                    finally:
                        kernel32.GlobalFree(hmem)

    def test_7_dual_fahrenheit_celsius_parsing_composite_and_excel_columns(self):
        from io import BytesIO
        import openpyxl
        from app import coa

        # 1. temp_pair handles °F, °C, negative values, zero, inline units, and > / < censored limits
        t_f = coa.temp_pair("208", "°F")
        self.assertEqual((t_f["primary_unit"], t_f["alt_unit"], t_f["alt_text"]), ("°F", "°C", "97.8 °C"))
        self.assertAlmostEqual(t_f["c_num"], 97.78, places=2)
        self.assertAlmostEqual(t_f["f_num"], 208.0, places=2)

        t_c = coa.temp_pair("73.0", "°C")
        self.assertEqual((t_c["primary_unit"], t_c["alt_unit"], t_c["alt_text"]), ("°C", "°F", "163.4 °F"))

        t_censored = coa.temp_pair(">110.0", "°C")
        self.assertEqual((t_censored["prefix"], t_censored["primary_text"], t_censored["alt_text"]), (">", ">110.0 °C", ">230 °F"))

        t_neg_c = coa.temp_pair("-9", "c")
        self.assertEqual((t_neg_c["primary_text"], t_neg_c["alt_text"]), ("-9 °C", "15.8 °F"))

        t_neg_f = coa.temp_pair("5.0 °F", "")
        self.assertEqual((t_neg_f["primary_text"], t_neg_f["alt_text"]), ("5.0 °F", "-15 °C"))

        # 2. clean_specs normalizes typed temperature units ("f" -> "°F", inline "208 F" -> value="208", unit="°F")
        cleaned = coa.clean_specs([
            {"key": "flash", "value": "208 F", "unit": ""},
            {"key": "pour", "value": "-9", "unit": "c"},
            {"label": "Cloud Point", "value": "14", "unit": "deg F"},
            {"label": "Aniline Point", "value": "60", "unit": "C"},
        ])
        by_key = {s["key"]: (s["value"], s["unit"]) for s in cleaned}
        self.assertEqual(by_key, {
            "flash": ("208", "°F"),
            "pour": ("-9", "°C"),
            "cloud": ("14", "°F"),
            "aniline": ("60", "°C"),
        })

        # 3. composite_summary converts °C <-> °F before averaging (never mixes raw °C with raw °F!)
        #    Barge 1: Flash 73.0 °C (163.4 °F), Pour -9 °C (15.8 °F)
        #    Barge 2: Flash 208 °F (97.78 °C), Pour 41 °F (5.0 °C)
        #    Equal 25,000 bbl each -> avg Flash = 85.39 °C / 185.7 °F, avg Pour = -2.0 °C / 28.4 °F
        comp = coa.composite_summary([
            {
                "volume_bbl": 25000,
                "specs": [
                    {"key": "flash", "label": "Flash point", "value": "73.0", "unit": "°C"},
                    {"key": "pour", "label": "Pour point", "value": "-9", "unit": "°C"},
                ],
            },
            {
                "volume_bbl": 25000,
                "specs": [
                    {"key": "flash", "label": "Flash point", "value": "208", "unit": "°F"},
                    {"key": "pour", "label": "Pour point", "value": "41", "unit": "°F"},
                ],
            },
        ])
        self.assertAlmostEqual(comp["stats"]["flash"]["avg_c"], 85.4, places=1)
        self.assertAlmostEqual(comp["stats"]["flash"]["avg_f"], 185.7, places=1)
        self.assertAlmostEqual(comp["stats"]["pour"]["avg_c"], -2.0, places=1)
        self.assertAlmostEqual(comp["stats"]["pour"]["avg_f"], 28.4, places=1)

        # 4. Quality Tracking Excel export includes separate Flash (°F), Flash (°C), Pour (°F), Pour (°C) columns
        with self.TestClient(self.app) as c:
            mv = c.post("/api/movements", json={
                "move_date": "2026-11-15",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "description": "Dual Temp Excel Check",
            }).json()
            mid = mv["id"]
            c.post(f"/api/movements/{mid}/deals", json={
                "side": "BUY", "counterparty": "Valero", "grade": "HSFO", "contract_qty": 50, "contract_unit": "KB",
            })
            r1 = c.post(f"/api/movements/{mid}/units", json={
                "unit_type": "BARGE",
                "name": "KIRBY 101",
                "volume_bbl": 25000,
                "sample_date": "2026-11-15",
                "specs": [
                    {"key": "api", "value": "11.5", "unit": "°API"},
                    {"key": "flash", "value": "73.0", "unit": "°C"},
                    {"key": "pour", "value": "-9", "unit": "°C"},
                ],
            })
            self.assertEqual(r1.status_code, 200, r1.text)
            r2 = c.post(f"/api/movements/{mid}/units", json={
                "unit_type": "BARGE",
                "name": "KIRBY 102",
                "volume_bbl": 25000,
                "sample_date": "2026-11-15",
                "specs": [
                    {"key": "api", "value": "12.1", "unit": "°API"},
                    {"key": "flash", "value": ">110.0", "unit": "°C"},
                    {"key": "pour", "value": "41", "unit": "°F"},
                ],
            })
            self.assertEqual(r2.status_code, 200, r2.text)

            xlsx_res = c.get("/api/delivery-units/export?counterparty=Valero")
            self.assertEqual(xlsx_res.status_code, 200)
            wb = openpyxl.load_workbook(BytesIO(xlsx_res.content), data_only=False)
            ws = wb["Quality Tracker"]
            headers = [ws.cell(8, col).value for col in range(1, ws.max_column + 1)]
            self.assertIn("Flash (°F)", headers)
            self.assertIn("Flash (°C)", headers)
            self.assertIn("Pour (°F)", headers)
            self.assertIn("Pour (°C)", headers)

            col_ff = headers.index("Flash (°F)") + 1
            col_fc = headers.index("Flash (°C)") + 1
            col_pf = headers.index("Pour (°F)") + 1
            col_pc = headers.index("Pour (°C)") + 1
            col_name = headers.index("Cargo / Parcel") + 1

            by_unit = {}
            for r in range(9, ws.max_row + 1):
                uname = ws.cell(r, col_name).value
                if uname in ("KIRBY 101", "KIRBY 102"):
                    by_unit[uname] = (
                        ws.cell(r, col_ff).value,
                        ws.cell(r, col_fc).value,
                        ws.cell(r, col_pf).value,
                        ws.cell(r, col_pc).value,
                    )
            self.assertAlmostEqual(by_unit["KIRBY 101"][0], 163.4, places=1)
            self.assertAlmostEqual(by_unit["KIRBY 101"][1], 73.0, places=1)
            self.assertAlmostEqual(by_unit["KIRBY 101"][2], 15.8, places=1)
            self.assertAlmostEqual(by_unit["KIRBY 101"][3], -9.0, places=1)

            self.assertEqual(by_unit["KIRBY 102"][0], ">230")
            self.assertEqual(by_unit["KIRBY 102"][1], ">110.0")
            self.assertAlmostEqual(by_unit["KIRBY 102"][2], 41.0, places=1)
            self.assertAlmostEqual(by_unit["KIRBY 102"][3], 5.0, places=1)


if __name__ == "__main__":
    unittest.main()
