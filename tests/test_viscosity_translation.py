"""Temperature-qualified viscosity predictions; synthetic inputs only, no database."""
import math
import unittest
from datetime import date
from types import SimpleNamespace

from app import blending as studio, platts_specs as platts


def spec(key, value, **kw):
    return {"key": key, "value": str(value), **kw}


def stream(name, vol, api, *specs, cost=1):
    return {"name": name, "label": name, "volume_bbl": vol, "max_bbl": 45000,
            "cost_per_bbl": cost, "specs": [spec("api", api), *specs]}


def tanks(streams):
    return [(s["name"], s["volume_bbl"], s["specs"]) for s in streams]


def vrow(rows):
    return next(s for s in rows if s["key"] == "visc50")


def translate(value, temp, slope):
    # Independent form of Walther: ln(v50+.7) / ln(vt+.7) = (Tt/T50)^B
    return round(math.exp(math.log(value + .7) * ((temp + 273.15) / 323.15) ** slope) - .7, 2)


def blend(values, volumes, apis, basis):
    weights = [q * 141.5 / (131.5 + a) if basis == "mass" else q for q, a in zip(volumes, apis)]
    if basis == "linear":
        return sum(w * v for w, v in zip(weights, values)) / sum(weights)
    offset = .8 if basis == "vol" else .7
    return math.exp(math.exp(sum(w * math.log(math.log(v + offset)) for w, v in zip(weights, values))
                             / sum(weights))) - offset


class ViscosityTranslationTest(unittest.TestCase):
    def test_asymmetric_40_and_100_only_streams_use_same_temperature_before_blending(self):
        streams = [stream("Resid", 7000, 9.5, spec("visc", 530, label="Kinematic viscosity @ 104°F")),
                   stream("Cutter", 3000, 27, spec("visc100", 4, unit="mm²/s"))]
        for slope in (2, 4.5):
            expected_inputs = [translate(530, 40, slope), translate(4, 100, slope)]
            for basis in ("vol", "mass", "linear"):
                with self.subTest(slope=slope, basis=basis):
                    cfg = {"visc_basis": basis, "walther_slope": slope}
                    p = studio.predict_blend(streams, model_config=cfg)
                    expected = blend(expected_inputs, [7000, 3000], [9.5, 27], basis)
                    self.assertAlmostEqual(p["headline"]["visc50"], expected, delta=.015)
                    r = vrow(p["predicted_specs"])
                    self.assertAlmostEqual(float(r["value"]), expected, delta=.056)
                    self.assertEqual(r, vrow(platts.blend_tank_specs(tanks(streams), model_config=cfg)))
                    self.assertEqual(r, vrow(platts._composite_specs_from_units(streams, model_config=cfg)))
                    self.assertEqual((r["evidence"], r["coverage_volume_pct"]), ("predicted", 100))
                    for i, t in enumerate((40, 100)):
                        src = r["viscosity_sources"][i]
                        self.assertEqual((src["target_temp_c"], src["source_temps_c"], src["walther_slope"],
                                          src["value_cst"], src["evidence"], src["source_evidence"]),
                                         (50, [t], slope, expected_inputs[i], "estimated", ["measured"]))
                        self.assertIn(f"{t}°C", p["evaluation"]["by_key"]["visc50"]["note"])

    def test_two_point_fit_single_tank_and_direct_scorecards(self):
        rows = [spec("visc40", 460), spec("visc100", 21)]
        fitted = math.log(math.log(460.7) / math.log(21.7)) / math.log(373.15 / 313.15)
        expected = translate(460, 40, fitted)
        profile = studio.build_effective_profile("USGC_HSFO")
        for slope in (1, 7):
            cfg = {"walther_slope": slope}
            shore = vrow(platts.blend_tank_specs([("A", 10, rows)], walther_slope=slope))
            self.assertAlmostEqual(float(shore["value"]), expected, delta=.051)
            for ev in (platts.evaluate_specs(rows, "USGC_HSFO", model_config=cfg),
                       studio.evaluate_profile_specs(rows, profile, model_config=cfg)):
                r = ev["by_key"]["visc50"]
                src, = r["viscosity_sources"]
                self.assertEqual((r["status"], r["evidence"], src["source_temps_c"]),
                                 ("unverified", "estimated", [40, 100]))
                self.assertAlmostEqual(src["walther_slope"], fitted)
                self.assertEqual(src["value_cst"], expected)
                self.assertIn("fitted B=", r["note"])
        direct = rows + [spec("visc50", 410)]
        ev = platts.evaluate_specs(direct, "USGC_HSFO")
        self.assertEqual((ev["by_key"]["visc50"]["status"], ev["by_key"]["visc50"]["evidence"]), ("fail", "measured"))
        self.assertEqual(platts.evaluate_specs(direct, "USGC_HSFO", {"visc_slider": True})
                         ["by_key"]["visc50"]["status"], "slider")
        src, = vrow(platts.blend_tank_specs([("A", 10, direct)]))["viscosity_sources"]
        self.assertEqual((src["source_temps_c"], src["method"], src["value_cst"]), ([50], "at_50c", 410))

    def test_unknown_120_conflicting_temperature_and_incompatible_units_are_not_50c(self):
        for bad in (spec("visc", 7), spec("visc", 7, unit="cSt @ 120°C"),
                    spec("visc50", 7, reported_label="Viscosity at 120 degrees Celsius"),
                    spec("visc120", 7, label="Viscosity at 50°C"), spec("visc50", 7, unit="cP"),
                    spec("visc50", "120°C"), spec("visc40", "<7")):
            with self.subTest(bad=bad):
                streams = [stream("Other", 90, 15, bad), stream("Known", 10, 15, spec("visc50", 220))]
                p = studio.predict_blend(streams)
                self.assertIsNone(p["components"][0]["visc50"])
                self.assertEqual(p["headline"]["visc50"], 220)
                r = vrow(platts.blend_tank_specs(tanks(streams)))
                self.assertEqual((float(r["value"]), r["coverage_volume_pct"]), (220, 10))
                self.assertEqual(p["evaluation"]["by_key"]["visc50"]["status"], "unverified")
                self.assertEqual(r["viscosity_sources"][0]["evidence"], "missing")
                ev = platts.evaluate_specs([bad], "USGC_HSFO")
                self.assertNotIn("visc50", ev["by_key"])
                self.assertIn("visc_temp", [a["code"] for a in ev["alerts"]])
        bounded = [spec("visc50", "<100")]
        r = vrow(platts.blend_tank_specs([("B", 1, bounded)], model_config={"censored_mode": "half_limit"}))
        self.assertEqual((float(r["value"]), r["viscosity_sources"][0]["evidence"]), (50, "assumption"))
        for not_actual in ([spec("visc40", 140)], [spec("visc50", 17, evidence="predicted")], bounded):
            self.assertIsNone(vrow(studio.compute_backcast_deltas([r], not_actual))["delta"])

    def test_partial_or_unsupported_inputs_do_not_clear_a_whole_blend_target(self):
        unknown = stream("Other", 100, 15, spec("visc", 2, label="Viscosity @ 120°C"))
        known = stream("Known", 900, 12, spec("visc50", 140))
        opted = studio.optimize_blend([{**unknown, "is_fixed": True}, known], target_total_bbl=1000,
                                      spec_profile="CUSTOM", custom_limits={"visc50": {"max": 380}})
        self.assertEqual((opted["solver_status"], opted["status"], opted["unverified_specs"]),
                         ("optimal", "unverified", ["visc50"]))
        with self.assertRaisesRegex(ValueError, "temperature-qualified"):
            studio.solve_two_component_target([known, stream("B", 300, 11, spec("visc50", 380)), unknown],
                                              comp_a_idx=0, comp_b_idx=1, target_key="visc50", target_value=210)
        p = studio.predict_blend([stream("Bound", 100, 11, spec("visc40", "<300"))], spec_profile="USGC_HSFO")
        self.assertIsNone(p["headline"]["visc50"])
        self.assertNotIn("visc50", p["evaluation"]["by_key"])
        # A zero volume parcel contributes nothing even if a different parcel has an unknown draw.
        rows = platts._composite_specs_from_units([known, {**known, "name": "?", "volume_bbl": None},
                                                   stream("Empty", 0, 12, spec("visc50", 1000))])
        r = vrow(rows)
        self.assertEqual(float(r["value"]), 140)
        self.assertIsNone(r["coverage_volume_pct"])
        self.assertEqual(platts.evaluate_specs(rows, "USGC_HSFO")["by_key"]["visc50"]["status"], "unverified")

    def test_measured_50_and_translated_component_are_both_included(self):
        a = stream("A", 600, 19, spec("visc50", 120), spec("visc40", 900))
        b = stream("B", 400, 9.5, spec("visc100", 36))
        for basis in ("vol", "mass"):
            cfg = {"visc_basis": basis, "walther_slope": 3.2, "visc_bias_cst": -1.5}
            p = studio.predict_blend([a, b], model_config=cfg)
            r = vrow(platts.blend_tank_specs(tanks([a, b]), model_config=cfg))
            expected = blend([120, translate(36, 100, 3.2)], [600, 400], [19, 9.5], basis) - 1.5
            self.assertAlmostEqual(float(r["value"]), expected, delta=.06)
            self.assertEqual(r, vrow(p["predicted_specs"]))
            self.assertEqual([s["evidence"] for s in r["viscosity_sources"]], ["measured", "estimated"])

    def test_nested_prediction_does_not_restore_lost_source_coverage(self):
        inner = studio.predict_blend([stream("A", 200, 15, spec("visc40", 100)), stream("B", 800, 12)])
        outer = [stream("Prior", 500, 13, vrow(inner["predicted_specs"])), stream("Lab", 500, 20, spec("visc50", 60))]
        for expected in (60, None):
            p = studio.predict_blend(outer, spec_profile="USGC_HSFO")
            r = vrow(platts.blend_tank_specs(tanks(outer)))
            self.assertEqual(r, vrow(p["predicted_specs"]))
            self.assertEqual(r["coverage_volume_pct"], expected)
            self.assertEqual(p["evaluation"]["by_key"]["visc50"]["status"], "unverified")
            # Old snapshots may retain only the general evidence tag.
            outer[0]["specs"][-1] = spec("visc50", r["value"], evidence="predicted")

    def test_giveaway_without_viscosity_rule_still_uses_selected_model(self):
        comps = [stream("Resid", 250, 12, spec("visc50", 2000), spec("sulfur", .9)),
                 stream("Light", 250, 12, spec("visc50", 2), spec("sulfur", .1)),
                 stream("Middle", 500, 12, spec("visc40", 160), spec("sulfur", .5))]
        for basis in ("vol", "mass", "linear"):
            cfg = {"visc_basis": basis, "walther_slope": 4.1}
            result = studio.optimize_blend(comps, objective="min_giveaway", giveaway_spec="visc50",
                                           custom_limits={"sulfur": {"max": .5}}, spec_profile="CUSTOM",
                                           headroom_pct=0, target_total_bbl=1000, model_config=cfg)
            self.assertEqual(result["status"], "optimal")
            expected = 1001. if basis == "linear" else translate(160, 40, 4.1)
            self.assertAlmostEqual(result["prediction"]["headline"]["visc50"], expected, delta=.01)

    def test_ratio_and_min_cost_lp_use_selected_basis_and_single_point_slope(self):
        streams = [stream("A", 7000, 9.5, spec("visc40", 530)),
                   stream("B", 3000, 27, spec("visc100", 4), cost=5)]
        for basis in ("vol", "mass", "linear"):
            cfg = {"walther_slope": 4.2, "visc_basis": basis}
            target = round(blend([translate(530, 40, 4.2), translate(4, 100, 4.2)],
                                 [4200, 5800], [9.5, 27], basis), 4)
            ratio = studio.solve_two_component_target(streams, comp_a_idx=0, comp_b_idx=1, total_bbl=10000,
                                                      target_key="visc50", target_value=target, model_config=cfg)
            self.assertTrue(ratio["solved"])
            self.assertAlmostEqual(ratio["vol_a_bbl"], 4200, delta=.1)
            res = studio.optimize_blend(streams, objective="min_cost", target_total_bbl=10000, spec_profile="CUSTOM",
                                        custom_limits={"visc50": {"max": target}}, headroom_pct=0, model_config=cfg)
            self.assertEqual(res["status"], "optimal")
            p = res["prediction"]
            self.assertAlmostEqual(p["components"][0]["volume_bbl"], 4200, delta=1)
            self.assertAlmostEqual(p["headline"]["visc50"], target, delta=.02)
            self.assertAlmostEqual(float(vrow(platts.blend_tank_specs(tanks(ratio["components"]), model_config=cfg))
                                         ["value"]), target, delta=.056)

    def test_movement_keeps_shore_translation_when_direct_loaded_reading_supersedes_it(self):
        m = {"id": 1, "stage": "Booked", "movement_type": "BARGE", "move_date": "2026-01-02"}
        sample = {"sample_date": "2026-01-01", "specs_list": [spec("visc40", 530)]}
        ds = SimpleNamespace(legs={1: [{"tank_id": "A", "planned_bbl": -250}]}, units={}, movements={1: m},
                             tank_by_id={}, tank_coas_by_tank={}, tank_coas={"A": sample},
                             deals={1: [{"id": 1, "side": "SELL", "is_platts_window": True, "grade": "HSFO"}]})
        def movement_row():
            return vrow(platts.evaluate_movement(ds, m, date(2026, 1, 1), model_config={"walther_slope": 2})
                        ["legs"][0]["rows"])
        r = movement_row()
        self.assertEqual(r["shore_status"], "unverified")
        self.assertIn("assumed B=2", r["note"])
        ds.units[1] = [{"name": "Loaded", "volume_bbl": 250, "specs": [spec("visc50", 251)]}]
        r = movement_row()
        self.assertEqual((r["status"], r["loaded_evidence"], r["shore_evidence"]), ("ok", "measured", "estimated"))
        self.assertIn("40°C", r["shore_note"])

    def test_hb2_replay_no_fit_to_lab(self):
        streams = [stream("A", 36900, 10, spec("visc50", 389.1)), stream("B", 8100, 19.2, spec("visc50", 51.17))]
        for basis, expected, signed_error in [("vol", 253.70, 2.7), ("mass", 258.99, 8.0)]:
            p = studio.predict_blend(streams, model_config={"visc_basis": basis})
            r = vrow(platts.blend_tank_specs(tanks(streams), basis))
            self.assertEqual(p["headline"]["visc50"], expected)
            self.assertAlmostEqual(expected, blend([389.1, 51.17], [36900, 8100], [10, 19.2], basis), delta=.01)
            self.assertEqual(r, vrow(p["predicted_specs"]))
            self.assertAlmostEqual(float(r["value"]) - 251.0, signed_error)
            self.assertEqual(vrow(studio.compute_backcast_deltas([r], [spec("visc50", 251)]))["delta"], -signed_error)
            self.assertEqual([s["method"] for s in r["viscosity_sources"]], ["at_50c", "at_50c"])
