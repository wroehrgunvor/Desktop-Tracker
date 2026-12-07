"""In-memory parser, cleaning and same-sample revision tests; no DB or operational inputs."""
import unittest

from app import coa


def parse(text):
    rows = coa.read_specs(text)
    assert coa.clean_specs(rows) == rows
    return rows


class ReadingTest(unittest.TestCase):
    def test_explicit_ageing_procedure_can_resolve_an_unnamed_assay(self):
        readings = parse("Total sediment ISO 10307-2 Procedure A 0.13 wt%\n"
                         "Total sediment ISO 10307-2 Procedure B 0.08 wt%\n"
                         "Sediment ASTM D4870 0.03 wt%")
        self.assertEqual({s["key"]: s["value"] for s in readings}, {"tsp": "0.13", "tsa": "0.08", "sediment": "0.03"})
        self.assertEqual(parse("Total sediment\nThermal ageing\n0.12 wt%")[0]["key"], "tsp")

    def test_stratified_assays_are_not_a_measured_composite(self):
        from app import platts_specs
        rows = parse("Test Method Upper Middle Lower\nTSP ISO 10307-2 0.03 0.09 0.15 wt%")
        self.assertEqual([(r["sample_id"], r["value"]) for r in rows],
                         [("upper", "0.03"), ("middle", "0.09"), ("lower", "0.15")])
        self.assertEqual(platts_specs.evaluate_specs(rows, "USGC_MF_05")["by_key"]["tsp"]["status"], "unverified")
        actual = parse("Test Method Upper Middle Lower Composite\nTSP ISO 10307-2 0.03 0.09 0.15 0.12 wt%")
        self.assertEqual([s["value"] for s in actual], ["0.12"])
        mixed = parse("Test Method Upper Middle Lower\nTSP 0.04 Pending ND (<0.03) wt%")
        self.assertEqual([r["value"] for r in mixed], ["0.04", "Pending", "ND (<0.03)"])
        upper = parse("Sample Sample ID, Type & Description\nF-12 200-7 Upper Conditioning\nTSP 0.04 wt%")
        self.assertEqual(upper[0]["evidence"], "level_sample")
        self.assertEqual(platts_specs.evaluate_specs(upper, "USGC_MF_05")["by_key"]["tsp"]["status"], "unverified")

    def test_revision_and_other_test_share_method(self):
        prefix = "Version: 5 / 05 Dec 2026\nSample Sample ID, Type & Description\nL-1206-7 HB #2\n"
        initial = parse(prefix + "ASTM D4870 Potential Total Sediment Pending %m/m\n"
                        "ASTM D4870 Accelerated Total Sediment 0.11 %m/m")
        self.assertEqual([(r["key"], r["reported_label"], r["status"], r["sample_id"], r["coa_revision"])
                          for r in initial], [
            ("tsp", "Potential Total Sediment", "pending", "L-1206-7", "5"),
            ("tsa", "Accelerated Total Sediment", "reported", "L-1206-7", "5")])
        revised = parse("Sample ID: L-1206-7\nRevision 6\nASTM D4870 Potential Total Sediment 0.08 %m/m")
        merged = coa.merge_revised_specs(initial, revised)
        self.assertEqual([(r["key"], r["method"], r["value"], r["coa_revision"]) for r in merged],
                         [("tsp", "ASTM D4870", "0.08", "6"), ("tsa", "ASTM D4870", "0.11", "5")])
        self.assertEqual(coa.merge_revised_specs(merged, initial), merged)
        self.assertEqual(coa.merge_revised_specs(merged, revised), merged)
        merged[0].update(value="0.07", user_override=True)
        self.assertEqual(coa.merge_revised_specs(merged, revised), merged)
        for field in ("method", "procedure", "sample_id", "replicate_id"):
            self.assertEqual(len(coa.merge_revised_specs(initial, [{**revised[0], field: "another"}])), 3)

    def test_result_states_do_not_fall_back_to_specification_or_status_zero(self):
        rows = parse("Sample ID:XX-10\n"
                     "Potential Total Sediment\nASTM D4870\nProcedure A\nPending\nwt%\n"
                     "TSA ISO 10307-2 Procedure B 0.10 max N.D. (<0.01) wt% 0\n"
                     "TSE IP 375 0 wt%\n"
                     "Sediment ASTM D4870 ≤0.10 wt%")
        self.assertEqual({r["key"]: (r["value"], r["status"], r.get("qualifier")) for r in rows}, {
            "tsp": ("Pending", "pending", None), "tsa": ("N.D. (<0.01)", "nondetect", None),
            "tse": ("0", "reported", None), "sediment": ("≤0.10", "reported", "≤")})
        self.assertEqual([r.get("procedure") for r in rows[:2]], ["Procedure A", "Procedure B"])
        self.assertTrue(all(r["sample_id"] == "XX-10" for r in rows))
        states = coa.clean_specs([{"key": "tsa", "status": "pending"}, {"key": "tsp", "status": "nondetect"}])
        self.assertEqual({r["key"]: r["value"] for r in states}, {"tsa": "Pending", "tsp": "ND"})
        self.assertEqual(coa.clean_specs([{"key": "tse", "value": 0}])[0]["value"], "0")
        with self.assertRaises(ValueError):
            coa.clean_specs([{"key": "tsa", "status": "pending", "value": "0.00"}])
        self.assertEqual(coa.clean_specs([{"key": "tsp", "qualifier": "<=", "value": "0.10"}])[0]["value"], "<=0.10")

    def test_chemistry_is_not_inferred_from_routine_properties(self):
        rows = parse("Sample ID: X9\nn-Paraffins 62.3 wt%\nAromatics 11 wt%\nResins 4.1 wt%\n"
                     "n-Pentane insolubles 3.1 wt%\nn-Heptane insolubles 2.4 wt%\nAsphaltenes 2.8 wt%")
        self.assertEqual({r["key"]: r["value"] for r in rows}, {
            "n_paraffins": "62.3", "aromatics": "11", "resins": "4.1", "asphaltenes_c5": "3.1",
            "asphaltenes_c7": "2.4", "asphaltenes": "2.8"})
        self.assertEqual(parse("Asphaltenes\nASTM D6560\n2.2\nwt%")[0]["key"], "asphaltenes_c7")
        self.assertEqual(parse("Normal paraffins 45 area%")[0]["unit"], "area%")
        # Total Saturates is its own SARA fraction and must never be conflated with n_paraffins.
        self.assertEqual([s["key"] for s in parse("Pour point 3 °C\nTotal Saturates 60 wt%")], ["pour", "saturates"])
        for r in rows:
            manual = coa.clean_specs([{"label": r["reported_label"], "value": r["value"]}])[0]
            self.assertEqual(manual["key"], r["key"])

    def test_legacy_and_baseline_metadata_survive(self):
        for label in ("Sediment", "Total Sediment", "TSP / Sediment"):
            row = coa.clean_specs([{"key": "sediment", "label": label, "value": "0.10", "method": "ASTM D4870"}])[0]
            self.assertEqual(row["key"], "sediment")
        resolved = coa.clean_specs([{"key": "sediment", "label": "Sediment", "reported_label": "Potential Total Sediment",
                                     "value": "<0.10", "method": "ASTM D4870"}])[0]
        self.assertEqual((resolved["key"], resolved["qualifier"]), ("tsp", "<"))
        for percentage in (0, 60.25, 100):
            row = {**resolved, "evidence": "baseline", "coverage_mass_pct": percentage, "user_override": True,
                   "coa_revision": "R7", "sample_id": "lot-124", "source_document_id": 25}
            self.assertEqual(coa.clean_specs([row]), [row])
        for invalid in (-1, 101, float("nan"), True, "unknown"):
            with self.assertRaisesRegex(ValueError, "Mass coverage"):
                coa.clean_specs([{**resolved, "coverage_mass_pct": invalid}])

    def test_multiple_readings_of_same_test_remain_distinct(self):
        rows = parse("Sample ID: ABC-1\nTSP ASTM D4870 0.09\nTSP ISO 10307-2 0.11\n"
                     "Sample ID: ABC-2\nTSP ASTM D4870 0.14")
        self.assertEqual([(r["sample_id"], r["method"], r["value"]) for r in rows],
                         [("ABC-1", "ASTM D4870", "0.09"), ("ABC-1", "ISO 10307-2", "0.11"),
                          ("ABC-2", "ASTM D4870", "0.14")])

    def test_explicit_alias_and_model_metadata(self):
        row = parse("IP 390 Total Sediment after ageing (TSP) pending")[0]
        self.assertEqual((row["key"], row["reported_label"]), ("tsp", "Total Sediment after ageing (TSP)"))
        row = coa.clean_specs([{"key": "tsa", "value": "≤0.14", "evidence": "baseline",
                                "coverage_mass_pct": 45, "_override": True, "bound_kind": "upper"}])[0]
        self.assertEqual((row["_override"], row["bound_kind"], row["qualifier"]), (True, "upper", "≤"))
        self.assertNotIn("reported_label", row)  # a model label isn't the wording of a COA
        self.assertEqual(coa.clean_specs([row]), [row])
        old = parse("Form Revision: 8\nReport Version: R3\nASTM D4870 TSP 0.10")[0]
        self.assertEqual(old["coa_revision"], "R3")
        newer = {**old, "coa_revision": "R10", "value": "0.12"}
        self.assertEqual(coa.merge_revised_specs([newer], [old]), [newer])


if __name__ == "__main__":
    unittest.main()
