"""Term Contracts workspace: manual contract CRUD, contract periods & tolerances, per-month target overrides,
nominated-quantity accounting with informational shore actuals, deal-to-deal volume shifts, splitting one movement
across two deals/months, scheduling & attaching liftings, and Schema 10 -> 11 database upgrades.

Runs entirely in an isolated temporary directory so the live database and OneDrive are never touched.
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, db  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
TODAY = "2026-11-16"


class TermContractsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_terms_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"),
            "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"),
            "FOT_TODAY": TODAY,
            "FOT_NO_AUTO_BACKUP": "1",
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

    def test_1_manual_crud_nominated_basis_and_per_month_targets(self):
        stem = "ZS261190000"
        with self.TestClient(self.app) as c:
            # 1. Create a manual term contract BEFORE any lifting exists
            r = c.post("/api/terms", json={
                "term_stem": stem,
                "side": "SELL",
                "counterparty": "Bunker One",
                "grade": "LSFO",
                "incoterm": "FOB",
                "monthly_qty": 90,
                "monthly_unit": "KB",
                "tolerance_pct": 5,
                "start_month": "2026-10",
                "end_month": "2026-12",
                "notes": "2x 45kb barges per month",
            })
            self.assertEqual(r.status_code, 200, r.text)
            created = r.json()
            self.assertEqual(created["term_stem"], stem)
            self.assertEqual(created["lifting_count"], 0)
            self.assertEqual(created["month"]["monthly_bbl"], 90000.0)
            self.assertEqual(created["month"]["remaining_bbl"], 90000.0)
            self.assertEqual(created["next_trade_number"], f"{stem}.001")

            # Duplicate creation is refused with 409; invalid period refused with 422
            self.assertEqual(c.post("/api/terms", json={"term_stem": stem}).status_code, 409)
            self.assertEqual(c.post("/api/terms", json={
                "term_stem": "ZS261190001", "start_month": "2026-12", "end_month": "2026-10",
            }).status_code, 422)

            # Outside start..end period (Sep 2026), no monthly obligation is assumed unless overridden
            sep = next(t for t in c.get("/api/terms?month=2026-09").json() if t["term_stem"] == stem)
            self.assertEqual((sep["month_detail"]["in_period"], sep["month"]["monthly_bbl"]), (False, None))

            # 2. Schedule two 45,000 bbl liftings against the 90,000 bbl contract
            m1 = c.post(f"/api/terms/{stem}/schedule", json={
                "move_date": "2026-11-05", "contract_qty": 45, "contract_unit": "KB",
            }).json()
            self.assertEqual(m1["deals"][0]["trade_number"], f"{stem}.001")
            self.assertEqual(m1["deals"][0]["term_lifting_no"], 1)

            # First lifting moves with shore actual of 44,820 bbl (within normal cargo outturn):
            # Term balance still counts the 45,000 bbl NOMINATED quantity, while surfacing actual_bbl alongside!
            c.post(f"/api/movements/{m1['id']}/tank-legs", json={
                "tank_id": "30-1", "planned_bbl": -45000, "actual_bbl": -44820,
            })
            c.put(f"/api/movements/{m1['id']}", json={"stage": "Actualized"})

            m2 = c.post(f"/api/terms/{stem}/schedule", json={
                "move_date": "2026-11-22", "contract_qty": 45, "contract_unit": "KB",
            }).json()
            self.assertEqual(m2["deals"][0]["trade_number"], f"{stem}.002")
            c.post(f"/api/movements/{m2['id']}/tank-legs", json={"tank_id": "200-3", "planned_bbl": -45000})

            nov = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem)
            self.assertEqual(nov["month"], {
                "month": "2026-11",
                "liftings": 2,
                "lifted_bbl": 45000.0,
                "scheduled_bbl": 45000.0,
                "monthly_bbl": 90000.0,
                "remaining_bbl": 0.0,
            })
            self.assertEqual(nov["liftings"][0]["actual_bbl"], 44820.0)
            self.assertEqual(nov["month_detail"]["within_tolerance"], True)

            # 3. Per-month target override: amend Nov to 110 KB without changing Dec's 90 KB baseline
            r = c.put(f"/api/terms/{stem}/months/2026-11", json={
                "target_qty": 110, "target_unit": "KB", "notes": "Agreed +20kb extra for Nov",
            })
            self.assertEqual(r.status_code, 200, r.text)
            nov = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem)
            dec = next(t for t in c.get("/api/terms?month=2026-12").json() if t["term_stem"] == stem)
            self.assertEqual((nov["month"]["monthly_bbl"], nov["month"]["remaining_bbl"], nov["month_detail"]["is_override"]),
                             (110000.0, 20000.0, True))
            self.assertEqual((dec["month"]["monthly_bbl"], dec["month_detail"]["is_override"]), (90000.0, False))

            # Clear Nov override -> reverts to 90 KB baseline
            c.put(f"/api/terms/{stem}/months/2026-11", json={"target_qty": "", "notes": ""})
            nov = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem)
            self.assertEqual((nov["month"]["monthly_bbl"], nov["month"]["remaining_bbl"]), (90000.0, 0.0))

            # 4. Shift volume between deals: #1 nominated down by 5 KB (40 KB), shifted onto #2 (50 KB)
            d1_id = m1["deals"][0]["id"]
            d2_id = m2["deals"][0]["id"]
            shift = c.post(f"/api/terms/{stem}/shift", json={
                "from_deal_id": d1_id,
                "to_deal_id": d2_id,
                "qty": 5,
                "unit": "KB",
                "adjust_planned_tank": True,
            })
            self.assertEqual(shift.status_code, 200, shift.text)
            nov = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem)
            self.assertEqual([(x["lifting_no"], x["contract_qty"]) for x in nov["liftings"]], [(1, 40.0), (2, 50.0)])
            self.assertEqual(nov["month"]["remaining_bbl"], 0.0)
            # Planned tank leg on un-gauged m2 moved from -45,000 to -50,000; gauged m1 actual stayed -44,820
            self.assertEqual(c.get(f"/api/movements/{m2['id']}").json()["tank_legs"][0]["planned_bbl"], -50000.0)
            self.assertEqual(c.get(f"/api/movements/{m1['id']}").json()["tank_legs"][0]["actual_bbl"], -44820.0)

            # Shift 8 KB from #2 onto a brand-new scheduled lifting (#3)
            shift_new = c.post(f"/api/terms/{stem}/shift", json={
                "from_deal_id": d2_id,
                "create_to": True,
                "new_move_date": "2026-11-28",
                "qty": 8,
                "unit": "KB",
                "adjust_planned_tank": True,
            })
            self.assertEqual(shift_new.status_code, 200, shift_new.text)
            nov = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem)
            self.assertEqual([(x["lifting_no"], x["contract_qty"]) for x in nov["liftings"]],
                             [(1, 40.0), (2, 42.0), (3, 8.0)])
            self.assertEqual(c.get(f"/api/movements/{m2['id']}").json()["tank_legs"][0]["planned_bbl"], -42000.0)

            # 5. Split one physical movement across two deals AND two quota months
            # Suppose m2 (42 KB on 22-Nov) puts 30 KB on #2 for Nov and splits 12 KB onto #4 for Dec!
            split = c.post(f"/api/deals/{d2_id}/split-term", json={
                "first_qty": 30,
                "first_term_month": "2026-11",
                "second_lifting_no": 4,
                "second_trade_number": f"{stem}.004",
                "second_term_month": "2026-12",
            })
            self.assertEqual(split.status_code, 200, split.text)
            m2_now = split.json()
            self.assertEqual([(d["trade_number"], d["contract_qty"], d["term_month"]) for d in m2_now["deals"]],
                             [(f"{stem}.002", 30.0, None), (f"{stem}.004", 12.0, "2026-12")])
            # Movement total commercial volume is still 42,000 bbl against -42,000 bbl tank leg -> balanced!
            self.assertNotIn("unbalanced", {w["code"] for w in m2_now["warnings"]})
            nov = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem)
            dec = next(t for t in c.get("/api/terms?month=2026-12").json() if t["term_stem"] == stem)
            # Nov now has 40 (#1) + 30 (#2) + 8 (#3) = 78 KB (12 KB left); Dec already has 12 KB (#4) scheduled!
            self.assertEqual((nov["month"]["remaining_bbl"], dec["month"]["scheduled_bbl"], dec["month"]["remaining_bbl"]),
                             (12000.0, 12000.0, 78000.0))

            # 6. Attach an existing unlinked movement, archive/restore, and delete/detach
            loose = c.post("/api/movements", json={
                "move_date": "2026-11-29", "movement_type": "BARGE", "location": "BOSTCO",
                "description": "Unnumbered Bunker One barge",
            }).json()
            loose = c.post(f"/api/movements/{loose['id']}/deals", json={
                "side": "SELL", "counterparty": "Bunker One", "grade": "LSFO", "contract_qty": 12, "contract_unit": "KB",
            }).json()
            att = c.post(f"/api/terms/{stem}/attach", json={
                "deal_id": loose["deals"][0]["id"],
                "assign_trade_number": True,
            })
            self.assertEqual(att.status_code, 200, att.text)
            self.assertEqual(att.json()["deals"][0]["trade_number"], f"{stem}.005")
            nov = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem)
            self.assertEqual(nov["month"]["remaining_bbl"], 0.0)

            # Archive hides from default /api/terms, shows with include_archived=true
            c.put(f"/api/terms/{stem}", json={"archived": True})
            self.assertFalse(any(t["term_stem"] == stem for t in c.get("/api/terms?month=2026-11").json()))
            self.assertTrue(any(t["term_stem"] == stem for t in c.get("/api/terms?month=2026-11&include_archived=true").json()))

            # Delete removes contract and detaches deal legs without deleting movements
            res = c.delete(f"/api/terms/{stem}").json()
            self.assertEqual(res["deleted"], stem)
            self.assertEqual(res["detached_legs"], 5)
            self.assertFalse(any(t["term_stem"] == stem for t in c.get("/api/terms?month=2026-11&include_archived=true").json()))
            # Movements and their trade numbers remain intact on the board
            self.assertEqual(c.get(f"/api/movements/{m1['id']}").json()["deals"][0]["trade_number"], f"{stem}.001")
            self.assertIsNone(c.get(f"/api/movements/{m1['id']}").json()["deals"][0]["term_stem"])

    def test_2_schema_10_database_upgrades_preserving_term_volumes(self):
        path = self.tmp / "schema10" / "tracker.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = db.connect(path)
        try:
            db.init_db(conn, safety_copy=False)
            # Revert term_contracts and deal_legs to exact Schema 10 shape
            conn.executescript("""
                DROP TABLE IF EXISTS term_months;
                DROP TABLE term_contracts;
                CREATE TABLE term_contracts (
                    term_stem TEXT PRIMARY KEY,
                    monthly_qty REAL NOT NULL,
                    monthly_unit TEXT NOT NULL DEFAULT 'KB' CHECK (monthly_unit IN ('BBL','KB','MT','CARS'))
                );
            """)
            conn.execute("ALTER TABLE deal_legs DROP COLUMN term_month")
            conn.execute("INSERT INTO term_contracts (term_stem, monthly_qty, monthly_unit) VALUES ('ZS260619454', 85, 'KB')")
            db.set_meta(conn, "schema_version", "10")
            conn.commit()

            self.assertEqual(db.pending_upgrades(conn), ["terms"])
            db.init_db(conn)
            self.assertEqual(db.pending_upgrades(conn), [])
            self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
            row = dict(conn.execute("SELECT * FROM term_contracts WHERE term_stem = 'ZS260619454'").fetchone())
            self.assertEqual((row["monthly_qty"], row["monthly_unit"], row["archived"]), (85.0, "KB", 0))
            # Nullable monthly_qty now works for newly added contracts without volumes yet
            conn.execute("INSERT INTO term_contracts (term_stem, side, counterparty) VALUES ('ZS261200001', 'BUY', 'PMI')")
            conn.commit()
        finally:
            conn.close()
        copies = list((path.parent / "PreUpgrade").glob(f"tracker_before_schema{db.SCHEMA_VERSION}_*.db"))
        self.assertEqual(len(copies), 1)

    def test_3_counterparty_grade_identity_upcoming_past_and_tolerance(self):
        from app import export_xlsx

        with self.TestClient(self.app) as c:
            # 1. Create contracts identified by Counterparty + Grade WITHOUT needing a deal #
            upcoming = c.post("/api/terms", json={
                "side": "SELL",
                "counterparty": "Shell",
                "grade": "HSFO",
                "incoterm": "FOB",
                "monthly_qty": 100,
                "monthly_unit": "KB",
                "tolerance_pct": 10,
                "start_month": "2027-01",
                "end_month": "2027-03",
                "month": "2026-11",
            }).json()
            self.assertFalse(upcoming["has_deal_stem"])
            self.assertIsNone(upcoming["display_stem"])
            self.assertEqual(upcoming["title"], "Shell · HSFO")
            self.assertEqual(upcoming["period_status"], "upcoming")
            self.assertIsNone(upcoming["next_trade_number"])

            # A second contract for the same Counterparty + Grade without a deal # gets its own clean internal key
            upcoming_q2 = c.post("/api/terms", json={
                "side": "SELL",
                "counterparty": "Shell",
                "grade": "HSFO",
                "monthly_qty": 100,
                "monthly_unit": "KB",
                "start_month": "2027-04",
                "end_month": "2027-06",
            }).json()
            self.assertNotEqual(upcoming["term_stem"], upcoming_q2["term_stem"])

            # Active contracts for sorting check: Counterparty (A->Z) then Grade (A->Z)
            a_lsfo = c.post("/api/terms", json={
                "side": "SELL", "counterparty": "Apex Marine", "grade": "LSFO",
                "monthly_qty": 90, "monthly_unit": "KB", "tolerance_pct": 5,
            }).json()
            a_hsfo = c.post("/api/terms", json={
                "side": "BUY", "counterparty": "Apex Marine", "grade": "HSFO",
                "monthly_qty": 60, "monthly_unit": "KB",
            }).json()
            z_lsfo = c.post("/api/terms", json={
                "side": "SELL", "counterparty": "Zephyr Bunkers", "grade": "LSFO",
                "monthly_qty": 50, "monthly_unit": "KB",
            }).json()

            # Past contract (ended before 2026-11) + historical unconfigured .NNN movement from 2026-06
            ended = c.post("/api/terms", json={
                "side": "SELL", "counterparty": "Old Buyer", "grade": "LSFO",
                "monthly_qty": 40, "monthly_unit": "KB", "start_month": "2026-07", "end_month": "2026-09",
            }).json()
            old_mov = c.post("/api/movements", json={
                "move_date": "2026-06-12", "movement_type": "BARGE", "location": "BOSTCO",
            }).json()
            c.post(f"/api/movements/{old_mov['id']}/deals", json={
                "side": "SELL", "trade_number": "ZS260612345.001", "counterparty": "Summer Co",
                "grade": "HSFO", "contract_qty": 30, "contract_unit": "KB",
            })

            nov_terms = c.get("/api/terms?month=2026-11").json()
            by_stem = {t["term_stem"]: t for t in nov_terms}
            self.assertEqual(by_stem[a_hsfo["term_stem"]]["period_status"], "active")
            self.assertEqual(by_stem[a_lsfo["term_stem"]]["period_status"], "active")
            self.assertEqual(by_stem[z_lsfo["term_stem"]]["period_status"], "active")
            self.assertEqual(by_stem[upcoming["term_stem"]]["period_status"], "upcoming")
            self.assertEqual(by_stem[ended["term_stem"]]["period_status"], "past")
            self.assertEqual(by_stem["ZS260612345"]["period_status"], "past")

            # Active contracts are ordered by Counterparty then Grade
            active_titles = [t["title"] for t in nov_terms if t["period_status"] == "active" and t["term_stem"] in {
                a_lsfo["term_stem"], a_hsfo["term_stem"], z_lsfo["term_stem"],
            }]
            self.assertEqual(active_titles, ["Apex Marine · HSFO", "Apex Marine · LSFO", "Zephyr Bunkers · LSFO"])

            # 2. Tolerance checks: 0 nominated is NOT satisfied; within ±5% under OR over IS satisfied; outside ±5% is NOT
            stem_tol = a_lsfo["term_stem"]
            self.assertFalse(by_stem[stem_tol]["month_detail"]["within_tolerance"])  # 0 nominated vs 90 KB

            # Schedule 87 KB (-3.3% underlift, within ±5% = ±4.5 KB) -> within_tolerance True!
            l1 = c.post(f"/api/terms/{stem_tol}/schedule", json={
                "move_date": "2026-11-10", "contract_qty": 45, "contract_unit": "KB",
            }).json()
            l2 = c.post(f"/api/terms/{stem_tol}/schedule", json={
                "move_date": "2026-11-24", "contract_qty": 42, "contract_unit": "KB",
            }).json()
            t_under = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem_tol)
            self.assertEqual(t_under["month"]["remaining_bbl"], 3000.0)
            self.assertTrue(t_under["month_detail"]["within_tolerance"])

            # Bump second lifting to 48 KB -> total 93 KB (+3.3% overlift, within ±5%) -> within_tolerance True!
            c.put(f"/api/deals/{l2['deals'][0]['id']}", json={"contract_qty": 48})
            t_over_ok = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem_tol)
            self.assertEqual(t_over_ok["month"]["remaining_bbl"], -3000.0)
            self.assertTrue(t_over_ok["month_detail"]["within_tolerance"])

            # Bump second lifting to 52 KB -> total 97 KB (+7.8% overlift, outside ±5%) -> within_tolerance False!
            c.put(f"/api/deals/{l2['deals'][0]['id']}", json={"contract_qty": 52})
            t_over_bad = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem_tol)
            self.assertFalse(t_over_bad["month_detail"]["within_tolerance"])

            # Return to 48 KB (93 KB total, within ±5%) and verify Excel export shows Satisfied (in tol.) and 0 Left bbl
            c.put(f"/api/deals/{l2['deals'][0]['id']}", json={"contract_qty": 48})
            with db.session() as conn:
                wb = export_xlsx.build_workbook(conn, today=date.fromisoformat(TODAY))
            ws = wb["Term Contracts"]
            rows = list(ws.iter_rows(values_only=True))
            self.assertEqual(rows[0][:5], ("Counterparty", "Grade", "Side", "Incoterm", "Status"))
            apex_row = next(r for r in rows[1:] if r[0] == "Apex Marine" and r[1] == "LSFO")
            self.assertEqual((apex_row[4], apex_row[12]), ("Satisfied (in tol.)", 0.0))
            # Past contracts are omitted from the Excel Term Contracts snapshot
            self.assertFalse(any(r[0] in ("Old Buyer", "Summer Co") for r in rows[1:]))

            # 3. Auto-promotion of auto-generated stem when a .NNN trade # is entered on a lifting,
            #    plus movement-level balance tolerance honoring the contract's ±10% tolerance!
            jan_lift = c.post(f"/api/terms/{upcoming['term_stem']}/schedule", json={
                "move_date": "2027-01-14", "term_month": "2027-01", "contract_qty": 50, "contract_unit": "KB",
            }).json()
            # Tank leg is -54,000 bbl vs 50,000 bbl deal (8% apart: >5% default BALANCE_TOL, but within ±10% contract tol!)
            c.post(f"/api/movements/{jan_lift['id']}/tank-legs", json={"tank_id": "200-1", "planned_bbl": -54000})
            jan_detail = c.get(f"/api/movements/{jan_lift['id']}").json()
            self.assertNotIn("unbalanced", {w["code"] for w in jan_detail["warnings"]})

            # Now enter the real .001 ETRM trade # -> contract promotes from TC-SHELL-HSFO to ZS270188888
            promoted = c.put(f"/api/deals/{jan_lift['deals'][0]['id']}", json={
                "trade_number": "ZS270188888.001",
            }).json()
            self.assertEqual(promoted["deals"][0]["term_stem"], "ZS270188888")
            jan_terms = c.get("/api/terms?month=2027-01").json()
            shell_jan = next(t for t in jan_terms if t["term_stem"] == "ZS270188888")
            self.assertTrue(shell_jan["has_deal_stem"])
            self.assertEqual(shell_jan["display_stem"], "ZS270188888")
            self.assertEqual(shell_jan["next_trade_number"], "ZS270188888.002")

            # Clean up created rows so test DB stays tidy
            for s in ("ZS270188888", upcoming_q2["term_stem"], stem_tol, a_hsfo["term_stem"],
                      z_lsfo["term_stem"], ended["term_stem"]):
                c.delete(f"/api/terms/{s}")
            for mid in (old_mov["id"], l1["id"], l2["id"], jan_lift["id"]):
                c.delete(f"/api/movements/{mid}")


    def test_4_comparison_window_on_long_terms_and_unquantified_quota(self):
        with self.TestClient(self.app) as c:
            stem = "ZS260888888"
            c.post("/api/terms", json={
                "term_stem": stem, "counterparty": "Window", "side": "BUY", "grade": "HSFO",
                "start_month": "2022-01", "end_month": "2030-12", "monthly_qty": 55, "monthly_unit": "KB",
            }).raise_for_status()
            move = c.post(f"/api/terms/{stem}/schedule", json={
                "move_date": "2026-12-02", "term_month": "2026-11", "contract_unit": "MT",
            }).json()
            term = next(t for t in c.get("/api/terms?month=2026-11").json() if t["term_stem"] == stem)
            months = {m["month"]: m for m in term["months_overview"]}
            for key in ("2026-09", "2026-10", "2026-11", "2026-12", "2027-01", "2027-02"):
                self.assertEqual(months[key]["monthly_bbl"], 55000)
                self.assertEqual(months[key]["missing_qty"], int(key == "2026-11"))
            self.assertEqual(term["parcel_factors"]["MT"], move["deals"][0]["est_bbl_per_unit"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
