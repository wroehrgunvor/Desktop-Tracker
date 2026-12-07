"""Database-free regression checks for sediment evidence and shared viscosity physics."""
import math
import unittest
from datetime import date
from types import SimpleNamespace

from app import blending as studio, platts_specs as platts


def spec(key, value, **kw):
    return {"key": key, "value": str(value), **kw}


def stream(vol, sg, *rows, **kw):
    return {"volume_bbl": vol, "specs": [spec("sg", sg), *rows], **kw}


def inputs(streams):
    return [(str(i), s["volume_bbl"], s["specs"]) for i, s in enumerate(streams)]


class SedimentBaselineTest(unittest.TestCase):
    def test_method_specific_covered_mass_not_zero_dilution_or_volume(self):
        a = stream(100, 1, spec("tsp", .08), spec("tsa", .33), spec("sediment", .2))
        b = stream(100, .8, spec("tsp", .02), spec("tse", 0))
        c = stream(200, 1, spec("tsp", "Pending"), spec("tsa", "ND"), spec("tse", "ND (<0.05)"))
        inactive = stream(0, .9, spec("tsp", 50))
        streams = [a, b, c, inactive]
        p = studio.predict_blend(streams, model_config={"missing_spec_mode": "zero_trace", "censored_mode": "zero"})
        shore = {r["key"]: r for r in platts.blend_tank_specs(inputs(streams))}
        for key, represented, value, kind in [
                ("tsp", 180, (100 * .08 + 80 * .02) / 180, "point"),
                ("tsa", 100, .33, "point"), ("tse", 280, 200 * .05 / 280, "upper"),
                ("sediment", 100, .2, "point")]:
            with self.subTest(key=key):
                r = p["sediment_evidence"][key]
                self.assertEqual(next(s for s in p["predicted_specs"] if s["key"] == key), r)
                self.assertEqual(shore[key], r)
                self.assertEqual(r["evidence"], "baseline")
                self.assertEqual(r["bound_kind"], kind)
                self.assertAlmostEqual(r["coverage_mass_pct"], 100 * represented / 380)
                self.assertEqual(p["coverage"][key], r["coverage_mass_pct"])
                self.assertAlmostEqual(float(r["value"].lstrip("≤")), value)
        self.assertTrue(p["sediment_evidence"]["tse"]["value"].startswith("≤"))
        self.assertNotIn("tse", p["headline"])
        self.assertEqual(p["evaluation"]["by_key"]["tsp"]["status"], "unverified")
        self.assertEqual(p["profile"]["envelope"]["tsp_max"], .1)

    def test_nested_planning_mass_survives_storage_and_cross_engine_reuse(self):
        from app.coa import clean_specs
        inside = [stream(50, .8, spec("tsp", "<0.09")), stream(100, 1.1)]
        raw = studio.predict_blend(inside)["predicted_specs"]
        nested = {"source_kind": "BLEND", "volume_bbl": 150, "specs": clean_specs(raw)}
        final = [nested, stream(75, 1, spec("tsp", .03)), stream(25, .8)]
        for rows in [studio.predict_blend(final)["predicted_specs"], platts.blend_tank_specs(inputs(final))]:
            result = next(r for r in rows if r["key"] == "tsp")
            self.assertAlmostEqual(result["coverage_mass_pct"], 11500 / 245)
            self.assertEqual(result["bound_kind"], "upper")
            self.assertAlmostEqual(float(result["value"][1:]), (40 * .09 + 75 * .03) / 115)
        # A legacy synthetic with no coverage metadata cannot become a fully tested stream.
        for kind in ("BLEND", "COUNTERPARTY_AVG"):
            out = studio.predict_blend([stream(90, 1, spec("tsp", .01), source_kind=kind),
                                        stream(10, 1, spec("tsp", .20))])
            self.assertEqual(out["sediment_evidence"]["tsp"]["coverage_mass_pct"], 10)
            self.assertAlmostEqual(out["headline"]["tsp"], .2)

    def test_missing_empty_coa_and_single_synthetic_are_not_direct_results(self):
        rows = [spec("tsp", .04)]
        for comps, expected_cov in [([("A", 10, rows)], 100),
                                    ([("B", 90, []), ("A", 10, rows)], 10),
                                    ([("B", 0, []), ("A", 10, rows)], 100)]:
            blend = platts.blend_tank_specs(comps)
            r = platts.evaluate_specs(blend, "USGC_MF_05")["by_key"]["tsp"]
            self.assertEqual((r["status"], r["evidence"]), ("unverified", "baseline"))
            self.assertAlmostEqual(r["coverage_mass_pct"], expected_cov)
        self.assertEqual(studio.predict_blend([])["sediment_evidence"], {})
        self.assertEqual(studio.predict_blend([stream(100, .95, spec("tsp", "ND"))])["sediment_evidence"], {})

    def test_assumptions_do_not_inherit_measurement_or_coverage(self):
        tagged = spec("tsp", ".02", evidence="baseline", coverage_mass_pct=75)
        measured = stream(10, 1, spec("tsp", ".12"))
        for marker in ({"evidence": "assumption"}, {"evidence": "assumed"}, {"_override": True}):
            edited = {**tagged, **marker, "value": ".001"}
            inputs_ = [stream(90, 1, edited, source_kind="BLEND"), measured]
            with self.subTest(marker=marker):
                pred = studio.predict_blend(inputs_, model_config={"missing_spec_mode": "zero_trace"})
                actual = pred["sediment_evidence"]["tsp"]
                self.assertEqual(float(actual["value"]), .12)
                self.assertEqual(actual["coverage_mass_pct"], 10)
                study = next(s for s in pred["components"][0]["specs"] if s["key"] == "tsp")
                self.assertEqual((study["value"], study["evidence"], study["coverage_mass_pct"]), (".001", "assumption", 0))
                self.assertNotIn("tsp", studio.predict_blend(inputs_[:1])["sediment_evidence"])
                self.assertEqual(edited["coverage_mass_pct"], 75)  # sanitizing never mutates the source
                direct = platts.evaluate_specs([edited], "USGC_MF_05")["by_key"]["tsp"]
                self.assertEqual((direct["status"], direct["evidence"], direct["coverage_mass_pct"]),
                                 ("unverified", "assumption", 0))
                self.assertIsNone(next(
                    r for r in studio.compute_backcast_deltas([tagged | {"coverage_mass_pct": 100}], [edited])
                    if r["key"] == "tsp")["delta"])
        # A predicted cargo may be presented as a barge, without the standalone predicted flag.
        legacy = stream(90, 1, spec("tsp", .001), source_kind="BARGE", source_evidence="predicted")
        res = studio.predict_blend([legacy, measured])["sediment_evidence"]["tsp"]
        self.assertEqual((float(res["value"]), res["coverage_mass_pct"]), (.12, 10))
        # An untouched saved baseline still represents its original 75% of the nested mass.
        untouched = studio.predict_blend([stream(90, 1, tagged, source_kind="BLEND"), measured])
        self.assertEqual(untouched["sediment_evidence"]["tsp"]["coverage_mass_pct"], 77.5)

    def test_synthetic_and_unquantified_parcels_do_not_supply_measured_mass(self):
        measured = {"volume_bbl": 25, "specs": [spec("tsp", .08)]}
        future = {"volume_bbl": 75, "specs": [spec("tsp", .001)], "lab": "CHARYBDIS PREDICTED"}
        for other, coverage in [(future, 25), ({"volume_bbl": 75}, 25), ({"volume_bbl": 0}, 100)]:
            row = next(r for r in platts._composite_specs_from_units([measured, other]) if r["key"] == "tsp")
            self.assertAlmostEqual(row["coverage_mass_pct"], coverage)
            self.assertAlmostEqual(float(row["value"]), .08)
        unknown = platts._composite_specs_from_units([measured, {"volume_bbl": None, "specs": [spec("sulfur", .4)]}])
        self.assertNotIn("tsp", {r["key"] for r in unknown})
        self.assertIn("sulfur", {r["key"] for r in unknown})

    def test_partial_shore_draw_includes_missing_tank_in_denominator(self):
        m = {"id": 1, "stage": "Booked", "movement_type": "BARGE", "move_date": "2026-01-02"}
        sample = {"sample_date": "2026-01-01", "specs_list": [spec("tsp", ".02")]}
        ds = SimpleNamespace(legs={1: [{"tank_id": "A", "planned_bbl": -250}]}, units={}, movements={1: m},
                             tank_by_id={}, tank_coas_by_tank={}, tank_coas={"A": sample},
                             deals={1: [{"id": 1, "side": "SELL", "is_platts_window": True, "grade": "LSFO"}]})
        def result():
            return next(r for r in platts.evaluate_movement(ds, m, date(2026, 1, 1))["legs"][0]["rows"]
                        if r["key"] == "tsp")
        self.assertEqual(result()["shore_status"], "ok")
        ds.legs[1].append({"tank_id": "B", "planned_bbl": -750})
        r = result()
        self.assertEqual((r["shore_status"], r["evidence"], r["coverage_mass_pct"]), ("unverified", "baseline", 25))

    def test_both_raters_require_matching_sample_measurement(self):
        rule = studio.build_effective_profile("USGC_MF_05")
        for evaluate in [lambda rows: studio.evaluate_profile_specs(rows, rule),
                         lambda rows: platts.evaluate_specs(rows, "USGC_MF_05")]:
            for key, value, extra, status in [
                    ("sediment", .01, {}, "unverified"), ("tsa", .01, {}, "unverified"),
                    ("tse", .2, {}, "unverified"), ("tsp", ".07", {}, "ok"),
                    ("tsp", .07, {"user_override": True}, "ok"), ("tsp", .07, {"_override": True}, "unverified"),
                    ("tsp", ".09", {}, "warn"), ("tsp", ".11", {}, "fail"),
                    ("tsp", "<.20", {}, "unverified"), ("tsp", ">.10", {}, "fail"),
                    ("tsp", "≥.10", {}, "unverified"), ("tsp", "ND", {}, "unverified"),
                    ("tsp", .11, {"evidence": "baseline", "coverage_mass_pct": 100}, "unverified"),
                    ("tsp", .05, {"coverage_mass_pct": 50}, "unverified"),
                    ("tsp", .07, {"evidence": "inherited"}, "unverified")]:
                with self.subTest(key=key, value=value, extra=extra):
                    ev = evaluate([spec(key, value, **extra)])
                    self.assertEqual(ev["by_key"]["tsp"]["status"], status)
                    if status == "unverified":
                        self.assertNotEqual(ev["status"], "ok")
            dup = [spec("tsp", .2, sample_id="A"), spec("tsp", .02, sample_id="B")]
            self.assertEqual(evaluate(dup)["by_key"]["tsp"]["status"], "fail")
            self.assertNotIn("tsp", studio.predict_blend([stream(10, 1, *dup)])["sediment_evidence"])

    def test_custom_rules_and_optimizer_cannot_verify_even_complete_loading(self):
        comps = [stream(500, 1, spec("sulfur", .1), spec("tsa", .9), max_bbl=1000, cost_per_bbl=1),
                 stream(500, 1, spec("sulfur", .9), spec("tsa", .9), max_bbl=1000, cost_per_bbl=2)]
        for key in ("tsp", "tsa", "tse", "sediment"):
            limits = {key: {"max": .10}, "sulfur": {"max": .5}}
            opt = studio.optimize_blend(comps, objective="min_cost", spec_profile="CUSTOM", custom_limits=limits,
                                        target_total_bbl=1000, headroom_pct=0)
            self.assertEqual(opt["status"], "unverified")
            self.assertEqual(opt["solver_status"], "optimal")
            self.assertEqual(opt["unverified_specs"], [key])
            self.assertNotIn("within all", opt["message"].lower())
            self.assertNotIn(key, opt["effective_aims"])
            self.assertEqual(opt["prediction"]["components"][0]["volume_bbl"], 1000)
            self.assertEqual(opt["prediction"]["evaluation"]["by_key"][key]["status"], "unverified")
            with self.assertRaisesRegex(ValueError, "Sediment"):
                studio.solve_two_component_target(comps, comp_a_idx=0, comp_b_idx=1, target_key=key, target_value=.1)
            with self.assertRaisesRegex(ValueError, "Sediment"):
                studio.optimize_blend(comps, objective="min_giveaway", giveaway_spec=key, target_total_bbl=1000)
        ok = studio.optimize_blend(comps, spec_profile="CUSTOM", custom_limits={"sulfur": {"max": .5}},
                                   target_total_bbl=1000)
        self.assertEqual(ok["status"], "optimal")

    def test_backcast_does_not_convert_bounds_to_point_errors(self):
        base = studio.predict_blend([stream(10, 1, spec("tsp", "<.05"), spec("tse", .04))])["predicted_specs"]
        delta = studio.compute_backcast_deltas(base, [spec("tsp", .07), spec("tse", .05)])
        by_key = {r["key"]: r for r in delta}
        self.assertIsNone(by_key["tsp"]["delta"])
        self.assertEqual(by_key["tse"]["delta"], .01)


class ViscosityParityTest(unittest.TestCase):
    def test_unequal_gravities_distinguish_all_three_methods_without_changing_density(self):
        streams = [stream(100, .8, spec("visc50", 5)), stream(300, 1.1, spec("visc50", 500))]
        expected = {}
        for basis, offset, weights in [("vol", .8, [100, 300]), ("mass", .7, [80, 330])]:
            idx = sum(w * math.log(math.log(v + offset)) for w, v in zip(weights, [5, 500])) / sum(weights)
            expected[basis] = round(math.exp(math.exp(idx)) - offset, 1)
        expected["linear"] = 376.25
        self.assertEqual(len(set(expected.values())), 3)
        densities = set()
        for basis in (None, "vol", "mass", "linear"):
            opts = {"visc_basis": basis} if basis else {}
            shore = {s["key"]: s for s in platts.blend_tank_specs(inputs(streams), **opts)}
            pred = studio.predict_blend(streams, model_config=opts)
            self.assertAlmostEqual(float(shore["visc50"]["value"]), expected[basis or "vol"], delta=.051)
            self.assertEqual(shore["visc50"]["value"], next(r["value"] for r in pred["predicted_specs"] if r["key"] == "visc50"))
            densities.add(shore["density"]["value"])
        self.assertEqual(len(densities), 1)
