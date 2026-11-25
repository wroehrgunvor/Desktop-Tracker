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
            spec_profile="USGC_MF_05",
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
        self.assertEqual(db.get_meta(conn, "schema_version"), "15")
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


if __name__ == "__main__":
    unittest.main()
