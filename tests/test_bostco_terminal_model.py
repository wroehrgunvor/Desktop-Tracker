"""Tests for the BOSTCO terminal model rebuilt on the BOSTCO 101 deck and SCADA line-segment volumes:
- Topology facts: spine order, tank -> manifold, route-specific line-fill, line classification by segment name + volume
- Dock log headings read as dock + berth position, with the line worked out from the cargo
- Deck strip times with a first-finished-first-stripped stripper queue (two common strippers, one LSFO stripper)
- What movements actually compete for: one pipe, a dock's berth space, a tank pair's strip pump, a settling tank
- What used to be flagged and is not real: rail vs dock lines, several barges alongside one barge dock
- Pre-arrival gates: order, COA vapour H2S, fleet, ship length / beam against the dock limits
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app import bostco, bostco_topology as topo, db  # noqa: E402

ENV_KEYS = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")


class BostcoTopologyTest(unittest.TestCase):
    def test_spine_runs_west_to_east_and_tanks_sit_on_their_manifolds(self):
        order = [n for n in topo.SPINE_NODES if n.startswith(("M", "B"))]
        self.assertEqual(order, ["M10", "M9", "M8", "M7", "M6", "B6", "M5", "M4", "B5", "B4", "M3", "M2", "M1"])
        self.assertEqual(
            {t: topo.manifold_of(t) for t in ("100-14", "100-16", "30-1", "30-2", "200-7", "200-3")},
            {"100-14": "M7", "100-16": "M7", "30-1": "M5", "30-2": "M5", "200-7": "M2", "200-3": "M1"},
        )
        self.assertEqual(topo.area_of("200-3"), 1)
        self.assertEqual(topo.area_of("30-1"), 3)
        self.assertEqual(topo.area_of("100-16"), 4)
        self.assertEqual(topo.pair_partner("30-1"), "30-2")
        self.assertEqual(topo.pair_partner("200-3"), "200-1")

    def test_linefill_depends_on_how_far_west_the_tank_is(self):
        # SCADA lists only the segments east of the tank: 200-7 uses Bridge 5 -> dock, 100-16 the whole line.
        near = topo.route_linefill("BD1B", ["200-7"])
        mid = topo.route_linefill("BD1B", ["30-1"])
        far = topo.route_linefill("BD1B", ["100-16"])
        self.assertAlmostEqual(near, 647 + 58, places=0)
        self.assertAlmostEqual(mid, 415 + 647 + 58, places=0)
        self.assertAlmostEqual(far, 780 + 415 + 647 + 58, places=0)
        self.assertGreater(topo.route_linefill("SD1B_MAIN", ["100-14"]), 10_000)
        self.assertEqual(topo.route_linefill("NO_LINE", ["30-1", "30-2"]), 0)
        route = topo.route_description("BD1B", ["100-16"], "BD1", True)
        self.assertIn("Bridge 6", route["text"])
        self.assertIn("Barge Dock 1", route["text"])

    def test_lines_sharing_a_segment_name_are_told_apart_by_volume(self):
        generic = ["MANIFOLD 10 TO BRIDGE 6", "BRIDGE 6 TO MANIFOLD 5"]
        self.assertEqual(topo.classify_segments(generic, [489, 171]), "RAIL_RC")
        self.assertEqual(topo.classify_segments(generic, [487, 170]), "SD12_SEG")
        self.assertEqual(topo.classify_segments(["BRIDGE 6 TO MANIFOLD 5"], [281]), "SPINE_XFER")
        # A stray "NO LINE" row on an order that also used a real line no longer hides the line.
        self.assertEqual(bostco.classify_order_corridor(["NO LINE", "BD1B BRIDGE 5 TO END"], [0, 647]), "BD1B")
        self.assertEqual(bostco.classify_order_corridor(["NO LINE"], [0]), "NO_LINE")
        self.assertEqual(bostco.classify_order_corridor(["SD1B BRIDGE 5 TO END", "MANIFOLD 1 TO SPINE"]), "SD1B_MAIN")

    def test_portal_heading_is_a_dock_and_a_berth_not_a_pipe(self):
        self.assertEqual(topo.dock_and_berth("BARGE DOCK 1A", "BARDCK1A"), ("BD1", "A"))
        self.assertEqual(topo.dock_and_berth("BARGE DOCK 1B", "BARDCK1B"), ("BD1", "B"))
        self.assertEqual(topo.dock_and_berth("BARGE DOCK 3B", None), ("BD3", "B"))
        self.assertEqual(topo.dock_and_berth("SHIP DOCK 2", "SHIPDOCK2"), ("SD2", None))
        self.assertTrue(topo.line_serves_dock("BD1B", "BD1"))
        self.assertTrue(topo.line_serves_dock("SD12_SEG", "SD2"))
        self.assertFalse(topo.line_serves_dock("BD1A", "BD3"))
        # LSFO lines are 1A, 3A and the 12" ship line; the catalog gives the deck's strip times, not 36 h.
        by_id = bostco.CORRIDOR_BY_ID
        self.assertEqual({c for c, v in by_id.items() if v["service"] == "LSFO"}, {"BD1A", "BD3A", "SD12_SEG"})
        self.assertEqual(by_id["SD1B_MAIN"]["strip_hours_range"], [4.0, 6.0])
        self.assertEqual(by_id["BD1A"]["strip_hours_range"], [3.0, 4.0])
        self.assertEqual(by_id["BD1A"]["stripper"], "C")
        self.assertEqual(by_id["SD2A_MAIN"]["stripper"], "AB")
        self.assertTrue(all(v["strip_hours_default"] <= 6.0 for v in by_id.values()))
        self.assertIn("BD2B", by_id)

    def test_planning_rate_comes_from_dock_log_visits_of_similar_size(self):
        from types import SimpleNamespace

        def visit(dock_id, direction, bbls, hours):
            return {"dock_id": dock_id, "kind": topo.DOCKS[dock_id]["kind"], "direction": direction, "bbls": bbls, "hours": hours}

        ds = SimpleNamespace(dock_rate_obs=[
            visit("SD1", "load", 15000, 64.0),     # small parcels crawl: 234 bbl/hr over the whole visit
            visit("SD1", "load", 42000, 68.0),
            visit("SD1", "load", 47000, 35.0),
            visit("SD1", "load", 72000, 32.0),
            visit("SD2", "load", 64000, 51.0),
            visit("SD2", "load", 108000, 32.0),
            visit("BD1", "load", 15000, 7.5),
            visit("BD1", "load", 16000, 8.0),
            visit("BD2", "discharge", 45000, 15.0),
        ])
        sd1, bd1 = bostco.CORRIDOR_BY_ID["SD1B_MAIN"], bostco.CORRIDOR_BY_ID["BD1A"]
        # 45 kb at Ship Dock 1: three visits of similar size at that dock (42, 47 and 72 kb).
        rate, basis = bostco._observed_rate(ds, sd1, "SD1", "load", 45000)
        self.assertAlmostEqual(rate, round((42000 + 47000 + 72000) / (68.0 + 35.0 + 32.0)), places=0)
        self.assertIn("3 similar-size ship loads at Ship Dock 1", basis)
        # 120 kb: only one similar visit at Ship Dock 1, so every ship dock counts (72, 64 and 108 kb).
        rate, basis = bostco._observed_rate(ds, sd1, "SD1", "load", 120000)
        self.assertAlmostEqual(rate, round((72000 + 64000 + 108000) / (32.0 + 51.0 + 32.0)), places=0)
        self.assertIn("across the ship docks", basis)
        self.assertGreater(rate, 2000)   # not dragged down by the 15 kb parcel
        # 300 kb: nothing of similar size, so the two closest (108 and 72 kb), and the basis says so.
        rate, basis = bostco._observed_rate(ds, sd1, "SD1", "load", 300000)
        self.assertAlmostEqual(rate, round((108000 + 72000) / (32.0 + 32.0)), places=0)
        self.assertIn("closest-size", basis)
        # Barges are not mixed with ships, loads not with discharges, and one visit is not a basis.
        rate, basis = bostco._observed_rate(ds, bd1, "BD1", "load", 20000)
        self.assertAlmostEqual(rate, round(31000 / 15.5), places=0)
        self.assertIsNone(bostco._observed_rate(ds, bd1, "BD1", "discharge", 40000))
        self.assertIsNone(bostco._observed_rate(ds, bostco.CORRIDOR_BY_ID["RAIL_RC"], "RAIL", "discharge", 12000))
        # With the 12" LSFO line the ship dock may not be known yet: ship visits still apply.
        rate, _ = bostco._observed_rate(ds, bostco.CORRIDOR_BY_ID["SD12_SEG"], None, "load", 45000)
        self.assertGreater(rate, 1000)


class BostcoTerminalRulesTest(unittest.TestCase):
    def setUp(self):
        self._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        self._tmp = Path(tempfile.mkdtemp(prefix="fot_bostco_model_"))
        home = self._tmp / "home"
        cloud = self._tmp / "cloud"
        home.mkdir(parents=True, exist_ok=True)
        cloud.mkdir(parents=True, exist_ok=True)
        os.environ["FOT_HOME"] = str(home)
        os.environ["FOT_CLOUD_ROOT"] = str(cloud)
        os.environ["FOT_DB_PATH"] = str(home / "tracker.db")
        os.environ["FOT_TODAY"] = "2026-12-01"
        os.environ["FOT_NO_AUTO_BACKUP"] = "1"
        db.set_active_path(os.environ["FOT_DB_PATH"])
        with db.session() as conn:
            db.init_db(conn)

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self._tmp, ignore_errors=True)

    @staticmethod
    def _move(c, legs, **fields):
        body = {"location": "BOSTCO", "movement_type": "BARGE", **fields}
        res = c.post("/api/movements", json=body)
        assert res.status_code == 200, res.text
        mid = res.json()["id"]
        for tank_id, bbl in legs:
            r = c.post(f"/api/movements/{mid}/tank-legs", json={"tank_id": tank_id, "planned_bbl": bbl})
            assert r.status_code == 200, r.text
        return mid

    @staticmethod
    def _check(c, mid):
        return c.get(f"/api/movements/{mid}").json()["bostco_check"]

    @staticmethod
    def _rules(check, key="lockouts"):
        return {x["rule"] for x in check[key]}

    def test_one_pipe_one_movement_but_barges_can_share_a_dock(self):
        from app.api import app

        with TestClient(app) as c:
            # Two LSFO barges at Barge Dock 1 on the same day both need the LSFO-only line 1A: the second waits.
            first = self._move(c, [("30-1", -20000)], move_date="2026-12-10", transport="KIRBY 100",
                               berthed_at="2026-12-10T06:00")
            second = self._move(c, [("100-16", -30000)], move_date="2026-12-10", transport="KIRBY 200",
                                berthed_at="2026-12-10T09:00")
            # A high-sulphur barge at the same dock, same hours, uses line 1B: alongside, but no pipe clash.
            hsfo = self._move(c, [("100-14", -30000)], move_date="2026-12-10", transport="CBC 500",
                              berthed_at="2026-12-10T10:00")

            ex1, chk2, chk3 = self._check(c, first)["execution"], self._check(c, second), self._check(c, hsfo)
            self.assertEqual(ex1["corridor_id"], "BD1A")
            self.assertEqual(ex1["dock_id"], "BD1")
            self.assertEqual(chk2["execution"]["corridor_id"], "BD1A")
            self.assertEqual(chk3["execution"]["corridor_id"], "BD1B")
            self.assertEqual(self._rules(self._check(c, first)) & {"LINE_BUSY", "DOCK_FULL"}, set())
            busy = [x for x in chk2["lockouts"] if x["rule"] == "LINE_BUSY"]
            self.assertEqual(len(busy), 1)
            self.assertIn('16" line 1A', busy[0]["title"])
            self.assertIn("3A at Barge Dock 3", busy[0]["detail"])
            self.assertEqual(self._rules(chk3) & {"LINE_BUSY", "DOCK_FULL"}, set())
            for chk in (chk2, chk3):
                self.assertNotIn("BD1_SELF_QUEUE", self._rules(chk))

            # Route, line-fill and strip follow the tank's position and the deck, not a flat 36 h.
            self.assertAlmostEqual(ex1["linefill_bbl"], 415 + 632 + 60, places=0)
            self.assertAlmostEqual(chk2["execution"]["linefill_bbl"], 779 + 415 + 632 + 60, places=0)
            self.assertEqual(ex1["strip_nominal_hours"], 3.5)
            self.assertIn("Bridge 5", ex1["route_text"])
            self.assertEqual(ex1["direction"], "load")
            self.assertLessEqual(ex1["est_rate_bbl_hr"], 5000)
            self.assertTrue(ex1["rate_basis"])
            self.assertEqual(ex1["window_end"], ex1["strip_end"])

            # Both LSFO strips need stripper C: the second queues behind the first if they finish together.
            third = self._move(c, [("200-3", -20000)], move_date="2026-12-17", transport="KIRBY 300", corridor_id="BD3A",
                               commenced_at="2026-12-17T08:00", completed_at="2026-12-17T14:00")
            fourth = self._move(c, [("30-2", -15000)], move_date="2026-12-17", transport="KIRBY 400", corridor_id="SD12_SEG",
                                movement_type="VESSEL", commenced_at="2026-12-17T09:00", completed_at="2026-12-17T15:00")
            ex3, chk4 = self._check(c, third)["execution"], self._check(c, fourth)
            self.assertEqual(ex3["strip_wait_hours"], 0.0)
            self.assertEqual(ex3["strip_end"], "2026-12-17T17:30")
            self.assertEqual(chk4["execution"]["stripper"], "C")
            self.assertEqual(chk4["execution"]["strip_wait_hours"], 2.5)
            self.assertEqual(chk4["execution"]["strip_end"], "2026-12-17T21:00")
            self.assertIn("STRIP_QUEUE", self._rules(chk4, "advisories"))
            self.assertNotIn("STRIP_QUEUE", self._rules(chk4))   # context, not an alert

            # Placeholders with no tank and no line chosen only have a guessed line: no "line busy" between them.
            placeholders = []
            for _ in range(2):
                mid = self._move(c, [], move_date="2026-12-21", transport="TBN")
                r = c.post(f"/api/movements/{mid}/deals", json={
                    "side": "BUY", "counterparty": "Seller", "grade": "HSFO", "contract_qty": 45, "contract_unit": "KB",
                })
                self.assertEqual(r.status_code, 200, r.text)
                placeholders.append(mid)
            for mid in placeholders:
                chk = self._check(c, mid)
                self.assertTrue(chk["execution"]["corridor_inferred"])
                self.assertGreater(chk["execution"]["gross_bbl"], 0)
                self.assertNotIn("LINE_BUSY", self._rules(chk))

    def test_rail_no_longer_locks_out_dock_lines_but_cannot_reach_area_1(self):
        from app.api import app

        with TestClient(app) as c:
            rail = self._move(c, [("30-1", 12000)], move_date="2026-12-09", movement_type="RAIL",
                              description="Whytecliff railcars", commenced_at="2026-12-09T08:00")
            ship = self._move(c, [("100-14", -150000)], move_date="2026-12-09", movement_type="VESSEL",
                              transport="MT ECOFUTURE", berthed_at="2026-12-09T06:00")
            xfer = self._move(c, [("100-16", -20000), ("200-3", 20000)], move_date="2026-12-09",
                              movement_type="TANK TRANSFER", description="100-16 to 200-3", commenced_at="2026-12-09T07:00")
            for mid in (rail, ship, xfer):
                rules = self._rules(self._check(c, mid))
                self.assertNotIn("RAIL_HEADER_LOCKOUT", rules)
                self.assertNotIn("LINE_BUSY", rules)
            self.assertEqual(self._check(c, xfer)["execution"]["route_text"],
                             "100-16 (M7) to 200-3 (M1) via Bridge 6, Bridge 5, Bridge 4")
            rail_chk = self._check(c, rail)
            self.assertEqual(rail_chk["execution"]["rail_cars_est"], 18)   # 12,000 bbl at about 650 bbl a car
            self.assertEqual(rail_chk["execution"]["corridor_id"], "RAIL_RC")
            self.assertEqual(rail_chk["execution"]["dock_id"], "RAIL")
            self.assertEqual({g["key"] for g in rail_chk["gates"]}, {"order", "h2s", "spots"})
            self.assertEqual(self._check(c, ship)["execution"]["corridor_id"], "SD1B_MAIN")
            self.assertEqual(self._check(c, ship)["execution"]["strip_nominal_hours"], 5.0)

            bad_rail = self._move(c, [("200-3", 12000)], move_date="2026-12-11", movement_type="RAIL",
                                  description="Railcars into 200-3")
            bad = [x for x in self._check(c, bad_rail)["lockouts"] if x["rule"] == "RAIL_AREA1"]
            self.assertEqual(len(bad), 1)
            self.assertEqual(bad[0]["severity"], "danger")

            # Two transfers on the segmented transfer line only clash where their sections overlap.
            west = self._move(c, [("100-14", -8000), ("100-16", 8000)], move_date="2026-12-14",
                              movement_type="TANK TRANSFER", description="100-14 to 100-16", commenced_at="2026-12-14T08:00")
            east = self._move(c, [("200-7", -8000), ("200-3", 8000)], move_date="2026-12-14",
                              movement_type="TANK TRANSFER", description="200-7 to 200-3", commenced_at="2026-12-14T08:30")
            through = self._move(c, [("30-1", -8000), ("200-3", 8000)], move_date="2026-12-14",
                                 movement_type="TANK TRANSFER", description="30-1 to 200-3", commenced_at="2026-12-14T09:00")
            self.assertNotIn("LINE_BUSY", self._rules(self._check(c, west)))
            self.assertNotIn("LINE_BUSY", self._rules(self._check(c, east)))
            self.assertIn("LINE_BUSY", self._rules(self._check(c, through)))   # crosses the 200-7 -> 200-3 section

    def test_settling_segregation_pairs_and_ship_fit(self):
        from app.api import app

        with TestClient(app) as c:
            # A tank that has just received settles 4 h after its line strip before it can ship.
            receipt = self._move(c, [("200-3", 60000)], move_date="2026-12-08", transport="MMLP 327/328",
                                 commenced_at="2026-12-08T06:00", completed_at="2026-12-08T20:00")
            load = self._move(c, [("200-3", -40000)], move_date="2026-12-08", transport="KIRBY 900",
                              corridor_id="BD3A", commenced_at="2026-12-08T22:00")
            r_ex = self._check(c, receipt)["execution"]
            self.assertEqual(r_ex["direction"], "discharge")
            self.assertEqual(r_ex["settle_hours"], 4.0)
            self.assertEqual(r_ex["tank_ready"], "2026-12-09T03:30")   # 20:00 + 3.5 h strip + 4 h settling
            settling = [x for x in self._check(c, load)["lockouts"] if x["rule"] == "TANK_SETTLING"]
            self.assertEqual(len(settling), 1)
            self.assertIn("200-3", settling[0]["title"])
            gates = {g["key"]: g for g in self._check(c, receipt)["gates"]}
            self.assertEqual(gates, {})   # already pumped: nothing left to clear before arrival

            # High-sulphur product on an LSFO-only line.
            wrong_line = self._move(c, [("200-7", -30000)], move_date="2026-12-12", transport="CBC 700", corridor_id="BD1A")
            self.assertIn("LSFO_LINE_SEGREGATION", self._rules(self._check(c, wrong_line)))
            # The same barge with no line chosen is put on a general-service line by default.
            auto_line = self._move(c, [("200-7", -30000)], move_date="2026-12-13", transport="CBC 800")
            auto_chk = self._check(c, auto_line)
            self.assertNotIn(auto_chk["execution"]["corridor_id"], topo.LSFO_DEDICATED)
            self.assertNotIn("LSFO_LINE_SEGREGATION", self._rules(auto_chk))
            # 200-7 is paired with another customer's 200-5: planning assumes one cargo pump.
            self.assertIn("PAIR_THIRD_PARTY", self._rules(auto_chk, "advisories"))
            self.assertLessEqual(auto_chk["execution"]["est_rate_bbl_hr"], 5000)   # barge dock limit

            # 30-1 and 30-2 are both ours and share one strip pump.
            a = self._move(c, [("30-1", -15000)], move_date="2026-12-15", transport="KIRBY 11", corridor_id="BD1A",
                           commenced_at="2026-12-15T06:00", completed_at="2026-12-15T12:00")
            b = self._move(c, [("30-2", -15000)], move_date="2026-12-15", transport="KIRBY 12", corridor_id="BD3A",
                           commenced_at="2026-12-15T06:30")
            self.assertTrue(self._check(c, a)["execution"]["strip_is_actual"] is False)
            # The cost is at most one strip time, so it is shown as context on the movement, not as an alert.
            pair_notes = self._rules(self._check(c, b), "advisories") | self._rules(self._check(c, a), "advisories")
            self.assertIn("PAIR_STRIP_PUMP", pair_notes)
            self.assertNotIn("PAIR_STRIP_PUMP", self._rules(self._check(c, b)) | self._rules(self._check(c, a)))

            # Ship fit: Ship Dock 1 is restricted to 870' x 140'; Ship Dock 2 takes 900' x 165'.
            ship = self._move(c, [("100-14", -120000)], move_date="2026-12-20", movement_type="VESSEL",
                              transport="MT LONG SHIP", corridor_id="SD1B_MAIN")
            gates = {g["key"]: g for g in self._check(c, ship)["gates"]}
            self.assertEqual(gates["fit"]["status"], "todo")
            self.assertEqual(gates["order"]["status"], "todo")
            self.assertNotIn("h2s", gates)   # outbound: no inbound COA gate
            res = c.put(f"/api/movements/{ship}", json={"vessel_loa_ft": 885, "vessel_beam_ft": 145, "t4_number": "T4-99"})
            self.assertEqual(res.status_code, 200, res.text)
            chk = self._check(c, ship)
            fit = [x for x in chk["lockouts"] if x["rule"] == "VESSEL_FIT"]
            self.assertEqual(len(fit), 1)
            self.assertEqual(fit[0]["severity"], "danger")
            self.assertIn("Ship Dock 2", fit[0]["detail"])
            gates = {g["key"]: g for g in chk["gates"]}
            self.assertEqual(gates["fit"]["status"], "danger")
            self.assertEqual(gates["order"]["status"], "ok")
            c.put(f"/api/movements/{ship}", json={"corridor_id": "SD2A_MAIN"})
            chk = self._check(c, ship)
            self.assertNotIn("VESSEL_FIT", self._rules(chk))
            self.assertEqual({g["key"]: g["status"] for g in chk["gates"]}["fit"], "ok")

            # Inbound barge: COA vapour H2S and fleeting are gates before BOSTCO calls it in.
            inbound = self._move(c, [("100-16", 40000)], move_date="2026-12-22", transport="GM 1015")
            gates = {g["key"]: g["status"] for g in self._check(c, inbound)["gates"]}
            self.assertEqual(gates, {"order": "todo", "h2s": "todo", "fleet": "todo"})

            ov = c.get("/api/terminal/overview?horizon_days=30&past_days=7").json()
            self.assertEqual(ov["topology"]["tank_manifold"]["200-3"], "M1")
            self.assertEqual(ov["topology"]["docks"]["SD1"]["max_loa_ft"], 870)
            g_ship = next(g for g in ov["gantt_movements"] if g["id"] == ship)
            self.assertEqual(g_ship["vessel_loa_ft"], 885)
            self.assertTrue(g_ship["gates"])
            self.assertIn("advisories", g_ship)
            self.assertFalse(any(a["rule"] in ("BD1_SELF_QUEUE", "RAIL_HEADER_LOCKOUT", "SHIP_STRIP_OVERLAP")
                                 for a in ov["active_alerts"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
