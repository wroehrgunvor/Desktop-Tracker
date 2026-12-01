"""
CSV Ingestion & Seeding Module for BOSTCO Map.
Supports:
  1. BOSTCO Kinder Morgan Portal Line Segment CSVs (idempotent deduplication)
  2. Gunvor Nomination / Tank-Book Schedule CSVs (flexible header mapping)
  3. Delay / Incident CSVs (e.g. table-2026-12-01-095137.csv)
  4. Initial seed from existing Downloads files if database is fresh.
"""

from __future__ import annotations

import argparse
import csv
import io
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from db import CORRIDOR_CATALOG, get_connection, init_db

CORRIDOR_DEFAULTS = {c["corridor_id"]: c for c in CORRIDOR_CATALOG}


def parse_bostco_ts(raw: str) -> str:
    """Convert 'MM/DD/YYYY HH:MM' or ISO strings into 'YYYY-MM-DDTHH:MM'."""
    s = (raw or "").strip()
    if not s:
        return ""
    for fmt in (
        "%m/%d/%Y %H:%M",
        "%m/%d/%Y %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%m/%d/%Y",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%dT%H:%M")
        except ValueError:
            continue
    return s


def classify_segment_corridor(segment_name: str, all_order_segments: list[str]) -> str:
    """Classify a single BOSTCO segment within the context of all segments in the same ORDER_NBR."""
    joined = " | ".join(s.upper() for s in all_order_segments)
    seg = (segment_name or "").strip().upper()

    if "RC PUMP DISCHARGE" in joined:
        return "RAIL_RC"
    if "SD1B " in joined or "COASTGUARD VALVE TO SD1\"" in joined or "COASTGUARD VALVE TO SD1" in [s.upper().strip() for s in all_order_segments]:
        return "SD1B_MAIN"
    if "SD2A " in joined or "COASTGUARD VALVE TO SD2" in [s.upper().strip() for s in all_order_segments]:
        return "SD2A_MAIN"
    if "BD1A" in joined:
        return "BD1A"
    if "BD1B" in joined:
        return "BD1B"
    if "BD2A" in joined or "COASTGUARD VALVE TO BD2" in joined:
        return "BD2A"
    if "BD3B" in joined:
        return "BD3B"
    if "BD3A" in joined or "COASTGUARD VALVE TO BD3" in joined:
        return "BD3A"
    if "COASTGUARD VALVE TO SD1/2" in joined or "BRIDGE 4 TO END" in joined or "BRDIGE 5 TO BRIDGE 4" in joined:
        return "SD12_SEG"
    if any(
        k in joined
        for k in (
            "MANIFOLD 3 TO MANIFOLD 2",
            "MANIFOLD 2 TO MANIFOLD 1",
            "MANIFOLD 8 TO MANIFOLD 7",
            "MANIFOLD 9 TO MANIFOLD 8",
            "MANIFOLD 10 TO MANIFOLD 9",
        )
    ):
        return "SPINE_XFER"
    if "MANIFOLD 10 TO BRIDGE 6" in joined and "BRIDGE 6 TO MANIFOLD 5" in joined:
        # Order 152380 pattern (30-1 x3 + M10->B6 + B6->M5)
        return "RAIL_RC"
    if seg == "NO LINE" or not seg:
        return "NO_LINE"
    return "SPINE_XFER"


def import_line_segment_csv_text(csv_text: str, filename: str = "upload.csv") -> dict[str, Any]:
    """Parse and upsert a BOSTCO Kinder Morgan Line Segment CSV string."""
    # Strip UTF-8 BOM if present
    cleaned = csv_text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(cleaned))
    raw_rows = list(reader)

    # Group segments per ORDER_NBR first so every row in an order gets coherent corridor classification
    segments_by_order: dict[int, list[str]] = {}
    parsed_items: list[dict[str, Any]] = []

    for r in raw_rows:
        order_raw = (r.get("ORDER_NBR") or "").strip()
        if not order_raw:
            continue
        try:
            order_nbr = int(float(order_raw))
        except ValueError:
            continue
        seg = (r.get("Line Segment") or "").strip()
        segments_by_order.setdefault(order_nbr, []).append(seg)
        parsed_items.append(r)

    conn = get_connection()
    inserted = 0
    skipped = 0
    iso_dates: list[str] = []

    try:
        for r in parsed_items:
            order_nbr = int(float((r.get("ORDER_NBR") or "0").strip()))
            order_dtl_nbr = int(float((r.get("ORDER_DTL_NBR") or "1").strip() or "1"))
            order_seq_nbr = int(float((r.get("ORDER_SEQUENCE_NBR") or "10").strip() or "10"))
            event_ts = (r.get("Date") or "").strip()
            event_iso = parse_bostco_ts(event_ts)
            if event_iso:
                iso_dates.append(event_iso)

            seg = (r.get("Line Segment") or "").strip()
            try:
                vol = float((r.get("Volume") or "0").replace(",", "").strip() or "0")
            except ValueError:
                vol = 0.0

            corridor_id = classify_segment_corridor(seg, segments_by_order.get(order_nbr, [seg]))

            cur = conn.execute(
                """
                INSERT OR IGNORE INTO line_segment_events (
                    event_ts, event_iso, line_segment, volume_bbl, uom,
                    container, product, alt_product, before_status, after_status,
                    term_nbr, order_nbr, order_dtl_nbr, order_sequence_nbr,
                    order_full, tracked, gauge_link, corridor_id, source_file
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_ts,
                    event_iso,
                    seg,
                    vol,
                    (r.get("UOM") or "BBL").strip(),
                    (r.get("Container") or "").strip(),
                    (r.get("Product") or "FUEL OIL").strip(),
                    (r.get("ALT Product") or "").strip(),
                    (r.get("Before Status") or "").strip(),
                    (r.get("After Status") or "").strip(),
                    (r.get("TERM_NBR") or "024").strip(),
                    order_nbr,
                    order_dtl_nbr,
                    order_seq_nbr,
                    (r.get("Order #") or f"{order_nbr}-{order_seq_nbr}").strip(),
                    (r.get("Tracked?") or "Y").strip(),
                    (r.get("Gauge Link") or "").strip(),
                    corridor_id,
                    filename,
                ),
            )
            if cur.rowcount == 1:
                inserted += 1
            else:
                skipped += 1

        date_min = min(iso_dates) if iso_dates else ""
        date_max = max(iso_dates) if iso_dates else ""

        conn.execute(
            """
            INSERT INTO import_batches (
                filename, import_type, rows_processed, rows_inserted, rows_skipped, date_min, date_max
            ) VALUES (?, 'line_segment_csv', ?, ?, ?, ?, ?)
            """,
            (filename, len(parsed_items), inserted, skipped, date_min, date_max),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "filename": filename,
        "import_type": "line_segment_csv",
        "rows_processed": len(parsed_items),
        "rows_inserted": inserted,
        "rows_skipped": skipped,
        "date_min": date_min,
        "date_max": date_max,
    }


def _pick_col(row: dict[str, str], candidates: list[str], default: str = "") -> str:
    lower_map = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
    for cand in candidates:
        if cand in lower_map and lower_map[cand] != "":
            return lower_map[cand]
    return default


def import_nomination_csv_text(csv_text: str, filename: str = "nominations.csv") -> dict[str, Any]:
    """
    Flexible importer for Gunvor Nomination / Tank-Book CSV exports.
    Automatically recognizes common column aliases (Vessel/Conveyance, Tank, Mode, Corridor/Dock,
    Direction, Volume/Parcel/BBL, Tender/ETA, Start, Grade, H2S, Counterparty, Status, Notes).
    """
    cleaned = csv_text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(cleaned))
    raw_rows = list(reader)

    conn = get_connection()
    inserted = 0
    skipped = 0
    iso_dates: list[str] = []

    try:
        for r in raw_rows:
            conveyance = _pick_col(
                r,
                [
                    "conveyance_name",
                    "conveyance",
                    "vessel",
                    "barge",
                    "vessel / barge",
                    "vessel/barge",
                    "movement",
                    "name",
                ],
            )
            if not conveyance:
                skipped += 1
                continue

            tank_id = _pick_col(r, ["tank_id", "tank", "shore tank", "source tank", "container"], "200-3")
            target_tank_id = _pick_col(r, ["target_tank_id", "target tank", "dest tank", "receiving tank"], "")
            counterparty = _pick_col(r, ["counterparty", "customer", "supplier", "charterer"], "")

            mode_raw = _pick_col(r, ["mode", "type", "conveyance type"], "barge").lower()
            if "ship" in mode_raw or "vessel" in mode_raw:
                mode = "ship"
            elif "rail" in mode_raw or "car" in mode_raw:
                mode = "rail"
            elif "xfer" in mode_raw or "transfer" in mode_raw or "tank" in mode_raw:
                mode = "transfer"
            elif "vac" in mode_raw or "truck" in mode_raw:
                mode = "vactruck"
            else:
                mode = "barge"

            dir_raw = _pick_col(r, ["direction", "in/out", "move type", "operation"], "inbound").lower()
            if "out" in dir_raw or "load" in dir_raw or "deliver" in dir_raw:
                direction = "outbound"
            elif "xfer" in dir_raw or "internal" in dir_raw or "transfer" in dir_raw:
                direction = "internal"
            else:
                direction = "inbound"

            corridor_raw = _pick_col(r, ["corridor_id", "corridor", "dock", "berth", "header", "line"], "").upper()
            if corridor_raw in CORRIDOR_DEFAULTS:
                corridor_id = corridor_raw
            elif "SD1B" in corridor_raw or corridor_raw == "SD1":
                corridor_id = "SD1B_MAIN"
            elif "SD2A" in corridor_raw or corridor_raw == "SD2":
                corridor_id = "SD2A_MAIN"
            elif "SD1/2" in corridor_raw or "JUMPER" in corridor_raw or "SEG" in corridor_raw:
                corridor_id = "SD12_SEG"
            elif "BD1B" in corridor_raw:
                corridor_id = "BD1B"
            elif "BD2" in corridor_raw:
                corridor_id = "BD2A"
            elif "BD3B" in corridor_raw:
                corridor_id = "BD3B"
            elif "BD3" in corridor_raw:
                corridor_id = "BD3A"
            elif mode == "rail":
                corridor_id = "RAIL_RC"
            elif mode == "transfer":
                corridor_id = "SPINE_XFER"
            elif mode == "ship":
                corridor_id = "SD12_SEG" if direction == "outbound" else "SD1B_MAIN"
            else:
                corridor_id = "BD1A"

            c_meta = CORRIDOR_DEFAULTS[corridor_id]

            vol_str = _pick_col(r, ["volume_bbl", "volume", "bbl", "bbls", "parcel", "qty", "quantity"], "30000")
            try:
                volume_bbl = abs(float(vol_str.replace(",", "")))
            except ValueError:
                volume_bbl = 30000.0

            h2s_str = _pick_col(r, ["h2s_vapor_ppm", "h2s", "h2s ppm", "h2s_ppm"], "0")
            try:
                h2s_ppm = float(h2s_str.replace(",", ""))
            except ValueError:
                h2s_ppm = 0.0

            tender_raw = _pick_col(r, ["tender_iso", "tender", "eta", "nor", "arrival", "date"], "")
            tender_iso = parse_bostco_ts(tender_raw) or datetime.now().strftime("%Y-%m-%dT08:00")
            start_raw = _pick_col(r, ["planned_start_iso", "start", "berth", "planned start"], "")
            planned_start_iso = parse_bostco_ts(start_raw) or tender_iso
            iso_dates.append(planned_start_iso)

            rate = c_meta["default_pump_rate_bbl_hr"] or 3000.0
            pump_hrs_raw = _pick_col(r, ["est_pump_hrs", "pump_hrs", "pump hours"], "")
            est_pump_hrs = float(pump_hrs_raw) if pump_hrs_raw else round(max(2.0, volume_bbl / rate), 1)

            strip_hrs_raw = _pick_col(r, ["est_strip_hrs", "strip_hrs", "strip hours"], "")
            est_strip_hrs = float(strip_hrs_raw) if strip_hrs_raw else float(c_meta["default_strip_hrs"])

            verify_hrs_raw = _pick_col(r, ["est_verify_hrs", "verify_hrs"], "")
            est_verify_hrs = float(verify_hrs_raw) if verify_hrs_raw else float(c_meta["default_verify_hrs"])

            grade = _pick_col(r, ["grade", "product", "commodity"], "VLSFO")
            status = _pick_col(r, ["status", "state"], "planned").lower()
            notes = _pick_col(r, ["notes", "comment", "comments", "remarks"], "")
            railcar_str = _pick_col(r, ["railcar_count", "railcars", "cars"], "0")
            try:
                railcar_count = int(float(railcar_str))
            except ValueError:
                railcar_count = int(round(volume_bbl / 650)) if mode == "rail" else 0

            counts_inbound = 1 if direction in ("inbound", "internal") else 0

            conn.execute(
                """
                INSERT INTO planned_movements (
                    conveyance_name, counterparty, mode, direction, tank_id, target_tank_id,
                    corridor_id, volume_bbl, grade, h2s_vapor_ppm, tender_iso, planned_start_iso,
                    est_pump_hrs, est_strip_hrs, est_verify_hrs, backload_first, multi_grade,
                    railcar_count, counts_prepaid_inbound, status, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
                """,
                (
                    conveyance,
                    counterparty,
                    mode,
                    direction,
                    tank_id,
                    target_tank_id,
                    corridor_id,
                    volume_bbl,
                    grade,
                    h2s_ppm,
                    tender_iso,
                    planned_start_iso,
                    est_pump_hrs,
                    est_strip_hrs,
                    est_verify_hrs,
                    railcar_count,
                    counts_inbound,
                    status,
                    notes,
                ),
            )
            inserted += 1

        date_min = min(iso_dates) if iso_dates else ""
        date_max = max(iso_dates) if iso_dates else ""
        conn.execute(
            """
            INSERT INTO import_batches (
                filename, import_type, rows_processed, rows_inserted, rows_skipped, date_min, date_max
            ) VALUES (?, 'gunvor_nominations_csv', ?, ?, ?, ?, ?)
            """,
            (filename, len(raw_rows), inserted, skipped, date_min, date_max),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "filename": filename,
        "import_type": "gunvor_nominations_csv",
        "rows_processed": len(raw_rows),
        "rows_inserted": inserted,
        "rows_skipped": skipped,
        "date_min": date_min,
        "date_max": date_max,
    }


SEED_INCIDENTS: list[dict[str, Any]] = [
    {
        "date_window": "Nov 4–5, 2026",
        "movement_title": "ECOFUTURE (Ship Load)",
        "matched_orders": "152620, 152619",
        "tanks_involved": "200-7, 30-1",
        "corridor_id": "SD12_SEG",
        "primary_cause": "terminal_qa",
        "wait_days": 0.8,
        "nomination_iso": "2026-11-04T13:30",
        "response_iso": "2026-11-05T08:56",
        "h2s_ppm": None,
        "summary": "Tendered 13:30 Nov 4 and anchored awaiting ready berth; called to Dock 2 at 08:56 Nov 5. Agent recorded berth wait without identifying what occupied Dock 2 (BOSTCO order creation surged to 36.5/day).",
        "planning_rule": "Cross-check Ship Dock 1/2 AIS occupancy before tendering; verify vessel cargo line state under API MPMS Ch. 17.6.",
    },
    {
        "date_window": "Nov 8–17, 2026",
        "movement_title": "DAIQUIRI (Ship Berthing)",
        "matched_orders": "152963, 152964",
        "tanks_involved": "100-14, 200-7 -> 200-11",
        "corridor_id": "SD1B_MAIN",
        "primary_cause": "corridor",
        "wait_days": 9.2,
        "nomination_iso": "2026-11-08T12:00",
        "response_iso": "2026-11-17T20:00",
        "h2s_ppm": None,
        "summary": "Tendered Nov 8, fully moored evening of Nov 17. Compound constraint: ship ahead on berth plus 200-7 -> Vitol 200-11 transfer waiting on spine line (Order 152986 closed Nov 19 09:20).",
        "planning_rule": "Link prerequisite cross-tank manifold transfers as hard predecessors before deep-draft vessel laycans.",
    },
    {
        "date_window": "Nov 9–16, 2026",
        "movement_title": "Maersk 100-24 -> 30-1 Vacuum-Truck Transfer",
        "matched_orders": "152703, 152858",
        "tanks_involved": "100-24, 30-1",
        "corridor_id": "NO_LINE",
        "primary_cause": "physics",
        "wait_days": 7.0,
        "nomination_iso": "2026-11-08T14:15",
        "response_iso": "2026-11-16T00:10",
        "h2s_ppm": None,
        "summary": "Vacuum-truck transfer logged as NO LINE (0 BBL). Crews manually removed hard tank bottoms after recovering free liquid; weather also cited in Teams.",
        "planning_rule": "Treat vac-truck / manual bottom recoveries into 30-1 as 5–7 day background operations, never standard pipeline moves.",
    },
    {
        "date_window": "Nov 16–19, 2026",
        "movement_title": "Bunker One / Kirby 28750",
        "matched_orders": "152909, 152995",
        "tanks_involved": "30-1",
        "corridor_id": "BD1A",
        "primary_cause": "counterparty",
        "wait_days": 3.0,
        "nomination_iso": "2026-11-16T06:00",
        "response_iso": "2026-11-19T08:00",
        "h2s_ppm": None,
        "summary": "While waiting to load from 30-1, Bunker One sent Kirby 28750 to other deliveries. Re-tendered 04:20 Nov 18, docked Nov 19 (closed 15:00 on 152995), holding up next inbound transfer to 30-1.",
        "planning_rule": "Require firm barge AIS proximity & 24h lock on Tank 30-1 loads because 30k-bbl swing capacity has zero buffer.",
    },
    {
        "date_window": "Nov 16–21, 2026",
        "movement_title": "Xeray / MM-40",
        "matched_orders": "153029, 153019",
        "tanks_involved": "200-3",
        "corridor_id": "BD1A",
        "primary_cause": "ullage",
        "wait_days": 5.0,
        "nomination_iso": "2026-11-16T09:00",
        "response_iso": "2026-11-21T12:00",
        "h2s_ppm": None,
        "summary": "MM-40 tendered Nov 16, docked Nov 21 (closed Nov 22 13:55 on 153019). Prior Valero move delayed the out-transfer from 200-3 (153029 on Nov 20) needed to create receiving headroom.",
        "planning_rule": "Gate inbound barge berthing ETAs on completed ullage-clearing out-transfers.",
    },
    {
        "date_window": "Nov 18–23, 2026",
        "movement_title": "WEB 280 / WEB 281",
        "matched_orders": "153020",
        "tanks_involved": "100-16",
        "corridor_id": "BD1A",
        "primary_cause": "ullage",
        "wait_days": 5.0,
        "nomination_iso": "2026-11-18T08:00",
        "response_iso": "2026-11-22T14:00",
        "h2s_ppm": None,
        "summary": "Waited behind MM-40 on BD1A, hit fog after dock call, then stopped mid-discharge for 11h 40m because 100-16 ran out of working space (closed Nov 23 01:45 on 153020).",
        "planning_rule": "Validate working ullage (derated for IFR / <10 API + shoreline strip recovery) before calling tow to berth.",
    },
    {
        "date_window": "Nov 19–23, 2026",
        "movement_title": "DAIQUIRI Shoreline Strip & Gauges",
        "matched_orders": "152964",
        "tanks_involved": "100-14",
        "corridor_id": "SD1B_MAIN",
        "primary_cause": "physics",
        "wait_days": 4.0,
        "nomination_iso": "2026-11-19T03:30",
        "response_iso": "2026-11-21T08:30",
        "h2s_ppm": None,
        "summary": "Finished discharge 03:30 Nov 19, but stripping 10,616 BBL SD1B shoreline back to 100-14 took 53 hours (until 08:30 Nov 21), with settling/repeat gauges through Nov 23.",
        "planning_rule": "Auto-reserve a 36–53h post-vessel shoreline strip & settle buffer on SD1B/SD2A 30\" HSFO discharges.",
    },
    {
        "date_window": "Nov 22–30, 2026",
        "movement_title": "Valero Backload / CBC 339 & CBC 7037",
        "matched_orders": "Pending Dec close",
        "tanks_involved": "200-3",
        "corridor_id": "BD1A",
        "primary_cause": "ullage",
        "wait_days": 8.0,
        "nomination_iso": "2026-11-22T10:00",
        "response_iso": "2026-11-28T16:00",
        "h2s_ppm": None,
        "summary": "Tendered Nov 22, docked Nov 28, had to discharge existing cargo prior to backloading from 200-3 (started Nov 30 13:10, then paused for line fill/verification), blocking downstream LSFO transfers.",
        "planning_rule": "Flag discharge-then-backload tows as 2x berth occupancy (~40–60h) and avoid queuing LSFO tank transfers behind them.",
    },
    {
        "date_window": "Nov 23–29, 2026",
        "movement_title": "LOKHOLMEN & CHIP Multi-Grade Loading Stops",
        "matched_orders": "153111, 153183",
        "tanks_involved": "200-3",
        "corridor_id": "SD12_SEG",
        "primary_cause": "physics",
        "wait_days": 1.5,
        "nomination_iso": "2026-11-23T12:00",
        "response_iso": "2026-11-29T07:20",
        "h2s_ppm": None,
        "summary": "LOKHOLMEN paused for line verification on each of 3 grades; CHIP paused 3h 40m for manifold-sample approval and 8h 10m for line fill/verification.",
        "planning_rule": "Add +6–12h of scheduled line-fill & manifold-sample verification stops for multi-grade ship/barge loads.",
    },
    {
        "date_window": "Nov 23–30, 2026",
        "movement_title": "Marathon HSFO Barges (MMLP 327/328 & MAP 724/MPC 707)",
        "matched_orders": "153200 / Pending",
        "tanks_involved": "100-16, 100-14",
        "corridor_id": "BD1B",
        "primary_cause": "terminal_qa",
        "wait_days": 6.5,
        "nomination_iso": "2026-11-23T09:00",
        "response_iso": "2026-11-28T09:00",
        "h2s_ppm": 7.0,
        "summary": "BOSTCO belatedly demanded compartment-level H2S testing on MMLP 327/328 at 7 ppm (TSA trigger is >10.0 ppm), conflating it with MAP 724/MPC 707 (tendered Nov 25, still awaiting dock Nov 30).",
        "planning_rule": "Cite TSA Schedule A-1 §1.1(b) (<=10.0 ppm clear) & Sec. 1.3 prompt Notice if BOSTCO holds <=10 ppm barges without written Sec. 2.8 policy.",
    },
    {
        "date_window": "Late Nov 2026",
        "movement_title": "Whytecliff Railcars",
        "matched_orders": "153302 (0 RC moves post-Nov 5)",
        "tanks_involved": "30-1",
        "corridor_id": "RAIL_RC",
        "primary_cause": "corridor",
        "wait_days": 4.5,
        "nomination_iso": "2026-11-25T08:00",
        "response_iso": "2026-11-30T17:40",
        "h2s_ppm": None,
        "summary": "Late shipment followed by BOSTCO/NMK line & tank lockout because M10->B6->M5 and Tank 30-1 were active on marine/transfers. Zero RC moves ran Nov 6–30.",
        "planning_rule": "Schedule railcars only in M–F non-holiday windows clear of M10->B6->M5 marine moves; track 3-day free window before $100/car/day storage.",
    },
]


SEED_PLANNED_MOVEMENTS: list[dict[str, Any]] = [
    {
        "conveyance_name": "CBC 339 / CBC 7037 (Carryover Backload)",
        "counterparty": "Valero",
        "mode": "barge",
        "direction": "outbound",
        "tank_id": "200-3",
        "target_tank_id": "",
        "corridor_id": "BD1A",
        "volume_bbl": 48000,
        "grade": "VLSFO (<0.5% S)",
        "h2s_vapor_ppm": 3.0,
        "tender_iso": "2026-12-01T06:00",
        "planned_start_iso": "2026-12-01T08:00",
        "est_pump_hrs": 15.0,
        "est_strip_hrs": 6.0,
        "est_verify_hrs": 4.0,
        "backload_first": 1,
        "multi_grade": 0,
        "railcar_count": 0,
        "predecessor_id": None,
        "matched_order_nbr": None,
        "counts_prepaid_inbound": 0,
        "status": "active",
        "notes": "Carryover from Nov 30 backload on 200-3; clearing headroom for next LSFO transfer.",
    },
    {
        "conveyance_name": "MAP 724 / MPC 707 (Pending Berth)",
        "counterparty": "Marathon",
        "mode": "barge",
        "direction": "inbound",
        "tank_id": "100-16",
        "target_tank_id": "",
        "corridor_id": "BD1B",
        "volume_bbl": 52000,
        "grade": "HSRMG 380 (HSFO)",
        "h2s_vapor_ppm": 12.5,
        "tender_iso": "2026-12-01T10:00",
        "planned_start_iso": "2026-12-01T18:00",
        "est_pump_hrs": 16.5,
        "est_strip_hrs": 6.0,
        "est_verify_hrs": 2.5,
        "backload_first": 0,
        "multi_grade": 0,
        "railcar_count": 0,
        "predecessor_id": None,
        "matched_order_nbr": None,
        "counts_prepaid_inbound": 1,
        "status": "tendered",
        "notes": "Tendered Nov 25; >10.0 ppm H2S triggers scavenger additive per TSA Schedule A-1 §1.1(b). Watch 100-16 working ullage!",
    },
    {
        "conveyance_name": "Whytecliff Unit Block (18 Railcars)",
        "counterparty": "Whytecliff",
        "mode": "rail",
        "direction": "inbound",
        "tank_id": "30-1",
        "target_tank_id": "",
        "corridor_id": "RAIL_RC",
        "volume_bbl": 11200,
        "grade": "HSFO Blendstock",
        "h2s_vapor_ppm": 4.0,
        "tender_iso": "2026-12-01T12:00",
        "planned_start_iso": "2026-12-02T07:00",
        "est_pump_hrs": 8.0,
        "est_strip_hrs": 4.0,
        "est_verify_hrs": 1.0,
        "backload_first": 0,
        "multi_grade": 0,
        "railcar_count": 18,
        "predecessor_id": None,
        "matched_order_nbr": None,
        "counts_prepaid_inbound": 1,
        "status": "planned",
        "notes": "Requires M10 -> B6 -> M5 spine clear of BD1A/BD1B moves; 3-day free rail storage before $100/car/day ($1,800/day).",
    },
    {
        "conveyance_name": "Tank 30-1 -> 200-3 Headroom Transfer",
        "counterparty": "Gunvor Internal",
        "mode": "transfer",
        "direction": "internal",
        "tank_id": "30-1",
        "target_tank_id": "200-3",
        "corridor_id": "SPINE_XFER",
        "volume_bbl": 15000,
        "grade": "VLSFO (<0.5% S)",
        "h2s_vapor_ppm": 2.0,
        "tender_iso": "2026-12-02T06:00",
        "planned_start_iso": "2026-12-02T09:00",
        "est_pump_hrs": 5.5,
        "est_strip_hrs": 4.0,
        "est_verify_hrs": 1.0,
        "backload_first": 0,
        "multi_grade": 0,
        "railcar_count": 0,
        "predecessor_id": 1,
        "matched_order_nbr": None,
        "counts_prepaid_inbound": 1,
        "status": "planned",
        "notes": "Clears 30-1 space for Whytecliff railcars after Valero backload; note inbound tank transfers count toward 200-3 Prepaid Throughput.",
    },
]


def seed_initial_data_if_empty() -> dict[str, Any]:
    """Seed SQLite DB from Downloads CSVs + November post-mortem if not yet populated."""
    init_db()
    conn = get_connection()
    try:
        ev_count = conn.execute("SELECT COUNT(*) AS c FROM line_segment_events").fetchone()["c"]
        inc_count = conn.execute("SELECT COUNT(*) AS c FROM delay_incidents").fetchone()["c"]
        plan_count = conn.execute("SELECT COUNT(*) AS c FROM planned_movements").fetchone()["c"]
    finally:
        conn.close()

    results: dict[str, Any] = {"seeded_events": 0, "seeded_incidents": 0, "seeded_plans": 0}

    if ev_count == 0:
        downloads = Path.home() / "Downloads"
        for candidate in ("Line Segment (1).csv", "Line Segment.csv"):
            p = downloads / candidate
            if p.exists():
                res = import_line_segment_csv_text(p.read_text(encoding="utf-8", errors="replace"), p.name)
                results["seeded_events"] += res["rows_inserted"]

    conn = get_connection()
    try:
        if inc_count == 0:
            for inc in SEED_INCIDENTS:
                conn.execute(
                    """
                    INSERT INTO delay_incidents (
                        date_window, movement_title, matched_orders, tanks_involved,
                        corridor_id, primary_cause, wait_days, nomination_iso,
                        response_iso, h2s_ppm, summary, planning_rule
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        inc["date_window"],
                        inc["movement_title"],
                        inc["matched_orders"],
                        inc["tanks_involved"],
                        inc["corridor_id"],
                        inc["primary_cause"],
                        inc["wait_days"],
                        inc["nomination_iso"],
                        inc["response_iso"],
                        inc["h2s_ppm"],
                        inc["summary"],
                        inc["planning_rule"],
                    ),
                )
                results["seeded_incidents"] += 1

        if plan_count == 0:
            for pm in SEED_PLANNED_MOVEMENTS:
                conn.execute(
                    """
                    INSERT INTO planned_movements (
                        conveyance_name, counterparty, mode, direction, tank_id, target_tank_id,
                        corridor_id, volume_bbl, grade, h2s_vapor_ppm, tender_iso, planned_start_iso,
                        est_pump_hrs, est_strip_hrs, est_verify_hrs, backload_first, multi_grade,
                        railcar_count, predecessor_id, matched_order_nbr, counts_prepaid_inbound,
                        status, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pm["conveyance_name"],
                        pm["counterparty"],
                        pm["mode"],
                        pm["direction"],
                        pm["tank_id"],
                        pm["target_tank_id"],
                        pm["corridor_id"],
                        pm["volume_bbl"],
                        pm["grade"],
                        pm["h2s_vapor_ppm"],
                        pm["tender_iso"],
                        pm["planned_start_iso"],
                        pm["est_pump_hrs"],
                        pm["est_strip_hrs"],
                        pm["est_verify_hrs"],
                        pm["backload_first"],
                        pm["multi_grade"],
                        pm["railcar_count"],
                        pm["predecessor_id"],
                        pm["matched_order_nbr"],
                        pm["counts_prepaid_inbound"],
                        pm["status"],
                        pm["notes"],
                    ),
                )
                results["seeded_plans"] += 1

        conn.commit()
    finally:
        conn.close()

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest CSV exports into BOSTCO Map SQLite database.")
    parser.add_argument("--seed", action="store_true", help="Initialize DB and seed default datasets if empty.")
    parser.add_argument("--line-segments", type=str, help="Path to BOSTCO Line Segment CSV file to import.")
    parser.add_argument("--nominations", type=str, help="Path to Gunvor Nominations CSV file to import.")
    args = parser.parse_args()

    init_db()
    if args.seed:
        print("Seed summary:", seed_initial_data_if_empty())
    if args.line_segments:
        p = Path(args.line_segments)
        res = import_line_segment_csv_text(p.read_text(encoding="utf-8", errors="replace"), p.name)
        print("Line Segment import:", res)
    if args.nominations:
        p = Path(args.nominations)
        res = import_nomination_csv_text(p.read_text(encoding="utf-8", errors="replace"), p.name)
        print("Nomination import:", res)


if __name__ == "__main__":
    main()
