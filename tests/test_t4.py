"""A movement can carry as many T4 nomination numbers as it needs (one per tank, barge or grade).
All numbers here are made up."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, constants, db  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
TODAY = "2026-11-16"


class T4Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_t4_"))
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

    def test_1_the_numbers_in_a_t4_text(self):
        for text, numbers in (
            (None, []), ("", []), (" / ", []),
            ("kme-gun-fueloil-111-pto", ["KME-GUN-FUELOIL-111-PTO"]),
            ("KME-GUN-FUELOIL-111-PTO / KME-GUN-FUELOIL-112-PTO",
             ["KME-GUN-FUELOIL-111-PTO", "KME-GUN-FUELOIL-112-PTO"]),
            ("KME-GUN-FUELOIL-111-PTO,KME-GUN-FUELOIL-112-PTO;KME-GUN-FUELOIL-113-PTO\nKME-GUN-FUELOIL-114-PTO",
             ["KME-GUN-FUELOIL-111-PTO", "KME-GUN-FUELOIL-112-PTO", "KME-GUN-FUELOIL-113-PTO", "KME-GUN-FUELOIL-114-PTO"]),
            ("KME-GUN-FUELOIL-111-PTO KME-GUN-FUELOIL-112-PTO   KME-GUN-FUELOIL-113-PTO",
             ["KME-GUN-FUELOIL-111-PTO", "KME-GUN-FUELOIL-112-PTO", "KME-GUN-FUELOIL-113-PTO"]),
            ("KME-GUN-FUEL OIL-111-PTO   KME-GUN-FUEL OIL-112-PTO",
             ["KME-GUN-FUEL OIL-111-PTO", "KME-GUN-FUEL OIL-112-PTO"]),
            ("KME-GUN-FUELOIL-111-PTO / kme-gun-fueloil-111-pto / KME-GUN-FUELOIL-112-PTO",
             ["KME-GUN-FUELOIL-111-PTO", "KME-GUN-FUELOIL-112-PTO"]),
            ("t4-99 / t4-101", ["T4-99", "T4-101"]),
            ("pending t4", ["PENDING T4"]),
        ):
            self.assertEqual(constants.t4_list(text), numbers, text)

    def test_2_a_movement_keeps_as_many_as_it_is_given(self):
        with self.TestClient(self.app) as c:
            m = c.post("/api/movements", json={
                "move_date": "2026-11-20", "movement_type": "BARGE", "location": "BOSTCO", "stage": "Planned",
                "description": "Made-up barge, two tanks",
                "t4_number": "kme-gun-fueloil-111-pto, KME-GUN-FUELOIL-112-PTO\nKME-GUN-FUELOIL-113-PTO KME-GUN-FUELOIL-114-PTO; KME-GUN-FUELOIL-111-PTO",
            }).json()
            url = f"/api/movements/{m['id']}"
            expected = "KME-GUN-FUELOIL-111-PTO / KME-GUN-FUELOIL-112-PTO / KME-GUN-FUELOIL-113-PTO / KME-GUN-FUELOIL-114-PTO"
            self.assertEqual(m["t4_number"], expected)
            on_board = next(x for x in c.get("/api/board").json()["movements"] if x["id"] == m["id"])
            self.assertEqual(on_board["t4_number"], expected)

            # add one, drop two, clear all
            self.assertEqual(
                c.put(url, json={"t4_number": m["t4_number"] + "\nKME-GUN-FUELOIL-115-PTO"}).json()["t4_number"],
                expected + " / KME-GUN-FUELOIL-115-PTO",
            )
            self.assertEqual(
                c.put(url, json={"t4_number": "KME-GUN-FUELOIL-111-PTO / KME-GUN-FUELOIL-113-PTO"}).json()["t4_number"],
                "KME-GUN-FUELOIL-111-PTO / KME-GUN-FUELOIL-113-PTO",
            )
            cleared = c.put(url, json={"t4_number": ""}).json()
            self.assertIsNone(cleared["t4_number"])

            # Nominated checklist asks for T4 # when blank and clears when any T4 # is entered
            def has_t4_ok(detail):
                nom = next(s for s in detail["checklist"] if s["stage"] == "Nominated")
                return next(it["ok"] for it in nom["items"] if it["key"] == "t4")

            self.assertFalse(has_t4_ok(cleared))
            multi = c.put(url, json={"t4_number": "KME-GUN-FUELOIL-111-PTO\nKME-GUN-FUELOIL-113-PTO"}).json()
            self.assertTrue(has_t4_ok(multi))

            # a document that names any one of the T4 numbers matches the movement
            eml = (
                b"Subject: made-up update\r\nContent-Type: text/plain\r\n\r\n"
                b"Update for KME-GUN-FUELOIL-113-PTO\r\n"
            )
            r = c.post("/api/documents/upload", files=[("files", ("t4-hit.eml", eml, "message/rfc822"))]).json()
            self.assertEqual(r["results"][0]["status"], "added")
            hit = next(x for x in c.post("/api/documents/auto-match").json()["results"] if x["filename"] == "t4-hit.eml")
            self.assertEqual(
                [(x["movement_id"], "t4: KME-GUN-FUELOIL-113-PTO" in x["hits"]) for x in hit["candidates"]],
                [(m["id"], True)],
            )

            # T4 intake recognises a movement by any of its existing T4s (no duplicate) and appends new T4s cleanly
            t4_existing = (
                b"From: noreply@transport4.com\r\n"
                b"Subject: T4 Nom KME-GUN-FUELOIL-113-PTO Ver 2.0\r\n"
                b"Content-Type: text/plain\r\n\r\n"
                b"Nomination: KME-GUN-FUELOIL-113-PTO\r\nNominated Events\r\n"
            )
            doc_exist = c.post("/api/documents/upload", files=[("files", ("exist.eml", t4_existing, "message/rfc822"))]).json()["results"][0]["document_id"]
            prop = c.get(f"/api/documents/{doc_exist}/read").json()
            self.assertEqual((prop["kind"], prop["target"]["movement_id"]), ("t4", m["id"]))
            self.assertFalse(any(ch["id"] == "t4.number" for ch in prop["changes"]))

            t4_new = (
                b"From: noreply@transport4.com\r\n"
                b"Subject: T4 Nom KME-GUN-FUELOIL-119-PTO Ver 1.0\r\n"
                b"Content-Type: text/plain\r\n\r\n"
                b"Nomination: KME-GUN-FUELOIL-119-PTO\r\nNominated Events\r\n"
            )
            doc_new = c.post("/api/documents/upload", files=[("files", ("new.eml", t4_new, "message/rfc822"))]).json()["results"][0]["document_id"]
            prop_new = c.get(f"/api/documents/{doc_new}/read?movement_id={m['id']}").json()
            t4_ch = next(ch for ch in prop_new["changes"] if ch["id"] == "t4.number")
            self.assertEqual(t4_ch["to"], "KME-GUN-FUELOIL-111-PTO / KME-GUN-FUELOIL-113-PTO / KME-GUN-FUELOIL-119-PTO")
            applied = c.post(f"/api/documents/{doc_new}/apply", json={
                "movement_id": m["id"], "kind": "t4", "changes": ["t4.number"],
            }).json()["movement"]
            self.assertEqual(applied["t4_number"], "KME-GUN-FUELOIL-111-PTO / KME-GUN-FUELOIL-113-PTO / KME-GUN-FUELOIL-119-PTO")


if __name__ == "__main__":
    unittest.main(verbosity=2)
