"""A tank limit is checked after each movement, in the order the day's rows are in, not only at the day's close.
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
BEFORE, DAY, PAST = "2026-11-16", "2026-11-20", "2026-11-10"  # BEFORE is the day the tests call today


class IntradayLimitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_intraday_"))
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

    def test_a_tank_that_goes_over_in_the_course_of_a_day_is_flagged_on_the_movement_that_takes_it_over(self):
        with self.TestClient(self.app) as c:
            def board():
                return c.get("/api/board").json()

            def add(day, text, tank, bbl):
                mid = c.post("/api/movements", json={"move_date": day, "movement_type": "BARGE", "location": "BOSTCO",
                                                     "description": text}).json()["id"]
                c.post(f"/api/movements/{mid}/tank-legs", json={"tank_id": tank, "planned_bbl": bbl})
                return mid

            def flags(b):
                return {m["id"]: [(w["tank_id"], w["severity"]) for w in m["warnings"] if w["code"] == "tank_limit"]
                        for m in b["movements"]}

            def card(b, tank):
                return next(t for t in b["tanks"] if t["id"] == tank)["worst_breach"]

            tank = board()["tanks"][0]
            tid, full, low = tank["id"], tank["gross_safe_fill"], tank["min_circ"]
            self.assertGreater(full - 7000, low)  # the figures below need this much room between the two limits

            # The tank opens the day 2,000 under safe fill. A receipt of 5,000 takes it 3,000 over; a delivery of
            # 5,000 later that day brings it back, so the day closes where it opened.
            add(BEFORE, "stock", tid, full - 2000)
            receipt = add(DAY, "receipt", tid, 5000)
            delivery = add(DAY, "delivery", tid, -5000)
            b = board()
            self.assertEqual(b["eod"][DAY][tid], {"bbl": full - 2000, "state": None})
            def projection_steps():
                day = c.get(f"/api/projection?start={DAY}&end={DAY}").json()["days"][0]
                return [(m["id"], m["after_bbl"][tid]) for m in day["moves"]]

            self.assertEqual(projection_steps(), [(receipt, full + 3000), (delivery, full - 2000)])
            self.assertEqual((flags(b)[receipt], flags(b)[delivery]), ([(tid, "danger")], []))
            detail = next(w["detail"] for m in b["movements"] if m["id"] == receipt for w in m["warnings"])
            self.assertEqual(detail, f"{tid} at {full + 3000:,.0f} bbl after this movement on 20-Nov, 3,000 over Gross Safe Fill "
                                     f"{full:,.0f}; the day closes at {full - 2000:,.0f}, back within limits")
            # the tank's card looks ahead at the same thing, and To Do lists the flag
            self.assertEqual({k: card(b, tid)[k] for k in ("kind", "since", "excess")}, {"kind": "danger", "since": DAY, "excess": 3000})
            todo = [(x["movement_id"], x["line"]) for x in c.get("/api/todo").json()["items"] if x["key"] == "tank_limit"]
            self.assertEqual(todo, [(receipt, f"tank_limit:{tid}:danger")])

            # The other way round (the delivery first) the tank never goes over: no flag anywhere.
            self.assertEqual(c.post("/api/movements/order", json={"date": DAY, "order": [delivery, receipt]}).status_code, 200)
            self.assertEqual(projection_steps(), [(delivery, full - 7000), (receipt, full - 2000)])
            b = board()
            self.assertEqual((flags(b)[receipt], flags(b)[delivery], card(b, tid)), ([], [], None))

            # A day that closes over: only the movements that leave the tank over are flagged, not the one before them.
            third = add(DAY, "second receipt", tid, 4000)
            b = board()
            self.assertEqual(b["eod"][DAY][tid]["state"], "danger")
            self.assertEqual((flags(b)[delivery], flags(b)[receipt], flags(b)[third]), ([], [], [(tid, "danger")]))
            detail = next(w["detail"] for m in b["movements"] if m["id"] == third for w in m["warnings"])
            self.assertEqual(detail, f"{tid} at {full + 2000:,.0f} bbl after this movement on 20-Nov, 2,000 over Gross Safe Fill {full:,.0f}")
            c.delete(f"/api/movements/{third}")

            # The same for the lower limit: a delivery that takes the tank under min circulation before a receipt.
            out = full - 2000 - low + 1000
            c.put(f"/api/tank-legs/{next(m for m in board()['movements'] if m['id'] == delivery)['tank_legs'][0]['id']}",
                  json={"planned_bbl": -out})
            c.put(f"/api/tank-legs/{next(m for m in board()['movements'] if m['id'] == receipt)['tank_legs'][0]['id']}",
                  json={"planned_bbl": out})
            b = board()
            self.assertEqual(b["eod"][DAY][tid]["state"], None)
            self.assertEqual((flags(b)[delivery], flags(b)[receipt]), ([(tid, "warning")], []))
            self.assertEqual({k: card(b, tid)[k] for k in ("kind", "since", "excess")}, {"kind": "warning", "since": DAY, "excess": 1000})

            # A day that has passed is not flagged, as before.
            gone = add(PAST, "long ago", tid, full * 3)
            self.assertEqual(flags(board())[gone], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
