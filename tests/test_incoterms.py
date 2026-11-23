"""Incoterms 2020 across deal legs, checklists, To Do, recap parsing and list upgrades.

All fixtures are made up and run against a temporary directory; the live database and OneDrive are untouched.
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

from app import config, db, intake, lists  # noqa: E402
from app.constants import INCOTERM_INFO, INCOTERMS, SEA_INCOTERMS, SEA_TO_ANY_INCOTERM  # noqa: E402
from app.mailread import Message  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
TODAY = "2026-11-16"
ALL_11 = ("FOB", "DAP", "CFR", "CIF", "DDP", "FCA", "CPT", "CIP", "DPU", "FAS", "EXW")


class IncotermsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_inco_"))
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

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        db._active_path = cls.saved_db
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_1_meta_exposes_all_11_incoterms_2020_plus_na(self):
        with self.TestClient(self.app) as c:
            meta = c.get("/api/meta").json()
            self.assertEqual(meta["incoterms"], list(ALL_11) + ["N/A"])
            self.assertEqual(set(INCOTERMS), set(INCOTERM_INFO))
            for code in ALL_11:
                info = meta["incoterm_info"][code]
                self.assertTrue(info["name"] and info["rule"], code)
                self.assertEqual(info["mode"], "sea" if code in SEA_INCOTERMS else "any", code)

    def test_2_every_incoterm_assigns_transport_t4_coa_insurance_and_customs_roles(self):
        with self.TestClient(self.app) as c:
            # Origin / buyer-carriage terms: buyer nominates transport; seller handles terminal & COA.
            for inco in ("FOB", "FAS", "FCA", "EXW"):
                mode = "BARGE" if inco in SEA_INCOTERMS else "RAIL"
                sell = c.post("/api/movements", json={
                    "move_date": "2026-11-22", "window_start": "2026-11-21", "movement_type": mode,
                    "location": "BOSTCO", "description": f"Made-up {inco} sale"}).json()
                sell = c.post(f"/api/movements/{sell['id']}/deals", json={
                    "side": "SELL", "counterparty": "Buyer Co", "grade": "LSFO", "incoterm": inco,
                    "contract_qty": 30, "contract_unit": "KB", "is_platts_window": inco != "EXW"}).json()
                rem = sell["reminders"][0]
                by_key = {it["key"]: it for it in rem["items"]}
                self.assertEqual(by_key["transport"]["by"], "them", inco)
                self.assertEqual(by_key["coa"]["by"], "us", inco)
                self.assertEqual(by_key["t4"]["by"], "us", inco)
                if inco != "EXW":
                    self.assertEqual(by_key["t4"]["due"], "2026-11-18", inco)  # 72h pre-laycan Platts window
                self.assertIsNone(rem["mode_note"], inco)

                buy = c.post("/api/movements", json={
                    "move_date": "2026-11-22", "window_start": "2026-11-21", "movement_type": mode,
                    "location": "BOSTCO", "description": f"Made-up {inco} buy"}).json()
                buy = c.post(f"/api/movements/{buy['id']}/deals", json={
                    "side": "BUY", "counterparty": "Seller Co", "grade": "LSFO", "incoterm": inco,
                    "contract_qty": 30, "contract_unit": "KB"}).json()
                by_key = {it["key"]: it for it in buy["reminders"][0]["items"]}
                self.assertEqual(by_key["transport"]["by"], "us", inco)
                self.assertEqual(by_key["coa"]["by"], "them", inco)
                c.delete(f"/api/movements/{sell['id']}")
                c.delete(f"/api/movements/{buy['id']}")

            # C-terms (CFR, CIF, CPT, CIP): seller books carriage, risk & quality pass at load/origin;
            # CIF requires Clause C insurance, CIP requires Clause A insurance.
            for inco in ("CFR", "CIF", "CPT", "CIP"):
                mode = "VESSEL" if inco in SEA_INCOTERMS else "RAIL"
                sell = c.post("/api/movements", json={
                    "move_date": "2026-11-23", "window_start": "2026-11-22", "movement_type": mode,
                    "location": "BOSTCO", "description": f"Made-up {inco} sale"}).json()
                sell = c.post(f"/api/movements/{sell['id']}/deals", json={
                    "side": "SELL", "counterparty": "Buyer Co", "grade": "HSFO", "incoterm": inco,
                    "contract_qty": 45, "contract_unit": "KB", "is_platts_window": True}).json()
                by_key = {it["key"]: it for it in sell["reminders"][0]["items"]}
                self.assertEqual(by_key["transport"]["by"], "us", inco)
                self.assertEqual(by_key["t4"]["by"], "us", inco)
                self.assertEqual(by_key["t4"]["due"], "2026-11-19", inco)
                self.assertEqual(by_key["coa"]["by"], "us", inco)
                todo_items = [x for x in c.get("/api/todo").json()["items"] if x["movement_id"] == sell["id"]]
                # Loadport inspector stays our job on C-term sales (not the buyer's!).
                insp = next(x for x in todo_items if x["key"] == "inspector")
                self.assertEqual(insp["by"], "us", inco)
                if inco in ("CIF", "CIP"):
                    clause = "Clause C" if inco == "CIF" else "Clause A"
                    self.assertIn(clause, by_key["insurance"]["text"])
                    self.assertFalse(by_key["insurance"]["ok"])
                    # Uploading the BOL satisfies the shipping/insurance document item automatically.
                    c.post("/api/documents/upload", data={"movement_id": str(sell["id"]), "doc_type": "BOL"},
                           files=[("files", (f"bol_{inco.lower()}.txt", f"made-up {inco} bol".encode(), "text/plain"))])
                    refreshed = c.get(f"/api/movements/{sell['id']}").json()
                    self.assertTrue(next(it for it in refreshed["reminders"][0]["items"] if it["key"] == "insurance")["ok"])
                else:
                    self.assertNotIn("insurance", by_key)

                buy = c.post("/api/movements", json={
                    "move_date": "2026-11-23", "window_start": "2026-11-22", "movement_type": mode,
                    "location": "BOSTCO", "description": f"Made-up {inco} buy"}).json()
                buy = c.post(f"/api/movements/{buy['id']}/deals", json={
                    "side": "BUY", "counterparty": "Seller Co", "grade": "HSFO", "incoterm": inco,
                    "contract_qty": 45, "contract_unit": "KB"}).json()
                by_key = {it["key"]: it for it in buy["reminders"][0]["items"]}
                self.assertEqual(by_key["transport"]["by"], "them", inco)
                self.assertEqual(by_key["coa"]["by"], "them", inco)
                self.assertEqual(by_key["t4"]["by"], "us", inco)
                self.assertEqual(by_key["inspector"]["by"], "us", inco)
                c.delete(f"/api/movements/{sell['id']}")
                c.delete(f"/api/movements/{buy['id']}")

            # D-terms (DAP, DPU, DDP): seller delivers & bears transit risk to destination.
            for inco in ("DAP", "DPU", "DDP"):
                sell = c.post("/api/movements", json={
                    "move_date": "2026-11-24", "window_start": "2026-11-23", "movement_type": "BARGE",
                    "location": "BOSTCO", "description": f"Made-up {inco} sale"}).json()
                sell = c.post(f"/api/movements/{sell['id']}/deals", json={
                    "side": "SELL", "counterparty": "Buyer Co", "grade": "LSFO", "incoterm": inco,
                    "contract_qty": 25, "contract_unit": "KB"}).json()
                by_key = {it["key"]: it for it in sell["reminders"][0]["items"]}
                self.assertEqual(by_key["transport"]["by"], "us", inco)
                self.assertEqual(by_key["inspector"]["by"], "them", inco)
                if inco == "DDP":
                    self.assertEqual(by_key["customs"]["by"], "us")
                    # Ticking the DDP customs line off on To Do leaves reminders untouched.
                    before_rem = sell["reminders"]
                    line = f"customs:leg{sell['deals'][0]['id']}"
                    c.post("/api/todo/done", json={"movement_id": sell["id"], "line": line})
                    self.assertEqual(c.get(f"/api/movements/{sell['id']}").json()["reminders"], before_rem)

                buy = c.post("/api/movements", json={
                    "move_date": "2026-11-24", "window_start": "2026-11-23", "movement_type": "BARGE",
                    "location": "BOSTCO", "description": f"Made-up {inco} buy"}).json()
                buy = c.post(f"/api/movements/{buy['id']}/deals", json={
                    "side": "BUY", "counterparty": "Seller Co", "grade": "LSFO", "incoterm": inco,
                    "contract_qty": 25, "contract_unit": "KB"}).json()
                by_key = {it["key"]: it for it in buy["reminders"][0]["items"]}
                self.assertEqual(by_key["transport"]["by"], "them", inco)
                self.assertEqual(by_key["t4"]["by"], "us", inco)
                self.assertEqual(by_key["inspector"]["by"], "us", inco)
                c.delete(f"/api/movements/{sell['id']}")
                c.delete(f"/api/movements/{buy['id']}")

    def test_3_sea_only_incoterms_on_rail_note_the_multimodal_counterpart_and_non_bostco_skips_t4(self):
        with self.TestClient(self.app) as c:
            m = c.post("/api/movements", json={
                "move_date": "2026-11-25", "movement_type": "RAIL", "location": "HOFTI",
                "description": "Made-up rail move"}).json()
            for inco, equiv in SEA_TO_ANY_INCOTERM.items():
                leg = c.post(f"/api/movements/{m['id']}/deals", json={
                    "side": "SELL", "counterparty": "Buyer Co", "grade": "LSFO", "incoterm": inco,
                    "contract_qty": 10, "contract_unit": "CARS"}).json()
                rem = leg["reminders"][0]
                self.assertIn(equiv, rem["mode_note"])
                self.assertNotIn("t4", {it["key"] for it in rem["items"]})  # HOFTI has no BOSTCO T4
                c.delete(f"/api/deals/{leg['deals'][0]['id']}")
            c.delete(f"/api/movements/{m['id']}")

    def test_4_recap_parser_reads_codes_titles_and_oil_shorthands(self):
        cases = [
            ("FOB BOSTCO Incoterms 2020", "FOB"),
            ("FAS Freeport, TX", "FAS"),
            ("CFR Houston, TX Incoterms® 2020", "CFR"),
            ("C&F Houston", "CFR"),
            ("CNF La Porte", "CFR"),
            ("Cost and Freight Houston", "CFR"),
            ("CIF Houston Incoterms® 2020", "CIF"),
            ("Cost, Insurance and Freight (CIF) Freeport", "CIF"),
            ("FCA Pasadena Rack", "FCA"),
            ("Free Carrier Deer Park", "FCA"),
            ("CPT Mt Airy", "CPT"),
            ("Carriage Paid To Rocky Point", "CPT"),
            ("CIP Houston", "CIP"),
            ("Carriage and Insurance Paid To BOSTCO", "CIP"),
            ("DAP BOSTCO", "DAP"),
            ("Delivered at Place Houston", "DAP"),
            ("DES Houston", "DAP"),
            ("DPU BOSTCO Terminal Incoterms® 2020", "DPU"),
            ("Delivered at Place Unloaded La Porte", "DPU"),
            ("DAT Houston", "DPU"),
            ("DDP Buyer Facility", "DDP"),
            ("Delivered Duty Paid Port Arthur", "DDP"),
            ("EXW Seller Tank 12", "EXW"),
            ("Ex-Works Pasadena", "EXW"),
            ("Ex-Warehouse Deer Park", "EXW"),
        ]
        for raw, expected in cases:
            self.assertEqual(intake.parse_incoterm(raw), expected, raw)
        # If the desk added legacy DES in Settings, recaps keep DES verbatim instead of mapping to DAP.
        self.assertEqual(intake.parse_incoterm("DES Houston", extra=["DES"]), "DES")
        self.assertIsNone(intake.parse_incoterm("3 Working Days after ROI"))
        self.assertIsNone(intake.parse_incoterm("1-30 Days"))

        # Combined DELIVERY: <incoterm> <terminal> line with separate LAYCAN:
        body = "\n".join([
            "DATE: 14-Nov-26",
            "SELLER: Centalion Americas LLC",
            "BUYER: Northwind Trading US",
            "PRODUCT: LSFO",
            "QUANTITY: 45,000 BBL",
            "DELIVERY: CFR BOSTCO, La Porte TX Incoterms 2020",
            "LAYCAN: 20-22 Nov 2026",
        ])
        msg = Message(subject="SELLER CONFIRM", body=body, sender_email="broker@example.com",
                      sent=None, is_mail=True, attachments=[])
        r = intake.parse_recap(msg, known_counterparties=["Northwind"], today=date(2026, 11, 16))
        self.assertEqual((r.side, r.incoterm, r.location, r.window_start, r.window_end),
                         ("SELL", "CFR", "BOSTCO", date(2026, 11, 20), date(2026, 11, 22)))

    def test_5_previously_added_incoterm_now_built_in_is_not_duplicated(self):
        with db.session() as conn:
            conn.execute("INSERT INTO list_entries (list, value) VALUES ('incoterms', 'CFR')")
            try:
                vals = lists.values(conn, "incoterms")
                self.assertEqual(vals.count("CFR"), 1)
                self.assertNotIn("CFR", lists.added(conn)["incoterms"])
            finally:
                conn.execute("DELETE FROM list_entries WHERE list = 'incoterms' AND value = 'CFR'")


if __name__ == "__main__":
    unittest.main(verbosity=2)
