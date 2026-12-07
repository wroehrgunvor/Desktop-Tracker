"""Regression coverage for the analyst and cargo quality workbooks (in-memory, no live data)."""
from io import BytesIO
import unittest

from openpyxl import load_workbook

from app import blending, export_xlsx


class EvidenceWorkbookTest(unittest.TestCase):
    def test_quality_tracker_does_not_export_forecasts_as_lab_points(self):
        legacy = {"notes": "Predicted post-blend specs for sale", "spec_map": {"tsp": "0.04"}}
        self.assertIn("baseline, unverified", export_xlsx._unit_spec_cell(legacy, "tsp"))
        inherited = {"specs": [{"key": "tsp", "value": "0.08", "qualifier": "<", "evidence": "inherited"}]}
        self.assertEqual(export_xlsx._unit_spec_cell(inherited, "tsp"), "<0.08 (inherited, unverified)")

    def test_raw_lineage_and_current_evidence_win_over_inference_and_historical_points(self):
        lineage = {"source_lot": "Lot-X", "feedstock_origin": "Origin X", "feedstock_family": "=literal",
                   "source_ref": "R-45", "source_evidence": "historical_average", "source_forecast_id": 45}
        comps = [
            {"label": "Same", "volume_bbl": 100, **lineage, "specs": [
                {"key": "tsa", "value": "0.092", "coverage_mass_pct": 100},  # old untagged synthetic
                {"key": "tsp", "value": "≥0.15", "coverage_mass_pct": 50, "evidence": "baseline"},
                {"key": "tse", "value": "0.12", "_override": True, "coverage_mass_pct": 100},
            ]},
            {"label": "Same", "volume_bbl": 100, "source_lot": "Lot-Y", "specs": [
                {"key": "tse", "value": "Pending"}, {"key": "tsa", "value": "ND"},
            ]},
        ]
        limits = {k: {"max": 0.1} for k in ("tsp", "tsa", "tse")}
        pred = blending.predict_blend(comps, spec_profile="CUSTOM", custom_limits=limits)
        # Saved API response pairs historical points and current predictions.
        pred["predicted_specs"] = [{"key": k, "value": "0.075", "coverage_mass_pct": 100, "evidence": "baseline"} for k in limits]
        data = export_xlsx.build_charybdis_blend_workbook({"components": comps, "custom_limits": limits}, pred)
        ws = load_workbook(BytesIO(data), data_only=True)
        rows = list(ws["Blend Sheet"].values)
        hdr = next(i for i, row in enumerate(rows) if row[0] == "#")
        self.assertEqual(rows[hdr+1][18:24], tuple(lineage.values()))
        self.assertEqual(rows[hdr+2][18:24], ("Lot-Y", None, None, None, None, None))
        sed = {r[0]: r for r in rows if isinstance(r[0], str)}
        self.assertTrue(sed["Total sediment potential (TSP)"][1].startswith("≥0.15"))
        for key in ("Total sediment accelerated (TSA)", "Total sediment existent (TSE)"):
            self.assertIsNone(sed[key][1])
            self.assertEqual(sed[key][7:9], (0, 100))
        inputs = list(ws["Sediment Inputs"].values)[1:]
        self.assertEqual([r[7] for r in inputs], [0, 50, 0, 0, 0])
        self.assertIn("Assumed", inputs[2][6])
        self.assertIn("No usable", inputs[3][6])

    def test_blend_export_preserves_partial_qualified_evidence_and_unverified_targets(self):
        bounds = {"tsp": {"max": 0.1}, "tsa": {"max": 0.1}, "sediment": {"max": 0.15}}
        nested = {"key": "tsp", "value": "≤0.08", "unit": "wt%", "coverage_mass_pct": 50, "evidence": "baseline"}
        comps = [
            {"label": "Earlier recipe", "source_kind": "BLEND", "volume_bbl": 100, "specs": [nested]},
            {"label": "New lot", "volume_bbl": 100, "specs": [
                {"key": "tse", "value": "0.12", "unit": "wt%", "method": "ISO 10307-1",
                 "sample_id": "sample-2", "coa_revision": "3", "source_document_id": 45},
            ]},
        ]
        cfg = {"visc_basis": "mass", "missing_spec_mode": "zero_trace"}
        pred = blending.predict_blend(comps, model_config=cfg, spec_profile="CUSTOM", custom_limits=bounds)
        pred["sweep"] = {"points": [{"pct_a": 50}]}
        data = export_xlsx.build_charybdis_blend_workbook(
            {"custom_limits": bounds, "model_config": cfg}, pred,
            saved_blends=[{"name": "Historical", "model_config": {"visc_basis": "linear"}, "custom_limits": bounds}],
        )
        wb = load_workbook(BytesIO(data), data_only=True)
        sheet = {r[0]: r for r in wb["Blend Sheet"].values if isinstance(r[0], str)}
        tsp = sheet["Total sediment potential (TSP)"]
        self.assertRegex(tsp[1], r"^≤0\.08")
        self.assertEqual(tsp[4], 0.1)
        self.assertIn("Unverified", tsp[5])
        self.assertIn("baseline", tsp[6])
        self.assertEqual(tsp[7:9], (25, 75))
        tse = sheet["Total sediment existent (TSE)"]
        self.assertEqual((tse[1], tse[7]), (0.12, 50))
        self.assertIn("Unverified", tse[5])
        for label in ["Total sediment accelerated (TSA)", "Sediment (method unspecified)"]:
            self.assertEqual(sheet[label][7:9], (0, 100))
            self.assertIsNone(sheet[label][1])
        self.assertIn("mass-weighted", sheet["Viscosity @ 50°C"][6])
        self.assertIn(sheet["Viscosity @ 50°C"][6], wb["Mixing Curve"]["D1"].value)
        self.assertEqual(wb["Saved Blends"]["S2"].value, "Linear average, volume-weighted")
        rows = list(wb["Sediment Inputs"].values)
        self.assertIn("not measured on blend", rows[1][6])
        self.assertEqual(rows[1][7], 50)
        self.assertIn("ISO 10307-1", rows[2])
        self.assertIn("sample-2", rows[2])
        self.assertIn(45, rows[2])

    def test_quality_export_retains_sample_identity_bounds_and_unresolved_method(self):
        specs = [
            {"key": "tsa", "value": "0.11", "unit": "wt%", "sample_id": "top", "coa_revision": "0"},
            {"key": "tsp", "value": "Pending", "unit": "wt%", "sample_id": "top", "coa_revision": "0"},
            {"key": "tsp", "value": "<0.08", "unit": "wt%", "sample_id": "top", "coa_revision": "1"},
            {"key": "sediment", "value": "0.21", "unit": "wt%"},
        ]
        rec = {"id": 1, "movement_id": 2, "sort_order": 0, "effective_date": "2026-01-01",
               "move_date": "2026-01-01", "volume_bbl": 400, "counterparty": "Fixture", "name": "Lot",
               "unit_type": "BARGE", "side": "BUY", "grade": "LSFO", "location": "BOSTCO",
               "trade_number": "", "move_code": "fixture", "stage": "planned", "alsi_effective": None,
               "specs": specs, "spec_map": {s["key"]: s["value"] for s in specs}}
        data = export_xlsx.build_quality_tracking_workbook([rec], {})
        wb = load_workbook(BytesIO(data), data_only=True)
        rows = list(wb["Sediment Inputs"].values)[1:]
        self.assertEqual([r[4] for r in rows], [0.11, "Pending", "<0.08", 0.21])
        summary = dict(zip((c.value for c in wb["Quality Tracker"][8]), (c.value for c in wb["Quality Tracker"][9])))
        self.assertEqual(summary["Sediment (method unspecified) (wt%)"], 0.21)
        self.assertEqual(summary["Total sediment accelerated (TSA) (wt%)"], 0.11)
        self.assertIn("Multiple readings", summary["Total sediment potential (TSP) (wt%)"])


if __name__ == "__main__":
    unittest.main()
