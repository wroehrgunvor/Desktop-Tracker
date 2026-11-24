"""API gravity conversions on deal legs, and the API / viscosity / flash point slider boxes. Made-up movements only;
everything runs in a temp folder, so the real local DB, settings and OneDrive are never touched.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, constants, db  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
TODAY = "2026-11-16"


# deal_legs as a schema 9 database has it (the comment after its last column included).
SCHEMA_9_DEAL_LEGS = """
CREATE TABLE deal_legs (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
    side TEXT NOT NULL CHECK (side IN ('BUY','SELL','INTERNAL')),
    trade_number TEXT,
    counterparty TEXT,
    grade TEXT,
    incoterm TEXT,
    contract_qty REAL,
    contract_unit TEXT NOT NULL DEFAULT 'BBL' CHECK (contract_unit IN ('BBL','KB','MT','CARS')),
    est_bbl_per_unit REAL,
    is_platts_window INTEGER NOT NULL DEFAULT 0,
    term_stem TEXT,
    term_lifting_no INTEGER,
    notes TEXT,
    sort_order INTEGER  -- position among the movement's legs once dragged into place; NULL = automatic (buys, then sells)
);
CREATE INDEX ix_deal_legs_movement ON deal_legs (movement_id);
"""


class AdjustTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_adjust_"))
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

    def test_1_the_formulas_are_the_conversion_table(self):
        # Rows of the API conversion table: API, specific gravity, pounds per gallon, barrels per metric ton.
        for api, sg, lb_gal, per_mt in ((-14.9, 1.2135506003, 10.1067891938, 5.1936357963),
                                        (31.0, 0.8707692308, 7.2520099692, 7.2381287899),
                                        (80.0, 0.6690307329, 5.5718752719, 9.4207030096)):
            self.assertAlmostEqual(constants.sg_from_api(api), sg, places=9)
            self.assertAlmostEqual(constants.lb_per_gal(api), lb_gal, places=9)
            self.assertEqual(constants.bbl_per_mt(api), round(per_mt, 4))
            self.assertAlmostEqual(constants.api_from_sg(sg), api, places=6)
        self.assertEqual(constants.sg_from_api(10), 1.0)
        # The defaults are the table at a typical API: HSFO at 11, everything else at 20.
        self.assertEqual([constants.default_bbl_per_unit("MT", g) for g in ("HSFO", "LSFO", "VLSFO", "CUTTERSTOCK", None)],
                         [6.3473, 6.7482, 6.7482, 6.7482, 6.7482])
        self.assertEqual((constants.default_bbl_per_unit("KB", "LSFO"), constants.default_bbl_per_unit("CARS", "LSFO"),
                          constants.default_bbl_per_unit("BBL", "LSFO")), (1000.0, 550.0, 1.0))

    def test_2_api_on_a_metric_ton_leg(self):
        with self.TestClient(self.app) as c:
            m = c.post("/api/movements", json={"move_date": "2026-11-20", "movement_type": "VESSEL",
                                               "location": "BOSTCO", "description": "Made-up cargo"}).json()
            mid = m["id"]

            def leg(movement):
                return movement["deals"][0]

            d = leg(c.post(f"/api/movements/{mid}/deals", json={
                "side": "BUY", "counterparty": "Seller Co", "grade": "LSFO", "contract_qty": 7000, "contract_unit": "MT"}).json())
            self.assertEqual(
                (d["api_gravity"], d["est_bbl_per_unit"], d["api_slider"], d["visc_slider"], d["flash_slider"]),
                (None, 6.7482, 0, 0, 0),
            )
            url = f"/api/deals/{d['id']}"
            # the cargo's own API: the bbl per metric ton is the table's
            d = leg(c.put(url, json={"api_gravity": "18.9"}).json())
            self.assertEqual((d["api_gravity"], d["est_bbl_per_unit"]), (18.9, constants.bbl_per_mt(18.9)))
            self.assertAlmostEqual(d["bbl_equiv"], 7000 * 6.6992)
            # it stays the table's figure when the grade changes; other edits leave it alone
            d = leg(c.put(url, json={"grade": "HSFO"}).json())
            self.assertEqual((d["api_gravity"], d["est_bbl_per_unit"]), (18.9, 6.6992))
            d = leg(c.put(url, json={"counterparty": "Other Seller Co", "grade": "LSFO"}).json())
            self.assertEqual((d["api_gravity"], d["est_bbl_per_unit"]), (18.9, 6.6992))
            # a figure typed by hand is no longer the table's: the API goes
            d = leg(c.put(url, json={"est_bbl_per_unit": 6.7}).json())
            self.assertEqual((d["api_gravity"], d["est_bbl_per_unit"]), (None, 6.7))
            # the API again, then emptied: back to the default for the grade
            d = leg(c.put(url, json={"api_gravity": 20.1}).json())
            self.assertEqual(d["est_bbl_per_unit"], 6.7526)
            d = leg(c.put(url, json={"api_gravity": ""}).json())
            self.assertEqual((d["api_gravity"], d["est_bbl_per_unit"]), (None, 6.7482))
            # an API only converts metric tons: it goes when the unit does, and is not kept on another unit
            c.put(url, json={"api_gravity": 20.1})
            d = leg(c.put(url, json={"contract_unit": "KB"}).json())
            self.assertEqual((d["api_gravity"], d["est_bbl_per_unit"]), (None, 1000.0))
            d = leg(c.put(url, json={"api_gravity": 20.1}).json())
            self.assertEqual((d["api_gravity"], d["est_bbl_per_unit"]), (None, 1000.0))
            # refused: outside the table, not a number
            c.put(url, json={"contract_unit": "MT"})
            for bad in (-15, 90.1, "heavy"):
                self.assertEqual(c.put(url, json={"api_gravity": bad}).status_code, 422, bad)
            self.assertEqual(leg(c.get(f"/api/movements/{mid}").json())["api_gravity"], None)
            # a new leg can be given its API straight away
            both = c.post(f"/api/movements/{mid}/deals", json={
                "side": "SELL", "counterparty": "Buyer Co", "grade": "HSFO", "contract_qty": 5000, "contract_unit": "MT",
                "api_gravity": 9.7}).json()
            sell = next(x for x in both["deals"] if x["side"] == "SELL")
            self.assertEqual((sell["api_gravity"], sell["est_bbl_per_unit"]), (9.7, constants.bbl_per_mt(9.7)))

            # The API on the latest certificate of each tank on the movement is offered; nothing is taken by itself.
            self.assertEqual(both["coa_api"], [])
            c.post(f"/api/movements/{mid}/tank-legs", json={"tank_id": "30-1", "planned_bbl": 20000})
            c.post(f"/api/movements/{mid}/tank-legs", json={"tank_id": "100-16", "planned_bbl": 20000})
            c.post(f"/api/movements/{mid}/tank-legs", json={"tank_id": "200-3", "planned_bbl": 7000})
            spec = lambda key, value: {"key": key, "label": key, "value": value, "unit": ""}  # noqa: E731
            with db.session() as conn, conn:
                for doc, tank, day, specs in (
                        (9001, "30-1", "2026-10-02", [spec("api", "18.2")]),               # older: not the one offered
                        (9002, "30-1", "2026-11-06", [spec("api", "20.1"), spec("sg", "0.9330")]),
                        (9003, "100-16", "2026-11-03", [spec("sg", "0.9408")]),            # no API: from the SG
                        (9004, "200-3", "2026-11-04", [spec("sulfur", "0.47")])):          # neither: nothing to offer
                    conn.execute("INSERT INTO coas (document_id, tank_id, sample_date, specs) VALUES (?, ?, ?, ?)",
                                 (doc, tank, day, json.dumps(specs)))
            self.assertEqual(c.get(f"/api/movements/{mid}").json()["coa_api"], [
                {"tank_id": "30-1", "api": 20.1, "sample_date": "2026-11-06", "from": "API"},
                {"tank_id": "100-16", "api": 18.9, "sample_date": "2026-11-03", "from": "SG"}])
            self.assertEqual(leg(c.get(f"/api/movements/{mid}").json())["api_gravity"], None)

            # A copy of the movement keeps the leg's API and its slider boxes (including flash_slider).
            c.put(url, json={"api_gravity": 20.1, "api_slider": True, "flash_slider": True})
            c.put(f"/api/deals/{sell['id']}", json={"flash_slider": True})
            copy = c.post(f"/api/movements/{mid}/duplicate").json()
            self.assertEqual(
                [(x["side"], x["api_gravity"], x["est_bbl_per_unit"], x["api_slider"], x["visc_slider"], x["flash_slider"])
                 for x in copy["deals"]],
                [("BUY", 20.1, 6.7526, 1, 0, 1), ("SELL", 9.7, 6.2894, 0, 0, 1)],
            )

    def test_3_slider_boxes_tag_the_board_and_ask_on_the_to_do_list(self):
        with self.TestClient(self.app) as c:
            def mine(movement_id, part="items"):
                return [(x["text"], x["line"], x["group"], x["by"]) for x in c.get("/api/todo").json()[part]
                        if x["movement_id"] == movement_id and x["key"] in ("api_adj", "visc_adj", "flash_adj")]

            def movement(day):
                m = c.post("/api/movements", json={"move_date": day, "movement_type": "BARGE", "location": "HOFTI",
                                                   "description": "Made-up slider deal"}).json()
                m = c.post(f"/api/movements/{m['id']}/deals", json={
                    "side": "SELL", "counterparty": "Buyer Co", "grade": "LSFO", "contract_qty": 47, "contract_unit": "KB",
                    "api_slider": True, "visc_slider": "true", "flash_slider": True}).json()
                return c.post(f"/api/movements/{m['id']}/deals", json={
                    "side": "BUY", "counterparty": "Seller Co", "grade": "LSFO", "contract_qty": 47, "contract_unit": "KB",
                    "visc_slider": True, "flash_slider": "1"}).json()

            # Still to come: the legs are tagged on the board, and nothing is asked yet.
            ahead = movement("2026-11-24")
            buy, sell = ahead["deals"]
            self.assertEqual([(d["side"], d["api_slider"], d["visc_slider"], d["flash_slider"]) for d in ahead["deals"]],
                             [("BUY", 0, 1, 1), ("SELL", 1, 1, 1)])
            on_board = next(x for x in c.get("/api/board").json()["movements"] if x["id"] == ahead["id"])
            self.assertEqual([(d["api_slider"], d["visc_slider"], d["flash_slider"]) for d in on_board["deals"]],
                             [(0, 1, 1), (1, 1, 1)])
            self.assertEqual(on_board["warnings"], [])  # a slider is not a flag
            self.assertEqual(mine(ahead["id"]), [])

            # Once it has moved: one line per ticked box, naming the counterparty, to close out.
            c.put(f"/api/movements/{ahead['id']}", json={"move_date": "2026-11-12"})
            self.assertEqual(mine(ahead["id"]), [
                ("Work out the viscosity adjustment with Seller Co", f"visc_adj:leg{buy['id']}", "closeout", "us"),
                ("Work out the flash point adjustment with Seller Co", f"flash_adj:leg{buy['id']}", "closeout", "us"),
                ("Work out the API adjustment with Buyer Co", f"api_adj:leg{sell['id']}", "closeout", "us"),
                ("Work out the viscosity adjustment with Buyer Co", f"visc_adj:leg{sell['id']}", "closeout", "us"),
                ("Work out the flash point adjustment with Buyer Co", f"flash_adj:leg{sell['id']}", "closeout", "us")])
            hint = next(x["detail"] for x in c.get("/api/todo").json()["items"] if x["key"] == "api_adj")
            self.assertIn("Adjustments tab", hint)
            flash_hint = next(x["detail"] for x in c.get("/api/todo").json()["items"]
                              if x["movement_id"] == ahead["id"] and x["key"] == "flash_adj")
            self.assertNotIn("Adjustments tab", flash_hint)
            self.assertIn("tick this line off", flash_hint)
            # Nothing about an adjustment is stored, so its line goes when it is ticked off, and comes back when put back.
            line = {"movement_id": ahead["id"], "line": f"api_adj:leg{sell['id']}"}
            flash_line = {"movement_id": ahead["id"], "line": f"flash_adj:leg{sell['id']}"}
            self.assertEqual(c.post("/api/todo/done", json=line).status_code, 200)
            self.assertEqual(c.post("/api/todo/done", json=flash_line).status_code, 200)
            self.assertEqual([x[0] for x in mine(ahead["id"])], [
                "Work out the viscosity adjustment with Seller Co",
                "Work out the flash point adjustment with Seller Co",
                "Work out the viscosity adjustment with Buyer Co",
            ])
            self.assertEqual([x[0] for x in mine(ahead["id"], "done")], [
                "Work out the API adjustment with Buyer Co",
                "Work out the flash point adjustment with Buyer Co",
            ])
            self.assertEqual(c.post("/api/todo/reopen", json=line).status_code, 200)
            self.assertEqual(c.post("/api/todo/reopen", json=flash_line).status_code, 200)
            self.assertEqual(len(mine(ahead["id"])), 5)
            # unticking the box on the leg takes its line away too
            c.put(f"/api/deals/{buy['id']}", json={"visc_slider": False, "flash_slider": False})
            c.put(f"/api/deals/{sell['id']}", json={"api_slider": False, "flash_slider": False})
            self.assertEqual([x[0] for x in mine(ahead["id"])], ["Work out the viscosity adjustment with Buyer Co"])
            # a leg with flash_slider only and no counterparty uses "Work out the flash point adjustment"
            solo = c.post("/api/movements", json={"move_date": "2026-11-11", "movement_type": "BARGE",
                                                  "location": "HOFTI", "description": "Flash only"}).json()
            solo = c.post(f"/api/movements/{solo['id']}/deals", json={
                "side": "BUY", "grade": "LSFO", "contract_qty": 30, "contract_unit": "KB",
                "term_stem": "ZP261199999", "term_lifting_no": 1, "flash_slider": True}).json()
            self.assertEqual([x[0] for x in mine(solo["id"])], ["Work out the flash point adjustment"])
            # splitting a term deal leg preserves flash_slider on the second leg too
            split_mov = c.post(f"/api/deals/{solo['deals'][0]['id']}/split-term",
                               json={"first_qty": 15, "second_lifting_no": 2}).json()
            self.assertEqual([d["flash_slider"] for d in split_mov["deals"]], [1, 1])
            # movements from before the date set in Settings are left alone, like their paperwork
            old = movement("2026-10-20")
            self.assertEqual(mine(old["id"]), [])

    def test_4_a_schema_9_database_gains_the_columns_and_keeps_its_figures(self):
        path = self.tmp / "nine" / "tracker.db"
        path.parent.mkdir()
        conn = db.connect(path)
        try:
            db.init_db(conn, safety_copy=False)
            conn.executescript("DROP TABLE deal_legs;" + SCHEMA_9_DEAL_LEGS)
            conn.execute("INSERT INTO movements (id, move_code, move_date, movement_type, location) "
                         "VALUES (1, 'FO-2611-001', '2026-11-20', 'VESSEL', 'BOSTCO')")
            conn.execute("INSERT INTO deal_legs (movement_id, side, grade, contract_qty, contract_unit, est_bbl_per_unit) VALUES "
                         "(1, 'BUY', 'LSFO', 7000, 'MT', 6.65), (1, 'SELL', 'HSFO', 35000, 'MT', 6.35), (1, 'SELL', 'LSFO', 47, 'KB', 1000)")
            db.set_meta(conn, "schema_version", "9")
            conn.commit()
            self.assertEqual(db.pending_upgrades(conn), ["adjustments", "terms"])
            db.init_db(conn)
            self.assertEqual(db.pending_upgrades(conn), [])
            self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
            # legs entered before keep the bbl per metric ton they had; no leg has an API or a slider
            self.assertEqual([tuple(r) for r in conn.execute(
                "SELECT contract_qty, est_bbl_per_unit, api_gravity, api_slider, visc_slider, flash_slider FROM deal_legs ORDER BY id")],
                [(7000.0, 6.65, None, 0, 0, 0), (35000.0, 6.35, None, 0, 0, 0), (47.0, 1000.0, None, 0, 0, 0)])
        finally:
            conn.close()
        # the state before the upgrade was copied first, on local disk beside the database
        copies = list((path.parent / "PreUpgrade").glob(f"tracker_before_schema{db.SCHEMA_VERSION}_*.db"))
        self.assertEqual(len(copies), 1)
        before = sqlite3.connect(copies[0])
        try:
            self.assertNotIn("api_slider", {r[1] for r in before.execute("PRAGMA table_info(deal_legs)")})
        finally:
            before.close()

    def test_5_a_schema_12_database_gains_flash_slider_without_rebuild_copy(self):
        path = self.tmp / "twelve" / "tracker.db"
        path.parent.mkdir()
        conn = db.connect(path)
        try:
            db.init_db(conn, safety_copy=False)
            conn.execute("ALTER TABLE deal_legs DROP COLUMN flash_slider")
            conn.execute("INSERT INTO movements (id, move_code, move_date, movement_type, location) "
                         "VALUES (1, 'FO-2611-001', '2026-11-20', 'BARGE', 'BOSTCO')")
            conn.execute("INSERT INTO deal_legs (movement_id, side, counterparty, grade, contract_qty, contract_unit, "
                         "est_bbl_per_unit, api_gravity, api_slider, visc_slider, term_month) "
                         "VALUES (1, 'BUY', 'Seller Co', 'LSFO', 7000, 'MT', 6.7526, 20.1, 1, 0, '2026-12'), "
                         "(1, 'SELL', 'Buyer Co', 'LSFO', 47, 'KB', 1000, NULL, 0, 1, NULL)")
            db.set_meta(conn, "schema_version", "12")
            conn.commit()
        finally:
            conn.close()

        conn = db.connect(path)
        try:
            self.assertEqual(db.pending_upgrades(conn), ["adjustments"])
            db.init_db(conn, safety_copy=True)
            self.assertEqual(db.pending_upgrades(conn), [])
            self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
            self.assertEqual(
                [tuple(r) for r in conn.execute(
                    "SELECT counterparty, contract_qty, api_gravity, api_slider, visc_slider, term_month, flash_slider, platts_spec "
                    "FROM deal_legs ORDER BY id")],
                [("Seller Co", 7000.0, 20.1, 1, 0, "2026-12", 0, None),
                 ("Buyer Co", 47.0, None, 0, 1, None, 0, None)],
            )
            # Idempotent on repeated init_db
            db.init_db(conn, safety_copy=True)
            self.assertEqual(db.pending_upgrades(conn), [])
        finally:
            conn.close()
        self.assertEqual(list((path.parent / "PreUpgrade").glob("tracker_before_*")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
