"""SQLite connection handling and schema."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import config
from .constants import (
    BLEND_MODES, BLEND_SOURCE_KINDS, BLEND_STATUSES, BLEND_UNITS, DELAY_CATEGORIES, SIDES, STAGES,
    TANK_LEASE_SEED, TANK_SEED, UNIT_TYPES, UNITS, default_critical_heel, default_nominal_shell,
)

log = logging.getLogger("tracker.db")

# 2: IOR file # and demurrage retired from movements; inspector update / final report document types.
# 3: movements.updated_by (who last changed it, once the tracker is shared with a second PC).
# 4: deal_legs.sort_order (deal legs dragged into an order of the user's own).
# 5: MT quantities were briefly in thousands of metric tons (existing ones were divided by 1,000). Withdrawn in 6.
# 6: MT quantities are single metric tons again; a schema 5 database has its MT quantities multiplied back by 1,000.
# 7: locations, inspectors, movement types, grades, incoterms and document types can be added to in Settings
#    (list_entries); the CHECK constraints that fixed those lists are gone. The API checks the values (app/lists.py).
# 8: term_contracts (the monthly volume of a term contract, set on the To Do tab). A new, empty table: no upgrade step.
# 9: todo_done (lines of the To Do list ticked off by hand). A new, empty table: no upgrade step.
# 10: deal_legs.api_gravity (the API a metric-ton leg is converted at) and api_slider / visc_slider (the deal has
#     an API or viscosity price adjustment). Existing legs keep the bbl per metric ton they already have.
# 11: term_contracts gains side, counterparty, grade, incoterm, nullable monthly_qty, tolerance_pct, start_month,
#     end_month, archived and notes; term_months stores per-month volume overrides; deal_legs gains term_month
#     (which month's quota a lifting counts toward when it differs from move_date).
# 12: delivery_units (per-delivery vessel and barge objects with optional COA document link and cargo quality specs).
#     Additive empty table: created automatically on startup with no table-rebuild step.
# 13: deal_legs.flash_slider (the deal has a flash point price adjustment). Additive column with default 0.
# 14: deal_legs.platts_spec (optional Platts specification profile override on a Platts deal leg; NULL = auto from grade).
# 15: delivery_units expands unit_type to ('VESSEL', 'BARGE', 'RAIL', 'TRUCK', 'TRANSFER'); Charybdis blending tables
#     (blends + blend_components) added for potential blends, reusable recipes, scheduled blends, and lab backcasts.
# 16: tanks.critical_heel (unpumpable critical-zone floor, seeded to 1,000 / 2,000 / 3,000 bbl by tank size so Charybdis
#     models full stripping below min_circ down to the true critical heel).
# 17: BOSTCO piping corridors, sub-day operational milestones, structured movement_delays across all locations,
#     Prepaid 1x Shell Throughput / lease metadata on tanks, and idempotent Kinder Morgan Line Segment CSV events.
# 18: blend_components.source_blend_id + 'BLEND' source_kind so saved blends can be used as inputs into new blends
#     with live upstream drift detection & sync.
# 19: separate observed hose-off and retain source-specific import review decisions.
# 20: keep forecast versions, source provenance and immutable lab report revisions.
# 21: Studio quantity-entry preference and optional per-stream railcar size.
# 22: blend_components.solvency_role for desk solvency / compatibility screening.
SCHEMA_VERSION = 22
_active_path: Path | None = None


def _in(values) -> str:
    return "(" + ",".join("'" + v.replace("'", "''") + "'" for v in values) + ")"


DOCUMENTS_TABLE = f"""
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER REFERENCES movements(id) ON DELETE SET NULL,
    doc_type TEXT NOT NULL DEFAULT 'Other',
    filename TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    notes TEXT
)"""
DOCUMENTS_INDEX = "CREATE INDEX IF NOT EXISTS ix_documents_movement ON documents (movement_id)"

COMPONENT_PROVENANCE = {
    "source_lot": "TEXT", "feedstock_origin": "TEXT", "feedstock_family": "TEXT",
    "solvency_role": "TEXT", "source_ref": "TEXT", "source_evidence": "TEXT", "source_forecast_id": "INTEGER",
}
FORECAST_TABLE = """
CREATE TABLE IF NOT EXISTS blend_forecasts (
    id INTEGER PRIMARY KEY,
    blend_id INTEGER NOT NULL REFERENCES blends(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    captured_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now','localtime')),
    model_version TEXT,
    timing TEXT NOT NULL,
    coa_high_water INTEGER,
    document_high_water INTEGER,
    snapshot TEXT NOT NULL,
    UNIQUE(blend_id, version)
)"""
REPORT_TABLE = """
CREATE TABLE IF NOT EXISTS blend_reports (
    id INTEGER PRIMARY KEY,
    blend_id INTEGER NOT NULL REFERENCES blends(id) ON DELETE CASCADE,
    forecast_id INTEGER REFERENCES blend_forecasts(id) ON DELETE CASCADE,
    series_key TEXT NOT NULL,
    revision INTEGER NOT NULL,
    coa_id INTEGER,
    recorded_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now','localtime')),
    timing TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    UNIQUE(blend_id, series_key, revision)
)"""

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
    critical_heel REAL,
    rate_in REAL,
    rate_out REAL,
    rate_strip REAL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    nominal_shell_bbl REAL,
    is_active_lease INTEGER NOT NULL DEFAULT 1,
    mwc_usd REAL,
    lease_end TEXT,
    notice_days INTEGER,
    notice_deadline TEXT,
    allowed_corridors TEXT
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
    movement_type TEXT NOT NULL,
    location TEXT NOT NULL,
    description TEXT,
    transport TEXT,
    t4_number TEXT,
    linkage TEXT,
    inspector TEXT,
    notes TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_by TEXT,
    corridor_id TEXT,
    depends_on_id INTEGER REFERENCES movements(id) ON DELETE SET NULL,
    nominated_at TEXT,
    terminal_cleared_at TEXT,
    tendered_at TEXT,
    berthed_at TEXT,
    commenced_at TEXT,
    completed_at TEXT,
    departed_at TEXT,
    hose_off_at TEXT,
    vessel_loa_ft REAL,
    vessel_beam_ft REAL,
    vessel_rate_cap_bph REAL,
    line_cleared_at TEXT,
    pause_hours REAL,
    pause_reason TEXT,
    backload_first INTEGER NOT NULL DEFAULT 0,
    multi_grade INTEGER NOT NULL DEFAULT 0,
    bostco_order_nbr INTEGER
);
CREATE INDEX IF NOT EXISTS ix_movements_date ON movements (move_date);

CREATE TABLE IF NOT EXISTS deal_legs (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
    side TEXT NOT NULL CHECK (side IN {_in(SIDES)}),
    trade_number TEXT,
    counterparty TEXT,
    grade TEXT,
    incoterm TEXT,
    contract_qty REAL,
    contract_unit TEXT NOT NULL DEFAULT 'BBL' CHECK (contract_unit IN {_in(UNITS)}),
    est_bbl_per_unit REAL,
    is_platts_window INTEGER NOT NULL DEFAULT 0,
    term_stem TEXT,
    term_lifting_no INTEGER,
    notes TEXT,
    sort_order INTEGER,  -- position among the movement's legs once dragged into place; NULL = automatic (buys, then sells)
    api_gravity REAL,  -- on a metric-ton leg: the API its bbl per metric ton was taken from the table at; NULL = default or typed
    -- the deal has an API (gravity), viscosity or flash point price adjustment
    api_slider INTEGER NOT NULL DEFAULT 0,
    visc_slider INTEGER NOT NULL DEFAULT 0,
    term_month TEXT,  -- YYYY-MM quota month override for a term lifting; NULL = move_date's month
    flash_slider INTEGER NOT NULL DEFAULT 0,
    platts_spec TEXT  -- optional Platts USGC assessment override (e.g. USGC_MF_05, USGC_HSFO, USGC_NO6_10, USGC_SLURRY); NULL = auto from grade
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
-- document_id is documents.id. It is deliberately not a foreign key: the documents table has been rebuilt
-- by upgrades, and the API keeps the two in step (deleting a document deletes its row here).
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

-- Per-delivery vessel, barge, rail, truck and tank-transfer objects, carrying parcel volume and cargo quality specs.
-- document_id is nullable (specs may be entered manually before/without a PDF) and not UNIQUE (one combined inspector
-- report can cover a 2-barge tow or rail cut). Deleting a document nulls document_id while preserving verified specs.
CREATE TABLE IF NOT EXISTS delivery_units (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
    unit_type TEXT NOT NULL DEFAULT 'BARGE' CHECK (unit_type IN {_in(UNIT_TYPES)}),
    name TEXT NOT NULL,
    volume_bbl REAL,
    sample_date TEXT,
    lab TEXT,
    document_id INTEGER,
    specs TEXT NOT NULL DEFAULT '[]',
    notes TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_delivery_units_movement ON delivery_units (movement_id, sort_order, id);

-- What the desk added in Settings to the drop-down lists (app/lists.py). The built-in entries are in constants.py.
CREATE TABLE IF NOT EXISTS list_entries (
    list TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (list, value)
);

-- Term contracts: either added by hand on the Term Contracts tab (even before any lifting is scheduled)
-- or enriched around a term_stem carried by deal legs.
CREATE TABLE IF NOT EXISTS term_contracts (
    term_stem TEXT PRIMARY KEY,
    side TEXT CHECK (side IS NULL OR side IN ('BUY', 'SELL')),
    counterparty TEXT,
    grade TEXT,
    incoterm TEXT,
    monthly_qty REAL,
    monthly_unit TEXT NOT NULL DEFAULT 'KB' CHECK (monthly_unit IN {_in(UNITS)}),
    tolerance_pct REAL,
    start_month TEXT,
    end_month TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    notes TEXT
);

-- Per-month target overrides and notes on a term contract (e.g. an amended volume or skipped month).
CREATE TABLE IF NOT EXISTS term_months (
    term_stem TEXT NOT NULL,
    month TEXT NOT NULL,
    target_qty REAL,
    target_unit TEXT CHECK (target_unit IS NULL OR target_unit IN {_in(UNITS)}),
    notes TEXT,
    PRIMARY KEY (term_stem, month)
);

-- Lines of the To Do list that were ticked off by hand (domain.todo says what `line` is). The list itself is not
-- stored: this only remembers which of a movement's lines to leave off it. Deleting the movement removes them.
CREATE TABLE IF NOT EXISTS todo_done (
    movement_id INTEGER NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
    line TEXT NOT NULL,
    done_at TEXT NOT NULL,
    done_by TEXT,
    PRIMARY KEY (movement_id, line)
);

-- Charybdis Blending Module: saved potential blends, reusable percentage templates, scheduled blends, and post-blend lab backcasts.
CREATE TABLE IF NOT EXISTS blends (
    id INTEGER PRIMARY KEY,
    blend_code TEXT UNIQUE,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'potential' CHECK (status IN {_in(BLEND_STATUSES)}),
    blend_mode TEXT NOT NULL DEFAULT 'in_tank' CHECK (blend_mode IN {_in(BLEND_MODES)}),
    target_date TEXT,
    location TEXT DEFAULT 'BOSTCO',
    target_grade TEXT,
    spec_profile TEXT DEFAULT 'USGC_MF_05',
    custom_limits TEXT NOT NULL DEFAULT '{{}}',
    model_config TEXT NOT NULL DEFAULT '{{}}',
    receiving_tank_id TEXT REFERENCES tanks(id) ON DELETE SET NULL,
    include_heel INTEGER NOT NULL DEFAULT 1,
    target_total_bbl REAL,
    quantity_entry_unit TEXT,
    sell_price_per_bbl REAL,
    movement_id INTEGER REFERENCES movements(id) ON DELETE SET NULL,
    actual_coa_id INTEGER,
    active_report_id INTEGER,
    predicted_specs TEXT NOT NULL DEFAULT '[]',
    pinned INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_blends_status ON blends (status, pinned DESC, updated_at DESC);
CREATE INDEX IF NOT EXISTS ix_blends_movement ON blends (movement_id);

CREATE TABLE IF NOT EXISTS blend_components (
    id INTEGER PRIMARY KEY,
    blend_id INTEGER NOT NULL REFERENCES blends(id) ON DELETE CASCADE,
    source_kind TEXT NOT NULL DEFAULT 'TANK' CHECK (source_kind IN {_in(BLEND_SOURCE_KINDS)}),
    tank_id TEXT REFERENCES tanks(id) ON DELETE SET NULL,
    delivery_unit_id INTEGER REFERENCES delivery_units(id) ON DELETE SET NULL,
    source_blend_id INTEGER REFERENCES blends(id) ON DELETE SET NULL,
    coa_id INTEGER,
    {', '.join(k + ' ' + typ for k, typ in COMPONENT_PROVENANCE.items())},
    label TEXT NOT NULL,
    volume_bbl REAL NOT NULL DEFAULT 0,
    input_qty REAL,
    input_unit TEXT NOT NULL DEFAULT 'BBL' CHECK (input_unit IN {_in(BLEND_UNITS)}),
    bbl_per_unit REAL,
    min_bbl REAL,
    max_bbl REAL,
    is_fixed INTEGER NOT NULL DEFAULT 0,
    cost_per_bbl REAL,
    specs_snapshot TEXT NOT NULL DEFAULT '[]',
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_blend_components_blend ON blend_components (blend_id, sort_order, id);
{FORECAST_TABLE};
{REPORT_TABLE};

-- Structured operational delay & hold records (linked to a movement, or standalone historical/post-mortem records).
CREATE TABLE IF NOT EXISTS movement_delays (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER REFERENCES movements(id) ON DELETE CASCADE,
    location TEXT,
    move_label TEXT,
    date_window TEXT,
    category TEXT NOT NULL DEFAULT 'terminal_qa' CHECK (category IN {_in(DELAY_CATEGORIES)}),
    lost_hours REAL NOT NULL DEFAULT 0,
    started_at TEXT,
    ended_at TEXT,
    h2s_ppm REAL,
    bostco_order_text TEXT,
    tanks_text TEXT,
    corridor_id TEXT,
    tsa_clause TEXT,
    cost_exposure_usd REAL,
    summary TEXT NOT NULL DEFAULT '',
    planning_rule TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_movement_delays_move ON movement_delays (movement_id, id);

-- Deduplicated Kinder Morgan BOSTCO Terminal 024 Portal Line Segment events.
CREATE TABLE IF NOT EXISTS bostco_line_events (
    id INTEGER PRIMARY KEY,
    movement_id INTEGER REFERENCES movements(id) ON DELETE SET NULL,
    event_ts TEXT NOT NULL,
    event_iso TEXT NOT NULL,
    line_segment TEXT NOT NULL,
    volume_bbl REAL NOT NULL DEFAULT 0,
    uom TEXT NOT NULL DEFAULT 'BBL',
    container TEXT NOT NULL DEFAULT '',
    product TEXT NOT NULL DEFAULT 'FUEL OIL',
    alt_product TEXT NOT NULL DEFAULT '',
    before_status TEXT NOT NULL DEFAULT '',
    after_status TEXT NOT NULL DEFAULT '',
    term_nbr TEXT NOT NULL DEFAULT '024',
    order_nbr INTEGER NOT NULL,
    order_dtl_nbr INTEGER NOT NULL DEFAULT 1,
    order_sequence_nbr INTEGER NOT NULL DEFAULT 10,
    order_full TEXT NOT NULL,
    tracked TEXT NOT NULL DEFAULT 'Y',
    gauge_link TEXT NOT NULL DEFAULT '',
    corridor_id TEXT NOT NULL,
    source_file TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    UNIQUE(term_nbr, order_nbr, order_dtl_nbr, order_sequence_nbr, line_segment)
);
CREATE INDEX IF NOT EXISTS ix_bostco_line_order ON bostco_line_events (order_nbr, order_sequence_nbr);
CREATE INDEX IF NOT EXISTS ix_bostco_line_move ON bostco_line_events (movement_id);

CREATE TABLE IF NOT EXISTS import_review_choices (
    movement_id INTEGER NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
    source TEXT NOT NULL, source_id INTEGER NOT NULL, field TEXT NOT NULL, token TEXT NOT NULL,
    PRIMARY KEY (movement_id,source,source_id,field)
);
CREATE TABLE IF NOT EXISTS bostco_unlinked_orders (order_nbr INTEGER PRIMARY KEY);

CREATE TABLE IF NOT EXISTS bostco_import_batches (
    id INTEGER PRIMARY KEY,
    filename TEXT NOT NULL,
    rows_processed INTEGER NOT NULL DEFAULT 0,
    rows_inserted INTEGER NOT NULL DEFAULT 0,
    rows_skipped INTEGER NOT NULL DEFAULT 0,
    date_min TEXT NOT NULL DEFAULT '',
    date_max TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    imported_by TEXT
);

-- Month-end reconciliation state and notes (one row per YYYY-MM once touched).
CREATE TABLE IF NOT EXISTS month_ends (
    month TEXT PRIMARY KEY,
    reconciled INTEGER NOT NULL DEFAULT 0,
    reconciled_at TEXT,
    lsfo_linkage TEXT,
    hsfo_linkage TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')),
    updated_by TEXT
);

-- Documents filed for a month's end-of-month reconciliation (BOSTCO ending gauges report, inventory statement, etc.).
-- document_id is documents.id (kept in step by the API when documents are deleted or moved, like coas).
CREATE TABLE IF NOT EXISTS month_end_docs (
    month TEXT NOT NULL,
    document_id INTEGER NOT NULL UNIQUE,
    PRIMARY KEY (month, document_id)
);
CREATE INDEX IF NOT EXISTS ix_month_end_docs_month ON month_end_docs (month);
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
# Columns whose values a CHECK constraint used to fix. Their lists can be added to in Settings since schema 7.
OPEN_LIST_COLUMNS = {
    "movements": ("movement_type", "location", "inspector"),
    "deal_legs": ("grade", "incoterm"),
    "documents": ("doc_type",),
}
# Columns deal_legs gained in schemas 10, 13 and 14, with the type each is added as.
ADJUSTMENT_COLUMNS = {"api_gravity": "REAL", "api_slider": "INTEGER NOT NULL DEFAULT 0",
                      "visc_slider": "INTEGER NOT NULL DEFAULT 0", "flash_slider": "INTEGER NOT NULL DEFAULT 0",
                      "platts_spec": "TEXT"}
# Columns tanks and movements gained in schema 17 for BOSTCO piping corridors, throughput & delay milestones.
TANK_V17_COLUMNS = {
    "nominal_shell_bbl": "REAL",
    "is_active_lease": "INTEGER NOT NULL DEFAULT 1",
    "mwc_usd": "REAL",
    "lease_end": "TEXT",
    "notice_days": "INTEGER",
    "notice_deadline": "TEXT",
    "allowed_corridors": "TEXT",
}
MOVEMENT_V17_COLUMNS = {
    "corridor_id": "TEXT",
    "depends_on_id": "INTEGER",
    "nominated_at": "TEXT",
    "terminal_cleared_at": "TEXT",
    "tendered_at": "TEXT",
    "berthed_at": "TEXT",
    "commenced_at": "TEXT",
    "completed_at": "TEXT",
    "line_cleared_at": "TEXT",
    "pause_hours": "REAL",
    "pause_reason": "TEXT",
    "backload_first": "INTEGER NOT NULL DEFAULT 0",
    "multi_grade": "INTEGER NOT NULL DEFAULT 0",
    "bostco_order_nbr": "INTEGER",
}


def _closed_lists(conn) -> list[str]:
    """Tables that still carry a CHECK constraint on a column whose list is now open."""
    tables = []
    for table, columns in OPEN_LIST_COLUMNS.items():
        row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
        if row and any(re.search(rf"\b{column}\s+IN\s*\(", row[0]) for column in columns):
            tables.append(table)
    return tables


def pending_upgrades(conn) -> list[str]:
    """Upgrade steps an existing database still needs, worked out from its actual shape."""
    steps = []
    columns = {r[1] for r in conn.execute("PRAGMA table_info(movements)")}
    if columns & set(RETIRED_MOVEMENT_FIELDS):
        steps.append("retired_fields")
    if "updated_by" not in columns:
        steps.append("updated_by")
    deal_columns = {r[1] for r in conn.execute("PRAGMA table_info(deal_legs)")}
    if "sort_order" not in deal_columns:
        steps.append("deal_order")
    if not set(ADJUSTMENT_COLUMNS) <= deal_columns:
        steps.append("adjustments")
    term_cols = {r[1] for r in conn.execute("PRAGMA table_info(term_contracts)")}
    if "term_month" not in deal_columns or (term_cols and "archived" not in term_cols):
        steps.append("terms")
    if _closed_lists(conn):
        steps.append("open_lists")
    du_row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'delivery_units'").fetchone()
    if du_row and "'RAIL'" not in du_row[0]:
        steps.append("unit_types")
    tank_cols = {r[1] for r in conn.execute("PRAGMA table_info(tanks)")}
    if tank_cols and "critical_heel" not in tank_cols:
        steps.append("tank_critical_heel")
    if (tank_cols and not set(TANK_V17_COLUMNS) <= tank_cols) or not set(MOVEMENT_V17_COLUMNS) <= columns:
        steps.append("bostco_delays_v17")
    if "hose_off_at" not in columns:
        steps.append("separate_hose_off")
    me_cols = {r[1] for r in conn.execute("PRAGMA table_info(month_ends)")}
    if me_cols and not {"lsfo_linkage", "hsfo_linkage"} <= me_cols:
        steps.append("month_end_linkages")
    bc_row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'blend_components'").fetchone()
    if bc_row:
        bc_cols = {r[1] for r in conn.execute("PRAGMA table_info(blend_components)")}
        if "'BLEND'" not in bc_row[0] or "source_blend_id" not in bc_cols:
            steps.append("blend_source_kind_v18")
        if (not COMPONENT_PROVENANCE.keys() <= bc_cols or
                "active_report_id" not in {r[1] for r in conn.execute("PRAGMA table_info(blends)")} or
                "document_high_water" not in {r[1] for r in conn.execute("PRAGMA table_info(blend_forecasts)")}):
            steps.append("blend_provenance_v20")
        if "bbl_per_unit" not in bc_cols or "quantity_entry_unit" not in {
                r[1] for r in conn.execute("PRAGMA table_info(blends)")}:
            steps.append("blend_quantity_entry")
    # Only schema 5 kept MT quantities in thousands of metric tons. Nothing in the shape shows it, so the version decides.
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        version = int(row[0]) if row else None
    except (sqlite3.OperationalError, TypeError, ValueError):
        version = None
    if version == 5:
        steps.append("mt_single_tons")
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


def _rebuild(conn, table: str) -> None:
    """Recreate a table as SCHEMA defines it today, keeping every row. SQLite cannot alter a CHECK constraint.

    The caller must have foreign keys switched off (see upgrade): the old table is dropped and the new one
    takes its name, so the tables that point at it go on doing so and nothing is cascaded away."""
    scratch = sqlite3.connect(":memory:")
    try:
        scratch.executescript(SCHEMA)
        create = scratch.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()[0]
        indexes = [r[0] for r in scratch.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? AND sql IS NOT NULL", (table,))]
        columns = [r[1] for r in scratch.execute(f"PRAGMA table_info({table})")]
    finally:
        scratch.close()
    existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    kept = ", ".join(c for c in columns if c in existing)
    conn.execute(f"DROP TABLE IF EXISTS {table}_rebuilt")
    conn.execute(create.replace(f"CREATE TABLE {table}", f"CREATE TABLE {table}_rebuilt", 1))
    conn.execute(f"INSERT INTO {table}_rebuilt ({kept}) SELECT {kept} FROM {table}")
    conn.execute(f"DROP TABLE {table}")  # its indexes go with it
    conn.execute(f"ALTER TABLE {table}_rebuilt RENAME TO {table}")
    for index in indexes:
        conn.execute(index)


def upgrade(conn, safety_copy: bool = True) -> list[str]:
    """Bring an existing database up to the current schema. All steps commit together or not at all."""
    steps = pending_upgrades(conn)
    if not steps:
        return []
    deal_cols = {r[1] for r in conn.execute("PRAGMA table_info(deal_legs)")}
    additive_only = (
        set(steps) <= {"adjustments", "tank_critical_heel", "bostco_delays_v17", "month_end_linkages", "separate_hose_off", "blend_quantity_entry"}
        and ("adjustments" not in steps or {"api_gravity", "api_slider", "visc_slider"} <= deal_cols)
    )
    copy = _safety_copy(conn) if (safety_copy and not additive_only) else None
    if conn.in_transaction:
        conn.commit()
    # Rebuilding a table that other tables point at needs foreign keys off, and SQLite only lets that be
    # changed between transactions. They go back on whether the upgrade commits or not.
    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    if "open_lists" in steps or "unit_types" in steps or "blend_source_kind_v18" in steps:
        conn.execute("PRAGMA foreign_keys = OFF")
    try:
        _run_upgrade(conn, steps)
    finally:
        if foreign_keys:
            conn.execute("PRAGMA foreign_keys = ON")
    log.info("Database upgraded to schema %s (%s); copy of the previous state: %s",
             SCHEMA_VERSION, ", ".join(steps), copy or "not taken")
    return steps


def _upgrade_blend_provenance(conn):
    """Keep the saved values, not today's recomputation. An old link proves neither sample type nor timing."""
    conn.execute(FORECAST_TABLE)
    conn.execute(REPORT_TABLE)
    if "document_high_water" not in {r[1] for r in conn.execute("PRAGMA table_info(blend_forecasts)")}:
        conn.execute("ALTER TABLE blend_forecasts ADD COLUMN document_high_water INTEGER")
    have = {r[1] for r in conn.execute("PRAGMA table_info(blend_components)")}
    for key, typ in COMPONENT_PROVENANCE.items():
        if key not in have:
            conn.execute(f"ALTER TABLE blend_components ADD COLUMN {key} {typ}")
    if "active_report_id" not in {r[1] for r in conn.execute("PRAGMA table_info(blends)")}:
        conn.execute("ALTER TABLE blends ADD COLUMN active_report_id INTEGER")

    def unpack(raw, default):
        try:
            return json.loads(raw) if raw else default
        except (ValueError, TypeError):
            return raw  # preserve even unrecognized historical content

    for b in conn.execute("SELECT * FROM blends b WHERE NOT EXISTS "
                          "(SELECT 1 FROM blend_forecasts f WHERE f.blend_id=b.id)"):
        recipe = []
        for r in conn.execute("SELECT * FROM blend_components WHERE blend_id=? ORDER BY sort_order,id", (b["id"],)):
            c = dict(r)
            c["specs"] = unpack(c.pop("specs_snapshot"), [])
            recipe.append(c)
        snapshot = {"predicted_specs": unpack(b["predicted_specs"], []), "recipe": recipe,
                    "model_config": unpack(b["model_config"], {}), "spec_profile": b["spec_profile"],
                    "custom_limits": unpack(b["custom_limits"], {}), "target_total_bbl": b["target_total_bbl"],
                    "blend_mode": b["blend_mode"], "last_saved_at": b["updated_at"]}
        fid = conn.execute("INSERT INTO blend_forecasts (blend_id,version,timing,snapshot) "
                           "VALUES (?,1,'historical_unknown',?)", (b["id"], json.dumps(snapshot))).lastrowid
        cid = b["actual_coa_id"]
        if cid is not None:
            lab = conn.execute("SELECT c.tank_id,c.sample_date,c.lab,c.document_id,c.specs,d.filename,d.sha256 "
                               "FROM coas c LEFT JOIN documents d ON c.document_id=d.id WHERE c.id=?", (cid,)).fetchone()
            report = dict(lab) if lab else {}
            report.update(measured_specs=unpack(report.pop("specs", None), []), sample_type="unknown",
                          actual_basis="unknown", actual_recipe=[], source_missing=not bool(lab))
            rid = conn.execute("INSERT INTO blend_reports (blend_id,forecast_id,series_key,revision,coa_id,timing,snapshot) "
                               "VALUES (?,?,?,1,?,'historical_unknown',?)",
                               (b["id"], fid, f"coa:{cid}", cid, json.dumps(report))).lastrowid
            conn.execute("UPDATE blends SET active_report_id=? WHERE id=?", (rid, b["id"]))


def _run_upgrade(conn, steps: list[str]) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        if "retired_fields" in steps:
            _retire_movement_fields(conn)
        if "updated_by" in steps:
            conn.execute("ALTER TABLE movements ADD COLUMN updated_by TEXT")
        if "deal_order" in steps:
            conn.execute("ALTER TABLE deal_legs ADD COLUMN sort_order INTEGER")
        if "adjustments" in steps:
            have = {r[1] for r in conn.execute("PRAGMA table_info(deal_legs)")}
            for column, kind in ADJUSTMENT_COLUMNS.items():
                if column not in have:
                    conn.execute(f"ALTER TABLE deal_legs ADD COLUMN {column} {kind}")
        if "terms" in steps:
            have = {r[1] for r in conn.execute("PRAGMA table_info(deal_legs)")}
            if "term_month" not in have:
                conn.execute("ALTER TABLE deal_legs ADD COLUMN term_month TEXT")
            term_cols = {r[1] for r in conn.execute("PRAGMA table_info(term_contracts)")}
            if term_cols and "archived" not in term_cols:
                _rebuild(conn, "term_contracts")
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS term_months (term_stem TEXT NOT NULL, month TEXT NOT NULL, "
                f"target_qty REAL, target_unit TEXT CHECK (target_unit IS NULL OR target_unit IN {_in(UNITS)}), "
                f"notes TEXT, PRIMARY KEY (term_stem, month))"
            )
        if "open_lists" in steps:  # after the columns are in place: a rebuilt table has today's columns
            for table in _closed_lists(conn):
                _rebuild(conn, table)
        if "unit_types" in steps:
            _rebuild(conn, "delivery_units")
        if "blend_source_kind_v18" in steps:
            _rebuild(conn, "blend_components")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_blend_components_source_blend ON blend_components (source_blend_id)")
        if "blend_provenance_v20" in steps:
            _upgrade_blend_provenance(conn)
        if "blend_quantity_entry" in steps:
            if "quantity_entry_unit" not in {r[1] for r in conn.execute("PRAGMA table_info(blends)")}:
                conn.execute("ALTER TABLE blends ADD COLUMN quantity_entry_unit TEXT")
            if "bbl_per_unit" not in {r[1] for r in conn.execute("PRAGMA table_info(blend_components)")}:
                conn.execute("ALTER TABLE blend_components ADD COLUMN bbl_per_unit REAL")
            # Also applies if the source-kind migration already rebuilt the table.
            # Old saves kept the resolved barrels and car count, but not a custom car size.
            conn.execute("UPDATE blend_components SET bbl_per_unit=volume_bbl/input_qty "
                         "WHERE bbl_per_unit IS NULL AND input_unit='CARS' AND volume_bbl>0 AND input_qty>0 "
                         "AND ABS(volume_bbl-550*input_qty)>0.01")
        if "separate_hose_off" in steps and "hose_off_at" not in {r[1] for r in conn.execute("PRAGMA table_info(movements)")}:
            conn.execute("ALTER TABLE movements ADD COLUMN hose_off_at TEXT")
        if "tank_critical_heel" in steps:
            tank_cols = {r[1] for r in conn.execute("PRAGMA table_info(tanks)")}
            if "critical_heel" not in tank_cols:
                conn.execute("ALTER TABLE tanks ADD COLUMN critical_heel REAL")
            for tid, gross, min_circ in conn.execute("SELECT id, gross_safe_fill, min_circ FROM tanks").fetchall():
                conn.execute(
                    "UPDATE tanks SET critical_heel = ? WHERE id = ? AND critical_heel IS NULL",
                    (default_critical_heel(gross, min_circ), tid),
                )
        if "bostco_delays_v17" in steps:
            tank_cols = {r[1] for r in conn.execute("PRAGMA table_info(tanks)")}
            added_active_lease = "is_active_lease" not in tank_cols
            for col, kind in TANK_V17_COLUMNS.items():
                if col not in tank_cols:
                    conn.execute(f"ALTER TABLE tanks ADD COLUMN {col} {kind}")
            move_cols = {r[1] for r in conn.execute("PRAGMA table_info(movements)")}
            for col, kind in MOVEMENT_V17_COLUMNS.items():
                if col not in move_cols:
                    conn.execute(f"ALTER TABLE movements ADD COLUMN {col} {kind}")
            for tid, gross, cur_active in conn.execute("SELECT id, gross_safe_fill, is_active_lease FROM tanks").fetchall():
                lease = TANK_LEASE_SEED.get(tid) or {}
                active_val = lease.get("is_active_lease", 1) if added_active_lease else (1 if cur_active is None else cur_active)
                conn.execute(
                    """UPDATE tanks SET
                        nominal_shell_bbl = COALESCE(nominal_shell_bbl, ?),
                        is_active_lease = ?,
                        mwc_usd = COALESCE(mwc_usd, ?),
                        lease_end = COALESCE(lease_end, ?),
                        notice_days = COALESCE(notice_days, ?),
                        notice_deadline = COALESCE(notice_deadline, ?),
                        allowed_corridors = COALESCE(allowed_corridors, ?)
                       WHERE id = ?""",
                    (
                        lease.get("nominal_shell_bbl", default_nominal_shell(gross)),
                        active_val,
                        lease.get("mwc_usd"),
                        lease.get("lease_end"),
                        lease.get("notice_days"),
                        lease.get("notice_deadline"),
                        json.dumps(lease["allowed_corridors"]) if lease.get("allowed_corridors") else None,
                        tid,
                    ),
                )
        if "month_end_linkages" in steps:
            me_cols = {r[1] for r in conn.execute("PRAGMA table_info(month_ends)")}
            if "lsfo_linkage" not in me_cols:
                conn.execute("ALTER TABLE month_ends ADD COLUMN lsfo_linkage TEXT")
            if "hsfo_linkage" not in me_cols:
                conn.execute("ALTER TABLE month_ends ADD COLUMN hsfo_linkage TEXT")
        if "mt_single_tons" in steps:
            # 7 MT (thousand metric tons in schema 5) goes back to 7,000 MT; bbl per metric ton stays as it is.
            # 100 or more was typed in single tons while schema 5 was in use, so it is already right.
            conn.execute("UPDATE deal_legs SET contract_qty = ROUND(contract_qty * 1000.0, 3) "
                         "WHERE contract_unit = 'MT' AND contract_qty < 100")
        # Recorded with the steps, so a step that converts values can never run twice.
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(SCHEMA_VERSION),))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def init_db(conn: sqlite3.Connection, safety_copy: bool = True) -> None:
    existing = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'movements'").fetchone() is not None
    conn.executescript(SCHEMA)
    if existing:
        upgrade(conn, safety_copy=safety_copy)
    conn.execute("CREATE INDEX IF NOT EXISTS ix_blend_components_source_blend ON blend_components (source_blend_id)")
    with conn:
        for order, (tid, grade, gross, net, circ, r_in, r_out, r_strip) in enumerate(TANK_SEED):
            crit = default_critical_heel(gross, circ)
            lease = TANK_LEASE_SEED.get(tid) or {}
            conn.execute(
                """INSERT INTO tanks (id, grade, gross_safe_fill, net_safe_fill, min_circ,
                                      critical_heel, rate_in, rate_out, rate_strip,
                                      nominal_shell_bbl, is_active_lease, mwc_usd, lease_end,
                                      notice_days, notice_deadline, allowed_corridors, sort_order)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO NOTHING""",
                (
                    tid, grade, gross, net, circ, crit, r_in, r_out, r_strip,
                    lease.get("nominal_shell_bbl", default_nominal_shell(gross)),
                    lease.get("is_active_lease", 1),
                    lease.get("mwc_usd"),
                    lease.get("lease_end"),
                    lease.get("notice_days"),
                    lease.get("notice_deadline"),
                    json.dumps(lease["allowed_corridors"]) if lease.get("allowed_corridors") else None,
                    order,
                ),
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
