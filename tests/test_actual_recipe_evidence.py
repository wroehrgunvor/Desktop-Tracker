"""Backcast quantities and measurement evidence through the HTTP API, using a disposable DB."""
import unittest

from tests import test_blend_provenance as history


def source(label, qty, unit, **rest):
    return {"label": label, "input_qty": qty, "input_unit": unit, **rest}


def visc(rows):
    return next(s for s in rows if s["key"] == "visc50")


class ActualRecipeEvidenceTest(unittest.TestCase):
    setUp = history.BlendProvenanceTest.setUp
    req = history.BlendProvenanceTest.req
    file_coa = history.BlendProvenanceTest.file_coa

    def blend(self):
        return self.req("POST", "/blends", {"name": "trial", "components": [{"source_kind": "ADHOC", "volume_bbl": 100,
                        "feedstock_family": "ATB", "feedstock_origin": "Plant 7",
                        "specs": [history.spec("sulfur", 1), history.spec("visc50", 81, unit="cSt")]}]})

    def test_quantity_recipes_preserve_originals_across_revisions_retries_and_get(self):
        b = self.blend()
        url = f"/blends/{b['id']}"
        payload = {"sample_ref": "hand-1", "lot_ref": "L7", "sample_type": "hand_blend", "actual_basis": "volume",
                   "measured_specs": [history.spec("sulfur", 1.1)], "actual_recipe": [
                       source("Resid", 0.001, "bbl", source_lot="R1"), source("Cutter", 158.987294928, "mL")]}
        first = self.req("POST", url + "/backcasts", payload)["backcast"]
        self.assertEqual([(r["input_qty"], r["input_unit"], r["pct"]) for r in first["actual_recipe"]],
                         [(0.001, "bbl", 50), (158.987294928, "mL", 50)])
        self.assertEqual(first["actual_recipe"][0]["source_lot"], "R1")
        for retry in (payload, {**payload, "actual_recipe": first["actual_recipe"]}):
            self.assertEqual(self.req("POST", url + "/backcasts", retry)["backcast"], first)
        revised = {**payload, "revises_id": first["id"], "actual_basis": "mass", "revision_ref": "B",
                   "actual_recipe": [source("Resid", "0.001", "MT"), source("Cutter", 500, "g"), source("Flux", 0.5, "kg")]}
        second = self.req("POST", url + "/backcasts", revised)["backcast"]
        self.assertEqual([(r["input_qty"], r["input_unit"], r["pct"]) for r in second["actual_recipe"]],
                         [(.001, "MT", 50), (500, "g", 25), (.5, "kg", 25)])
        self.assertEqual(self.req("POST", url + "/backcasts", revised)["backcast"], second)
        self.assertEqual(self.req("POST", url + "/backcasts", {k: v for k, v in revised.items() if k != "actual_recipe"})["backcast"], second)
        saved = self.req("GET", url)
        self.assertEqual(saved["identified_lot_count"], 1)
        self.assertEqual([r["revision"] for r in saved["backcast_history"]], [1, 2])
        self.assertEqual(saved["backcast_history"][0]["actual_recipe"], first["actual_recipe"])
        self.assertEqual(saved["backcast_history"][1]["forecast_id"], first["forecast_id"])
        for c in (saved["forecast_versions"][0]["recipe"][0], saved["raw_components"][0]):
            self.assertEqual((c["feedstock_family"], c["feedstock_origin"]), ("ATB", "Plant 7"))

    def test_percent_compatibility_and_incompatible_quantities_roll_back(self):
        url = f"/blends/{self.blend()['id']}"
        payload = {"sample_ref": "P", "actual_basis": "volume", "measured_specs": [history.spec("sulfur", 1)],
                   "actual_recipe": [{"label": "Resid", "pct": 71}, {"label": "Cutter", "pct": 29}]}
        first = self.req("POST", url + "/backcasts", payload)["backcast"]
        self.assertEqual(first["actual_recipe"], [{**r, "source_lot": None} for r in payload["actual_recipe"]])
        self.req("POST", url + "/backcasts", {**{k: v for k, v in payload.items() if k != "actual_recipe"},
                                              "revises_id": first["id"], "actual_basis": "mass"}, 422)
        invalid = ([source("a", 1, "mL"), source("b", 1, "g")], [source("a", 1, "L"), {"label": "b", "pct": 30}],
                   [source("a", 1, "L", pct=75), source("b", 1, "L")], [source("a", 0, "bbl")], [source("a", -1, "mL")],
                   [source("a", "Infinity", "bbl")], [source("a", "1e308", "bbl")], [source("a", False, "bbl")],
                   [source("a", 80, "ML")], [{"label": "a", "input_qty": 80}], [{"label": "a", "input_unit": "mL"}],
                   [{"label": "a", "pct": 80}])
        for rows in invalid:
            with self.subTest(rows=rows):
                self.req("POST", url + "/backcasts", {**payload, "actual_recipe": rows}, 422)
        self.req("POST", url + "/backcasts", {**payload, "actual_basis": "unknown", "actual_recipe": [source("a", 1, "g")]}, 422)
        self.assertEqual(self.req("GET", url)["backcast_history"], [first])

    def test_estimates_are_not_actuals_in_manual_or_filed_lab_results(self):
        url = f"/blends/{self.blend()['id']}/backcasts"
        estimates = [history.spec("visc50", 90, unit="cSt", evidence="estimated"), history.spec("resins", 6, evidence="estimate")]
        self.req("POST", url, {"sample_ref": "estimated", "measured_specs": estimates}, 422)
        self.req("POST", url, {"coa_id": self.file_coa(estimates)}, 422)
        mixed = self.req("POST", url, {"coa_id": self.file_coa(estimates + [history.spec("sulfur", 1.2)])})["backcast"]
        by = {s["key"]: s for s in mixed["deltas"]}
        for key in ("visc50", "resins"):
            self.assertEqual([by[key][k] for k in ("actual", "actual_raw", "delta")], [None, None, None])
        self.assertEqual((by["sulfur"]["delta"], mixed["comparable_property_count"]), (.2, 1))

    def test_stale_viscosity_trace_removed_on_nested_save_without_restoring_coverage(self):
        b = self.blend()
        saved = self.req("POST", "/blends", {"name": "nested", "components": [
            {"source_kind": "BLEND", "source_blend_id": b["id"], "volume_bbl": 100}]})
        url = f"/blends/{saved['id']}"
        comp, = saved["raw_components"]
        reading = visc(comp["specs"])
        self.assertIn("visc_trace_for", reading)
        self.assertEqual(reading["coverage_volume_pct"], 100)
        for key, changes in (("value", {"value": "44"}), ("label", {"reported_label": "Viscosity @ 120°C"})):
            with self.subTest(key=key):
                c = {**comp, "specs": [{**reading, **changes}]}
                self.req("PUT", url, {"components": [c]})
                out = self.req("GET", url)
                for stored in (out["raw_components"][0], out["forecast_versions"][-1]["recipe"][0]):
                    row = visc(stored["specs"])
                    self.assertEqual((row["evidence"], row["_override"], row["coverage_volume_pct"]), ("assumed", True, 0))
                    self.assertTrue({"visc_basis", "visc_note", "viscosity_sources", "visc_trace_for"}.isdisjoint(row))
                live = self.req("POST", "/charybdis/calc/evaluate", {"components": [c]})
                current = visc(live["components"][0]["specs"])
                self.assertEqual((current["evidence"], current["coverage_volume_pct"]), ("assumed", 0))
                self.assertNotIn("visc_trace_for", current)
                if key == "value":
                    self.assertEqual(visc(out["predicted_specs"])["coverage_volume_pct"], 0)
                    self.assertEqual(visc(live["predicted_specs"])["coverage_volume_pct"], 0)
