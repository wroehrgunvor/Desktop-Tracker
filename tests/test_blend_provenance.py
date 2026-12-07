"""Forecast/result provenance tests. Every database, source document and setting is disposable."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import db


def spec(key, value, **extra):
    return {"key": key, "value": str(value), "unit": "wt%", **extra}


class BlendProvenanceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = Path(tmp.name)
        self.path = p / "testing.db"
        env = patch.dict(os.environ, {"FOT_HOME": str(p / "home"), "FOT_CLOUD_ROOT": str(p / "cloud"),
                                      "FOT_DB_PATH": str(self.path), "FOT_NO_AUTO_BACKUP": "1", "FOT_TODAY": "2026-12-07"})
        env.start()
        self.addCleanup(env.stop)
        old = db._active_path
        db.set_active_path(self.path)
        self.addCleanup(setattr, db, "_active_path", old)
        from fastapi.testclient import TestClient
        from app.api import app
        client = TestClient(app)
        self.c = client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)

    def req(self, method, url, data=None, expected=200):
        r = self.c.request(method, "/api" + url, json=data)
        self.assertEqual(r.status_code, expected, r.text)
        return r.json()

    def file_coa(self, specs, date="2026-12-07", tank="100-14"):
        with db.session(self.path) as conn, conn:
            i = conn.execute("SELECT COUNT(*)+1 FROM documents").fetchone()[0]
            did = conn.execute("INSERT INTO documents(doc_type,filename,rel_path,sha256) VALUES ('COA',?,?,?)",
                               (f"cert-{i}.pdf", f"cert-{i}.pdf", f"hash-{i}")).lastrowid
            return conn.execute("INSERT INTO coas(document_id,tank_id,sample_date,lab,specs) VALUES (?,?,?,?,?)",
                                (did, tank, date, "Lab", json.dumps(specs))).lastrowid

    def blend(self):
        return self.req("POST", "/blends", {"name": "prospective", "components": [
            {"label": "Resid", "source_kind": "ADHOC", "source_lot": "R16", "feedstock_origin": "Plant 7",
             "input_unit": "MT", "input_qty": 10, "specs": [spec("sulfur", 1.0), spec("tsp", ".06")]},
            {"label": "Cutter", "source_kind": "ADHOC", "input_unit": "BBL", "input_qty": 20,
             "specs": [spec("sulfur", 0.1)]}]})

    def test_forecast_selection_survives_recipe_refresh_coa_edits_and_revisions(self):
        b = self.blend()
        url = f"/blends/{b['id']}"
        f1, = b["forecast_versions"]
        self.assertTrue(f1["model_version"])
        self.assertEqual(f1["recipe"][0]["input_basis"], "mass")
        for field in ("vol_pct", "mass_pct"):
            self.assertAlmostEqual(sum(c[field] for c in f1["recipe"]), 100)
        cid = self.file_coa([spec("sulfur", .77), spec("tsp", .08), spec("tsa", .21)])
        comps = self.req("GET", url)["raw_components"]
        self.assertEqual((comps[0]["source_lot"], comps[0]["feedstock_origin"]), ("R16", "Plant 7"))
        # Older clients omit provenance when serializing the same source.
        del comps[0]["source_lot"], comps[0]["feedstock_origin"]
        comps[0]["input_qty"] = 20
        edited = self.req("PUT", url, {"components": comps})
        self.assertEqual(edited["raw_components"][0]["source_lot"], "R16")
        self.assertEqual(edited["raw_components"][0]["feedstock_origin"], "Plant 7")
        report = {"coa_id": cid, "sample_type": "final_composite", "lot_ref": "L1", "sample_ref": "S1",
                  "certificate_ref": "Lab/11", "actual_basis": "volume",
                  "actual_recipe": [{"label": "Resid", "source_lot": "R16", "pct": 71}, {"label": "Cutter", "pct": 29}]}
        linked = self.req("POST", url + "/backcasts", report)
        first = linked["backcast"]
        self.assertEqual((first["forecast_id"], first["timing"]), (f1["id"], "before_coa_filing"))
        self.assertEqual(first["filename"], "cert-1.pdf")
        self.assertEqual(linked["forecast_versions"][0], f1)
        self.assertEqual(linked["forecast_versions"][-1]["version"], 2)
        partial = next(d for d in first["deltas"] if d["key"] == "tsp")
        self.assertIsNone(partial["delta"])  # no whole-blend error from partial source coverage
        self.assertEqual(partial["evidence"], "baseline")
        self.assertTrue(0 < partial["coverage_mass_pct"] < 100)
        self.assertEqual(len(self.req("POST", url + "/backcasts", report)["backcast_history"]), 1)

        with db.session(self.path) as conn, conn:
            conn.execute("UPDATE coas SET specs=? WHERE id=?", (json.dumps([spec("sulfur", .93)]), cid))
        after = self.req("POST", url + "/refresh-live")
        self.assertEqual(after["backcast"], first)
        revised = self.req("POST", url + "/backcasts", {**report, "revises_id": first["id"], "revision_ref": "B"})
        self.assertEqual(revised["backcast"]["revision"], 2)
        self.assertEqual(revised["identified_lot_count"], 1)
        self.assertFalse(revised["backcast_history"][0]["is_current_revision"])
        self.assertEqual(revised["backcast_history"][0]["measured_specs"], first["measured_specs"])
        self.assertEqual(revised["backcast"]["forecast_id"], f1["id"])
        self.assertEqual(len(self.req("POST", url + "/backcasts", {**report, "revises_id": first["id"],
                                                                  "revision_ref": "B"})["backcast_history"]), 2)
        card = self.req("GET", "/blends")["blends"][0]
        self.assertFalse(card["history_detail"])
        self.assertEqual([r["revision"] for r in card["backcast_history"]], [2])
        self.assertNotIn("recipe", card["forecast_versions"][0])
        unlinked = self.req("PUT", url, {"actual_coa_id": None})
        self.assertIsNone(unlinked["backcast"])
        self.assertEqual(len(unlinked["backcast_history"]), 2)
        dup = self.req("POST", url + "/duplicate", {"target_total_bbl": 1500})
        self.assertEqual(dup["forecast_versions"][0]["version"], 1)
        self.assertEqual(dup["backcast_history"], [])
        self.assertEqual(dup["raw_components"][0]["source_lot"], "R16")

    def test_manual_sample_types_grouping_validation_and_rollback(self):
        url = f"/blends/{self.blend()['id']}/backcasts"
        data = {"sample_type": "hand_blend", "lot_ref": "Lot 4", "replicate_ref": "Set A", "sample_ref": "Draw 1",
                "sample_date": "2026-12-05", "certificate_ref": "C04", "actual_basis": "mass",
                "actual_recipe": [{"label": "Resid", "pct": 60}, {"label": "Cutter", "pct": 40}],
                "measured_specs": [spec("tsp", "<0.02", method="ISO 10307-2"), spec("tse", .1)]}
        first = self.req("POST", url, data)
        self.assertEqual(first["status"], "potential")
        self.assertEqual(first["backcast"]["timing"], "before_link_only")
        self.assertIsNone(next(d["delta"] for d in first["backcast"]["deltas"] if d["key"] == "tsp"))
        retry = self.req("POST", url, data)
        self.assertEqual(len(retry["backcast_history"]), 1)
        rep = self.req("POST", url, {**data, "sample_ref": "Draw 2", "sample_type": "level_sample"})
        self.assertEqual(len(rep["backcast_history"]), 2)
        self.assertEqual(rep["identified_lot_count"], 1)
        self.req("POST", url, {**data, "actual_recipe": [{"label": "Resid", "pct": 30}]}, 422)
        self.req("POST", url, {**data, "revises_id": 917}, 422)
        self.req("POST", url, {**data, "coa_id": 917}, 422)
        self.req("POST", url, {**data, "measured_specs": [spec("tsp", ".2", evidence="baseline")]}, 422)
        self.assertEqual(len(self.req("GET", url.removesuffix("/backcasts"))["backcast_history"]), 2)

    def test_parse_save_and_reuse_all_distinct_keys(self):
        text = "TSP 0.01, TSA 0.02, TSE 0.03, Sed 0.04, n_paraffins 4, Aromatics 22, Resins 2, C5 5, C7 3"
        specs = self.req("POST", "/charybdis/calc/parse-text", {"text": text})["specs"]
        vals = {s["key"]: float(s["value"]) for s in specs}
        self.assertEqual(vals, {"tsp": .01, "tsa": .02, "tse": .03, "sediment": .04, "n_paraffins": 4,
                                "aromatics": 22, "resins": 2, "asphaltenes_c5": 5, "asphaltenes_c7": 3})
        unusual = self.req("POST", "/charybdis/calc/parse-text", {"text": "Resins 3 vol%"})["specs"]
        self.assertEqual(unusual[0]["unit"], "vol%")
        b = self.req("POST", "/blends", {"name": "all keys", "components": [{"source_kind": "ADHOC",
                     "volume_bbl": 4, "specs": specs + [spec("x_old", 1, label="Old custom", future={"v": 2})]},
                     {"source_kind": "ADHOC", "volume_bbl": 4}]})
        saved = self.req("GET", f"/blends/{b['id']}")
        old = next(s for s in saved["raw_components"][0]["specs"] if s["key"] == "x_old")
        self.assertEqual(old["future"], {"v": 2})
        self.assertTrue(vals.keys() <= {s["key"] for s in saved["raw_components"][0]["specs"]})
        nested = self.req("POST", "/blends", {"name": "reuse", "components": [
            {"source_kind": "BLEND", "source_blend_id": b["id"], "volume_bbl": 500}]})
        c = nested["raw_components"][0]
        self.assertEqual((c["source_evidence"], c["source_forecast_id"]), ("predicted", saved["latest_forecast_id"]))
        for entries in (c["specs"], nested["predicted_specs"]):
            tsp = next(s for s in entries if s["key"] == "tsp")
            self.assertEqual((tsp["evidence"], tsp["coverage_mass_pct"]), ("baseline", 50))

    def test_multi_sample_certificate_and_its_reissue_remain_one_lot(self):
        url = f"/blends/{self.blend()['id']}/backcasts"
        cid = self.file_coa([spec("tsp", .08, sample_id="top"), spec("tsp", .14, sample_id="bottom")])
        link = {"coa_id": cid, "lot_ref": "res-01", "replicate_ref": "strata", "sample_type": "level_sample"}
        first = self.req("POST", url, {**link, "sample_ref": "top"})["backcast"]
        second = self.req("POST", url, {**link, "sample_ref": "bottom"})["backcast"]
        self.assertNotEqual(first["series_key"], second["series_key"])
        self.assertEqual(next(d["actual_raw"] for d in first["deltas"] if d["key"] == "tsp"), "0.08")
        self.assertEqual(next(d["actual_raw"] for d in second["deltas"] if d["key"] == "tsp"), "0.14")
        new_cid = self.file_coa([spec("tsp", .09, sample_id="top")])
        out = self.req("POST", url, {**link, "coa_id": new_cid, "sample_ref": "TOP", "revision_ref": "Rev 2"})
        self.assertEqual(out["backcast"]["series_key"], first["series_key"])
        self.assertEqual(out["backcast"]["forecast_id"], first["forecast_id"])
        self.assertEqual(sum(r["is_current_revision"] for r in out["backcast_history"]), 2)
        self.assertEqual(out["identified_lot_count"], 1)
        self.req("POST", url, {**link, "revises_id": first["id"], "sample_ref": "top"}, 409)

    def test_sample_without_single_matching_method_has_no_residual(self):
        url = f"/blends/{self.blend()['id']}/backcasts"
        cid = self.file_coa([spec("tsp", .01, method="A"), spec("tsp", .03, method="B")])
        r = self.req("POST", url, {"coa_id": cid})["backcast"]
        self.assertEqual(len(r["measured_specs"]), 2)
        d = next(row for row in r["deltas"] if row["key"] == "tsp")
        self.assertIsNone(d["actual"])
        self.assertIsNone(d["delta"])
        self.assertIn("unique", d["comparison_note"])

    def test_simultaneous_result_and_preexisting_certificate_are_retrospective(self):
        cid = self.file_coa([spec("tsp", .2)])
        with db.session(self.path) as conn, conn:
            doc = conn.execute("INSERT INTO documents(doc_type,filename,rel_path,sha256) VALUES ('COA','early.pdf','early.pdf','early')").lastrowid
        b = self.blend()
        bc = self.req("PUT", f"/blends/{b['id']}", {"actual_coa_id": cid})
        self.assertEqual(bc["backcast"]["timing"], "coa_already_filed")
        together = self.req("POST", "/blends", {"name": "same request", "actual_coa_id": cid,
                                               "components": [{"volume_bbl": 200, "specs": [spec("tsp", .3)]}]})
        self.assertEqual(together["backcast"]["timing"], "with_result")
        # A PDF already in the vault is not a prospective trial just because its COA row was filed later.
        with db.session(self.path) as conn, conn:
            late = conn.execute("INSERT INTO coas(document_id,sample_date,specs) VALUES (?,'2026-12-01',?)",
                                (doc, json.dumps([spec("tsp", .9)]))).lastrowid
        self.assertEqual(self.req("POST", f"/blends/{b['id']}/backcasts", {"coa_id": late})["backcast"]["timing"],
                         "coa_already_filed")

    def test_source_certificate_snapshot_survives_new_tank_lot(self):
        old = self.file_coa([spec("sulfur", 1)], date="2026-12-05")
        b = self.req("POST", "/blends", {"name": "refreshed source", "components": [
            {"source_kind": "TANK", "tank_id": "100-14", "coa_id": old, "volume_bbl": 200, "specs": [spec("sulfur", 1)]}]})
        snap = b["forecast_versions"][0]
        self.assertEqual(snap["recipe"][0]["source_certificate"]["sha256"], "hash-1")
        new = self.file_coa([spec("sulfur", .7)])
        out = self.req("POST", f"/blends/{b['id']}/refresh-live")
        self.assertEqual(out["forecast_versions"][0], snap)
        self.assertEqual(out["forecast_versions"][-1]["recipe"][0]["coa_id"], new)

    def test_upgrade_v19_twice_keeps_historical_values_without_inventing_timing(self):
        legacy = [spec("sediment", ".71234", label="TSP / Sediment"), spec("x_old", "trace", label="Legacy", extra="kept")]
        with db.session(self.path) as conn, conn:
            conn.execute("DROP TABLE blend_reports")
            conn.execute("DROP TABLE blend_forecasts")
            conn.execute("ALTER TABLE blends DROP COLUMN active_report_id")
            for col in db.COMPONENT_PROVENANCE:
                conn.execute(f"ALTER TABLE blend_components DROP COLUMN {col}")
            conn.execute("UPDATE meta SET value='19' WHERE key='schema_version'")
            conn.execute("INSERT INTO blends(id,name,predicted_specs,actual_coa_id) VALUES (10,'legacy',?,777)",
                         (json.dumps(legacy),))
            conn.execute("INSERT INTO blend_components(blend_id,label,specs_snapshot) VALUES (10,'old lot',?)",
                         (json.dumps(legacy),))
            conn.commit()
            db.init_db(conn, safety_copy=False)
            db.init_db(conn, safety_copy=False)
            self.assertEqual(db.pending_upgrades(conn), [])
            self.assertFalse(list(conn.execute("PRAGMA foreign_key_check")))
        b = self.req("GET", "/blends/10")
        f, = b["forecast_versions"]
        self.assertEqual(f["predicted_specs"], legacy)
        self.assertEqual(f["recipe"][0]["specs"], legacy)
        self.assertIsNone(f["model_version"])
        self.assertEqual(b["backcast"]["timing"], "historical_unknown")
        self.assertTrue(b["backcast"]["source_missing"])
        self.assertEqual(self.req("PUT", "/blends/10", {"name": "renamed"})["forecast_versions"], [f])
