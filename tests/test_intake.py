"""Reading emails into the schedule, the paperwork rule and the schema upgrade.

All emails here are made up to mirror the layouts the desk receives (one table cell per line,
"Label: value" recaps, PDF-style "LABEL value" lines, inspector time logs). No real email is stored
in the project. Everything runs in a temp folder; the real local DB and OneDrive are never touched.
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import backup, config, db, domain, intake, mailread, vault  # noqa: E402
from app.constants import DOC_TYPES, FINAL_REPORT, INSPECTOR_UPDATE, trade_core  # noqa: E402

TANKS = ["30-1", "30-2", "100-14", "100-16", "200-3", "200-7"]
ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")


def cells(*values) -> str:
    """A table as it comes out of an HTML email: one cell per line, blank lines between."""
    return "\n\n".join(values)


BROKER_RECAP = "B* 33990001\n\nFrom: Broker Person <broker@examplebrokers.com>\nSubject: SELLER CONFIRM\n\n" + cells(
    "Deal Recap", "DATE", "5-Nov-26", "BC#", "051126TEST1",
    "SELLER", "Gunvor USA, LLC\nTrader One", "BUYER", "Northwind Trading US Company\nTrader Two",
    "PRODUCT", "LSSR", "QUANTITY", "20,000", "BBL", "TOLERANCE", "+/- 5 %", "Seller's Option",
    "TERMS", "DAP", "LOCATION", "La Porte, TX", "TERMINAL", "BOSTCO", "LAYCAN", "12 Nov - 17 Nov, 2026",
    "PRICING BASIS", "ICE BRENT JAN27", "PRICING DATES", "16 Nov - 17 Nov, 2026",
    "QUANTITY", "Buyer's Shore Tank Up Gauge", "QUALITY", "Vessel/Barge composite prior to discharge",
    "PAYMENT TERMS", "3 Working Days after ROI")

PDF_RECAP = """DATE 12-Nov-26
BC# 121126TEST2
SELLER Centalion Americas LLC BUYER Northwind Trading US Company
SELLER COMMISSION 0.0500 USD/BBL
PRODUCT LSFO
QUANTITY 45,000 BBL
TOLERANCE +/-5% Buyer's Option
TERMS FOB
LOCATION La Porte, TX
TERMINAL BOSTCO
LAYCAN 14 Nov - 16 Nov, 2026
QUANTITY Seller's Shore Tank Down Gauge
PAYMENT TERMS 3 Working Days after ROI"""

TYPED_RECAP = """B* 33990002

From: Rail Seller <seller@railcoenterprises.com>
Sent: Friday, November 13, 2026 9:51 AM
Subject: Gunvor buys cutter

Please see recap below

Quantity: 9 railcars(~4725bbl)

Product: Light Cutter(120 pour max)

Pricing: PLATTS GC HSFO +$11bbl

Date: 11/13 closing avg

Delivery: 1-30 Days

Volume: Based off BOL weight

Payment Terms: 3 days after ROI
"""

T4_BODY = "Please see below nomination.\n\nFrom: noreply@transport4.com\n\n" + cells(
    "Nomination: KME-GUN-FUELOIL-119-PTO", "gun_tester",
    "Carrier", "Shipper", "Product", "Cycle", "Sequence", "SCD", "Batch Year", "Volume In", "Volume Out", "Units",
    "KME - Kinder Morgan", "GUN - Gunvor", "FUELOIL", "11", "1", "PTO - Single Term PTO", "2026", "45,000", "45,000",
    "Barrels", "Inspector 1", "INSPECTORATE(ITE)", "Batch Remark", "Centalion tank 200-7 to Northwind tank 200-4",
    "Legacy Batch Code: KME-GUN-FUELOIL-119-PTO", "2Nominated Events",
    "Event Type", "Quantity", "Units", "Terminal", "Container/Tank", "Priority", "Remark", "Tnk Sts",
    "Source", "45,000", "Barrels", "BOS-Bostco", "BOS", "GUN", "GUN", "200-7", "1", "Net barrel / Shore stop", "Conf",
    "Destination", "45,000", "Barrels", "BOS-Bostco", "BOS", "GUN", "GUN", "XXX", "2", "Northwind Tank 200-4", "Conf",
    "Report Created On: 11/6/2026 8:23:46 AM")

LOG_CELLS = "TIME LOG\n\n" + cells(
    "Date", "Time", "Description",
    "05-NOV-2026", "21:12", "Preliminary Inspection Completed", "22:42", "Load Commenced from 200-7 (HSFO)",
    "23:24", "Line Verification Completed (HSFO)",
    "06-NOV-2026", "17:24", "Load Completed from 200-7 (HSFO)", "19:12", "Load Commenced from 30-1 (VLSFO)",
    "07-NOV-2026", "00:36", "Load Completed from 30-1 (VLSFO)", "03:15", "Load Commenced from 150-4 (MGO)",
    "15:54", "Load Completed from 150-4 (MGO)", "20:54", "Final Inspection Completed (MGO)")

LOG_PDF = """Operation Events
9-Nov-2026 19:00 Gauged open shore tank S/T 200-7
9-Nov-2026 22:15 Commenced Line Displacement
9-Nov-2026 22:40 Resumed Pipeline - Tank to Tank Transfer
10-Nov-2026 03:25 Completed Pipeline- Tank to Tank Transfer
10-Nov-2026 07:25 Gauged closed shore tank 200-7"""

LOG_SLASH = """Unconfirmed Volumes:

11/4/26 1900 Barges Arrived

11/5/26 0100 Started loading

11/5/26 1030 Finished loading

11/5/26 1300 Released

Operations Manager
2330 Example Street, Kenner, La. 70062

From: Someone <someone@example.com>
Sent: Tuesday, October 27, 2026 2:44 PM

ETA: 10/30/2026
"""


def message(subject="", body="", sender="", sent=datetime(2026, 11, 13, 9, 0), attachments=(), is_mail=True):
    return mailread.Message(subject=subject, sender_email=sender, sent=sent, body=mailread.tidy(body),
                            attachments=[mailread.Attachment(name=n, preset_text=t) for n, t in attachments],
                            is_mail=is_mail)


def eml(subject, body, sender, sent="Fri, 13 Nov 2026 09:00:00 -0600") -> bytes:
    m = EmailMessage()
    m["Subject"], m["From"], m["To"], m["Date"] = subject, sender, "desk@centalion.com", sent
    m.set_content(body)
    return m.as_bytes()


class ParserTest(unittest.TestCase):
    def test_trade_core(self):
        self.assertEqual(trade_core("ZS261133177410"), "33177410")
        self.assertEqual(trade_core("33177410"), "33177410")
        self.assertIsNone(trade_core("ZS260922439.001"))

    def test_broker_recap_cell_per_line(self):
        r = intake.parse_recap(message("FW: SELLER CONFIRM Gunvor USA, LLC-Northwind - BC REF 051126TEST1", BROKER_RECAP),
                               known_counterparties=["Northwind", "Shell"])
        self.assertEqual((r.trade, r.ref, r.deal_date), ("33990001", "051126TEST1", date(2026, 11, 5)))
        self.assertEqual((r.side, r.counterparty), ("SELL", "Northwind"))
        self.assertEqual((r.product, r.grade), ("LSSR", "LSFO"))
        self.assertEqual((r.qty, r.unit, r.bbl), (20.0, "KB", 20000.0))  # first QUANTITY, not the gauge basis
        self.assertEqual((r.incoterm, r.location), ("DAP", "BOSTCO"))
        self.assertEqual((r.window_start, r.window_end), (date(2026, 11, 12), date(2026, 11, 17)))  # not pricing dates

    def test_recap_from_pdf_text_and_unknown_counterparty(self):
        m = message("RE: SELLER CONFIRM Centalion Americas LLC-Northwind", "Thanks, will revert.",
                    attachments=[("confirm.pdf", PDF_RECAP)])
        r = intake.parse_recap(m, known_counterparties=[])
        self.assertIsNone(r.trade)
        self.assertEqual((r.side, r.counterparty), ("SELL", "Northwind Trading US"))
        self.assertEqual((r.qty, r.unit, r.grade, r.incoterm), (45.0, "KB", "LSFO", "FOB"))
        self.assertEqual((r.window_start, r.window_end), (date(2026, 11, 14), date(2026, 11, 16)))

    def test_typed_recap_with_railcars(self):
        r = intake.parse_recap(message("FW: Gunvor buys cutter", TYPED_RECAP, sender="trader@gunvorgroup.com"),
                               known_counterparties=["Railco", "Shell"])
        self.assertEqual((r.trade, r.side, r.counterparty), ("33990002", "BUY", "Railco"))
        self.assertEqual((r.qty, r.unit, r.bbl_per_unit, r.bbl), (9.0, "CARS", 525.0, 4725.0))
        self.assertEqual(r.grade, "CUTTERSTOCK")
        self.assertIsNone(r.window_start)  # "1-30 Days" and "11/13 closing avg" are not a laycan
        self.assertIsNone(r.incoterm)

    def test_quantities_and_windows(self):
        self.assertEqual(intake.parse_quantity("45kb +/- 10%"), (45.0, "KB", None))
        self.assertEqual(intake.parse_quantity("7,000 MT"), (7000.0, "MT", None))
        self.assertEqual(intake.parse_quantity("600 bbl"), (600.0, "BBL", None))
        self.assertIsNone(intake.parse_quantity("Buyer's Shore Tank Up Gauge"))
        self.assertIsNone(intake.parse_quantity("3 days after ROI"))
        for text in ("12 Nov - 17 Nov, 2026", "12-17 Nov 2026", "Nov 12-17, 2026", "11/12 - 11/17", "12 to 17 November"):
            self.assertEqual(intake.parse_window(text, 2026), (date(2026, 11, 12), date(2026, 11, 17)), text)
        self.assertEqual(intake.parse_window("28 Dec - 3 Jan", 2026), (date(2026, 12, 28), date(2027, 1, 3)))
        self.assertIsNone(intake.parse_window("1-30 Days", 2026))

    def test_t4_nomination(self):
        t = intake.parse_t4(message("FW: T4 Nom KME-GUN-FUELOIL-119-PTO Ver 2.0 sent to gun_tester", T4_BODY), TANKS)
        self.assertEqual((t.number, t.version, t.volume), ("KME-GUN-FUELOIL-119-PTO", "2.0", 45000.0))
        self.assertEqual(t.header["SCD"], "PTO - Single Term PTO")
        self.assertEqual(t.inspector, "INSPECTORATE")
        self.assertEqual(t.remark, "Centalion tank 200-7 to Northwind tank 200-4")
        self.assertEqual(t.legs, {"200-7": -45000.0})  # the destination is another shipper's tank
        self.assertEqual([(e["type"], e["tank"], e["other"]) for e in t.events],
                         [("Source", "200-7", None), ("Destination", None, "Northwind Tank 200-4")])

    def test_time_logs(self):
        span = intake.operation_span(message(body=LOG_CELLS), TANKS)
        self.assertEqual((span.start, span.end), (datetime(2026, 11, 5, 22, 42), datetime(2026, 11, 7, 0, 36)))
        span = intake.operation_span(message(body="see attached", attachments=[("report.pdf", LOG_PDF)]), TANKS)
        self.assertEqual((span.start, span.end), (datetime(2026, 11, 9, 22, 40), datetime(2026, 11, 10, 3, 25)))
        span = intake.operation_span(message(body=LOG_SLASH), TANKS)
        self.assertEqual((span.start, span.end), (datetime(2026, 11, 5, 1, 0), datetime(2026, 11, 5, 10, 30)))
        self.assertIsNone(intake.operation_span(message(body="The transfer is expected to start PM on the 7th."), TANKS).end)

    def test_kind_detection_and_document_types(self):
        kind = lambda **kw: intake.detect(message(**kw), TANKS)  # noqa: E731
        self.assertEqual(kind(subject="FW: SELLER CONFIRM A-B - BC REF 1", body="hello"), "recap")
        self.assertEqual(kind(subject="FW: Gunvor buys cutter", body=TYPED_RECAP), "recap")
        self.assertEqual(kind(subject="T4 Nom KME-GUN-FUELOIL-119-PTO Ver 1.0", body=T4_BODY,
                              sender="noreply@transport4.com"), "t4")
        self.assertEqual(kind(subject="**FINAL REPORT** T4 Nom KME-GUN-FUELOIL-119-PTO", body=T4_BODY,
                              sender="x@bureauveritas.com"), "inspector")
        self.assertEqual(kind(subject="Re: **UPDATE** T4 Nom KME-GUN-FUELOIL-119-PTO", body=T4_BODY,
                              sender="x@bureauveritas.com"), "inspector")
        self.assertEqual(kind(subject="Re: T4 Nom KME-GUN-FUELOIL-119-PTO", body="Attendance confirmed.\n" + T4_BODY,
                              sender="x@bureauveritas.com"), "t4")
        self.assertEqual(kind(subject="003-26-00001 UPDATE: Barge Load Nomination", body=LOG_SLASH,
                              sender="ops@nmkresources.com"), "inspector")
        self.assertEqual(kind(subject="FW: schedule update", body=LOG_SLASH, sender="me@centalion.com"), "inspector")
        self.assertEqual(kind(subject="Lunch update", body="see you at noon", sender="me@centalion.com"), "unknown")
        self.assertEqual(kind(subject="COA 200-3", body="certificate of analysis", is_mail=False), "unknown")

        self.assertEqual(vault.guess_doc_type("__FINAL REPORT__ T4 Nom KME-GUN-FUELOIL-111-PTO  Ver 1_0.msg"), FINAL_REPORT)
        self.assertEqual(vault.guess_doc_type("KME-GUN-FUELOIL-111-PTO_200-7 to 200-4_FINAL REPRT_26-00524.pdf"), FINAL_REPORT)
        self.assertEqual(vault.guess_doc_type("003-26-00276 UPDATE_ Barge Load Nomination - 10_30_2026.msg"), INSPECTOR_UPDATE)
        self.assertEqual(vault.guess_doc_type("T4 Nom KME-GUN-FUELOIL-111-PTO Ver 1_0.msg"), "Nomination/T4")
        self.assertEqual(vault.guess_doc_type("COA update 200-3.pdf"), "COA")
        self.assertEqual(vault.guess_doc_type("FW_ SELLER CONFIRM Gunvor USA_ LLC-Shell.msg"), "Recap")

    def test_eml_is_read(self):
        folder = Path(tempfile.mkdtemp(prefix="fot_mail_"))
        try:
            path = folder / "recap.eml"
            path.write_bytes(eml("FW: Gunvor buys cutter", TYPED_RECAP, "Trader <trader@gunvorgroup.com>"))
            m = mailread.read(path)
            self.assertEqual((m.subject, m.sender_domain, m.sent.date()), ("FW: Gunvor buys cutter", "gunvorgroup.com",
                                                                           date(2026, 11, 13)))
            self.assertIn("Quantity: 9 railcars(~4725bbl)", m.body)
            self.assertIsNone(mailread.read(folder / "sheet.xlsx"))
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class IsolatedHome(unittest.TestCase):
    """Runs against its own temp home, whatever other test modules set in the environment."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_intake_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"), "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"), "FOT_TODAY": "2026-11-16", "FOT_NO_AUTO_BACKUP": "1",
        })
        cls.db_path = Path(os.environ["FOT_DB_PATH"])
        config.save_settings({"paperwork_since": "2026-11-01"})
        db.set_active_path(cls.db_path)

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        db._active_path = cls.saved_db
        shutil.rmtree(cls.tmp, ignore_errors=True)


OLD_DOC_TYPES = "('Recap','Nomination/T4','COA','NOR/SOF','BOL','COQ','Invoice','Other')"


def make_schema_1(path: Path) -> None:
    """A database as version 1 of the app left it: IOR / demurrage columns, the old document types."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    conn.executescript(f"""
        ALTER TABLE movements ADD COLUMN ior_file TEXT;
        ALTER TABLE movements ADD COLUMN demurrage_usd REAL;
        DROP TABLE documents;
        CREATE TABLE documents (
            id INTEGER PRIMARY KEY,
            movement_id INTEGER REFERENCES movements(id) ON DELETE SET NULL,
            doc_type TEXT NOT NULL DEFAULT 'Other' CHECK (doc_type IN {OLD_DOC_TYPES}),
            filename TEXT NOT NULL, rel_path TEXT NOT NULL, sha256 TEXT NOT NULL UNIQUE,
            added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')), notes TEXT);
        CREATE INDEX ix_documents_movement ON documents (movement_id);
        INSERT INTO movements (id, move_code, move_date, stage, movement_type, location, notes, ior_file, demurrage_usd)
            VALUES (1, 'FO-2611-001', '2026-11-03', 'Actualized', 'BARGE', 'MT AIRY', 'Imported', '003-26-00276', NULL),
                   (2, 'FO-2611-002', '2026-11-04', 'Booked', 'BARGE', 'BOSTCO', NULL, NULL, 1250.5),
                   (3, 'FO-2611-003', '2026-11-05', 'Booked', 'BARGE', 'BOSTCO', 'keep me', '  ', 0);
        INSERT INTO documents (id, movement_id, doc_type, filename, rel_path, sha256)
            VALUES (7, 1, 'COQ', 'coq.pdf', 'Documents/2026-11/FO-2611-001/coq.pdf', 'abc');
        UPDATE meta SET value = '1' WHERE key = 'schema_version';
    """)
    conn.commit()
    conn.close()


class UpgradeTest(IsolatedHome):
    def check_upgraded(self, conn):
        columns = {r[1] for r in conn.execute("PRAGMA table_info(movements)")}
        self.assertFalse({"ior_file", "demurrage_usd"} & columns)
        notes = {r["id"]: r["notes"] for r in conn.execute("SELECT id, notes FROM movements")}
        self.assertEqual(notes[1], "Imported\nInspector file #: 003-26-00276")
        self.assertEqual(notes[2], "Demurrage USD: 1,250.50")
        self.assertEqual(notes[3], "keep me")  # blank / zero values leave no trace
        doc = conn.execute("SELECT * FROM documents WHERE id = 7").fetchone()
        self.assertEqual((doc["movement_id"], doc["doc_type"], doc["sha256"]), (1, "COQ", "abc"))
        for doc_type in (INSPECTOR_UPDATE, FINAL_REPORT, "COQ"):  # the new types are accepted
            with conn:
                conn.execute("UPDATE documents SET doc_type = ? WHERE id = 7", (doc_type,))
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("UPDATE documents SET doc_type = 'Nonsense' WHERE id = 7")
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
        self.assertEqual(db.pending_upgrades(conn), [])

    def test_upgrade_keeps_values_and_takes_a_local_copy(self):
        path = self.tmp / "home" / "old.db"
        make_schema_1(path)
        conn = db.connect(path)
        self.assertEqual(db.pending_upgrades(conn), ["retired_fields", "document_types"])
        db.init_db(conn)
        self.check_upgraded(conn)
        copies = list((path.parent / "PreUpgrade").glob(f"old_before_schema{db.SCHEMA_VERSION}_*.db"))
        self.assertEqual(len(copies), 1)
        self.assertFalse(list((path.parent / "PreUpgrade").glob("*.tmp")))
        before = sqlite3.connect(copies[0])
        self.assertEqual(before.execute("SELECT ior_file FROM movements WHERE id = 1").fetchone()[0], "003-26-00276")
        before.close()
        db.init_db(conn)  # running again changes nothing and takes no second copy
        self.check_upgraded(conn)
        self.assertEqual(len(list((path.parent / "PreUpgrade").glob("*.db"))), 1)
        conn.close()

    def test_restoring_an_old_backup_upgrades_it(self):
        conn = db.connect()
        db.init_db(conn)
        conn.close()
        folder = Path(os.environ["FOT_CLOUD_ROOT"]) / "Backups"
        folder.mkdir(parents=True, exist_ok=True)
        make_schema_1(folder / "tracker_2026-11-01.db")
        engine = backup.BackupEngine(exporter=lambda: None)
        engine.restore("tracker_2026-11-01.db")
        with db.session() as live:
            self.check_upgraded(live)
            ds = domain.load(live)
            # The paperwork rule: linkage, actuals, and the inspector's final report — no IOR #, BOL or COQ.
            self.assertEqual(domain.paperwork_gaps(ds, ds.movements[1]), ["Linkage", FINAL_REPORT])
            with live:
                live.execute("UPDATE documents SET doc_type = ? WHERE id = 7", (FINAL_REPORT,))
            ds = domain.load(live)
        self.assertIn(FINAL_REPORT, DOC_TYPES)
        self.assertEqual(domain.paperwork_gaps(ds, ds.movements[1]), ["Linkage"])


class EmailFlowTest(IsolatedHome):
    """Upload an email, read it, apply the ticked changes — through the HTTP API."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        conn = db.connect()
        db.init_db(conn)
        conn.close()

    def upload(self, c, name, data, movement_id=None):
        form = {"movement_id": str(movement_id)} if movement_id else {}
        r = c.post("/api/documents/upload", data=form, files=[("files", (name, data, "message/rfc822"))])
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["results"][0]["document_id"]

    def test_recap_t4_and_final_report(self):
        from fastapi.testclient import TestClient
        from app.api import app

        with TestClient(app) as c:
            # A counterparty the desk already knows by a short name.
            old = c.post("/api/movements", json={"move_date": "2026-10-02", "movement_type": "BARGE"}).json()
            c.post(f"/api/movements/{old['id']}/deals", json={"side": "SELL", "counterparty": "Northwind",
                                                              "contract_qty": 10, "contract_unit": "KB"})

            # --- 1. recap for a deal that is not on the schedule: a pre-filled Booked movement
            doc = self.upload(c, "FW_ SELLER CONFIRM Gunvor USA_ LLC-Northwind - BC REF 051126TEST1.eml",
                              eml("FW: SELLER CONFIRM Gunvor USA, LLC-Northwind - BC REF 051126TEST1", BROKER_RECAP,
                                  "Trader <trader@gunvorgroup.com>"))
            p = c.get(f"/api/documents/{doc}/read").json()
            self.assertEqual((p["kind"], p["target"]["mode"], p["doc_type"]), ("recap", "new", "Recap"))
            self.assertEqual(p["new_movement"]["move_date"], "2026-11-12")
            self.assertIsNone(p["new_movement"]["movement_type"])
            self.assertEqual(p["new_movement"]["description"], "Centalion to Northwind 20kb LSSR Nov 12-17")
            self.assertEqual(c.get("/api/board").json()["unassigned_docs"], 1)  # reading wrote nothing
            r = c.post(f"/api/documents/{doc}/apply", json={"movement_id": "new", "kind": "recap", "changes": []})
            self.assertEqual(r.status_code, 422)  # the movement type cannot be guessed from a recap
            r = c.post(f"/api/documents/{doc}/apply", json={
                "movement_id": "new", "kind": "recap", "changes": [],
                "new_movement": {"move_date": "2026-11-12", "movement_type": "BARGE", "location": "BOSTCO"}}).json()
            self.assertTrue(r["created"])
            m = r["movement"]
            self.assertEqual((m["stage"], m["window_start"], m["window_end"]), ("Booked", "2026-11-12", "2026-11-17"))
            deal = m["deals"][0]
            self.assertEqual((deal["side"], deal["counterparty"], deal["trade_number"], deal["grade"], deal["incoterm"]),
                             ("SELL", "Northwind", "33990001", "LSFO", "DAP"))
            self.assertEqual((deal["contract_qty"], deal["contract_unit"], deal["bbl_equiv"]), (20.0, "KB", 20000.0))
            self.assertIn("BC# 051126TEST1", deal["notes"])
            filed = m["documents"][0]
            self.assertEqual(filed["doc_type"], "Recap")
            self.assertTrue(filed["rel_path"].startswith("Documents/2026-11/"))
            self.assertTrue((Path(os.environ["FOT_CLOUD_ROOT"]) / filed["rel_path"]).exists())
            sale_id = m["id"]

            # Dropping the same recap again finds the movement by its deal number and has nothing to add.
            again = c.get(f"/api/documents/{doc}/read").json()
            self.assertEqual((again["target"]["movement_id"], again["changes"], again["nothing_to_do"]), (sale_id, [], True))
            # The trade number later becomes ZS + YYMM + deal number; it is still the same deal.
            c.put(f"/api/deals/{deal['id']}", json={"trade_number": "ZS261133990001"})
            c.put(f"/api/documents/{filed['id']}", json={"movement_id": None})
            again = c.get(f"/api/documents/{doc}/read").json()
            self.assertEqual((again["target"]["mode"], again["target"]["movement_id"]), ("existing", sale_id))
            c.put(f"/api/documents/{filed['id']}", json={"movement_id": sale_id})

            # --- 2. typed recap against a rail movement that was scheduled with other numbers
            rail = c.post("/api/movements", json={"move_date": "2026-11-28", "movement_type": "RAIL",
                                                    "description": "Railco to Centalion - 11 Cars"}).json()
            rail = c.post(f"/api/movements/{rail['id']}/deals", json={
                "side": "BUY", "trade_number": "33990002", "counterparty": "Railco", "incoterm": "DAP",
                "contract_qty": 11, "contract_unit": "CARS"}).json()
            doc2 = self.upload(c, "FW_ Gunvor buys cutter.eml",
                               eml("FW: Gunvor buys cutter", TYPED_RECAP, "Trader <trader@gunvorgroup.com>"))
            p = c.get(f"/api/documents/{doc2}/read").json()
            self.assertEqual((p["target"]["mode"], p["target"]["movement_id"]), ("existing", rail["id"]))
            changes = {x["id"]: x for x in p["changes"]}
            self.assertEqual(set(changes), {"deal.grade", "deal.quantity"})
            self.assertEqual((changes["deal.quantity"]["from"], changes["deal.quantity"]["to"]),
                             ("11 cars (≈ 5,500 bbl)", "9 cars (≈ 4,725 bbl)"))
            r = c.post(f"/api/documents/{doc2}/apply", json={"movement_id": rail["id"], "kind": "recap",
                                                             "changes": ["deal.quantity"]}).json()
            leg = r["movement"]["deals"][0]
            self.assertEqual(r["applied"], ["Quantity"])
            self.assertEqual((leg["contract_qty"], leg["est_bbl_per_unit"], leg["bbl_equiv"]), (9.0, 525.0, 4725.0))
            self.assertIsNone(leg["grade"])  # unticked, so left alone
            self.assertEqual(r["movement"]["documents"][0]["doc_type"], "Recap")

            # --- 3. T4 nomination: T4 #, planned tank leg, inspector, stage Nominated
            pto = c.post("/api/movements", json={"move_date": "2026-11-05", "movement_type": "TANK TRANSFER",
                                                   "window_start": "2026-11-05", "window_end": "2026-11-07",
                                                   "description": "Centalion to Northwind Tank 200-4 45KB HSFO"}).json()
            c.post(f"/api/movements/{pto['id']}/deals", json={"side": "SELL", "counterparty": "Northwind", "grade": "HSFO",
                                                              "incoterm": "FOB", "contract_qty": 45, "contract_unit": "KB"})
            pto = c.post(f"/api/movements/{pto['id']}/tank-legs", json={"tank_id": "200-7", "planned_bbl": -40000}).json()
            pto = c.post(f"/api/movements/{pto['id']}/tank-legs", json={"tank_id": "100-14", "planned_bbl": -5000}).json()
            c.put(f"/api/movements/{pto['id']}", json={"stage": "Planned"})
            doc3 = self.upload(c, "T4 Nom KME-GUN-FUELOIL-119-PTO Ver 1_0.eml",
                               eml("T4 Nom KME-GUN-FUELOIL-119-PTO Ver 1.0 sent to gun_tester", T4_BODY,
                                   "noreply@transport4.com", "Fri, 06 Nov 2026 08:24:00 -0600"))
            p = c.get(f"/api/documents/{doc3}/read").json()
            self.assertEqual((p["kind"], p["target"]["mode"], p["allow_new"]), ("t4", "choose", False))
            self.assertEqual(p["candidates"][0]["movement_id"], pto["id"])
            self.assertEqual(c.post(f"/api/documents/{doc3}/apply", json={"kind": "t4", "changes": []}).status_code, 422)
            p = c.get(f"/api/documents/{doc3}/read?movement_id={pto['id']}").json()
            changes = {x["id"]: x for x in p["changes"]}
            self.assertEqual(set(changes), {"t4.number", "t4.leg.200-7", "t4.drop." + str(pto["tank_legs"][1]["id"]),
                                            "t4.inspector", "t4.stage"})
            self.assertFalse(changes["t4.drop." + str(pto["tank_legs"][1]["id"])]["checked"])
            ticked = [x["id"] for x in p["changes"] if x["checked"]]
            m = c.post(f"/api/documents/{doc3}/apply", json={"movement_id": pto["id"], "kind": "t4",
                                                             "changes": ticked}).json()["movement"]
            self.assertEqual((m["stage"], m["t4_number"], m["inspector"]), ("Nominated", "KME-GUN-FUELOIL-119-PTO", "INSPECTORATE"))
            self.assertEqual({leg["tank_id"]: leg["planned_bbl"] for leg in m["tank_legs"]}, {"200-7": -45000.0, "100-14": -5000.0})
            self.assertEqual(m["documents"][0]["doc_type"], "Nomination/T4")
            # Reading the nomination again finds the movement by its T4 # and has nothing left to tick.
            p = c.get(f"/api/documents/{doc3}/read").json()
            self.assertEqual((p["target"]["movement_id"], [x["id"] for x in p["changes"] if x["checked"]]), (pto["id"], []))

            # --- 4. inspector's final report: found by T4 #, dates the movement when the oil moved
            missing = next(x for x in c.get("/api/paperwork").json() if x["movement_id"] == pto["id"])["missing"]
            self.assertEqual(missing, ["Linkage", "Actual bbl", FINAL_REPORT])
            body = "Attached is the Confirmed Final Inspection Report.\n\n11/9/2026\n\n2215 Commenced Transfer\n\n" \
                   "11/10/2026\n\n0325 Completed Transfer\n\nBranch Manager\n16025 Example Blvd. Houston, TX 77015"
            doc4 = self.upload(c, "__FINAL REPORT__ T4 Nom KME-GUN-FUELOIL-119-PTO  Ver 1_0.eml",
                               eml("**FINAL REPORT** T4 Nom KME-GUN-FUELOIL-119-PTO  Ver 1.0", body,
                                   "Inspector <someone@bureauveritas.com>", "Wed, 11 Nov 2026 11:54:00 -0600"))
            p = c.get(f"/api/documents/{doc4}/read").json()
            self.assertEqual((p["kind"], p["doc_type"], p["target"]["movement_id"]), ("inspector", FINAL_REPORT, pto["id"]))
            self.assertEqual([(x["id"], x["from"], x["to"]) for x in p["changes"]],
                             [("date.move", "5 Nov", "10 Nov (completed 03:25)")])
            m = c.post(f"/api/documents/{doc4}/apply", json={"movement_id": pto["id"], "kind": "inspector",
                                                             "changes": ["date.move"]}).json()["movement"]
            self.assertEqual((m["move_date"], m["window_start"], m["window_end"]), ("2026-11-10", "2026-11-05", "2026-11-07"))
            self.assertIn(FINAL_REPORT, m["doc_types"])
            missing = next(x for x in c.get("/api/paperwork").json() if x["movement_id"] == pto["id"])["missing"]
            self.assertEqual(missing, ["Linkage", "Actual bbl"])
            done = [it for step in m["checklist"] if step["stage"] == "Actualized" for it in step["items"]]
            self.assertEqual([(it["label"], it["ok"]) for it in done],
                             [("Linkage confirmed", False), ("Inspector's final report on file", True)])
            self.assertFalse(any("ior" in k or "demurrage" in k for k in m))
            # Dated inside the operation now: reading it again proposes nothing.
            p = c.get(f"/api/documents/{doc4}/read").json()
            self.assertEqual((p["changes"], p["nothing_to_do"]), ([], True))

            # --- files that say nothing about the schedule are left alone
            doc5 = self.upload(c, "lunch.eml", eml("Lunch", "See you at noon", "A <a@example.com>"))
            p = c.get(f"/api/documents/{doc5}/read").json()
            self.assertEqual((p["readable"], p["kind"], p["changes"]), (True, "unknown", []))
            doc6 = self.upload(c, "tanks.xlsx", b"not really a workbook")
            self.assertFalse(c.get(f"/api/documents/{doc6}/read").json()["readable"])
            self.assertEqual(c.put(f"/api/movements/{pto['id']}", json={"ior_file": "x"}).status_code, 422)
            self.assertEqual(c.post("/api/export").status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
