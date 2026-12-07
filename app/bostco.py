"""BOSTCO terminal piping topology, TSA Contract 24-0019 / Amendment No. 9 guardrails,
Kinder Morgan Portal Line Segment CSV reconciler, and cross-terminal delay intelligence.

Operational milestones (nominated, cleared, tendered/NOR, berthed, commenced, completed,
line cleared, mid-op pauses) and structured delay attribution work across every Scylla
location (BOSTCO, HOFTI, MT AIRY, FREEPORT, ROCKY POINT, ...). Piping corridors,
Line Segment CSV reconciliation, 1x nominal shell Prepaid Throughput, and Contract 24-0019
TSA clauses activate specifically when location == 'BOSTCO'.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any

from . import bostco_topology as topo
from . import quality_evidence
from . import import_review as ir
from .constants import (
    BOSTCO_CORRIDOR_IDS,
    DELAY_CATEGORIES,
    DELAY_CATEGORY_LABELS,
    PRE_GAUGE_STAGES,
    TANK_LEASE_SEED,
    default_nominal_shell,
)

EXCESS_THROUGHPUT_RATE_USD = 0.24
RAIL_FREE_DAYS = 3.0
RAIL_STORAGE_USD_PER_CAR_DAY = 100.0
EST_BBL_PER_RAILCAR = 650.0


# --------------------------------------------------------------------------- BOSTCO Docks & Lines
# A "corridor" is one pipe to one place: a dock plus the line that feeds it (or the transfer line, or the rail lines).
# The ids are the names SCADA gives the pipes (BD1A = 16" Product Line 1A to Barge Dock 1). They are NOT berth
# positions: the portal's "BARGE DOCK 1A / 1B" headings say where a barge lies, see bostco_topology.dock_and_berth.
# Facts come from bostco_topology (BOSTCO 101 deck + SCADA segment volumes); the *_rate_bbl_hr planning defaults are
# only used until the dock log has at least two visits to average.


def _corridor(
    cid: str,
    name: str,
    short_name: str,
    dock_group: str,
    dock_id: str | None,
    line_name: str,
    diameter_in: float,
    default_rate: float,
    rate_cap: float | None,
    verify_hours: float,
    notes: str,
) -> dict[str, Any]:
    segs = topo.LINE_SEGMENTS[cid]
    strip_range = topo.STRIP_HOURS_36_LINE if diameter_in >= 30 else topo.STRIP_HOURS_SMALL_LINE
    lsfo = cid in topo.LSFO_DEDICATED
    return {
        "id": cid,
        "name": name,
        "short_name": short_name,
        "dock_group": dock_group,
        "dock_id": dock_id,
        "line_name": line_name,
        "diameter_in": diameter_in,
        "service": "LSFO" if lsfo else "ANY",
        "stripper": None if not segs else ("C" if lsfo else "AB"),
        "typical_linefill_bbl": round(sum(s["bbl"] for s in segs), 1),
        "linefill_estimated": any(s["est"] for s in segs),
        "default_rate_bbl_hr": default_rate,
        "rate_cap_bbl_hr": rate_cap,
        "strip_hours_default": round(sum(strip_range) / 2.0, 1) if segs else 0.0,
        "strip_hours_range": list(strip_range) if segs else [0.0, 0.0],
        "verify_hours_default": verify_hours,
        "segments": [s["name"] for s in segs] or ["NO LINE"],
        "scada_segments": segs,
        "notes": notes,
    }


CORRIDOR_CATALOG: list[dict[str, Any]] = [
    _corridor(
        "BD1A", 'Barge Dock 1 on 16" line 1A (LSFO only)', "BD1 · 1A", "BD1", "BD1", '16" line 1A', 16, 3200.0, 5000.0, 2.0,
        "LSFO-dedicated line (0.50% S or less), stripped by stripper C. The other LSFO-only barge line is 3A at Barge Dock 3.",
    ),
    _corridor(
        "BD1B", 'Barge Dock 1 on 16" line 1B', "BD1 · 1B", "BD1", "BD1", '16" line 1B', 16, 3200.0, 5000.0, 2.0,
        "General-service line to Barge Dock 1, stripped by the common strippers A/B.",
    ),
    _corridor(
        "BD2A", 'Barge Dock 2 on 16" line 2A', "BD2 · 2A", "BD2", "BD2", '16" line 2A', 16, 3200.0, 5000.0, 2.0,
        "General-service line to Barge Dock 2, stripped by the common strippers A/B.",
    ),
    _corridor(
        "BD2B", 'Barge Dock 2 on 16" line 2B', "BD2 · 2B", "BD2", "BD2", '16" line 2B', 16, 3200.0, 5000.0, 2.0,
        "Second line to Barge Dock 2. Not yet seen in a Gunvor SCADA export, so its line-fill is copied from 2A.",
    ),
    _corridor(
        "BD3A", 'Barge Dock 3 on 16" line 3A (LSFO only)', "BD3 · 3A", "BD3", "BD3", '16" line 3A', 16, 3000.0, 5000.0, 2.0,
        "LSFO-dedicated line (0.50% S or less), stripped by stripper C. The other LSFO-only barge line is 1A at Barge Dock 1.",
    ),
    _corridor(
        "BD3B", 'Barge Dock 3 on 16" line 3B', "BD3 · 3B", "BD3", "BD3", '16" line 3B', 16, 3000.0, 5000.0, 2.0,
        "General-service line to Barge Dock 3. Only its Bridge 5-to-dock segment has appeared in a SCADA export; "
        "the two western segments are copied from 3A.",
    ),
    _corridor(
        "SD1B_MAIN", 'Ship Dock 1 on 36" line B', 'SD1 · 36" B', "SD1", "SD1", '36" line B', 36, 12000.0, 24000.0, 3.0,
        "Main ship line (about 10,600 bbl line-fill). Deck strip time 4-6 h once a common stripper is free; "
        "other customers' strips ahead in the queue are not visible here.",
    ),
    _corridor(
        "SD2A_MAIN", 'Ship Dock 2 on 36" line A', 'SD2 · 36" A', "SD2", "SD2", '36" line A', 36, 12000.0, 24000.0, 3.0,
        "Main ship line (about 10,600 bbl line-fill). Deck strip time 4-6 h once a common stripper is free; "
        "other customers' strips ahead in the queue are not visible here.",
    ),
    _corridor(
        "SD12_SEG", 'Ship Docks 1/2 on 12" LSFO line', 'SD1/2 · 12" LSFO', "SD1_2", None, '12" LSFO line A', 12, 5500.0, None, 6.0,
        "LSFO-dedicated 12\" line over Bridges 5 and 4 to either ship dock, stripped by stripper C. "
        "Multi-grade ship loads add 4-12 h of line verification stops.",
    ),
    _corridor(
        "SD12_20", 'Ship Docks 1/2 on 20" VGO / Fuel Oil line', 'SD1/2 · 20" VGO/FO', "SD1_2", None, '20" VGO/FO line', 20, 5000.0, 12000.0, 3.0,
        "General-service 20\" ship line serving Area 1 only (Manifold 3 to Ship Docks 1/2, ~1,131 bbl line-fill), "
        "stripped by the common strippers A/B (nominal 3.5 h). Cannot reach tanks west of Manifold 3.",
    ),
    _corridor(
        "SPINE_XFER", 'Tank-to-tank on the 16" transfer line', "Transfer line", "INTERNAL", None, '16" transfer line', 16, 2800.0, None, 1.5,
        "Segmented with a valve at every manifold (M1-M10), so two transfers only collide where their sections overlap. "
        "Strips into the receiving tank.",
    ),
    _corridor(
        "RAIL_RC", "Rail rack to tanks on the rail lines", "Rail", "RAIL", "RAIL", '12" rail lines', 12, 1400.0, 3500.0, 1.0,
        "Dedicated rail lines from the rack (ties in at M8) east to M5; they cannot reach Area 1 (200-3, 200-7). "
        "24 working spots, one spot a day Mon-Fri. UP 3-day free window then $100/car/day (Am. 9 §1.5).",
    ),
    _corridor(
        "NO_LINE", "In-tank work (vac truck, scavenger, local 30-1/30-2)", "No line", "TANK_ONLY", None, "no line", 0, 500.0, None, 0.5,
        "Portal Tracked=N work orders: vac-truck bottoms, H2S scavenger treatment, circulation and heating.",
    ),
]

CORRIDOR_BY_ID: dict[str, dict[str, Any]] = {c["id"]: c for c in CORRIDOR_CATALOG}

# Where to look when a line is busy.
LINE_ALTERNATIVES = {
    "BD1A": "the other LSFO-only barge line is 3A at Barge Dock 3",
    "BD3A": "the other LSFO-only barge line is 1A at Barge Dock 1",
    "BD1B": "general-service barge lines also run to Barge Dock 2 (2A/2B) and Barge Dock 3 (3B)",
    "BD2A": "Barge Dock 2 has a second line (2B); 1B and 3B are the other general-service barge lines",
    "BD2B": "Barge Dock 2 has a second line (2A); 1B and 3B are the other general-service barge lines",
    "BD3B": "general-service barge lines also run to Barge Dock 1 (1B) and Barge Dock 2 (2A/2B)",
    "SD1B_MAIN": 'the other 36" line (A) runs to Ship Dock 2; LSFO parcels can use the 12" LSFO line',
    "SD2A_MAIN": 'the other 36" line (B) runs to Ship Dock 1; LSFO parcels can use the 12" LSFO line',
    "SD12_SEG": 'LSFO lines 1A/3A can be jumpered to the 36" ship lines (LSFO stripping expansion)',
    "SD12_20": '36" lines A (SD2) and B (SD1) also serve Ship Docks 1/2; LSFO parcels can use the 12" LSFO line',
}


# Historical November 2026 BOSTCO delay baseline (can be loaded idempotently from Tab 8).
NOV_2026_POSTMORTEM_SEED: list[dict[str, Any]] = [
    {
        "location": "BOSTCO",
        "move_label": "ECOFUTURE (Ship Load)",
        "date_window": "2026-11-01 to 2026-11-05",
        "category": "terminal_qa",
        "lost_hours": 36.0,
        "bostco_order_text": "152509",
        "tanks_text": "200-3, 100-16, 30-1",
        "corridor_id": "SD12_SEG",
        "tsa_clause": "Sec. 4.1 First-Come-First-Served / Sec. 4.1.1 Ship Preference",
        "summary": "Waited in berth queue behind terminal ship traffic during 36.5 orders/day terminal congestion spike before loading across segregated LSFO header.",
        "planning_rule": "Check AIS anchorage queue and BOSTCO ORDER_NBR velocity (>32/day) before tight ship laycans.",
    },
    {
        "location": "BOSTCO",
        "move_label": "LOKHOLMEN (Multi-Grade Ship Load)",
        "date_window": "2026-11-07 to 2026-11-11",
        "category": "physics",
        "lost_hours": 10.0,
        "bostco_order_text": "152707",
        "tanks_text": "200-3, 100-16, 30-2",
        "corridor_id": "SD12_SEG",
        "tsa_clause": "Sch. A-1 Note (5) Segregated LSFO Line",
        "summary": "Multi-grade parcel load required two planned cargo stops (~4h + ~6h) for shore-to-ship line-fill & manifold sample verification.",
        "planning_rule": "Auto-add +8h multi-grade line verification stop buffer on multi-tank ship loads.",
    },
    {
        "location": "BOSTCO",
        "move_label": "DAIQUIRI (Ship Discharge + 10.6k BBL Strip)",
        "date_window": "2026-11-09 to 2026-11-13",
        "category": "physics",
        "lost_hours": 53.0,
        "bostco_order_text": "152748",
        "tanks_text": "100-14",
        "corridor_id": "SD1B_MAIN",
        "tsa_clause": "Sec. 5.1.2 Marine Discharge & Line Clearing",
        "summary": 'Vessel finished pumping on 11/10 at 21:36, but stripping the 10,616 BBL 30" SD1B header to Tank 100-14 did not close until 11/13 at 02:39 (~53h).',
        "planning_rule": 'Reserve 36-53h shoreline strip tail on SD1B/SD2A 30" headers before counting final shore tank gauge.',
    },
    {
        "location": "BOSTCO",
        "move_label": "Maersk 100-24 Tank Bottoms -> Tank 30-1",
        "date_window": "2026-11-05 to 2026-11-19",
        "category": "ullage",
        "lost_hours": 48.0,
        "bostco_order_text": "152703, 152858",
        "tanks_text": "30-1",
        "corridor_id": "NO_LINE",
        "tsa_clause": "Sch. B-1 Ancillary / Tank Heel Transfer",
        "summary": "Multi-day vac-truck residual bottoms transfers tied up Tank 30-1 working ullage and blocked concurrent barge & railcar receipts.",
        "planning_rule": "Treat NO_LINE vac-truck and tank-treatment orders on 30k tanks as tank-ullage blockers.",
    },
    {
        "location": "BOSTCO",
        "move_label": "Kirby 28750 (Barge Discharge)",
        "date_window": "2026-11-13 to 2026-11-17",
        "category": "ullage",
        "lost_hours": 72.0,
        "bostco_order_text": "152837",
        "tanks_text": "30-1",
        "corridor_id": "BD1A",
        "tsa_clause": "Sec. 4.1 Berth Scheduling",
        "summary": "Delayed ~3 days waiting on Tank 30-1 working room while vac-truck bottoms and outbound parcel windows cleared.",
        "planning_rule": "Link inbound barges on 30-1/30-2 to outbound ullage-clearing predecessors.",
    },
    {
        "location": "BOSTCO",
        "move_label": "CHIP (Multi-Grade Ship Load)",
        "date_window": "2026-11-16 to 2026-11-18",
        "category": "physics",
        "lost_hours": 11.8,
        "bostco_order_text": "152897",
        "tanks_text": "200-3, 100-14",
        "corridor_id": "SD1B_MAIN",
        "tsa_clause": "Sec. 5.1.2 Loading Verification",
        "summary": "11h 48m mid-load stop for shore tank / manifold quality and line displacement verification between grades.",
        "planning_rule": "Flag multi-grade ship loads across HSFO/LSFO tanks with +8-12h verification pause.",
    },
    {
        "location": "BOSTCO",
        "move_label": "MM-40 (Barge Discharge Waiting on 200-3 Transfer)",
        "date_window": "2026-11-16 to 2026-11-22",
        "category": "ullage",
        "lost_hours": 120.0,
        "bostco_order_text": "153029, 153057",
        "tanks_text": "200-3",
        "corridor_id": "BD1A",
        "tsa_clause": "Sch. B-1 §1-2 Internal Transfer Throughput",
        "summary": "Waited ~5 days because Tank 200-3 lacked working ullage until internal spine transfer (Order 153029) completed on 11/21, cascading into WEB 280/281 behind it.",
        "planning_rule": "Enforce hard predecessor dependency between ullage-clearing transfers and inbound barges.",
    },
    {
        "location": "BOSTCO",
        "move_label": "WEB 280/281 (Barge Discharge Stopped Tank-Full)",
        "date_window": "2026-11-19 to 2026-11-24",
        "category": "ullage",
        "lost_hours": 84.0,
        "bostco_order_text": "153096",
        "tanks_text": "100-16, 200-3",
        "corridor_id": "BD1A",
        "tsa_clause": "Sch. A-1 Tank Net Working Capacity (IFR / <10 API)",
        "summary": "Queued behind MM-40 on BD1A, then stopped mid-discharge for 11h 40m when Tank 100-16 hit net working fill limit before rerouting.",
        "planning_rule": "Check net_safe_fill (not just gross_safe_fill) plus shoreline strip recovery before berthing.",
    },
    {
        "location": "BOSTCO",
        "move_label": "Valero Backload CBC 339 / CBC 7037",
        "date_window": "2026-11-21 to 2026-12-01",
        "category": "counterparty",
        "lost_hours": 96.0,
        "bostco_order_text": "153200",
        "tanks_text": "200-3, 100-16",
        "corridor_id": "BD1B",
        "tsa_clause": "Sec. 4.1 Berth Sequencing",
        "summary": "Backload barges had to discharge prior cargo first before loading Gunvor barrels; Order 153200 jumped ahead of 153150/153183 on Friday night 11/27 after an 83.3h header idle gap.",
        "planning_rule": "Flag backload-first barges (+18h prior discharge) and audit out-of-sequence ORDER_NBR execution.",
    },
    {
        "location": "BOSTCO",
        "move_label": "MMLP 327/328 (7 ppm H2S Compartment Sampling Hold)",
        "date_window": "2026-11-23 to 2026-11-30",
        "category": "terminal_qa",
        "lost_hours": 120.0,
        "h2s_ppm": 7.0,
        "bostco_order_text": "153302",
        "tanks_text": "200-3, 30-1",
        "corridor_id": "BD1A",
        "tsa_clause": "Sch. A-1 §1.1(b) (>10.0 ppm H2S) + Sec. 1.3 Prompt Notice + Sec. 2.8 Policies",
        "summary": "BOSTCO waited 5 days post-nomination to hold discharge demanding compartment H2S sampling at 7 ppm despite TSA Sch. A-1 §1.1(b) only requiring additive treatment >10.0 ppm.",
        "planning_rule": "Push back immediately under Sch. A-1 §1.1(b), Sec. 1.3 (prompt notice), and Sec. 2.8 (written policy demand) whenever H2S <=10.0 ppm.",
    },
    {
        "location": "BOSTCO",
        "move_label": "Whytecliff Railcars (M10 -> B6 -> M5 Header Lockout)",
        "date_window": "2026-11-06 to 2026-12-02",
        "category": "corridor",
        "lost_hours": 144.0,
        "tanks_text": "30-1, 100-16",
        "corridor_id": "RAIL_RC",
        "tsa_clause": "Sch. A-1 §1.3 (Mon-Fri Rail) + Am. 9 §1.5 ($100/car/day >3d)",
        "summary": "Zero railcar unloads ran Nov 6-30 while marine and internal transfer moves occupied Manifold 10 -> Bridge 6 -> Manifold 5 and Tank 30-1 ullage.",
        "planning_rule": "Carve out weekday M10 -> B6 -> M5 clear windows within 3 days of rail placement to avoid $100/car/day storage.",
    },
]


# --------------------------------------------------------------------------- Date & Time Parsing Helpers

def parse_dt(value: str | None) -> datetime | None:
    """Parse flexible ISO datetime ('YYYY-MM-DDTHH:MM', 'YYYY-MM-DD HH:MM:SS', 'MM/DD/YYYY HH:MM') into naive local datetime."""
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    s_norm = s.replace(" ", "T")
    if s_norm.endswith("Z"):
        s_norm = s_norm[:-1]
    # Strip timezone offset if present so comparisons against naive local timestamps never crash.
    tz_match = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?)(?:[+-]\d{2}:?\d{2})$", s_norm)
    if tz_match:
        s_norm = tz_match.group(1)
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d", "%m/%d/%Y %H:%M", "%m/%d/%YT%H:%M"):
        try:
            dt = datetime.strptime(s_norm if "T" in fmt else s, fmt)
            if fmt == "%Y-%m-%d":
                return datetime.combine(dt.date(), time(8, 0))
            return dt
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s_norm)
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def norm_dt_iso(value: str | None) -> str | None:
    """Normalize a datetime string to 'YYYY-MM-DDTHH:MM' for DB storage & HTML datetime-local inputs."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    dt = parse_dt(s)
    if dt is None:
        raise ValueError(f"Invalid timestamp: {value!r}")
    return dt.strftime("%Y-%m-%dT%H:%M")


def hours_between(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    diff = (end - start).total_seconds() / 3600.0
    return round(diff, 2)


# --------------------------------------------------------------------------- Corridor Inference & H2S Spec Extraction

_TANK_ID_RE = re.compile(r"\b(?:9|20|30|50|100|150|200|320)-\d{1,2}\b")


def peer_tanks_in_text(movement: dict[str, Any], own_tanks: list[str] | set[str]) -> list[str]:
    """Other customers' BOSTCO tanks named in a movement's text (the far end of a third-party transfer)."""
    blob = f"{movement.get('transport') or ''} {movement.get('description') or ''}"
    own = set(own_tanks)
    return [t for t in dict.fromkeys(_TANK_ID_RE.findall(blob)) if t not in own and t in topo.TANK_MANIFOLD]


def _is_high_sulfur(tank_ids: list[str], deals: list[dict[str, Any]], tank_by_id: dict[str, dict[str, Any]]) -> bool:
    tank_grades = [str((tank_by_id.get(t) or {}).get("grade") or "").upper() for t in tank_ids]
    if any(tank_grades):
        return any(g.startswith("HS") for g in tank_grades if g)
    return any("HS" in str(d.get("grade") or "").upper() or "RMG" in str(d.get("grade") or "").upper() for d in deals)


def line_for_dock(dock_id: str | None, high_sulfur: bool, tank_ids: list[str] | None = None, gross_bbl: float = 0.0) -> str | None:
    """Most likely line for a call at a known dock: the LSFO-only line for LSFO, a general-service line otherwise."""
    tset = set(tank_ids or [])
    if dock_id == "BD1":
        return "BD1B" if high_sulfur else "BD1A"
    if dock_id == "BD2":
        return "BD2A"
    if dock_id == "BD3":
        return "BD3B" if high_sulfur else "BD3A"
    if dock_id in ("SD1", "SD2"):
        main = "SD1B_MAIN" if dock_id == "SD1" else "SD2A_MAIN"
        if dock_id == "SD2" or high_sulfur:
            return main
        if "200-3" in tset and gross_bbl > 60_000.0:
            return main
        return "SD12_SEG" if tset else main
    if dock_id == "RAIL":
        return "RAIL_RC"
    return None


def infer_corridor(
    movement: dict[str, Any],
    legs: list[dict[str, Any]],
    deals: list[dict[str, Any]],
    tank_by_id: dict[str, dict[str, Any]],
    dock_hint: str | None = None,
) -> tuple[str | None, bool]:
    """Return (corridor_id, is_inferred) for BOSTCO movements; (None, False) for other terminals unless set.

    `dock_hint` is the dock a linked Dock Scheduler row puts the call at; it fixes the dock, the line is still inferred.
    """
    explicit = (movement.get("corridor_id") or "").strip().upper()
    if explicit in CORRIDOR_BY_ID:
        return explicit, False
    if (movement.get("location") or "").upper() != "BOSTCO":
        return None, False

    mtype = (movement.get("movement_type") or "").upper()
    if mtype == "BOOKOUT":
        return None, False
    # Direct barge-to-barge / vessel-to-vessel deals with both BUY and SELL and zero shore tank legs do not use BOSTCO piping
    sides = {d.get("side") for d in deals}
    if not legs and "BUY" in sides and "SELL" in sides and mtype not in ("RAIL", "TANK TRANSFER"):
        return None, False

    blob = " ".join(
        str(movement.get(k) or "") for k in ("description", "transport", "notes")
    ).upper()
    tank_ids = [leg["tank_id"] for leg in legs if leg.get("tank_id")]
    high_sulfur = _is_high_sulfur(tank_ids, deals, tank_by_id)
    gross_vol = sum(abs(_leg_bbl(leg)) for leg in legs)

    # A line named in the text
    for token, cid in (("BD1B", "BD1B"), ("BD1A", "BD1A"), ("BD2B", "BD2B"), ("BD2A", "BD2A"),
                       ("BD3B", "BD3B"), ("BD3A", "BD3A"), ("SD2A", "SD2A_MAIN"), ("SD1B", "SD1B_MAIN")):
        if token in blob:
            return cid, True
    if "SD1/2" in blob or "SEGREGATED" in blob:
        return "SD12_SEG", True
    # A dock named in the text, or known from the dock log
    text_dock = None
    for token, dock in (("BARGE DOCK 1", "BD1"), ("BD1", "BD1"), ("BARGE DOCK 2", "BD2"), ("BD2", "BD2"),
                        ("BARGE DOCK 3", "BD3"), ("BD3", "BD3"), ("SHIP DOCK 2", "SD2"), ("SHIP DOCK 1", "SD1")):
        if token in blob:
            text_dock = dock
            break
    known_dock = dock_hint or text_dock
    if known_dock and mtype in ("BARGE", "VESSEL"):
        cid = line_for_dock(known_dock, high_sulfur, tank_ids, gross_vol)
        if cid:
            return cid, True

    if mtype == "RAIL":
        return "RAIL_RC", True
    if mtype == "TRUCK" or any(w in blob for w in ("VAC TRUCK", "VACUUM TRUCK", "VAC-TRUCK", "VIA TRUCK", "BY TRUCK", "SCAVENGER", "CIRCULAT")):
        return "NO_LINE", True
    if mtype in ("TANK TRANSFER", "INTERNAL", "BOOK") or (len({1 if _leg_bbl(l) > 0 else -1 for l in legs if _leg_bbl(l) != 0}) == 2 and mtype == "PIPELINE"):
        # 30-1 and 30-2 are a pair on Manifold 5 and move product between them without a spine line (Portal Order 153302).
        uniq_tanks = {t for t in tank_ids if t}
        if uniq_tanks and uniq_tanks <= {"30-1", "30-2"} and len(uniq_tanks) == 2 and "200-" not in blob and "100-" not in blob:
            return "NO_LINE", True
        return "SPINE_XFER", True
    if mtype == "BARGE":
        # High-sulphur cargo cannot use the LSFO-only lines 1A / 3A.
        if "200-7" in tank_ids:
            return "BD2A", True
        return ("BD1B" if high_sulfur else "BD1A"), True
    if mtype == "VESSEL":
        if high_sulfur:
            return "SD1B_MAIN", True
        if gross_vol > 95_000 and "200-3" in tank_ids and len(tank_ids) == 1:
            return "SD1B_MAIN", True
        return "SD12_SEG", True
    if mtype == "PIPELINE":
        return "SPINE_XFER", True
    return "BD1A", True


def _leg_bbl(leg: dict[str, Any]) -> float:
    for k in ("actual_bbl", "bol_bbl", "planned_bbl"):
        if leg.get(k) is not None:
            return float(leg[k])
    return 0.0


def movement_h2s_readings(ds, movement_id: int) -> dict[str, Any]:
    """Extract max vapor H2S (ppm) and liquid H2S (mg/kg or ppm) across delivery_units and linked COAs."""
    from . import coa

    vapor_vals: list[tuple[float, str]] = []
    liquid_vals: list[tuple[float, str]] = []

    for u in ds.units.get(movement_id, []):
        if quality_evidence.predicted(u):
            continue
        specs = json.loads(u.get("specs") or "[]") if isinstance(u.get("specs"), str) else (u.get("specs") or [])
        src = u.get("name") or "Unit"
        for s in specs:
            if not isinstance(s, dict):
                continue
            key = (s.get("key") or "").lower()
            val = coa.spec_number(s.get("value"))
            if val is None:
                continue
            unit_lbl = (s.get("unit") or "").lower()
            if key == "h2s_vapor" or ("vapor" in (s.get("label") or "").lower() and "h2s" in key):
                vapor_vals.append((val, src))
            elif key == "h2s":
                if "ppm" in unit_lbl and val > 5.0:
                    # High ppm entry without mg/kg unit on a barge/ship COA is frequently vapor space H2S
                    liquid_vals.append((val, src))
                else:
                    liquid_vals.append((val, src))

    doc_ids = {d["id"] for d in ds.docs.get(movement_id, [])}
    if doc_ids:
        for c in getattr(ds, "coas", []):
            if c.get("document_id") not in doc_ids:
                continue
            specs = json.loads(c.get("specs") or "[]") if isinstance(c.get("specs"), str) else (c.get("specs") or [])
            src = f"Tank {c.get('tank_id') or ''} COA".strip()
            for s in specs:
                if not isinstance(s, dict):
                    continue
                key = (s.get("key") or "").lower()
                val = coa.spec_number(s.get("value"))
                if val is None:
                    continue
                if key == "h2s_vapor":
                    vapor_vals.append((val, src))
                elif key == "h2s":
                    liquid_vals.append((val, src))

    # Also check logged delays on this movement if operator typed h2s_ppm there
    for d in getattr(ds, "delays_by_move", {}).get(movement_id, []):
        if d.get("h2s_ppm") is not None:
            vapor_vals.append((float(d["h2s_ppm"]), "Delay log"))

    max_vapor = max(vapor_vals, key=lambda x: x[0]) if vapor_vals else (None, None)
    max_liquid = max(liquid_vals, key=lambda x: x[0]) if liquid_vals else (None, None)
    return {
        "h2s_vapor_ppm": max_vapor[0],
        "h2s_vapor_source": max_vapor[1],
        "h2s_liquid": max_liquid[0],
        "h2s_liquid_source": max_liquid[1],
    }


# --------------------------------------------------------------------------- Operational Milestones & Window Physics

def _dock_log_entry(ds, movement_id: int) -> dict[str, Any] | None:
    return getattr(ds, "dock_logs_by_move", {}).get(movement_id)


def _direction(legs: list[dict[str, Any]], deals: list[dict[str, Any]]) -> str:
    """'load' (out of shore tanks), 'discharge' (into them), 'transfer' (both), or '' when there are no tank legs."""
    signs = {1 if _leg_bbl(l) > 0 else -1 for l in legs if _leg_bbl(l) != 0}
    if signs == {1, -1}:
        return "transfer"
    if signs == {1}:
        return "discharge"
    if signs == {-1}:
        return "load"
    sides = {d.get("side") for d in deals}
    if sides == {"BUY"}:
        return "discharge"
    if sides == {"SELL"}:
        return "load"
    return ""


def _observed_rate(
    ds,
    corridor: dict[str, Any],
    dock_id: str | None,
    direction: str,
    gross_bbl: float,
) -> tuple[float, str] | None:
    """What the dock log says a parcel of this size achieves: total barrels over total pumping hours of similar visits.

    The whole-visit rate rises steeply with parcel size (a 15 kb ship parcel has averaged a few hundred bbl/hr, a
    190 kb one over 7,000), so one average per dock badly misjudges anything that is not a typical size. Visits
    between half and twice the planned volume are used: at this dock when there are two or more, else at every dock
    of the same kind, else the two closest in size.
    """
    visits = getattr(ds, "dock_rate_obs", None) or []
    kind = (topo.DOCKS.get(dock_id or "") or {}).get("kind") or ("ship" if corridor.get("id") in ("SD12_SEG", "SD12_20") else None)
    if kind not in ("ship", "barge") or direction not in ("load", "discharge") or gross_bbl <= 0:
        return None
    same_way = [v for v in visits if v.get("kind") == kind and v.get("direction") == direction]
    unit = f"{kind} {'loads' if direction == 'load' else 'discharges'}"

    def similar(v: dict[str, Any]) -> bool:
        return 0.5 * gross_bbl <= v["bbls"] <= 2.0 * gross_bbl

    here = [v for v in same_way if v.get("dock_id") == dock_id and similar(v)]
    anywhere = [v for v in same_way if similar(v)]
    if len(here) >= 2:
        pool, where = here, f"{len(here)} similar-size {unit} at {topo.DOCKS[dock_id]['name']}"
    elif len(anywhere) >= 2:
        pool, where = anywhere, f"{len(anywhere)} similar-size {unit} across the {kind} docks"
    elif len(same_way) >= 2:
        pool = sorted(same_way, key=lambda v: abs(math.log(v["bbls"] / gross_bbl)))[:2]
        where = f"the 2 closest-size {unit} (none of similar size yet)"
    else:
        return None
    hours = sum(v["hours"] for v in pool)
    if hours <= 0:
        return None
    return round(sum(v["bbls"] for v in pool) / hours, 0), f"dock log, {where}"


def _planning_rate(
    ds,
    corridor: dict[str, Any] | None,
    dock_id: str | None,
    direction: str,
    legs: list[dict[str, Any]],
    gross_bbl: float = 0.0,
    rate_cap_bph: float | None = None,
) -> tuple[float, str]:
    """Rate to plan a pump window with: the lowest of any vessel/shore cap, tank pump rate, line limit and dock log."""
    if not corridor:
        return (max(float(rate_cap_bph), 400.0), "vessel / shore rate cap") if rate_cap_bph and rate_cap_bph > 0 else (3500.0, "planning default")
    cands: list[tuple[float, str]] = []
    if rate_cap_bph and rate_cap_bph > 0:
        cands.append((float(rate_cap_bph), "vessel / shore rate cap"))
    tank_rates = []
    for leg in legs:
        t = ds.tank_by_id.get(leg["tank_id"])
        if not t:
            continue
        r = t.get("rate_in") if _leg_bbl(leg) >= 0 else t.get("rate_out")
        if r and r > 0:
            tank_rates.append(float(r))
    if tank_rates:
        cands.append((min(tank_rates), "tank pump rate, one cargo pump" if direction == "load" else "tank rate"))
    if corridor.get("rate_cap_bbl_hr"):
        cands.append((float(corridor["rate_cap_bbl_hr"]), f"{corridor['line_name']} limit"))
    obs = _observed_rate(ds, corridor, dock_id, direction, gross_bbl)
    if obs:
        cands.append(obs)
    else:
        cands.append((float(corridor["default_rate_bbl_hr"]), "planning default, no dock log yet"))
    rate, basis = min(cands, key=lambda c: c[0])
    return max(rate, 400.0), basis


def movement_execution(ds, movement: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    """Compute sub-day execution KPIs and the estimated/actual dock, line and tank occupancy window for any movement.

    The strip window here is the deck's nominal time straight after pumping; evaluate_schedule() then pushes it back
    when the stripper is busy with another of our movements.
    """
    mid = movement["id"]
    legs = ds.legs.get(mid, [])
    deals = ds.deals.get(mid, [])
    is_bostco = (movement.get("location") or "").upper() == "BOSTCO"
    dock_entry = _dock_log_entry(ds, mid) if is_bostco else None
    log_dock, log_berth = topo.dock_and_berth(dock_entry.get("section_dock"), dock_entry.get("dock_code")) if dock_entry else (None, None)
    corridor_id, corridor_inferred = infer_corridor(movement, legs, deals, ds.tank_by_id, dock_hint=log_dock)
    corridor = CORRIDOR_BY_ID.get(corridor_id or "")

    tank_ids = list(dict.fromkeys(l["tank_id"] for l in legs if l.get("tank_id")))
    peers = peer_tanks_in_text(movement, tank_ids) if corridor_id == "SPINE_XFER" else []
    direction = _direction(legs, deals)
    dock_id = (corridor or {}).get("dock_id")
    if corridor_id in ("SD12_SEG", "SD12_20"):
        blob = f"{movement.get('transport') or ''} {movement.get('description') or ''} {movement.get('notes') or ''}".upper()
        dock_id = log_dock if log_dock in ("SD1", "SD2") else ("SD2" if "SHIP DOCK 2" in blob or re.search(r"\bSD\s*2\b", blob) else
                                                              "SD1" if "SHIP DOCK 1" in blob or re.search(r"\bSD\s*1\b", blob) else None)
    dock = topo.DOCKS.get(dock_id or "")

    gross_bbl = sum(abs(_leg_bbl(l)) for l in legs)
    if direction == "transfer":
        gross_bbl = sum(_leg_bbl(l) for l in legs if _leg_bbl(l) > 0) or gross_bbl / 2.0
    if gross_bbl <= 0:
        gross_bbl = sum(
            abs((d.get("contract_qty") or 0.0) * (d.get("est_bbl_per_unit") or 1.0))
            for d in deals
        )

    dt_nom = parse_dt(movement.get("nominated_at"))
    dt_clr = parse_dt(movement.get("terminal_cleared_at"))
    dt_ten = parse_dt(movement.get("tendered_at"))
    dt_brt = parse_dt(movement.get("berthed_at"))
    dt_com = parse_dt(movement.get("commenced_at"))
    dt_cmp = parse_dt(movement.get("completed_at"))
    dt_lcl = parse_dt(movement.get("line_cleared_at"))
    pause_hrs = max(0.0, float(movement.get("pause_hours") or 0.0))

    notice_lag_h = hours_between(dt_nom, dt_clr)
    if notice_lag_h is not None and notice_lag_h < 0:
        notice_lag_h = 0.0

    berth_wait_h = hours_between(dt_ten, dt_brt)
    if berth_wait_h is None and dt_ten and dt_com:
        berth_wait_h = hours_between(dt_ten, dt_com)
    if berth_wait_h is not None and berth_wait_h < 0:
        berth_wait_h = 0.0

    hose_prep_h = hours_between(dt_brt, dt_com)
    if hose_prep_h is not None and hose_prep_h < 0:
        hose_prep_h = 0.0

    gross_pump_h = hours_between(dt_com, dt_cmp)
    if gross_pump_h is not None and gross_pump_h < 0:
        gross_pump_h = 0.0
    active_pump_h = round(max(0.0, gross_pump_h - pause_hrs), 2) if gross_pump_h is not None else None
    achieved_rate = (
        round(gross_bbl / active_pump_h, 0)
        if active_pump_h and active_pump_h >= 0.25 and gross_bbl > 0
        else None
    )

    strip_actual_h = hours_between(dt_cmp, dt_lcl)
    if strip_actual_h is not None and strip_actual_h < 0:
        strip_actual_h = 0.0

    end_ref = dt_lcl or dt_cmp
    turnaround_h = hours_between(dt_ten, end_ref) if (dt_ten and end_ref) else None
    if turnaround_h is not None and turnaround_h < 0:
        turnaround_h = 0.0

    # Forward estimate for the schedule and for movements still in progress
    vessel_rate_cap = movement.get("vessel_rate_cap_bph")
    est_rate, rate_basis = _planning_rate(ds, corridor, dock_id, direction, legs, gross_bbl, rate_cap_bph=vessel_rate_cap)
    est_pump_h = round(max(2.0, gross_bbl / est_rate) if gross_bbl > 0 else 4.0, 1)
    verify_h = float(corridor["verify_hours_default"]) if corridor else 1.5
    strip_nominal_h = float(corridor["strip_hours_default"]) if corridor else 3.0
    backload_h = 18.0 if movement.get("backload_first") else 0.0
    multigrade_h = 8.0 if movement.get("multi_grade") else 0.0

    # Anchor occupancy timeline
    move_day = date.fromisoformat(movement["move_date"])
    sort_offset_min = min(10, max(0, int(movement.get("sort_order") or 0))) * 20
    default_anchor = datetime.combine(move_day, time(8, 0)) + timedelta(minutes=sort_offset_min)

    start_dt = dt_brt or dt_com or dt_ten or default_anchor
    pump_start_dt = dt_com or (start_dt + timedelta(hours=verify_h + backload_h))
    pump_end_dt = dt_cmp or (pump_start_dt + timedelta(hours=est_pump_h + multigrade_h + pause_hrs))
    if pump_end_dt < pump_start_dt:
        pump_end_dt = pump_start_dt + timedelta(hours=1.0)
    strip_end_dt = dt_lcl or (pump_end_dt + timedelta(hours=strip_nominal_h))
    if strip_end_dt < pump_end_dt:
        strip_end_dt = pump_end_dt

    # Every inbound tank settles 4 h before close-out (BOSTCO 101), so it is not ready to ship from until then.
    receives = is_bostco and any(_leg_bbl(l) > 0 for l in legs)
    settle_h = topo.SETTLE_HOURS_INBOUND if receives else 0.0
    tank_ready_dt = strip_end_dt + timedelta(hours=settle_h) if receives else None

    # Railcar dwell & Amendment 9 §1.5 storage exposure
    rail_dwell_days = None
    rail_cars_est = None
    rail_storage_usd = 0.0
    is_rail = (movement.get("movement_type") or "").upper() == "RAIL"
    if is_rail:
        units = ds.units.get(mid, [])
        by_volume = max(1, round(gross_bbl / EST_BBL_PER_RAILCAR)) if gross_bbl > 0 else 1
        # Cars listed one by one are the count; a single line standing for the whole cut of cars is not.
        listed = len(units)
        rail_cars_est = listed if listed and gross_bbl <= listed * EST_BBL_PER_RAILCAR * 1.5 else by_volume
    if is_rail and (dt_ten is not None or dt_cmp is not None or dt_lcl is not None):
        ref_start = dt_ten or default_anchor
        if dt_cmp or dt_lcl:
            ref_end = dt_lcl or dt_cmp
        elif today and movement.get("stage") in PRE_GAUGE_STAGES and move_day <= today:
            ref_end = max(pump_end_dt, datetime.combine(today, time(17, 0)))
        else:
            ref_end = strip_end_dt
        dwell_h = hours_between(ref_start, ref_end) or 0.0
        rail_dwell_days = round(max(0.0, dwell_h / 24.0), 2)
        if is_bostco and rail_dwell_days > RAIL_FREE_DAYS:
            rail_storage_usd = round((rail_dwell_days - RAIL_FREE_DAYS) * rail_cars_est * RAIL_STORAGE_USD_PER_CAR_DAY, 2)

    delays = getattr(ds, "delays_by_move", {}).get(mid, [])
    logged_delay_h = round(sum(float(d.get("lost_hours") or 0.0) for d in delays), 2)

    out_ids = list(dict.fromkeys(l["tank_id"] for l in legs if l.get("tank_id") and _leg_bbl(l) < 0))
    in_ids = list(dict.fromkeys(l["tank_id"] for l in legs if l.get("tank_id") and _leg_bbl(l) > 0))
    route = (
        topo.route_description(corridor_id, tank_ids, dock_id, direction != "discharge", peers, out_ids, in_ids)
        if corridor else None
    )
    if route and corridor_id == "NO_LINE":
        blob_u = " ".join(str(movement.get(k) or "") for k in ("description", "transport", "notes")).upper()
        if (movement.get("movement_type") or "").upper() == "TRUCK" or any(
            w in blob_u for w in ("VAC TRUCK", "VACUUM TRUCK", "VAC-TRUCK", "VIA TRUCK", "BY TRUCK")
        ):
            t_lbl = " + ".join(tank_ids)
            route = {**route, "text": f"{t_lbl} · Vac truck (no pipe)" if t_lbl else "Vac truck (no pipe)"}
    fmt = "%Y-%m-%dT%H:%M"

    return {
        "corridor_id": corridor_id,
        "corridor_inferred": corridor_inferred,
        "corridor_name": corridor["short_name"] if corridor else None,
        "dock_group": corridor["dock_group"] if corridor else None,
        "dock_id": dock_id,
        "dock_name": dock["name"] if dock else None,
        "berth": log_berth,
        "line_name": corridor["line_name"] if corridor else None,
        "line_service": corridor["service"] if corridor else None,
        "direction": direction,
        "route_text": route["text"] if route else None,
        "route_bridges": route["bridges"] if route else [],
        "linefill_bbl": topo.route_linefill(corridor_id, tank_ids, peers) if corridor else None,
        "gross_bbl": round(gross_bbl, 1),
        "vessel_rate_cap_bph": float(vessel_rate_cap) if vessel_rate_cap else None,
        "est_rate_bbl_hr": round(est_rate, 0),
        "rate_basis": rate_basis,
        "notice_lag_hours": notice_lag_h,
        "berth_wait_hours": berth_wait_h,
        "hose_prep_hours": hose_prep_h,
        "gross_pump_hours": gross_pump_h,
        "active_pump_hours": active_pump_h,
        "pause_hours": pause_hrs if pause_hrs > 0 else None,
        "achieved_rate_bbl_hr": achieved_rate,
        "strip_hours": strip_actual_h if strip_actual_h is not None else round(strip_nominal_h, 1),
        "strip_is_actual": strip_actual_h is not None,
        "strip_nominal_hours": round(strip_nominal_h, 1),
        "strip_wait_hours": 0.0,
        "strip_behind": None,
        "stripper": corridor.get("stripper") if corridor else None,
        "settle_hours": settle_h,
        "tank_ready": tank_ready_dt.strftime(fmt) if tank_ready_dt else None,
        "turnaround_hours": turnaround_h,
        "rail_dwell_days": rail_dwell_days,
        "rail_cars_est": rail_cars_est,
        "rail_storage_usd": rail_storage_usd,
        "logged_delay_hours": logged_delay_h,
        "logged_delay_count": len(delays),
        "window_start": start_dt.strftime(fmt),
        "pump_start": pump_start_dt.strftime(fmt),
        "pump_end": pump_end_dt.strftime(fmt),
        "strip_end": strip_end_dt.strftime(fmt),
        "window_end": strip_end_dt.strftime(fmt),
        "_start_dt": start_dt,
        "_pump_start_dt": pump_start_dt,
        "_pump_end_dt": pump_end_dt,
        "_strip_end_dt": strip_end_dt,
        "_tank_ready_dt": tank_ready_dt,
        "_span": route["span"] if route else None,
    }


def _apply_stripper_queue(ds, exec_by_id: dict[int, dict[str, Any]], movement_ids: list[int]) -> None:
    """Push planned line strips back when the stripper they need is still busy with another of our movements.

    BOSTCO strips dock lines in the order movements finish, on two common strippers (A/B) for the whole terminal and
    stripper C for the LSFO-only lines. Only our own movements are known here, so this is the best case: other
    customers' strips ahead in the queue add to it.
    """
    free: dict[str, list[tuple[datetime, str | None]]] = {
        "AB": [(datetime.min, None)] * topo.COMMON_STRIPPERS,
        "C": [(datetime.min, None)] * topo.LSFO_STRIPPERS,
    }
    jobs = sorted(
        ((exec_by_id[mid]["_pump_end_dt"], mid) for mid in movement_ids),
        key=lambda j: (j[0], j[1]),
    )
    fmt = "%Y-%m-%dT%H:%M"
    for pump_end, mid in jobs:
        ex = exec_by_id[mid]
        cor = CORRIDOR_BY_ID.get(ex["corridor_id"] or "")
        pool = (cor or {}).get("stripper")
        if not pool or ex["gross_bbl"] <= 0:
            continue
        code = ds.movements[mid]["move_code"]
        nominal = timedelta(hours=float(cor["strip_hours_default"]))
        slots = free[pool]
        k = min(range(len(slots)), key=lambda i: slots[i][0])
        if ex["strip_is_actual"]:
            slots[k] = (max(slots[k][0], ex["_strip_end_dt"]), code)
            continue
        start = max(pump_end, slots[k][0])
        end = start + nominal
        wait_h = round((start - pump_end).total_seconds() / 3600.0, 1)
        if wait_h > 0:
            ex["strip_wait_hours"] = wait_h
            ex["strip_behind"] = slots[k][1]
            ex["strip_hours"] = round(wait_h + nominal.total_seconds() / 3600.0, 1)
            ex["_strip_end_dt"] = end
            ex["strip_end"] = end.strftime(fmt)
            ex["window_end"] = ex["strip_end"]
            if ex["_tank_ready_dt"] is not None:
                ex["_tank_ready_dt"] = end + timedelta(hours=ex["settle_hours"])
                ex["tank_ready"] = ex["_tank_ready_dt"].strftime(fmt)
        slots[k] = (end, code)


# --------------------------------------------------------------------------- Schedule Lockout & TSA Guardrails

def _overlaps(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    s = max(a0, b0)
    e = min(a1, b1)
    return round((e - s).total_seconds() / 3600.0, 1) if e > s else 0.0


def evaluate_schedule(ds, proj, today: date) -> tuple[dict[int, list[dict]], dict[int, dict]]:
    """Evaluate all movements for predecessor overlaps, BOSTCO contention, working-ullage (net_safe_fill + line
    strip buffer) breaches, and Contract 24-0019 TSA guardrails.

    BOSTCO contention is what the terminal actually shares between movements: a pipe (one movement at a time,
    strip included), a dock (four barges or one ship), the strippers (queued), a tank pair's pumps, and a tank
    that is still settling after a receipt.

    Returns (board_warnings_by_mid, detail_checks_by_mid). Each check carries `lockouts` and `tsa` (alerts),
    `advisories` (context, never an alert) and `gates` (what BOSTCO needs before arrival).
    """
    from .domain import in_closeout

    exec_by_id: dict[int, dict[str, Any]] = {}
    for mid, m in ds.movements.items():
        exec_by_id[mid] = movement_execution(ds, m, today=today)

    board_warns: dict[int, list[dict]] = defaultdict(list)
    checks_by_id: dict[int, dict[str, Any]] = {}

    # Evaluate upcoming/active horizon for conflict detection (recent 7d through all future moves)
    horizon_cutoff = today - timedelta(days=7)

    # Pre-collect BOSTCO corridor windows in horizon
    bostco_active_ids = [
        mid for mid, m in ds.movements.items()
        if (m.get("location") or "").upper() == "BOSTCO"
        and date.fromisoformat(m["move_date"]) >= horizon_cutoff
    ]
    _apply_stripper_queue(ds, exec_by_id, bostco_active_ids)

    for mid, m in ds.movements.items():
        ex = exec_by_id[mid]
        loc = (m.get("location") or "").upper()
        is_bostco = loc == "BOSTCO"
        move_day = date.fromisoformat(m["move_date"])
        is_open = (m.get("stage") in PRE_GAUGE_STAGES
                   and move_day >= (horizon_cutoff if is_bostco else today)
                   and not in_closeout(ds, m, today))
        in_horizon = move_day >= horizon_cutoff
        has_explicit_timing = bool(
            m.get("corridor_id")
            or m.get("tendered_at")
            or m.get("berthed_at")
            or m.get("commenced_at")
            or m.get("backload_first")
            or m.get("multi_grade")
        )

        lockout_items: list[dict[str, Any]] = []
        tsa_items: list[dict[str, Any]] = []
        advisory_items: list[dict[str, Any]] = []   # worth knowing, never raised as an alert
        gate_items: list[dict[str, Any]] = []       # what BOSTCO needs before arrival
        h2s = movement_h2s_readings(ds, mid)

        # 1. Predecessor dependency check (works across ALL locations)
        dep_id = m.get("depends_on_id")
        if dep_id and dep_id in ds.movements and dep_id != mid:
            pred = ds.movements[dep_id]
            pred_ex = exec_by_id[dep_id]
            overlap_h = _overlaps(
                ex["_start_dt"], ex["_strip_end_dt"],
                pred_ex["_start_dt"], pred_ex["_strip_end_dt"],
            )
            if pred_ex["_strip_end_dt"] > ex["_start_dt"]:
                lag_h = round((pred_ex["_strip_end_dt"] - ex["_start_dt"]).total_seconds() / 3600.0, 1)
                msg = (
                    f"Starts {lag_h:g}h before predecessor {pred['move_code']} "
                    f"({pred.get('transport') or pred.get('description') or pred['movement_type']}) clears line/ullage "
                    f"({pred_ex['strip_end'].replace('T', ' ')})"
                )
                lockout_items.append({
                    "rule": "PREDECESSOR_OVERLAP",
                    "severity": "danger" if lag_h >= 4 else "warning",
                    "title": f"Predecessor {pred['move_code']} overlap ({lag_h:g}h)",
                    "detail": msg,
                })

        # 2. BOSTCO-specific Piping, Berth, Rail & Working-Ullage Guardrails
        if is_bostco and in_horizon:
            cid = ex["corridor_id"]
            cor = CORRIDOR_BY_ID.get(cid or "")

            # 2a. Tank Net Working Capacity (IFR / <10 API) + Shoreline Strip Buffer
            # domain.analyze() already flags > gross_safe_fill; here we catch > net_safe_fill (WEB 280/281 stop risk)
            headroom_issues: list[tuple[str, str, float]] = []
            if proj and move_day >= proj.start:
                for leg in ds.legs.get(mid, []):
                    vol = _leg_bbl(leg)
                    if vol <= 0:
                        continue
                    tank = ds.tank_by_id.get(leg["tank_id"])
                    if not tank:
                        continue
                    after_bal = proj.after.get((mid, leg["tank_id"]), proj.balance(move_day, leg["tank_id"]))
                    strip_buf = 0.5 * float(ex.get("linefill_bbl") or 0.0)
                    peak_bal = after_bal + strip_buf
                    if after_bal > tank["gross_safe_fill"]:
                        headroom_issues.append((tank["id"], "danger", round(after_bal - tank["gross_safe_fill"])))
                    elif peak_bal > tank["net_safe_fill"]:
                        over_net = round(peak_bal - tank["net_safe_fill"])
                        headroom_issues.append((tank["id"], "warn", over_net))
                        msg = (
                            f"Tank {tank['id']} reaches ~{peak_bal:,.0f} bbl (after move {after_bal:,.0f} + {strip_buf:,.0f} bbl strip buffer), "
                            f"{over_net:,.0f} bbl above net working fill ({tank['net_safe_fill']:,.0f} bbl) — mid-discharge tank-full stop risk. "
                            f"Space in another tank does not authorize switching without a revised T4 nomination."
                        )
                        lockout_items.append({
                            "rule": "WORKING_ULLAGE_NET",
                            "severity": "warning",
                            "title": f"Tank {tank['id']} net working fill risk (+{over_net:,.0f} bbl)",
                            "detail": msg,
                        })

            # 2b. Same pipe, same dock, shared pumps and tank settling against concurrent BOSTCO movements
            my_legs = ds.legs.get(mid, [])
            my_tanks = {l["tank_id"] for l in my_legs if l.get("tank_id")}
            my_out = {l["tank_id"] for l in my_legs if _leg_bbl(l) < 0}
            my_in = {l["tank_id"] for l in my_legs if _leg_bbl(l) > 0}
            dock = topo.DOCKS.get(ex.get("dock_id") or "")
            dock_peers: list[int] = []
            line_busy_with: set[int] = set()
            line_busy_board = False

            for other_id in bostco_active_ids:
                if other_id == mid:
                    continue
                other = ds.movements[other_id]
                oex = exec_by_id[other_id]
                ocid = oex["corridor_id"]
                ocor = CORRIDOR_BY_ID.get(ocid or "")
                if not cor or not ocor or ex["gross_bbl"] <= 0 or oex["gross_bbl"] <= 0:
                    continue
                if m.get("completed_at"):
                    continue   # already pumped: what it had to wait for is in the delay log, not a planning flag

                other_has_timing = bool(
                    other.get("corridor_id")
                    or other.get("tendered_at")
                    or other.get("berthed_at")
                    or other.get("commenced_at")
                    or other.get("backload_first")
                    or other.get("multi_grade")
                )
                combined_dur_h = (
                    (ex["_strip_end_dt"] - ex["_start_dt"]).total_seconds()
                    + (oex["_strip_end_dt"] - oex["_start_dt"]).total_seconds()
                ) / 3600.0
                emit_board_overlap = is_open and (has_explicit_timing or other_has_timing or combined_dur_h > 22.0)
                other_lbl = f"{other['move_code']} ({other.get('transport') or other.get('description') or other['movement_type']})"
                # The movement that arrives second is the one that waits, so it carries the flag.
                arrives_second = (ex["_start_dt"], mid) > (oex["_start_dt"], other_id)
                other_legs = ds.legs.get(other_id, [])
                other_tanks = {l["tank_id"] for l in other_legs if l.get("tank_id")}

                # One pipe carries one movement at a time, strip included. A placeholder with no tanks and no line
                # chosen has only a guessed line, and a guess is not grounds for saying the pipe is taken.
                line_known = (bool(my_legs) or not ex["corridor_inferred"]) and (bool(other_legs) or not oex["corridor_inferred"])
                same_pipe = line_known and cid == ocid and cid not in ("NO_LINE", "RAIL_RC")
                if same_pipe and cid == "SPINE_XFER":
                    same_pipe = topo.spans_overlap(ex["_span"], oex["_span"])
                if same_pipe and arrives_second:
                    ov_h = _overlaps(ex["_start_dt"], ex["_strip_end_dt"], oex["_start_dt"], oex["_strip_end_dt"])
                    if ov_h >= 1.0:
                        line_busy_with.add(other_id)
                        line_busy_board = line_busy_board or emit_board_overlap

                # Berth space: count who is already alongside the same dock when this one arrives.
                if dock and arrives_second and oex.get("dock_id") == ex.get("dock_id"):
                    if _overlaps(ex["_start_dt"], ex["_pump_end_dt"], oex["_start_dt"], oex["_pump_end_dt"]) >= 1.0:
                        dock_peers.append(other_id)

                # Paired tanks share one strip/circulation pump (and two cargo pumps). Two line strips into the pair
                # cannot run together; the most it costs is one strip time, so it is context, not an alert.
                shared_pairs = sorted(
                    (t, topo.pair_partner(t)) for t in my_tanks if topo.pair_partner(t) in other_tanks
                )
                if shared_pairs and arrives_second and cor.get("stripper") and ocor.get("stripper"):
                    t_mine, t_theirs = shared_pairs[0]
                    strip_ov = _overlaps(ex["_pump_end_dt"], ex["_strip_end_dt"], oex["_pump_end_dt"], oex["_strip_end_dt"])
                    if strip_ov >= 1.0:
                        advisory_items.append({
                            "rule": "PAIR_STRIP_PUMP",
                            "title": f"{t_mine}/{t_theirs} share one strip pump",
                            "detail": (
                                f"While a line is stripped into one tank of a pair, neither tank can use the strip pump. "
                                f"This line strip overlaps the one for {other_lbl} by {strip_ov:g}h, so the second waits "
                                f"for the first."
                            ),
                        })
                    other_out = {l["tank_id"] for l in other_legs if _leg_bbl(l) < 0}
                    if t_mine in my_out and t_theirs in other_out:
                        pump_ov = _overlaps(ex["_pump_start_dt"], ex["_pump_end_dt"], oex["_pump_start_dt"], oex["_pump_end_dt"])
                        if pump_ov >= 1.0:
                            one_pump = topo.deck_tank_rates(t_mine)["out_one_pump"]
                            advisory_items.append({
                                "rule": "PAIR_CARGO_PUMPS",
                                "title": f"{t_mine}/{t_theirs} share two cargo pumps",
                                "detail": (
                                    f"Both tanks ship at once for {pump_ov:g}h with {other['move_code']}: "
                                    f"one cargo pump each, about {one_pump:,.0f} bbl/hr."
                                ),
                            })

                # A tank that has just received must settle 4 h before close-out, so it cannot ship before then.
                other_in = {l["tank_id"] for l in other_legs if _leg_bbl(l) > 0}
                settling = sorted(my_out & other_in)
                ready_dt = oex.get("_tank_ready_dt")
                if settling and ready_dt and oex["_pump_start_dt"] <= ex["_pump_start_dt"] < ready_dt:
                    early_h = round((ready_dt - ex["_pump_start_dt"]).total_seconds() / 3600.0, 1)
                    # A receipt that has not finished pumping is an estimate: an hour or two either way is not news.
                    if early_h >= (1.0 if other.get("completed_at") else 2.0):
                        tank_txt = ", ".join(settling)
                        msg = (
                            f"Tank {tank_txt} is still receiving, stripping or settling from {other_lbl} until "
                            f"{oex['tank_ready'].replace('T', ' ')} ({topo.SETTLE_HOURS_INBOUND:g}h settling before close-out, "
                            f"unless BOSTCO waives it in writing). This load starts {early_h:g}h before that."
                        )
                        title = f"Tank {tank_txt} not settled after {other['move_code']} ({early_h:g}h early)"
                        lockout_items.append({"rule": "TANK_SETTLING", "severity": "warning", "title": title, "detail": msg})

            # One flag per movement for a busy pipe, however many of ours are ahead of it on that pipe.
            if line_busy_with:
                ahead = sorted(line_busy_with, key=lambda i: (exec_by_id[i]["_start_dt"], i))
                free_dt = max(exec_by_id[i]["_strip_end_dt"] for i in ahead)
                wait_h = round(max(0.0, (free_dt - ex["_start_dt"]).total_seconds() / 3600.0), 1)
                codes = [ds.movements[i]["move_code"] for i in ahead]
                alt = LINE_ALTERNATIVES.get(cid)
                msg = (
                    f"{cor['line_name']} is one pipe and takes one movement at a time, line strip included. "
                    f"Ahead of this one: {', '.join(codes)}. On current timings the line is free from "
                    f"{free_dt.strftime('%Y-%m-%d %H:%M')}, {wait_h:g}h after this one is planned to start."
                    + (f" If it cannot wait, {alt}." if alt else "")
                )
                more = f" +{len(codes) - 1} more" if len(codes) > 1 else ""
                title = f"{cor['line_name']} busy with {codes[0]}{more} (free in {wait_h:g}h)"
                lockout_items.append({"rule": "LINE_BUSY", "severity": "warning", "title": title, "detail": msg})

            # A second ship on the same line is already flagged as a busy line; say "dock full" only when that is news.
            dock_full = (
                dock is not None
                and dock["kind"] in ("barge", "ship")
                and len(dock_peers) >= int(dock.get("capacity") or 1)
                and not (dock["kind"] == "ship" and set(dock_peers) <= line_busy_with)
            )
            if dock_full:
                cap = int(dock.get("capacity") or 1)
                unit = "barges" if dock["kind"] == "barge" else "ship"
                peer_codes = [ds.movements[i]["move_code"] for i in dock_peers[:5]]
                msg = (
                    f"{dock['name']} takes {cap} {unit} at a time and {len(dock_peers)} of ours "
                    f"({', '.join(peer_codes)}) are planned alongside when this one arrives."
                )
                title = f"{dock['name']} full on arrival ({len(dock_peers)} alongside)"
                lockout_items.append({"rule": "DOCK_FULL", "severity": "warning", "title": title, "detail": msg})

            # 2c. High-sulphur product on an LSFO-only line
            if cor and cor.get("service") == "LSFO":
                hs_tanks = sorted(
                    t for t in my_tanks
                    if str((ds.tank_by_id.get(t) or {}).get("grade") or "").upper().startswith("HS")
                )
                if hs_tanks:
                    msg = (
                        f"{cor['line_name']} is dedicated to LSFO (0.50% S or less) and stripped by the LSFO-only stripper C; "
                        f"tank {', '.join(hs_tanks)} holds high-sulphur fuel oil. Use a general-service line instead."
                    )
                    title = f"High-sulphur tank {', '.join(hs_tanks)} on LSFO-only {cor['line_name']}"
                    lockout_items.append({"rule": "LSFO_LINE_SEGREGATION", "severity": "warning", "title": title, "detail": msg})
                    if is_open:
                        board_warns[mid].append({"code": "bostco_lockout", "severity": "warning", "title": title, "detail": msg})

            # 2c2. 20" VGO / Fuel Oil ship line serves Area 1 only (Manifolds M3-M1)
            if cid == "SD12_20":
                west_tanks = sorted(
                    t for t in my_tanks
                    if topo.area_of(t) is not None and topo.area_of(t) != 1
                )
                if west_tanks:
                    msg = (
                        f'The 20" VGO / Fuel Oil ship line starts at Manifold 3 (Area 1 island) and cannot reach '
                        f'tank {", ".join(west_tanks)} west of M3. Use a 36" ship line (SD1B/SD2A) or the 12" LSFO line instead.'
                    )
                    title = f'20" ship line cannot reach tank {", ".join(west_tanks)} (west of M3)'
                    lockout_items.append({"rule": "SD12_20_AREA1", "severity": "danger", "title": title, "detail": msg})
                    if is_open:
                        board_warns[mid].append({"code": "bostco_lockout", "severity": "danger", "title": title, "detail": msg})

            # 2d. Planned strip waits for a stripper behind another of our movements
            if ex.get("strip_wait_hours", 0.0) >= 0.5 and not ex["strip_is_actual"]:
                name = "stripper C (LSFO lines)" if ex.get("stripper") == "C" else "a common stripper (A/B)"
                advisory_items.append({
                    "rule": "STRIP_QUEUE",
                    "title": f"Line strip waits {ex['strip_wait_hours']:g}h for {name}",
                    "detail": (
                        f"Lines are stripped in the order movements finish; {ex.get('strip_behind') or 'another movement'} "
                        f"is ahead on {name}. Other customers' strips are not visible here and add to this."
                    ),
                })

            # 2e. Shipping from a tank whose pair partner belongs to another customer
            for t in sorted(my_out):
                partner = topo.pair_partner(t)
                if partner and partner not in ds.tank_by_id and cor and cor.get("stripper"):
                    rates = topo.deck_tank_rates(t)
                    advisory_items.append({
                        "rule": "PAIR_THIRD_PARTY",
                        "title": f"{t} shares pumps with {partner} (another customer)",
                        "detail": (
                            f"The pair has two cargo pumps and one strip pump. Planning assumes one cargo pump "
                            f"({rates['out_one_pump']:,.0f} bbl/hr); both give {rates['out_two_pumps']:,.0f} only when {partner} is idle."
                        ),
                    })

            # 2f. Rail: reach, spot count, Mon-Fri hours & 3-day free UP storage (TSA Sch. A-1 §1.3 & Am. 9 §1.5)
            if (m.get("movement_type") or "").upper() == "RAIL":
                area1 = sorted(t for t in my_tanks if topo.area_of(t) == 1)
                if area1:
                    msg = (
                        f"The rail lines run from the rack at M8 east to M5 and cannot reach Area 1, where tank "
                        f"{', '.join(area1)} sits. Unload into 30-1, 30-2, 100-14 or 100-16 and transfer on from there."
                    )
                    title = f"Rail cannot reach tank {', '.join(area1)} (Area 1)"
                    lockout_items.append({"rule": "RAIL_AREA1", "severity": "danger", "title": title, "detail": msg})
                    if is_open:
                        board_warns[mid].append({"code": "bostco_lockout", "severity": "danger", "title": title, "detail": msg})
                cars = int(ex.get("rail_cars_est") or 0)
                if cars > topo.RAIL_SPOTS:
                    spots = -(-cars // topo.RAIL_SPOTS)
                    msg = (
                        f"About {cars} cars against {topo.RAIL_SPOTS} working spots: {spots} spots, and UP spots once a day "
                        f"Mon-Fri, so allow {spots} working days."
                        + (f" BOSTCO takes at most {topo.RAIL_MAX_CARS} cars delivered at once." if cars > topo.RAIL_MAX_CARS else "")
                    )
                    if cars > topo.RAIL_MAX_CARS:
                        title = f"{cars} railcars exceed the {topo.RAIL_MAX_CARS}-car delivery limit"
                        lockout_items.append({"rule": "RAIL_SPOTS", "severity": "warning", "title": title, "detail": msg})
                    else:
                        advisory_items.append({"rule": "RAIL_SPOTS", "title": f"{cars} railcars need {spots} spots", "detail": msg})
                if ex["_pump_start_dt"].weekday() >= 5:
                    msg = "BOSTCO rail rack operates Mon-Fri non-holidays only (TSA Sch. A-1 §1.3) — weekend start will slip to Monday."
                    lockout_items.append({
                        "rule": "RAIL_WEEKEND_BLACKOUT",
                        "severity": "warning",
                        "title": "Weekend rail blackout (TSA Sch. A-1 §1.3)",
                        "detail": msg,
                    })
                if (ex.get("rail_storage_usd") or 0.0) > 0:
                    msg = (
                        f"Rail dwell {ex['rail_dwell_days']:g}d exceeds 3-day free window across ~{ex['rail_cars_est']} cars: "
                        f"~${ex['rail_storage_usd']:,.0f} exposure at $100/car/day (Amendment No. 9 §1.5)."
                    )
                    tsa_items.append({
                        "rule": "TSA_RAIL_STORAGE",
                        "severity": "warning",
                        "clause": "Amendment No. 9 §1.5",
                        "title": f"Rail storage exposure ~${ex['rail_storage_usd']:,.0f}",
                        "detail": msg,
                    })
                    if is_open:
                        board_warns[mid].append({
                            "code": "bostco_tsa",
                            "severity": "warning",
                            "title": f"Rail storage exposure ~${ex['rail_storage_usd']:,.0f}",
                            "detail": msg,
                        })

            # 2g. Ship too long, too wide or too short for the dock it is planned on, plus pre-arrival gates
            rail_busy_tanks: list[tuple[str, str]] = []
            if (m.get("movement_type") or "").upper() == "RAIL" and my_in:
                for oid in bostco_active_ids:
                    if oid == mid:
                        continue
                    oex = exec_by_id[oid]
                    o_tanks = {l["tank_id"] for l in ds.legs.get(oid, []) if l.get("tank_id")}
                    shared_t = sorted(my_in & o_tanks)
                    if shared_t and _overlaps(ex["_start_dt"], ex["_strip_end_dt"], oex["_start_dt"], oex.get("_tank_ready_dt") or oex["_strip_end_dt"]) >= 1.0:
                        rail_busy_tanks.append((shared_t[0], ds.movements[oid]["move_code"]))
            gate_items, fit_problem = pre_arrival_gates(
                ds, m, ex, h2s, today=today, headroom_issues=headroom_issues, rail_busy_tanks=rail_busy_tanks,
            )
            if fit_problem:
                lockout_items.append({"rule": "VESSEL_FIT", "severity": "danger", "title": fit_problem[0], "detail": fit_problem[1]})
                if is_open:
                    board_warns[mid].append({"code": "bostco_lockout", "severity": "danger", "title": fit_problem[0], "detail": fit_problem[1]})

        # 3. BOSTCO Contract 24-0019 TSA H2S & Prompt-Notice Guardrails
        if is_bostco:
            vap = h2s["h2s_vapor_ppm"]
            if vap is not None:
                src = h2s["h2s_vapor_source"] or "COA"
                if vap > 100.0:
                    msg = (
                        f"Vapor H2S {vap:g} ppm ({src}) exceeds BOSTCO 100 ppm ASTM D-5705 ceiling "
                        f"(Contract 24-0019 Sch. A-1 §1.1(b) / Sec. 2.1 refusal risk)."
                    )
                    tsa_items.append({
                        "rule": "TSA_H2S_MAX",
                        "severity": "danger",
                        "clause": "Sch. A-1 §1.1(b) / Sec. 2.1",
                        "title": f"Vapor H2S {vap:g} ppm > 100 ppm ceiling",
                        "detail": msg,
                    })
                    if is_open:
                        board_warns[mid].append({
                            "code": "bostco_tsa",
                            "severity": "danger",
                            "title": f"Vapor H2S {vap:g} ppm > 100 ppm ceiling",
                            "detail": msg,
                        })
                elif vap > 10.0:
                    msg = (
                        f"Vapor H2S {vap:g} ppm ({src}) > 10.0 ppm TSA threshold: additive scavenger treatment required "
                        f"(Sch. A-1 §1.1(b)) — pre-book treatment at nomination so berth is not held."
                    )
                    tsa_items.append({
                        "rule": "TSA_H2S_TREATMENT",
                        "severity": "warning",
                        "clause": "Sch. A-1 §1.1(b)",
                        "title": f"Vapor H2S {vap:g} ppm -> Pre-book scavenger (>10 ppm)",
                        "detail": msg,
                    })
                    if is_open:
                        board_warns[mid].append({
                            "code": "bostco_tsa",
                            "severity": "warning",
                            "title": f"Vapor H2S {vap:g} ppm -> Pre-book scavenger",
                            "detail": msg,
                        })
                else:
                    tsa_items.append({
                        "rule": "TSA_H2S_COMPLIANT",
                        "severity": "ok",
                        "clause": "Sch. A-1 §1.1(b) + Sec. 2.8",
                        "title": f"Reported vapor H2S {vap:g} ppm <= 10.0 ppm ({src})",
                        "detail": (
                            f"The reading from {src} is below or at the TSA treatment threshold. "
                            "It does not establish that each discharging parcel has a documented vapour result."
                        ),
                    })

            # TSA Section 1.3 Prompt Notice of Safety / Operational Delays
            nlag = ex.get("notice_lag_hours")
            if nlag is not None and nlag >= 36.0:
                msg = (
                    f"BOSTCO took {nlag:g}h ({nlag / 24.0:.1f}d) after nomination to clear/respond — "
                    f"document against TSA Sec. 1.3 ('prompt Notice of any delays and closures')."
                )
                tsa_items.append({
                    "rule": "TSA_PROMPT_NOTICE_LAG",
                    "severity": "warning",
                    "clause": "TSA Sec. 1.3 + Sec. 26",
                    "title": f"Terminal response lag {nlag:g}h ({nlag / 24.0:.1f}d)",
                    "detail": msg,
                })
            elif (
                is_open
                and m.get("nominated_at")
                and not m.get("terminal_cleared_at")
                and m.get("stage") in ("Booked", "Nominated")
                and move_day <= today + timedelta(days=5)
            ):
                dt_nom = parse_dt(m.get("nominated_at"))
                if dt_nom:
                    pending_h = round((datetime.combine(today, time(12, 0)) - dt_nom).total_seconds() / 3600.0, 1)
                    if pending_h >= 48.0:
                        msg = (
                            f"Nominated {pending_h:g}h ago with no terminal clearance logged and arrival within 5d — "
                            f"confirm BOSTCO berth & testing clearance now (TSA Sec. 1.3)."
                        )
                        tsa_items.append({
                            "rule": "TSA_UNANSWERED_NOMINATION",
                            "severity": "warning",
                            "clause": "TSA Sec. 1.3",
                            "title": f"Unanswered nomination ({pending_h:g}h)",
                            "detail": msg,
                        })
                        board_warns[mid].append({
                            "code": "bostco_tsa",
                            "severity": "warning",
                            "title": f"Unanswered nomination ({pending_h:g}h)",
                            "detail": msg,
                        })

        # A board flag is a promoted terminal rule, not a second issue. Keep its identity
        # when quantities, elapsed time or the operator-facing wording change.
        promoted_rules = {item["detail"]: item["rule"] for item in (*lockout_items, *tsa_items)}
        for warning in board_warns.get(mid, ()):
            warning["rule"] = promoted_rules.get(warning["detail"])
        overall = "ok"
        for item in (*lockout_items, *tsa_items):
            if item["severity"] == "danger":
                overall = "danger"
                break
            if item["severity"] == "warning":
                overall = "warning"

        checks_by_id[mid] = {
            "status": overall,
            "is_bostco": is_bostco,
            "execution": {k: v for k, v in ex.items() if not k.startswith("_")},
            "h2s": h2s,
            "lockouts": lockout_items,
            "advisories": advisory_items,
            "gates": gate_items,
            "tsa": tsa_items,
        }

    return dict(board_warns), checks_by_id


# --------------------------------------------------------------------------- Pre-arrival gates & strip history

def pre_arrival_gates(
    ds,
    movement: dict[str, Any],
    ex: dict[str, Any],
    h2s: dict[str, Any],
    *,
    today: date | None = None,
    headroom_issues: list[tuple[str, str, float]] | None = None,
    rail_busy_tanks: list[tuple[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], tuple[str, str] | None]:
    """What BOSTCO needs before it will call a barge in, berth a ship or unload railcars (BOSTCO 101 + ops records).

    Returns (gates, fit_problem). Each gate is {key, label, status, detail} with status ok / todo / warn / danger.
    `fit_problem` is (title, detail) when a ship's entered dimensions do not fit the dock it is planned on.
    """
    mtype = (movement.get("movement_type") or "").upper()
    if (movement.get("location") or "").upper() != "BOSTCO" or mtype not in ("BARGE", "VESSEL", "RAIL"):
        return [], None
    if not ex.get("corridor_id") or ex.get("corridor_id") == "NO_LINE":
        return [], None
    if movement.get("completed_at") or movement.get("stage") not in PRE_GAUGE_STAGES:
        return [], None   # already pumped: nothing left to clear before arrival

    gates: list[dict[str, Any]] = []
    entry = _dock_log_entry(ds, movement["id"]) or {}

    # Orders go in through T4 and are worked first come, first served.
    order_ref = movement.get("bostco_order_nbr") or (entry.get("tender_nbr") if str(entry.get("tender_nbr") or "").upper() != "NOR" else None)
    t4_ref = movement.get("t4_number")
    if order_ref or t4_ref:
        ref = f"BOSTCO order {order_ref}" if order_ref else f"T4 {t4_ref}"
        gates.append({"key": "order", "label": "Order", "status": "ok", "detail": f"{ref} on file."})
    else:
        gates.append({
            "key": "order", "label": "Order", "status": "todo",
            "detail": "No T4 or BOSTCO order number on this movement yet. Vessel vetting does not substitute for a customer T4 nomination.",
        })

    # Inbound marine and rail need a COA with vapour-phase H2S (ASTM D5705).
    if ex.get("direction") == "discharge":
        evidence = quality_evidence.parcel_evidence(ds, movement)
        severity = max((e["status"] for e in evidence), key=("ok", "todo", "warn", "danger").index)
        noun = "Rail cut" if mtype == "RAIL" else "Cargo"
        detail = ("Check the named rail cut and its D5705 vapour result." if mtype == "RAIL" else
                  "Verify compartment-level D5705 coverage on each original cargo COA; a composite alone does not establish coverage.")
        if severity == "danger":
            detail += " Above 100 ppmv: BOSTCO will not move this product."
        elif severity == "warn":
            detail += " Above 10 ppmv: check treatment and written EHS approval."
        gates.append({"key": "h2s", "label": f"{noun} COA H₂S", "status": severity,
                      "detail": detail, "evidence": evidence})

    # Receiving-tank headroom check (WEB 280/281 topped off 200-3 & 100-16 -> 11h 40m suspension)
    if headroom_issues:
        worst_sev = "danger" if any(s == "danger" for _, s, _ in headroom_issues) else "warn"
        t_list = ", ".join(f"{tid} (+{over:,.0f} bbl)" for tid, _, over in headroom_issues)
        gates.append({
            "key": "headroom",
            "label": "Tank headroom",
            "status": worst_sev,
            "detail": (
                f"Projected fill exceeds safe working space on {t_list}. "
                f"Available space in another tank does not authorize switching without a revised T4 nomination."
            ),
        })

    fit_problem: tuple[str, str] | None = None
    if mtype == "BARGE":
        fleeted = entry.get("fleeted_at") or movement.get("tendered_at")
        if fleeted:
            gates.append({
                "key": "fleet", "label": "Fleeted", "status": "ok",
                "detail": f"Fleeted {str(fleeted).replace('T', ' ')}. Barges are called to the dock in fleet order.",
            })
        else:
            gates.append({
                "key": "fleet", "label": "Fleet", "status": "todo",
                "detail": "Not fleeted yet. A barge is called in fleet order once it has valid orders and every required COA.",
            })
    elif mtype == "VESSEL":
        dock_id = ex.get("dock_id")
        docks = [topo.DOCKS[dock_id]] if dock_id in ("SD1", "SD2") else [topo.DOCKS["SD1"], topo.DOCKS["SD2"]]
        loa = movement.get("vessel_loa_ft")
        beam = movement.get("vessel_beam_ft")
        limits_txt = " / ".join(f"{d['short']} {d['max_loa_ft']:g}' x {d['max_beam_ft']:g}'" for d in docks)
        cofr_note = " Confirm valid U.S. COFR and written hose/reducer pre-approval if manifold height is below 22' (or 8\" hose reducer needed)."
        if not loa or not beam:
            gates.append({
                "key": "fit", "label": "Ship fit", "status": "todo",
                "detail": f"Enter length and beam to check against the current dock limits ({limits_txt}, minimum length 460').{cofr_note}",
            })
        else:
            loa, beam = float(loa), float(beam)
            fits = [d for d in docks if d["min_loa_ft"] <= loa <= d["max_loa_ft"] and beam <= d["max_beam_ft"]]
            if fits:
                gates.append({
                    "key": "fit", "label": "Ship fit", "status": "ok",
                    "detail": f"{loa:g}' x {beam:g}' fits {' and '.join(d['name'] for d in fits)} ({limits_txt}).{cofr_note}",
                })
            else:
                where = docks[0]["name"] if len(docks) == 1 else "either ship dock"
                other = [d for d in (topo.DOCKS["SD1"], topo.DOCKS["SD2"])
                         if d not in docks and d["min_loa_ft"] <= loa <= d["max_loa_ft"] and beam <= d["max_beam_ft"]]
                detail = (
                    f"{loa:g}' x {beam:g}' is outside the current limits for {where} ({limits_txt}, minimum length 460')."
                    + (f" It does fit {other[0]['name']}." if other else "")
                )
                gates.append({"key": "fit", "label": "Ship fit", "status": "danger", "detail": detail})
                fit_problem = (f"Ship does not fit {where}", detail)
    elif mtype == "RAIL":
        cars = int(ex.get("rail_cars_est") or 0)
        spots = -(-cars // topo.RAIL_SPOTS) if cars else 1
        gates.append({
            "key": "spots",
            "label": f"~{cars} cars, {spots} day{'s' if spots != 1 else ''} at the rack",
            "status": "ok" if cars <= topo.RAIL_MAX_CARS else "warn",
            "detail": (
                f"About {cars} cars against {topo.RAIL_SPOTS} working spots. Union Pacific spots cars once a day, Mon-Fri "
                f"around 5 pm, so this takes {spots} spotting{'s' if spots != 1 else ''}. Unload only; cars present on site "
                f"still require a matching T4 order, open tank headroom, and an available rail line."
            ),
        })
        if rail_busy_tanks:
            busy_txt = ", ".join(f"{t} ({mc})" for t, mc in rail_busy_tanks[:3])
            gates.append({
                "key": "rail_tank",
                "label": "Tank active",
                "status": "warn",
                "detail": f"Receiving tank is active or settling on {busy_txt}. Cars on site cannot unload until the tank and rail line are free.",
            })

    # 24-hour pre-arrival paperwork cutoff (BOSTCO bypass risk when docs are missing <24h before expected berthing)
    if mtype in ("BARGE", "VESSEL") and today and not movement.get("berthed_at"):
        missing_docs = [g["label"] for g in gates if g["key"] in ("order", "h2s", "fit") and g["status"] == "todo"]
        start_dt = ex.get("_start_dt")
        if missing_docs and start_dt:
            hours_away = (start_dt - datetime.combine(today, time(8, 0))).total_seconds() / 3600.0
            if -12.0 <= hours_away <= 24.0:
                gates.append({
                    "key": "cutoff_24h",
                    "label": "24h docs cutoff",
                    "status": "warn",
                    "detail": (
                        f"Missing {', '.join(missing_docs)} within 24 h of expected berthing. "
                        f"BOSTCO can bypass a vessel if pre-arrival paperwork (T4 nomination, COFR, COA H2S, vetting) is incomplete."
                    ),
                })
    return gates, fit_problem


def strip_observations(ds) -> dict[str, dict[str, Any]]:
    """How long line strips have actually taken, per line, from movements with both a pump-finish and a line-cleared time.

    Shown next to the deck's nominal figure, because the queue behind other customers is only visible in hindsight.
    """
    samples: dict[str, list[float]] = defaultdict(list)
    for mid, m in ds.movements.items():
        if (m.get("location") or "").upper() != "BOSTCO":
            continue
        done, cleared = parse_dt(m.get("completed_at")), parse_dt(m.get("line_cleared_at"))
        if not done or not cleared or cleared < done:
            continue
        cid, _ = infer_corridor(m, ds.legs.get(mid, []), ds.deals.get(mid, []), ds.tank_by_id)
        if cid and cid != "NO_LINE":
            samples[cid].append((cleared - done).total_seconds() / 3600.0)
    out: dict[str, dict[str, Any]] = {}
    for cid, vals in samples.items():
        vals.sort()
        mid_i = len(vals) // 2
        median = vals[mid_i] if len(vals) % 2 else (vals[mid_i - 1] + vals[mid_i]) / 2.0
        out[cid] = {"n": len(vals), "median_hours": round(median, 1), "max_hours": round(vals[-1], 1)}
    return out


# --------------------------------------------------------------------------- Kinder Morgan Line Segment CSV Reconciler

def is_line_segment_csv(filename: str | None, text: str) -> bool:
    """Detect whether a dropped CSV is a Kinder Morgan BOSTCO Line Segment activity export."""
    head = (text or "").lstrip("\ufeff")[:600]
    first_line = head.splitlines()[0] if head else ""
    cols = {c.strip().strip('"').lower() for c in first_line.split(",")}
    return "line segment" in cols and ("order_nbr" in cols or "term_nbr" in cols)


def classify_order_corridor(segments: list[str], volumes: list[float | None] | None = None) -> str:
    """Which line a portal order ran on. Several pipes share segment names ("MANIFOLD 10 TO BRIDGE 6" is on both the
    12" LSFO line and the rail line), so the line-fill volumes are needed to tell them apart."""
    return topo.classify_segments(segments, volumes)


def _csv_float(value: Any) -> float | None:
    try:
        return float(str(value or "").replace(",", "").strip())
    except ValueError:
        return None


def _corridor_matches_mtype(
    corridor_id: str,
    movement_type: str,
    *,
    dock_id: str | None = None,
    is_jumpered: bool = False,
    is_dock_line_transfer: bool = False,
) -> bool:
    mtype = (movement_type or "").upper()
    if is_dock_line_transfer:
        return mtype in ("TANK TRANSFER", "INTERNAL", "BOOK", "PIPELINE")
    if dock_id:
        d = dock_id.upper()
        if d.startswith("SD"):
            return mtype == "VESSEL"
        if d.startswith("BD"):
            return mtype == "BARGE"
        if d == "RAIL":
            return mtype == "RAIL"
    if corridor_id.startswith("BD"):
        return mtype == "BARGE"
    if corridor_id.startswith("SD"):
        return mtype == "VESSEL"
    if corridor_id == "RAIL_RC":
        return mtype == "RAIL"
    if corridor_id == "SPINE_XFER":
        return mtype in ("TANK TRANSFER", "INTERNAL", "BOOK", "PIPELINE")
    if corridor_id == "NO_LINE":
        return mtype in ("TRUCK", "INTERNAL", "TANK TRANSFER", "BARGE", "VESSEL", "RAIL")
    return True


def suggest_order_matches(order_row: dict[str, Any], ds, limit: int = 3) -> list[dict[str, Any]]:
    """Rank candidate Scylla BOSTCO movements for a portal ORDER_NBR closeout."""
    close_dt = parse_dt(order_row["closeout_iso"])
    close_day = close_dt.date() if close_dt else None
    corridor_id = order_row["corridor_id"]
    dock_id = order_row.get("dock_id")
    is_jumpered = bool(order_row.get("is_jumpered"))
    is_dock_line_transfer = bool(order_row.get("is_dock_line_transfer"))
    containers = {c.strip() for c in (order_row.get("containers") or "").split(",") if c.strip()}
    order_nbr = int(order_row["order_nbr"])

    scored: list[tuple[float, dict[str, Any]]] = []
    for mid, m in ds.movements.items():
        if (m.get("location") or "").upper() != "BOSTCO":
            continue
        if m.get("bostco_order_nbr") == order_nbr:
            scored.append((1000.0, {
                "movement_id": mid,
                "move_code": m["move_code"],
                "move_date": m["move_date"],
                "label": f"{m['move_code']} · {m.get('transport') or m.get('description') or m['movement_type']}",
                "confidence": "exact",
                "reason": f"Matched on Order #{order_nbr}",
            }))
            continue

        if close_day is None:
            continue
        m_day = date.fromisoformat(m["move_date"])
        # Portal closeouts usually post on move_date through +5 days (e.g., 53h strip after pumping)
        ref_dt = parse_dt(m.get("line_cleared_at")) or parse_dt(m.get("completed_at"))
        day_delta = (close_day - (ref_dt.date() if ref_dt else m_day)).days
        if day_delta < -2 or day_delta > 6:
            continue
        if not _corridor_matches_mtype(
            corridor_id,
            m.get("movement_type") or "",
            dock_id=dock_id,
            is_jumpered=is_jumpered,
            is_dock_line_transfer=is_dock_line_transfer,
        ):
            continue

        score = 50.0 - abs(day_delta) * 7.5
        reasons = [f"closeout {day_delta:+d}d vs move"]
        if ref_dt:
            hr_diff = abs((close_dt - ref_dt).total_seconds() / 3600.0)
            if hr_diff <= 12:
                score += 25.0
                reasons.append(f"within {hr_diff:.1f}h of completion")

        move_tanks = {leg["tank_id"] for leg in ds.legs.get(mid, []) if leg.get("tank_id")}
        if containers and (containers & move_tanks):
            score += 30.0
            reasons.append(f"Tank {', '.join(sorted(containers & move_tanks))}")
        elif move_tanks:
            # Check if corridor fits tank's typical allowed corridors
            allowed = set()
            for tid in move_tanks:
                t = ds.tank_by_id.get(tid) or {}
                raw_ac = t.get("allowed_corridors")
                if raw_ac:
                    try:
                        allowed.update(json.loads(raw_ac) if isinstance(raw_ac, str) else raw_ac)
                    except (ValueError, TypeError):
                        pass
            if corridor_id in allowed:
                score += 10.0

        ex_cid, _ = infer_corridor(m, ds.legs.get(mid, []), ds.deals.get(mid, []), ds.tank_by_id)
        if ex_cid == corridor_id:
            score += 12.0
            reasons.append(f"corridor {corridor_id}")
        elif is_jumpered and dock_id and topo.line_serves_dock(ex_cid, dock_id):
            score += 12.0
            reasons.append(f"jumpered {corridor_id} -> {dock_id}")
        elif is_dock_line_transfer and ex_cid == "SPINE_XFER":
            score += 10.0
            reasons.append(f"dock-line transfer via {corridor_id}")
        elif dock_id and dock_id.startswith("BD") and ex_cid and ex_cid.startswith("BD"):
            if (dock_id == "BD2/3" and ex_cid.startswith(("BD2", "BD3"))) or topo.line_serves_dock(ex_cid, dock_id):
                score += 10.0
                reasons.append(f"dock {dock_id}")

        if score >= 25.0:
            scored.append((score, {
                "movement_id": mid,
                "move_code": m["move_code"],
                "move_date": m["move_date"],
                "label": f"{m['move_code']} ({m['move_date']}) · {m.get('transport') or m.get('description') or m['movement_type']}",
                "confidence": "high" if score >= 62.0 else "medium",
                "score": round(score, 1),
                "reason": ", ".join(reasons),
            }))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:limit]]


def import_line_segment_csv(
    conn,
    csv_text: str,
    source_file: str,
    ds,
    imported_by: str | None = None,
    auto_link: bool = True,
) -> dict[str, Any]:
    """Idempotently import a Kinder Morgan BOSTCO Line Segment CSV and optionally auto-link unambiguous orders."""
    clean_text = (csv_text or "").lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(clean_text))

    grouped: dict[int, list[dict[str, str]]] = defaultdict(list)
    all_rows: list[dict[str, str]] = []
    for raw in reader:
        if not raw or not (raw.get("Date") or "").strip():
            continue
        try:
            onbr = int(str(raw.get("ORDER_NBR") or "0").strip() or "0")
        except ValueError:
            continue
        if onbr <= 0:
            continue
        grouped[onbr].append(raw)
        all_rows.append(raw)

    order_corridor: dict[int, str] = {
        onbr: classify_order_corridor(
            [r.get("Line Segment") or "" for r in rows],
            [_csv_float(r.get("Volume")) for r in rows],
        )
        for onbr, rows in grouped.items()
    }

    inserted = 0
    updated = 0
    skipped = 0
    isos: list[str] = []

    for r in all_rows:
        onbr = int(str(r.get("ORDER_NBR") or "0").strip())
        dt_raw = (r.get("Date") or "").strip()
        dt_parsed = parse_dt(dt_raw)
        iso = dt_parsed.strftime("%Y-%m-%dT%H:%M") if dt_parsed else dt_raw
        isos.append(iso)
        try:
            vol = float(str(r.get("Volume") or "0").replace(",", "").strip() or 0.0)
        except ValueError:
            vol = 0.0
        dtl = int(str(r.get("ORDER_DTL_NBR") or "1").strip() or "1")
        seq = int(str(r.get("ORDER_SEQUENCE_NBR") or "10").strip() or "10")
        seg = (r.get("Line Segment") or "").strip()
        term_nbr = (r.get("TERM_NBR") or "024").strip()
        key = (term_nbr, onbr, dtl, seq, seg)
        values = (dt_raw, iso, vol,
                (r.get("UOM") or "BBL").strip(),
                (r.get("Container") or "").strip(),
                (r.get("Product") or "FUEL OIL").strip(),
                (r.get("ALT Product") or r.get("Alternative Product") or "").strip(),
                (r.get("Before Status") or "").strip(),
                (r.get("After Status") or "").strip(),
                (r.get("Order #") or r.get("Order") or f"{onbr}-{seq}").strip(),
                (r.get("Tracked?") or "Y").strip(),
                (r.get("Gauge Link") or "").strip())
        columns = ("event_ts", "event_iso", "volume_bbl", "uom", "container", "product", "alt_product",
                   "before_status", "after_status", "order_full", "tracked", "gauge_link")
        existing = conn.execute(
            "SELECT * FROM bostco_line_events WHERE term_nbr=? AND order_nbr=? AND order_dtl_nbr=? "
            "AND order_sequence_nbr=? AND line_segment=?", key).fetchone()
        if not existing:
            conn.execute(f"INSERT INTO bostco_line_events(term_nbr,order_nbr,order_dtl_nbr,order_sequence_nbr,"
                         f"line_segment,{','.join(columns)},corridor_id,source_file) "
                         f"VALUES({','.join('?' for _ in range(len(columns)+7))})",
                         (*key, *values, order_corridor[onbr], source_file))
            inserted += 1
        elif tuple(existing[c] for c in columns) != values:
            conn.execute(f"UPDATE bostco_line_events SET {','.join(c+'=?' for c in columns)},source_file=? WHERE id=?",
                         (*values, source_file, existing["id"]))
            updated += 1
        else:
            skipped += 1

    # Auto-link high-confidence unambiguous orders that are still unlinked
    auto_linked = 0
    out = ir.result()
    if grouped:
        orders = portal_orders_rollup(conn, ds)
        used_mids = {o["movement_id"] for o in orders if o.get("movement_id")}
        held = {r[0] for r in conn.execute("SELECT order_nbr FROM bostco_unlinked_orders")}
        def candidate(o):
            c = o["candidates"]
            if o["order_nbr"] in held or not c or o.get("multiple_links"):
                return None
            if c[0]["confidence"] == "exact":
                return c[0] if len(c) == 1 or c[1]["confidence"] != "exact" else None
            if auto_link and c[0]["confidence"] == "high" and (len(c) == 1 or
                    (c[1]["confidence"] != "high" and c[0]["score"] - c[1]["score"] > 8)):
                return c[0]
            return None
        proposed = {o["order_nbr"]: candidate(o) for o in orders if o["order_nbr"] in grouped and not o["movement_id"]}
        for o in orders:
            n = o["order_nbr"]
            if n not in grouped:
                continue
            mid = o["movement_id"]
            if not mid:
                c = proposed.get(n)
                if c and c["movement_id"] not in used_mids and not any(
                    other_n != n and other and other["movement_id"] == c["movement_id"] and
                    (c["confidence"] != "exact" or other["confidence"] == "exact") for other_n, other in proposed.items()
                ) and ds.movements[c["movement_id"]].get("bostco_order_nbr") in (None, n):
                    mid = c["movement_id"]
                    used_mids.add(mid)
                    auto_linked += 1
            if mid:
                res = link_portal_order(conn, n, mid, manual=False)
                out = ir.merge(out, res["integration"])
            else:
                out["review"].append({**ir.source("line", n, f"Order {n}"), "candidates": o["candidates"]})

    conn.execute(
        """INSERT INTO bostco_import_batches
           (filename, rows_processed, rows_inserted, rows_skipped, date_min, date_max, imported_by)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            source_file,
            len(all_rows),
            inserted,
            skipped,
            min(isos) if isos else "",
            max(isos) if isos else "",
            imported_by,
        ),
    )

    return {
        "integration": out, "rows_updated": updated,
        "filename": source_file,
        "rows_processed": len(all_rows),
        "rows_inserted": inserted,
        "rows_skipped": skipped,
        "orders_in_file": len(grouped),
        "auto_linked_orders": auto_linked,
        "date_min": min(isos) if isos else "",
        "date_max": max(isos) if isos else "",
    }


def order_observations(conn, n):
    events = conn.execute("SELECT * FROM bostco_line_events WHERE order_nbr=? ORDER BY id", (n,)).fetchall()
    if not events:
        raise ValueError(f"Order {n} not found")
    routing = topo.classify_order_routing([e["line_segment"] for e in events], [e["volume_bbl"] for e in events])
    cid = routing["corridor_id"]
    indirect = routing["is_jumpered"] or routing["is_dock_line_transfer"] or (
        cid == "SD12_SEG" and (routing.get("dock_id") or "").startswith("BD"))
    physical = [e for e in events if e["line_segment"].strip().upper() not in ("", "NO LINE")]
    times = [parse_dt(e["event_iso"]) if re.search(r"\d{1,2}:\d{2}", e["event_ts"]) else None for e in physical]
    return events, {"bostco_order_nbr": n, "corridor_id": cid if not indirect and cid in CORRIDOR_BY_ID else None,
                    "line_cleared_at": max(times).strftime("%Y-%m-%dT%H:%M") if times and all(times)
                    and all(e["after_status"].strip().upper() == "EMPTY" for e in physical) else None}


def link_portal_order(conn, order_nbr, movement_id, fill_milestones=True, *, manual=True):
    events, values = order_observations(conn, order_nbr)
    if manual:
        if movement_id is None:
            conn.execute("INSERT OR IGNORE INTO bostco_unlinked_orders VALUES(?)", (order_nbr,))
        else:
            conn.execute("DELETE FROM bostco_unlinked_orders WHERE order_nbr=?", (order_nbr,))
    conn.execute("UPDATE bostco_line_events SET movement_id=? WHERE order_nbr=? AND movement_id IS NOT ?",
                 (movement_id, order_nbr, movement_id))
    out = ir.result()
    if movement_id is not None:
        m = dict(conn.execute("SELECT * FROM movements WHERE id=?", (movement_id,)).fetchone())
        ref = ir.source("line", order_nbr, f"Order {order_nbr}", m)
        ir.linked(conn, out, ref, all(e["movement_id"] != movement_id for e in events))
        if not fill_milestones:
            values.pop("line_cleared_at")
        out["changed"], out["review"] = ir.reconcile(conn, ref, m, values)
    return {"order_nbr": order_nbr, "movement_id": movement_id, "integration": out}


def portal_orders_rollup(conn, ds) -> list[dict[str, Any]]:
    """Roll up deduplicated Kinder Morgan portal segment rows into order-level timeline events."""
    rows = [
        dict(r)
        for r in conn.execute(
            """SELECT
                   order_nbr,
                   MIN(order_full) AS order_full,
                   MAX(event_iso) AS closeout_iso,
                   MAX(event_iso) AS closeout_display,
                   corridor_id,
                   COUNT(*) AS segment_count,
                   ROUND(SUM(volume_bbl), 1) AS total_linefill_bbl,
                   GROUP_CONCAT(line_segment, ' -> ') AS route_chain,
                   GROUP_CONCAT(DISTINCT CASE WHEN container != '' THEN container END) AS containers,
                   COALESCE(MIN(CASE WHEN UPPER(TRIM(line_segment)) != 'NO LINE' THEN before_status END), MIN(before_status))
                     || ' -> ' ||
                   COALESCE(MAX(CASE WHEN UPPER(TRIM(line_segment)) != 'NO LINE' THEN after_status END), MAX(after_status)) AS status_transition,
                   MAX(tracked) AS tracked,
                   COUNT(DISTINCT movement_id)>1 AS multiple_links,
                   CASE WHEN COUNT(DISTINCT movement_id)=1 THEN MAX(movement_id) END AS movement_id
               FROM bostco_line_events
               GROUP BY order_nbr
               ORDER BY closeout_iso ASC, order_nbr ASC"""
        ).fetchall()
    ]

    seg_rows_by_order: dict[int, tuple[list[str], list[float | None]]] = {}
    for ev in conn.execute(
        "SELECT order_nbr, line_segment, volume_bbl FROM bostco_line_events ORDER BY order_nbr, id"
    ).fetchall():
        onbr = int(ev["order_nbr"])
        segs, vols = seg_rows_by_order.setdefault(onbr, ([], []))
        segs.append(ev["line_segment"] or "")
        vols.append(float(ev["volume_bbl"]) if ev["volume_bbl"] is not None else None)

    prev_dt: datetime | None = None
    max_order_seen = 0
    for r in rows:
        dt = parse_dt(r["closeout_iso"])
        gap_h = hours_between(prev_dt, dt) if (prev_dt and dt) else 0.0
        r["gap_from_prev_hours"] = max(0.0, gap_h or 0.0)
        r["is_idle_gap"] = r["gap_from_prev_hours"] >= 48.0
        prev_dt = dt

        onbr = int(r["order_nbr"])
        r["out_of_sequence"] = max_order_seen > 0 and onbr < max_order_seen
        r["jumped_by_orders"] = (max_order_seen - onbr) if r["out_of_sequence"] else 0
        if onbr > max_order_seen:
            max_order_seen = onbr

        segs, vols = seg_rows_by_order.get(onbr, ([], []))
        routing = topo.classify_order_routing(segs, vols) if segs else {
            "corridor_id": r["corridor_id"],
            "dock_id": None,
            "has_cg_valve": False,
            "is_jumpered": False,
            "is_dock_line_transfer": False,
            "note": "",
        }
        if segs and routing["corridor_id"]:
            r["corridor_id"] = routing["corridor_id"]
        r["dock_id"] = routing["dock_id"]
        r["has_cg_valve"] = routing["has_cg_valve"]
        r["is_jumpered"] = routing["is_jumpered"]
        r["is_dock_line_transfer"] = routing["is_dock_line_transfer"]
        r["routing_note"] = routing["note"]

        cor = CORRIDOR_BY_ID.get(r["corridor_id"])
        r["corridor_name"] = cor["short_name"] if cor else r["corridor_id"]

        mid = r.get("movement_id")
        m = ds.movements.get(mid) if mid else None
        if m:
            r["move_code"] = m["move_code"]
            r["move_label"] = f"{m['move_code']} · {m.get('transport') or m.get('description') or m['movement_type']}"
            r["candidates"] = []
        else:
            r["movement_id"] = None
            r["move_code"] = None
            r["move_label"] = None
            r["candidates"] = suggest_order_matches(r, ds, limit=3)

    return rows


def congestion_thermometer(orders: list[dict[str, Any]]) -> dict[str, Any]:
    """Estimate BOSTCO terminal-wide background order velocity (dORDER_NBR / ddays) across ~6d monotonic windows."""
    if len(orders) < 2:
        return {"overall_orders_per_day": 0.0, "total_terminal_orders_span": 0, "windows": []}

    pts = []
    for o in orders:
        dt = parse_dt(o["closeout_iso"])
        if dt:
            pts.append((dt, int(o["order_nbr"])))
    pts.sort(key=lambda x: x[0])
    if len(pts) < 2:
        return {"overall_orders_per_day": 0.0, "total_terminal_orders_span": 0, "windows": []}

    envelope = [pts[0]]
    for dt, onbr in pts[1:]:
        if onbr > envelope[-1][1] and (dt - envelope[-1][0]).total_seconds() >= 6 * 3600:
            envelope.append((dt, onbr))

    windows = []
    w_start_dt, w_start_nbr = envelope[0]
    for dt, onbr in envelope[1:]:
        days = (dt - w_start_dt).total_seconds() / 86400.0
        if days >= 5.5 or (dt, onbr) == envelope[-1]:
            if days > 0.25:
                delta_orders = onbr - w_start_nbr
                rate = round(delta_orders / days, 1)
                gunvor_cnt = sum(1 for p_dt, _ in pts if w_start_dt <= p_dt <= dt)
                windows.append({
                    "start": w_start_dt.strftime("%Y-%m-%d"),
                    "end": dt.strftime("%Y-%m-%d"),
                    "days": round(days, 1),
                    "order_delta": delta_orders,
                    "orders_per_day": rate,
                    "gunvor_orders": gunvor_cnt,
                    "gunvor_share_pct": round((gunvor_cnt / max(delta_orders, 1)) * 100.0, 1),
                    "regime": "high" if rate >= 33.0 else ("quiet" if rate <= 24.0 else "normal"),
                })
                w_start_dt, w_start_nbr = dt, onbr

    total_days = max(0.1, (pts[-1][0] - pts[0][0]).total_seconds() / 86400.0)
    total_span = max(0, pts[-1][1] - pts[0][1])
    return {
        "overall_orders_per_day": round(total_span / total_days, 1),
        "total_terminal_orders_span": total_span,
        "gunvor_orders_count": len(orders),
        "windows": windows,
    }


# --------------------------------------------------------------------------- Prepaid 1x Shell Throughput & Lease Summary

def prepaid_throughput_summary(ds, month: str, today: date | None = None) -> dict[str, Any]:
    """Calculate monthly inbound barrels (receipts + internal tank-to-tank transfers) against 1x nominal shell
    allowance per BOSTCO tank under Schedule B-1 §1-2 & Amendment No. 9 §1.3 ($0.24/bbl excess fee)."""
    target_month = (month or (today.isoformat()[:7] if today else date.today().isoformat()[:7]))[:7]
    inbound_receipt: dict[str, float] = defaultdict(float)
    inbound_xfer: dict[str, float] = defaultdict(float)
    move_counts: dict[str, int] = defaultdict(int)

    for mid, m in ds.movements.items():
        if (m.get("location") or "").upper() != "BOSTCO":
            continue
        if (m.get("move_date") or "")[:7] != target_month:
            continue
        legs = ds.legs.get(mid, [])
        is_internal = (m.get("movement_type") or "").upper() in ("TANK TRANSFER", "INTERNAL", "BOOK") or (
            any(_leg_bbl(l) > 0 for l in legs) and any(_leg_bbl(l) < 0 for l in legs)
        )
        for leg in legs:
            vol = _leg_bbl(leg)
            if vol <= 0:
                continue
            tid = leg["tank_id"]
            if is_internal:
                inbound_xfer[tid] += vol
            else:
                inbound_receipt[tid] += vol
            move_counts[tid] += 1

    tank_rows = []
    total_mwc = 0.0
    total_excess_usd = 0.0
    for t in ds.tanks:
        tid = t["id"]
        lease_seed = TANK_LEASE_SEED.get(tid) or {}
        is_active = int(t.get("is_active_lease") if t.get("is_active_lease") is not None else lease_seed.get("is_active_lease", 1))
        rec_bbl = round(inbound_receipt.get(tid, 0.0), 1)
        xfr_bbl = round(inbound_xfer.get(tid, 0.0), 1)
        tot_in = round(rec_bbl + xfr_bbl, 1)
        if not is_active and tot_in <= 0:
            continue

        shell = float(t.get("nominal_shell_bbl") or lease_seed.get("nominal_shell_bbl") or default_nominal_shell(t["gross_safe_fill"]))
        mwc = float(t.get("mwc_usd") if t.get("mwc_usd") is not None else (lease_seed.get("mwc_usd") or 0.0))
        excess_bbl = max(0.0, round(tot_in - shell, 1)) if shell > 0 else 0.0
        excess_usd = round(excess_bbl * EXCESS_THROUGHPUT_RATE_USD, 2)
        util_pct = round((tot_in / shell) * 100.0, 1) if shell > 0 else 0.0

        if is_active:
            total_mwc += mwc
        total_excess_usd += excess_usd

        tank_rows.append({
            "tank_id": tid,
            "grade": t["grade"],
            "is_active_lease": bool(is_active),
            "nominal_shell_bbl": shell,
            "net_safe_fill": t["net_safe_fill"],
            "gross_safe_fill": t["gross_safe_fill"],
            "receipt_bbl": rec_bbl,
            "transfer_in_bbl": xfr_bbl,
            "total_inbound_bbl": tot_in,
            "headroom_bbl": round(max(0.0, shell - tot_in), 1),
            "utilization_pct": util_pct,
            "excess_bbl": excess_bbl,
            "excess_fee_usd": excess_usd,
            "inbound_moves": move_counts.get(tid, 0),
            "mwc_usd": mwc,
            "lease_end": t.get("lease_end") or lease_seed.get("lease_end") or "",
            "notice_days": t.get("notice_days") if t.get("notice_days") is not None else lease_seed.get("notice_days"),
            "notice_deadline": t.get("notice_deadline") or lease_seed.get("notice_deadline") or "",
        })

    ref_day = today or date.today()
    may_notice_days_left = (date(2027, 5, 3) - ref_day).days

    return {
        "month": target_month,
        "excess_rate_usd_per_bbl": EXCESS_THROUGHPUT_RATE_USD,
        "monthly_mwc_total_usd": round(total_mwc, 2),
        "monthly_excess_total_usd": round(total_excess_usd, 2),
        "renewal_120d_deadline": "2027-05-03",
        "renewal_120d_days_left": may_notice_days_left,
        "tanks": tank_rows,
    }


# --------------------------------------------------------------------------- Cross-Terminal Delay Ledger & Analytics

def delay_ledger_and_analytics(conn, ds, today: date | None = None) -> dict[str, Any]:
    """Build enriched cross-terminal delay ledger, root-cause Pareto, monthly lost-hours trend,
    and unclassified measured waits (movements with >=6h wait or >=2h pause not yet logged in movement_delays)."""
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM movement_delays ORDER BY COALESCE(started_at, created_at) DESC, id DESC")
    ]

    enriched: list[dict[str, Any]] = []
    by_category: dict[str, float] = {k: 0.0 for k in DELAY_CATEGORIES}
    by_location: dict[str, float] = defaultdict(float)
    by_month: dict[str, float] = defaultdict(float)
    total_lost_h = 0.0
    total_cost_usd = 0.0

    for r in rows:
        mid = r.get("movement_id")
        m = ds.movements.get(mid) if mid else None
        deals = ds.deals.get(mid, []) if mid else []
        legs = ds.legs.get(mid, []) if mid else []
        ex = movement_execution(ds, m, today=today) if m else {}

        loc = (r.get("location") or (m["location"] if m else "") or "BOSTCO").upper()
        move_code = m["move_code"] if m else None
        move_label = (
            r.get("move_label")
            or (f"{m['move_code']} · {m.get('transport') or m.get('description') or m['movement_type']}" if m else "Unlinked Delay")
        )
        tanks_list = [l["tank_id"] for l in legs if l.get("tank_id")]
        tanks_text = r.get("tanks_text") or ", ".join(dict.fromkeys(tanks_list))
        cpty = ", ".join(dict.fromkeys(d["counterparty"] for d in deals if d.get("counterparty")))
        cor_id = r.get("corridor_id") or ex.get("corridor_id")
        cor = CORRIDOR_BY_ID.get(cor_id or "")

        # Determine month bucket
        month_key = ""
        for candidate in (r.get("started_at"), m["move_date"] if m else None, r.get("date_window"), r.get("created_at")):
            if candidate and len(str(candidate)) >= 7 and str(candidate)[4:5] == "-":
                month_key = str(candidate)[:7]
                break

        cat = r.get("category") if r.get("category") in DELAY_CATEGORY_LABELS else "other"
        lost_h = round(float(r.get("lost_hours") or 0.0), 2)
        cost_usd = round(float(r.get("cost_exposure_usd") or 0.0), 2)

        total_lost_h += lost_h
        total_cost_usd += cost_usd
        by_category[cat] = round(by_category.get(cat, 0.0) + lost_h, 2)
        by_location[loc] = round(by_location[loc] + lost_h, 2)
        if month_key:
            by_month[month_key] = round(by_month[month_key] + lost_h, 2)

        enriched.append({
            **r,
            "location": loc,
            "move_code": move_code,
            "move_date": m["move_date"] if m else None,
            "movement_type": m["movement_type"] if m else None,
            "move_label": move_label,
            "counterparty": cpty,
            "tanks_text": tanks_text,
            "corridor_id": cor_id,
            "corridor_name": cor["short_name"] if cor else cor_id,
            "category_label": DELAY_CATEGORY_LABELS.get(cat, cat),
            "month": month_key,
        })

    # Surface movements with measured milestone waits/pauses that have zero logged movement_delays yet
    unclassified = []
    moves_with_delays = {r["movement_id"] for r in rows if r.get("movement_id")}
    for mid, m in ds.movements.items():
        if mid in moves_with_delays:
            continue
        ex = movement_execution(ds, m, today=today)
        wait_h = ex.get("berth_wait_hours") or 0.0
        pause_h = ex.get("pause_hours") or 0.0
        nlag_h = ex.get("notice_lag_hours") or 0.0
        if wait_h >= 6.0 or pause_h >= 2.0 or nlag_h >= 36.0:
            suggested_h = round(wait_h + pause_h, 1) if (wait_h + pause_h) > 0 else round(nlag_h, 1)
            unclassified.append({
                "movement_id": mid,
                "move_code": m["move_code"],
                "move_date": m["move_date"],
                "location": m["location"],
                "movement_type": m["movement_type"],
                "label": f"{m['move_code']} · {m.get('transport') or m.get('description') or m['movement_type']}",
                "berth_wait_hours": wait_h or None,
                "pause_hours": pause_h or None,
                "notice_lag_hours": nlag_h or None,
                "suggested_lost_hours": suggested_h,
                "pause_reason": m.get("pause_reason") or "",
            })
    unclassified.sort(key=lambda x: x["move_date"], reverse=True)

    cat_series = [
        {
            "category": cat,
            "label": DELAY_CATEGORY_LABELS[cat],
            "lost_hours": round(by_category.get(cat, 0.0), 1),
            "count": sum(1 for r in enriched if r["category"] == cat),
        }
        for cat in DELAY_CATEGORIES
    ]
    cat_series.sort(key=lambda x: x["lost_hours"], reverse=True)

    loc_series = [
        {"location": loc, "lost_hours": hrs, "count": sum(1 for r in enriched if r["location"] == loc)}
        for loc, hrs in sorted(by_location.items(), key=lambda kv: kv[1], reverse=True)
    ]

    month_series = [
        {"month": m_key, "lost_hours": hrs}
        for m_key, hrs in sorted(by_month.items())
    ]

    return {
        "total_incidents": len(enriched),
        "total_lost_hours": round(total_lost_h, 1),
        "total_lost_days": round(total_lost_h / 24.0, 1),
        "total_cost_exposure_usd": round(total_cost_usd, 2),
        "postmortem_seed_available": len(enriched) == 0,
        "by_category": cat_series,
        "by_location": loc_series,
        "by_month": month_series,
        "unclassified_waits": unclassified[:25],
        "delays": enriched,
    }


def seed_nov_2026_postmortems(conn, ds, updated_by: str | None = None) -> int:
    """Idempotently load the 11 historical Nov 2026 BOSTCO delay records, auto-linking any matching live movements."""
    existing_labels = {
        r["move_label"]
        for r in conn.execute("SELECT move_label FROM movement_delays WHERE move_label IS NOT NULL")
    }
    inserted = 0
    for item in NOV_2026_POSTMORTEM_SEED:
        if item["move_label"] in existing_labels:
            continue
        # Try matching a live movement by transport keyword + Nov 2026 window
        matched_mid = None
        key_token = item["move_label"].split("(")[0].strip().split()[0].upper()
        for mid, m in ds.movements.items():
            if (m.get("location") or "").upper() != "BOSTCO":
                continue
            if not (m.get("move_date") or "").startswith("2026-11"):
                continue
            hay = f"{m.get('transport') or ''} {m.get('description') or ''}".upper()
            if len(key_token) >= 4 and key_token in hay:
                matched_mid = mid
                break

        conn.execute(
            """INSERT INTO movement_delays (
                movement_id, location, move_label, date_window, category, lost_hours,
                h2s_ppm, bostco_order_text, tanks_text, corridor_id, tsa_clause,
                summary, planning_rule, updated_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                matched_mid,
                item["location"],
                item["move_label"],
                item["date_window"],
                item["category"],
                item["lost_hours"],
                item.get("h2s_ppm"),
                item.get("bostco_order_text"),
                item.get("tanks_text"),
                item.get("corridor_id"),
                item.get("tsa_clause"),
                item["summary"],
                item.get("planning_rule"),
                updated_by,
            ),
        )
        inserted += 1
    return inserted
