"""A movement can carry as many linkage numbers as it needs (one per grade, one for product in transit).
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


class LinkageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_linkage_"))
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

    def test_1_the_numbers_in_a_linkage_text(self):
        for text, numbers in (
            (None, []), ("", []), (" / ", []),
            ("111111FUO", ["111111FUO"]),
            ("111111fuo / 222222FUO", ["111111FUO", "222222FUO"]),
            ("111111FUO,222222FUO;333333FUO\n444444FUO", ["111111FUO", "222222FUO", "333333FUO", "444444FUO"]),
            ("111111FUO 222222FUO   333333FUO", ["111111FUO", "222222FUO", "333333FUO"]),  # pasted with spaces
            ("111111FUO / 111111FUO / 222222FUO", ["111111FUO", "222222FUO"]),  # each number once
            ("to follow", ["TO FOLLOW"]),  # words that are not numbers stay together
        ):
            self.assertEqual(constants.linkage_list(text), numbers, text)

    def test_2_a_movement_keeps_as_many_as_it_is_given(self):
        with self.TestClient(self.app) as c:
            m = c.post("/api/movements", json={
                "move_date": "2026-11-10", "movement_type": "VESSEL", "location": "BOSTCO", "stage": "Gauged",
                "description": "Made-up cargo, two grades", "linkage": "111111fuo, 222222FUO\n333333FUO 444444FUO; 111111FUO",
            }).json()
            url = f"/api/movements/{m['id']}"
            self.assertEqual(m["linkage"], "111111FUO / 222222FUO / 333333FUO / 444444FUO")
            on_board = next(x for x in c.get("/api/board").json()["movements"] if x["id"] == m["id"])
            self.assertEqual(on_board["linkage"], m["linkage"])

            # one more, one taken away, all taken away
            self.assertEqual(c.put(url, json={"linkage": m["linkage"] + " / 555555FUO"}).json()["linkage"],
                             "111111FUO / 222222FUO / 333333FUO / 444444FUO / 555555FUO")
            self.assertEqual(c.put(url, json={"linkage": "111111FUO / 333333FUO"}).json()["linkage"], "111111FUO / 333333FUO")
            past = c.put(url, json={"linkage": ""}).json()
            self.assertIsNone(past["linkage"])

            # a past movement with no number is asked for its linkage; any number answers it
            def asked(detail):
                return "Linkage" in next((w["missing"] for w in detail["warnings"] if w["code"] == "paperwork"), [])
            self.assertTrue(asked(past))
            self.assertFalse(asked(c.put(url, json={"linkage": "111111FUO\n333333FUO"}).json()))

            # a document that names any one of the numbers is matched to the movement
            eml = b"Subject: made-up report\r\nContent-Type: text/plain\r\n\r\nFinal figures for linkage 333333FUO\r\n"
            r = c.post("/api/documents/upload", files=[("files", ("made up.eml", eml, "message/rfc822"))]).json()
            self.assertEqual(r["results"][0]["status"], "added")
            hit = next(x for x in c.post("/api/documents/auto-match").json()["results"] if x["filename"] == "made up.eml")
            self.assertEqual([(x["movement_id"], "linkage: 333333FUO" in x["hits"]) for x in hit["candidates"]], [(m["id"], True)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
