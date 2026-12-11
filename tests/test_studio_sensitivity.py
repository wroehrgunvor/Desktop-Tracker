"""Stateless Studio scenario tests. All operational context is synthetic; never open a live DB."""
import copy
import unittest
from unittest.mock import patch

from app import api, blending
from app.constants import bbl_per_mt


def stream(label, qty, unit="BBL", **overrides):
    return {"label": label, "source_kind": "ADHOC", "input_qty": qty, "input_unit": unit,
            "volume_bbl": 999999, **overrides}


def quality(api_value, visc, sulfur, flash, pour, alsi, water):
    return [{"key": k, "unit": unit, "value": str(v)} for k, unit, v in (
        ("api", "°API", api_value), ("visc50", "cSt", visc), ("sulfur", "wt%", sulfur),
        ("flash", "°F", flash), ("pour", "°F", pour), ("alsi", "mg/kg", alsi), ("water", "vol%", water))]


class StudioSensitivityTest(unittest.TestCase):
    def setUp(self):
        deny_db = patch.object(api.db, "session", side_effect=AssertionError("unexpected operational DB access"))
        deny_db.start()
        self.addCleanup(deny_db.stop)

    def calculate(self, comps, *, sensitivity=None, **settings):
        payload = {**settings, "components": comps, "sensitivity": sensitivity or {"mode": "rest", "comp_a_idx": 0}}
        original = copy.deepcopy(payload)
        with patch.object(blending, "sweep_two_components", side_effect=AssertionError("redundant legacy sweep")):
            response = api.charybdis_evaluate(payload)
        self.assertNotIn("sweep", response)
        self.assertEqual(payload, original, "a preview must never edit the draft")
        return response

    def test_exact_mixed_units_rest_balance_and_fixed_assets(self):
        comps = [
            stream("A", 10.43456, "PCT"), stream("B", 2.15067, "KB"),
            stream("C", 273.1234, "MT", specs=quality(18.345678, 50, 0.3, 170, 45, 28, .2)),
            stream("heel", 13.123456, source_kind="HEEL"), stream("locked", 118.56789, is_fixed=True),
            stream("rail", 3, "CARS", bbl_per_unit=613.25), stream("inactive", 0),
            stream("parcel lot", 231, lot_bbl=77),
        ]
        preview = 37.33333333
        sens = self.calculate(comps, target_total_bbl=36000, model_config={"shrinkage_pct": 1.0},
                              sensitivity={"mode": "rest", "comp_a_idx": 0, "preview_pct": preview})["sensitivity"]
        expected = [10.43456 / 100 * 36000, 2150.67, 273.1234 * bbl_per_mt(18.345678),
                    13.123456, 118.56789, 1839.75, 0, 231]
        self.assertEqual(sens["adjustable_indices"], [0, 1, 2, 6])
        self.assertIsNone(sens["comp_b_idx"])
        self.assertIn("variable pool", sens["x_label"])
        self.assertAlmostEqual(sens["total_bbl"], sum(expected))
        self.assertAlmostEqual(sens["pool_bbl"], sum(expected[:3]))
        for actual, want in zip(sens["current"]["volumes_bbl"], expected):
            self.assertAlmostEqual(actual, want, places=9)
        self.assertAlmostEqual(sens["current_pct"], expected[0] / sum(expected[:3]) * 100)
        xs = [p["pct"] for p in sens["points"]]
        self.assertEqual(xs, sorted({*range(0, 101, 5), preview, sens["current_pct"]}))
        self.assertEqual(sens["current"], sens["points"][xs.index(sens["current_pct"])])
        for p in sens["points"]:
            v = p["volumes_bbl"]
            self.assertEqual(v[3:], expected[3:])
            self.assertAlmostEqual(sum(v), sum(expected))
            self.assertAlmostEqual(v[0], sens["pool_bbl"] * p["pct"] / 100)
            self.assertAlmostEqual(v[1] * expected[2], v[2] * expected[1])

    def test_pair_can_explicitly_fund_zero_stream_not_other_streams(self):
        comps = [stream("A", 0), stream("held", 150), stream("B", 200), stream("another zero", 0)]
        req = {"mode": "pair", "comp_a_idx": 0, "comp_b_idx": 2, "preview_pct": 32.7}
        sens = self.calculate(comps, sensitivity=req, target_total_bbl=35000)["sensitivity"]
        self.assertEqual((sens["pool_bbl"], sens["current_pct"], sens["total_bbl"]), (200, 0, 350))
        self.assertEqual(len(sens["points"]), 22)
        for p in sens["points"]:
            a, held, b, inactive = p["volumes_bbl"]
            self.assertEqual((held, inactive), (150, 0))
            self.assertAlmostEqual(a + b, 200)
            self.assertAlmostEqual(a, 2 * p["pct"])

    def test_exact_scenarios_match_fresh_evaluation_including_commercial_inputs(self):
        comps = [stream("light", 400, cost_per_bbl=40, specs=quality(24, 10, .4, 125, 32, 3, .2)),
                 stream("middle", 137, cost_per_bbl=96, specs=quality(16, 110, 1.7, 155, 48, 21, .5)),
                 stream("heavy", 863, cost_per_bbl=73, specs=quality(8, 480, 2.6, 233, 86, 62, .7))]
        settings = {"model_config": {"visc_basis": "mass", "api_bias": 1.3, "sulfur_bias_wt": .17,
                                     "visc_bias_cst": -4, "flash_bias_f": 2, "pour_bias_f": -5, "shrinkage_pct": .7},
                    "spec_profile": "USGC_MF_05", "sliders": {"flash_slider": True}, "sell_price_per_bbl": 88,
                    "econ_sliders": {"api_basis": 11, "api_slider_per_deg": .75, "flash_basis_f": 150,
                                     "flash_discount_per_f": .8}, "custom_limits": {"sulfur": {"max": .03}}}
        res = self.calculate(comps, **settings, sensitivity={"mode": "rest", "preview_pct": 17.12345})
        sens = res["sensitivity"]
        self.assertEqual(sens["current"]["values"]["cost_per_bbl"], res["economics"]["avg_cost_per_bbl"])
        for p in sens["points"]:
            trial = [{**c, "input_unit": "BBL", "input_qty": vol} for c, vol in zip(comps, p["volumes_bbl"])]
            ordinary = api.charybdis_evaluate({**settings, "components": trial, "sweep": {"comp_a_idx": -1}})
            for key in ("api", "density", "visc50", "ccai", "sulfur", "flash_f", "pour_f", "water", "alsi"):
                self.assertEqual(p["values"][key], ordinary["headline"][key])
            for key in ("cost_per_bbl", "margin_per_bbl", "net_sell_per_bbl", "slider_adj_per_bbl"):
                self.assertEqual(p["values"][key], ordinary["economics"]["avg_cost_per_bbl" if key == "cost_per_bbl" else key])
            self.assertEqual(p["by_key"]["sulfur"]["hi"], .03)
            self.assertEqual(p["by_key"]["sulfur"]["status"], "fail")
            self.assertFalse(p["issues"], "a quality failure alone cannot block a quantity-only preview")
        self.assertEqual(sens["points"][-1]["by_key"]["flash_f"]["status"], "slider")
        self.assertEqual(sens["points"][-1]["by_key"]["api"]["lo"], 11.2)

    def test_quantity_caps_including_date_floor_shared_draw_and_safe_fill(self):
        comps = [stream("Tank lot 1", 61, source_kind="TANK", tank_id="X", min_bbl=20, max_bbl=90),
                 stream("Cargo", 39, available_bbl=51),
                 stream("Tank lot 2", 16, source_kind="TANK", tank_id="X", is_fixed=True)]
        source = {"projected_bbl": 100, "pumpable_bbl": 80, "above_min_circ_bbl": 50, "critical_heel": 20, "min_circ": 50}
        payload = {"components": comps, "receiving_tank_id": "Z", "sensitivity": {"mode": "pair", "comp_a_idx": 0,
                   "comp_b_idx": 1}, "model_config": {"drain_floor_mode": "critical_heel"}}
        def result(**fields):
            with patch.object(api.db, "session"), patch.object(api.domain, "load"), patch.object(api, "_tank_context_map",
                    return_value={"X": source, "Z": {"id": "Z", "projected_bbl": 10, "gross_safe_fill": 120}}):
                return api.charybdis_evaluate({**payload, **fields})["sensitivity"]
        s = result()
        self.assertTrue(any("safe fill" in issue for issue in s["current"]["issues"]))
        self.assertTrue(any("critical heel" in issue for issue in s["points"][15]["issues"]))  # 70 + 16 > 80
        self.assertTrue(any("maximum" in issue for issue in s["points"][-1]["issues"]))
        self.assertTrue(any("minimum" in issue for issue in s["points"][0]["issues"]))
        self.assertTrue(any("available stock" in issue for issue in s["points"][0]["issues"]))
        self.assertTrue(any("minimum circulation" in issue for issue in result(
            model_config={"drain_floor_mode": "min_circ"})["current"]["issues"]))
        what_if = result(blend_mode="what_if")
        self.assertFalse(what_if["current"]["issues"])
        self.assertEqual(len(what_if["points"][-1]["issues"]), 1)  # explicit row maximum still applies

    def test_api_cap_keeps_base_floor_and_censored_or_translated_inputs_are_unverified(self):
        comps = [
            {"volume_bbl": 100, "specs": [{"key": "api", "value": "7"}, {"key": "sulfur", "value": "<0.2"},
                                          {"key": "visc40", "value": 55, "unit": "cSt"}]},
            {"volume_bbl": 100, "specs": [{"key": "api", "value": "21"}]},
        ]
        sens = self.calculate(comps, spec_profile="USGC_MF_05", custom_limits={"api": {"max": 13}})["sensitivity"]
        for endpoint in (sens["points"][0], sens["points"][-1]):
            row = endpoint["by_key"]["api"]
            self.assertEqual((row["lo"], row["hi"], row["status"]), (11.2, 13, "fail"))
            self.assertFalse(endpoint["issues"])
        for key in ("visc50", "sulfur"):
            self.assertIsNone(sens["points"][0]["values"][key])
            self.assertIsNotNone(sens["points"][-1]["values"][key])
            self.assertEqual(sens["points"][-1]["by_key"][key]["status"], "unverified")

    def test_cost_and_quality_coverage_conditional_gaps_and_sediment(self):
        comps = [stream("priced incl zero", 100, cost_per_bbl=0, specs=[
                     {"key": "visc50", "value": 20}, {"key": "water", "value": .5},
                     {"key": "tsp", "value": "<0.08", "unit": "wt%"}]), stream("unpriced", .01)]
        sens = self.calculate(comps, spec_profile="CUSTOM", custom_limits={
            "tsp": {"max": .10}, "visc50": {"max": 80}, "water": {"max": 1}, "flash": {"min": 60, "scale": "C"}},
            sell_price_per_bbl=7, model_config={"missing_spec_mode": "zero_trace"})["sensitivity"]
        current = sens["current"]
        for key in ("cost_per_bbl", "margin_per_bbl", "api", "flash_f", "tsp"):
            self.assertIsNone(current["values"][key])
            self.assertEqual(current["by_key"][key]["status"], "unverified")
        self.assertEqual(current["by_key"]["flash_f"]["lo"], 140)
        self.assertLess(current["by_key"]["cost_per_bbl"]["coverage_pct"], 100)
        for key in ("water", "visc50"):
            self.assertIsNotNone(current["values"][key])
            self.assertEqual(current["by_key"][key]["status"], "unverified")
            self.assertIsNone(sens["points"][0]["values"][key])
        self.assertEqual(sens["points"][-1]["values"]["cost_per_bbl"], 0)
        self.assertEqual(sens["points"][-1]["values"]["margin_per_bbl"], 7)
        self.assertIsNone(sens["points"][-1]["values"]["slider_adj_per_bbl"])
        self.assertEqual(sens["points"][-1]["by_key"]["tsp"]["status"], "unverified")

    def test_missing_conditional_values_are_gaps_even_with_price_inputs_configured(self):
        comp = stream("A", 20, cost_per_bbl=2, specs=[{"key": "visc40", "value": 55, "unit": "cSt"},
                      {"key": "flash", "value": 127, "unit": "°F"}, {"key": "sulfur", "value": 1.8}])
        res = self.calculate([comp, stream("B", 80, cost_per_bbl=2)],
                             spec_profile="CUSTOM", custom_limits={"sulfur": {"max": 1}},
                             sell_price_per_bbl=5, econ_sliders={"flash_basis_f": 140, "flash_discount_per_f": .1})
        s = res["sensitivity"]
        self.assertEqual(s["current"]["status"], "unverified")
        for key in ("ccai", "visc40", "bsw", "carbon", "ash"):
            self.assertIsNone(s["current"]["values"][key])
        self.assertEqual(s["points"][-1]["values"]["visc40"], 55)
        self.assertEqual(s["points"][-1]["status"], "fail")
        for key in ("margin_per_bbl", "net_sell_per_bbl", "slider_adj_per_bbl"):
            self.assertIsNone(s["points"][0]["values"][key])
            self.assertEqual(s["current"]["by_key"][key]["status"], "unverified")
            self.assertIsNotNone(s["points"][-1]["values"][key])

    def test_partial_assays_prices_and_locked_lots_survive_display_rounding(self):
        comps = [stream("A", 500, specs=[{"key": "visc50", "value": "77"}, {"key": "sulfur", "value": ".1"},
                                         {"key": "aluminium", "value": "12"}], cost_per_bbl=50),
                 stream("B", .004), stream("legacy cars", 1, unit=" cars ", bbl_per_unit=613, cost_per_bbl=50,
                                           specs=[{"key": "visc50", "value": "12"}]),
                 stream("equal bounds", 7, min_bbl=7, max_bbl=7, cost_per_bbl=50,
                        specs=[{"key": "visc50", "value": "80"}])]
        res = self.calculate(comps, spec_profile="CUSTOM", custom_limits={"visc50": {"max": 80}, "alsi": {"max": 25}},
                             model_config={"shrinkage_pct": 5})
        s = res["sensitivity"]
        self.assertEqual(s["adjustable_indices"], [0, 1])
        for p in s["points"]:
            self.assertEqual(p["volumes_bbl"][2:], [613, 7])
            self.assertAlmostEqual(p["gross_bbl"], sum(p["volumes_bbl"]))
            self.assertLess(p["net_bbl"], p["gross_bbl"])
        self.assertEqual(s["current"]["net_bbl"], res["total_bbl"])
        self.assertAlmostEqual(s["current"]["gross_bbl"], s["total_bbl"])
        self.assertEqual(s["current"]["by_key"]["visc50"]["status"], "unverified")
        self.assertLess(s["current"]["by_key"]["visc50"]["coverage_pct"], 100)
        self.assertEqual(s["current"]["by_key"]["alsi"]["coverage_pct"], 0)
        self.assertIsNone(s["current"]["values"]["alsi"])  # Al alone is not measured Al + Si
        self.assertIsNone(res["economics"]["avg_cost_per_bbl"])
        self.assertFalse(res["economics"]["all_costed"])
        self.assertLess(res["economics"]["costed_pct"], 100)
        self.assertEqual(res["economics"]["priced_subtotal_usd"], 56000)

    def test_fallback_density_and_overridden_assays_do_not_verify_model_limit(self):
        rows = [stream("A", 30, specs=[{"key": "api", "value": "12"}, {"key": "sulfur", "value": "0.3"},
                                      {"key": "water", "value": "0.1", "_override": True}]),
                stream("B", 70, specs=[{"key": "sulfur", "value": "0.5"}, {"key": "water", "value": "0.1"}])]
        s = self.calculate(rows, spec_profile="CUSTOM", custom_limits={"sulfur": {"max": 1}, "water": {"max": .5}})["sensitivity"]
        for key in ("sulfur", "water"):
            self.assertIsNotNone(s["current"]["values"][key])
            self.assertEqual(s["current"]["by_key"][key]["status"], "unverified")
        self.assertEqual(s["points"][0]["by_key"]["water"]["status"], "ok")
        self.assertEqual(s["current"]["status"], "unverified")

    def test_targeted_vanadium_includes_missing_endpoint_and_preserves_nonchartable_rules(self):
        comps = [stream("A", 30, specs=[{"key": "api", "value": "12"}, {"key": "vanadium", "value": "99"},
                                      {"key": "cloud", "value": "68", "unit": "°F"}]),
                 stream("B", 70, specs=[{"key": "api", "value": "14"}])]
        for limit in (70, 120):
            s = self.calculate(comps, spec_profile="CUSTOM",
                               custom_limits={"api": {"min": 5}, "vanadium": {"max": limit},
                                              "cloud": {"max": 80, "scale": "F"}})["sensitivity"]
            self.assertEqual(s["metric_meta"]["vanadium"], {"label": "Vanadium", "unit": "mg/kg"})
            self.assertEqual(s["current"]["other_unverified_targets"], ["cloud"])
            self.assertNotIn("metric_meta", s["current"])
            self.assertEqual(s["current"]["by_key"]["vanadium"],
                             {"lo": None, "hi": limit, "status": "unverified", "coverage_pct": 30})
            self.assertIsNone(s["points"][0]["values"]["vanadium"])
            self.assertEqual(s["points"][0]["by_key"]["vanadium"],
                             {"lo": None, "hi": limit, "status": "unverified", "coverage_pct": 0})
            self.assertEqual(s["current"]["status"], "unverified")
            self.assertEqual(s["points"][-1]["status"], "fail" if limit == 70 else "ok")
            self.assertFalse(s["current"]["issues"])

    def test_active_mass_contract_metrics_follow_real_evaluation_without_untargeted_traces(self):
        def assays(api_v, vanadium, h2s, tan):
            return [{"key": k, "unit": u, "value": str(v)} for k, u, v in (
                ("api", "°API", api_v), ("vanadium", "mg/kg", vanadium), ("h2s", "mg/kg", h2s),
                ("tan", "mg KOH/g", tan), ("nickel", "mg/kg", 55))]
        comps = [stream("A", 75, specs=assays(7, 300, 7, .07)), stream("B", 225, specs=assays(28, 0, .3, 1.5))]
        settings = {"spec_profile": "CUSTOM", "custom_limits": {
            "vanadium": {"max": 125}, "h2s": {"max": 2}, "tan": {"min": .25, "max": 1.5}, "sodium": {"max": 0}}}
        s = self.calculate(comps, **settings)["sensitivity"]
        self.assertEqual(s["metric_meta"]["tan"], {"label": "Acid number", "unit": "mg KOH/g"})
        self.assertEqual(s["metric_meta"]["h2s"]["unit"], "mg/kg")
        for key in ("nickel", "copper", "iron"):
            self.assertNotIn(key, s["metric_meta"])
            self.assertNotIn(key, s["current"]["values"])
        for p in s["points"]:
            trial = [{**c, "input_unit": "BBL", "input_qty": v} for c, v in zip(comps, p["volumes_bbl"])]
            ordinary = blending.predict_blend(trial, **settings)
            for k in ("vanadium", "h2s", "tan"):
                self.assertEqual(p["values"][k], ordinary["headline"][k])
                actual = p["by_key"][k]
                self.assertEqual(actual["coverage_pct"], 100)
                self.assertEqual({f: actual[f] for f in ("lo", "hi", "status")},
                                 {f: ordinary["evaluation"]["by_key"][k][f] for f in ("lo", "hi", "status")})
            self.assertEqual(p["by_key"]["sodium"], {"lo": None, "hi": 0, "status": "unverified", "coverage_pct": 0})
            self.assertIsNone(p["values"]["sodium"])
            self.assertFalse(p["other_unverified_targets"])

    def test_pair_auto_selects_distinct_a_for_explicit_b_after_stream_removal(self):
        comps = [stream("held", 60, is_fixed=True), stream("selected B", 200), stream("zero", 0), stream("active", 80)]
        for kwargs in ({}, {"comp_a_idx": None}, {"comp_a_idx": 4}):
            req = {"mode": "pair", "comp_b_idx": 1, **kwargs}
            result = self.calculate(comps, sensitivity=req)["sensitivity"]
            self.assertEqual((result["comp_a_idx"], result["comp_b_idx"], result["pool_bbl"]), (3, 1, 280))
            self.assertEqual(result["points"][-1]["volumes_bbl"], [60, 0, 0, 280])
        del comps[-1]
        result = self.calculate(comps, sensitivity={"mode": "pair", "comp_b_idx": 1})["sensitivity"]
        self.assertEqual((result["comp_a_idx"], result["current_pct"], len(result["points"])), (2, 0, 21))

    def test_partial_ulo_screen_cannot_certify_failure_but_complete_alternative_can(self):
        # The conditional Ca/Zn/P rule is not an individual mass-property target.
        markers = [{"key": "calcium", "value": "120"}, {"key": "zinc", "value": "80"}]
        comps = [stream("assayed", 50, specs=[{"key": "api", "value": "17"}, *markers]),
                 stream("other", 50, specs=[{"key": "api", "value": "17"}])]
        s = self.calculate(comps, spec_profile="USGC_MF_05")["sensitivity"]
        self.assertEqual(s["current"]["status"], "unverified")
        self.assertIn("ulo", s["current"]["other_unverified_targets"])
        self.assertEqual(s["points"][-1]["status"], "fail")
        self.assertNotIn("ulo", s["points"][-1]["other_unverified_targets"])
        self.assertFalse(s["points"][-1]["issues"])

    def test_empty_pools_invalid_selections_and_opt_out(self):
        for comps, config in [
            ([], {}), ([stream("only", 120)], {}),
            ([stream("zero", 0), stream("zero", 0)], {"mode": "pair"}),
            ([stream("all in A", 100), stream("dormant", 0)], {"mode": "rest", "comp_a_idx": 0}),
            ([stream("A", 50), stream("B", 20)], {"mode": "pair", "comp_a_idx": 1, "comp_b_idx": 1}),
            ([stream("A", 2), stream("rail", 2, source_kind="RAIL")], {"mode": "pair"}),
            ([stream("A", 50), stream("B", 50)], {"mode": "rest", "preview_pct": -1}),
        ]:
            with self.subTest(comps=comps, config=config):
                s = self.calculate(comps, sensitivity=config, target_total_bbl=50000)["sensitivity"]
                self.assertIsNone(s["current"])
                self.assertEqual(s["points"], [])
                self.assertTrue(s["reason"])
                if sum(c["input_qty"] for c in comps) == 0:
                    self.assertEqual((s["pool_bbl"], s["total_bbl"]), (0, 0))
        comps = [stream("A", 100), stream("B", 400)]
        new = self.calculate(comps, sensitivity={"mode": "pair", "preview_pct": 20})["sensitivity"]
        self.assertEqual(len(new["points"]), 21)
        old = api.charybdis_evaluate({"components": comps})
        self.assertIn("sweep", old)
        self.assertNotIn("sensitivity", old)
        self.assertIn("pct_a", old["sweep"]["points"][0])

    def test_opt_in_export_receives_same_scenarios_and_inputs_as_evaluate(self):
        payload = {"components": [stream("A", 75, cost_per_bbl=8, specs=quality(20, 25, .6, 190, 25, 30, .1)),
                                   stream("B", 14, cost_per_bbl=32, specs=quality(10, 300, 1.7, 210, 78, 20, .5))],
                   "sensitivity": {"mode": "pair", "comp_a_idx": 1, "comp_b_idx": 0, "preview_pct": 82.71},
                   "econ_sliders": {"api_basis": 15, "api_slider_per_deg": 2}, "sell_price_per_bbl": 42,
                   "delivery_temp_f": 128, "target_total_bbl": 20000}
        expected = api.charybdis_evaluate(payload)
        with patch.object(api.db, "session"), patch.object(api.domain, "load"), patch.object(api, "_tank_context_map",
                return_value={}), patch.object(api.export_xlsx, "build_charybdis_blend_workbook", return_value=b"x") as book:
            self.assertEqual(api.charybdis_export_xlsx(payload).body, b"x")
        self.assertEqual(book.call_args.kwargs["eval_res"], expected)
        self.assertEqual(book.call_args.kwargs["draft"]["sensitivity"], payload["sensitivity"])

    def test_heels_included_in_sensitivity_and_bounded_by_tank_balance(self):
        # 1. Heel + single incoming stream works when include_heel=True even if heel is_fixed=True (Studio default)
        comps = [
            stream("Tank 200-7 Heel", 30000, source_kind="HEEL", tank_id="200-7",
                   min_bbl=2000, max_bbl=180000, is_fixed=True,
                   specs=quality(12, 320, 0.55, 180, 40, 20, 0.2)),
            stream("Tank 100-16", 20000, source_kind="TANK", tank_id="100-16",
                   specs=quality(22, 28, 0.18, 160, 50, 5, 0.1)),
        ]
        tanks_ctx = {
            "200-7": {"projected_bbl": 30000, "pumpable_bbl": 28000, "above_min_circ_bbl": 20000,
                      "critical_heel": 2000, "min_circ": 10000, "gross_safe_fill": 180000, "net_safe_fill": 170000, "rate_in": 5000},
            "100-16": {"projected_bbl": 60000, "pumpable_bbl": 58000, "above_min_circ_bbl": 50000,
                       "critical_heel": 2000, "min_circ": 10000, "gross_safe_fill": 100000, "net_safe_fill": 95000, "rate_in": 5000},
        }
        payload = {
            "blend_mode": "in_tank",
            "receiving_tank_id": "200-7",
            "components": comps,
            "sensitivity": {"mode": "rest", "comp_a_idx": 0, "include_heel": True, "preview_pct": 40.0},
        }
        with patch.object(api.db, "session"), patch.object(api.domain, "load"), \
                patch.object(api, "_tank_context_map", return_value=tanks_ctx):
            res = api.charybdis_evaluate(payload)
        s = res["sensitivity"]
        self.assertEqual(s["adjustable_indices"], [0, 1])
        self.assertTrue(s["include_heel"])
        self.assertAlmostEqual(s["pool_bbl"], 50000.0)
        self.assertAlmostEqual(s["current_pct"], 60.0)
        pts = {p["pct"]: p for p in s["points"]}
        # 40% heel (20,000 bbl) + 60% 100-16 (30,000 bbl) is completely feasible
        self.assertEqual(pts[40.0]["volumes_bbl"], [20000.0, 30000.0])
        self.assertEqual(pts[40.0]["issues"], [])
        # 0% heel violates min_bbl (2,000 bbl critical heel)
        self.assertTrue(any("below minimum" in msg for msg in pts[0]["issues"]))
        # 80% heel (40,000 bbl) exceeds projected tank balance (30,000 bbl) in in_tank mode
        self.assertTrue(any("projected tank balance" in msg for msg in pts[80]["issues"]))

        # 2. Toggling include_heel=False excludes the heel and shows a helpful hint
        payload_off = {**payload, "sensitivity": {"mode": "rest", "include_heel": False}}
        with patch.object(api.db, "session"), patch.object(api.domain, "load"), \
                patch.object(api, "_tank_context_map", return_value=tanks_ctx):
            res_off = api.charybdis_evaluate(payload_off)
        self.assertEqual(res_off["sensitivity"]["adjustable_indices"], [1])
        self.assertFalse(res_off["sensitivity"]["include_heel"])
        self.assertIn("Include heel", res_off["sensitivity"]["reason"])

        # 3. Pair mode between heel and incoming stream in what_if mode (no tank balance cap)
        what_if_comps = [
            stream("Heel", 30000, source_kind="HEEL", min_bbl=2000, is_fixed=True,
                   specs=quality(12, 320, 0.55, 180, 40, 20, 0.2)),
            stream("Cutter", 20000, specs=quality(22, 28, 0.18, 160, 50, 5, 0.1)),
        ]
        s_pair = self.calculate(
            what_if_comps, blend_mode="what_if",
            sensitivity={"mode": "pair", "comp_a_idx": 0, "comp_b_idx": 1, "include_heel": True},
        )["sensitivity"]
        self.assertEqual(s_pair["adjustable_indices"], [0, 1])
        self.assertTrue(s_pair["include_heel"])
        pts_wi = {p["pct"]: p for p in s_pair["points"]}
        self.assertEqual(pts_wi[80]["issues"], [])  # what_if does not enforce tank balance cap
        self.assertTrue(any("below minimum" in msg for msg in pts_wi[0]["issues"]))

        # 4. Omitting include_heel preserves backwards-compatible fixed-heel default
        s_legacy = self.calculate(what_if_comps, blend_mode="what_if", sensitivity={"mode": "rest"})["sensitivity"]
        self.assertEqual(s_legacy["adjustable_indices"], [1])
        self.assertFalse(s_legacy["include_heel"])
