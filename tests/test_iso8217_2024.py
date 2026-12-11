"""Tests for ISO 8217:2024 (7th Edition) & ISO 8217:2010 (4th Edition) blend model updates."""
from __future__ import annotations

import unittest

from app import blending, coa, platts_specs


class Iso8217ModelTests(unittest.TestCase):
    def test_profile_catalog_covers_all_iso8217_2024_and_2010_tables(self):
        expected_2024 = {
            # Table 1: Distillate & Bio-Distillate
            "ISO24_DMX", "ISO24_DMA", "ISO24_DFA", "ISO24_DMZ", "ISO24_DFZ", "ISO24_DMB", "ISO24_DFB",
            # Table 2: Residual <= 0.50% S (-0,5 & -0,1)
            "ISO24_RMA20_05", "ISO24_RME180_05", "ISO24_RMG380_05", "ISO24_RMK500_05",
            "ISO24_RMA20_01", "ISO24_RME180_01", "ISO24_RMG380_01", "ISO24_RMK500_01",
            # Table 3: Bio-Residual RF
            "ISO24_RF20", "ISO24_RF80", "ISO24_RF180", "ISO24_RF380", "ISO24_RF500",
            # Table 4: Residual > 0.50% S HSFO (H)
            "ISO24_RME180H", "ISO24_RMG180H", "ISO24_RMG380H", "ISO24_RMK500H", "ISO24_RMK700H",
        }
        expected_2010 = {
            "ISO10_RMA10", "ISO10_RMB30", "ISO10_RMD80", "ISO10_RME180",
            "ISO10_RMG380", "ISO10_RMK700", "ISO10_DMA", "ISO10_DMB",
        }
        self.assertTrue(expected_2024.issubset(blending.BLEND_PROFILES.keys()))
        self.assertTrue(expected_2010.issubset(blending.BLEND_PROFILES.keys()))
        # Existing Platts deal profiles remain untouched
        for platts_code in ("USGC_MF_05", "USGC_HSFO", "ISO_RMK_500", "USGC_NO6_10", "USGC_SLURRY", "USGC_LCO"):
            self.assertIn(platts_code, platts_specs.PLATTS_PROFILES)

    def test_redline_2010_vs_2024_visc50_minimums_and_rma20_vs_rma10(self):
        # 95 cSt VLSFO passes ISO 8217:2010 RMG 380 (no min viscosity) but fails ISO 8217:2024 RMG 380-0,5 (min 120 cSt)
        specs_95cst = [
            {"key": "sulfur", "value": "0.46", "unit": "wt%"},
            {"key": "visc50", "value": "95.0", "unit": "cSt"},
            {"key": "density", "value": "975.0", "unit": "kg/m³"},
            {"key": "flash", "value": "68", "unit": "°C"},
            {"key": "pour", "value": "15", "unit": "°C"},
            {"key": "tsp", "value": "0.04", "unit": "wt%"},
        ]
        ev_2010 = platts_specs.evaluate_specs(specs_95cst, "ISO10_RMG380")
        ev_2024 = platts_specs.evaluate_specs(specs_95cst, "ISO24_RMG380_05")
        self.assertEqual(ev_2010["status"], "ok")
        self.assertEqual(ev_2024["status"], "fail")
        self.assertEqual([b["key"] for b in ev_2024["breaches"]], ["visc50"])
        # Same fuel fits ISO 8217:2024 RME 180-0,5 (20-180 cSt)
        ev_rme24 = platts_specs.evaluate_specs(specs_95cst, "ISO24_RME180_05")
        self.assertEqual(ev_rme24["status"], "ok")

        # RMA 20-0,5 (2-20 cSt, <=955 kg/m3, <=10% MCR, <=40 Al+Si, CCAI <=860) vs 2010 RMA 10 (<=10 cSt, <=920 kg/m3)
        specs_rma = [
            {"key": "sulfur", "value": "0.42", "unit": "wt%"},
            {"key": "visc50", "value": "16.0", "unit": "cSt"},
            {"key": "density", "value": "945.0", "unit": "kg/m³"},
            {"key": "carbon", "value": "6.5", "unit": "wt%"},
            {"key": "alsi", "value": "30", "unit": "mg/kg"},
            {"key": "tsp", "value": "0.03", "unit": "wt%"},
        ]
        self.assertEqual(platts_specs.evaluate_specs(specs_rma, "ISO24_RMA20_05")["status"], "ok")
        ev_rma10 = platts_specs.evaluate_specs(specs_rma, "ISO10_RMA10")
        self.assertEqual(ev_rma10["status"], "fail")
        self.assertTrue({"visc50", "density_api", "carbon", "alsi"}.issubset({b["key"] for b in ev_rma10["breaches"]}))

        # RME 180-0,5 (Table 2) allows CCAI <=870, V <=350, Na <=100, Al+Si <=60, Ash <=0.100,
        # whereas RME 180H (Table 4) & 2010 RME 180 cap CCAI <=860, V <=150, Na <=50, Al+Si <=50, Ash <=0.070
        specs_rme_diff = [
            {"key": "sulfur", "value": "0.48", "unit": "wt%"},
            {"key": "visc50", "value": "140.0", "unit": "cSt"},
            {"key": "density", "value": "988.0", "unit": "kg/m³"},
            {"key": "ccai", "value": "865", "unit": ""},
            {"key": "ash", "value": "0.082", "unit": "wt%"},
            {"key": "vanadium", "value": "220", "unit": "mg/kg"},
            {"key": "sodium", "value": "75", "unit": "mg/kg"},
            {"key": "alsi", "value": "52", "unit": "mg/kg"},
            {"key": "tsp", "value": "0.04", "unit": "wt%"},
        ]
        self.assertIn(platts_specs.evaluate_specs(specs_rme_diff, "ISO24_RME180_05")["status"], ("ok", "warn"))
        ev_rme_h = platts_specs.evaluate_specs(specs_rme_diff, "ISO24_RME180H")
        self.assertEqual(ev_rme_h["status"], "fail")
        self.assertEqual({b["key"] for b in ev_rme_h["breaches"]}, {"ccai", "ash", "vanadium", "sodium", "alsi"})

    def test_clause_6_8_2_tsp_only_on_tables_2_3_vs_tsa_or_tsp_on_table_4_and_2010(self):
        tsa_only_coa = [
            {"key": "sulfur", "value": "0.45", "unit": "wt%"},
            {"key": "visc50", "value": "240.0", "unit": "cSt"},
            {"key": "density", "value": "980.0", "unit": "kg/m³"},
            {"key": "tsa", "value": "0.05", "unit": "wt%"},
        ]
        # Table 2 (<=0.50% S) and Table 3 (RF bio-residual): TSA alone CANNOT verify compliance
        ev_t2 = platts_specs.evaluate_specs(tsa_only_coa, "ISO24_RMG380_05")
        ev_t3 = platts_specs.evaluate_specs(tsa_only_coa, "ISO24_RF380")
        self.assertEqual(ev_t2["by_key"]["tsp"]["status"], "unverified")
        self.assertIn("Clause 6.8.2", ev_t2["by_key"]["tsp"]["note"])
        self.assertEqual(ev_t3["by_key"]["tsp"]["status"], "unverified")

        # Table 4 (>0.50% S HSFO) and ISO 8217:2010 Table 2: TSA or TSP <= 0.10% verifies direct lab COA
        ev_t4 = platts_specs.evaluate_specs(tsa_only_coa, "ISO24_RMG380H")
        ev_10 = platts_specs.evaluate_specs(tsa_only_coa, "ISO10_RMG380")
        self.assertEqual(ev_t4["by_key"]["sediment"]["status"], "ok")
        self.assertIn("(TSA)", ev_t4["by_key"]["sediment"]["reading"])
        self.assertEqual(ev_10["by_key"]["sediment"]["status"], "ok")

        # Explicit breach on TSA is never hidden even if TSP passed
        mixed_breach = [*tsa_only_coa, {"key": "tsp", "value": "0.05", "unit": "wt%"}]
        mixed_breach[3] = {"key": "tsa", "value": "0.14", "unit": "wt%"}
        ev_breach = platts_specs.evaluate_specs(mixed_breach, "ISO24_RMG380H")
        self.assertEqual(ev_breach["by_key"]["sediment"]["status"], "fail")

        # Synthetic blend predictions remain unverified on Table 4 too (never treated as a lab test)
        ev_synth = platts_specs.evaluate_specs(tsa_only_coa, "ISO24_RMG380H", synthetic=True)
        self.assertEqual(ev_synth["by_key"]["sediment"]["status"], "unverified")

    def test_fame_de_minimis_bio_grades_organic_chlorides_and_ulo(self):
        # 0.35% FAME: fails 2010 (0.1%) and 2024 DMX (0%), passes 2024 RMG 380-0,5 & DMA (0.5%)
        fame_035 = [
            {"key": "sulfur", "value": "0.08", "unit": "wt%"},
            {"key": "visc40", "value": "3.8", "unit": "cSt"},
            {"key": "visc50", "value": "180.0", "unit": "cSt"},
            {"key": "density", "value": "850.0", "unit": "kg/m³"},
            {"key": "fame", "value": "0.35", "unit": "wt%"},
            {"key": "tsp", "value": "0.03", "unit": "wt%"},
        ]
        self.assertEqual(platts_specs.evaluate_specs(fame_035, "ISO10_RMG380")["by_key"]["fame"]["status"], "fail")
        self.assertEqual(platts_specs.evaluate_specs(fame_035, "ISO24_DMX")["by_key"]["fame"]["status"], "fail")
        self.assertEqual(platts_specs.evaluate_specs(fame_035, "ISO24_RMG380_05")["by_key"]["fame"]["status"], "ok")
        self.assertEqual(platts_specs.evaluate_specs(fame_035, "ISO24_DMA")["by_key"]["fame"]["status"], "ok")

        # B24 (24% FAME): fails Table 2 RMG 380-0,5, passes Table 3 RF 380 & Table 1 DFA
        b24_specs = [
            {"key": "sulfur", "value": "0.38", "unit": "wt%"},
            {"key": "visc50", "value": "195.0", "unit": "cSt"},
            {"key": "density", "value": "962.0", "unit": "kg/m³"},
            {"key": "fame", "value": "24.0", "unit": "wt%"},
            {"key": "tsp", "value": "0.04", "unit": "wt%"},
        ]
        ev_rmg_b24 = platts_specs.evaluate_specs(b24_specs, "ISO24_RMG380_05")
        self.assertEqual(ev_rmg_b24["by_key"]["fame"]["status"], "fail")
        self.assertIn("RF (Table 3)", ev_rmg_b24["by_key"]["fame"]["note"])
        ev_rf_b24 = platts_specs.evaluate_specs(b24_specs, "ISO24_RF380")
        self.assertEqual(ev_rf_b24["by_key"]["fame"]["status"], "ok")
        self.assertIn("up to 100%", ev_rf_b24["by_key"]["fame"]["limit"])

        # Clause 5.3 / 6.17 Organic Chlorides <= 50 mg/kg (EN 14077) & Clause 6.16 Unrefined ULO
        org_cl_fail = [
            *b24_specs[:-2],
            {"key": "tsp", "value": "0.04", "unit": "wt%"},
            {"key": "organic_chlorides", "value": "62", "unit": "mg/kg"},
            {"key": "calcium", "value": "40", "unit": "mg/kg"},
            {"key": "zinc", "value": "19", "unit": "mg/kg"},
        ]
        ev_oc = blending.evaluate_profile_specs(org_cl_fail, blending.BLEND_PROFILES["ISO24_RF380"])
        self.assertEqual(ev_oc["by_key"]["organic_chlorides"]["status"], "fail")
        self.assertEqual(ev_oc["by_key"]["ulo"]["status"], "fail")
        self.assertIn("Unrefined", ev_oc["by_key"]["ulo"]["label"])

    def test_annex_k_vgc_and_annex_j_specific_energy_and_fame_suppression(self):
        # ISO 8217:2024 Annex K.5 worked benchmark: visc50 = 100 cSt, dens15 = 900.0 kg/m3 -> VGC = 0.82
        vgc_bench = blending.calc_vgc(900.0, visc50_cst=100.0)
        self.assertIsNotNone(vgc_bench)
        self.assertAlmostEqual(vgc_bench, 0.820, places=2)
        # Aromatic cracked slurry vs paraffinic cutter VGC ordering
        vgc_arom = blending.calc_vgc(1030.0, visc50_cst=80.0)
        self.assertGreater(vgc_arom, 0.95)
        # Suppressed when FAME > 0.5%
        self.assertIsNone(blending.calc_vgc(900.0, visc50_cst=100.0, fame_wt_pct=10.0))

        # Annex J Specific Energy: residual vs distillate, and Clause 6.18 suppression when FAME > 0.5%
        q_res = blending.calc_specific_energy(975.0, sulfur_wt_pct=0.45, water_vol_pct=0.20, ash_wt_pct=0.05)
        self.assertIsNotNone(q_res)
        self.assertTrue(40.0 <= q_res["net_mj_kg"] <= 41.5)
        self.assertGreater(q_res["gross_mj_kg"], q_res["net_mj_kg"])
        q_dist = blending.calc_specific_energy(850.0, sulfur_wt_pct=0.08, distillate=True)
        self.assertIsNotNone(q_dist)
        self.assertTrue(42.5 <= q_dist["net_mj_kg"] <= 43.5)
        self.assertIsNone(blending.calc_specific_energy(960.0, sulfur_wt_pct=0.40, fame_wt_pct=24.0))

    def test_coa_extraction_parses_iso8217_2024_parameters(self):
        sample_text = """
        Density at 15°C: 882.4 kg/m3
        Viscosity at 40°C: 4.25 mm2/s
        Cetane Number (ASTM D6890): 44.2
        Cold Filter Plugging Point (CFPP): -11 °C
        FAME Content (ASTM D7963): 24.5 wt%
        Oxidation Stability (ISO 12205): 18 g/m3
        Oxidation Stability (EN 15751): 12.5 h
        Lubricity (WSD at 60°C, ISO 12156-1): 390 um
        Organic Chlorides (EN 14077): 14 mg/kg
        Net Specific Energy (ASTM D240): 39.85 MJ/kg
        Viscosity Gravity Constant: 0.842
        """
        got = coa.propose("sample_iso8217_2024.pdf", sample_text, ["200-3"], None)
        extracted = {r["key"]: r for r in got["specs"]}
        self.assertEqual(extracted["cetane_number"]["value"], "44.2")
        self.assertEqual(extracted["cfpp"]["value"], "-11")
        self.assertEqual(extracted["fame"]["value"], "24.5")
        self.assertEqual(extracted["oxidation_stability"]["value"], "18")
        self.assertEqual(extracted["oxidation_stability_h"]["value"], "12.5")
        self.assertEqual(extracted["lubricity"]["value"], "390")
        self.assertEqual(extracted["organic_chlorides"]["value"], "14")
        self.assertEqual(extracted["net_energy"]["value"], "39.85")
        self.assertEqual(extracted["vgc"]["value"], "0.842")

    def test_optimizer_enforces_2024_visc50_floor_fame_caps_and_bio_rf_dilution(self):
        # 1) New 120 cSt floor on ISO24_RMG380_05 vs cheap low-visc cutter
        comps_vlsfo = [
            {
                "label": "Cheap Light Cutter",
                "source_kind": "TANK",
                "volume_bbl": 25000,
                "max_bbl": 40000,
                "cost_per_bbl": 62.0,
                "specs": [
                    {"key": "sulfur", "value": "0.20", "unit": "wt%"},
                    {"key": "visc50", "value": "12.0", "unit": "cSt"},
                    {"key": "density", "value": "900.0", "unit": "kg/m³"},
                    {"key": "flash", "value": "155", "unit": "°F"},
                    {"key": "pour", "value": "30", "unit": "°F"},
                ],
            },
            {
                "label": "Heavy VLSFO Base",
                "source_kind": "TANK",
                "volume_bbl": 25000,
                "max_bbl": 40000,
                "cost_per_bbl": 78.0,
                "specs": [
                    {"key": "sulfur", "value": "0.46", "unit": "wt%"},
                    {"key": "visc50", "value": "340.0", "unit": "cSt"},
                    {"key": "density", "value": "986.0", "unit": "kg/m³"},
                    {"key": "flash", "value": "185", "unit": "°F"},
                    {"key": "pour", "value": "65", "unit": "°F"},
                ],
            },
        ]
        opt_2024 = blending.optimize_blend(
            comps_vlsfo,
            objective="min_cost",
            target_total_bbl=40000,
            headroom_pct=0.0,
            spec_profile="ISO24_RMG380_05",
        )
        self.assertIn(opt_2024["solver_status"], ("optimal", "unverified"))
        self.assertGreaterEqual(opt_2024["prediction"]["headline"]["visc50"], 119.9)
        self.assertIsNotNone(opt_2024["prediction"]["headline"]["vgc"])
        self.assertIsNotNone(opt_2024["prediction"]["headline"]["net_energy"])

        # 2) B30 Bio-Residual blend (FAME stream + untagged petroleum VLSFO):
        #    - Under ISO24_RMG380_05, optimizer caps FAME <= 0.50 wt%
        #    - Under ISO24_RF380 with custom FAME min=24 wt%, optimizer blends B24+ cleanly and suppresses Annex J energy
        comps_bio = [
            {
                "label": "FAME B100 Bio-Ester",
                "source_kind": "TANK",
                "volume_bbl": 10000,
                "max_bbl": 20000,
                "cost_per_bbl": 95.0,
                "specs": [
                    {"key": "sulfur", "value": "0.01", "unit": "wt%"},
                    {"key": "visc50", "value": "3.8", "unit": "cSt"},
                    {"key": "density", "value": "883.0", "unit": "kg/m³"},
                    {"key": "flash", "value": "260", "unit": "°F"},
                    {"key": "fame", "value": "100.0", "unit": "wt%"},
                ],
            },
            {
                "label": "Petroleum VLSFO Base",
                "source_kind": "TANK",
                "volume_bbl": 30000,
                "max_bbl": 45000,
                "cost_per_bbl": 72.0,
                "specs": [
                    {"key": "sulfur", "value": "0.49", "unit": "wt%"},
                    {"key": "visc50", "value": "340.0", "unit": "cSt"},
                    {"key": "density", "value": "988.0", "unit": "kg/m³"},
                    {"key": "flash", "value": "190", "unit": "°F"},
                ],
            },
        ]
        # Under RMG 380-0,5 (de minimis <=0.5% FAME), B100 must be capped so blended FAME <= 0.50%
        opt_rmg_fame = blending.optimize_blend(
            comps_bio,
            objective="min_change",
            target_total_bbl=40000,
            headroom_pct=0.0,
            prefer_fewer_streams=False,
            spec_profile="ISO24_RMG380_05",
        )
        self.assertIn(opt_rmg_fame["solver_status"], ("optimal", "unverified"))
        self.assertLessEqual(opt_rmg_fame["prediction"]["headline"]["fame"], 0.505)

        # Under RF 80 (Table 3 bio-residual, 20-80 cSt), B20-B25 blend of FAME B100 + 340 cSt VLSFO lands right in RF 80!
        opt_rf = blending.optimize_blend(
            comps_bio,
            objective="min_cost",
            target_total_bbl=40000,
            headroom_pct=0.0,
            prefer_fewer_streams=False,
            spec_profile="ISO24_RF80",
            custom_limits={"fame": {"min": 20.0, "max": 30.0}},
        )
        self.assertIn(opt_rf["solver_status"], ("optimal", "unverified"))
        hl_rf = opt_rf["prediction"]["headline"]
        self.assertTrue(19.9 <= hl_rf["fame"] <= 30.1)
        self.assertTrue(20.0 <= hl_rf["visc50"] <= 80.0)
        # Annex J specific energy and Annex K VGC suppressed when FAME > 0.5%
        self.assertIsNone(hl_rf.get("net_energy"))
        self.assertIsNone(hl_rf.get("vgc"))
        alert_codes = {a["code"] for a in opt_rf["prediction"]["evaluation"]["alerts"]}
        self.assertIn("fame_specific_energy", alert_codes)

    def test_distillate_table1_visc40_blending_and_optimization(self):
        comps_dist = [
            {
                "label": "Light Gasoil",
                "source_kind": "TANK",
                "volume_bbl": 15000,
                "max_bbl": 30000,
                "cost_per_bbl": 92.0,
                "specs": [
                    {"key": "sulfur", "value": "0.04", "unit": "wt%"},
                    {"key": "visc40", "value": "1.7", "unit": "cSt"},
                    {"key": "density", "value": "825.0", "unit": "kg/m³"},
                    {"key": "cetane_index", "value": "46.0", "unit": ""},
                    {"key": "flash", "value": "148", "unit": "°F"},
                    {"key": "pour", "value": "5", "unit": "°F"},
                ],
            },
            {
                "label": "Heavy Distillate",
                "source_kind": "TANK",
                "volume_bbl": 15000,
                "max_bbl": 30000,
                "cost_per_bbl": 84.0,
                "specs": [
                    {"key": "sulfur", "value": "0.09", "unit": "wt%"},
                    {"key": "visc40", "value": "7.5", "unit": "cSt"},
                    {"key": "density", "value": "884.0", "unit": "kg/m³"},
                    {"key": "cetane_index", "value": "41.0", "unit": ""},
                    {"key": "flash", "value": "165", "unit": "°F"},
                    {"key": "pour", "value": "18", "unit": "°F"},
                ],
            },
        ]
        opt_dma = blending.optimize_blend(
            comps_dist,
            objective="min_cost",
            target_total_bbl=25000,
            headroom_pct=0.0,
            spec_profile="ISO24_DMA",
        )
        self.assertEqual(opt_dma["solver_status"], "optimal")
        hl_dma = opt_dma["prediction"]["headline"]
        self.assertTrue(2.0 <= hl_dma["visc40"] <= 6.0)
        self.assertLessEqual(hl_dma["density"], 890.0)
        self.assertEqual(opt_dma["prediction"]["evaluation"]["breaches"], [])
        self.assertIn(opt_dma["prediction"]["evaluation"]["status"], ("ok", "warn"))


if __name__ == "__main__":
    unittest.main()
