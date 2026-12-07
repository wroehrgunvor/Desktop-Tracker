"""Synthetic prospective experiments for the offline tool; no local lab data or database."""
import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tools import tsp_shadow as s

AT = s.timestamp("2026-10-10T00:00:00Z")
AFTER = "2026-10-11T00:00:00Z"
BEFORE = "2026-10-09T00:00:00Z"


def plan(**extra):
    return {"study_id": "test", "lots": {"200-7": "lot-a", "100-16": "lot-b"},
            "basis": "mass", "procedure": "ISO 10307-2 thermal", "sample_type": "hand_blend",
            "target_pct": [18], "error_band_wt_points": .02, **extra}


def row(pct, value, sample=None, **extra):
    return {"stream_count": 1 if pct in (0, 100) else 2, "pct_100_16": pct, "basis": "mass",
            "sample_type": "retained_stock" if pct in (0, 100) else "hand_blend",
            "lot_200_7": "lot-a", "lot_100_16": "lot-b", "sample_id": sample or f"S{pct}",
            "report_ref": "CERT", "revision": 1, "reported_at": BEFORE, "assay": "TSP",
            "procedure": "ISO 10307-2 thermal", "value_wt_pct": value, **extra}


def anchors():
    return [row(0, .05), row(10, .12), row(25, .15), row(100, .03)]


class ShadowTest(unittest.TestCase):
    def test_grouped_comparison_revisions_blind_repeats_and_inclusive_limit(self):
        anchors_ = anchors() + [row(25, .99, revision=2, reported_at=AFTER)]
        f = s.freeze(plan(), anchors_, AT)
        p, = f["predictions"]
        self.assertAlmostEqual(p["linear_mass"], .0464)
        self.assertAlmostEqual(p["local_curve"], .136)
        self.assertIsNone(p["published_grid"])
        self.assertEqual(f["excluded_calibration"], {"reported_after_freeze": 1})
        actuals = [row(18, .16, "r1", reported_at=AFTER),
                   row(18, .14, "r1", revision=2, reported_at=AFTER), row(18, .10, "r2", reported_at=AFTER)]
        result = s.score([f], actuals)
        m = result["overall"]["models"]
        self.assertEqual((len(result["groups"][0]["preparations"]), m["local_curve"]["quantified_groups"]), (2, 1))
        self.assertEqual(result["groups"][0]["preparations"][0]["revision"], 2)
        self.assertEqual((m["linear_mass"]["false_pass_groups"], m["local_curve"]["false_fail_groups"]), (1, 1))
        self.assertAlmostEqual(m["local_curve"]["bias_wt_points"], .016)
        self.assertAlmostEqual(m["linear_mass"]["mae_wt_points"], .0736)
        self.assertEqual(m["local_curve"]["all_repeats_in_band_fraction"], 0)
        self.assertEqual(m["published_grid"]["prediction_coverage"], 0)
        self.assertEqual(result["overall"]["paired_baseline_vs_curve"]["linear_mass"]["predicted_and_scored"], 1)

    def test_curve_can_bend_downward_and_volume_is_not_mass(self):
        pl = plan(basis="volume", density_kg_m3={"200-7": 1000, "100-16": 850},
                  reference_temperature_c=15, density_source_ref="DENS")
        rs = [row(v, y, basis="volume") for v, y in ((0, .15), (10, .06), (25, .04), (100, .11))]
        p = s.freeze(pl, rs, AT)["predictions"][0]
        x = .18*850/(.82*1000+.18*850)
        self.assertAlmostEqual(p["mass_fraction_100_16"], x)
        self.assertAlmostEqual(p["linear_mass"], .15*(1-x) + .11*x)
        self.assertLess(p["local_curve"], p["linear_mass"])
        self.assertNotEqual(p["mass_fraction_100_16"], .18)
        with self.assertRaises(ValueError):
            s.freeze({**pl, "density_kg_m3": {}}, rs, AT)

    def test_abstain_without_bracketing_local_evidence_or_blind_outcome(self):
        for rows, curve, linear in (
                ([], None, None), ([row(10, .05)], None, None),
                ([row(0, .02), row(100, .02)], None, .02),
                ([row(10, .04), row(14, .06)], None, None)):
            f = s.freeze(plan(), rows, AT)
            self.assertEqual((f["predictions"][0]["local_curve"], f["predictions"][0]["linear_mass"]), (curve, linear))
            result = s.score([f], [row(18, .11, assay="TSA"), row(18, "Pending"), row(18, .05, sample_type="level_sample"),
                                   row(18, "<0.11", "nd"), row(18, .10, stream_count=3),
                                   row(18, .20, lot_100_16="new"), row(18, .07, basis="volume"),
                                   row(17.9, .06), row(18, .08, procedure="accelerated")])
            self.assertIsNone(result["overall"]["models"]["local_curve"]["mae_wt_points"])
            self.assertEqual(result["overall"]["models"]["linear_mass"]["quantified_groups"], 0)
            self.assertIn("different_lots", result["excluded_by_study"]["test"])

    def test_no_ratio_or_revision_leakage_and_repeat_ids_are_not_independent(self):
        with self.assertRaisesRegex(ValueError, "held-out"):
            s.freeze(plan(), anchors() + [row(18, .11)], AT)
        f = s.freeze(plan(), anchors(), AT)
        rep = s.score([f], [row(18, .11, "known"), row(18, .2, "known", revision=2, reported_at=AFTER),
                            row(18, .13, "another", reported_at=AFTER)])
        self.assertEqual(rep["overall"]["models"]["local_curve"]["predicted_and_scored"], 0)
        self.assertEqual(rep["excluded_by_study"]["test"]["repeat_of_disclosed_ratio"], 1)
        # A previous pending result is not a leaked numeric label.
        self.assertEqual(s.score([f], [row(18, "Pending"), row(18, .14, revision=2, reported_at=AFTER)])
                         ["groups"][0]["observed_mean"], .14)
        with self.assertRaisesRegex(ValueError, "reused"):
            s.score([f], [row(18, .11, "S10", reported_at=AFTER)])
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            s.score([f], [row(18, .11, reported_at=AFTER), row(18, .12, reported_at=AFTER)])

    def test_time_and_lot_cohorts_and_coverage_on_unseen_lots(self):
        f = s.freeze(plan(), anchors(), AT)
        forecasts = [f]
        rs = [row(18, .13, reported_at=AFTER)]
        for index, lots in enumerate([{"200-7": "lot-c", "100-16": "lot-b"}, {"200-7": "lot-d", "100-16": "lot-e"}]):
            forecasts.append(s.freeze(plan(lots=lots, study_id=f"new{index}"), [], s.timestamp(AFTER)))
            rs.append(row(18, .14, lot_200_7=lots["200-7"], lot_100_16=lots["100-16"],
                          reported_at="2026-11-01T10:00:00+02:00"))
        result = s.score(forecasts, rs, s.timestamp("2026-10-10T12:15:00Z"))
        self.assertEqual(set(result["by_cohort"]), {"earlier", "later_shared_lot", "later_distinct_lots"})
        self.assertEqual(result["by_cohort"]["later_distinct_lots"]["models"]["local_curve"]["prediction_coverage"], 0)
        self.assertAlmostEqual(result["overall"]["models"]["linear_mass"]["prediction_coverage"], 1/3)
        with self.assertRaisesRegex(ValueError, "same lot"):
            s.score([f, {**f, "plan": {**f["plan"], "study_id": "dupe"}}], rs)
        with self.assertRaises(ValueError):
            s.freeze(plan(lots={"200-7": "a", "100-16": "b", "third": "c"}), [], AT)

    def test_published_comparator_grid_boundaries_and_comparability(self):
        chem = {"pct_100_16": 18, "comparable_to_table3": True, "evidence": "measured",
                "source_ref": "chem", "n_paraffins_method": "documented fractionation",
                "asphaltenes_method": "documented precipitation method", "comparability_note": "test only",
                "available_at": BEFORE, "n_paraffins_wt_pct": 58, "asphaltenes_wt_pct": 3.5}
        self.assertEqual(s.freeze(plan(chemistry=[chem]), [], AT)["predictions"][0]["published_grid"], .11)
        for n, a, expect in ((61, 2, .08), (62, 2, .17), (61.5, 2, .125),
                             (55, .5, .02), (70, 3.5, 3.61), (70.1, 2, None), (59, .49, None)):
            self.assertEqual(s.grid({**chem, "n_paraffins_wt_pct": n, "asphaltenes_wt_pct": a}, AT), expect)
        for change in ({"evidence": "inferred"}, {"comparable_to_table3": False}, {"available_at": AFTER},
                       {"asphaltenes_method": ""}, {"comparability_note": ""}):
            self.assertIsNone(s.grid({**chem, **change}, AT))

    def test_cli_writes_new_forecast_only_and_works_before_results_exist(self):
        with tempfile.TemporaryDirectory() as work:
            p, cal, frozen = (Path(work)/name for name in ("plan.json", "rows.csv", "f.json"))
            p.write_text(json.dumps(plan()), encoding="utf-8")
            with cal.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=s.COLS)
                w.writeheader()
            with redirect_stdout(io.StringIO()):
                s.main(["freeze", str(p), str(cal), str(frozen)])
            original = frozen.read_bytes()
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                s.main(["freeze", str(p), str(cal), str(frozen)])
            self.assertEqual(original, frozen.read_bytes())
            with redirect_stdout(io.StringIO()) as output:
                s.main(["score", str(cal), str(frozen)])
            self.assertEqual(json.loads(output.getvalue())["overall"]["models"]["linear_mass"]["quantified_groups"], 0)
