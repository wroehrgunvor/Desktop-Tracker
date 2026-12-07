"""Tests for Charybdis practical compatibility & sediment stability screening:
  1. COA & shorthand parsing for SBN, IN, P-value, S-value, ASTM D4740 Spot Test, and SARA Saturates
  2. ASTM D7157 SBN/IN compatibility math & partial coverage
  3. Shell P-value / D7157 S-value non-averaging
  4. SARA / Colloidal Instability Index (CII) with method-consistent asphaltenes & no n-paraffins substitution
  5. Desk solvency roles (stated vs auto-inferred) + compatibility risk banner
  6. ASTM D4740 Spot Test backcast intake & revision
  7. Similar Past Lab Blends lookup & ranking
  8. DB schema v22 migration & XLSX export compatibility block
"""
from __future__ import annotations

import io
import os
import sqlite3
import tempfile
import unittest

import openpyxl
from fastapi.testclient import TestClient

from app import api, blending, coa, db, export_xlsx


def _spec(key, value, unit="", **extra):
    lbl = coa.SPECS[key][0] if key in coa.SPECS else key
    return {"key": key, "label": lbl, "value": str(value), "unit": unit or (coa.SPECS[key][1] if key in coa.SPECS else ""), **extra}


class CompatibilityUnitTests(unittest.TestCase):
    def test_coa_and_shorthand_parsing_for_compatibility_keys(self):
        text = (
            "Solubility Blending Number (SBN) ASTM D7157 96.5\n"
            "Insolubility Number (IN) ASTM D7157 38.2\n"
            "S-value ASTM D7157 2.53\n"
            "P-value SMS 1600 1.65\n"
            "Spot Test ASTM D4740 #2\n"
            "Total Saturates 54.0 wt%\n"
            "Sample taken in Houston on 2026-12-01\n"
        )
        rows = coa.read_specs(text)
        by_key = {r["key"]: r["value"] for r in rows}
        self.assertEqual(by_key["sbn"], "96.5")
        self.assertEqual(by_key["in_num"], "38.2")
        self.assertEqual(by_key["s_value"], "2.53")
        self.assertEqual(by_key["p_value"], "1.65")
        self.assertEqual(by_key["spot_test"], "2")
        self.assertEqual(by_key["saturates"], "54.0")
        self.assertNotIn("n_paraffins", by_key)

        # Ensure shorthand parses all 6 keys including #2 spot notation
        sh = api._parse_shorthand_specs("SBN 88, IN 41, P-val 1.4, S-val 2.1, Spot #3, Sat 52, Arom 31, Resins 11")
        sh_map = {r["key"]: r["value"] for r in sh}
        self.assertEqual(sh_map, {
            "sbn": "88", "in_num": "41", "p_value": "1.4", "s_value": "2.1",
            "spot_test": "3", "saturates": "52", "aromatics": "31", "resins": "11",
        })

    def test_d7157_sbn_in_compatible_borderline_and_incompatible(self):
        # Incompatible: 50% SBN 35 / IN 0 paraffinic cutter + 50% SBN 70 / IN 60 cracked resid -> SBN_mix = 52.5 < IN_max 60 (ratio 0.88)
        comps = [
            {"label": "Paraffinic Cutter", "volume_bbl": 25000, "specs": [_spec("api", 28), _spec("sbn", 35), _spec("in_num", 0)]},
            {"label": "Cracked Pitch", "volume_bbl": 25000, "specs": [_spec("api", 8), _spec("sbn", 70), _spec("in_num", 60)]},
        ]
        res = blending.predict_blend(comps)
        compat = res["compatibility"]
        self.assertEqual(compat["level"], "high")
        self.assertEqual(compat["sbn_in"]["sbn_mix"], 52.5)
        self.assertEqual(compat["sbn_in"]["max_in"], 60.0)
        self.assertEqual(compat["sbn_in"]["max_in_stream"], "Cracked Pitch")
        self.assertEqual(compat["sbn_in"]["ratio"], 0.88)
        self.assertEqual(compat["sbn_in"]["status"], "incompatible")
        self.assertTrue(compat["sbn_in"]["complete"])

        # Add aromatic stabilizer (SBN 125, IN 10): 25k cutter + 25k pitch + 50k slurry -> SBN_mix = 88.75, ratio = 1.48 -> compatible
        comps_stab = comps + [
            {"label": "FCC Slurry", "volume_bbl": 50000, "specs": [_spec("api", 4), _spec("sbn", 125), _spec("in_num", 10)]},
        ]
        res2 = blending.predict_blend(comps_stab)
        self.assertEqual(res2["compatibility"]["sbn_in"]["status"], "compatible")
        self.assertGreaterEqual(res2["compatibility"]["sbn_in"]["ratio"], 1.3)

    def test_p_value_not_averaged_and_flags_weakest_stream(self):
        comps = [
            {"label": "Stable Stream", "volume_bbl": 40000, "specs": [_spec("api", 15), _spec("p_value", 2.4)]},
            {"label": "Marginal Resid", "volume_bbl": 10000, "specs": [_spec("api", 10), _spec("p_value", 1.05)]},
        ]
        res = blending.predict_blend(comps)
        c = res["compatibility"]
        self.assertEqual(c["level"], "high")
        self.assertEqual(c["p_value"]["min_value"], 1.05)
        self.assertEqual(c["p_value"]["min_stream"], "Marginal Resid")
        self.assertEqual(c["p_value"]["status"], "unstable")

    def test_sara_cii_strict_method_consistency_and_no_n_paraffins_substitution(self):
        # n_paraffins alone must NOT produce a SARA CII
        comps_npar = [
            {"label": "Stream A", "volume_bbl": 50000, "specs": [
                _spec("api", 14), _spec("n_paraffins", 55), _spec("aromatics", 30), _spec("resins", 10), _spec("asphaltenes_c7", 5),
            ]},
        ]
        res_npar = blending.predict_blend(comps_npar)
        self.assertIsNone(res_npar["compatibility"]["sara"]["cii"])

        # Complete C7 SARA: (55 + 8) / (27 + 10) = 63 / 37 = 1.70 -> unstable
        comps_cii = [
            {"label": "Waxy Blend", "volume_bbl": 50000, "specs": [
                _spec("api", 14), _spec("saturates", 55), _spec("aromatics", 27), _spec("resins", 10), _spec("asphaltenes_c7", 8),
            ]},
        ]
        res_cii = blending.predict_blend(comps_cii)
        sara = res_cii["compatibility"]["sara"]
        self.assertEqual(sara["cii"], 1.7)
        self.assertEqual(sara["status"], "unstable")
        self.assertEqual(sara["asphaltene_basis"], "C7")
        self.assertTrue(sara["complete"])
        self.assertEqual(res_cii["compatibility"]["level"], "high")

        # Mixing C5 on stream A and C7 on stream B must NOT combine them into 100% coverage
        comps_mixed = [
            {"label": "A", "volume_bbl": 25000, "specs": [
                _spec("api", 14), _spec("saturates", 40), _spec("aromatics", 40), _spec("resins", 15), _spec("asphaltenes_c5", 5),
            ]},
            {"label": "B", "volume_bbl": 25000, "specs": [
                _spec("api", 14), _spec("saturates", 40), _spec("aromatics", 40), _spec("resins", 15), _spec("asphaltenes_c7", 5),
            ]},
        ]
        res_mix = blending.predict_blend(comps_mixed)
        self.assertTrue(res_mix["compatibility"]["sara"]["asphaltene_method_mixed"])
        self.assertLess(res_mix["compatibility"]["sara"]["coverage_mass_pct"], 99.9)
        self.assertFalse(res_mix["compatibility"]["sara"]["complete"])

    def test_desk_solvency_roles_high_watch_low_and_never_verifies_tsp(self):
        # Stated asphaltenic + paraffinic without stabilizer -> high risk; TSP remains unverified baseline
        comps = [
            {"label": "Resid A", "volume_bbl": 30000, "solvency_role": "asphaltenic",
             "specs": [_spec("api", 12), _spec("sulfur", 0.45), _spec("visc50", 180), _spec("tsp", 0.05)]},
            {"label": "Cutter B", "volume_bbl": 20000, "solvency_role": "paraffinic",
             "specs": [_spec("api", 24), _spec("sulfur", 0.15), _spec("visc50", 12), _spec("tsp", 0.05)]},
        ]
        res = blending.predict_blend(comps, spec_profile="USGC_MF_05")
        self.assertEqual(res["compatibility"]["level"], "high")
        self.assertEqual(res["compatibility"]["roles"]["asphaltenic_vol_pct"], 60.0)
        self.assertEqual(res["compatibility"]["roles"]["paraffinic_vol_pct"], 40.0)
        # Critical guardrail: compatibility screen NEVER marks contractual TSP as passed
        tsp_row = res["evaluation"]["by_key"]["tsp"]
        self.assertEqual(tsp_row["status"], "unverified")

        # Add 25% stabilizer -> downgrades from high to watch
        comps_with_stab = comps + [
            {"label": "Aromatic LCO", "volume_bbl": 15000, "solvency_role": "stabilizer",
             "specs": [_spec("api", 16), _spec("sulfur", 0.30), _spec("visc50", 6)]},
        ]
        res2 = blending.predict_blend(comps_with_stab, spec_profile="USGC_MF_05")
        self.assertEqual(res2["compatibility"]["level"], "watch")
        self.assertGreater(res2["compatibility"]["roles"]["stabilizer_vol_pct"], 20.0)

    def test_rmg_coa_and_extended_lab_composition_estimator(self):
        # 1. Pure RMG COAs (no name hints!) across all 4 core archetypes
        rmg_streams = [
            # Paraffinic / Waxy: dens 925, visc 120 -> CCAI ~812, pour 75°F, MCR 3.5%
            {"label": "Stream 1", "volume_bbl": 10000, "specs": [
                _spec("density", 925, "kg/m³"), _spec("visc50", 120, "cSt"),
                _spec("pour", 75, "°F"), _spec("carbon", 3.5, "wt%"),
            ]},
            # Naphthenic / Balanced: dens 968, visc 180 -> CCAI ~847, pour 10°F, MCR 7.5%
            {"label": "Stream 2", "volume_bbl": 10000, "specs": [
                _spec("density", 968, "kg/m³"), _spec("visc50", 180, "cSt"),
                _spec("pour", 10, "°F"), _spec("carbon", 7.5, "wt%"),
            ]},
            # Asphaltenic / Cracked Resid: dens 1005, visc 380 -> CCAI ~871, MCR 16%, V 140, Ni 50
            {"label": "Stream 3", "volume_bbl": 10000, "specs": [
                _spec("density", 1005, "kg/m³"), _spec("visc50", 380, "cSt"),
                _spec("pour", 35, "°F"), _spec("carbon", 16.0, "wt%"),
                _spec("vanadium", 140, "mg/kg"), _spec("nickel", 50, "mg/kg"),
            ]},
            # Aromatic Stabilizer (FCC Slurry): dens 1040, visc 95 -> CCAI ~931, Al+Si 85, MCR 8%
            {"label": "Stream 4", "volume_bbl": 10000, "specs": [
                _spec("density", 1040, "kg/m³"), _spec("visc50", 95, "cSt"),
                _spec("pour", 20, "°F"), _spec("alsi", 85, "mg/kg"), _spec("carbon", 8.0, "wt%"),
            ]},
        ]
        res = blending.predict_blend(rmg_streams)
        ests = [c["composition_estimate"] for c in res["components"]]
        self.assertEqual([e["archetype"] for e in ests], [
            "paraffinic", "naphthenic", "asphaltenic", "aromatic_stabilizer",
        ])
        self.assertEqual([c["solvency_role_effective"] for c in res["components"]], [
            "paraffinic", "neutral", "asphaltenic", "stabilizer",
        ])
        # MCR-implied C7 asphaltene estimate on Asphaltenic stream (16 * 0.35..0.55 = 5.6..8.8)
        self.assertEqual(ests[2]["est_c7_asphaltenes_range"], [5.6, 8.8])
        self.assertEqual(ests[0]["basis"], "rmg_coa")

        # 2. Combo / Pre-blended contradiction detection + aged sediment jump
        combo_streams = [
            # Paraffinic base + FCC slurry combo (high pour + Al+Si 65 + high CCAI)
            {"label": "VLSFO Combo", "volume_bbl": 20000, "specs": [
                _spec("density", 985, "kg/m³"), _spec("visc50", 110, "cSt"),
                _spec("pour", 72, "°F"), _spec("alsi", 65, "mg/kg"), _spec("carbon", 5.0, "wt%"),
            ]},
            # Asphaltenic + Paraffinic combo (high MCR 13% + high pour 68°F + TSE->TSP jump)
            {"label": "Unstable Combo", "volume_bbl": 20000, "specs": [
                _spec("density", 965, "kg/m³"), _spec("visc50", 65, "cSt"),
                _spec("pour", 68, "°F"), _spec("carbon", 13.0, "wt%"),
                _spec("tse", 0.02, "wt%"), _spec("tsp", 0.14, "wt%"),
            ]},
        ]
        res_combo = blending.predict_blend(combo_streams)
        self.assertEqual(res_combo["components"][0]["composition_estimate"]["archetype"], "combo_paraffinic_aromatic")
        self.assertEqual(res_combo["components"][1]["composition_estimate"]["archetype"], "combo_asphaltenic_paraffinic")
        self.assertTrue(len(res_combo["components"][1]["composition_estimate"]["warnings"]) >= 2)
        self.assertIn(res_combo["compatibility"]["level"], ("watch", "high"))

        # 3. Detailed lab analysis: BMCI, Watson K, SARA saturates split with Pour, and C5-C7 gap
        lab_txt = "BMCI 78\nWatson K 10.9\n"
        parsed = {r["key"]: r["value"] for r in coa.read_specs(lab_txt)}
        self.assertEqual(parsed["bmci"], "78")
        self.assertEqual(parsed["watson_k"], "10.9")

        lab_streams = [
            # High saturates + LOW pour -> Naphthenic (high confidence)
            {"label": "Lab Naphthenic", "volume_bbl": 25000, "specs": [
                _spec("saturates", 64, "wt%"), _spec("pour", 15, "°F"), _spec("aniline", 150, "°F"),
            ]},
            # Narrow C5-C7 gap on cracked asphaltenic resid
            {"label": "Lab Cracked", "volume_bbl": 25000, "specs": [
                _spec("asphaltenes_c5", 8.0, "wt%"), _spec("asphaltenes_c7", 7.2, "wt%"),
                _spec("resins", 6.0, "wt%"), _spec("bmci", 45),
            ]},
        ]
        res_lab = blending.predict_blend(lab_streams)
        self.assertEqual(res_lab["components"][0]["composition_estimate"]["archetype"], "naphthenic")
        self.assertEqual(res_lab["components"][0]["composition_estimate"]["confidence"], "high")
        self.assertTrue(any("C5−C7" in w for w in res_lab["components"][1]["composition_estimate"]["warnings"]))
        self.assertTrue(any("Resin/Asphaltene" in w for w in res_lab["components"][1]["composition_estimate"]["warnings"]))


class CompatibilityApiAndStorageTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from unittest.mock import patch

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = Path(tmp.name)
        self.tmp_path = p
        self.db_path = p / "compat_test.db"
        env = patch.dict(os.environ, {
            "FOT_HOME": str(p / "home"),
            "FOT_CLOUD_ROOT": str(p / "cloud"),
            "FOT_DB_PATH": str(self.db_path),
            "FOT_NO_AUTO_BACKUP": "1",
            "FOT_TODAY": "2026-12-07",
        })
        env.start()
        self.addCleanup(env.stop)
        old = db._active_path
        db.set_active_path(self.db_path)
        self.addCleanup(setattr, db, "_active_path", old)
        client_cm = TestClient(api.app)
        self.client = client_cm.__enter__()
        self.addCleanup(client_cm.__exit__, None, None, None)

    def test_v22_schema_persists_solvency_role_spot_backcast_and_similar_blends(self):
        # 1. Create a historical blend with stated solvency_role & source_lot
        create_res = self.client.post("/api/blends", json={
            "name": "Hist Waxy + Cracked Blend",
            "spec_profile": "USGC_MF_05",
            "components": [
                {"source_kind": "ADHOC", "label": "Tank 200-7 Cracked Resid", "volume_bbl": 30000,
                 "source_lot": "LOT-CRACK-01", "feedstock_family": "PITCH", "solvency_role": "asphaltenic",
                 "specs": [_spec("api", 11.5), _spec("visc50", 240), _spec("sulfur", 0.48), _spec("tsp", 0.05)]},
                {"source_kind": "ADHOC", "label": "LSSR Paraffinic", "volume_bbl": 20000,
                 "source_lot": "LOT-WAX-02", "feedstock_family": "LSSR", "solvency_role": "paraffinic",
                 "specs": [_spec("api", 23.0), _spec("visc50", 18), _spec("sulfur", 0.18), _spec("tsp", 0.05)]},
            ],
        })
        self.assertEqual(create_res.status_code, 200, create_res.text)
        blend = create_res.json()
        bid = blend["id"]
        self.assertEqual(blend["components"][0]["solvency_role"], "asphaltenic")
        self.assertEqual(blend["components"][1]["solvency_role"], "paraffinic")

        # 2. Record a hand-blend backcast with Spot Test #4 and measured TSP spike 0.42 wt%
        bc_res = self.client.post(f"/api/blends/{bid}/backcasts", json={
            "sample_type": "hand_blend",
            "sample_ref": "HB-2026-01",
            "sample_date": "2026-12-05",
            "lab": "AmSpec",
            "spot_test": "4",
            "measured_specs": [_spec("tsp", "0.42", "wt%")],
        })
        self.assertEqual(bc_res.status_code, 200, bc_res.text)
        bc_blend = bc_res.json()
        deltas_by_key = {d["key"]: d for d in bc_blend["backcast"]["deltas"]}
        self.assertIn("spot_test", deltas_by_key)
        self.assertEqual(deltas_by_key["spot_test"]["actual"], 4.0)
        self.assertIsNone(deltas_by_key["spot_test"]["delta"])

        # 3. Evaluate a new draft with similar lots/roles and verify Similar Past Blends returns it with TSP spike
        eval_res = self.client.post("/api/charybdis/calc/evaluate", json={
            "include_similar": True,
            "spec_profile": "USGC_MF_05",
            "components": [
                {"source_kind": "ADHOC", "label": "Cracked Resid Fresh", "volume_bbl": 32000,
                 "source_lot": "LOT-CRACK-01", "feedstock_family": "PITCH", "solvency_role": "asphaltenic",
                 "specs": [_spec("api", 11.5), _spec("visc50", 240), _spec("sulfur", 0.48), _spec("tsp", 0.05)]},
                {"source_kind": "ADHOC", "label": "LSSR Fresh", "volume_bbl": 18000,
                 "source_lot": "LOT-WAX-02", "feedstock_family": "LSSR", "solvency_role": "paraffinic",
                 "specs": [_spec("api", 23.0), _spec("visc50", 18), _spec("sulfur", 0.18), _spec("tsp", 0.05)]},
            ],
        })
        self.assertEqual(eval_res.status_code, 200, eval_res.text)
        data = eval_res.json()
        self.assertEqual(data["compatibility"]["level"], "high")
        self.assertEqual(len(data["similar_blends"]), 1)
        hit = data["similar_blends"][0]
        self.assertEqual(hit["blend_id"], bid)
        self.assertGreaterEqual(hit["match_score"], 85)
        self.assertEqual(hit["lab_results"]["spot_test"]["value"], "4")
        self.assertEqual(hit["lab_results"]["tsp"]["value"], "0.42")
        self.assertAlmostEqual(hit["tsp_spike"], 0.37, places=3)

        # 4. Also test dedicated /api/charybdis/calc/similar-blends endpoint with exclude_blend_id
        sim_excl = self.client.post("/api/charybdis/calc/similar-blends", json={
            "exclude_blend_id": bid,
            "components": [{"label": "A", "volume_bbl": 30000, "source_lot": "LOT-CRACK-01"}],
        })
        self.assertEqual(sim_excl.status_code, 200)
        self.assertEqual(sim_excl.json()["matches"], [])

        # 5. Export XLSX includes Solvency role column and Compatibility Screen section
        xlsx_bytes = export_xlsx.build_charybdis_blend_workbook(
            {"name": "Compat Export", "components": blend["components"]},
            data,
        )
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
        ws = wb.active
        all_text = "\n".join(str(cell.value or "") for row in ws.iter_rows() for cell in row)
        self.assertIn("Solvency role", all_text)
        self.assertIn("COMPATIBILITY & SEDIMENT STABILITY SCREEN", all_text)
        self.assertIn("High Compatibility Risk", all_text)

    def test_v21_to_v22_upgrade_adds_solvency_role_idempotently(self):
        from contextlib import closing

        with closing(sqlite3.connect(self.db_path)) as conn:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(blend_components)")}
            self.assertIn("solvency_role", cols)
            ver = int(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
            self.assertEqual(ver, 22)
        # Drop solvency_role and set schema_version=21, then run db.init_db() to verify automatic v21->v22 upgrade
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("ALTER TABLE blend_components DROP COLUMN solvency_role")
            conn.execute("UPDATE meta SET value='21' WHERE key='schema_version'")
            conn.commit()
        with closing(db.connect(self.db_path)) as conn:
            db.init_db(conn, safety_copy=False)
            cols2 = {r[1] for r in conn.execute("PRAGMA table_info(blend_components)")}
            self.assertIn("solvency_role", cols2)
            ver2 = int(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
            self.assertEqual(ver2, 22)


if __name__ == "__main__":
    unittest.main()
