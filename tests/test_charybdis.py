"""Tests for Charybdis Blending Module & expanded carrier COA objects (RAIL, TRUCK, TRANSFER).

Covers:
  1. MechCodex / Refutas / ASTM D7152 viscosity, ASTM D341 Walther temperature shift, OMS Flash & Pour indices,
     derived ISO 8217 CCAI, and asphaltene compatibility screening.
  2. 2-stream algebraic ratio inversion and pure-Python Two-Phase Simplex LP optimization (min_cost, min_cutter,
     whole-railcar rounding, and soft-constraint infeasibility diagnostics).
  3. Schema 14 -> 15 upgrade expanding delivery_units to VESSEL / BARGE / RAIL / TRUCK / TRANSFER.
  4. End-to-end Charybdis API: context pull, shorthand/spot COA parsing, Potential Blends & % Templates CRUD,
     live shore-tank COA drift detection, post-blend lab backcasting, and Push-to-Schedule modes.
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

from app import blending, db  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")


class CharybdisMathAndSolverTest(unittest.TestCase):
    def test_1_mechcodex_refutas_benchmark_and_oms_indices(self):
        # MechCodex benchmark: 60% of 100 cSt + 40% of 10 cSt -> VBI = 29.3476, Visc = 33.67 cSt, Linear = 64.0 cSt
        pred = blending.predict_blend([
            {
                "label": "Oil A",
                "volume_bbl": 600,
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "14.0", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "100", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.60", "unit": "wt%"},
                    {"key": "flash", "label": "Flash point", "value": "220", "unit": "°F"},
                    {"key": "pour", "label": "Pour point", "value": "68", "unit": "°F"},
                ],
            },
            {
                "label": "Oil B",
                "volume_bbl": 400,
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "24.0", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "10", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.15", "unit": "wt%"},
                    {"key": "flash", "label": "Flash point", "value": "138", "unit": "°F"},
                    {"key": "pour", "label": "Pour point", "value": "10", "unit": "°F"},
                ],
            },
        ], model_config={"visc_basis": "vol", "flash_method": "ethyl", "pour_method": "ethyl"}, spec_profile="USGC_MF_05")

        hl = pred["headline"]
        self.assertAlmostEqual(hl["vbi50"], 29.348, places=2)
        self.assertAlmostEqual(hl["visc50"], 33.66, places=2)
        self.assertAlmostEqual(hl["visc50_linear"], 64.0, places=1)
        # OMS Ethyl flash is above 140°F even though 40% stream B is 138°F? Actually 40% at 138°F weights heavily toward 138°F,
        # whereas a 5% trim of 138°F in 95% of 220°F stays well above 140°F (unlike min() = 138°F):
        trim_pred = blending.predict_blend([
            {"label": "Resid", "volume_bbl": 950, "specs": [{"key": "flash", "label": "Flash point", "value": "220", "unit": "°F"}]},
            {"label": "Cutter", "volume_bbl": 50, "specs": [{"key": "flash", "label": "Flash point", "value": "138", "unit": "°F"}]},
        ], model_config={"flash_method": "ethyl"})
        self.assertGreater(trim_pred["headline"]["flash_f"], 175.0)
        self.assertIsNotNone(hl["ccai"])

    def test_2_walther_temp_translation_and_two_stream_inversion(self):
        # Component B reports only visc40 (8.5 cSt) and visc100 (2.4 cSt) -> Walther exact 50°C viscosity
        comps = [
            {
                "label": "Heavy Tank",
                "volume_bbl": 30000,
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "11.8", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "360", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.62", "unit": "wt%"},
                ],
            },
            {
                "label": "Distillate Cutter",
                "volume_bbl": 10000,
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "26.5", "unit": "°API"},
                    {"key": "visc40", "label": "Viscosity @ 40°C", "value": "8.5", "unit": "cSt"},
                    {"key": "visc100", "label": "Viscosity @ 100°C", "value": "2.4", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.10", "unit": "wt%"},
                ],
            },
        ]
        solved = blending.solve_two_component_target(
            comps,
            comp_a_idx=0,
            comp_b_idx=1,
            target_key="visc50",
            target_value=120.0,
            total_bbl=50000.0,
            model_config={"visc_basis": "vol"},
        )
        self.assertTrue(solved["solved"])
        check = blending.predict_blend(solved["components"], model_config={"visc_basis": "vol"})
        self.assertAlmostEqual(check["headline"]["visc50"], 120.0, places=1)
        self.assertAlmostEqual(check["total_bbl"], 50000.0, places=1)

    def test_3_lp_optimizer_min_cost_railcar_rounding_and_infeasible_soft_slack(self):
        streams = [
            {
                "source_kind": "HEEL",
                "label": "Tank 100-16 Heel",
                "volume_bbl": 15000,
                "is_fixed": True,
                "cost_per_bbl": 68.0,
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "15.0", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "190", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.49", "unit": "wt%"},
                    {"key": "alsi", "label": "Aluminium + silicon", "value": "35", "unit": "mg/kg"},
                    {"key": "flash", "label": "Flash point", "value": "185", "unit": "°F"},
                ],
            },
            {
                "source_kind": "TANK",
                "label": "Tank 100-14 Sour Resid",
                "volume_bbl": 10000,
                "max_bbl": 30000,
                "cost_per_bbl": 56.0,
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "11.5", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "370", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "1.10", "unit": "wt%"},
                    {"key": "alsi", "label": "Aluminium + silicon", "value": "48", "unit": "mg/kg"},
                    {"key": "flash", "label": "Flash point", "value": "210", "unit": "°F"},
                ],
            },
            {
                "source_kind": "RAIL",
                "label": "Rail VGO/LCO Cutter",
                "volume_bbl": 5500,
                "input_qty": 10,
                "input_unit": "CARS",
                "max_bbl": 25000,
                "cost_per_bbl": 82.0,
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "20.5", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "12.5", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.12", "unit": "wt%"},
                    {"key": "alsi", "label": "Aluminium + silicon", "value": "5", "unit": "mg/kg"},
                    {"key": "flash", "label": "Flash point", "value": "165", "unit": "°F"},
                ],
            },
        ]
        opt = blending.optimize_blend(
            streams,
            objective="min_cost",
            target_total_bbl=45000.0,
            whole_railcars=True,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}, "visc50": {"min": 30, "max": 380}},
        )
        self.assertEqual(opt["status"], "optimal")
        pred = opt["prediction"]
        self.assertAlmostEqual(pred["total_bbl"], 45000.0, places=1)
        self.assertAlmostEqual(pred["components"][0]["volume_bbl"], 15000.0, places=1)  # heel locked
        # Rail stream rounded to integer 550-bbl railcars
        rail_bbl = pred["components"][2]["volume_bbl"]
        self.assertAlmostEqual(rail_bbl % 550.0, 0.0, places=2)
        self.assertLessEqual(pred["headline"]["sulfur"], 0.505)
        self.assertGreaterEqual(pred["headline"]["visc50"], 30.0)

        # Now force an impossible custom sulfur target (0.05%) to verify soft-constraint relaxation diagnostics
        infeas = blending.optimize_blend(
            streams,
            objective="min_cost",
            target_total_bbl=45000.0,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.05}},
        )
        self.assertEqual(infeas["status"], "relaxed")
        self.assertTrue(any("Sulfur" in s for s in infeas["violated_specs"]))


class CharybdisApiAndUpgradeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from app.api import app

        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_charybdis_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"),
            "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"),
            "FOT_TODAY": "2026-11-25",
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

    def test_1_schema14_delivery_units_upgrade_preserves_rows_and_unlocks_rail_truck_transfer(self):
        old_db = self.tmp / "schema14.db"
        conn = db.connect(old_db)
        db.init_db(conn, safety_copy=False)
        # Simulate Schema 14's narrower CHECK (unit_type IN ('VESSEL', 'BARGE'))
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executescript("""
            DROP TABLE delivery_units;
            CREATE TABLE delivery_units (
                id INTEGER PRIMARY KEY,
                movement_id INTEGER NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
                unit_type TEXT NOT NULL DEFAULT 'BARGE' CHECK (unit_type IN ('VESSEL', 'BARGE')),
                name TEXT NOT NULL,
                volume_bbl REAL,
                sample_date TEXT,
                lab TEXT,
                document_id INTEGER,
                specs TEXT NOT NULL DEFAULT '[]',
                notes TEXT,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT '2026-11-20T10:00:00',
                updated_at TEXT NOT NULL DEFAULT '2026-11-20T10:00:00',
                updated_by TEXT
            );
            INSERT INTO movements (id, move_code, move_date, stage, movement_type, location)
                VALUES (1, 'FO-2611-001', '2026-11-20', 'Booked', 'RAIL', 'BOSTCO');
            INSERT INTO delivery_units (id, movement_id, unit_type, name, volume_bbl)
                VALUES (10, 1, 'BARGE', 'KIRBY 29000', 25000);
            UPDATE meta SET value = '14' WHERE key = 'schema_version';
        """)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")

        self.assertIn("unit_types", db.pending_upgrades(conn))
        db.init_db(conn, safety_copy=True)
        self.assertEqual(db.pending_upgrades(conn), [])
        self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
        kept = conn.execute("SELECT id, name, volume_bbl FROM delivery_units WHERE id = 10").fetchone()
        self.assertEqual(tuple(kept), (10, "KIRBY 29000", 25000.0))

        # RAIL, TRUCK and TRANSFER are now accepted
        for ut, nm in (("RAIL", "UTLX 640112"), ("TRUCK", "TANKER 14"), ("TRANSFER", "Blend -> 100-16")):
            conn.execute("INSERT INTO delivery_units (movement_id, unit_type, name) VALUES (1, ?, ?)", (ut, nm))
        conn.commit()
        conn.close()

    def test_2_end_to_end_charybdis_workflow_drift_backcast_and_push(self):
        with self.TestClient(self.app) as c:
            # 1. Seed tank gauges + tank COAs on 100-14 (HSFO) and 30-1 (LCO cutterstock) and 100-16 (receiving LSFO)
            c.post("/api/gauges/batch", json={
                "gauge_date": "2026-11-24",
                "entries": [
                    {"tank_id": "100-14", "gauged_bbl": 52000},
                    {"tank_id": "30-1", "gauged_bbl": 22000},
                    {"tank_id": "100-16", "gauged_bbl": 20000},
                ],
            })

            def file_tank_coa(tank_id, sample_date, text):
                up = c.post(
                    "/api/documents/upload",
                    files=[("files", (f"COA_{tank_id}_{sample_date}.txt", text.encode("utf-8"), "text/plain"))],
                    data={"doc_type": "COA"},
                ).json()["results"][0]
                parsed = c.post("/api/charybdis/calc/parse-text", json={"text": text}).json()
                return c.post("/api/coas", json={
                    "document_id": up["document_id"],
                    "tank_id": tank_id,
                    "sample_date": sample_date,
                    "lab": "AMSPEC",
                    "specs": parsed["specs"],
                }).json()

            coa_10014 = file_tank_coa("100-14", "2026-11-24", "API 12.2, Visc 50C 340, S 0.72, Flash 205F, Pour 55F, Al+Si 42")
            file_tank_coa("30-1", "2026-11-24", "API 21.8, Visc 50C 4.5, S 0.14, Flash 156F, Pour 10F, Al+Si 6")
            file_tank_coa("100-16", "2026-11-24", "API 15.6, Visc 50C 145, S 0.46, Flash 178F, Pour 40F, Al+Si 28")

            # 2. Create a scheduled RAIL movement with a RAIL delivery_unit COA
            rail_m = c.post("/api/movements", json={
                "move_date": "2026-11-25",
                "movement_type": "RAIL",
                "location": "BOSTCO",
                "transport": "UTLX 600101",
                "description": "Slurry railcars",
            }).json()
            rail_u_res = c.post(f"/api/movements/{rail_m['id']}/units", json={
                "unit_type": "RAIL",
                "name": "UTLX 600101 (10 cars)",
                "volume_bbl": 5500,
                "sample_date": "2026-11-24",
                "specs": [
                    {"label": "API gravity", "value": "4.5", "unit": "°API"},
                    {"label": "Viscosity @ 50°C", "value": "290", "unit": "cSt"},
                    {"label": "Sulfur", "value": "0.65", "unit": "wt%"},
                    {"label": "Flash point", "value": "215", "unit": "°F"},
                ],
            })
            self.assertEqual(rail_u_res.status_code, 200, rail_u_res.text)
            rail_unit = rail_u_res.json()["delivery_units"][0]
            self.assertEqual(rail_unit["unit_type"], "RAIL")

            # 3. Pull Charybdis context & verify live tank balances and RAIL unit presence
            ctx = c.get("/api/charybdis/context?on=2026-11-25").json()
            tk_map = {t["id"]: t for t in ctx["tanks"]}
            self.assertAlmostEqual(tk_map["100-16"]["projected_bbl"], 20000.0)
            self.assertTrue(any(u["unit_type"] == "RAIL" for u in ctx["delivery_units"]))

            # 4. Save a Potential Blend into Tank 100-16
            b_res = c.post("/api/blends", json={
                "name": "100-16 Trim Study",
                "status": "potential",
                "blend_mode": "in_tank",
                "target_date": "2026-11-26",
                "location": "BOSTCO",
                "target_grade": "LSFO",
                "spec_profile": "USGC_MF_05",
                "receiving_tank_id": "100-16",
                "include_heel": True,
                "sell_price_per_bbl": 78.5,
                "components": [
                    {
                        "source_kind": "HEEL",
                        "tank_id": "100-16",
                        "coa_id": tk_map["100-16"]["coa"]["id"],
                        "label": "Tank 100-16 Heel",
                        "volume_bbl": 20000,
                        "is_fixed": True,
                        "cost_per_bbl": 70.0,
                        "specs": tk_map["100-16"]["coa"]["specs"],
                    },
                    {
                        "source_kind": "TANK",
                        "tank_id": "100-14",
                        "coa_id": coa_10014["id"],
                        "label": "Tank 100-14",
                        "volume_bbl": 15000,
                        "cost_per_bbl": 62.0,
                        "specs": tk_map["100-14"]["coa"]["specs"],
                    },
                    {
                        "source_kind": "TANK",
                        "tank_id": "30-1",
                        "coa_id": tk_map["30-1"]["coa"]["id"],
                        "label": "Tank 30-1 Cutter",
                        "volume_bbl": 10000,
                        "cost_per_bbl": 80.0,
                        "specs": tk_map["30-1"]["coa"]["specs"],
                    },
                ],
            })
            self.assertEqual(b_res.status_code, 200, b_res.text)
            saved = b_res.json()
            bid = saved["id"]
            self.assertTrue(saved["blend_code"].startswith("BLD-2611-"))
            self.assertIn(saved["evaluation"]["status"], ("ok", "warn"))
            self.assertEqual(saved["evaluation"]["fail_count"], 0)
            self.assertAlmostEqual(saved["total_bbl"], 45000.0)
            self.assertIsNotNone(saved["economics"]["margin_per_bbl"])
            self.assertFalse(saved["has_drift"])

            # Board reports potential_blends_count = 1
            self.assertEqual(c.get("/api/board").json()["potential_blends_count"], 1)

            # 5. File a NEWER COA on Tank 100-14 -> verify Charybdis flags Live Tank Drift, then refresh-live clears it!
            file_tank_coa("100-14", "2026-11-25", "API 11.9, Visc 50C 355, S 0.78, Flash 208F, Pour 58F, Al+Si 46")
            drifted = c.get(f"/api/blends/{bid}").json()
            self.assertTrue(drifted["has_drift"])
            refreshed = c.post(f"/api/blends/{bid}/refresh-live").json()
            self.assertFalse(refreshed["has_drift"])

            # 6. Push to Schedule as a Potential TANK TRANSFER -> creates movement + TRANSFER unit COA + updates tank projection!
            pushed = c.post("/api/charybdis/push", json={
                "blend_id": bid,
                "blend": refreshed,
                "push_mode": "potential_transfer",
            })
            self.assertEqual(pushed.status_code, 200, pushed.text)
            p_json = pushed.json()
            xfer_mv = p_json["movement"]
            self.assertEqual(xfer_mv["movement_type"], "TANK TRANSFER")
            self.assertTrue(xfer_mv["is_potential"])
            self.assertEqual(xfer_mv["delivery_units"][0]["unit_type"], "TRANSFER")
            leg_map = {l["tank_id"]: l["planned_bbl"] for l in xfer_mv["tank_legs"]}
            self.assertEqual(leg_map, {"100-14": -15000.0, "30-1": -10000.0, "100-16": 25000.0})

            # 7. Link a post-blend Lab COA on 100-16 and verify Backcast variance calculation
            post_coa = file_tank_coa("100-16", "2026-11-25", "API 15.8, Visc 50C 82, S 0.49, Flash 172F, Pour 42F, Al+Si 29")
            bc = c.put(f"/api/blends/{bid}", json={"actual_coa_id": post_coa["id"], "status": "executed"}).json()
            self.assertEqual(bc["status"], "executed")
            self.assertIsNotNone(bc["backcast"])
            self.assertTrue(any(d["key"] == "visc50" and d["delta"] is not None for d in bc["backcast"]["deltas"]))

            # 8. Two-step Platts MOC pre-blend + load push creates prior-day transfer AND single-tank barge load
            dup = c.post(f"/api/blends/{bid}/duplicate").json()
            two_step = c.post("/api/charybdis/push", json={
                "blend_id": dup["id"],
                "blend": dup,
                "push_mode": "two_step_platts",
                "movement_type": "BARGE",
                "counterparty": "Vitol",
                "is_platts_window": True,
            })
            self.assertEqual(two_step.status_code, 200, two_step.text)
            ts_json = two_step.json()
            self.assertEqual(ts_json["pre_blend_movement"]["movement_type"], "TANK TRANSFER")
            self.assertEqual(ts_json["pre_blend_movement"]["move_date"], "2026-11-25")
            self.assertEqual(ts_json["movement"]["movement_type"], "BARGE")
            self.assertEqual(ts_json["movement"]["tank_legs"][0]["tank_id"], "100-16")
            self.assertLess(ts_json["movement"]["tank_legs"][0]["planned_bbl"], 0)

    def test_3_date_true_tank_balances_and_specs_exclude_future_moves(self):
        """A blend dated today must NOT include planned moves or COAs scheduled weeks later,
        while a blend dated after those moves DOES reflect the updated tank balances & projected specs."""
        with self.TestClient(self.app) as c:
            c.post("/api/gauges/batch", json={
                "gauge_date": "2026-11-24",
                "entries": [
                    {"tank_id": "200-3", "gauged_bbl": 110000},
                    {"tank_id": "200-7", "gauged_bbl": 30000},
                ],
            })

            def file_tank_coa(tank_id, sample_date, text):
                up = c.post(
                    "/api/documents/upload",
                    files=[("files", (f"COA_{tank_id}_{sample_date}.txt", text.encode("utf-8"), "text/plain"))],
                    data={"doc_type": "COA"},
                ).json()["results"][0]
                parsed = c.post("/api/charybdis/calc/parse-text", json={"text": text}).json()
                return c.post("/api/coas", json={
                    "document_id": up["document_id"],
                    "tank_id": tank_id,
                    "sample_date": sample_date,
                    "lab": "AMSPEC",
                    "specs": parsed["specs"],
                }).json()

            file_tank_coa("200-3", "2026-11-24", "API 16.0, Visc 50C 160, S 0.42, Flash 182F")
            file_tank_coa("200-7", "2026-11-24", "API 18.0, Visc 50C 90, S 0.35, Flash 176F")

            # Schedule a planned movement 2 weeks in the future (2026-12-09):
            #   -35,000 bbl outbound from 200-3, and +40,000 bbl high-sulfur barge receipt into 200-7
            out_m = c.post("/api/movements", json={
                "move_date": "2026-12-09",
                "stage": "Planned",
                "movement_type": "VESSEL",
                "location": "BOSTCO",
                "description": "Future vessel lifting in 2 weeks",
            }).json()
            self.assertIn("id", out_m)
            c.post(f"/api/movements/{out_m['id']}/tank-legs", json={"tank_id": "200-3", "planned_bbl": -35000})

            in_m = c.post("/api/movements", json={
                "move_date": "2026-12-09",
                "stage": "Planned",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "description": "Future HSFO barge receipt in 2 weeks",
            }).json()
            c.post(f"/api/movements/{in_m['id']}/tank-legs", json={"tank_id": "200-7", "planned_bbl": 40000})
            c.post(f"/api/movements/{in_m['id']}/units", json={
                "unit_type": "BARGE",
                "name": "KIRBY FUTURE HS",
                "volume_bbl": 40000,
                "specs": [
                    {"label": "API gravity", "value": "11.0", "unit": "°API"},
                    {"label": "Viscosity @ 50°C", "value": "370", "unit": "cSt"},
                    {"label": "Sulfur", "value": "2.60", "unit": "wt%"},
                    {"label": "Flash point", "value": "210", "unit": "°F"},
                ],
            })

            # Also file an earlier shore tank COA on 2026-11-20 to ensure historical dates pick the on/before COA
            file_tank_coa("200-3", "2026-11-20", "API 13.0, Visc 50C 310, S 1.95, Flash 200F")

            # A0. Back-dated blend on 2026-11-22 picks the 2026-11-20 COA (1.95%S), NOT the later 2026-11-24 COA!
            ctx_nov22 = c.get("/api/charybdis/context?on=2026-11-22").json()
            tk_nov22 = {t["id"]: t for t in ctx_nov22["tanks"]}
            self.assertEqual(tk_nov22["200-3"]["coa"]["sample_date"], "2026-11-20")
            self.assertAlmostEqual(tk_nov22["200-3"]["coa"]["sulfur"], 1.95, places=2)

            # A. Query Charybdis on TODAY (2026-11-25): MUST use 2026-11-24 COA & exclude the Dec 9 future moves!
            ctx_today = c.get("/api/charybdis/context?on=2026-11-25").json()
            tk_today = {t["id"]: t for t in ctx_today["tanks"]}
            self.assertAlmostEqual(tk_today["200-3"]["projected_bbl"], 110000.0)
            self.assertAlmostEqual(tk_today["200-7"]["projected_bbl"], 30000.0)
            self.assertAlmostEqual(tk_today["200-3"]["coa"]["sulfur"], 0.42, places=2)
            self.assertEqual(tk_today["200-3"]["coa"]["sample_date"], "2026-11-24")
            self.assertFalse(tk_today["200-7"]["coa"]["is_projected"])
            self.assertAlmostEqual(tk_today["200-7"]["coa"]["sulfur"], 0.35, places=2)

            # B. Query Charybdis on 2026-12-10 (after the Dec 9 moves):
            #    200-3 reflects -35,000 bbl draw (75,000 bbl), and 200-7 reflects +40,000 bbl balance,
            #    while tank specs stay strictly on the last lab COA (0.35% S, is_projected=False) with freshness noting +40k!
            ctx_dec10 = c.get("/api/charybdis/context?on=2026-12-10").json()
            tk_dec10 = {t["id"]: t for t in ctx_dec10["tanks"]}
            self.assertAlmostEqual(tk_dec10["200-3"]["projected_bbl"], 75000.0)
            self.assertAlmostEqual(tk_dec10["200-7"]["projected_bbl"], 70000.0)
            self.assertFalse(tk_dec10["200-7"]["coa"]["is_projected"])
            self.assertAlmostEqual(tk_dec10["200-7"]["coa"]["sulfur"], 0.35, places=2)
            self.assertAlmostEqual(tk_dec10["200-7"]["coa"]["freshness"]["total_bbl"], 40000.0, places=1)

            # D. Self-exclusion: `/from-movement/{id}` and `exclude_movement_id` return pre-move balance (110,000, not 75,000)
            fm = c.get(f"/api/charybdis/from-movement/{out_m['id']}").json()
            self.assertEqual(fm["target_date"], "2026-12-09")
            ctx_excl = c.get(f"/api/charybdis/context?on=2026-12-09&exclude_movement_id={out_m['id']}").json()
            tk_excl = {t["id"]: t for t in ctx_excl["tanks"]}
            self.assertAlmostEqual(tk_excl["200-3"]["projected_bbl"], 110000.0)

    def test_4_critical_heel_1k_2k_3k_stripping_below_min_circ_and_schema16_upgrade(self):
        """Tanks drain all the way down to their 1–3 kb critical heel (well below min_circ) in Charybdis,
        Settings can customize critical_heel, and Schema 15 databases upgrade cleanly to Schema 16."""
        # 1. Schema 15 -> 16 additive upgrade backfills 1k / 2k / 3k critical heels without a PreUpgrade copy
        s15_dir = self.tmp / "s15_upgrade"
        s15_dir.mkdir(exist_ok=True)
        s15_db = s15_dir / "tracker.db"
        conn = db.connect(s15_db)
        db.init_db(conn, safety_copy=False)
        conn.execute("ALTER TABLE tanks DROP COLUMN critical_heel")
        db.set_meta(conn, "schema_version", "15")
        conn.commit()
        conn.close()

        conn = db.connect(s15_db)
        self.assertEqual(db.pending_upgrades(conn), ["tank_critical_heel"])
        db.init_db(conn, safety_copy=True)
        self.assertEqual(db.pending_upgrades(conn), [])
        self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
        heels = dict(conn.execute("SELECT id, critical_heel FROM tanks").fetchall())
        conn.close()
        self.assertEqual(heels, {
            "30-1": 1000.0, "30-2": 1000.0,
            "100-14": 2000.0, "100-16": 2000.0,
            "200-3": 3000.0, "200-7": 3000.0,
        })
        self.assertEqual(list((s15_dir / "PreUpgrade").glob("tracker_before_*")), [])

        # 2. API drainable volumes, Settings critical_heel validation, strip-zone info note & LP stripping below min_circ
        with self.TestClient(self.app) as c:
            c.post("/api/gauges/batch", json={
                "gauge_date": "2026-11-25",
                "entries": [{"tank_id": "30-2", "gauged_bbl": 15000}],
            })
            ctx = c.get("/api/charybdis/context?on=2026-11-25").json()
            tk_302 = next(t for t in ctx["tanks"] if t["id"] == "30-2")
            self.assertAlmostEqual(tk_302["critical_heel"], 1000.0)
            self.assertAlmostEqual(tk_302["min_circ"], 6000.0)
            # Drainable to critical heel = 15,000 - 1,000 = 14,000 bbl (NOT 9,000 bbl above min_circ!)
            self.assertAlmostEqual(tk_302["pumpable_bbl"], 14000.0)
            self.assertAlmostEqual(tk_302["above_min_circ_bbl"], 9000.0)
            self.assertAlmostEqual(tk_302["unpumpable_heel_bbl"], 1000.0)

            # Customize critical_heel via PUT /api/tanks/30-2 & check guardrails
            self.assertEqual(c.put("/api/tanks/30-2", json={"critical_heel": -100}).status_code, 422)
            self.assertEqual(c.put("/api/tanks/30-2", json={"critical_heel": 6500}).status_code, 422)  # > min_circ (6000)
            r_ok = c.put("/api/tanks/30-2", json={"critical_heel": 1200})
            self.assertEqual(r_ok.status_code, 200, r_ok.text)
            self.assertAlmostEqual(r_ok.json()["critical_heel"], 1200.0)

            ctx2 = c.get("/api/charybdis/context?on=2026-11-25").json()
            tk_302_b = next(t for t in ctx2["tanks"] if t["id"] == "30-2")
            self.assertAlmostEqual(tk_302_b["pumpable_bbl"], 13800.0)  # 15,000 - 1,200

            # Evaluate a 13,500 bbl draw from 30-2 (strips down to 1,500 bbl, well below 6,000 min_circ, above 1,200 crit heel)
            ev = c.post("/api/charybdis/calc/evaluate", json={
                "blend_mode": "in_tank",
                "target_date": "2026-11-25",
                "spec_profile": "USGC_MF_05",
                "receiving_tank_id": "100-16",
                "include_heel": True,
                "components": [
                    {
                        "source_kind": "HEEL",
                        "tank_id": "100-16",
                        "label": "Tank 100-16 Stripped Heel",
                        "volume_bbl": 0,  # stripped to 0 bbl
                        "is_fixed": True,
                        "specs": [{"key": "api", "label": "API gravity", "value": "16.0", "unit": "°API"}],
                    },
                    {
                        "source_kind": "TANK",
                        "tank_id": "30-2",
                        "label": "Tank 30-2",
                        "volume_bbl": 13500,
                        "max_bbl": 13800,
                        "specs": [
                            {"key": "api", "label": "API gravity", "value": "18.5", "unit": "°API"},
                            {"key": "visc50", "label": "Viscosity @ 50°C", "value": "45", "unit": "cSt"},
                            {"key": "sulfur", "label": "Sulfur", "value": "0.35", "unit": "wt%"},
                            {"key": "flash", "label": "Flash point", "value": "165", "unit": "°F"},
                        ],
                    },
                ],
            }).json()
            # 0-bbl heel is respected (final_tank_bbl == 13,500, NOT prior_bal + 13,500)
            self.assertAlmostEqual(ev["hydraulics"]["final_tank_bbl"], 13500.0)
            self.assertAlmostEqual(ev["hydraulics"]["critical_heel"], 2000.0)
            codes = [a["code"] for a in ev["evaluation"]["alerts"]]
            self.assertNotIn("exceeds_pumpable", codes)
            self.assertIn("strip_zone", codes)
            self.assertEqual(ev["evaluation"]["status"], "warn")
            self.assertEqual(ev["evaluation"]["by_key"]["tsp"]["status"], "unverified")
            self.assertEqual(ev["evaluation"]["by_key"]["sulfur"]["status"], "ok")

            # LP Optimizer can drain 30-2 up to 13,800 bbl (well past the 9,000 bbl above_min_circ limit!)
            opt = c.post("/api/charybdis/calc/optimize", json={
                "blend_mode": "inline_out",
                "target_date": "2026-11-25",
                "spec_profile": "CUSTOM",
                "custom_limits": {"sulfur": {"max": 0.50}, "visc50": {"min": 30, "max": 380}},
                "objective": "min_cost",
                "target_total_bbl": 20000,
                "components": [
                    {
                        "source_kind": "TANK",
                        "tank_id": "30-2",
                        "label": "Tank 30-2 Cheap Cutter",
                        "volume_bbl": 5000,
                        "cost_per_bbl": 60.0,
                        "specs": [
                            {"key": "api", "label": "API gravity", "value": "18.0", "unit": "°API"},
                            {"key": "visc50", "label": "Viscosity @ 50°C", "value": "60", "unit": "cSt"},
                            {"key": "sulfur", "label": "Sulfur", "value": "0.30", "unit": "wt%"},
                            {"key": "flash", "label": "Flash point", "value": "170", "unit": "°F"},
                        ],
                    },
                    {
                        "source_kind": "BARGE",
                        "label": "Pricier Trim Barge",
                        "volume_bbl": 15000,
                        "max_bbl": 20000,
                        "cost_per_bbl": 82.0,
                        "specs": [
                            {"key": "api", "label": "API gravity", "value": "15.0", "unit": "°API"},
                            {"key": "visc50", "label": "Viscosity @ 50°C", "value": "180", "unit": "cSt"},
                            {"key": "sulfur", "label": "Sulfur", "value": "0.45", "unit": "wt%"},
                            {"key": "flash", "label": "Flash point", "value": "185", "unit": "°F"},
                        ],
                    },
                ],
            }).json()
            self.assertEqual(opt["status"], "optimal")
            opt_302 = opt["evaluation_result"]["components"][0]["volume_bbl"]
            self.assertAlmostEqual(opt_302, 13800.0, places=1)

    def test_blend_assumptions_controls(self):
        comps = [
            {
                "source_kind": "TANK",
                "label": "Heavy Slurry",
                "volume_bbl": 25000,
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "10.0", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "500", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.60", "unit": "wt%"},
                    {"key": "flash", "label": "Flash point", "value": "210", "unit": "°F"},
                    {"key": "alsi", "label": "Aluminium + silicon", "value": "60", "unit": "mg/kg"},
                    {"key": "sediment", "label": "Sediment", "value": "<0.10", "unit": "wt%"},
                ],
            },
            {
                "source_kind": "TANK",
                "label": "Clean Light Cutter",
                "volume_bbl": 20000,
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "26.0", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "10", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.10", "unit": "wt%"},
                    {"key": "flash", "label": "Flash point", "value": "145", "unit": "°F"},
                    # Note: alsi & sediment intentionally omitted on clean cutter COA
                ],
            },
        ]

        base = blending.predict_blend(comps, spec_profile="CUSTOM", custom_limits={"sulfur": {"max": 0.50}})
        # A sediment bound is never a scalar, even under the default at_limit policy.
        self.assertAlmostEqual(base["headline"]["alsi"], 60.0, places=1)
        self.assertNotIn("sediment", base["headline"])
        baseline = base["sediment_evidence"]["sediment"]
        self.assertEqual((baseline["evidence"], baseline["method"], baseline["bound_kind"], baseline["value"]),
                         ("baseline", "unspecified", "upper", "≤0.1"))
        heavy_mass = 25000 * base["components"][0]["sg"]
        cutter_mass = 20000 * base["components"][1]["sg"]
        self.assertAlmostEqual(baseline["coverage_mass_pct"], 100 * heavy_mass / (heavy_mass + cutter_mass))
        self.assertLess(base["headline"]["visc50"], base["headline"]["visc50_linear"])

        # Adjusted assumptions: linear viscosity, zero_trace dilution, zero censored, 0.25% shrinkage, +0.02% sulfur bias
        adj = blending.predict_blend(
            comps,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}},
            model_config={
                "visc_basis": "linear",
                "missing_spec_mode": "zero_trace",
                "censored_mode": "zero",
                "shrinkage_pct": 0.25,
                "visc_bias_cst": 5.0,
                "sulfur_bias_wt": 0.02,
            },
        )
        self.assertAlmostEqual(adj["headline"]["visc50"], base["headline"]["visc50_linear"] + 5.0, places=1)
        self.assertAlmostEqual(adj["headline"]["sulfur"], base["headline"]["sulfur"] + 0.02, places=3)
        self.assertLess(adj["headline"]["alsi"], 40.0)  # diluted by clean cutter mass!
        self.assertNotIn("sediment", adj["headline"])
        self.assertEqual(adj["sediment_evidence"]["sediment"], baseline)  # no zero substitution or dilution
        self.assertAlmostEqual(adj["total_bbl"], 45000.0 * (1.0 - 0.0025), places=1)

    def test_charybdis_blend_export_xlsx(self):
        from io import BytesIO
        import openpyxl

        with self.TestClient(self.app) as c:
            # 1) Studio blend export (Blend Sheet + Mixing Curve + Shore Tanks)
            res = c.post("/api/charybdis/calc/export.xlsx", json={
                "name": "LSFO Export Parcel 45kb",
                "blend_code": "BL-2611-099",
                "target_date": "2026-11-25",
                "blend_mode": "TANK",
                "location": "BOSTCO",
                "target_grade": "LSFO",
                "receiving_tank_id": "200-3",
                "target_total_bbl": 45000,
                "spec_profile": "CUSTOM",
                "custom_limits": {
                    "sulfur": {"max": 0.50},
                    "visc50": {"max": 380},
                    "flash": {"min": 140},
                    "alsi": {"max": 60},
                },
                "model_config": {
                    "visc_basis": "vol",
                    "missing_spec_mode": "zero_trace",
                    "shrinkage_pct": 0.1,
                },
                "sweep": {"comp_a_idx": 0, "comp_b_idx": 1},
                "components": [
                    {
                        "source_kind": "TANK",
                        "tank_id": "100-14",
                        "label": "Tank 100-14 (LSFO)",
                        "volume_bbl": 30000,
                        "max_bbl": 78000,
                        "cost_per_bbl": 68.5,
                        "specs": [
                            {"key": "api", "label": "API gravity", "value": "14.2", "unit": "°API"},
                            {"key": "visc50", "label": "Viscosity @ 50°C", "value": "290", "unit": "cSt"},
                            {"key": "sulfur", "label": "Sulfur", "value": "0.56", "unit": "wt%"},
                            {"key": "flash", "label": "Flash point", "value": "190", "unit": "°F"},
                            {"key": "alsi", "label": "Aluminium + silicon", "value": "42", "unit": "mg/kg"},
                        ],
                    },
                    {
                        "source_kind": "BARGE",
                        "label": "KIRBY 29000 (Cutter)",
                        "volume_bbl": 15000,
                        "cost_per_bbl": 74.0,
                        "specs": [
                            {"key": "api", "label": "API gravity", "value": "24.5", "unit": "°API"},
                            {"key": "visc50", "label": "Viscosity @ 50°C", "value": "18", "unit": "cSt"},
                            {"key": "sulfur", "label": "Sulfur", "value": "0.18", "unit": "wt%"},
                            {"key": "flash", "label": "Flash point", "value": "152", "unit": "°F"},
                        ],
                    },
                ],
            })
            self.assertEqual(res.status_code, 200)
            self.assertIn("Charybdis_BL_2611_099_2026-11-25.xlsx", res.headers.get("content-disposition", ""))

            wb = openpyxl.load_workbook(BytesIO(res.content), data_only=False)
            self.assertIn("Blend Sheet", wb.sheetnames)
            self.assertIn("Mixing Curve", wb.sheetnames)
            self.assertNotIn("Schedule", wb.sheetnames)
            self.assertTrue(any(s.startswith("Shore Tanks") for s in wb.sheetnames))

            ws = wb["Blend Sheet"]
            self.assertIn("LSFO Export Parcel 45kb", str(ws["A1"].value))
            # Check component volumes and live SUM formula
            formulas = [str(ws.cell(r, 4).value) for r in range(1, ws.max_row + 1) if ws.cell(r, 4).value is not None]
            self.assertTrue(any(f.startswith("=SUM(D") for f in formulas), f"Expected =SUM(D...) in {formulas}")
            # Check quality target & assumptions sections present
            col_a = [str(ws.cell(r, 1).value or "") for r in range(1, ws.max_row + 1)]
            self.assertTrue(any("BLENDED QUALITY VS. TARGET" in x for x in col_a))
            self.assertTrue(any("BLEND ASSUMPTIONS" in x for x in col_a))

            # 2) Hub mode export (Saved Blends + Shore Tanks, no Schedule)
            res_hub = c.post("/api/charybdis/calc/export.xlsx", json={
                "hub_only": True,
                "target_date": "2026-11-25",
            })
            self.assertEqual(res_hub.status_code, 200)
            wb_hub = openpyxl.load_workbook(BytesIO(res_hub.content), data_only=False)
            self.assertNotIn("Schedule", wb_hub.sheetnames)
            self.assertTrue(any(s.startswith("Shore Tanks") for s in wb_hub.sheetnames))

    def test_12_math_audit_overrides_d1250_d7152_coverage_and_economics(self):
        """Verify inline API/Al+Si override precedence, ASTM D1250 rho15, ASTM D7152 +0.7 VBI, solver parity, coverage & economics."""
        # 1) Inline API and Al+Si overrides must supersede stale SG / Density / Al+Si split rows on the COA
        overridden_stream = {
            "source_kind": "TANK",
            "label": "Tank 200-3 Overridden",
            "volume_bbl": 45000,
            "specs": [
                {"key": "api", "label": "API gravity", "value": "11.2", "unit": "°API", "_override": True},
                {"key": "sg", "label": "Specific gravity", "value": "0.9389", "unit": ""},
                {"key": "density", "label": "Density @ 15°C", "value": "938.0", "unit": "kg/m³"},
                {"key": "alsi", "label": "Aluminium + silicon", "value": "18", "unit": "mg/kg", "_override": True},
                {"key": "aluminium", "label": "Aluminium", "value": "25", "unit": "mg/kg"},
                {"key": "silicon", "label": "Silicon", "value": "29", "unit": "mg/kg"},
            ],
        }
        pred_ov = blending.predict_blend([overridden_stream])
        self.assertAlmostEqual(pred_ov["headline"]["api"], 11.2, places=2)
        # ASTM D1250: 11.20 °API -> SG 60/60 = 0.9916 -> Density @ 15.0°C = 991.0 kg/m³ (RMG 380 ceiling)
        self.assertAlmostEqual(pred_ov["headline"]["density"], 991.0, places=1)
        self.assertAlmostEqual(pred_ov["headline"]["alsi"], 18.0, places=1)

        # 2) ASTM D7152 (+0.7 MacCoull mass VBI) vs Refutas (+0.8 volumetric VBI) + exact solver round-trip with biases
        resid_and_cutter = [
            {
                "label": "Heavy Slurry",
                "volume_bbl": 36000,
                "cost_per_bbl": 62.0,
                "specs": [
                    {"key": "api", "value": "8.0", "unit": "°API"},
                    {"key": "visc50", "value": "2200", "unit": "cSt"},
                    {"key": "sulfur", "value": "2.40", "unit": "wt%"},
                    {"key": "flash", "value": "195", "unit": "°F"},
                    {"key": "alsi", "value": "80", "unit": "mg/kg"},
                ],
            },
            {
                "label": "Light Cutter",
                "volume_bbl": 9000,
                "specs": [
                    {"key": "api", "value": "31.0", "unit": "°API"},
                    {"key": "visc50", "value": "2.4", "unit": "cSt"},
                    {"key": "sulfur", "value": "0.08", "unit": "wt%"},
                ],
            },
        ]
        p_refutas = blending.predict_blend(resid_and_cutter, model_config={"visc_basis": "vol"})
        p_d7152 = blending.predict_blend(resid_and_cutter, model_config={"visc_basis": "mass"})
        self.assertNotAlmostEqual(p_refutas["headline"]["visc50"], p_d7152["headline"]["visc50"], places=0)
        # Coverage: Flash and Al+Si only reported on 36k / 45k = 80% of blend volume when normalize mode is active
        self.assertAlmostEqual(p_refutas["coverage"]["flash"], 80.0, places=1)
        self.assertAlmostEqual(p_refutas["coverage"]["alsi"], 80.0, places=1)
        # Partial cost guard: only 36k / 45k (80%) priced -> margin_total_usd is None
        p_partial_econ = blending.predict_blend(resid_and_cutter, sell_price_per_bbl=75.0)
        self.assertFalse(p_partial_econ["economics"]["all_costed"])
        self.assertAlmostEqual(p_partial_econ["economics"]["costed_pct"], 80.0, places=1)
        self.assertIsNone(p_partial_econ["economics"]["margin_total_usd"])

        # Net-shrunk barrel economics when all streams are priced
        fully_priced = [dict(resid_and_cutter[0]), {**resid_and_cutter[1], "cost_per_bbl": 82.0}]
        p_shrunk = blending.predict_blend(
            fully_priced,
            sell_price_per_bbl=78.0,
            model_config={"shrinkage_pct": 0.5},
        )
        self.assertTrue(p_shrunk["economics"]["all_costed"])
        gross_cost = 36000 * 62.0 + 9000 * 82.0
        net_vol = 45000 * (1.0 - 0.005)
        self.assertAlmostEqual(p_shrunk["total_bbl"], net_vol, places=1)
        self.assertAlmostEqual(p_shrunk["economics"]["avg_cost_per_bbl"], gross_cost / net_vol, places=3)

        # Solver round-trip under ASTM D7152 + viscosity bias + zero_trace Al+Si dilution
        cfg_complex = {"visc_basis": "mass", "visc_bias_cst": 6.0, "missing_spec_mode": "zero_trace"}
        sol_visc = blending.solve_two_component_target(
            fully_priced,
            comp_a_idx=0,
            comp_b_idx=1,
            target_key="visc50",
            target_value=380.0,
            total_bbl=45000,
            model_config=cfg_complex,
        )
        self.assertTrue(sol_visc["solved"])
        chk_visc = blending.predict_blend(sol_visc["components"], model_config=cfg_complex)
        self.assertAlmostEqual(chk_visc["headline"]["visc50"], 380.0, places=1)

        sol_alsi = blending.solve_two_component_target(
            fully_priced,
            comp_a_idx=0,
            comp_b_idx=1,
            target_key="alsi",
            target_value=60.0,
            total_bbl=45000,
            model_config=cfg_complex,
        )
        self.assertTrue(sol_alsi["solved"])
        chk_alsi = blending.predict_blend(sol_alsi["components"], model_config=cfg_complex)
        self.assertAlmostEqual(chk_alsi["headline"]["alsi"], 60.0, places=1)

    def test_9_first_principles_optimizer_parity_intents_pool_bnb_and_aims(self):
        """Verify exact physics parity (D7152, biases, zero_trace Al+Si dilution, CCAI SLP), honest intents
        (min_change, min_volume blend-off, max_volume, stream_priority, unpriced transparency), soft aims,
        semi-continuous floors, cardinality caps, custom railcar lot size, and API candidate shore tank pool."""
        # 1) Physics parity: ASTM D7152 + biases + zero_trace Al+Si dilution + CCAI ceiling
        slurry = {
            "source_kind": "TANK",
            "label": "High-Cat Slurry",
            "volume_bbl": 38000,
            "cost_per_bbl": 55.0,
            "specs": [
                {"key": "api", "value": "9.5", "unit": "°API"},
                {"key": "visc50", "value": "650", "unit": "cSt"},
                {"key": "sulfur", "value": "0.62", "unit": "wt%"},
                {"key": "alsi", "value": "85", "unit": "mg/kg"},
                {"key": "flash", "value": "205", "unit": "°F"},
            ],
        }
        clean_vlsfo_55cst = {
            "source_kind": "TANK",
            "label": "Tank 100-16 (55 cSt VLSFO)",
            "volume_bbl": 7000,
            "cost_per_bbl": 78.0,
            # Note: `alsi` intentionally omitted — under zero_trace it must dilute 85 mg/kg down to <= 60 mg/kg!
            "specs": [
                {"key": "api", "value": "19.2", "unit": "°API"},
                {"key": "visc50", "value": "55", "unit": "cSt"},
                {"key": "sulfur", "value": "0.32", "unit": "wt%"},
                {"key": "flash", "value": "172", "unit": "°F"},
            ],
        }
        cfg_p = {
            "visc_basis": "mass",
            "visc_bias_cst": 8.0,
            "sulfur_bias_wt": 0.02,
            "missing_spec_mode": "zero_trace",
        }
        lims_p = {
            "sulfur": {"max": 0.50},
            "visc50": {"max": 380.0},
            "alsi": {"max": 60.0},
            "ccai": {"max": 858.0},
        }
        opt_p = blending.optimize_blend(
            [slurry, clean_vlsfo_55cst],
            objective="min_change",
            target_total_bbl=45000,
            spec_profile="CUSTOM",
            custom_limits=lims_p,
            model_config=cfg_p,
        )
        self.assertEqual(opt_p["status"], "optimal")
        hl_p = opt_p["prediction"]["headline"]
        self.assertLessEqual(hl_p["sulfur"], 0.5005)
        self.assertLessEqual(hl_p["visc50"], 380.2)
        self.assertLessEqual(hl_p["alsi"], 60.1)
        self.assertLessEqual(hl_p["ccai"], 858.2)

        # 2) Distressed parcel blend-off calculator: pin 20,000 bbl of off-spec slurry, find MINIMUM total volume
        pinned_slurry = {**slurry, "volume_bbl": 20000, "is_fixed": True}
        cutter_rail_600 = {
            "source_kind": "RAIL",
            "label": "600-bbl Rail Cutter",
            "volume_bbl": 0,
            "input_unit": "CARS",
            "bbl_per_unit": 600.0,  # Custom 600 bbl/car (not hardcoded 550!)
            "max_bbl": 30000,
            "specs": clean_vlsfo_55cst["specs"],
        }
        blend_off = blending.optimize_blend(
            [pinned_slurry, cutter_rail_600],
            objective="min_volume",
            volume_mode="free",
            whole_railcars=True,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}, "visc50": {"max": 380.0}},
        )
        self.assertEqual(blend_off["status"], "optimal")
        rail_comp = blend_off["prediction"]["components"][1]
        self.assertAlmostEqual(rail_comp["volume_bbl"] % 600.0, 0.0, places=2)
        self.assertGreater(rail_comp["volume_bbl"], 0.0)
        self.assertLessEqual(blend_off["prediction"]["headline"]["sulfur"], 0.5005)

        # 3) Soft Aim cushion: Aim <= 0.46% S when reachable, and graceful flex when Aim <= 0.25% S is unreachable
        aim_hit = blending.optimize_blend(
            [slurry, clean_vlsfo_55cst],
            objective="min_cost",
            target_total_bbl=40000,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}},
            spec_aims={"sulfur": {"max": 0.46}},
        )
        self.assertEqual(aim_hit["status"], "optimal")
        self.assertLessEqual(aim_hit["prediction"]["headline"]["sulfur"], 0.461)
        # Shadow value reported when cost objective binds
        aim_unreachable = blending.optimize_blend(
            [slurry, clean_vlsfo_55cst],
            objective="min_cost",
            target_total_bbl=40000,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}},
            spec_aims={"sulfur": {"max": 0.20}},  # below purest stream (0.32% S), but Hard 0.50% S is still feasible!
        )
        self.assertEqual(aim_unreachable["status"], "optimal")
        self.assertTrue(len(aim_unreachable["soft_missed"]) >= 1)

        # 4) Cardinality (`max_active_streams=2`) & semi-continuous floor (`min_active_bbl=4000`) + unpriced stream transparency
        four_streams = [
            {**slurry, "volume_bbl": 10000, "max_bbl": 30000, "cost_per_bbl": None},  # unpriced -> $0 + flagged!
            {**clean_vlsfo_55cst, "label": "Cutter A", "volume_bbl": 10000, "max_bbl": 15000, "cost_per_bbl": 76.0},
            {**clean_vlsfo_55cst, "label": "Cutter B", "volume_bbl": 10000, "max_bbl": 25000, "cost_per_bbl": 79.0},
            {**clean_vlsfo_55cst, "label": "Cutter C", "volume_bbl": 10000, "max_bbl": 25000, "cost_per_bbl": 84.0},
        ]
        card_opt = blending.optimize_blend(
            four_streams,
            objective="min_cost",
            target_total_bbl=40000,
            max_active_streams=2,
            min_active_bbl=4000,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}},
        )
        self.assertEqual(card_opt["status"], "optimal")
        self.assertIn("High-Cat Slurry", card_opt["missing_cost_streams"])
        active_vols = [c["volume_bbl"] for c in card_opt["prediction"]["components"] if c["volume_bbl"] > 1e-3]
        self.assertLessEqual(len(active_vols), 2)
        for av in active_vols:
            self.assertGreaterEqual(av, 4000.0 - 1e-2)

        # 5) API Candidate Shore Tank Pool Discovery + Sister Strategy Alternatives
        with self.TestClient(self.app) as c:
            api_opt = c.post("/api/charybdis/calc/optimize", json={
                "blend_mode": "inline_out",
                "target_date": "2026-11-25",
                "spec_profile": "CUSTOM",
                "custom_limits": {"sulfur": {"max": 0.45}, "visc50": {"max": 380.0}},
                "objective": "max_volume",
                "volume_mode": "free",
                "allow_candidate_tanks": True,
                "max_active_streams": 2,
                "components": [],
            }).json()
            self.assertEqual(api_opt["engine_version"], 2)
            self.assertEqual(api_opt["status"], "optimal")
            self.assertGreater(len(api_opt["added_tanks"]), 0)
            self.assertLessEqual(len(api_opt["evaluation_result"]["components"]), 2)
            self.assertGreater(api_opt["evaluation_result"]["total_bbl"], 10000.0)
            self.assertIsInstance(api_opt["alternatives"], list)

    def test_10_headroom_tolerance_buffer_physics_giveaway_flex_and_api(self):
        """Verify 3–5% (default 4%) physics-aware headroom tolerance buffer across zero-origin and
        scale-shifted properties, min_giveaway stopping at buffered aims vs 0% riding hard limits,
        graceful soft flex inside hard limits, explicit spec_aims overrides, and HTTP API parity."""
        # 1) Direct physics-aware buffered aim math across 3%, 4% (default), 5%, and 0%
        custom_rmg = {
            "sulfur": {"max": 0.50},
            "visc50": {"min": 30.0, "max": 380.0},
            "api": {"min": 11.2},
            "flash": {"min": 140.0, "scale": "F"},
            "pour": {"max": 86.0, "scale": "F"},
            "alsi": {"max": 60.0},
            "ccai": {"max": 870.0},
        }
        aims_3 = blending.compute_headroom_aims("CUSTOM", headroom_pct=3.0, custom_limits=custom_rmg)
        aims_4 = blending.compute_headroom_aims("CUSTOM", headroom_pct=4.0, custom_limits=custom_rmg)
        aims_5 = blending.compute_headroom_aims("CUSTOM", headroom_pct=5.0, custom_limits=custom_rmg)
        aims_0 = blending.compute_headroom_aims("CUSTOM", headroom_pct=0.0, custom_limits=custom_rmg)

        self.assertEqual(aims_0, {})
        # Sulfur: 0.485 / 0.480 / 0.475
        self.assertAlmostEqual(aims_3["sulfur"]["max"], 0.485, places=4)
        self.assertAlmostEqual(aims_4["sulfur"]["max"], 0.480, places=4)
        self.assertAlmostEqual(aims_5["sulfur"]["max"], 0.475, places=4)
        # Viscosity 30-380: 31.2-364.8 at 4%
        self.assertAlmostEqual(aims_4["visc50"]["min"], 31.2, places=2)
        self.assertAlmostEqual(aims_4["visc50"]["max"], 364.8, places=2)
        # API 11.2 -> 11.54 (3%), 11.65 (4%), 11.76 (5%)
        self.assertAlmostEqual(aims_3["api"]["min"], 11.54, places=2)
        self.assertAlmostEqual(aims_4["api"]["min"], 11.65, places=2)
        self.assertAlmostEqual(aims_5["api"]["min"], 11.76, places=2)
        # Flash 140°F -> 143 / 144 / 145°F; Pour 86°F -> 83 / 82 / 81°F; negative/zero pour works cleanly
        self.assertAlmostEqual(aims_3["flash"]["min"], 143.0, places=1)
        self.assertAlmostEqual(aims_4["flash"]["min"], 144.0, places=1)
        self.assertAlmostEqual(aims_5["flash"]["min"], 145.0, places=1)
        self.assertAlmostEqual(aims_3["pour"]["max"], 83.0, places=1)
        self.assertAlmostEqual(aims_4["pour"]["max"], 82.0, places=1)
        self.assertAlmostEqual(aims_5["pour"]["max"], 81.0, places=1)
        zero_pour_aim = blending.compute_headroom_aims(
            "CUSTOM", headroom_pct=4.0, custom_limits={"pour": {"max": 0.0, "scale": "F"}}
        )
        self.assertAlmostEqual(zero_pour_aim["pour"]["max"], -4.0, places=1)
        # Al+Si 60 -> 58.2 (3%), 57.6 (4%), 57.0 (5%); CCAI 870 -> 866.0 (4%)
        self.assertAlmostEqual(aims_3["alsi"]["max"], 58.2, places=2)
        self.assertAlmostEqual(aims_4["alsi"]["max"], 57.6, places=2)
        self.assertAlmostEqual(aims_5["alsi"]["max"], 57.0, places=2)
        self.assertAlmostEqual(aims_4["ccai"]["max"], 866.0, places=1)
        # Platts RMG 380 density_api (991.0 kg/m³) -> 987.8 kg/m³ at 4%; narrow API window never crosses
        mf_aims = blending.compute_headroom_aims("USGC_MF_05", headroom_pct=4.0)
        self.assertAlmostEqual(mf_aims["density"]["max"], 987.8, places=2)
        srfo_aims = blending.compute_headroom_aims("USGC_LS_SRFO", headroom_pct=25.0)
        self.assertLess(srfo_aims["api"]["min"], srfo_aims["api"]["max"])

        # 2) min_giveaway with default 4% buffer stops at ~0.480% S and ~364.8 cSt, while headroom_pct=0 rides 0.500% / 380.0!
        sour_heavy = {
            "source_kind": "TANK",
            "label": "Sour Heavy Resid",
            "volume_bbl": 25000,
            "cost_per_bbl": 54.0,
            "specs": [
                {"key": "api", "value": "9.8", "unit": "°API"},
                {"key": "visc50", "value": "680", "unit": "cSt"},
                {"key": "sulfur", "value": "0.78", "unit": "wt%"},
                {"key": "flash", "value": "210", "unit": "°F"},
                {"key": "pour", "value": "92", "unit": "°F"},
                {"key": "alsi", "value": "74", "unit": "mg/kg"},
            ],
        }
        sweet_cutter = {
            "source_kind": "TANK",
            "label": "Clean LCO/VGO Cutter",
            "volume_bbl": 20000,
            "cost_per_bbl": 82.0,
            "specs": [
                {"key": "api", "value": "23.5", "unit": "°API"},
                {"key": "visc50", "value": "14", "unit": "cSt"},
                {"key": "sulfur", "value": "0.12", "unit": "wt%"},
                {"key": "flash", "value": "134", "unit": "°F"},
                {"key": "pour", "value": "20", "unit": "°F"},
                {"key": "alsi", "value": "4", "unit": "mg/kg"},
            ],
        }

        give_s_default = blending.optimize_blend(
            [sour_heavy, sweet_cutter],
            objective="min_giveaway",
            giveaway_spec="sulfur",
            target_total_bbl=45000,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}},
        )
        self.assertEqual(give_s_default["status"], "optimal")
        self.assertAlmostEqual(give_s_default["headroom_pct"], 4.0)
        self.assertAlmostEqual(give_s_default["prediction"]["headline"]["sulfur"], 0.480, places=3)
        self.assertEqual(give_s_default["buffer_flexed"], [])

        give_s_zero = blending.optimize_blend(
            [sour_heavy, sweet_cutter],
            objective="min_giveaway",
            giveaway_spec="sulfur",
            headroom_pct=0.0,
            target_total_bbl=45000,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}},
        )
        self.assertEqual(give_s_zero["status"], "optimal")
        self.assertAlmostEqual(give_s_zero["headroom_pct"], 0.0)
        self.assertAlmostEqual(give_s_zero["prediction"]["headline"]["sulfur"], 0.500, places=3)

        give_v_default = blending.optimize_blend(
            [sour_heavy, sweet_cutter],
            objective="min_giveaway",
            giveaway_spec="visc50",
            target_total_bbl=45000,
            spec_profile="CUSTOM",
            custom_limits={"visc50": {"max": 380.0}},
        )
        self.assertEqual(give_v_default["status"], "optimal")
        self.assertAlmostEqual(give_v_default["prediction"]["headline"]["visc50"], 364.8, places=1)

        give_v_zero = blending.optimize_blend(
            [sour_heavy, sweet_cutter],
            objective="min_giveaway",
            giveaway_spec="visc50",
            headroom_pct=0.0,
            target_total_bbl=45000,
            spec_profile="CUSTOM",
            custom_limits={"visc50": {"max": 380.0}},
        )
        self.assertAlmostEqual(give_v_zero["prediction"]["headline"]["visc50"], 380.0, places=1)

        # Verify 3% and 5% LP optimization stops across API, Flash, Pour, and Al+Si
        for pct, exp_api, exp_fl, exp_pr, exp_alsi in (
            (3.0, 11.54, 143.0, 83.0, 58.2),
            (5.0, 11.76, 145.0, 81.0, 57.0),
        ):
            r_api = blending.optimize_blend(
                [sour_heavy, sweet_cutter],
                objective="min_cost",
                headroom_pct=pct,
                target_total_bbl=45000,
                spec_profile="CUSTOM",
                custom_limits={"api": {"min": 11.2}},
            )
            self.assertAlmostEqual(r_api["prediction"]["headline"]["api"], exp_api, places=2)

            r_fl = blending.optimize_blend(
                [{**sour_heavy, "cost_per_bbl": 85.0}, {**sweet_cutter, "cost_per_bbl": 60.0}],
                objective="min_cost",
                headroom_pct=pct,
                target_total_bbl=45000,
                spec_profile="CUSTOM",
                custom_limits={"flash": {"min": 140.0, "scale": "F"}},
            )
            self.assertAlmostEqual(r_fl["prediction"]["headline"]["flash_f"], exp_fl, places=1)

            r_pr = blending.optimize_blend(
                [sour_heavy, sweet_cutter],
                objective="min_cost",
                headroom_pct=pct,
                target_total_bbl=45000,
                spec_profile="CUSTOM",
                custom_limits={"pour": {"max": 86.0, "scale": "F"}},
            )
            self.assertAlmostEqual(r_pr["prediction"]["headline"]["pour_f"], exp_pr, places=1)

            r_alsi = blending.optimize_blend(
                [sour_heavy, sweet_cutter],
                objective="min_cost",
                headroom_pct=pct,
                target_total_bbl=45000,
                spec_profile="CUSTOM",
                custom_limits={"alsi": {"max": 60.0}},
            )
            self.assertAlmostEqual(r_alsi["prediction"]["headline"]["alsi"], exp_alsi, places=1)

        # 3) Graceful soft flex when stream specs sit between buffered aim (0.48%) and hard limit (0.50%)
        tight_a = {
            "source_kind": "TANK",
            "label": "Tank A 0.488%S",
            "volume_bbl": 25000,
            "cost_per_bbl": 68.0,
            "specs": [{"key": "api", "value": "15.0"}, {"key": "visc50", "value": "180"}, {"key": "sulfur", "value": "0.488"}],
        }
        tight_b = {
            "source_kind": "TANK",
            "label": "Tank B 0.495%S",
            "volume_bbl": 20000,
            "cost_per_bbl": 64.0,
            "specs": [{"key": "api", "value": "14.5"}, {"key": "visc50", "value": "210"}, {"key": "sulfur", "value": "0.495"}],
        }
        flex_res = blending.optimize_blend(
            [tight_a, tight_b],
            objective="min_giveaway",
            giveaway_spec="sulfur",
            target_total_bbl=40000,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}},
        )
        # Because 0.480% is unreachable (minimum sulfur is 0.488%), soft aim penalty still pulls sulfur down to 0.488%
        # rather than riding 0.495%/0.500%, while status stays 'optimal' and buffer_flexed clearly notes the flex!
        self.assertEqual(flex_res["status"], "optimal")
        self.assertAlmostEqual(flex_res["prediction"]["headline"]["sulfur"], 0.488, places=3)
        self.assertEqual(len(flex_res["buffer_flexed"]), 1)
        self.assertIn("Sulfur (aim ≤ 0.48%, hard ≤ 0.50%)", flex_res["buffer_flexed"][0])

        # 4) Explicit `spec_aims` overrides `headroom_pct` on that property while preserving `headroom_pct` on others
        ov_res = blending.optimize_blend(
            [sour_heavy, sweet_cutter],
            objective="min_giveaway",
            giveaway_spec="sulfur",
            headroom_pct=4.0,
            spec_aims={"sulfur": {"max": 0.492}},
            target_total_bbl=45000,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}, "visc50": {"max": 380.0}},
        )
        self.assertEqual(ov_res["status"], "optimal")
        self.assertAlmostEqual(ov_res["effective_aims"]["sulfur"]["max"], 0.492, places=4)
        self.assertAlmostEqual(ov_res["effective_aims"]["visc50"]["max"], 364.8, places=1)
        self.assertAlmostEqual(ov_res["prediction"]["headline"]["sulfur"], 0.492, places=3)

        # 5) HTTP endpoint `/api/charybdis/calc/optimize` returns headroom_pct, effective_aims & buffer_flexed
        with self.TestClient(self.app) as c:
            api_buf = c.post("/api/charybdis/calc/optimize", json={
                "blend_mode": "what_if",
                "target_date": "2026-11-25",
                "spec_profile": "CUSTOM",
                "custom_limits": {"sulfur": {"max": 0.50}, "visc50": {"max": 380.0}},
                "objective": "min_giveaway",
                "giveaway_spec": "sulfur",
                "target_total_bbl": 45000,
                "components": [sour_heavy, sweet_cutter],
            }).json()
            self.assertEqual(api_buf["status"], "optimal")
            self.assertAlmostEqual(api_buf["headroom_pct"], 4.0)
            self.assertAlmostEqual(api_buf["effective_aims"]["sulfur"]["max"], 0.48, places=3)
            self.assertAlmostEqual(api_buf["evaluation_result"]["headline"]["sulfur"], 0.48, places=2)

            api_zero = c.post("/api/charybdis/calc/optimize", json={
                "blend_mode": "what_if",
                "target_date": "2026-11-25",
                "spec_profile": "CUSTOM",
                "custom_limits": {"sulfur": {"max": 0.50}},
                "objective": "min_giveaway",
                "giveaway_spec": "sulfur",
                "headroom_pct": 0,
                "target_total_bbl": 45000,
                "components": [sour_heavy, sweet_cutter],
            }).json()
            self.assertEqual(api_zero["status"], "optimal")
            self.assertAlmostEqual(api_zero["headroom_pct"], 0.0)
            self.assertEqual(api_zero["effective_aims"], {})
            self.assertAlmostEqual(api_zero["evaluation_result"]["headline"]["sulfur"], 0.50, places=2)

    def test_11_prefer_fewer_streams_and_sliver_consolidation(self):
        """Solver should prefer fewer streams and avoid blending 1% slivers of multiple tanks when feasible."""
        from app import blending

        def mk_stream(label, api, visc, sulfur, alsi, cost, vol=0.0, max_bbl=50000.0):
            return {
                "source_kind": "TANK",
                "label": label,
                "volume_bbl": vol,
                "input_qty": vol,
                "input_unit": "BBL",
                "cost_per_bbl": cost,
                "max_bbl": max_bbl,
                "is_fixed": False,
                "specs": [
                    {"key": "api", "value": str(api), "unit": "°API"},
                    {"key": "visc50", "value": str(visc), "unit": "cSt"},
                    {"key": "sulfur", "value": str(sulfur), "unit": "wt%"},
                    {"key": "alsi", "value": str(alsi), "unit": "mg/kg"},
                ],
            }

        # Case 1: Unpruned LP splits across 4 tanks (base + 3 small ~1.3% trim tanks) to chase pennies;
        # Default prefer_fewer_streams=True consolidates all 3 tiny slivers into 1 clean cutter tank (2 streams total)!
        base = mk_stream("Base Heavy", 11.4, 410.0, 0.53, 58.0, 60.0, vol=25000.0)
        trim_a = mk_stream("Trim A (1% cap)", 28.0, 12.0, 0.05, 5.0, 74.0, vol=0.0, max_bbl=400.0)   # 1.3% cap, cheapest trim
        trim_b = mk_stream("Trim B (1% cap)", 25.0, 15.0, 0.05, 5.0, 74.5, vol=0.0, max_bbl=400.0)   # 1.3% cap, 2nd cheapest
        trim_c = mk_stream("Trim C (full)", 24.0, 18.0, 0.06, 5.0, 75.0, vol=0.0, max_bbl=15000.0)   # full-size tank, $1/bbl more
        streams_sliver = [base, trim_a, trim_b, trim_c]
        limits_sliver = {"sulfur": {"max": 0.50}, "visc50": {"max": 380.0}, "alsi": {"max": 60.0}}

        unpruned = blending.optimize_blend(
            streams_sliver,
            objective="min_cost",
            target_total_bbl=30000.0,
            headroom_pct=0.0,
            prefer_fewer_streams=False,
            spec_profile="CUSTOM",
            custom_limits=limits_sliver,
        )
        unpruned_vols = [c["volume_bbl"] for c in unpruned["prediction"]["components"]]
        unpruned_active = sum(1 for v in unpruned_vols if v > 1.0)
        self.assertGreaterEqual(unpruned_active, 4, f"Expected unpruned LP to splinter across 4 tanks, got {unpruned_vols}")

        pruned = blending.optimize_blend(
            streams_sliver,
            objective="min_cost",
            target_total_bbl=30000.0,
            headroom_pct=0.0,
            prefer_fewer_streams=True,
            spec_profile="CUSTOM",
            custom_limits=limits_sliver,
        )
        pruned_vols = [c["volume_bbl"] for c in pruned["prediction"]["components"]]
        pruned_active = sum(1 for v in pruned_vols if v > 1.0)
        self.assertEqual(pruned["status"], "optimal")
        self.assertEqual(pruned_active, 2, f"Expected consolidation to 2 clean streams, got {pruned_vols}")
        self.assertEqual(pruned["active_streams"], 2)
        self.assertGreaterEqual(pruned["streams_consolidated"], 2)
        self.assertEqual(pruned_vols[1], 0.0)
        self.assertEqual(pruned_vols[2], 0.0)
        self.assertGreater(pruned_vols[3], 1000.0)
        self.assertLessEqual(pruned["prediction"]["headline"]["sulfur"], 0.50 + 1e-3)
        self.assertLessEqual(pruned["prediction"]["headline"]["visc50"], 380.0 + 0.2)

        # Case 2: Multiple redundant tanks at nearly identical cost -> collapses to 1 clean tank
        t1 = mk_stream("OnSpec 1", 14.0, 220.0, 0.42, 25.0, 70.00, vol=10000.0)
        t2 = mk_stream("OnSpec 2", 14.1, 215.0, 0.43, 24.0, 70.01, vol=10000.0)
        t3 = mk_stream("OnSpec 3", 13.9, 225.0, 0.41, 26.0, 70.02, vol=10000.0)
        red = blending.optimize_blend(
            [t1, t2, t3],
            objective="min_cost",
            target_total_bbl=30000.0,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}, "visc50": {"max": 380.0}},
        )
        red_vols = [c["volume_bbl"] for c in red["prediction"]["components"]]
        self.assertEqual(sum(1 for v in red_vols if v > 1.0), 1, f"Expected 1 tank, got {red_vols}")

        # Case 3: Genuine required small trim stream is NEVER dropped if hard specs require it
        barely_off = mk_stream("Barely High S", 13.0, 300.0, 0.515, 20.0, 60.0, vol=29000.0)
        only_sweet = mk_stream("Only Sweet Trim", 26.0, 12.0, 0.02, 2.0, 90.0, vol=1000.0)
        req_trim = blending.optimize_blend(
            [barely_off, only_sweet],
            objective="min_cost",
            target_total_bbl=30000.0,
            headroom_pct=0.0,
            prefer_fewer_streams=True,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}},
        )
        self.assertEqual(req_trim["status"], "optimal")
        self.assertGreater(req_trim["prediction"]["components"][1]["volume_bbl"], 500.0)
        self.assertLessEqual(req_trim["prediction"]["headline"]["sulfur"], 0.50 + 1e-3)

        # Case 4: `min_change` preserves intentional substantial user streams while avoiding unnecessary new slivers
        existing_a = mk_stream("Existing A", 14.0, 220.0, 0.42, 20.0, 70.0, vol=15000.0)
        existing_b = mk_stream("Existing B", 14.2, 210.0, 0.41, 18.0, 70.0, vol=10000.0)
        existing_c = mk_stream("Existing C", 13.8, 230.0, 0.43, 22.0, 70.0, vol=5000.0)
        keep_cur = blending.optimize_blend(
            [existing_a, existing_b, existing_c],
            objective="min_change",
            target_total_bbl=30000.0,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 0.50}, "visc50": {"max": 380.0}},
        )
        keep_vols = [c["volume_bbl"] for c in keep_cur["prediction"]["components"]]
        self.assertAlmostEqual(keep_vols[0], 15000.0, delta=5.0)
        self.assertAlmostEqual(keep_vols[1], 10000.0, delta=5.0)
        self.assertAlmostEqual(keep_vols[2], 5000.0, delta=5.0)

        # Case 5: HTTP `/api/charybdis/calc/optimize` exposes active_streams & streams_consolidated
        with self.TestClient(self.app) as c:
            r_api = c.post("/api/charybdis/calc/optimize", json={
                "blend_mode": "what_if",
                "target_date": "2026-11-25",
                "spec_profile": "CUSTOM",
                "custom_limits": limits_sliver,
                "objective": "min_cost",
                "headroom_pct": 0.0,
                "target_total_bbl": 30000.0,
                "components": streams_sliver,
            }).json()
            self.assertEqual(r_api["status"], "optimal")
            self.assertEqual(r_api["active_streams"], 2)
            self.assertGreaterEqual(r_api["streams_consolidated"], 2)

    def test_13_grade_economics_hsfo_into_lsfo_not_lsfo_into_hsfo(self):
        """Pricing-aware grade economics: prefer upgrading HSFO into LSFO, avoid downgrading LSFO into HSFO."""
        from app import blending

        def mk_tank(label, api, visc, sulfur, vol=0.0, max_bbl=50000.0, cost=None):
            return {
                "source_kind": "TANK",
                "label": label,
                "volume_bbl": vol,
                "input_qty": vol,
                "input_unit": "BBL",
                "cost_per_bbl": cost,
                "max_bbl": max_bbl,
                "is_fixed": False,
                "specs": [
                    {"key": "api", "value": str(api), "unit": "°API"},
                    {"key": "visc50", "value": str(visc), "unit": "cSt"},
                    {"key": "sulfur", "value": str(sulfur), "unit": "wt%"},
                ],
            }

        lsfo_clean = mk_tank("Tank LSFO (0.28% S)", 15.0, 180.0, 0.28, vol=0.0, max_bbl=50000.0)
        hsfo_heavy = mk_tank("Tank HSFO (2.50% S)", 12.2, 280.0, 2.50, vol=0.0, max_bbl=50000.0)
        # Isolate commercial grade selection from lab-only constraints.
        lsfo = {"spec_profile": "CUSTOM", "custom_limits": {"sulfur": {"max": .5}, "visc50": {"min": 30, "max": 380}}}
        hsfo = {"spec_profile": "CUSTOM", "custom_limits": {"sulfur": {"max": 3.5}, "visc50": {"max": 380}}}

        # 1) LSFO target (<= 0.50% S, buffered aim 0.48% S): solver actively upgrades HSFO into LSFO (~9% HSFO!)
        for obj_name in ("min_cost", "min_change", "max_volume"):
            res_lsfo = blending.optimize_blend(
                [lsfo_clean, hsfo_heavy],
                objective=obj_name,
                volume_mode="free" if obj_name == "max_volume" else "exact",
                target_total_bbl=None if obj_name == "max_volume" else 30000.0,
                **lsfo,
            )
            self.assertEqual(res_lsfo["status"], "optimal")
            self.assertEqual(res_lsfo["target_grade"], "LSFO")
            hsfo_vol = res_lsfo["prediction"]["components"][1]["volume_bbl"]
            self.assertGreater(hsfo_vol, 2000.0, f"{obj_name} should upgrade HSFO into LSFO, got {hsfo_vol}")
            self.assertGreater(res_lsfo["hsfo_in_lsfo_bbl"], 2000.0)
            self.assertLessEqual(res_lsfo["prediction"]["headline"]["sulfur"], 0.50 + 1e-3)

        # 2) HSFO target (<= 3.50% S): solver avoids downgrading LSFO into HSFO across min_cost, min_change, max_volume!
        hsfo_offspec_visc = mk_tank("Tank HSFO Offspec", 11.8, 420.0, 2.80, vol=20000.0, max_bbl=40000.0)
        hsfo_thin = mk_tank("Tank HSFO Thin", 13.5, 190.0, 2.40, vol=0.0, max_bbl=40000.0)
        lsfo_thinner = mk_tank("Tank LSFO Thinner", 18.0, 110.0, 0.30, vol=0.0, max_bbl=40000.0)

        # On min_change, LSFO Thinner would require fewer bbl to fix 420 cSt than HSFO Thin,
        # yet grade economics MUST pick HSFO Thin and use 0 bbl of LSFO!
        res_hsfo_mc = blending.optimize_blend(
            [hsfo_offspec_visc, hsfo_thin, lsfo_thinner],
            objective="min_change",
            target_total_bbl=30000.0,
            **hsfo,
        )
        self.assertEqual(res_hsfo_mc["status"], "optimal")
        self.assertEqual(res_hsfo_mc["target_grade"], "HSFO")
        self.assertEqual(res_hsfo_mc["prediction"]["components"][2]["volume_bbl"], 0.0)
        self.assertEqual(res_hsfo_mc["lsfo_in_hsfo_bbl"], 0.0)
        self.assertGreater(res_hsfo_mc["prediction"]["components"][1]["volume_bbl"], 5000.0)

        # On max_volume, HSFO target must NOT dump LSFO tanks just to pad HSFO volume!
        res_hsfo_mv = blending.optimize_blend(
            [hsfo_thin, lsfo_thinner],
            objective="max_volume",
            volume_mode="free",
            **hsfo,
        )
        self.assertEqual(res_hsfo_mv["status"], "optimal")
        self.assertEqual(res_hsfo_mv["prediction"]["components"][1]["volume_bbl"], 0.0)
        self.assertAlmostEqual(res_hsfo_mv["prediction"]["components"][0]["volume_bbl"], 40000.0, delta=5.0)

        # On unpriced min_cost, HSFO target uses 0 bbl LSFO
        res_hsfo_cost = blending.optimize_blend(
            [hsfo_thin, lsfo_thinner],
            objective="min_cost",
            target_total_bbl=30000.0,
            **hsfo,
        )
        self.assertEqual(res_hsfo_cost["prediction"]["components"][1]["volume_bbl"], 0.0)

        # 3) If LSFO is genuinely REQUIRED to meet HSFO hard specs (no thin HSFO available), solver uses minimum needed & flags it
        res_hsfo_req = blending.optimize_blend(
            [hsfo_offspec_visc, lsfo_thinner],
            objective="min_cost",
            target_total_bbl=30000.0,
            **hsfo,
        )
        self.assertEqual(res_hsfo_req["status"], "optimal")
        self.assertGreater(res_hsfo_req["lsfo_in_hsfo_bbl"], 0.0)
        self.assertLessEqual(res_hsfo_req["prediction"]["headline"]["visc50"], 380.2)

        # 4) Explicit user prices on min_cost are NEVER overridden by implied grade economics
        cheap_distressed_lsfo = mk_tank("Distressed LSFO", 15.0, 180.0, 0.30, cost=45.0)
        expensive_hsfo = mk_tank("Expensive HSFO", 12.2, 280.0, 2.50, cost=65.0)
        res_priced = blending.optimize_blend(
            [expensive_hsfo, cheap_distressed_lsfo],
            objective="min_cost",
            target_total_bbl=30000.0,
            **hsfo,
        )
        self.assertAlmostEqual(res_priced["prediction"]["components"][1]["volume_bbl"], 30000.0, delta=5.0)

        # 5) HTTP `/api/charybdis/calc/optimize` returns target_grade, hsfo_in_lsfo_bbl, lsfo_in_hsfo_bbl
        with self.TestClient(self.app) as c:
            r_api = c.post("/api/charybdis/calc/optimize", json={
                "blend_mode": "what_if",
                "target_date": "2026-11-25",
                **lsfo,
                "objective": "min_cost",
                "target_total_bbl": 30000.0,
                "components": [lsfo_clean, hsfo_heavy],
            }).json()
            self.assertEqual(r_api["status"], "optimal")
            self.assertEqual(r_api["target_grade"], "LSFO")
            self.assertGreater(r_api["hsfo_in_lsfo_bbl"], 2000.0)

    def test_14_spec_register_rmk500_ulo_sliders_guards_and_compat(self):
        """Verify all 5 Spec Register upgrades: RMK 500/PMI presets & overlays, ULO/Org-Cl optimization,
        economic API/Flash sliders, No-H2S-Scavenger & 125F delivery temp guards, and ATB+Slurry compat hints."""
        from app import blending, coa, platts_specs

        # 1) RMK 500 vs RMG 380 & Organic Chlorides COA parsing
        self.assertIn("ISO_RMK_500", platts_specs.PLATTS_PROFILES)
        self.assertIn("PMI_Q4_TERM", blending.BLEND_PROFILES)
        heavy_rmk = {
            "source_kind": "TANK",
            "label": "Heavy Maersk RMK",
            "volume_bbl": 30000.0,
            "specs": [
                {"key": "api", "value": "9.2", "unit": "°API"},
                {"key": "visc50", "value": "470", "unit": "cSt"},
                {"key": "sulfur", "value": "3.20", "unit": "wt%"},
                {"key": "carbon", "value": "19.2", "unit": "wt%"},
                {"key": "ash", "value": "0.13", "unit": "wt%"},
                {"key": "vanadium", "value": "410", "unit": "mg/kg"},
                {"key": "flash", "value": "165", "unit": "°F"},
                {"key": "pour", "value": "70", "unit": "°F"},
            ],
        }
        ev_rmk = blending.predict_blend([heavy_rmk], spec_profile="ISO_RMK_500")
        ev_rmg = blending.predict_blend([heavy_rmk], spec_profile="USGC_HSFO")
        self.assertEqual(ev_rmk["evaluation"]["breaches"], [])
        self.assertIn(ev_rmk["evaluation"]["status"], ("ok", "warn"))
        self.assertEqual(ev_rmg["evaluation"]["status"], "fail")

        parsed_cl = coa.read_specs("Organic Chlorides (D7536): 4.2 mg/kg\nTotal Chlorides: 18 mg/kg\n")
        by_k = {s["key"]: s["value"] for s in parsed_cl}
        self.assertEqual(by_k.get("organic_chlorides"), "4.2")
        self.assertEqual(by_k.get("chlorides"), "18")

        # 2) Valero Pajaritos ULO & Organic Chlorides linear optimization
        paj_dirty = {
            "source_kind": "TANK",
            "label": "Pajaritos HSFO High-ULO",
            "volume_bbl": 20000.0,
            "cost_per_bbl": 55.0,
            "specs": [
                {"key": "api", "value": "12.0", "unit": "°API"},
                {"key": "visc50", "value": "260", "unit": "cSt"},
                {"key": "sulfur", "value": "2.90", "unit": "wt%"},
                {"key": "phosphorus", "value": "8.0", "unit": "mg/kg"},
                {"key": "zinc", "value": "4.0", "unit": "mg/kg"},
                {"key": "calcium", "value": "30.0", "unit": "mg/kg"},
                {"key": "organic_chlorides", "value": "9.0", "unit": "mg/kg"},
            ],
        }
        clean_hsfo = {
            "source_kind": "TANK",
            "label": "Clean HSFO",
            "volume_bbl": 10000.0,
            "cost_per_bbl": 62.0,
            "specs": [
                {"key": "api", "value": "12.5", "unit": "°API"},
                {"key": "visc50", "value": "240", "unit": "cSt"},
                {"key": "sulfur", "value": "2.60", "unit": "wt%"},
                {"key": "phosphorus", "value": "0.5", "unit": "mg/kg"},
                {"key": "zinc", "value": "0.2", "unit": "mg/kg"},
                {"key": "calcium", "value": "2.0", "unit": "mg/kg"},
                {"key": "organic_chlorides", "value": "0.5", "unit": "mg/kg"},
            ],
        }
        valero_lims = {
            "sulfur": {"max": 3.50},
            "phosphorus": {"max": 5.0},
            "zinc": {"max": 2.0},
            "calcium": {"max": 20.0},
            "organic_chlorides": {"max": 5.0},
        }
        opt_ulo = blending.optimize_blend(
            [paj_dirty, clean_hsfo],
            objective="min_cost",
            target_total_bbl=30000.0,
            headroom_pct=0.0,
            spec_profile="CUSTOM",
            custom_limits=valero_lims,
        )
        self.assertEqual(opt_ulo["status"], "optimal")
        hl_u = opt_ulo["prediction"]["headline"]
        self.assertLessEqual(hl_u["phosphorus"], 5.05)
        self.assertLessEqual(hl_u["zinc"], 2.05)
        self.assertLessEqual(hl_u["calcium"], 20.1)
        self.assertLessEqual(hl_u["organic_chlorides"], 5.05)

        # 3) Economic Sliders (P66 Flash discount trade-off & Maersk API slider)
        low_fl = {
            "source_kind": "TANK",
            "label": "Low-Flash Pajaritos HSFO",
            "volume_bbl": 30000.0,
            "cost_per_bbl": 55.0,
            "specs": [
                {"key": "api", "value": "11.5", "unit": "°API"},
                {"key": "visc50", "value": "280", "unit": "cSt"},
                {"key": "sulfur", "value": "2.80", "unit": "wt%"},
                {"key": "flash", "value": "130", "unit": "°F"},
            ],
        }
        hi_fl = {
            "source_kind": "TANK",
            "label": "High-Flash Expensive HSFO",
            "volume_bbl": 0.0,
            "cost_per_bbl": 78.0,
            "specs": [
                {"key": "api", "value": "12.0", "unit": "°API"},
                {"key": "visc50", "value": "260", "unit": "cSt"},
                {"key": "sulfur", "value": "2.60", "unit": "wt%"},
                {"key": "flash", "value": "180", "unit": "°F"},
            ],
        }
        # Small flash discount ($0.05/bbl per °F = $0.50/bbl for 10°F) << $23/bbl cutter spread -> takes discount!
        opt_take_disc = blending.optimize_blend(
            [low_fl, hi_fl],
            objective="max_margin",
            sell_price_per_bbl=70.0,
            target_total_bbl=30000.0,
            headroom_pct=0.0,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 3.50}, "flash": {"min": 140, "scale": "F"}},
            soft_specs=["flash"],
            econ_sliders={"flash_basis_f": 140.0, "flash_discount_per_f": 0.05},
        )
        self.assertGreater(opt_take_disc["prediction"]["components"][0]["volume_bbl"], 29000.0)
        self.assertLess(opt_take_disc["prediction"]["economics"]["slider_adj_per_bbl"], -0.40)

        # Huge flash discount ($3.00/bbl per °F = $30/bbl) > cutter spread -> blends up to >= 140°F!
        opt_avoid_disc = blending.optimize_blend(
            [low_fl, hi_fl],
            objective="max_margin",
            sell_price_per_bbl=70.0,
            target_total_bbl=30000.0,
            headroom_pct=0.0,
            spec_profile="CUSTOM",
            custom_limits={"sulfur": {"max": 3.50}, "flash": {"min": 140, "scale": "F"}},
            soft_specs=["flash"],
            econ_sliders={"flash_basis_f": 140.0, "flash_discount_per_f": 3.00},
        )
        self.assertGreaterEqual(opt_avoid_disc["prediction"]["headline"]["flash_f"], 139.5)

        # 4) Operational Guards: Forbid H2S Scavenger + 125°F Max Delivery Temp check
        scav_cheap = {**clean_hsfo, "label": "Cheap Scavenger HSFO", "cost_per_bbl": 50.0, "h2s_scavenger_treated": True}
        untreated = {**clean_hsfo, "label": "Untreated HSFO", "cost_per_bbl": 60.0, "h2s_scavenger_treated": False}
        opt_no_scav = blending.optimize_blend(
            [scav_cheap, untreated],
            objective="min_cost",
            target_total_bbl=20000.0,
            forbid_h2s_scavenger=True,
            spec_profile="USGC_HSFO",
        )
        self.assertEqual(opt_no_scav["prediction"]["components"][0]["volume_bbl"], 0.0)
        self.assertAlmostEqual(opt_no_scav["prediction"]["components"][1]["volume_bbl"], 20000.0, delta=5.0)

        ev_scav_alert = blending.predict_blend([scav_cheap], forbid_h2s_scavenger=True, spec_profile="USGC_HSFO")
        self.assertTrue(any(a["code"] == "h2s_scavenger_forbidden" for a in ev_scav_alert["evaluation"]["alerts"]))

        high_pour_atb = {
            "source_kind": "TANK",
            "label": "Mt. Airy ATB ST 208",
            "volume_bbl": 15000.0,
            "specs": [
                {"key": "api", "value": "16.5", "unit": "°API"},
                {"key": "visc50", "value": "180", "unit": "cSt"},
                {"key": "sulfur", "value": "0.42", "unit": "wt%"},
                {"key": "pour", "value": "121", "unit": "°F"},
            ],
        }
        norco_slurry = {
            "source_kind": "TANK",
            "label": "Shell Norco Slurry WEB 274",
            "volume_bbl": 15000.0,
            "specs": [
                {"key": "api", "value": "2.5", "unit": "°API"},
                {"key": "visc50", "value": "350", "unit": "cSt"},
                {"key": "sulfur", "value": "0.95", "unit": "wt%"},
                {"key": "pour", "value": "40", "unit": "°F"},
            ],
        }
        ev_deliv = blending.predict_blend([high_pour_atb], delivery_temp_f=125.0, spec_profile="CUSTOM")
        self.assertEqual(ev_deliv["delivery_temp_check"]["status"], "fail")
        self.assertAlmostEqual(ev_deliv["delivery_temp_check"]["pour_margin_f"], 4.0, places=1)

        # 5) Compatibility (ATB + Slurry) & Wide-ΔAPI (14° spread) physics alerts
        ev_compat = blending.predict_blend([high_pour_atb, norco_slurry], spec_profile="CUSTOM")
        alert_codes = {a["code"] for a in ev_compat["evaluation"]["alerts"]}
        self.assertIn("feedstock_compatibility", alert_codes)
        self.assertIn("wide_spread_physics", alert_codes)

        # 6) HTTP API exposes counterparty_overlays & supports new evaluate/optimize fields
        with self.TestClient(self.app) as c:
            ctx_r = c.get("/api/charybdis/context").json()
            ov_codes = {o["code"] for o in ctx_r.get("counterparty_overlays", [])}
            self.assertIn("VALERO_PAJARITOS_ULO", ov_codes)
            self.assertIn("SUNOCO_API_CAP", ov_codes)
            self.assertIn("P66_PAJARITOS", ov_codes)

            ev_r = c.post("/api/charybdis/calc/evaluate", json={
                "blend_mode": "what_if",
                "spec_profile": "USGC_HSFO",
                "forbid_h2s_scavenger": True,
                "delivery_temp_f": 125.0,
                "components": [high_pour_atb],
            }).json()
            self.assertIsNotNone(ev_r.get("delivery_temp_check"))

    def test_15_saved_blend_as_input_drift_sync_and_cycle_guard(self):
        """Saved blends can be used as inputs into new blends with drift detection, refresh-live sync,
        duplication preservation, cycle guards, and safe schema 17 -> 18 migration."""
        from app import db

        # 1) Schema 17 -> 18 migration preserves existing blend_components and adds 'BLEND' + source_blend_id
        mig_path = self.tmp / "schema17_mig.db"
        mconn = db.connect(mig_path)
        db.init_db(mconn, safety_copy=False)
        # Simulate pre-v18 blend_components table (no 'BLEND' in CHECK and no source_blend_id column)
        mconn.execute("PRAGMA foreign_keys = OFF")
        mconn.execute("DROP TABLE blend_components")
        mconn.execute(
            """CREATE TABLE blend_components (
                id INTEGER PRIMARY KEY,
                blend_id INTEGER NOT NULL REFERENCES blends(id) ON DELETE CASCADE,
                source_kind TEXT NOT NULL DEFAULT 'TANK' CHECK (source_kind IN ('TANK','HEEL','VESSEL','BARGE','RAIL','TRUCK','TRANSFER','COUNTERPARTY_AVG','ADHOC')),
                tank_id TEXT REFERENCES tanks(id) ON DELETE SET NULL,
                delivery_unit_id INTEGER REFERENCES delivery_units(id) ON DELETE SET NULL,
                coa_id INTEGER,
                label TEXT NOT NULL,
                volume_bbl REAL NOT NULL DEFAULT 0,
                input_qty REAL,
                input_unit TEXT NOT NULL DEFAULT 'BBL' CHECK (input_unit IN ('BBL','KB','MT','CARS','PCT')),
                min_bbl REAL,
                max_bbl REAL,
                is_fixed INTEGER NOT NULL DEFAULT 0,
                cost_per_bbl REAL,
                specs_snapshot TEXT NOT NULL DEFAULT '[]',
                sort_order INTEGER NOT NULL DEFAULT 0
            )"""
        )
        mconn.execute("INSERT INTO blends (blend_code, name, status, target_date) VALUES ('BLD-MIG', 'Legacy Blend', 'potential', '2026-11-25')")
        bid_mig = mconn.execute("SELECT last_insert_rowid()").fetchone()[0]
        mconn.execute(
            "INSERT INTO blend_components (blend_id, source_kind, label, volume_bbl) VALUES (?, 'ADHOC', 'Legacy Stream', 10000)",
            (bid_mig,),
        )
        db.set_meta(mconn, "schema_version", "17")
        mconn.execute("PRAGMA foreign_keys = ON")
        mconn.commit()
        self.assertIn("blend_source_kind_v18", db.pending_upgrades(mconn))
        db.init_db(mconn, safety_copy=False)
        self.assertEqual(db.get_meta(mconn, "schema_version"), str(db.SCHEMA_VERSION))
        bc_cols = {r[1] for r in mconn.execute("PRAGMA table_info(blend_components)")}
        self.assertIn("source_blend_id", bc_cols)
        kept = mconn.execute("SELECT label, volume_bbl FROM blend_components WHERE blend_id = ?", (bid_mig,)).fetchall()
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["label"], "Legacy Stream")
        mconn.close()

        # 2) Save Blend A (pre-blend) and pull it into Blend B as a 'BLEND' input stream
        created_ids: list[int] = []
        with self.TestClient(self.app) as c:
            try:
                base_a = {
                    "name": "Pre-Blend Base A",
                    "status": "potential",
                    "blend_mode": "what_if",
                    "target_date": "2026-11-25",
                    "target_grade": "LSFO",
                    "spec_profile": "USGC_MF_05",
                    "components": [
                        {
                            "source_kind": "ADHOC",
                            "label": "Low-S Residuum",
                            "volume_bbl": 20000.0,
                            "cost_per_bbl": 62.0,
                            "specs": [
                                {"key": "api", "value": "14.0", "unit": "°API"},
                                {"key": "visc50", "value": "300", "unit": "cSt"},
                                {"key": "sulfur", "value": "0.40", "unit": "wt%"},
                            ],
                        },
                        {
                            "source_kind": "ADHOC",
                            "label": "Sweet Cutter",
                            "volume_bbl": 10000.0,
                            "cost_per_bbl": 74.0,
                            "specs": [
                                {"key": "api", "value": "26.0", "unit": "°API"},
                                {"key": "visc50", "value": "8", "unit": "cSt"},
                                {"key": "sulfur", "value": "0.10", "unit": "wt%"},
                            ],
                        },
                    ],
                }
                r_a = c.post("/api/blends", json=base_a)
                self.assertEqual(r_a.status_code, 200, r_a.text)
                blend_a = r_a.json()
                a_id = blend_a["id"]
                created_ids.append(a_id)
                a_sulfur = blend_a["headline"]["sulfur"]
                self.assertAlmostEqual(blend_a["economics"]["avg_cost_per_bbl"], 66.0, places=2)

                # Create Blend B referencing Blend A with specs omitted (auto-populates from Blend A's predicted_specs)
                r_b = c.post("/api/blends", json={
                    "name": "Final Cargo Blend B",
                    "status": "potential",
                    "blend_mode": "what_if",
                    "target_date": "2026-11-25",
                    "target_grade": "LSFO",
                    "spec_profile": "USGC_MF_05",
                    "components": [
                        {
                            "source_kind": "BLEND",
                            "source_blend_id": a_id,
                            "label": f"{blend_a['blend_code']} · {blend_a['name']}",
                            "volume_bbl": 30000.0,
                            "cost_per_bbl": blend_a["economics"]["avg_cost_per_bbl"],
                        },
                        {
                            "source_kind": "ADHOC",
                            "label": "HS Trim Stream",
                            "volume_bbl": 10000.0,
                            "cost_per_bbl": 54.0,
                            "specs": [
                                {"key": "api", "value": "12.0", "unit": "°API"},
                                {"key": "visc50", "value": "350", "unit": "cSt"},
                                {"key": "sulfur", "value": "1.00", "unit": "wt%"},
                            ],
                        },
                    ],
                })
                self.assertEqual(r_b.status_code, 200, r_b.text)
                blend_b = r_b.json()
                b_id = blend_b["id"]
                created_ids.append(b_id)
                self.assertEqual(blend_b["raw_components"][0]["source_kind"], "BLEND")
                self.assertEqual(blend_b["raw_components"][0]["source_blend_id"], a_id)
                self.assertEqual(blend_b["raw_components"][0]["source_blend_code"], blend_a["blend_code"])
                self.assertFalse(blend_b["has_drift"])
                # Blend B sulfur must sit cleanly between Blend A sulfur (~0.30%) and HS Trim (1.00%)
                b_sulfur_initial = blend_b["headline"]["sulfur"]
                self.assertGreater(b_sulfur_initial, a_sulfur)
                self.assertLess(b_sulfur_initial, 0.65)

                # 3) Optimize Blend B cleanly (source_blend_id component behaves like any blendable stream)
                r_opt = c.post("/api/charybdis/calc/optimize", json={
                    "blend_mode": "what_if",
                    "spec_profile": "CUSTOM",
                    "custom_limits": {"sulfur": {"max": 0.50}, "visc50": {"min": 30, "max": 380}},
                    "objective": "min_cost",
                    "target_total_bbl": 40000.0,
                    "components": blend_b["raw_components"],
                })
                self.assertEqual(r_opt.status_code, 200, r_opt.text)
                opt_res = r_opt.json()
                self.assertEqual(opt_res["status"], "optimal")
                self.assertLessEqual(opt_res["evaluation_result"]["headline"]["sulfur"], 0.501)
                self.assertEqual(opt_res["evaluation_result"]["components"][0]["source_blend_id"], a_id)

                # 4) Duplicating Blend B preserves source_blend_id
                r_dup = c.post(f"/api/blends/{b_id}/duplicate", json={"name": "Final Cargo Blend B Copy"})
                self.assertEqual(r_dup.status_code, 200, r_dup.text)
                dup_b = r_dup.json()
                created_ids.append(dup_b["id"])
                self.assertEqual(dup_b["raw_components"][0]["source_blend_id"], a_id)

                # 5) Direct and indirect circular references are rejected cleanly with 422
                r_self = c.put(f"/api/blends/{a_id}", json={
                    "components": [{"source_kind": "BLEND", "source_blend_id": a_id, "volume_bbl": 10000.0}],
                })
                self.assertEqual(r_self.status_code, 422)
                r_cycle = c.put(f"/api/blends/{a_id}", json={
                    "components": [{"source_kind": "BLEND", "source_blend_id": b_id, "volume_bbl": 10000.0}],
                })
                self.assertEqual(r_cycle.status_code, 422)

                # 6) Edit Blend A specs -> Blend B flags drift -> refresh-live syncs Blend B & clears drift
                r_upd_a = c.put(f"/api/blends/{a_id}", json={
                    "components": [
                        {
                            "source_kind": "ADHOC",
                            "label": "Higher-S Residuum",
                            "volume_bbl": 20000.0,
                            "specs": [
                                {"key": "api", "value": "14.0", "unit": "°API"},
                                {"key": "visc50", "value": "300", "unit": "cSt"},
                                {"key": "sulfur", "value": "0.80", "unit": "wt%"},
                            ],
                        },
                        base_a["components"][1],
                    ],
                })
                self.assertEqual(r_upd_a.status_code, 200, r_upd_a.text)
                b_drifted = c.get(f"/api/blends/{b_id}").json()
                self.assertTrue(b_drifted["has_drift"])
                self.assertEqual(b_drifted["drift_items"][0]["source_blend_id"], a_id)

                b_synced = c.post(f"/api/blends/{b_id}/refresh-live").json()
                self.assertFalse(b_synced["has_drift"])
                self.assertGreater(b_synced["headline"]["sulfur"], b_sulfur_initial + 0.10)
            finally:
                for cid in reversed(created_ids):
                    c.delete(f"/api/blends/{cid}")


    def test_16_edited_nested_sediment_stays_an_assumption_on_save_and_reload(self):
        created = []
        with self.TestClient(self.app) as c:
            try:
                def save(name, comps):
                    res = c.post("/api/blends", json={"name": name, "blend_mode": "what_if", "components": comps})
                    self.assertEqual(res.status_code, 200, res.text)
                    blend = res.json()
                    created.append(blend["id"])
                    return blend
                source = save("Lab-derived base", [{"source_kind": "ADHOC", "volume_bbl": 100,
                                                    "specs": [{"key": "tsp", "value": ".12"}]}])
                prior = next(r for r in source["predicted_specs"] if r["key"] == "tsp")
                self.assertEqual(prior["coverage_mass_pct"], 100)
                edited = {**prior, "value": ".02", "evidence": "assumption"}
                saved = save("Edited nested base", [{"source_kind": "BLEND", "source_blend_id": source["id"],
                                                     "volume_bbl": 100, "specs": [edited]}])
                for blend in (saved, c.get(f"/api/blends/{saved['id']}").json()):
                    entry = next(r for r in blend["raw_components"][0]["specs"] if r["key"] == "tsp")
                    self.assertEqual(entry["value"], ".02")
                    self.assertIn(entry["evidence"], ("assumption", "assumed"))
                    self.assertEqual(entry.get("coverage_mass_pct", 0), 0)
                    self.assertNotIn("tsp", {r["key"] for r in blend["predicted_specs"]})
            finally:
                for bid in reversed(created):
                    c.delete(f"/api/blends/{bid}")


if __name__ == "__main__":
    unittest.main()
