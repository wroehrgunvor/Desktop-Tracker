"""Tests for Schema 17 BOSTCO & cross-terminal delay tracking:
- Schema 16 -> 17 additive upgrade
- Auto-extraction of T4 & inspector time-log operational milestones + pauses
- Predecessor, net working ullage & TSA H2S / notice guardrails (line, dock, stripper and tank-pair rules live in
  test_bostco_terminal_model.py)
- Kinder Morgan Line Segment CSV deduplication, idle-gap & out-of-sequence audit, and auto-matching
- Monthly 1x Nominal Shell Prepaid Throughput (counting receipts + inbound internal tank transfers)
- Cross-terminal movement_delays CRUD, historical post-mortem seeding, and unlocked .xlsx evidence export.
"""
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from app import db, intake, mailread  # noqa: E402

ENV_KEYS = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")


SAMPLE_LINE_SEGMENT_CSV = """\ufeffDate,Line Segment,Volume,UOM,Container,Product,Alternative Product,Before Status,After Status,TERM_NBR,ORDER_NBR,ORDER_DTL_NBR,ORDER_SEQUENCE_NBR,Order,Tracked?,Gauge Link
11/24/2026 10:30,BRIDGE 4 TO END,361,BBL,,FUEL OIL,,EMPTY,EMPTY,024,153111,1,10,153111-10,Y,
11/24/2026 10:30,COASTGUARD VALVE TO SD1/2,212,BBL,,FUEL OIL,,EMPTY,EMPTY,024,153111,1,10,153111-10,Y,
11/27/2026 21:50,BD1B BRIDGE 5 TO END,647,BBL,,FUEL OIL,,EMPTY,EMPTY,024,153200,1,10,153200-10,Y,
11/28/2026 22:50,BRIDGE 5 TO MANIFOLD 3,230,BBL,,FUEL OIL,,EMPTY,EMPTY,024,153150,1,10,153150-10,Y,
11/28/2026 22:50,MANIFOLD 3 TO MANIFOLD 2,207,BBL,,FUEL OIL,,EMPTY,EMPTY,024,153150,1,10,153150-10,Y,
11/30/2026 17:40,NO LINE,0,BBL,30-1,FUEL OIL,,FULL,FULL,024,153302,1,10,153302-10,N,
"""


def _eml(subject: str, body: str, sender: str, sent: str = "Fri, 06 Nov 2026 08:24:00 -0600") -> bytes:
    m = EmailMessage()
    m["Subject"], m["From"], m["To"], m["Date"] = subject, sender, "desk@centalion.com", sent
    m.set_content(body)
    return m.as_bytes()


class BostcoDelaysIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        self._tmp = Path(tempfile.mkdtemp(prefix="fot_bostco_test_"))
        home = self._tmp / "home"
        cloud = self._tmp / "cloud"
        home.mkdir(parents=True, exist_ok=True)
        cloud.mkdir(parents=True, exist_ok=True)
        os.environ["FOT_HOME"] = str(home)
        os.environ["FOT_CLOUD_ROOT"] = str(cloud)
        os.environ["FOT_DB_PATH"] = str(home / "tracker.db")
        os.environ["FOT_TODAY"] = "2026-11-25"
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

    def test_schema_16_to_17_additive_upgrade(self):
        v16_path = self._tmp / "legacy_v16.db"
        conn = sqlite3.connect(str(v16_path))
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta (key, value) VALUES ('schema_version', '16');
            CREATE TABLE tanks (
                id TEXT PRIMARY KEY, grade TEXT NOT NULL, gross_safe_fill REAL NOT NULL,
                net_safe_fill REAL NOT NULL, min_circ REAL NOT NULL, critical_heel REAL,
                rate_in REAL, rate_out REAL, rate_strip REAL, sort_order INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO tanks VALUES ('200-3', 'LSFO', 191749, 186500, 31700, 3000, 24000, 12000, 5000, 0);
            INSERT INTO tanks VALUES ('200-7', 'HSFO', 192116, 186500, 32600, 3000, 24000, 12000, 5000, 1);
            CREATE TABLE movements (
                id INTEGER PRIMARY KEY, move_code TEXT UNIQUE, move_date TEXT NOT NULL,
                window_start TEXT, window_end TEXT, stage TEXT NOT NULL DEFAULT 'Booked',
                is_potential INTEGER NOT NULL DEFAULT 0, movement_type TEXT NOT NULL,
                location TEXT NOT NULL, description TEXT, transport TEXT, t4_number TEXT,
                linkage TEXT, inspector TEXT, notes TEXT, sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '', updated_by TEXT
            );
            INSERT INTO movements (id, move_code, move_date, movement_type, location, description)
            VALUES (1, 'FO-2611-001', '2026-11-20', 'BARGE', 'BOSTCO', 'Legacy barge');
            CREATE TABLE deal_legs (
                id INTEGER PRIMARY KEY, movement_id INTEGER NOT NULL, side TEXT NOT NULL,
                trade_number TEXT, counterparty TEXT, grade TEXT, incoterm TEXT,
                contract_qty REAL, contract_unit TEXT NOT NULL DEFAULT 'BBL', est_bbl_per_unit REAL,
                api_gravity REAL, is_platts_window INTEGER NOT NULL DEFAULT 0, platts_spec TEXT,
                api_slider INTEGER NOT NULL DEFAULT 0, visc_slider INTEGER NOT NULL DEFAULT 0,
                flash_slider INTEGER NOT NULL DEFAULT 0, term_stem TEXT, term_lifting_no INTEGER,
                term_month TEXT, sort_order INTEGER, notes TEXT
            );
            """
        )
        steps = db.pending_upgrades(conn)
        self.assertIn("bostco_delays_v17", steps)
        db.init_db(conn)
        self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
        t200_3 = dict(conn.execute("SELECT * FROM tanks WHERE id = '200-3'").fetchone())
        t200_7 = dict(conn.execute("SELECT * FROM tanks WHERE id = '200-7'").fetchone())
        self.assertEqual(t200_3["nominal_shell_bbl"], 200000.0)
        self.assertEqual(t200_3["is_active_lease"], 1)
        self.assertEqual(t200_7["is_active_lease"], 0)
        mv_cols = {r[1] for r in conn.execute("PRAGMA table_info(movements)")}
        self.assertTrue({"corridor_id", "tendered_at", "berthed_at", "line_cleared_at", "bostco_order_nbr"} <= mv_cols)
        conn.close()

    def test_intake_extracts_milestones_and_pauses(self):
        log_text = """TIME LOG
11/19/26 06:00 Barges Arrived at fleet
11/20/26 14:00 All fast at BD1A
11/20/26 16:30 Commenced Discharge into 100-16
11/21/26 02:00 Suspended discharge due to shore tank full
11/21/26 13:40 Resumed discharge into 200-3
11/21/26 20:30 Completed Discharge
11/22/26 02:30 Gauged closed shore tank 200-3
"""
        msg = mailread.Message(subject="Inspector Update", sender_email="ops@amspecgroup.com", body=log_text, is_mail=True)
        ms = intake.extract_milestones(msg, ["100-16", "200-3"])
        self.assertEqual(ms["tendered_at"], "2026-11-19T06:00")
        self.assertEqual(ms["berthed_at"], "2026-11-20T14:00")
        self.assertEqual(ms["commenced_at"], "2026-11-20T16:30")
        self.assertEqual(ms["completed_at"], "2026-11-21T20:30")
        self.assertEqual(ms["line_cleared_at"], "2026-11-22T02:30")
        self.assertAlmostEqual(ms["pause_hours"], 11.67, places=1)
        self.assertIn("shore tank full", ms["pause_reason"].lower())

    def test_guardrails_throughput_csv_and_delays_end_to_end(self):
        from app.api import app

        with TestClient(app) as c:
            # 1. Predecessor + BD1 self-queue + H2S guardrails on BOSTCO
            xfer = c.post("/api/movements", json={
                "move_date": "2026-11-27",
                "movement_type": "TANK TRANSFER",
                "location": "BOSTCO",
                "description": "30-1 to 200-3 spine transfer",
                "commenced_at": "2026-11-27T14:00",
                "completed_at": "2026-11-28T06:00",
                "line_cleared_at": "2026-11-28T10:00",
            }).json()
            c.post(f"/api/movements/{xfer['id']}/tank-legs", json={"tank_id": "30-1", "planned_bbl": -25000})
            c.post(f"/api/movements/{xfer['id']}/tank-legs", json={"tank_id": "200-3", "planned_bbl": 25000})

            barge = c.post("/api/movements", json={
                "move_date": "2026-11-27",
                "movement_type": "BARGE",
                "location": "BOSTCO",
                "transport": "MMLP 327/328",
                "depends_on_id": xfer["id"],
                "nominated_at": "2026-11-22T09:00",
                "terminal_cleared_at": "2026-11-27T09:00",
                "tendered_at": "2026-11-27T18:00",
            }).json()
            c.post(f"/api/movements/{barge['id']}/tank-legs", json={"tank_id": "200-3", "planned_bbl": 180000})

            # Add 7 ppm vapor H2S on delivery unit -> should produce TSA_H2S_COMPLIANT ('ok') + TSA_PROMPT_NOTICE_LAG ('warning' for 120h lag)
            unit = c.post(f"/api/movements/{barge['id']}/units", json={"unit_type": "BARGE", "name": "MMLP 327"}).json()["delivery_units"][0]
            c.put(f"/api/delivery-units/{unit['id']}", json={
                "specs": [{"key": "h2s_vapor", "label": "H2S (vapor)", "value": "7", "unit": "ppm"}],
            })

            detail = c.get(f"/api/movements/{barge['id']}").json()
            bc = detail["bostco_check"]
            self.assertEqual(bc["execution"]["notice_lag_hours"], 120.0)
            lockout_rules = {x["rule"] for x in bc["lockouts"]}
            tsa_rules = {x["rule"] for x in bc["tsa"]}
            self.assertIn("PREDECESSOR_OVERLAP", lockout_rules)
            self.assertIn("TSA_H2S_COMPLIANT", tsa_rules)
            self.assertIn("TSA_PROMPT_NOTICE_LAG", tsa_rules)

            # Raise vapor H2S to 18 ppm -> triggers mandatory scavenger warning + To Do item
            c.put(f"/api/delivery-units/{unit['id']}", json={
                "specs": [{"key": "h2s_vapor", "label": "H2S (vapor)", "value": "18", "unit": "ppm"}],
            })
            detail_18 = c.get(f"/api/movements/{barge['id']}").json()
            self.assertIn("TSA_H2S_TREATMENT", {x["rule"] for x in detail_18["bostco_check"]["tsa"]})
            todo_items = c.get("/api/todo").json()["items"]
            self.assertTrue(any(it["movement_id"] == barge["id"] and it["key"] == "bostco_tsa" for it in todo_items))

            # 2. Cross-terminal delay logging on non-BOSTCO movement (HOFTI)
            hofti = c.post("/api/movements", json={
                "move_date": "2026-11-26",
                "movement_type": "VESSEL",
                "location": "HOFTI",
                "transport": "MT OCEAN STAR",
                "tendered_at": "2026-11-25T06:00",
                "berthed_at": "2026-11-26T18:00",
            }).json()
            self.assertEqual(hofti["bostco_check"]["execution"]["berth_wait_hours"], 36.0)
            self.assertIsNone(hofti["bostco_check"]["execution"]["corridor_id"])  # BOSTCO corridors do not leak onto HOFTI

            d_res = c.post(f"/api/movements/{hofti['id']}/delays", json={
                "category": "weather",
                "lost_hours": 36.0,
                "cost_exposure_usd": 45000,
                "summary": "Houston Ship Channel fog closure delayed berthing at HOFTI",
            })
            self.assertEqual(d_res.status_code, 200, d_res.text)
            self.assertEqual(len(d_res.json()["movement"]["delays"]), 1)

            # 3. Import Kinder Morgan Line Segment CSV twice -> idempotent deduplication + idle gap & jump detection
            imp1 = c.post(
                "/api/bostco/line-segments/import",
                files=[("files", ("Line Segment.csv", SAMPLE_LINE_SEGMENT_CSV.encode("utf-8"), "text/csv"))],
            ).json()
            self.assertEqual((imp1["rows_inserted"], imp1["rows_skipped"]), (6, 0))
            imp2 = c.post(
                "/api/bostco/line-segments/import",
                files=[("files", ("Line Segment.csv", SAMPLE_LINE_SEGMENT_CSV.encode("utf-8"), "text/csv"))],
            ).json()
            self.assertEqual((imp2["rows_inserted"], imp2["rows_skipped"]), (0, 6))

            # 4. Verify /api/terminal/overview (Prepaid Throughput includes BOTH 180k receipt + 25k inbound transfer = 205k -> 5k excess @ $0.24 = $1,200)
            # Also verify local 30-1 <-> 30-2 transfer at Manifold 5 uses NO_LINE (0 bbl spine linefill), PTO peer_tanks extraction, & tank_days projection.
            m_local_30 = c.post("/api/movements", json={
                "move_date": "2026-11-28",
                "movement_type": "TANK TRANSFER",
                "location": "BOSTCO",
                "description": "Local M5 blend 30-1 -> 30-2",
            }).json()
            c.post(f"/api/movements/{m_local_30['id']}/tank-legs", json={"tank_id": "30-1", "planned_bbl": -5000})
            c.post(f"/api/movements/{m_local_30['id']}/tank-legs", json={"tank_id": "30-2", "planned_bbl": 5000})

            m_pto = c.post("/api/movements", json={
                "move_date": "2026-11-28",
                "movement_type": "TANK TRANSFER",
                "location": "BOSTCO",
                "description": "PTO outbound 100-16 -> 200-4",
            }).json()
            c.post(f"/api/movements/{m_pto['id']}/tank-legs", json={"tank_id": "100-16", "planned_bbl": -10000})

            ov = c.get("/api/terminal/overview?month=2026-11&horizon_days=30&past_days=30").json()
            self.assertIn("tank_days", ov)
            self.assertTrue(len(ov["tank_days"]) > 0)
            g_local = next(g for g in ov["gantt_movements"] if g["id"] == m_local_30["id"])
            self.assertEqual(g_local["execution"]["corridor_id"], "NO_LINE")
            self.assertEqual(g_local["execution"]["linefill_bbl"], 0)
            g_pto = next(g for g in ov["gantt_movements"] if g["id"] == m_pto["id"])
            self.assertIn("200-4", g_pto["peer_tanks"])
            orders = {o["order_nbr"]: o for o in ov["portal_orders"]}
            self.assertTrue(orders[153200]["is_idle_gap"])          # 83.3h idle gap from 11/24 10:30 to 11/27 21:50
            self.assertTrue(orders[153150]["out_of_sequence"])      # 153150 closed after 153200 (-50 orders)

            tp_200_3 = next(t for t in ov["throughput"]["tanks"] if t["tank_id"] == "200-3")
            self.assertEqual(tp_200_3["receipt_bbl"], 180000.0)
            self.assertEqual(tp_200_3["transfer_in_bbl"], 25000.0)
            self.assertEqual(tp_200_3["total_inbound_bbl"], 205000.0)
            self.assertEqual(tp_200_3["excess_bbl"], 5000.0)
            self.assertEqual(tp_200_3["excess_fee_usd"], 1200.0)

            # 5. Seed Nov 2026 postmortems idempotently & export Delay Evidence .xlsx
            seed1 = c.post("/api/bostco/seed-postmortems").json()
            self.assertEqual(seed1["inserted"], 11)
            seed2 = c.post("/api/bostco/seed-postmortems").json()
            self.assertEqual(seed2["inserted"], 0)

            xlsx_resp = c.get("/api/terminal/export.xlsx?month=2026-11")
            self.assertEqual(xlsx_resp.status_code, 200)
            wb = load_workbook(io.BytesIO(xlsx_resp.content))
            self.assertIn("Delay Ledger", wb.sheetnames)
            self.assertIn("Movement Milestones", wb.sheetnames)
            self.assertIn("BOSTCO Portal Audit", wb.sheetnames)
            self.assertIn("BOSTCO Throughput (2026-11)", wb.sheetnames)


if __name__ == "__main__":
    unittest.main(verbosity=2)
