"""The To Do tab: every open action in the order it is needed, and a month's liftings against a term contract's
monthly volume. Made-up movements only; everything runs in a temp folder, so the real local DB, settings and
OneDrive are never touched.
"""
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, db, domain  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
TODAY = "2026-11-16"
TERM = "ZS261177777"
PASSCODE = "todo-5582"
HOST = ("127.0.0.1", 50001)
OTHER_PC = ("10.105.103.24", 50005)


class ToDoTest(unittest.TestCase):
    def test_z_delayed_to_closeout_split_and_physical_acknowledgement(self):
        with self.TestClient(self.app) as c:
            path = "/api/movements"
            mid = c.post(path, json={"move_date": "2026-11-15", "movement_type": "BARGE",
                                     "stage": "Nominated", "location": "BOSTCO"}).json()["id"]
            url = f"{path}/{mid}"
            for qty in (12, 8):
                c.post(f"{url}/deals", json={"side": "SELL", "counterparty": "Split Buyer",
                    "contract_qty": qty, "grade": "LSFO", "contract_unit": "KB", "api_slider": True})
            c.post(f"{url}/tank-legs", json={"tank_id": "30-1", "planned_bbl": -20000})
            def tasks():
                return [x for x in c.get("/api/todo").json()["items"] if x["movement_id"] == mid]
            before = tasks()
            self.assertIn("schedule", {x["key"] for x in before})
            self.assertFalse(any(x["group"] == "closeout" for x in before))
            self.assertIn(c.get(url).json()["next_action"], before)
            # A completion milestone today, without actuals, starts closeout today.
            m = c.put(url, json={"move_date": TODAY, "completed_at": TODAY + "T06:00"}).json()
            close = tasks()
            self.assertEqual({x["key"] for x in close if x["group"] == "closeout"} &
                             {"actuals", "report", "linkage", "api_adj"}, {"actuals", "report", "linkage", "api_adj"})
            self.assertEqual({x["target"]["dealId"] for x in close if x["key"] == "api_adj"},
                             {d["id"] for d in m["deals"]})
            # Keep planned and actual quantities separate while resolving closeout.
            updated = c.put(f"/api/tank-legs/{m['tank_legs'][0]['id']}", json={"actual_bbl": -19600}).json()
            self.assertEqual((updated["tank_legs"][0]["actual_bbl"], updated["tank_legs"][0]["planned_bbl"]),
                             (-19600, -20000))
            self.assertNotIn("actuals", {x["key"] for x in tasks()})
            # Danger/warning can be acknowledged but still participates in the movement's next action.
            flag = {"done": {"by": "desk"}, "severity": "danger", "by": "us", "due": TODAY}
            self.assertIs(domain.next_action([flag, {"done": None, "severity": None, "due": TODAY, "by": "us"}]), flag)
            book = c.post(path, json={"location": "BOSTCO", "movement_type": "BOOKOUT", "move_date": TODAY}).json()
            self.assertFalse({"t4", "inspector", "transport", "coa", "tank"} &
                             {x["key"] for x in book["open_actions"]})

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_todo_"))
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

    @staticmethod
    def lines(c, movement_id):
        """What the list says about one movement: (what, whose job, needed by, group), in the order listed."""
        todo = c.get("/api/todo").json()
        return [(x["text"], x["by"], x["due"], x["group"]) for x in todo["items"] if x["movement_id"] == movement_id]

    def test_1_list_and_term_volume(self):
        with self.TestClient(self.app) as c:
            self.assertEqual(c.get("/api/todo").json(), {"today": TODAY, "items": [], "done": []})

            # A FOB sale in a Platts window, laycan from the 18th: the incoterm says whose job each thing is and when.
            sale = c.post("/api/movements", json={
                "move_date": "2026-11-20", "window_start": "2026-11-18", "movement_type": "BARGE", "location": "BOSTCO",
                "description": "Sale to Buyer Co 47kb\nsecond line"}).json()
            sale = c.post(f"/api/movements/{sale['id']}/deals", json={
                "side": "SELL", "trade_number": f"{TERM}.002", "counterparty": "Buyer Co", "grade": "LSFO",
                "incoterm": "FOB", "contract_qty": 47, "contract_unit": "KB", "is_platts_window": True}).json()
            self.assertEqual(self.lines(c, sale["id"]), [
                ("Our BOSTCO terminal nomination (72h pre-laycan, Platts window)", "us", "2026-11-15", "overdue"),
                ("COA to Buyer Co (day before laycan)", "us", "2026-11-17", "tomorrow"),
                ("Assign a tank", "us", "2026-11-18", "week"),
                ("Appoint the inspector", "us", "2026-11-18", "week"),
                ("Buyer Co nominates vessel/barge", "them", "2026-11-18", "week"),
            ])
            first = c.get("/api/todo").json()["items"][0]
            self.assertEqual((first["group"], first["description"], first["counterparties"], first["move_code"]),
                             ("overdue", "Sale to Buyer Co 47kb", ["Buyer Co"], sale["move_code"]))
            tank = next(x for x in c.get("/api/todo").json()["items"] if x["text"] == "Assign a tank")
            self.assertTrue(tank["detail"].startswith("BOSTCO deal has no tank allocation"), tank["detail"])
            # A line goes when its data is in: nothing is ticked off.
            c.put(f"/api/movements/{sale['id']}", json={
                "transport": "MADE UP 12", "inspector": "NMK", "t4_number": "KME-GUN-FUELOIL-900-PTO"})
            c.post(f"/api/movements/{sale['id']}/tank-legs", json={"tank_id": "30-1", "planned_bbl": -47000})
            self.assertEqual([x[0] for x in self.lines(c, sale["id"])],
                             ["COA to Buyer Co (day before laycan)", "30-1 below min circulation"])
            problem = next(x for x in c.get("/api/todo").json()["items"] if x["key"] == "tank_limit")
            self.assertEqual((problem["severity"], problem["by"], problem["due"]), ("warning", "us", "2026-11-20"))

            # Tomorrow's row with nothing on it yet: the checklist, ours to do; quantities wait for a deal leg.
            bare = c.post("/api/movements", json={"move_date": "2026-11-17", "movement_type": "BARGE",
                                                    "location": "BOSTCO"}).json()
            self.assertEqual(self.lines(c, bare["id"]), [(text, "us", "2026-11-17", "tomorrow") for text in (
                "Log the deal leg(s)", "Assign a tank", "Name the transport (still TBN)", "Appoint the inspector",
                "Get the T4 #")])
            # away from BOSTCO there is no T4 # and no tank to assign
            c.put(f"/api/movements/{bare['id']}", json={"location": "HOFTI"})
            self.assertEqual([x[0] for x in self.lines(c, bare["id"])],
                             ["Log the deal leg(s)", "Name the transport (still TBN)", "Appoint the inspector"])

            # A movement whose date has passed: what is left to close it out, whatever its stage.
            moved = c.post("/api/movements", json={"move_date": "2026-11-05", "movement_type": "BARGE",
                                                     "location": "BOSTCO", "description": "First lifting"}).json()
            c.post(f"/api/movements/{moved['id']}/deals", json={
                "side": "SELL", "trade_number": f"{TERM}.001", "counterparty": "Buyer Co", "grade": "LSFO",
                "contract_qty": 40, "contract_unit": "KB"})
            c.post(f"/api/movements/{moved['id']}/tank-legs", json={"tank_id": "30-2", "planned_bbl": -40000})
            c.put(f"/api/movements/{moved['id']}", json={"stage": "Actualized"})
            self.assertEqual(self.lines(c, moved["id"]), [(text, "us", "2026-11-05", "closeout") for text in (
                "Confirm the linkage", "Enter the shore actuals", "File the inspector's final report")])
            groups = [x["group"] for x in c.get("/api/todo").json()["items"]]
            self.assertEqual(groups, sorted(groups, key=["overdue", "today", "tomorrow", "week", "later", "closeout"].index))
            # a movement still to come that is already Actualized has nothing left to do
            c.put(f"/api/movements/{bare['id']}", json={"stage": "Actualized"})
            self.assertEqual(self.lines(c, bare["id"]), [])

            # Term contract: this month's liftings, moved and still to move, against the monthly volume.
            term = next(t for t in c.get("/api/terms").json() if t["term_stem"] == TERM)
            self.assertEqual((term["monthly_qty"], term["month"]), (None, {
                "month": "2026-11", "liftings": 2, "lifted_bbl": 40000.0, "scheduled_bbl": 47000.0,
                "monthly_bbl": None, "remaining_bbl": None}))
            self.assertEqual(c.put(f"/api/terms/{TERM}", json={"monthly_qty": "100", "monthly_unit": "kb"}).json(),
                             {"term_stem": TERM, "monthly_qty": 100.0, "monthly_unit": "KB"})
            term = next(t for t in c.get("/api/terms").json() if t["term_stem"] == TERM)
            self.assertEqual((term["monthly_qty"], term["monthly_unit"], term["month"]["monthly_bbl"],
                              term["month"]["remaining_bbl"]), (100.0, "KB", 100000.0, 13000.0))
            # in metric tons it is converted at the contract's grade: 12,000 mt of LSFO is 80,978 bbl, 6,022 too few
            c.put(f"/api/terms/{TERM}", json={"monthly_qty": 12000, "monthly_unit": "MT"})
            term = next(t for t in c.get("/api/terms").json() if t["term_stem"] == TERM)
            self.assertEqual((round(term["month"]["monthly_bbl"], 1), round(term["month"]["remaining_bbl"], 1)), (80978.4, -6021.6))
            # another month has its own liftings; the volume is the same every month
            october = next(t for t in c.get("/api/terms?month=2026-10").json() if t["term_stem"] == TERM)["month"]
            self.assertEqual((october["liftings"], october["lifted_bbl"], round(october["remaining_bbl"], 1)), (0, 0, 80978.4))
            # refused: not a number, not more than zero, an unknown unit, contract or month
            for bad in ({"monthly_qty": "lots"}, {"monthly_qty": 0}, {"monthly_qty": -5}, {"monthly_qty": True},
                        {"monthly_qty": 5, "monthly_unit": "GAL"}):
                self.assertEqual(c.put(f"/api/terms/{TERM}", json=bad).status_code, 422, bad)
            self.assertEqual(c.put("/api/terms/ZS269999999", json={"monthly_qty": 5}).status_code, 404)
            self.assertEqual(c.get("/api/terms?month=2026-13").status_code, 422)
            term = next(t for t in c.get("/api/terms").json() if t["term_stem"] == TERM)
            self.assertEqual((term["monthly_qty"], term["monthly_unit"]), (12000.0, "MT"))
            # emptied, it is cleared
            self.assertEqual(c.put(f"/api/terms/{TERM}", json={"monthly_qty": ""}).json()["monthly_qty"], None)
            term = next(t for t in c.get("/api/terms").json() if t["term_stem"] == TERM)
            self.assertEqual((term["monthly_qty"], term["month"]["remaining_bbl"]), (None, None))

    def test_2_ticking_a_line_off_by_hand(self):
        with self.TestClient(self.app) as c:
            # A made-up back-to-back barge: we sell FOB to Buyer Co and buy FOB from Seller Co, so two lines are
            # about a COA and two about the transport, one ours and one the counterparty's each.
            m = c.post("/api/movements", json={"move_date": "2026-11-24", "window_start": "2026-11-23",
                                               "movement_type": "BARGE", "location": "BOSTCO",
                                               "description": "Made-up back to back"}).json()
            mid = m["id"]
            for side, name in (("SELL", "Buyer Co"), ("BUY", "Seller Co")):
                m = c.post(f"/api/movements/{mid}/deals", json={
                    "side": side, "counterparty": name, "grade": "LSFO", "incoterm": "FOB",
                    "contract_qty": 47, "contract_unit": "KB"}).json()
            leg = {d["side"]: d["id"] for d in m["deals"]}
            mine = lambda todo, part="items": [(x["text"], x["line"]) for x in todo[part] if x["movement_id"] == mid]  # noqa: E731
            before = c.get("/api/todo").json()
            self.assertEqual(sorted(mine(before)), sorted([
                ("COA to Buyer Co (day before laycan)", f"coa:leg{leg['SELL']}"),
                ("Seller Co terminal nomination + COA (day before laycan)", f"coa:leg{leg['BUY']}"),
                ("Our BOSTCO terminal nomination", f"t4:leg{leg['SELL']}"),
                ("Buyer Co nominates vessel/barge", f"transport:leg{leg['SELL']}"),
                ("We nominate vessel/barge to Seller Co", f"transport:leg{leg['BUY']}"),
                ("Appoint the inspector", "inspector"),
            ]))
            self.assertTrue(all(x["done"] is None for x in before["items"]))
            panel = c.get(f"/api/movements/{mid}").json()

            # The COA to Buyer Co has been sent: tick it off. It leaves the list, the other COA line stays.
            coa = {"movement_id": mid, "line": f"coa:leg{leg['SELL']}"}
            after = c.post("/api/todo/done", json=coa).json()
            self.assertEqual(after, c.get("/api/todo").json())
            self.assertEqual(len(after["items"]), len(before["items"]) - 1)
            self.assertNotIn("COA to Buyer Co (day before laycan)", [text for text, _ in mine(after)])
            self.assertIn("Seller Co terminal nomination + COA (day before laycan)", [text for text, _ in mine(after)])
            self.assertEqual(mine(after, "done"), [("COA to Buyer Co (day before laycan)", coa["line"])])
            mark = after["done"][0]["done"]
            self.assertEqual((mark["by"], mark["at"][:10]), (None, date.today().isoformat()))
            # ticking it again changes nothing; the movement's own flags, checklist and reminders are as they were
            self.assertEqual(c.post("/api/todo/done", json=coa).json()["done"][0]["done"], mark)
            now = c.get(f"/api/movements/{mid}").json()
            self.assertEqual([now[k] for k in ("warnings", "checklist", "reminders", "stage_gaps")],
                             [panel[k] for k in ("warnings", "checklist", "reminders", "stage_gaps")])
            # refused: a line that is not on the list, a movement that does not exist, a request that names neither
            for bad, status in (({"movement_id": mid, "line": "coa"}, 404), ({"movement_id": mid, "line": "coa:leg999999"}, 404),
                                ({"movement_id": 999999, "line": coa["line"]}, 404), ({"movement_id": mid}, 422),
                                ({"line": coa["line"]}, 422), ({"movement_id": "x", "line": coa["line"]}, 422),
                                ({"movement_id": mid, "line": ""}, 422)):
                self.assertEqual(c.post("/api/todo/done", json=bad).status_code, status, bad)
                self.assertIn(c.post("/api/todo/reopen", json=bad).status_code, (404, 422), bad)
            self.assertEqual(c.get("/api/todo").json(), after)

            # A ticked-off line stays off until it is put back, also when its data comes in and goes again.
            c.post("/api/todo/done", json={"movement_id": mid, "line": "inspector"})
            c.put(f"/api/movements/{mid}", json={"inspector": "NMK"})
            self.assertEqual(mine(c.get("/api/todo").json(), "done"), [("COA to Buyer Co (day before laycan)", coa["line"])])
            c.put(f"/api/movements/{mid}", json={"inspector": None})
            todo = c.get("/api/todo").json()
            self.assertNotIn("Appoint the inspector", [text for text, _ in mine(todo)])
            self.assertIn(("Appoint the inspector", "inspector"), mine(todo, "done"))
            # put back: on the list again, exactly as before; putting it back twice is refused
            for line in ("inspector", coa["line"]):
                back = c.post("/api/todo/reopen", json={"movement_id": mid, "line": line})
                self.assertEqual(back.status_code, 200, back.text)
            self.assertEqual(c.post("/api/todo/reopen", json=coa).status_code, 404)
            self.assertEqual(c.get("/api/todo").json(), before)

            # A flag can be ticked off the list too; it still shows on the board. Another tank's flag is another line.
            c.post(f"/api/movements/{mid}/tank-legs", json={"tank_id": "30-1", "planned_bbl": 100000})
            c.post(f"/api/movements/{mid}/tank-legs", json={"tank_id": "30-2", "planned_bbl": -100000})
            flags = {x["text"]: x["line"] for x in c.get("/api/todo").json()["items"] if x["key"] == "tank_limit" and x["movement_id"] == mid}
            self.assertEqual(flags, {"30-1 over safe fill": "tank_limit:30-1:danger",
                                     "30-2 below min circulation": "tank_limit:30-2:warning"})
            todo = c.post("/api/todo/done", json={"movement_id": mid, "line": "tank_limit:30-1:danger"}).json()
            self.assertEqual([x["text"] for x in todo["items"] if x["key"] == "tank_limit" and x["movement_id"] == mid],
                             ["30-2 below min circulation"])
            on_board = next(x for x in c.get("/api/board").json()["movements"] if x["id"] == mid)
            self.assertEqual(sorted(w["title"] for w in on_board["warnings"] if w["code"] == "tank_limit"),
                             ["30-1 over safe fill", "30-2 below min circulation"])

            # Deleting the movement takes its ticks with it.
            c.post("/api/todo/done", json=coa)
            with db.session() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM todo_done WHERE movement_id = ?", (mid,)).fetchone()[0], 2)
            self.assertEqual(c.delete(f"/api/movements/{mid}").status_code, 200)
            with db.session() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM todo_done").fetchone()[0], 0)
            self.assertEqual(mine(c.get("/api/todo").json()) + mine(c.get("/api/todo").json(), "done"), [])

        # A database from before lines could be ticked off still loads; starting Scylla adds the empty table.
        with db.session() as conn:
            conn.execute("DROP TABLE todo_done")
            self.assertEqual(domain.load(conn).done, {})
            db.init_db(conn)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM todo_done").fetchone()[0], 0)
            self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))

    def test_3_the_other_pc_can_tick_and_both_windows_see_it(self):
        app = self.app
        client = lambda address, window: self.TestClient(app, client=address, headers={"X-FOT-Client": window})  # noqa: E731
        with client(HOST, "will-window") as host, client(OTHER_PC, "mark-window") as other:
            m = host.post("/api/movements", json={"move_date": "2026-11-25", "movement_type": "BARGE",
                                                  "location": "HOFTI", "description": "Made-up shared row"}).json()
            line = {"movement_id": m["id"], "line": "inspector"}
            r = host.put("/api/settings", json={"host_enabled": True, "host_user_name": "Will",
                                                "host_passcode": PASSCODE, "host_port": 8765})
            self.assertEqual(r.status_code, 200, r.text)
            app.state.hosting, app.state.port = True, 8765
            try:
                self.assertEqual(other.post("/api/todo/done", json=line).status_code, 401)  # not signed in yet
                self.assertEqual(other.post("/api/session", json={"name": "Mark", "passcode": PASSCODE}).status_code, 200)
                since = host.get("/api/changes").json()
                r = other.post("/api/todo/done", json=line)
                self.assertEqual(r.status_code, 200, r.text)
                ticked = [x for x in host.get("/api/todo").json()["done"] if x["movement_id"] == m["id"]]
                self.assertEqual([(x["text"], x["done"]["by"]) for x in ticked], [("Appoint the inspector", "Mark")])
                # the host's window is told something changed, and reloads
                seen = host.get(f"/api/changes?since={since['rev']}&boot={since['boot']}").json()["changes"]
                self.assertEqual([(ch["kind"], ch["by"]) for ch in seen], [("update", "Mark")])
                # and the host can put back what the other PC ticked off
                self.assertEqual(host.post("/api/todo/reopen", json=line).status_code, 200)
                self.assertEqual([x for x in other.get("/api/todo").json()["done"] if x["movement_id"] == m["id"]], [])
            finally:
                host.put("/api/settings", json={"host_enabled": False})
                app.state.hosting = False
                host.delete(f"/api/movements/{m['id']}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
