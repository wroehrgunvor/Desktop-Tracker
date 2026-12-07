"""Studio display units are not measured quantities. All DBs here are disposable."""
import sqlite3
import unittest

from app import db
from tests import test_blend_provenance as history


class StudioQuantityTest(unittest.TestCase):
    setUp = history.BlendProvenanceTest.setUp
    req = history.BlendProvenanceTest.req

    def test_presentation_only_save_preserves_source_facts_and_rail_conversion(self):
        rows = [
            {"source_kind": "RAIL", "source_lot": "R1", "input_unit": "CARS", "input_qty": 3, "bbl_per_unit": 613},
            {"source_kind": "ADHOC", "source_lot": "A1", "input_unit": "MT", "input_qty": 432.123456789,
             "specs": [{"key": "api", "value": "18.452", "unit": "°API"}]},
            {"source_kind": "ADHOC", "input_unit": "PCT", "input_qty": 32.25006789},
        ]
        b = self.req("POST", "/blends", {"name": "mixed", "components": rows, "target_total_bbl": 45000})
        url = f"/blends/{b['id']}"
        baseline = b["forecast_versions"]
        for unit in ["KB", "MT", "BBL", "PCT"]:
            self.req("PUT", url, {"quantity_entry_unit": unit, "components": b["raw_components"]})
            saved = self.req("GET", url)
            self.assertEqual(saved["quantity_entry_unit"], unit)
            self.assertEqual(saved["forecast_versions"], baseline)
            self.assertEqual(saved["total_bbl"], b["total_bbl"])
            for orig, raw in zip(rows, saved["raw_components"]):
                for key in ("input_unit", "input_qty", "bbl_per_unit", "source_lot"):
                    self.assertEqual(orig.get(key), raw.get(key))
            self.assertEqual(saved["components"][0]["volume_bbl"], 1839)
        self.req("PUT", url, {"quantity_entry_unit": "CARS"}, expected=422)
        self.assertEqual(self.req("GET", url)["quantity_entry_unit"], "PCT")
        self.assertEqual(self.req("POST", url + "/duplicate", {})["quantity_entry_unit"], "PCT")

    def test_no_target_does_not_change_percent_basis_on_reopen(self):
        c = {"source_kind": "ADHOC", "input_unit": "PCT", "input_qty": 12.3456789}
        b = self.req("POST", "/blends", {"name": "no target", "quantity_entry_unit": "PCT",
                                         "target_total_bbl": None, "components": [c]})
        url = f"/blends/{b['id']}"
        for r in [b, self.req("GET", url), self.req("POST", url + "/duplicate", {})]:
            self.assertIsNone(r["target_total_bbl"])
            self.assertEqual(r["components"][0]["input_qty"], c["input_qty"])
            self.assertEqual(r["total_bbl"], round(50000 * c["input_qty"] / 100, 2))
        scaled = self.req("POST", url + "/duplicate", {"target_total_bbl": 7000})
        self.assertEqual(scaled["components"][0]["input_qty"], 100)
        self.assertEqual(scaled["total_bbl"], 7000)

    def test_additive_upgrade_does_not_rewrite_legacy_quantities_or_evidence(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        db.init_db(conn, safety_copy=False)
        conn.execute("ALTER TABLE blends DROP COLUMN quantity_entry_unit")
        conn.execute("ALTER TABLE blend_components DROP COLUMN bbl_per_unit")
        conn.execute("INSERT INTO blends(id,name) VALUES (7,'mixed')")
        conn.execute("INSERT INTO blend_components(blend_id,label,source_kind,input_qty,input_unit,volume_bbl) "
                     "VALUES (7,'cars','RAIL',3,'CARS',1839),(7,'untouched','ADHOC',12.75,'PCT',5737.5)")
        self.assertEqual(db.upgrade(conn, safety_copy=False), ["blend_quantity_entry"])
        self.assertEqual(db.upgrade(conn, safety_copy=False), [])
        self.assertEqual([tuple(r) for r in conn.execute(
            "SELECT input_qty,input_unit,volume_bbl,bbl_per_unit FROM blend_components ORDER BY id")],
            [(3, "CARS", 1839, 613), (12.75, "PCT", 5737.5, None)])
        self.assertIsNone(conn.execute("SELECT quantity_entry_unit FROM blends WHERE id=7").fetchone()[0])
