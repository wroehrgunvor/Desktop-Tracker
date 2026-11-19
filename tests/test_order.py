"""The rows of a day can be put in an order of the desk's own (the order the operations happen in).
Everything here is made up."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
DAY, OTHER = "2026-12-10", "2026-12-11"


class OrderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_order_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"), "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"), "FOT_TODAY": "2026-11-16", "FOT_NO_AUTO_BACKUP": "1",
        })
        db.set_active_path(os.environ["FOT_DB_PATH"])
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

    def test_the_rows_of_a_day_keep_the_order_they_are_put_in(self):
        with self.TestClient(self.app) as c:
            def add(day, text):
                return c.post("/api/movements", json={"move_date": day, "movement_type": "BARGE", "location": "BOSTCO",
                                                      "description": text}).json()["id"]

            def rows(day=DAY):
                return [m["id"] for m in c.get("/api/board").json()["movements"] if m["move_date"] == day]

            def order(ids, day=DAY):
                return c.post("/api/movements/order", json={"date": day, "order": ids})

            a, b, cc = add(DAY, "first typed"), add(DAY, "second typed"), add(DAY, "third typed")
            away = add(OTHER, "on the next day")
            self.assertEqual(rows(), [a, b, cc])  # a new row goes after the day's others

            # the whole day put in a new order
            r = order([cc, a, b])
            self.assertEqual((r.status_code, r.json()), (200, {"date": DAY, "order": [cc, a, b]}))
            self.assertEqual(rows(), [cc, a, b])

            # only some of its rows (the board was filtered): they swap between the places they had; the other stays put
            self.assertEqual(order([b, cc]).json()["order"], [b, a, cc])
            self.assertEqual(rows(), [b, a, cc])

            # the order holds through an edit; a new row, a copy and a row moved in from another day go to the end
            c.put(f"/api/movements/{a}", json={"description": "edited"})
            d = add(DAY, "typed later")
            copy = c.post(f"/api/movements/{b}/duplicate").json()["id"]
            self.assertEqual(c.put(f"/api/movements/{away}", json={"move_date": DAY}).status_code, 200)
            self.assertEqual(rows(), [b, a, cc, d, copy, away])
            self.assertEqual(rows(OTHER), [])

            # and back again: the day it left is untouched, the day it joins has it last
            c.put(f"/api/movements/{away}", json={"move_date": OTHER})
            self.assertEqual((rows(), rows(OTHER)), ([b, a, cc, d, copy], [away]))

            # what cannot be an order of that day is refused, and nothing moves
            for bad in ([a, away], [a, a, b], [], [999999]):
                self.assertEqual(order(bad).status_code, 409, bad)
            self.assertEqual(order([a, b], day="not a date").status_code, 422)
            self.assertEqual(order(["x"]).status_code, 422)
            self.assertEqual(rows(), [b, a, cc, d, copy])


if __name__ == "__main__":
    unittest.main(verbosity=2)
