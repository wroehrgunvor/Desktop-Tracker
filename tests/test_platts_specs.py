"""Platts Americas Fuel Oil off-spec flagging tests (pre-load shore tanks, Refutas blends,
hand-blends, stale tank COAs, loaded barges/composites, Platts spec overrides, and Schema 14 upgrade).

Runs entirely inside an isolated temp directory; never touches the live DB or OneDrive.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, db  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
TODAY = "2026-11-24"


class PlattsSpecsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_platts_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"),
            "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"),
            "FOT_TODAY": TODAY,
            "FOT_NO_AUTO_BACKUP": "1",
        })
        db.set_active_path(os.environ["FOT_DB_PATH"])
        config.save_settings({"paperwork_since": "2026-11-01"})
        from fastapi.testclient import TestClient
        from app.api import app

        cls.app, cls.TestClient = app, TestClient
        cls.saved_state = {k: getattr(app.state, k, None) for k in ("hosting", "port")}
        app.state.hosting = False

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

    def _seed_tank_coa(self, tank_id: str, sample_date: str, specs: list[dict], doc_num: int):
        with db.session() as conn:
            with conn:
                cur = conn.execute(
                    "INSERT INTO documents (doc_type, filename, rel_path, sha256) VALUES ('COA', ?, ?, ?)",
                    (f"coa_{tank_id}_{doc_num}.pdf", f"Documents/Unassigned/coa_{doc_num}.pdf", f"sha_{tank_id}_{doc_num}"),
                )
                doc_id = cur.lastrowid
                conn.execute(
                    "INSERT INTO coas (document_id, tank_id, sample_date, lab, specs) VALUES (?, ?, ?, 'AmSpec', ?)",
                    (doc_id, tank_id, sample_date, json.dumps(specs)),
                )

    def test_1_hsfo_density_api_trap_slider_downgrade_and_profile_override(self):
        with self.TestClient(self.app) as c:
            meta = c.get("/api/meta").json()
            codes = [p["code"] for p in meta["platts_specs"]]
            self.assertIn("USGC_MF_05", codes)
            self.assertIn("USGC_HSFO", codes)
            self.assertIn("USGC_NO6_10", codes)
            self.assertIn("USGC_SLURRY", codes)

            # Seed BOSTCO HSFO Tank 100-14 with heavy 10.8 API (>991 kg/m3 RMG 380 cap of 11.2 API) and 0.88% S
            self._seed_tank_coa("100-14", "2026-11-20", [
                {"key": "api", "label": "API gravity", "value": "10.8", "unit": "°API"},
                {"key": "visc50", "label": "Viscosity @ 50°C", "value": "310", "unit": "cSt"},
                {"key": "sulfur", "label": "Sulfur", "value": "0.88", "unit": "wt%"},
                {"key": "flash", "label": "Flash point", "value": ">150", "unit": "°F"},
                {"key": "water", "label": "Water", "value": "0.20", "unit": "vol%"},
                {"key": "alsi", "label": "Aluminium + silicon", "value": "42", "unit": "mg/kg"},
            ], doc_num=1)

            m = c.post("/api/movements", json={
                "move_date": "2026-11-27", "window_start": "2026-11-26",
                "movement_type": "BARGE", "location": "BOSTCO", "description": "HSFO Platts sale",
            }).json()
            m = c.post(f"/api/movements/{m['id']}/deals", json={
                "side": "SELL", "counterparty": "Trafigura", "grade": "HSFO", "incoterm": "FOB",
                "contract_qty": 45, "contract_unit": "KB", "is_platts_window": True,
            }).json()
            deal_id = m["deals"][0]["id"]
            m = c.post(f"/api/movements/{m['id']}/tank-legs", json={
                "tank_id": "100-14", "planned_bbl": -45000,
            }).json()

            # Auto-maps HSFO -> USGC_HSFO and flags 10.8 °API < 11.2 °API (991 kg/m3 ceiling)
            pc = m["platts_check"]
            self.assertIsNotNone(pc)
            self.assertEqual(pc["profile_code"], "USGC_HSFO")
            self.assertEqual(pc["status"], "fail")
            self.assertEqual([b["key"] for b in pc["legs"][0]["breaches"]], ["density_api"])
            # Censored '>150 °F' flash passed cleanly without near-spec warning
            flash_row = next(r for r in pc["legs"][0]["rows"] if r["key"] == "flash")
            self.assertEqual(flash_row["status"], "ok")

            # Board summary & To Do list carry the platts_spec danger alert
            board_m = next(x for x in c.get("/api/board").json()["movements"] if x["id"] == m["id"])
            self.assertEqual(board_m["platts_status"]["status"], "fail")
            w = next(w for w in board_m["warnings"] if w["code"] == "platts_spec")
            self.assertEqual(w["severity"], "danger")
            todo_items = [x for x in c.get("/api/todo").json()["items"] if x["movement_id"] == m["id"] and x["key"] == "platts_spec"]
            self.assertEqual(len(todo_items), 1)
            self.assertEqual(todo_items[0]["severity"], "danger")

            # Ticking api_slider downgrades the 10.8 API benchmark deviation from 'fail' to 'slider'
            m = c.put(f"/api/deals/{deal_id}", json={"api_slider": True}).json()
            self.assertEqual(m["platts_check"]["status"], "ok")
            self.assertEqual(len(m["platts_check"]["legs"][0]["slider_rows"]), 1)
            self.assertFalse(any(w["code"] == "platts_spec" for w in m["warnings"]))

            # Untick api_slider, override Platts profile to USGC_SLURRY (min 1.0 API, max 1.0% S) -> 10.8 API & 0.88% S pass!
            m = c.put(f"/api/deals/{deal_id}", json={"api_slider": False, "platts_spec": "USGC_SLURRY"}).json()
            self.assertEqual(m["platts_check"]["profile_code"], "USGC_SLURRY")
            self.assertTrue(m["platts_check"]["legs"][0]["is_override"])
            self.assertEqual(m["platts_check"]["status"], "ok")

    def test_2_mf05_min_viscosity_missing_tsp_hand_blend_and_stale_tank_coa(self):
        with self.TestClient(self.app) as c:
            # Tank 30-1: light LSFO (22 cSt @ 50C < 30 cSt Platts floor!) and NO sediment/TSP row
            self._seed_tank_coa("30-1", "2026-11-18", [
                {"key": "api", "label": "API gravity", "value": "19.5", "unit": "°API"},
                {"key": "visc50", "label": "Viscosity @ 50°C", "value": "22.0", "unit": "cSt"},
                {"key": "sulfur", "label": "Sulfur", "value": "0.44", "unit": "wt%"},
                {"key": "flash", "label": "Flash point", "value": "158", "unit": "°F"},
            ], doc_num=2)

            # Tank 30-2: heavy LSFO (260 cSt @ 50C, 0.46% S, unspecified sediment 0.04%)
            self._seed_tank_coa("30-2", "2026-11-18", [
                {"key": "api", "label": "API gravity", "value": "14.2", "unit": "°API"},
                {"key": "visc50", "label": "Viscosity @ 50°C", "value": "260.0", "unit": "cSt"},
                {"key": "sulfur", "label": "Sulfur", "value": "0.46", "unit": "wt%"},
                {"key": "flash", "label": "Flash point", "value": "166", "unit": "°F"},
                {"key": "sediment", "label": "Sediment", "value": "0.04", "unit": "wt%"},
            ], doc_num=3)

            m = c.post("/api/movements", json={
                "move_date": "2026-11-28", "window_start": "2026-11-27",
                "movement_type": "BARGE", "location": "BOSTCO", "description": "0.5% MF Platts sale",
            }).json()
            m = c.post(f"/api/movements/{m['id']}/deals", json={
                "side": "SELL", "counterparty": "Vitol", "grade": "LSFO", "incoterm": "FOB",
                "contract_qty": 7000, "contract_unit": "MT", "is_platts_window": True,
            }).json()
            leg1 = c.post(f"/api/movements/{m['id']}/tank-legs", json={
                "tank_id": "30-1", "planned_bbl": -25000,
            }).json()

            # Single draw from 30-1: fails 30 cSt floor AND warns on missing TSP!
            pc1 = leg1["platts_check"]
            self.assertEqual(pc1["profile_code"], "USGC_MF_05")
            self.assertEqual(pc1["status"], "fail")
            self.assertEqual([b["key"] for b in pc1["legs"][0]["breaches"]], ["visc50"])
            alert_codes = [a["code"] for a in pc1["legs"][0]["alerts"]]
            self.assertIn("missing_tsp", alert_codes)

            # Add second shore tank 30-2 (-20,000 bbl): Refutas viscosity blend brings viscosity > 30 cSt,
            # BUT Platts 0.5%S MOC hand-blend prohibition fires as a warning!
            leg2 = c.post(f"/api/movements/{m['id']}/tank-legs", json={
                "tank_id": "30-2", "planned_bbl": -20000,
            }).json()
            pc2 = leg2["platts_check"]
            self.assertEqual(pc2["status"], "warn")
            self.assertEqual(pc2["legs"][0]["breaches"], [])
            visc_row = next(r for r in pc2["legs"][0]["rows"] if r["key"] == "visc50")
            self.assertEqual(visc_row["status"], "ok")
            self.assertIn("hand_blend", [a["code"] for a in pc2["legs"][0]["alerts"]])

            # Now record an inbound receipt into 30-2 on 2026-11-22 (after its 2026-11-18 COA sample_date):
            rec = c.post("/api/movements", json={
                "move_date": "2026-11-22", "movement_type": "BARGE", "location": "BOSTCO", "description": "Inbound LSFO",
            }).json()
            c.post(f"/api/movements/{rec['id']}/tank-legs", json={"tank_id": "30-2", "actual_bbl": 12000})
            refreshed = c.get(f"/api/movements/{m['id']}").json()
            alerts_after = refreshed["platts_check"]["legs"][0]["alerts"]
            self.assertIn("stale_tank_coa", [a["code"] for a in alerts_after])
            stale_txt = next(a["text"] for a in alerts_after if a["code"] == "stale_tank_coa")
            self.assertIn("12,000 bbl", stale_txt)

    def test_3_loaded_barges_catch_individual_barge_breach_and_ulo(self):
        with self.TestClient(self.app) as c:
            m = c.post("/api/movements", json={
                "move_date": "2026-11-29", "window_start": "2026-11-28",
                "movement_type": "BARGE", "location": "HOFTI", "description": "2-barge Platts 0.5% tow",
            }).json()
            m = c.post(f"/api/movements/{m['id']}/deals", json={
                "side": "SELL", "counterparty": "Mercuria", "grade": "VLSFO", "incoterm": "FOB",
                "contract_qty": 50, "contract_unit": "KB", "is_platts_window": True,
            }).json()

            # Add 2 barges: Barge A has 0.54% S (OFF-SPEC), Barge B has 0.42% S -> composite is 0.48% S (within 0.50%),
            # yet Scylla must still flag Barge A's individual 0.54% S breach!
            c.post(f"/api/movements/{m['id']}/units", json={
                "unit_type": "BARGE", "name": "KIRBY 28101", "volume_bbl": 25000, "sample_date": "2026-11-24",
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "16.5", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "120", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.54", "unit": "wt%"},
                    {"key": "flash", "label": "Flash point", "value": "164", "unit": "°F"},
                    {"key": "tsp", "label": "TSP", "value": "0.03", "unit": "wt%"},
                ],
            })
            res = c.post(f"/api/movements/{m['id']}/units", json={
                "unit_type": "BARGE", "name": "KIRBY 28102", "volume_bbl": 25000, "sample_date": "2026-11-24",
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "17.1", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "110", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.42", "unit": "wt%"},
                    {"key": "flash", "label": "Flash point", "value": "168", "unit": "°F"},
                    {"key": "tsp", "label": "TSP", "value": "0.03", "unit": "wt%"},
                ],
            }).json()

            pc = res["platts_check"]
            self.assertEqual(pc["status"], "fail")
            unit_alerts = [a for a in pc["legs"][0]["alerts"] if a["code"] == "unit_offspec"]
            self.assertEqual(len(unit_alerts), 1)
            self.assertIn("KIRBY 28101", unit_alerts[0]["text"])

            # Fix KIRBY 28101 sulfur to 0.46% S, then test ISO 8217 Used Lubricating Oil (Ca > 30 and Zn > 15)
            u1_id = res["delivery_units"][0]["id"]
            res_ok = c.put(f"/api/delivery-units/{u1_id}", json={
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "16.5", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "120", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.46", "unit": "wt%"},
                    {"key": "flash", "label": "Flash point", "value": "164", "unit": "°F"},
                    {"key": "tsp", "label": "TSP", "value": "0.03", "unit": "wt%"},
                ],
            }).json()
            # Both individual barges have passing TSP, but the *composite* has no blend measurement.
            self.assertEqual(res_ok["platts_check"]["status"], "warn")
            tsp = next(r for r in res_ok["platts_check"]["legs"][0]["rows"] if r["key"] == "tsp")
            self.assertEqual((tsp["status"], tsp["evidence"]), ("unverified", "baseline"))

            # Add ULO metals (Ca 42, Zn 22) -> triggers ISO 8217 ULO breach
            res_ulo = c.put(f"/api/delivery-units/{u1_id}", json={
                "specs": [
                    {"key": "api", "label": "API gravity", "value": "16.5", "unit": "°API"},
                    {"key": "visc50", "label": "Viscosity @ 50°C", "value": "120", "unit": "cSt"},
                    {"key": "sulfur", "label": "Sulfur", "value": "0.46", "unit": "wt%"},
                    {"key": "flash", "label": "Flash point", "value": "164", "unit": "°F"},
                    {"key": "tsp", "label": "TSP", "value": "0.03", "unit": "wt%"},
                    {"key": "calcium", "label": "Calcium", "value": "42", "unit": "mg/kg"},
                    {"key": "zinc", "label": "Zinc", "value": "22", "unit": "mg/kg"},
                ],
            }).json()
            self.assertEqual(res_ulo["platts_check"]["status"], "fail")

    def test_4_schema_13_database_gains_platts_spec_without_rebuild_copy(self):
        path = self.tmp / "s13" / "tracker.db"
        path.parent.mkdir()
        conn = db.connect(path)
        try:
            db.init_db(conn, safety_copy=False)
            conn.execute("ALTER TABLE deal_legs DROP COLUMN platts_spec")
            db.set_meta(conn, "schema_version", "13")
            conn.commit()
        finally:
            conn.close()

        conn = db.connect(path)
        try:
            self.assertEqual(db.pending_upgrades(conn), ["adjustments"])
            db.init_db(conn, safety_copy=True)
            self.assertEqual(db.pending_upgrades(conn), [])
            self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
            cols = {r[1] for r in conn.execute("PRAGMA table_info(deal_legs)")}
            self.assertIn("platts_spec", cols)
        finally:
            conn.close()
        self.assertEqual(list((path.parent / "PreUpgrade").glob("tracker_before_*")), [])

    def test_5_only_upcoming_offspec_deals_are_flagged_never_past_or_completed_deals(self):
        with self.TestClient(self.app) as c:
            # Ensure Tank 100-14 currently holds off-spec HSFO (10.5 API < 11.2 API Platts floor)
            self._seed_tank_coa("100-14", "2026-11-23", [
                {"key": "api", "label": "API gravity", "value": "10.5", "unit": "°API"},
                {"key": "visc50", "label": "Viscosity @ 50°C", "value": "320", "unit": "cSt"},
                {"key": "sulfur", "label": "Sulfur", "value": "2.40", "unit": "wt%"},
                {"key": "flash", "label": "Flash point", "value": "165", "unit": "°F"},
            ], doc_num=10)

            # And Tank 100-16 holds ON-SPEC 0.5% Marine Fuel (even close to limit at 0.48% S, and without a TSP row)
            self._seed_tank_coa("100-16", "2026-11-23", [
                {"key": "api", "label": "API gravity", "value": "15.2", "unit": "°API"},
                {"key": "visc50", "label": "Viscosity @ 50°C", "value": "185", "unit": "cSt"},
                {"key": "sulfur", "label": "Sulfur", "value": "0.48", "unit": "wt%"},
                {"key": "flash", "label": "Flash point", "value": "162", "unit": "°F"},
            ], doc_num=11)

            # 1) Past Platts SELL deals (across Booked, Nominated, Gauged, Actualized) out of off-spec Tank 100-14
            past_ids = []
            for idx, (day, stage) in enumerate([
                ("2026-11-10", "Actualized"),
                ("2026-11-15", "Gauged"),
                ("2026-11-19", "Nominated"),
                ("2026-11-23", "Booked"),
            ]):
                pm = c.post("/api/movements", json={
                    "move_date": day, "stage": stage,
                    "movement_type": "BARGE", "location": "BOSTCO", "description": f"Past Platts sale {idx}",
                }).json()
                c.post(f"/api/movements/{pm['id']}/deals", json={
                    "side": "SELL", "counterparty": "Glencore", "grade": "HSFO", "incoterm": "FOB",
                    "contract_qty": 40, "contract_unit": "KB", "is_platts_window": True,
                })
                pm = c.post(f"/api/movements/{pm['id']}/tank-legs", json={
                    "tank_id": "100-14",
                    "actual_bbl": -40000 if stage in ("Gauged", "Actualized") else None,
                    "planned_bbl": -40000,
                }).json()
                self.assertIsNone(pm["platts_check"], f"Past deal on {day} ({stage}) should have no platts_check")
                self.assertFalse(any(w["code"] == "platts_spec" for w in pm["warnings"]))
                past_ids.append(pm["id"])

            # 2) Same-day / upcoming deals that have already moved (Actualized or Gauged without barge COA)
            for stage in ("Gauged", "Actualized"):
                lm = c.post("/api/movements", json={
                    "move_date": TODAY, "stage": stage,
                    "movement_type": "BARGE", "location": "BOSTCO", "description": f"Already lifted {stage}",
                }).json()
                c.post(f"/api/movements/{lm['id']}/deals", json={
                    "side": "SELL", "counterparty": "Castleton", "grade": "HSFO", "incoterm": "FOB",
                    "contract_qty": 30, "contract_unit": "KB", "is_platts_window": True,
                })
                lm = c.post(f"/api/movements/{lm['id']}/tank-legs", json={
                    "tank_id": "100-14", "actual_bbl": -30000, "planned_bbl": -30000,
                }).json()
                self.assertIsNone(lm["platts_check"])
                self.assertFalse(any(w["code"] == "platts_spec" for w in lm["warnings"]))
                past_ids.append(lm["id"])

            # 3) Upcoming Platts SELL deal marked out of ON-SPEC Tank 100-16 (0.48% S, no TSP row) -> NO board/todo flag!
            ok_m = c.post("/api/movements", json={
                "move_date": "2026-11-26", "stage": "Nominated",
                "movement_type": "BARGE", "location": "BOSTCO", "description": "Upcoming on-spec 0.5% sale",
            }).json()
            c.post(f"/api/movements/{ok_m['id']}/deals", json={
                "side": "SELL", "counterparty": "BP", "grade": "LSFO", "incoterm": "FOB",
                "contract_qty": 45, "contract_unit": "KB", "is_platts_window": True,
            })
            ok_m = c.post(f"/api/movements/{ok_m['id']}/tank-legs", json={
                "tank_id": "100-16", "planned_bbl": -45000,
            }).json()
            self.assertFalse(any(w["code"] == "platts_spec" for w in ok_m["warnings"]))

            # 4) Upcoming Platts SELL deal (today & future, pre-gauge) marked out of OFF-SPEC Tank 100-14 -> FLAGGED!
            bad_m = c.post("/api/movements", json={
                "move_date": TODAY, "stage": "Nominated",
                "movement_type": "BARGE", "location": "BOSTCO", "description": "Today upcoming off-spec HSFO sale",
            }).json()
            c.post(f"/api/movements/{bad_m['id']}/deals", json={
                "side": "SELL", "counterparty": "Chevron", "grade": "HSFO", "incoterm": "FOB",
                "contract_qty": 45, "contract_unit": "KB", "is_platts_window": True,
            })
            bad_m = c.post(f"/api/movements/{bad_m['id']}/tank-legs", json={
                "tank_id": "100-14", "planned_bbl": -45000,
            }).json()
            self.assertEqual(bad_m["platts_check"]["status"], "fail")
            self.assertTrue(any(w["code"] == "platts_spec" for w in bad_m["warnings"]))

            # Verify /api/board and /api/todo across all of them
            board_by_id = {x["id"]: x for x in c.get("/api/board").json()["movements"]}
            todo_platts_ids = {x["movement_id"] for x in c.get("/api/todo").json()["items"] if x["key"] == "platts_spec"}

            for pid in past_ids:
                self.assertIsNone(board_by_id[pid]["platts_status"])
                self.assertFalse(any(w["code"] == "platts_spec" for w in board_by_id[pid]["warnings"]))
                self.assertNotIn(pid, todo_platts_ids)

            self.assertNotEqual(board_by_id[ok_m["id"]]["platts_status"]["status"], "fail")
            self.assertFalse(any(w["code"] == "platts_spec" for w in board_by_id[ok_m["id"]]["warnings"]))
            self.assertNotIn(ok_m["id"], todo_platts_ids)

            self.assertEqual(board_by_id[bad_m["id"]]["platts_status"]["status"], "fail")
            self.assertIn(bad_m["id"], todo_platts_ids)

    def test_6_rmg380_11_2_api_boundary_matches_platts_and_astm_d1250(self):
        """Platts USGC/USAC RMG 380 (991.0 kg/m³ @ 15°C under ASTM D1250) sets min API = 11.2 °API, not 11.3."""
        from app import platts_specs

        at_112 = platts_specs.evaluate_specs([{"key": "api", "value": "11.2", "unit": "°API"}], "USGC_HSFO")
        self.assertNotEqual(at_112["status"], "fail")
        at_112_mf = platts_specs.evaluate_specs(
            [{"key": "api", "value": "11.2", "unit": "°API"}, {"key": "sediment", "value": "0.04", "unit": "wt%"}],
            "USGC_MF_05",
        )
        self.assertNotEqual(at_112_mf["status"], "fail")

        below_112 = platts_specs.evaluate_specs([{"key": "api", "value": "11.1", "unit": "°API"}], "USGC_HSFO")
        self.assertEqual(below_112["status"], "fail")
        self.assertEqual([b["key"] for b in below_112["breaches"]], ["density_api"])

    def test_7_unverified_sediment_recipe_is_returned_without_on_spec_alternatives(self):
        body = {
            "blend_mode": "what_if", "target_total_bbl": 2000, "spec_profile": "CUSTOM",
            "custom_limits": {"sulfur": {"max": .5}, "tsp": {"max": .1}}, "objective": "min_cost",
            "components": [{"source_kind": "ADHOC", "label": f"Stream {i}", "volume_bbl": 1000,
                            "max_bbl": 3000, "cost_per_bbl": 50 + i,
                            "specs": [{"key": "sulfur", "value": str(.1 + i * .7)},
                                      {"key": "tsp", "value": ".04"}]} for i in range(2)],
        }
        with self.TestClient(self.app) as c:
            response = c.post("/api/charybdis/calc/optimize", json=body)
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            self.assertEqual(result["status"], "unverified")
            self.assertEqual(result["solver_status"], "optimal")
            self.assertTrue(result["alternatives"])
            for other in result["alternatives"]:
                self.assertEqual((other["solver_status"], other["status"]), ("optimal", "unverified"))
                self.assertEqual(other["unverified_specs"], ["tsp"])
                self.assertEqual(other["sediment_evidence"]["tsp"]["evidence"], "baseline")
                self.assertNotIn("on-spec", other["label"].lower())
            self.assertEqual(result["evaluation_result"]["total_bbl"], 2000)
            self.assertEqual(result["evaluation_result"]["sediment_evidence"]["tsp"]["coverage_mass_pct"], 100)
            failure = c.post("/api/charybdis/calc/solve-ratio", json={**body, "target_key": "tsp", "target_value": .06})
            self.assertEqual(failure.status_code, 422)


    def test_8_modeled_tsp_on_board_flags_todo_schedule_export_and_drawer(self):
        from app import export_xlsx
        from datetime import date

        with self.TestClient(self.app) as c:
            m = c.post("/api/movements", json={"move_date": "2026-12-01", "movement_type": "BARGE",
                                               "location": "HOFTI", "description": "Platts TSP evidence test"}).json()
            mid = m["id"]
            c.post(f"/api/movements/{mid}/deals", json={"side": "SELL", "grade": "VLSFO", "counterparty": "Test",
                                                        "contract_qty": 2, "contract_unit": "KB", "is_platts_window": True})
            def parcel(name, specs, **extra):
                reply = c.post(f"/api/movements/{mid}/units", json={"name": name, "unit_type": "BARGE",
                               "volume_bbl": 1000, "specs": specs, **extra})
                self.assertEqual(reply.status_code, 200, reply.text)
                return reply.json()

            def surfaces():
                b = next(x for x in c.get("/api/board").json()["movements"] if x["id"] == mid)
                items = [x for x in c.get("/api/todo").json()["items"] if x["movement_id"] == mid]
                return b, items

            def tsp(value, **metadata):
                return {"key": "tsp", "label": "TSP", "unit": "wt%", "value": value, **metadata}

            # A transfer forecast alone is not a cargo sample (even at 100% represented mass).
            m = parcel("Forecast", [tsp("≤0.02", evidence="baseline", coverage_mass_pct=100)], lab="CHARYBDIS PREDICTED")
            r = next(r for r in m["platts_check"]["legs"][0]["rows"] if r["key"] == "tsp")
            self.assertEqual((r["loaded_status"], r["loaded_evidence"], r["loaded_coverage_mass_pct"]),
                             ("unverified", "baseline", 100))
            self.assertIn("≤0.02", r["loaded_reading"])
            b, items = surfaces()
            self.assertEqual((b["platts_status"]["status"], b["platts_status"]["unverified_assays"]), ("warn", ["TSP"]))
            self.assertEqual([w["severity"] for w in b["warnings"] if w["code"] == "platts_verify"], ["warning"])
            flag = next(x for x in items if x["key"] == "platts_verify")
            self.assertEqual(flag["target"]["key"], "platts_verify")
            self.assertIn("TSP unverified", flag["text"])
            self.assertIn("100% mass coverage", flag["detail"])
            with db.session() as conn:
                sheet = export_xlsx.build_workbook(conn, date.fromisoformat(TODAY))["Schedule"]
                warnings = next(r[-2] for r in sheet.values if r[-1] == b["move_code"])
                self.assertIn("TSP unverified", warnings)
            c.post("/api/todo/done", json={"movement_id": mid, "line": flag["line"]}).raise_for_status()
            ack_board, _ = surfaces()
            self.assertEqual(ack_board["platts_status"]["unverified_assays"], ["TSP"])
            self.assertIn("platts_verify", [w["code"] for w in ack_board["warnings"]])
            c.post("/api/todo/reopen", json={"movement_id": mid, "line": flag["line"]}).raise_for_status()

            # Use two shore inputs, one without TSP, to check that the drawer keeps
            # the shore baseline's own coverage when a real cargo lab supersedes it.
            for tid, n, rows in [("30-1", 81, [tsp("0.04")]), ("30-2", 82, [])]:
                self._seed_tank_coa(tid, "2026-11-30", [{"key": "sg", "value": "0.95"}, *rows], n)
                c.post(f"/api/movements/{mid}/tank-legs", json={"tank_id": tid, "planned_bbl": -1000}).raise_for_status()
            m = parcel("Measured A", [tsp("0.04")], lab="Lab", sample_date=TODAY)
            r = next(r for r in m["platts_check"]["legs"][0]["rows"] if r["key"] == "tsp")
            self.assertEqual((r["shore_evidence"], r["shore_status"], r["shore_coverage_mass_pct"]), ("baseline", "unverified", 50))
            self.assertEqual((r["loaded_evidence"], r["loaded_status"], r["status"]), ("measured", "ok", "ok"))
            b, items = surfaces()
            self.assertEqual(b["platts_status"]["status"], "ok")
            self.assertNotIn("platts_verify", [x["key"] for x in items])

            # Two real samples form a modeled composite; another parameter's proven failure must stay red.
            m = parcel("Measured B", [tsp("0.06"), {"key": "sulfur", "value": "0.8", "unit": "wt%"}], lab="Lab", sample_date=TODAY)
            b, items = surfaces()
            self.assertEqual(b["platts_status"]["status"], "fail")
            self.assertEqual({x["key"]: x["severity"] for x in items if x["key"].startswith("platts")},
                             {"platts_verify": "warning", "platts_spec": "danger"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
