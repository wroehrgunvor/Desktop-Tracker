"""Exercise the actual HTTP/XLSX path in a disposable tracker, then open the downloaded file."""
import unittest
from zipfile import ZipFile

from openpyxl import load_workbook

from app import export_xlsx
from tests import test_blend_provenance as history


class StudioSensitivityExportTest(unittest.TestCase):
    setUp = history.BlendProvenanceTest.setUp
    req = history.BlendProvenanceTest.req

    def workbook(self, payload):
        response = self.c.post("/api/charybdis/calc/export.xlsx", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml.sheet", response.headers["Content-Type"])
        self.assertIn(".xlsx", response.headers["Content-Disposition"])
        path = self.path.with_name("download.xlsx")
        path.write_bytes(response.content)
        with ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
        book = load_workbook(path, data_only=True)
        self.addCleanup(book.close)
        return book

    def test_api_download_matches_full_recipe_points_and_makes_uncertainty_visible(self):
        draft = {"sensitivity": {"mode": "rest", "comp_a_idx": 1, "preview_pct": 67.1234567},
                 "model_config": {"shrinkage_pct": 1.5}, "spec_profile": "CUSTOM",
                 "custom_limits": {"sulfur": {"max": .5}, "tsp": {"max": .1}}, "sell_price_per_bbl": 5,
                 "target_total_bbl": 50000, "components": [
                     {"source_kind": "HEEL", "label": "Heel", "volume_bbl": 25, "cost_per_bbl": 3},
                     {"label": "=Heavy", "input_unit": "KB", "input_qty": .080, "max_bbl": 100,
                      "cost_per_bbl": 0, "specs": [{"key": "sulfur", "value": "0.68"},
                                                   {"key": "tsp", "value": "0.04", "unit": "wt%"}]},
                     {"label": "Other", "volume_bbl": 43.21}, {"label": "Other", "volume_bbl": 22}]}
        eval_res = self.req("POST", "/charybdis/calc/evaluate", draft)
        chart = eval_res["sensitivity"]
        book = self.workbook(draft)
        self.assertNotIn("Mixing Curve", book.sheetnames)
        self.assertIn("Blend Sheet", book.sheetnames)
        self.assertIn("Sediment Inputs", book.sheetnames)
        self.assertEqual(book["Sediment Inputs"].freeze_panes, "B2")
        sheet = book["Blend Sensitivity"]
        self.assertEqual(sheet.freeze_panes, "B2")
        rows = list(sheet.values)
        header = rows[0]
        self.assertEqual(header[:7], ("Scenario", "Stream A share of variable pool (%)",
                         "Stream 1: Heel (gross bbl)", "Stream 2: =Heavy (gross bbl)",
                         "Stream 3: Other (gross bbl)", "Stream 4: Other (gross bbl)", "Modeled net blend (bbl)"))
        self.assertEqual(header[7:15], tuple(export_xlsx._SENSITIVITY_CORE.values()))
        self.assertIn("Margin ($/bbl)", header)
        self.assertNotIn("Price adjustment ($/bbl)", header)  # not configured
        self.assertEqual(header[-5:], ("Price coverage (%)", "Model status", "Quantity blockers",
                                       "Missing / unverified metrics", "Sediment verification"))
        self.assertFalse(any("tsp" in h.lower() for h in header))
        current_seen = preview_seen = False
        for p, row in zip(chart["points"], rows[1:]):
            data = dict(zip(header, row))
            self.assertAlmostEqual(row[1], p["pct"])
            for v, expected in zip(row[2:6], p["volumes_bbl"]):
                self.assertAlmostEqual(v, expected)
            self.assertAlmostEqual(data["Modeled net blend (bbl)"], p["net_bbl"])
            if p["pct"] == chart["current_pct"]:
                self.assertEqual(row[0], "Current")
                current_seen = True
            elif p["pct"] == draft["sensitivity"]["preview_pct"]:
                self.assertEqual(row[0], "Preview")
                preview_seen = True
            else:
                self.assertEqual(row[0], "Modeled")
            for key, column in export_xlsx._SENSITIVITY_CORE.items():
                self.assertEqual(data[column], p["values"][key])
            self.assertEqual(data["Quantity blockers"], "; ".join(p["issues"]) or None)
            self.assertEqual(data["Model status"], p["status"])
            self.assertIn("Unverified (TSP)", data["Sediment verification"])
            if p["pct"] == 0:
                self.assertIsNone(data["Sulfur (wt%)"])
            elif p["pct"] < 100:
                self.assertIn("Sulfur (wt%): unverified", data["Missing / unverified metrics"])
                self.assertIsNone(data["Blend cost ($/bbl)"])
                self.assertLess(data["Price coverage (%)"], 100)
            else:
                self.assertIsNotNone(data["Blend cost ($/bbl)"])
                self.assertIn("exceeds maximum", data["Quantity blockers"])
        self.assertTrue(current_seen and preview_seen)
        meta = {r[0]: r[1] for r in rows[len(chart["points"]) + 1:] if r[0]}
        self.assertEqual(meta["Mode"], "rest")
        self.assertEqual(meta["Stream A"], "#2: =Heavy")
        self.assertEqual(meta["Balancing streams"], "#3: Other; #4: Other")
        self.assertEqual(meta["Held streams"], "#1: Heel")
        self.assertAlmostEqual(meta["Variable pool (gross bbl)"], 145.21)
        self.assertAlmostEqual(meta["Whole recipe (gross bbl)"], 170.21)
        self.assertLess(meta["Current modeled blend (net bbl)"], meta["Whole recipe (gross bbl)"])
        self.assertIn("before shrinkage", meta["Quantity basis"])

    def test_pair_current_preview_exact_overlap_and_empty_reason_without_legacy_fallback(self):
        draft = {"components": [{"label": "held", "volume_bbl": 55}, {"label": "A", "volume_bbl": 200},
                                {"label": "B", "volume_bbl": 600}],
                 "sensitivity": {"mode": "pair", "comp_a_idx": 1, "comp_b_idx": 2, "preview_pct": 25}}
        book = self.workbook(draft)
        rows = list(book["Blend Sensitivity"].values)
        merged, = [r for r in rows if r[0] == "Current + Preview"]
        self.assertEqual(merged[1:5], (25, 55, 200, 600))
        settings = {r[0]: r[1] for r in rows if r[0]}
        self.assertEqual(settings["Balancing streams"], "#3: B")
        self.assertEqual(settings["Variable pool (gross bbl)"], 800)
        empty = self.workbook({**draft, "components": []})
        self.assertNotIn("Mixing Curve", empty.sheetnames)
        empty_rows = list(empty["Blend Sensitivity"].values)
        self.assertTrue(dict((r[0], r[1]) for r in empty_rows).get("Unavailable reason"))
        self.assertFalse(any(r[0] in ("Current", "Preview", "Modeled") for r in empty_rows))
        legacy = self.workbook({"components": draft["components"]})
        self.assertIn("Mixing Curve", legacy.sheetnames)
        self.assertNotIn("Blend Sensitivity", legacy.sheetnames)
        self.assertEqual(legacy["Mixing Curve"].freeze_panes, "B2")

    def test_targeted_assay_columns_keep_unknowns_blank_and_report_native_units(self):
        draft = {"sensitivity": {"mode": "pair", "comp_b_idx": 0}, "spec_profile": "CUSTOM",
                 "custom_limits": {"vanadium": {"max": 80}, "tan": {"max": 1.5}, "h2s": {"max": 2}},
                 "components": [{"label": "B", "volume_bbl": 100, "specs": [{"key": "api", "value": "16"}]},
                                {"label": "A", "volume_bbl": 50, "specs": [{"key": "api", "value": "16"},
                                 {"key": "vanadium", "value": "67"}, {"key": "tan", "value": "1.25"},
                                 {"key": "nickel", "value": "99"}]}]}
        result = self.req("POST", "/charybdis/calc/evaluate", draft)["sensitivity"]
        rows = list(self.workbook(draft)["Blend Sensitivity"].values)
        names = {k: f"{v['label']} ({v['unit']})" for k, v in result["metric_meta"].items()}
        header = rows[0]
        self.assertIn("Vanadium (mg/kg)", header)
        self.assertIn("Acid number (mg KOH/g)", header)
        self.assertIn("H2S (mg/kg)", header)
        self.assertNotIn("Nickel (mg/kg)", header)
        for row, point in zip(rows[1:], result["points"]):
            exported = dict(zip(header, row))
            for key in ("vanadium", "tan", "h2s"):
                self.assertEqual(exported[names[key]], point["values"][key])
            self.assertIn("H2S (mg/kg): not modeled, 0.00% coverage", exported["Missing / unverified metrics"])
            if point["pct"] == 0:
                self.assertIn("Vanadium (mg/kg): not modeled, 0.00% coverage", exported["Missing / unverified metrics"])
            elif point["pct"] < 100:
                self.assertIn("Vanadium (mg/kg): unverified", exported["Missing / unverified metrics"])
