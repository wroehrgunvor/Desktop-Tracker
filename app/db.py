"""SQLite connection handling and schema."""
from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import config
from .constants import (
    DOC_TYPES, GRADES, INCOTERMS, INSPECTORS, LOCATIONS, MOVEMENT_TYPES, SIDES, STAGES,
    TANK_SEED, UNITS,
)

log = logging.getLogger("tracker.db")

# 2: IOR file # and demurrage retired from movements; inspector update / final report document types.
# 3: movements.updated_by (who last changed it, once the tracker is shared with a second PC).
# 4: deal_legs.sort_order (deal legs dragged into an order of the user's own).
# 5: MT quantities are in thousands of metric tons ("7 mt"), as KB is for barrels; existing ones are divided by 1,000.
SCHEMA_VERSION = 5
_active_path: Path | None = None


def _in(values) -> str:
    return "(" + ",".join("'" + v.replace("'", "''") + "'" for v in values) + ")"


DOCUMENTS_TABLE = f"""
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER REFERENCES movements(id) ON DELETE SET NULL,
    doc_type TEXT NOT NULL DEFAULT 'Other' CHECK (doc_type IN {_in(DOC_TYPES)}),
    filename TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    notes TEXT
)"""
DOCUMENTS_INDEX = "CREATE INDEX IF NOT EXISTS ix_documents_movement ON documents (movement_id)"

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS tanks (
    id TEXT PRIMARY KEY,
    grade TEXT NOT NULL,
    gross_safe_fill REAL NOT NULL,
    net_safe_fill REAL NOT NULL,
    min_circ REAL NOT NULL,
    rate_in REAL,
    rate_out REAL,
    rate_strip REAL,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS gauges (
    id INTEGER PRIMARY KEY,
    gauge_date TEXT NOT NULL,
    tank_id TEXT NOT NULL REFERENCES tanks(id),
    gauged_bbl REAL NOT NULL,
    notes TEXT,
    UNIQUE (gauge_date, tank_id)
);

CREATE TABLE IF NOT EXISTS movements (
    id INTEGER PRIMARY KEY,
    move_code TEXT UNIQUE,
    move_date TEXT NOT NULL,
    window_start TEXT,
    window_end TEXT,
    stage TEXT NOT NULL DEFAULT 'Booked' CHECK (stage IN {_in(STAGES)}),
    is_potential INTEGER NOT NULL DEFAULT 0,
    movement_type TEXT NOT NULL CHECK (movement_type IN {_in(MOVEMENT_TYPES)}),
    location TEXT NOT NULL CHECK (location IN {_in(LOCATIONS)}),
    description TEXT,
    transport TEXT,
    t4_number TEXT,
    linkage TEXT,
    inspector TEXT CHECK (inspector IS NULL OR inspector IN {_in(INSPECTORS)}),
    notes TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_movements_date ON movements (move_date);

CREATE TABLE IF NOT EXISTS deal_legs (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
    side TEXT NOT NULL CHECK (side IN {_in(SIDES)}),
    trade_number TEXT,
    counterparty TEXT,
    grade TEXT CHECK (grade IS NULL OR grade IN {_in(GRADES)}),
    incoterm TEXT CHECK (incoterm IS NULL OR incoterm IN {_in(INCOTERMS)}),
    contract_qty REAL,
    contract_unit TEXT NOT NULL DEFAULT 'BBL' CHECK (contract_unit IN {_in(UNITS)}),
    est_bbl_per_unit REAL,
    is_platts_window INTEGER NOT NULL DEFAULT 0,
    term_stem TEXT,
    term_lifting_no INTEGER,
    notes TEXT,
    sort_order INTEGER  -- position among the movement's legs once dragged into place; NULL = automatic (buys, then sells)
);
CREATE INDEX IF NOT EXISTS ix_deal_legs_movement ON deal_legs (movement_id);

CREATE TABLE IF NOT EXISTS tank_legs (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
    tank_id TEXT NOT NULL REFERENCES tanks(id),
    planned_bbl REAL,
    bol_bbl REAL,
    actual_bbl REAL,
    measured_sg REAL,
    notes TEXT
);
CREATE INDEX IF NOT EXISTS ix_tank_legs_movement ON tank_legs (movement_id);
{DOCUMENTS_TABLE};
{DOCUMENTS_INDEX};

-- A certificate of analysis: the specs one filed document gives for a tank (COAs tab).
-- document_id is documents.id. It is deliberately not a foreign key: the documents table is rebuilt
-- when document types change, and the API keeps the two in step (deleting a document deletes its row here).
CREATE TABLE IF NOT EXISTS coas (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL UNIQUE,
    tank_id TEXT REFERENCES tanks(id),
    sample_date TEXT NOT NULL,
    lab TEXT,
    notes TEXT,
    specs TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_coas_tank ON coas (tank_id, sample_date);
"""


def set_active_path(path) -> None:
    global _active_path
    _active_path = Path(path)


def active_path() -> Path:
    if _active_path is None:
        set_active_path(config.load_settings()["db_path"])
    return _active_path


def connect(path=None) -> sqlite3.Connection:
    p = Path(path) if path else active_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


@contextmanager
def session(path=None):
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


# --------------------------------------------------------------------------- upgrades

# Columns dropped from movements in schema 2. Any value still in them is kept as a line in Notes.
RETIRED_MOVEMENT_FIELDS = {"ior_file": "Inspector file #", "demurrage_usd": "Demurrage USD"}


def pending_upgrades(conn) -> list[str]:
    """Upgrade steps an existing database still needs, worked out from its actual shape."""
    steps = []
    columns = {r[1] for r in conn.execute("PRAGMA table_info(movements)")}
    if columns & set(RETIRED_MOVEMENT_FIELDS):
        steps.append("retired_fields")
    if "updated_by" not in columns:
        steps.append("updated_by")
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'documents'").fetchone()
    if row and not all("'" + t.replace("'", "''") + "'" in row[0] for t in DOC_TYPES):
        steps.append("document_types")
    if "sort_order" not in {r[1] for r in conn.execute("PRAGMA table_info(deal_legs)")}:
        steps.append("deal_order")
    # Up to schema 4 an MT quantity was in single metric tons. Nothing in the shape shows it, so the version decides.
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        version = int(row[0]) if row else None
    except (sqlite3.OperationalError, TypeError, ValueError):
        version = None
    if version is not None and version < 5:
        steps.append("mt_thousands")
    return steps


def _safety_copy(conn) -> Path | None:
    """Snapshot the database next to itself (local disk) before changing its structure."""
    main = next((r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"), "")
    if not main:
        return None  # in-memory database
    source = Path(main)
    folder = source.parent / "PreUpgrade"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{source.stem}_before_schema{SCHEMA_VERSION}_{datetime.now():%Y%m%d_%H%M%S}.db"
    tmp = dest.with_name(dest.name + ".tmp")
    out = sqlite3.connect(tmp)
    try:
        conn.backup(out)
        out.execute("PRAGMA journal_mode = DELETE")
    finally:
        out.close()
    os.replace(tmp, dest)
    return dest


def _retire_movement_fields(conn) -> None:
    columns = {r[1] for r in conn.execute("PRAGMA table_info(movements)")}
    for column, label in RETIRED_MOVEMENT_FIELDS.items():
        if column not in columns:
            continue
        rows = conn.execute(
            f"SELECT id, {column}, notes FROM movements "
            f"WHERE {column} IS NOT NULL AND TRIM(CAST({column} AS TEXT)) NOT IN ('', '0', '0.0')"
        ).fetchall()
        for movement_id, value, notes in rows:
            text = f"{value:,.2f}" if isinstance(value, float) else str(value).strip()
            line = f"{label}: {text}"
            merged = f"{notes.rstrip()}\n{line}" if notes and notes.strip() else line
            conn.execute("UPDATE movements SET notes = ? WHERE id = ?", (merged, movement_id))
        conn.execute(f"ALTER TABLE movements DROP COLUMN {column}")


def _rebuild_documents(conn) -> None:
    # SQLite cannot alter a CHECK constraint, so the table is rebuilt with the current document types.
    conn.execute("ALTER TABLE documents RENAME TO documents_previous")
    conn.execute(DOCUMENTS_TABLE)
    conn.execute(
        "INSERT INTO documents (id, movement_id, doc_type, filename, rel_path, sha256, added_at, notes) "
        "SELECT id, movement_id, doc_type, filename, rel_path, sha256, added_at, notes FROM documents_previous"
    )
    conn.execute("DROP TABLE documents_previous")
    conn.execute(DOCUMENTS_INDEX)


def upgrade(conn, safety_copy: bool = True) -> list[str]:
    """Bring an existing database up to the current schema. All steps commit together or not at all."""
    steps = pending_upgrades(conn)
    if not steps:
        return []
    copy = _safety_copy(conn) if safety_copy else None
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if "retired_fields" in steps:
            _retire_movement_fields(conn)
        if "updated_by" in steps:
            conn.execute("ALTER TABLE movements ADD COLUMN updated_by TEXT")
        if "document_types" in steps:
            _rebuild_documents(conn)
        if "deal_order" in steps:
            conn.execute("ALTER TABLE deal_legs ADD COLUMN sort_order INTEGER")
        if "mt_thousands" in steps:
            # 7,000 MT becomes 7 MT (thousand metric tons); bbl per metric ton stays as it is, so the barrels do not change.
            # Anything under 100 was already typed the desk's way.
            conn.execute("UPDATE deal_legs SET contract_qty = ROUND(contract_qty / 1000.0, 6) "
                         "WHERE contract_unit = 'MT' AND contract_qty >= 100")
        # Recorded with the steps, so a step that converts values can never run twice.
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(SCHEMA_VERSION),))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    log.info("Database upgraded to schema %s (%s); copy of the previous state: %s",
             SCHEMA_VERSION, ", ".join(steps), copy or "not taken")
    return steps


def init_db(conn: sqlite3.Connection, safety_copy: bool = True) -> None:
    existing = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'movements'").fetchone() is not None
    conn.executescript(SCHEMA)
    if existing:
        upgrade(conn, safety_copy=safety_copy)
    with conn:
        for order, (tid, grade, gross, net, circ, r_in, r_out, r_strip) in enumerate(TANK_SEED):
            conn.execute(
                """INSERT INTO tanks (id, grade, gross_safe_fill, net_safe_fill, min_circ,
                                      rate_in, rate_out, rate_strip, sort_order)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO NOTHING""",
                (tid, grade, gross, net, circ, r_in, r_out, r_strip, order),
            )
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key, value) -> None:
    with conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
