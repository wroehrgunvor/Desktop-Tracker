"""A movement on the Operations Board can carry multiple locations and multiple inspectors,
kept in chosen order as 'A / B' (like T4 # and linkage) while validating every entry against Settings lists."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, constants, db, import_review as ir  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
TODAY = "2026-11-16"


class MultiLocationInspectorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_multi_li_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"), "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"), "FOT_TODAY": TODAY, "FOT_NO_AUTO_BACKUP": "1",
        })
        db.set_active_path(os.environ["FOT_DB_PATH"])
        config.save_settings({"paperwork_since": "2026-11-01"})
        from fastapi.testclient import TestClient
        from app.api import app

        cls.app, cls.TestClient = app, TestClient
        cls.saved_state = {k: getattr(app.state, k, None) for k in ("hosting", "port")}
        app.state.hosting = False

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.saved_state.items():
            setattr(cls.app.state, key, value)
        for key, value in cls.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        db._active_path = cls.saved_db
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_1_parsers_keep_order_dedupe_and_preserve_na(self):
        for raw, expected in (
            (None, []), ("", []), (" / ", []),
            ("bostco", ["BOSTCO"]),
            ("bostco / hofti", ["BOSTCO", "HOFTI"]),
            ("BOSTCO, mt  airy; ROCKY POINT\nBOSTCO", ["BOSTCO", "MT AIRY", "ROCKY POINT"]),
            (["HOFTI", "BOSTCO", "hofti"], ["HOFTI", "BOSTCO"]),
        ):
            self.assertEqual(constants.location_list(raw), expected, raw)

        for raw, expected in (
            (None, []), ("", []),
            ("n/a", ["N/A"]),
            ("amspec / nmk", ["AMSPEC", "NMK"]),
            ("AMSPEC/NMK", ["AMSPEC", "NMK"]),
            ("AMSPEC / N/A", ["AMSPEC", "N/A"]),
            ("N/A/AMSPEC", ["N/A", "AMSPEC"]),
            ("camin, intertek; n/a\ncamin", ["CAMIN", "INTERTEK", "N/A"]),
            (["NMK", "SGS"], ["NMK", "SGS"]),
        ):
            self.assertEqual(constants.inspector_list(raw), expected, raw)

        self.assertTrue(constants.has_location({"location": "HOFTI / BOSTCO"}, "BOSTCO"))
        self.assertFalse(constants.has_location({"location": "HOFTI / MT AIRY"}, "BOSTCO"))
        self.assertEqual(constants.primary_location("HOFTI / BOSTCO"), "HOFTI")

    def test_2_movement_api_validation_bostco_rules_and_lists_guard(self):
        with self.TestClient(self.app) as c:
            # Create movement with multiple locations and multiple inspectors (including N/A)
            r = c.post("/api/movements", json={
                "move_date": "2026-11-20", "movement_type": "BARGE", "stage": "Planned",
                "location": "hofti, bostco / hofti",
                "inspector": "amspec / nmk / amspec",
                "description": "Two-terminal barge with dual inspectors",
            })
            self.assertEqual(r.status_code, 200, r.text)
            m = r.json()
            self.assertEqual(m["location"], "HOFTI / BOSTCO")
            self.assertEqual(m["inspector"], "AMSPEC / NMK")
            url = f"/api/movements/{m['id']}"

            # List payload works too; N/A stays intact alongside another inspector
            upd = c.put(url, json={"location": ["BOSTCO", "MT AIRY"], "inspector": ["CAMIN", "N/A"]})
            self.assertEqual(upd.status_code, 200, upd.text)
            self.assertEqual(upd.json()["location"], "BOSTCO / MT AIRY")
            self.assertEqual(upd.json()["inspector"], "CAMIN / N/A")

            # Invalid entries inside a multi-value string/list are rejected; empty location is rejected
            self.assertEqual(c.put(url, json={"location": "BOSTCO / ATLANTIS"}).status_code, 422)
            self.assertEqual(c.put(url, json={"location": ""}).status_code, 422)
            self.assertEqual(c.put(url, json={"location": []}).status_code, 422)
            self.assertEqual(c.put(url, json={"inspector": "AMSPEC / FAKECO"}).status_code, 422)

            # BOSTCO rules apply whenever BOSTCO is among the locations
            c.post(f"{url}/deals", json={
                "side": "BUY", "counterparty": "Seller Co", "grade": "LSFO",
                "incoterm": "FOB", "contract_qty": 20, "contract_unit": "KB",
            })
            detail_bostco = c.get(url).json()
            nom_keys = {it["key"] for s in detail_bostco["checklist"] if s["stage"] == "Nominated" for it in s["items"]}
            self.assertIn("t4", nom_keys)
            self.assertIn("unallocated", {w["code"] for w in detail_bostco["warnings"]})

            # Removing BOSTCO turns off BOSTCO-specific rules
            detail_non = c.put(url, json={"location": "HOFTI / MT AIRY"}).json()
            nom_keys_non = {it["key"] for s in detail_non["checklist"] if s["stage"] == "Nominated" for it in s["items"]}
            self.assertNotIn("t4", nom_keys_non)
            self.assertNotIn("unallocated", {w["code"] for w in detail_non["warnings"]})

            # Clearing inspector sets it back to None and flags inspector checklist item
            cleared = c.put(url, json={"inspector": ""}).json()
            self.assertIsNone(cleared["inspector"])
            insp_ok = next(it["ok"] for s in cleared["checklist"] if s["stage"] == "Nominated" for it in s["items"] if it["key"] == "inspector")
            self.assertFalse(insp_ok)

            # Settings list removal protects entries used inside multi-value movements
            self.assertEqual(c.post("/api/lists/locations", json={"value": "PORT ARTHUR"}).status_code, 200)
            self.assertEqual(c.post("/api/lists/inspectors", json={"value": "SAYBOLT"}).status_code, 200)
            self.assertEqual(
                c.put(url, json={"location": "BOSTCO / PORT ARTHUR", "inspector": "AMSPEC / SAYBOLT"}).status_code,
                200,
            )
            r_loc = c.post("/api/lists/locations/remove", json={"value": "PORT ARTHUR"})
            self.assertEqual(r_loc.status_code, 400)
            self.assertIn("is used by 1", r_loc.json()["detail"])
            r_insp = c.post("/api/lists/inspectors/remove", json={"value": "SAYBOLT"})
            self.assertEqual(r_insp.status_code, 400)
            self.assertIn("is used by 1", r_insp.json()["detail"])

            # Once removed from the movement, both Settings entries can be removed
            c.put(url, json={"location": "BOSTCO / HOFTI", "inspector": "AMSPEC / NMK"})
            self.assertEqual(c.post("/api/lists/locations/remove", json={"value": "PORT ARTHUR"}).status_code, 200)
            self.assertEqual(c.post("/api/lists/inspectors/remove", json={"value": "SAYBOLT"}).status_code, 200)

            # Excel snapshot export succeeds cleanly
            self.assertEqual(c.post("/api/export").status_code, 200)

    def test_3_intake_and_import_review_respect_multiple_inspectors(self):
        with self.TestClient(self.app) as c:
            m = c.post("/api/movements", json={
                "move_date": "2026-11-22", "movement_type": "BARGE", "stage": "Planned",
                "location": "BOSTCO / HOFTI", "inspector": "AMSPEC",
                "t4_number": "KME-GUN-FUELOIL-555-PTO",
                "description": "Intake multi-inspector test",
            }).json()

            # T4 naming a second inspector offers appending it cleanly
            t4_eml = (
                b"From: noreply@transport4.com\r\n"
                b"Subject: T4 Nom KME-GUN-FUELOIL-555-PTO Ver 1.0\r\n"
                b"Content-Type: text/plain\r\n\r\n"
                b"Nomination: KME-GUN-FUELOIL-555-PTO\r\n"
                b"Inspector\r\n"
                b"Camin Cargo Control\r\n"
                b"Nominated Events\r\n"
            )
            doc_id = c.post("/api/documents/upload", files=[("files", ("t4-insp.eml", t4_eml, "message/rfc822"))]).json()["results"][0]["document_id"]
            prop = c.get(f"/api/documents/{doc_id}/read?movement_id={m['id']}").json()
            ch = next(x for x in prop["changes"] if x["id"] == "t4.inspector")
            self.assertEqual((ch["from"], ch["to"], ch["checked"]), ("AMSPEC", "AMSPEC / CAMIN", False))

            applied = c.post(f"/api/documents/{doc_id}/apply", json={
                "movement_id": m["id"], "kind": "t4", "changes": ["t4.inspector"],
            }).json()["movement"]
            self.assertEqual(applied["inspector"], "AMSPEC / CAMIN")

            # Re-reading the same T4 no longer proposes changing inspector
            prop2 = c.get(f"/api/documents/{doc_id}/read?movement_id={m['id']}").json()
            self.assertFalse(any(x["id"] == "t4.inspector" for x in prop2["changes"]))

            # import_review.reconcile does not raise a conflict when incoming inspector is already present
            with db.session() as conn:
                row = dict(conn.execute("SELECT * FROM movements WHERE id = ?", (m["id"],)).fetchone())
                fills, conflicts = ir.reconcile(
                    conn, ir.source("dock", 1, "test", row), row, {"inspector": "CAMIN"}, write=False,
                )
                self.assertEqual((fills, conflicts), ([], []))


if __name__ == "__main__":
    unittest.main(verbosity=2)
