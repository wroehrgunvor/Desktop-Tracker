"""Use real forecast rows and disposable storage; no operational database or files."""
import unittest

from app import coa
from tests import test_blend_provenance as fixtures


def visc(rows):
    return next(s for s in rows if s["key"] == "visc50")


class ViscosityStorageTest(unittest.TestCase):
    setUp = fixtures.BlendProvenanceTest.setUp
    req = fixtures.BlendProvenanceTest.req

    def test_forecast_to_parcel_to_nested_blends(self):
        source = self.req("POST", "/blends", {"name": "Source", "model_config": {"visc_basis": "mass"},
                          "components": [
                              {"label": "Translated", "source_kind": "ADHOC", "volume_bbl": 250,
                               "specs": [{"key": "visc40", "value": "460"}, {"key": "visc100", "value": "21"}]},
                              {"label": "No assay", "source_kind": "ADHOC", "volume_bbl": 750, "specs": []}]})
        original = visc(source["predicted_specs"])
        self.assertEqual(original["coverage_volume_pct"], 25)
        mv = self.req("POST", "/movements", {"move_date": "2026-12-05", "movement_type": "BARGE"})
        payload = {"name": "Parcel", "specs": [original], "unit_type": "BARGE"}
        unit = self.req("POST", f"/movements/{mv['id']}/units", payload)["delivery_units"][0]
        read = visc(self.req("GET", f"/movements/{mv['id']}")["delivery_units"][0]["specs"])
        self.assertEqual({k: read[k] for k in original}, original)
        src = read["viscosity_sources"][0]
        self.assertEqual((read["visc_basis"], src["method"], src["source_temps_c"],
                          src["source_values_cst"], src["source_evidence"]),
                         ("mass", "walther_two_point", [40, 100], [460, 21], ["measured", "measured"]))
        self.assertEqual(read, coa.clean_specs([read])[0])

        # Reference the version actually copied. Repeated nesting must not promote
        # a partial viscosity estimate to a fully represented lab reading.
        use = read
        for i in range(3):
            comp = {"source_kind": "BLEND", "source_blend_id": source["id"], "volume_bbl": 1000,
                    "source_forecast_id": source["latest_forecast_id"], "specs": [use]}
            nested = self.req("POST", "/blends", {"name": f"Nested {i}", "components": [comp]})
            saved = self.req("GET", f"/blends/{nested['id']}")
            self.assertEqual(visc(saved["raw_components"][0]["specs"])["viscosity_sources"], use["viscosity_sources"])
            use = visc(saved["predicted_specs"])
            self.assertEqual((use["coverage_volume_pct"], use["evidence"]), (25, "predicted"))
            self.assertEqual(use["viscosity_sources"][0]["evidence"], "predicted")
            source = nested

        for change in ({"value": "25"}, {"unit": "cP"}, {"reported_label": "Viscosity @ 120°C"}):
            updated = self.req("PUT", f"/delivery-units/{unit['id']}",
                               {"specs": [{**read, **change}], "specs_mode": "replace"})
            edited = visc(updated["delivery_units"][0]["specs"])
            self.assertEqual((edited["evidence"], edited["_override"], edited["coverage_volume_pct"]), ("assumed", True, 0))
            self.assertTrue({"visc_basis", "visc_note", "viscosity_sources", "visc_trace_for"}.isdisjoint(edited))

    def test_validate_only_known_fields_and_keep_unknown_coverage(self):
        spec = {"key": "visc50", "value": "251", "unit": "cSt", "evidence": "predicted", "visc_basis": "vol",
                "coverage_volume_pct": None, "coverage_mass_pct": 45, "visc_note": None,
                "viscosity_sources": [{"source": "Input", "source_temps_c": [50], "source_values_cst": [251],
                                       "value_cst": 251, "coverage_volume_pct": 0, "nested_arbitrary_blob": [{}]}]}
        clean = coa.clean_specs([spec])[0]
        self.assertIsNone(clean["coverage_volume_pct"])
        self.assertEqual(clean["coverage_mass_pct"], 45)
        self.assertNotIn("nested_arbitrary_blob", clean["viscosity_sources"][0])
        self.assertEqual(clean, coa.clean_specs([clean])[0])
        reformatted, = coa.clean_specs([{**clean, "value": "251.00", "unit": "CST"}])
        self.assertEqual(reformatted["evidence"], "predicted")
        self.assertEqual(reformatted["viscosity_sources"], clean["viscosity_sources"])
        for bad in (101, -1, True, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                coa.clean_specs([{**spec, "coverage_volume_pct": bad}])
        with self.assertRaises(ValueError):
            coa.clean_specs([{**spec, "viscosity_sources": [{"walther_slope": float("inf")}]}])
        with self.assertRaises(ValueError):
            coa.clean_specs([{**spec, "viscosity_sources": [{"source_temps_c": [40, 100], "source_values_cst": [1]}]}])
