"""Settings -> Lists: the desk's own locations, inspection companies, movement types, grades, incoterms and
document types. Everything runs in a temp folder; the real local DB, settings and OneDrive are never touched.
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, domain, intake, lists  # noqa: E402
from app.constants import DOC_TYPES, GRADES, INCOTERMS, INSPECTORS, LOCATIONS, MOVEMENT_TYPES  # noqa: E402

ENV = ("FOT_HOME", "FOT_CLOUD_ROOT", "FOT_DB_PATH", "FOT_TODAY", "FOT_NO_AUTO_BACKUP")
PASSCODE = "lists-4471"
HOST = ("127.0.0.1", 50001)
OTHER_PC = ("10.105.103.23", 50004)

BUILT_IN = {"locations": LOCATIONS, "inspectors": INSPECTORS, "movement_types": MOVEMENT_TYPES,
            "grades": GRADES, "incoterms": INCOTERMS, "doc_types": DOC_TYPES}
# What is typed in Settings -> what is stored (capitals, single spaces; document types keep their case).
NEW = {"locations": ("  newport   terminal ", "NEWPORT TERMINAL"), "inspectors": ("Saybolt", "SAYBOLT"),
       "movement_types": ("truck", "TRUCK"), "grades": ("Slurry", "SLURRY"), "incoterms": ("dES", "DES"),
       "doc_types": ("Customs entry", "Customs entry")}

# The three tables as schema 6 left them: every list fixed by a CHECK constraint.
SCHEMA_6_TABLES = """
CREATE TABLE movements (
    id INTEGER PRIMARY KEY,
    move_code TEXT UNIQUE,
    move_date TEXT NOT NULL,
    window_start TEXT,
    window_end TEXT,
    stage TEXT NOT NULL DEFAULT 'Booked' CHECK (stage IN ('Booked','Planned','Nominated','Gauged','Actualized')),
    is_potential INTEGER NOT NULL DEFAULT 0,
    movement_type TEXT NOT NULL CHECK (movement_type IN ('VESSEL','BARGE','RAIL','TANK TRANSFER','BOOKOUT')),
    location TEXT NOT NULL CHECK (location IN ('BOSTCO','HOFTI','MT AIRY','FREEPORT','ROCKY POINT','BOOKOUT')),
    description TEXT,
    transport TEXT,
    t4_number TEXT,
    linkage TEXT,
    inspector TEXT CHECK (inspector IS NULL OR inspector IN ('AMSPEC','NMK','CAMIN','INTERTEK','INSPECTORATE','SGS','N/A')),
    notes TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_by TEXT
);
CREATE INDEX ix_movements_date ON movements (move_date);
CREATE TABLE deal_legs (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
    side TEXT NOT NULL CHECK (side IN ('BUY','SELL','INTERNAL')),
    trade_number TEXT,
    counterparty TEXT,
    grade TEXT CHECK (grade IS NULL OR grade IN ('HSFO','LSFO','VLSFO','CUTTERSTOCK')),
    incoterm TEXT CHECK (incoterm IS NULL OR incoterm IN ('FOB','DAP','CIF','N/A')),
    contract_qty REAL,
    contract_unit TEXT NOT NULL DEFAULT 'BBL' CHECK (contract_unit IN ('BBL','KB','MT','CARS')),
    est_bbl_per_unit REAL,
    is_platts_window INTEGER NOT NULL DEFAULT 0,
    term_stem TEXT,
    term_lifting_no INTEGER,
    notes TEXT,
    sort_order INTEGER
);
CREATE INDEX ix_deal_legs_movement ON deal_legs (movement_id);
CREATE TABLE documents (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER REFERENCES movements(id) ON DELETE SET NULL,
    doc_type TEXT NOT NULL DEFAULT 'Other' CHECK (doc_type IN ('Recap','Nomination/T4','Inspector update',
        'Final inspection report','COA','NOR/SOF','BOL','COQ','Invoice','Other')),
    filename TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    notes TEXT
);
CREATE INDEX ix_documents_movement ON documents (movement_id);
"""
MADE_UP_ROWS = """
INSERT INTO movements (id, move_code, move_date, window_start, window_end, stage, is_potential, movement_type, location,
                       description, transport, t4_number, linkage, inspector, notes, sort_order, created_at, updated_at, updated_by)
    VALUES (1, 'FO-2611-001', '2026-11-03', '2026-11-02', '2026-11-04', 'Actualized', 0, 'BARGE', 'BOSTCO',
            'Seller Co to us 45kb', 'Made Up 101', 'KME-GUN-FUELOIL-101-PTO', '012345FUO', 'NMK', 'two lines\nof notes', 2,
            '2026-10-30T09:00:00', '2026-11-04T17:30:00', 'Will'),
           (2, 'FO-2611-002', '2026-11-09', NULL, NULL, 'Booked', 1, 'TANK TRANSFER', 'BOSTCO', NULL, NULL, NULL, NULL, NULL,
            NULL, 0, '2026-11-01T08:00:00', '2026-11-01T08:00:00', NULL),
           (5, 'FO-2611-005', '2026-11-12', NULL, NULL, 'Planned', 0, 'BOOKOUT', 'BOOKOUT', 'Paper only', NULL, NULL, NULL,
            'N/A', NULL, 1, '2026-11-02T08:00:00', '2026-11-02T08:00:00', 'Mark');
INSERT INTO deal_legs (id, movement_id, side, trade_number, counterparty, grade, incoterm, contract_qty, contract_unit,
                       est_bbl_per_unit, is_platts_window, term_stem, term_lifting_no, notes, sort_order)
    VALUES (1, 1, 'BUY', '33990001', 'Seller Co', 'LSFO', 'FOB', 45, 'KB', 1000, 1, NULL, NULL, 'first', 1),
           (2, 1, 'SELL', 'ZS260619454.006', 'Buyer Co', 'LSFO', 'DAP', 7000, 'MT', 6.6, 0, 'ZS260619454', 6, NULL, 0),
           (9, 5, 'INTERNAL', NULL, NULL, NULL, NULL, NULL, 'BBL', NULL, 0, NULL, NULL, NULL, NULL);
INSERT INTO tank_legs (id, movement_id, tank_id, planned_bbl, bol_bbl, actual_bbl, measured_sg, notes)
    VALUES (1, 1, '200-3', 45000, 44950.5, 44871.25, 0.9512, 'gauged'), (2, 2, '200-7', -11000, NULL, NULL, NULL, NULL),
           (3, 2, '100-14', 11000, NULL, NULL, NULL, NULL);
INSERT INTO documents (id, movement_id, doc_type, filename, rel_path, sha256, added_at, notes)
    VALUES (4, 1, 'Final inspection report', 'final.pdf', 'Documents/2026-11/FO-2611-001/final.pdf', 'aaa',
            '2026-11-04T18:00:00', 'checked'),
           (6, NULL, 'COA', 'coa.pdf', 'Documents/Unassigned/coa.pdf', 'bbb', '2026-11-05T10:00:00', NULL);
INSERT INTO coas (id, document_id, tank_id, sample_date, lab, specs) VALUES (1, 6, '200-3', '2026-11-05', 'NMK', '[]');
INSERT INTO gauges (gauge_date, tank_id, gauged_bbl) VALUES ('2026-10-31', '200-3', 120000);
"""
TABLES = ("movements", "deal_legs", "tank_legs", "documents", "coas", "gauges", "tanks")


class TempHome(unittest.TestCase):
    """Runs against its own temp home, whatever other test modules set in the environment."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fot_lists_"))
        cls.saved_env = {k: os.environ.get(k) for k in ENV}
        cls.saved_db = db._active_path
        os.environ.update({
            "FOT_HOME": str(cls.tmp / "home"), "FOT_CLOUD_ROOT": str(cls.tmp / "cloud"),
            "FOT_DB_PATH": str(cls.tmp / "home" / "tracker.db"), "FOT_TODAY": "2026-11-16", "FOT_NO_AUTO_BACKUP": "1",
        })
        db.set_active_path(os.environ["FOT_DB_PATH"])

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        db._active_path = cls.saved_db
        shutil.rmtree(cls.tmp, ignore_errors=True)


class ListsTest(TempHome):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from fastapi.testclient import TestClient
        from app.api import app

        cls.app, cls.TestClient = app, TestClient
        cls.saved_state = {k: getattr(app.state, k, None) for k in ("hosting", "port")}

    @classmethod
    def tearDownClass(cls):
        for key, value in cls.saved_state.items():
            setattr(cls.app.state, key, value)
        super().tearDownClass()

    def client(self, address, window):
        return self.TestClient(self.app, client=address, headers={"X-FOT-Client": window})

    def test_1_add_use_and_remove(self):
        self.app.state.hosting = False
        with self.client(HOST, "will-window") as c:
            meta = c.get("/api/meta").json()
            for name, built_in in BUILT_IN.items():
                self.assertEqual((meta[name], meta["added"][name]), (built_in, []))

            # --- an entry can be added to each list and is in the drop-downs straight away
            for name, (typed, stored) in NEW.items():
                r = c.post(f"/api/lists/{name}", json={"value": typed})
                self.assertEqual((r.status_code, r.json().get("value")), (200, stored), r.text)
            meta = c.get("/api/meta").json()
            for name, (_, stored) in NEW.items():
                self.assertEqual(meta[name], BUILT_IN[name] + [stored])   # built-in entries first, then the desk's own
                self.assertEqual(meta["added"][name], [stored])
            self.assertEqual(set(meta["default_bbl_per_unit"]["MT"]), set(GRADES) | {"SLURRY"})
            self.assertEqual(meta["default_bbl_per_unit"]["MT"]["SLURRY"], meta["default_bbl_per_unit"]["MT"]["LSFO"])

            # --- blanks, entries already there (in any case, built in or added) and over-long names are refused
            for name, value in (("locations", ""), ("locations", "   "), ("locations", None), ("locations", "bostco"),
                                ("locations", "Newport  Terminal"), ("inspectors", "saybolt"), ("movement_types", "Barge"),
                                ("grades", "hsfo"), ("incoterms", "fob"), ("doc_types", "customs ENTRY"),
                                ("doc_types", "recap"), ("locations", "X" * 31)):
                r = c.post(f"/api/lists/{name}", json={"value": value})
                self.assertEqual(r.status_code, 400, f"{name} {value!r}: {r.text}")
            self.assertEqual(c.post("/api/lists/stages", json={"value": "Parked"}).status_code, 404)   # not a list to add to
            self.assertEqual(c.post("/api/lists/units", json={"value": "GAL"}).status_code, 404)
            self.assertEqual(c.get("/api/meta").json()["added"], {name: [stored] for name, (_, stored) in NEW.items()})

            # --- a movement, a deal leg and a document can be saved with the new entries
            m = c.post("/api/movements", json={"move_date": "2026-11-20", "movement_type": "truck",
                                               "location": "newport terminal", "inspector": "Saybolt"})
            self.assertEqual(m.status_code, 200, m.text)
            m = m.json()
            self.assertEqual((m["movement_type"], m["location"], m["inspector"]), ("TRUCK", "NEWPORT TERMINAL", "SAYBOLT"))
            m = c.post(f"/api/movements/{m['id']}/deals", json={"side": "BUY", "counterparty": "Seller Co", "grade": "slurry",
                                                                "incoterm": "des", "contract_qty": 5, "contract_unit": "KB"})
            self.assertEqual(m.status_code, 200, m.text)
            m = m.json()
            self.assertEqual((m["deals"][0]["grade"], m["deals"][0]["incoterm"]), ("SLURRY", "DES"))
            up = c.post("/api/documents/upload", data={"movement_id": str(m["id"]), "doc_type": "Customs entry"},
                        files=[("files", ("entry.txt", b"made up", "text/plain"))])
            self.assertEqual(up.status_code, 200, up.text)
            doc_id = up.json()["results"][0]["document_id"]
            doc = next(d for d in c.get("/api/documents").json() if d["id"] == doc_id)
            self.assertEqual(doc["doc_type"], "Customs entry")
            self.assertEqual(c.put(f"/api/documents/{doc_id}", json={"doc_type": "BOL"}).json()["doc_type"], "BOL")
            self.assertEqual(c.put(f"/api/documents/{doc_id}", json={"doc_type": "Customs entry"}).json()["doc_type"],
                             "Customs entry")
            # Anything that is on no list is still refused.
            self.assertEqual(c.put(f"/api/movements/{m['id']}", json={"location": "ATLANTIS"}).status_code, 422)
            self.assertEqual(c.put(f"/api/movements/{m['id']}", json={"movement_type": "BALLOON"}).status_code, 422)
            self.assertEqual(c.put(f"/api/deals/{m['deals'][0]['id']}", json={"grade": "WATER"}).status_code, 422)
            self.assertEqual(c.put(f"/api/documents/{doc_id}", json={"doc_type": "Nonsense"}).status_code, 422)
            self.assertEqual(c.post("/api/documents/upload", data={"doc_type": "Nonsense"},
                                    files=[("files", ("x.txt", b"other made up", "text/plain"))]).status_code, 422)

            # --- how the new entries behave
            steps = {s["stage"]: [it["label"] for it in s["items"]] for s in c.get(f"/api/movements/{m['id']}").json()["checklist"]}
            self.assertIn("Inspector's final report on file", steps["Actualized"])   # a new type moves oil, like a barge
            self.assertIn("Transport nominated (not TBN)", steps["Nominated"])
            self.assertNotIn("T4 # assigned", steps["Nominated"])                    # T4 numbers are BOSTCO's
            codes = {w["code"] for w in c.get(f"/api/movements/{m['id']}").json()["warnings"]}
            self.assertNotIn("unallocated", codes)                                   # and so is tank allocation
            at_bostco = c.post("/api/movements", json={"move_date": "2026-11-21", "movement_type": "TRUCK"}).json()
            steps = {s["stage"]: [it["label"] for it in s["items"]] for s in at_bostco["checklist"]}
            self.assertIn("T4 # assigned", steps["Nominated"])
            self.assertIn("Inspector's final report on file", steps["Actualized"])
            c.delete(f"/api/movements/{at_bostco['id']}")
            self.assertTrue(any(x["id"] == m["id"] for x in c.get("/api/board").json()["movements"]))
            self.assertEqual(c.post("/api/export").status_code, 200)                 # the Excel snapshot takes them too

            # --- an entry in use stays; a built-in one always stays
            for name, (_, stored) in NEW.items():
                r = c.post(f"/api/lists/{name}/remove", json={"value": stored})
                self.assertEqual(r.status_code, 400, f"{name}: {r.text}")
                self.assertIn("is used by 1", r.json()["detail"])
            for name, built_in in BUILT_IN.items():
                r = c.post(f"/api/lists/{name}/remove", json={"value": built_in[0]})
                self.assertEqual((r.status_code, "built in" in r.json()["detail"]), (400, True), r.text)
            self.assertEqual(c.post("/api/lists/locations/remove", json={"value": "ATLANTIS"}).status_code, 404)
            self.assertEqual(c.post("/api/lists/stages/remove", json={"value": "Booked"}).status_code, 404)
            self.assertEqual(c.get("/api/meta").json()["added"], {name: [stored] for name, (_, stored) in NEW.items()})

            # --- once nothing uses it, it can go — and then it is refused like any other unknown value
            c.put(f"/api/movements/{m['id']}", json={"movement_type": "BARGE", "location": "HOFTI", "inspector": "SGS"})
            c.put(f"/api/deals/{m['deals'][0]['id']}", json={"grade": "LSFO", "incoterm": "FOB"})
            c.put(f"/api/documents/{doc_id}", json={"doc_type": "Other"})
            for name, (_, stored) in NEW.items():
                r = c.post(f"/api/lists/{name}/remove", json={"value": stored})
                self.assertEqual(r.status_code, 200, f"{name}: {r.text}")
            meta = c.get("/api/meta").json()
            for name, built_in in BUILT_IN.items():
                self.assertEqual((meta[name], meta["added"][name]), (built_in, []))
            self.assertEqual(c.put(f"/api/movements/{m['id']}", json={"location": "NEWPORT TERMINAL"}).status_code, 422)

    def test_2_only_on_the_host_pc_and_the_other_window_is_told(self):
        app = self.app
        app.state.hosting = False
        with self.client(HOST, "will-window") as host, self.client(OTHER_PC, "mark-window") as other:
            r = host.put("/api/settings", json={"host_enabled": True, "host_user_name": "Will",
                                                "host_passcode": PASSCODE, "host_port": 8765})
            self.assertEqual(r.status_code, 200, r.text)
            app.state.hosting, app.state.port = True, 8765
            try:
                self.assertEqual(other.post("/api/session", json={"name": "Mark", "passcode": PASSCODE}).status_code, 200)
                # Like the tank editor: Settings belongs to the PC that holds the database.
                self.assertEqual(other.post("/api/lists/locations", json={"value": "PORT ARTHUR"}).status_code, 403)
                self.assertEqual(other.post("/api/lists/locations/remove", json={"value": "PORT ARTHUR"}).status_code, 403)
                mark = other.get("/api/changes").json()
                self.assertEqual(host.post("/api/lists/locations", json={"value": "Port Arthur"}).status_code, 200)
                seen = other.get(f"/api/changes?since={mark['rev']}&boot={mark['boot']}").json()["changes"]
                self.assertEqual([c["kind"] for c in seen], ["tanks"])      # the other window reloads its lists
                self.assertEqual(other.get("/api/meta").json()["locations"][-1], "PORT ARTHUR")
                # The other operator can use the new entry.
                m = other.post("/api/movements", json={"move_date": "2026-11-22", "movement_type": "BARGE",
                                                       "location": "PORT ARTHUR"})
                self.assertEqual((m.status_code, m.json()["location"]), (200, "PORT ARTHUR"), m.text)
                self.assertEqual(host.post("/api/lists/locations/remove", json={"value": "PORT ARTHUR"}).status_code, 400)
                other.delete(f"/api/movements/{m.json()['id']}")
                self.assertEqual(host.post("/api/lists/locations/remove", json={"value": "PORT ARTHUR"}).status_code, 200)
            finally:
                host.put("/api/settings", json={"host_enabled": False})
                app.state.hosting = False

    def test_3_an_added_inspection_company_is_recognised_by_name(self):
        added = ["SAYBOLT", "OIL TEST", "AB"]
        self.assertEqual(intake.inspector_company("saybolt.com", added), ("SAYBOLT", "SAYBOLT"))
        self.assertEqual(intake.inspector_company("us.oiltest-labs.com", added), ("OIL TEST", "OIL TEST"))
        self.assertEqual(intake.inspector_company("nmkresources.com", added), ("NMK", "NMK Resources"))  # built in first
        self.assertIsNone(intake.inspector_company("saybolt.com"))
        self.assertIsNone(intake.inspector_company("abacus.com", added))          # two letters are too few to go by
        self.assertEqual(intake.inspector_in_text("Questions: houston.ops@saybolt.com or desk@centalion.com", added),
                         ("SAYBOLT", "SAYBOLT"))
        self.assertIsNone(intake.inspector_in_text("Questions: houston.ops@saybolt.com"))
        self.assertEqual(intake.inspector_named("Saybolt LP - Houston", added), "SAYBOLT")
        self.assertEqual(intake.inspector_named("Camin Cargo Control", added), "CAMIN")
        self.assertIsNone(intake.inspector_named("Saybolt LP - Houston"))
        # The schedule's own load carries the added names to the reader.
        with db.session() as conn:
            db.init_db(conn)
            with conn:
                lists.add(conn, "inspectors", "Saybolt")
            self.assertEqual(domain.load(conn).added["inspectors"], ["SAYBOLT"])
            with conn:
                lists.remove(conn, "inspectors", "SAYBOLT")
            self.assertEqual(domain.load(conn).added["inspectors"], [])


class ListsUpgradeTest(TempHome):
    """A database from before the lists were opened: its tables are rebuilt without the CHECK constraints."""

    def make_schema_6(self, name):
        path = self.tmp / name
        conn = sqlite3.connect(path)
        db.init_db(conn)
        conn.executescript("DROP TABLE documents; DROP TABLE deal_legs; DROP TABLE movements; DROP TABLE list_entries;"
                           + SCHEMA_6_TABLES + MADE_UP_ROWS + "UPDATE meta SET value = '6' WHERE key = 'schema_version';")
        conn.commit()
        conn.close()
        return path

    @staticmethod
    def everything(conn):
        return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in TABLES}

    @staticmethod
    def with_new_columns(rows):
        """What `everything` gives once deal_legs and movements have the columns they gained since schema 6."""
        return {
            **rows,
            "deal_legs": [r + (None, 0, 0, None, 0, None) for r in rows["deal_legs"]],
            # Empty execution fields stay unknown (including departure vs hose-off and vessel dimensions).
            "movements": [r + (None,) * 16 + (0, 0, None) for r in rows["movements"]],
        }

    def test_upgrade_keeps_every_row_and_what_points_at_it(self):
        path = self.make_schema_6("schema6.db")
        conn = db.connect(path)
        before = self.everything(conn)
        self.assertEqual([len(before[t]) for t in TABLES], [3, 3, 3, 2, 1, 1, 6])
        self.assertEqual(db.pending_upgrades(conn), ["adjustments", "terms", "open_lists", "bostco_delays_v17", "separate_hose_off"])
        with self.assertRaises(sqlite3.IntegrityError):                       # the old table refuses a new location
            conn.execute("UPDATE movements SET location = 'NEWPORT TERMINAL' WHERE id = 1")

        db.init_db(conn)
        self.assertEqual(db.pending_upgrades(conn), [])
        self.assertEqual(db.get_meta(conn, "schema_version"), str(db.SCHEMA_VERSION))
        self.assertEqual(self.everything(conn), self.with_new_columns(before))  # every value of every row, ids included
        self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertFalse({t for t in tables if t.endswith("_rebuilt")})
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL")}
        self.assertLessEqual({"ix_movements_date", "ix_deal_legs_movement", "ix_tank_legs_movement",
                              "ix_documents_movement", "ix_coas_tank"}, indexes)
        # The rebuilt tables have the columns of a brand-new database, in the same order.
        fresh = sqlite3.connect(":memory:")
        fresh.executescript(db.SCHEMA)
        for table in ("movements", "deal_legs", "documents"):
            self.assertEqual([tuple(r) for r in conn.execute(f"PRAGMA table_info({table})")],
                             fresh.execute(f"PRAGMA table_info({table})").fetchall(), table)
        fresh.close()

        # The lists are open; the rules that stayed are still the table's own.
        with conn:
            conn.execute("UPDATE movements SET location = 'NEWPORT TERMINAL', movement_type = 'TRUCK', inspector = 'SAYBOLT' "
                         "WHERE id = 2")
            conn.execute("UPDATE deal_legs SET grade = 'SLURRY', incoterm = 'DES' WHERE id = 9")
            conn.execute("UPDATE documents SET doc_type = 'Customs entry' WHERE id = 6")
        for sql in ("UPDATE movements SET stage = 'Parked' WHERE id = 1", "UPDATE deal_legs SET side = 'SWAP' WHERE id = 1",
                    "UPDATE deal_legs SET contract_unit = 'GAL' WHERE id = 1", "UPDATE movements SET location = NULL WHERE id = 1",
                    "UPDATE movements SET move_code = 'FO-2611-002' WHERE id = 1",
                    "INSERT INTO documents (filename, rel_path, sha256) VALUES ('x', 'x', 'aaa')",
                    "INSERT INTO deal_legs (movement_id, side) VALUES (99, 'BUY')"):   # no such movement
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                conn.execute(sql)
        conn.rollback()
        # Deleting a movement still takes its deal legs and tank legs with it and lets go of its documents.
        with conn:
            conn.execute("DELETE FROM movements WHERE id = 1")
        self.assertEqual([r[0] for r in conn.execute("SELECT id FROM deal_legs ORDER BY id")], [9])
        self.assertEqual([r[0] for r in conn.execute("SELECT id FROM tank_legs ORDER BY id")], [2, 3])
        self.assertEqual(conn.execute("SELECT movement_id FROM documents WHERE id = 4").fetchone()[0], None)
        ds = domain.load(conn)                                                # and the schedule loads from it
        self.assertEqual((sorted(ds.movements), ds.movements[2]["location"]), ([2, 5], "NEWPORT TERMINAL"))

        # A copy of the database as it was sits next to it, and a second start changes nothing.
        copies = list((self.tmp / "PreUpgrade").glob(f"schema6_before_schema{db.SCHEMA_VERSION}_*.db"))
        self.assertEqual(len(copies), 1)
        old = sqlite3.connect(copies[0])
        self.assertEqual(self.everything(old), before)
        self.assertIn("location IN", old.execute("SELECT sql FROM sqlite_master WHERE name = 'movements'").fetchone()[0])
        old.close()
        now = self.everything(conn)
        db.init_db(conn)
        self.assertEqual(self.everything(conn), now)
        self.assertEqual(len(list((self.tmp / "PreUpgrade").glob("schema6_*.db"))), 1)
        conn.close()

    def test_a_failed_upgrade_changes_nothing(self):
        path = self.make_schema_6("schema6_fails.db")
        conn = db.connect(path)
        before = self.everything(conn)
        real = db._rebuild

        def fails_half_way(c, table):
            real(c, table)
            if table == "deal_legs":
                raise RuntimeError("stopped half way")

        db._rebuild = fails_half_way
        try:
            with self.assertRaises(RuntimeError):
                db.upgrade(conn, safety_copy=False)
        finally:
            db._rebuild = real
        self.assertEqual(self.everything(conn), before)
        self.assertEqual(db.pending_upgrades(conn), ["adjustments", "terms", "open_lists", "bostco_delays_v17", "separate_hose_off"])
        self.assertEqual(db.get_meta(conn, "schema_version"), "6")
        self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)   # switched back on all the same
        self.assertFalse(conn.in_transaction)
        db.upgrade(conn, safety_copy=False)                                      # and the next start does it properly
        self.assertEqual((db.pending_upgrades(conn), self.everything(conn)), ([], self.with_new_columns(before)))
        conn.close()


if __name__ == "__main__":
    unittest.main()
