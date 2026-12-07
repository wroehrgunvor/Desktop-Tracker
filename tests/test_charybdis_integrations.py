"""HTTP integration checks for revised certificates, the picker and solver evidence."""
import unittest
from unittest.mock import patch

from app import blending, db
from tests import test_blend_provenance as history


def assay(key, value, sample="R-1", rev="1", **kw):
    return {"key": key, "value": str(value), "sample_id": sample, "coa_revision": rev, **kw}


class CharybdisIntegrationsTest(unittest.TestCase):
    # Share the disposable FOT_HOME/cloud/database fixture, not the other test cases.
    setUp = history.BlendProvenanceTest.setUp
    req = history.BlendProvenanceTest.req

    def doc(self, name):
        with db.session(self.path) as conn, conn:
            return conn.execute("INSERT INTO documents(doc_type,filename,rel_path,sha256) VALUES ('COA',?,?,?)",
                                (name, name, name)).lastrowid

    def test_tank_revision_retains_only_matching_lab_sample_and_sources(self):
        w = {"tank_id": "100-14", "sample_date": "2026-12-01", "lab": "AMSPEC"}
        d1, d2, d3 = [self.doc(f"report-{i}.pdf") for i in range(3)]
        self.req("POST", "/coas", {**w, "document_id": d1, "specs": [
            assay("tsp", "Pending"), assay("tsa", ".05", user_override=True), assay("tse", ".03"),
            assay("resins", 7, sample="R-2")]})
        self.req("POST", "/coas", {**w, "document_id": self.doc("wrong-lab.pdf"), "lab": "OTHER",
                                   "specs": [assay("aromatics", 19)]})
        payload = {**w, "document_id": d2, "specs": [assay("tsp", ".07", rev="2"), assay("tsa", ".02", rev="2")]}
        new = self.req("POST", "/coas", payload)
        by = {s["key"]: s for s in new["specs"]}
        self.assertEqual(set(by), {"tsp", "tsa", "tse"})
        self.assertEqual([(by[k]["value"], by[k]["source_document_id"]) for k in ("tsp", "tsa", "tse")],
                         [(".07", d2), (".05", d1), (".03", d1)])
        self.assertEqual(self.req("POST", "/coas", payload)["specs"], new["specs"])
        later = self.req("POST", "/coas", {**w, "document_id": d3, "specs": [assay("tsp", ".09", rev="3")]})
        self.assertEqual({s["key"]: s["value"] for s in later["specs"]}, {"tsp": ".09", "tsa": ".05", "tse": ".03"})
        replace = self.req("POST", "/coas", {**payload, "specs_mode": "replace", "specs": [assay("tsa", ".04", rev="2")]})
        self.assertEqual([(s["key"], s["value"]) for s in replace["specs"]], [("tsa", ".04")])
        older = self.req("POST", "/coas", {**w, "document_id": self.doc("early.pdf"), "specs": [assay("tsp", ".06", rev="0")]})
        self.assertEqual([s["key"] for s in older["specs"]], ["tsp"])

    def test_split_barge_revision_matches_each_hull_and_respects_manual_replace(self):
        mv = self.req("POST", "/movements", {"move_date": "2026-12-05", "movement_type": "BARGE", "location": "BOSTCO"})
        url = f"/movements/{mv['id']}/units"
        kw = {"unit_type": "BARGE", "sample_date": "2026-12-02", "lab": "AMSPEC"}
        d1, d2 = self.doc("old.txt"), self.doc("updated.txt")
        for hull, readings in (("Hull A", [assay("tsp", "Pending"), assay("tse", ".09", user_override=True)]),
                               ("Hull B", [assay("tsp", ".12", sample="OTHER"), assay("resins", 19, sample="OTHER")])):
            self.req("POST", url, {**kw, "document_id": d1, "name": hull, "specs": readings})
        data = {**kw, "document_id": d2, "names": ["Hull A", "Hull B"],
                "specs": [assay("tsp", ".08", rev="2"), assay("tse", ".07", rev="2")]}
        units = self.req("POST", url, data)["delivery_units"]
        rows = {u["name"]: {s["key"]: s for s in u["specs"]} for u in units}
        self.assertEqual(len(units), 2)
        self.assertEqual(rows["Hull A"]["tse"]["value"], ".09")
        self.assertEqual(rows["Hull A"]["tse"]["source_document_id"], d1)
        self.assertEqual(rows["Hull B"]["tse"]["value"], ".07")
        self.assertNotIn("resins", rows["Hull B"])
        retried = self.req("POST", url, data)["delivery_units"]
        self.assertEqual([u["specs"] for u in units], [u["specs"] for u in retried])
        replaced = self.req("POST", url, {**data, "specs_mode": "replace", "specs": [assay("tsp", ".10", rev="2")]})
        self.assertTrue(all([s["key"] for s in u["specs"]] == ["tsp"] for u in replaced["delivery_units"]))

    def test_composite_picker_shows_the_viscosity_it_actually_supplies(self):
        mv = self.req("POST", "/movements", {"move_date": "2026-12-05", "movement_type": "BARGE", "location": "BOSTCO"})
        self.req("POST", f"/movements/{mv['id']}/deals", {"side": "BUY", "grade": "HSFO", "counterparty": "CP"})
        for i, viscosity in enumerate((10, 100)):
            self.req("POST", f"/movements/{mv['id']}/units", {"name": f"B{i}", "unit_type": "BARGE", "volume_bbl": 1000,
                     "specs": [{"key": "visc50", "value": str(viscosity), "unit": "cSt"}]})
        comp, = self.req("GET", "/charybdis/context")["counterparty_composites"]
        expected = float(next(s for s in comp["specs"] if s["key"] == "visc50")["value"])
        self.assertEqual(comp["visc50"], expected)
        self.assertNotAlmostEqual(expected, 55)
        self.assertEqual(comp["visc_basis"], "vol")

    def test_edited_copied_value_loses_coverage_unchanged_typed_baseline_survives(self):
        source = self.req("POST", "/blends", {"name": "source", "components": [
            {"volume_bbl": 500, "source_kind": "ADHOC", "specs": [assay("tsp", ".06"), assay("tsa", ".08")]}]})
        specs = source["predicted_specs"]
        for s in specs:
            if s["key"] == "tsp":
                s["value"] = ".22"  # even an older client's raw numeric edit has no inherited lab coverage
        c = {"volume_bbl": 100, "source_kind": "BLEND", "source_blend_id": source["id"], "specs": specs,
             "source_forecast_id": source["latest_forecast_id"]}
        view = self.req("POST", "/charybdis/calc/evaluate", {"components": [c]})
        saved = self.req("POST", "/blends", {"name": "copied", "components": [c]})
        self.assertNotIn("tsp", view["sediment_evidence"])
        for comp in (view["components"][0], saved["raw_components"][0], saved["forecast_versions"][0]["recipe"][0]):
            by = {s["key"]: s for s in comp["specs"]}
            self.assertEqual((by["tsp"]["evidence"], by["tsp"]["coverage_mass_pct"], by["tsp"]["_override"]),
                             ("assumed", 0, True))
            self.assertEqual((by["tsa"]["evidence"], by["tsa"]["coverage_mass_pct"]), ("baseline", 100))

    def test_solver_never_proposes_a_sediment_giveaway_or_relaxed_sister(self):
        payload = {"objective": "min_cost", "blend_mode": "what_if", "target_total_bbl": 2000, "spec_profile": "CUSTOM",
                   "custom_limits": {"tsa": {"max": .10}, "sulfur": {"max": .5}},
                   "components": [{"source_kind": "ADHOC", "label": str(i), "volume_bbl": 1000, "max_bbl": 3000,
                                   "cost_per_bbl": 50 + i, "specs": [assay("tsa", ".04"), assay("sulfur", v)]}
                                  for i, v in enumerate((.1, .8))]}
        run = blending.optimize_blend
        def guarded(comps, **kw):
            res = run(comps, **kw)
            if kw["objective"] == "min_change":
                # The overall status alone is not a solver-feasibility certificate.
                res["solver_status"], res["status"] = "relaxed", "unverified"
            return res
        with patch.object(blending, "optimize_blend", side_effect=guarded) as calls:
            result = self.req("POST", "/charybdis/calc/optimize", payload)
        self.assertTrue(any(c.kwargs["objective"] == "min_giveaway" for c in calls.call_args_list))
        self.assertFalse(any(c.kwargs.get("giveaway_spec") == "tsa" for c in calls.call_args_list))
        self.assertNotIn("min_change", [a["objective"] for a in result["alternatives"]])
        self.assertEqual((result["status"], result["solver_status"]), ("unverified", "optimal"))
        self.assertEqual(result["sediment_evidence"]["tsa"]["evidence"], "baseline")
        self.req("POST", "/charybdis/calc/optimize", {**payload, "objective": "min_giveaway", "giveaway_spec": "tsa"}, 422)
