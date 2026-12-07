"""HTTP regressions for unversioned nested evidence and assumed lab readings (temp DB only)."""
import json
import unittest

from app import db
from tests import test_blend_provenance as history


class SavedEvidenceRoundtripTest(unittest.TestCase):
    setUp = history.BlendProvenanceTest.setUp
    req = history.BlendProvenanceTest.req
    file_coa = history.BlendProvenanceTest.file_coa

    def source(self):
        return self.req("POST", "/blends", {"name": "measured source", "components": [
            {"source_kind": "ADHOC", "volume_bbl": 100, "specs": [
                history.spec("tsp", ".06"), history.spec("tsa", ".09"), history.spec("sulfur", "0.5")]}]})

    def test_assumptions_never_file_as_results_or_contribute_to_mixed_report(self):
        url = f"/blends/{self.source()['id']}"
        payload = {"sample_ref": "S-1", "lot_ref": "lot", "sample_type": "final_composite"}
        assumed = [history.spec("tsp", ".08", evidence="assumption"), history.spec("sulfur", "0.6", evidence="assumed"),
                   history.spec("resins", "12", _override=True)]
        for reading in assumed:
            with self.subTest(reading=reading):
                self.req("POST", url + "/backcasts", {**payload, "measured_specs": [reading]}, 422)
                self.req("POST", url + "/backcasts", {**payload, "coa_id": self.file_coa([reading])}, 422)
        multi = [{**assumed[0], "sample_id": "S-1"}, history.spec("tsa", ".10", sample_id="S-2")]
        self.req("POST", url + "/backcasts", {**payload, "coa_id": self.file_coa(multi)}, 422)
        before = self.req("GET", url)
        self.assertEqual((before["backcast_history"], before["identified_lot_count"], before["status"]), ([], 0, "potential"))
        mixed = assumed + [history.spec("tsa", ".11", user_override=True)]
        self.req("POST", url + "/backcasts", {**payload, "measured_specs": mixed})
        report = self.req("GET", url)["backcast"]
        rows = {r["key"]: r for r in report["deltas"]}
        for s in assumed:
            row = rows[s["key"]]
            self.assertEqual((row["actual"], row["actual_raw"], row["delta"]), (None, None, None))
        self.assertEqual((rows["tsa"]["actual"], rows["tsa"]["delta"], report["comparable_property_count"]), (.11, .02, 1))

    def test_partial_amendment_retains_prior_test_without_rewriting_certificate(self):
        url = f"/blends/{self.source()['id']}/backcasts"
        sample = {"sample_ref": "S-6", "lot_ref": "L", "sample_type": "hand_blend"}
        first = self.req("POST", url, {**sample, "measured_specs": [history.spec("tsp", "Pending"),
                                                                    history.spec("tsa", ".11")]})["backcast"]
        amend = {**sample, "revises_id": first["id"], "measured_specs": [history.spec("tsp", ".12")]}
        second = self.req("POST", url, amend)["backcast"]
        self.assertEqual([s["key"] for s in second["measured_specs"]], ["tsp"])
        rescued, = second["carried_sediment"]
        self.assertEqual((rescued["key"], rescued["value"], rescued["from_report_revision"]), ("tsa", ".11", 1))
        delta = {s["key"]: s for s in second["deltas"]}
        self.assertEqual((delta["tsp"]["actual"], delta["tsa"]["actual"]), (.12, .11))
        self.assertEqual(self.req("POST", url, amend)["backcast"]["id"], second["id"])
        other = self.req("POST", url, {**sample, "sample_ref": "S-other", "measured_specs": amend["measured_specs"]})
        self.assertNotIn("carried_sediment", other["backcast"])

    def test_unversioned_snapshot_keeps_its_own_coverage_until_explicit_refresh(self):
        source = self.source()
        pick = {"source_kind": "BLEND", "source_blend_id": source["id"], "volume_bbl": 100}
        # A newly selected source with no snapshot loads and identifies the actual forecast.
        blend = self.req("POST", "/blends", {"name": "nested", "components": [pick]})
        self.assertEqual(blend["raw_components"][0]["source_forecast_id"], source["latest_forecast_id"])
        url = f"/blends/{blend['id']}"
        original = blend["raw_components"][0]["specs"]
        # Simulate genuinely historical rows, including a coincidentally exact match to today's forecast.
        for coverage in (None, 35, 100):
            with self.subTest(coverage=coverage):
                historical = [dict(s) for s in original]
                tsp = next(s for s in historical if s["key"] == "tsp")
                if coverage is None:
                    del tsp["coverage_mass_pct"], tsp["evidence"]
                else:
                    tsp["coverage_mass_pct"] = coverage
                with db.session(self.path) as conn, conn:
                    conn.execute("UPDATE blend_components SET source_forecast_id=NULL, specs_snapshot=? WHERE blend_id=?",
                                 (json.dumps(historical), blend["id"]))
                raw, = self.req("GET", url)["raw_components"]
                self.assertIsNone(raw["source_forecast_id"])
                def check(comp):
                    self.assertEqual(next(s for s in comp["specs"] if s["key"] == "tsp")["coverage_mass_pct"], coverage or 0)
                    self.assertIsNone(comp.get("source_forecast_id"))
                for incoming in (raw, {k: v for k, v in raw.items() if k != "source_forecast_id"}):
                    check(self.req("POST", "/charybdis/calc/evaluate", {"components": [incoming]})["components"][0])
                    self.req("PUT", url, {"components": [incoming]})
                    saved = self.req("GET", url)
                    check(saved["raw_components"][0])
                    check(saved["forecast_versions"][-1]["recipe"][0])
        refreshed = self.req("POST", url + "/refresh-live")["raw_components"][0]
        self.assertEqual(refreshed["source_forecast_id"], source["latest_forecast_id"])
        self.assertEqual(next(s["coverage_mass_pct"] for s in refreshed["specs"] if s["key"] == "tsp"), 100)
        # A previously opened snapshot must not inherit the refresh, even if its component ID is reused.
        for explicit_null in (True, False):
            current = self.req("POST", url + "/refresh-live")["raw_components"][0]
            replay = {**current, "specs": [{**s, "coverage_mass_pct": 35} if s["key"] == "tsp" else s
                                           for s in current["specs"]]}
            if explicit_null:
                replay["source_forecast_id"] = None
            else:
                del replay["source_forecast_id"]
            for c in (self.req("POST", "/charybdis/calc/evaluate", {"components": [replay]})["components"][0],
                      self.req("PUT", url, {"components": [replay]})["raw_components"][0]):
                self.assertIsNone(c.get("source_forecast_id"))
                self.assertEqual(next(s["coverage_mass_pct"] for s in c["specs"] if s["key"] == "tsp"), 35)

    def test_imported_unversioned_copy_and_explicit_version_are_distinct(self):
        source = self.source()
        pick = {"source_kind": "BLEND", "source_blend_id": source["id"], "volume_bbl": 100}
        historical = [{**s, "coverage_mass_pct": 20} if s["key"] == "tsp" else s for s in source["predicted_specs"]]
        # A detached recipe supplies its own snapshot but has no parent component or forecast ID.
        blend = self.req("POST", "/blends", {"name": "imported", "components": [{**pick, "specs": historical}]})
        c, = self.req("GET", f"/blends/{blend['id']}")["raw_components"]
        self.assertIsNone(c["source_forecast_id"])
        self.assertEqual(next(s["coverage_mass_pct"] for s in c["specs"] if s["key"] == "tsp"), 20)
        newer = self.req("PUT", f"/blends/{source['id']}", {"components": [
            {"source_kind": "ADHOC", "volume_bbl": 100, "specs": [history.spec("tsp", ".3")]}]})
        older_id = source["latest_forecast_id"]
        self.assertNotEqual(older_id, newer["latest_forecast_id"])
        linked = self.req("POST", "/blends", {"name": "distinct versions", "components": [
            {**pick, "source_forecast_id": older_id}, pick]})
        versions = [(c["source_forecast_id"], float(next(s["value"] for s in c["specs"] if s["key"] == "tsp")))
                    for c in linked["raw_components"]]
        self.assertEqual(versions, [(older_id, .06), (newer["latest_forecast_id"], .3)])

    def test_both_assumption_spellings_survive_nested_roundtrip_without_mass(self):
        source = self.source()
        specs = source["predicted_specs"]
        for s in specs:
            if s["key"] in ("tsp", "tsa"):
                s["evidence"] = {"tsp": "assumption", "tsa": "assumed"}[s["key"]]
        pick = {"source_kind": "BLEND", "source_blend_id": source["id"], "source_forecast_id": source["latest_forecast_id"],
                "volume_bbl": 100, "specs": specs}
        blend = self.req("POST", "/blends", {"name": "desk assumptions", "components": [pick]})
        url = f"/blends/{blend['id']}"
        self.req("PUT", url, {"components": [{k: v for k, v in pick.items() if k != "specs"}]})
        saved = self.req("GET", url)
        for comp in (saved["raw_components"][0], saved["forecast_versions"][0]["recipe"][0]):
            for s in (s for s in comp["specs"] if s["key"] in ("tsp", "tsa")):
                self.assertIn(s["evidence"], ("assumption", "assumed"))
                self.assertEqual(s["coverage_mass_pct"], 0)
        self.assertFalse({"tsp", "tsa"} & {s["key"] for s in saved["predicted_specs"]})
