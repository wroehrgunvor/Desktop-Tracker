"""
SQLite database layer and canonical BOSTCO Terminal 024 topology / TSA catalog.
Uses Python's built-in sqlite3 (no external packages required).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "bostco.db"


CORRIDOR_CATALOG: list[dict[str, Any]] = [
    {
        "corridor_id": "BD1A",
        "name": "Barge Dock 1A Header (BD1A)",
        "group_id": "bd1",
        "mode": "barge",
        "dock_node": "BD1",
        "default_line_fill_bbl": 1886,
        "default_pump_rate_bbl_hr": 3200,
        "default_strip_hrs": 6.0,
        "default_verify_hrs": 2.0,
        "shared_nodes": ["M10", "B6", "B5", "BD1"],
        "color_key": "bd1",
        "notes": "Primary Gunvor barge line (200-3, 100-16, 30-1). Heavy self-queuing risk when >2 barges overlap.",
    },
    {
        "corridor_id": "BD1B",
        "name": "Barge Dock 1B Header (BD1B)",
        "group_id": "bd1",
        "mode": "barge",
        "dock_node": "BD1",
        "default_line_fill_bbl": 1900,
        "default_pump_rate_bbl_hr": 3200,
        "default_strip_hrs": 6.0,
        "default_verify_hrs": 2.0,
        "shared_nodes": ["M10", "B6", "B5", "BD1"],
        "color_key": "bd1",
        "notes": "Paired Barge Dock 1 header sharing BD1 berth approach and Pipe Bridges 6 -> 5.",
    },
    {
        "corridor_id": "BD2A",
        "name": "Barge Dock 2A Header (BD2A)",
        "group_id": "bd2_3",
        "mode": "barge",
        "dock_node": "BD2",
        "default_line_fill_bbl": 2006,
        "default_pump_rate_bbl_hr": 3200,
        "default_strip_hrs": 6.0,
        "default_verify_hrs": 2.0,
        "shared_nodes": ["M10", "B6", "B5", "BD2"],
        "color_key": "bd2_3",
        "notes": "Used by Tank 200-7 in Oct / Nov 1; zero Gunvor orders after Nov 7. Potential relief dock if jumpered.",
    },
    {
        "corridor_id": "BD3A",
        "name": "Barge Dock 3A Header (BD3A)",
        "group_id": "bd2_3",
        "mode": "barge",
        "dock_node": "BD3",
        "default_line_fill_bbl": 1986,
        "default_pump_rate_bbl_hr": 3200,
        "default_strip_hrs": 6.0,
        "default_verify_hrs": 2.0,
        "shared_nodes": ["M10", "B6", "B5", "BD3"],
        "color_key": "bd2_3",
        "notes": "Active Nov 4-7; idle for Gunvor after Nov 7. Candidate relief berth for BD1 congestion.",
    },
    {
        "corridor_id": "BD3B",
        "name": "Barge Dock 3B Header (BD3B)",
        "group_id": "bd2_3",
        "mode": "barge",
        "dock_node": "BD3",
        "default_line_fill_bbl": 813,
        "default_pump_rate_bbl_hr": 3000,
        "default_strip_hrs": 5.0,
        "default_verify_hrs": 2.0,
        "shared_nodes": ["B5", "BD3"],
        "color_key": "bd2_3",
        "notes": "Observed on Tank 200-7 (Order 152537).",
    },
    {
        "corridor_id": "SD1B_MAIN",
        "name": 'Ship Dock 1 Main 30" Header (SD1B)',
        "group_id": "sd_main",
        "mode": "ship",
        "dock_node": "SD1",
        "default_line_fill_bbl": 10616,
        "default_pump_rate_bbl_hr": 12000,
        "default_strip_hrs": 36.0,
        "default_verify_hrs": 3.0,
        "shared_nodes": ["M1", "M10", "B6", "B5", "SD1"],
        "color_key": "sd_main",
        "notes": "10,616 BBL deep-draft HSFO header. DAIQUIRI shoreline strip to 100-14 required 53 hours post-discharge.",
    },
    {
        "corridor_id": "SD2A_MAIN",
        "name": 'Ship Dock 2 Main 30" Header (SD2A)',
        "group_id": "sd_main",
        "mode": "ship",
        "dock_node": "SD2",
        "default_line_fill_bbl": 10587,
        "default_pump_rate_bbl_hr": 12000,
        "default_strip_hrs": 36.0,
        "default_verify_hrs": 3.0,
        "shared_nodes": ["M1", "M10", "B6", "B5", "SD2"],
        "color_key": "sd_main",
        "notes": "10,587 BBL deep-draft Ship Dock 2 header.",
    },
    {
        "corridor_id": "SD12_SEG",
        "name": "SD1/2 Segregated LSFO Dock Jumper",
        "group_id": "sd_seg",
        "mode": "ship",
        "dock_node": "SD1_2",
        "default_line_fill_bbl": 1338,
        "default_pump_rate_bbl_hr": 5500,
        "default_strip_hrs": 8.0,
        "default_verify_hrs": 6.0,
        "shared_nodes": ["M10", "B6", "M5", "M4", "B5", "B4", "SD1_2"],
        "color_key": "sd_seg",
        "notes": "TSA Schedule A-1 Note (5) <=0.50% S line + 212 BBL dock-base jumper. Multi-grade ships add +4-12h lab/line verify.",
    },
    {
        "corridor_id": "SPINE_XFER",
        "name": "Tank-to-Tank Manifold Spine (M10 <-> M1)",
        "group_id": "spine",
        "mode": "transfer",
        "dock_node": "NONE",
        "default_line_fill_bbl": 1044,
        "default_pump_rate_bbl_hr": 2800,
        "default_strip_hrs": 4.0,
        "default_verify_hrs": 1.5,
        "shared_nodes": ["M10", "M9", "M8", "M7", "M6", "B6", "M5", "B5", "M3", "M2", "M1"],
        "color_key": "spine",
        "notes": "Internal tank transfers (1,811 BBL full run). Shares B6/M5/B5 with marine & rail; counts toward Prepaid Throughput on inbound tank.",
    },
    {
        "corridor_id": "RAIL_RC",
        "name": "Railcar Unloading Header (RC -> Spine)",
        "group_id": "rail",
        "mode": "rail",
        "dock_node": "RAIL",
        "default_line_fill_bbl": 768,
        "default_pump_rate_bbl_hr": 1400,
        "default_strip_hrs": 4.0,
        "default_verify_hrs": 1.0,
        "shared_nodes": ["RC", "M10", "B6", "M5"],
        "color_key": "rail",
        "notes": "M-F only (holidays excluded). Feeds 30-1 & 100-16 via M10 -> B6 -> M5; locked out when marine/spine moves use M10/B6/M5.",
    },
    {
        "corridor_id": "NO_LINE",
        "name": "In-Tank / Vacuum Truck / Non-Pipeline Op",
        "group_id": "noline",
        "mode": "vactruck",
        "dock_node": "NONE",
        "default_line_fill_bbl": 0,
        "default_pump_rate_bbl_hr": 250,
        "default_strip_hrs": 2.0,
        "default_verify_hrs": 0.0,
        "shared_nodes": [],
        "color_key": "noline",
        "notes": "Tracked=N work orders (vac-truck bottoms recovery, tank heating/mixing, scavenger treatment).",
    },
]


DEFAULT_TANKS: list[dict[str, Any]] = [
    {
        "tank_id": "200-3",
        "shell_capacity_bbl": 200000,
        "working_capacity_bbl": 184000,
        "heel_min_bbl": 4500,
        "current_stock_bbl": 138000,
        "commodity_spec": "HSFO / VLSFO (<0.5% S)",
        "mwc_usd": 150000.00,
        "term_end_date": "2027-08-31",
        "renewal_type": "Rolling 2-Year",
        "notice_days": 120,
        "notice_deadline": "2027-05-03",
        "is_active_lease": 1,
        "allowed_corridors": ["BD1A", "BD1B", "SD12_SEG", "SD1B_MAIN", "SPINE_XFER"],
        "notes": "Primary VLSFO/FO hub ($150k/mo). Out-transfers required to clear headroom before inbound barges (MM-40 / Valero pattern).",
    },
    {
        "tank_id": "100-16",
        "shell_capacity_bbl": 100000,
        "working_capacity_bbl": 91000,
        "heel_min_bbl": 2800,
        "current_stock_bbl": 72000,
        "commodity_spec": "HSFO (>0.5% S) / LSFO",
        "mwc_usd": 75000.00,
        "term_end_date": "2027-08-31",
        "renewal_type": "Rolling 2-Year",
        "notice_days": 120,
        "notice_deadline": "2027-05-03",
        "is_active_lease": 1,
        "allowed_corridors": ["BD1A", "BD1B", "SD12_SEG", "RAIL_RC", "SPINE_XFER"],
        "notes": "Receives barges (BD1A/1B) and railcars (RC). Hit 11h 40m mid-discharge tank-full stop on WEB 280/281.",
    },
    {
        "tank_id": "100-14",
        "shell_capacity_bbl": 100000,
        "working_capacity_bbl": 91000,
        "heel_min_bbl": 2800,
        "current_stock_bbl": 64000,
        "commodity_spec": "HSFO (>0.5% S)",
        "mwc_usd": 77576.05,
        "term_end_date": "Month-to-Month",
        "renewal_type": "Month-to-Month",
        "notice_days": 25,
        "notice_deadline": "25 Days Prior to Month-End",
        "is_active_lease": 1,
        "allowed_corridors": ["SD1B_MAIN", "SD2A_MAIN", "BD1A", "BD1B", "SPINE_XFER"],
        "notes": "Month-to-month commercial lever ($77.6k/mo, 25d notice). DAIQUIRI 10,616 BBL SD1B strip took 53h into 100-14.",
    },
    {
        "tank_id": "30-1",
        "shell_capacity_bbl": 30000,
        "working_capacity_bbl": 27200,
        "heel_min_bbl": 1500,
        "current_stock_bbl": 19500,
        "commodity_spec": "HSFO / LSFO Swing & Rail",
        "mwc_usd": 22500.00,
        "term_end_date": "2027-08-31",
        "renewal_type": "Rolling 2-Year",
        "notice_days": 120,
        "notice_deadline": "2027-05-03",
        "is_active_lease": 1,
        "allowed_corridors": ["BD1A", "SD12_SEG", "RAIL_RC", "SPINE_XFER", "NO_LINE"],
        "notes": "Tightest swing tank (27.2k working bbl): railcars, vac-trucks, barges, and ship parcels all contend here.",
    },
    {
        "tank_id": "30-2",
        "shell_capacity_bbl": 30000,
        "working_capacity_bbl": 27200,
        "heel_min_bbl": 1500,
        "current_stock_bbl": 14000,
        "commodity_spec": "Dedicated LSFO (<0.5% S)",
        "mwc_usd": 22500.00,
        "term_end_date": "2027-08-31",
        "renewal_type": "Rolling 2-Year",
        "notice_days": 120,
        "notice_deadline": "2027-05-03",
        "is_active_lease": 1,
        "allowed_corridors": ["SD12_SEG", "BD1A", "BD1B", "SPINE_XFER"],
        "notes": "Dedicated <0.50% S LSFO tank under Amendment No. 9.",
    },
    {
        "tank_id": "200-7",
        "shell_capacity_bbl": 200000,
        "working_capacity_bbl": 184000,
        "heel_min_bbl": 4500,
        "current_stock_bbl": 0,
        "commodity_spec": "Legacy HSFO/LSFO (Exited)",
        "mwc_usd": 0.00,
        "term_end_date": "Exited",
        "renewal_type": "Exited",
        "notice_days": 0,
        "notice_deadline": "N/A",
        "is_active_lease": 0,
        "allowed_corridors": ["BD2A", "BD3B", "BD1B", "SD1B_MAIN", "SPINE_XFER"],
        "notes": "Legacy tank active in Oct/early Nov on BD2A & BD3B; transferred to Vitol 200-11 in mid-Nov.",
    },
]


def get_connection() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    conn = get_connection()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS corridors (
                corridor_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                group_id TEXT NOT NULL,
                mode TEXT NOT NULL,
                dock_node TEXT NOT NULL,
                default_line_fill_bbl REAL NOT NULL,
                default_pump_rate_bbl_hr REAL NOT NULL,
                default_strip_hrs REAL NOT NULL,
                default_verify_hrs REAL NOT NULL,
                shared_nodes_json TEXT NOT NULL,
                color_key TEXT NOT NULL,
                notes TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tanks (
                tank_id TEXT PRIMARY KEY,
                shell_capacity_bbl REAL NOT NULL,
                working_capacity_bbl REAL NOT NULL,
                heel_min_bbl REAL NOT NULL,
                current_stock_bbl REAL NOT NULL,
                commodity_spec TEXT NOT NULL,
                mwc_usd REAL NOT NULL,
                term_end_date TEXT NOT NULL,
                renewal_type TEXT NOT NULL,
                notice_days INTEGER NOT NULL,
                notice_deadline TEXT NOT NULL,
                is_active_lease INTEGER NOT NULL DEFAULT 1,
                allowed_corridors_json TEXT NOT NULL,
                notes TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS line_segment_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_ts TEXT NOT NULL,
                event_iso TEXT NOT NULL,
                line_segment TEXT NOT NULL,
                volume_bbl REAL NOT NULL,
                uom TEXT NOT NULL,
                container TEXT NOT NULL,
                product TEXT NOT NULL,
                alt_product TEXT NOT NULL,
                before_status TEXT NOT NULL,
                after_status TEXT NOT NULL,
                term_nbr TEXT NOT NULL,
                order_nbr INTEGER NOT NULL,
                order_dtl_nbr INTEGER NOT NULL,
                order_sequence_nbr INTEGER NOT NULL,
                order_full TEXT NOT NULL,
                tracked TEXT NOT NULL,
                gauge_link TEXT NOT NULL,
                corridor_id TEXT NOT NULL,
                source_file TEXT NOT NULL,
                UNIQUE(term_nbr, order_nbr, order_dtl_nbr, order_sequence_nbr, line_segment)
            );

            CREATE TABLE IF NOT EXISTS planned_movements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conveyance_name TEXT NOT NULL,
                counterparty TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL,
                direction TEXT NOT NULL,
                tank_id TEXT NOT NULL,
                target_tank_id TEXT NOT NULL DEFAULT '',
                corridor_id TEXT NOT NULL,
                volume_bbl REAL NOT NULL,
                grade TEXT NOT NULL DEFAULT 'VLSFO',
                h2s_vapor_ppm REAL NOT NULL DEFAULT 0,
                tender_iso TEXT NOT NULL,
                planned_start_iso TEXT NOT NULL,
                est_pump_hrs REAL NOT NULL,
                est_strip_hrs REAL NOT NULL,
                est_verify_hrs REAL NOT NULL,
                backload_first INTEGER NOT NULL DEFAULT 0,
                multi_grade INTEGER NOT NULL DEFAULT 0,
                railcar_count INTEGER NOT NULL DEFAULT 0,
                predecessor_id INTEGER,
                matched_order_nbr INTEGER,
                counts_prepaid_inbound INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'planned',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS delay_incidents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date_window TEXT NOT NULL,
                movement_title TEXT NOT NULL,
                matched_orders TEXT NOT NULL DEFAULT '',
                tanks_involved TEXT NOT NULL DEFAULT '',
                corridor_id TEXT NOT NULL DEFAULT '',
                primary_cause TEXT NOT NULL,
                wait_days REAL NOT NULL DEFAULT 0,
                nomination_iso TEXT NOT NULL DEFAULT '',
                response_iso TEXT NOT NULL DEFAULT '',
                h2s_ppm REAL,
                summary TEXT NOT NULL,
                planning_rule TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS import_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL,
                import_type TEXT NOT NULL,
                rows_processed INTEGER NOT NULL,
                rows_inserted INTEGER NOT NULL,
                rows_skipped INTEGER NOT NULL,
                date_min TEXT NOT NULL DEFAULT '',
                date_max TEXT NOT NULL DEFAULT '',
                imported_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            """
        )

        # Upsert canonical corridors
        for c in CORRIDOR_CATALOG:
            conn.execute(
                """
                INSERT INTO corridors (
                    corridor_id, name, group_id, mode, dock_node,
                    default_line_fill_bbl, default_pump_rate_bbl_hr,
                    default_strip_hrs, default_verify_hrs,
                    shared_nodes_json, color_key, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(corridor_id) DO UPDATE SET
                    name=excluded.name,
                    group_id=excluded.group_id,
                    mode=excluded.mode,
                    dock_node=excluded.dock_node,
                    default_line_fill_bbl=excluded.default_line_fill_bbl,
                    default_pump_rate_bbl_hr=excluded.default_pump_rate_bbl_hr,
                    default_strip_hrs=excluded.default_strip_hrs,
                    default_verify_hrs=excluded.default_verify_hrs,
                    shared_nodes_json=excluded.shared_nodes_json,
                    color_key=excluded.color_key,
                    notes=excluded.notes
                """,
                (
                    c["corridor_id"],
                    c["name"],
                    c["group_id"],
                    c["mode"],
                    c["dock_node"],
                    c["default_line_fill_bbl"],
                    c["default_pump_rate_bbl_hr"],
                    c["default_strip_hrs"],
                    c["default_verify_hrs"],
                    json.dumps(c["shared_nodes"]),
                    c["color_key"],
                    c["notes"],
                ),
            )

        # Seed tanks if missing (preserve user-edited current_stock_bbl on existing rows)
        for t in DEFAULT_TANKS:
            conn.execute(
                """
                INSERT INTO tanks (
                    tank_id, shell_capacity_bbl, working_capacity_bbl, heel_min_bbl,
                    current_stock_bbl, commodity_spec, mwc_usd, term_end_date,
                    renewal_type, notice_days, notice_deadline, is_active_lease,
                    allowed_corridors_json, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tank_id) DO NOTHING
                """,
                (
                    t["tank_id"],
                    t["shell_capacity_bbl"],
                    t["working_capacity_bbl"],
                    t["heel_min_bbl"],
                    t["current_stock_bbl"],
                    t["commodity_spec"],
                    t["mwc_usd"],
                    t["term_end_date"],
                    t["renewal_type"],
                    t["notice_days"],
                    t["notice_deadline"],
                    t["is_active_lease"],
                    json.dumps(t["allowed_corridors"]),
                    t["notes"],
                ),
            )

        conn.commit()
    finally:
        conn.close()
