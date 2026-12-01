"""BOSTCO physical facts: where tanks, manifolds, bridges, lines and docks sit, and the terminal's operating rules.

Two sources, kept apart so a reader can tell fact from inference:

* DECK  - Kinder Morgan "2026 BOSTCO 101 Presentation" (slide numbers in comments).
* SCADA - Kinder Morgan portal "Line Segment" exports (segment names and their line-fill volumes).

The spine runs west to east:  M10 M9 (Area 5) - M8 M7 M6 (Area 4) - Bridge 6 - M5 M4 (Area 3) - Bridge 5 -
Bridge 4 - M3 M2 M1 (Area 1, the "island") - Bridges 3/2/1 out to Barge Dock 1, Ship Docks 1/2, Barge Docks 2/3.
SCADA confirms it: an order only lists the segments east of the tank it pumps from (a 200-7 barge load shows only
"BRIDGE 5 TO END", a 100-16 load also shows "MANIFOLD 10-BRIDGE 6").
"""
from __future__ import annotations

from typing import Any

# --------------------------------------------------------------------------- spine, areas, manifolds (DECK slides 9, 29)

# West -> east. "END" is the Coast Guard valve at the foot of a dock; "DOCK" is the berth itself.
SPINE_NODES = ("M10", "M9", "M8", "M7", "M6", "B6", "M5", "M4", "B5", "B4", "M3", "M2", "M1", "END", "DOCK")
NODE_POS = {n: i for i, n in enumerate(SPINE_NODES)}

NODE_LABEL = {
    "B6": "Bridge 6", "B5": "Bridge 5", "B4": "Bridge 4",
    "B3": "Bridge 3", "B2": "Bridge 2", "B1": "Bridge 1",
    **{f"M{i}": f"M{i}" for i in range(1, 13)},
}

MANIFOLD_TANKS: dict[str, tuple[str, ...]] = {
    "M1": ("200-1", "200-2", "200-3", "200-4"),
    "M2": ("200-5", "200-6", "200-7", "200-8"),
    "M3": ("100-1", "100-2", "100-3", "100-4", "100-5", "100-6"),
    "M4": ("50-1", "50-2", "50-3", "50-4"),
    "M5": ("50-5", "50-6", "50-7", "50-8", "30-1", "30-2"),
    "M6": ("100-7", "100-8", "100-10", "100-11", "50-9", "50-10"),
    "M7": ("100-13", "100-14", "100-15", "100-16", "100-17", "100-18"),
    "M8": ("100-19", "100-20", "100-21", "100-22", "100-23", "100-24", "30-3", "30-4"),
    "M9": ("200-9", "200-10", "200-11", "200-12"),
    "M10": ("320-1", "320-2", "320-3"),
    "M11": ("9-1",),
    "M12": ("150-1", "150-2", "150-3", "150-4", "150-5", "150-6"),
}
TANK_MANIFOLD: dict[str, str] = {tid: mf for mf, tids in MANIFOLD_TANKS.items() for tid in tids}

MANIFOLD_AREA = {
    "M1": 1, "M2": 1, "M3": 1, "M11": 1,
    "M4": 3, "M5": 3,
    "M6": 4, "M7": 4, "M8": 4,
    "M9": 5, "M10": 5,
    "M12": 6,
}
AREA_NAME = {1: "Area 1 (island)", 3: "Area 3", 4: "Area 4", 5: "Area 5", 6: "Area 6 (ULSD)"}

# --------------------------------------------------------------------------- paired tanks (DECK slides 18-20)
# A pair shares two cargo pumps and one strip/circulation pump.

TANK_PAIRS: tuple[tuple[str, str], ...] = (
    ("200-1", "200-3"), ("200-2", "200-4"), ("200-5", "200-7"), ("200-6", "200-8"),
    ("100-1", "100-4"), ("100-2", "100-3"), ("100-5", "100-6"),
    ("50-1", "50-2"), ("50-3", "50-4"), ("20-1", "20-2"), ("50-5", "50-6"), ("50-7", "50-8"), ("30-1", "30-2"),
    ("100-7", "100-8"), ("100-10", "100-11"), ("50-9", "50-10"), ("100-13", "100-14"), ("100-16", "100-17"),
    ("100-18", "100-15"), ("100-19", "100-20"), ("100-22", "100-23"), ("100-21", "100-24"), ("30-3", "30-4"),
    ("200-9", "200-10"), ("200-11", "200-12"), ("320-1", "320-2"),
)
PAIR_PARTNER: dict[str, str] = {}
for _a, _b in TANK_PAIRS:
    PAIR_PARTNER[_a] = _b
    PAIR_PARTNER[_b] = _a

PAIR_RULES = (
    "Full outbound rate needs both cargo pumps; if one tank takes both, its partner has none.",
    "The strip/circulation pump serves one tank of the pair at a time.",
    "While a dock line is being stripped into either tank, neither tank can use the strip/circulation pump.",
)

# --------------------------------------------------------------------------- rates (DECK slide 21), bbl/hr


def tank_size_class(tank_id: str) -> int:
    """Nominal shell in thousand barrels, read from the tank number (200-3 -> 200)."""
    try:
        return int(str(tank_id).split("-")[0])
    except (TypeError, ValueError):
        return 0


def deck_tank_rates(tank_id: str) -> dict[str, float]:
    k = tank_size_class(tank_id)
    if k >= 150:
        return {"inbound": 24000.0, "out_one_pump": 12500.0, "out_two_pumps": 25000.0, "strip": 5000.0}
    if k >= 100:
        return {"inbound": 24000.0, "out_one_pump": 7500.0, "out_two_pumps": 15000.0, "strip": 2500.0}
    if k >= 50:
        return {"inbound": 12500.0, "out_one_pump": 5000.0, "out_two_pumps": 10000.0, "strip": 1500.0}
    return {"inbound": 7500.0, "out_one_pump": 5000.0, "out_two_pumps": 10000.0, "strip": 1500.0}


SLOW_FILL_BPH = 2000.0          # until the fill pipe is 2 ft submerged / the floating roof lifts
SETTLE_HOURS_INBOUND = 4.0      # every inbound tank, before close-out, unless waived in writing
STRIP_HOURS_SMALL_LINE = (3.0, 4.0)   # 20" and smaller dock lines
STRIP_HOURS_36_LINE = (4.0, 6.0)      # 36" lines; several "pulls" can stretch this
COMMON_STRIPPERS = 2            # 10" stripper lines A and B, whole terminal, first-finished first-stripped
LSFO_STRIPPERS = 1              # stripper C, LSFO-dedicated lines only (slides 43-44)

# --------------------------------------------------------------------------- docks (DECK slides 30-35)

DOCKS: dict[str, dict[str, Any]] = {
    "BD1": {
        "name": "Barge Dock 1", "short": "BD1", "kind": "barge", "bridge": "B3", "junction": "M3",
        "capacity": 4, "max_loa_ft": 300.0, "max_beam_ft": 54.0, "draft_ft": 15.0,
        "notes": "Up to 4 barges (strung out or doubled up). First come, first served by fleet time.",
    },
    "SD1": {
        "name": "Ship Dock 1", "short": "SD1", "kind": "ship", "bridge": "B2", "junction": "M2",
        "capacity": 1, "max_loa_ft": 870.0, "max_beam_ft": 150.0, "min_loa_ft": 460.0, "draft_ft": 41.0,
        "design_loa_ft": 1000.0, "design_beam_ft": 150.0,
        "notes": "3 x 16\" arms. Current restriction 870' x 150' (BOSTCO clearance eff. 6/26; 101 slide 31 cited 140'). Dredged to 41' as of 6/2026.",
    },
    "SD2": {
        "name": "Ship Dock 2", "short": "SD2", "kind": "ship", "bridge": "B2", "junction": "M2",
        "capacity": 1, "max_loa_ft": 900.0, "max_beam_ft": 165.0, "min_loa_ft": 460.0, "draft_ft": 41.0,
        "design_loa_ft": 1000.0, "design_beam_ft": 168.0,
        "notes": "5 x 16\" arms (2 distillate). Current restriction 900' x 165'. Dredged to 41' as of 6/2026.",
    },
    "BD2": {
        "name": "Barge Dock 2", "short": "BD2", "kind": "barge", "bridge": "B1", "junction": "M1",
        "capacity": 4, "max_loa_ft": 300.0, "max_beam_ft": 54.0, "draft_ft": 15.0,
        "notes": "Up to 4 barges. First come, first served by fleet time.",
    },
    "BD3": {
        "name": "Barge Dock 3", "short": "BD3", "kind": "barge", "bridge": "B1", "junction": "M1",
        "capacity": 4, "max_loa_ft": 300.0, "max_beam_ft": 54.0, "draft_ft": 15.0,
        "notes": "Up to 4 barges. First come, first served by fleet time.",
    },
    "RAIL": {
        "name": "Rail rack", "short": "Rail", "kind": "rail", "bridge": None, "junction": "M8",
        "capacity": 24, "max_cars_delivered": 30,
        "notes": "24 working spots (2 tracks x 12). UP spots once a day Mon-Fri about 5 pm. Unload only, no storage track.",
    },
}
ARM_ENVELOPE_FT = (22.0, 52.0)   # ship-dock loading arms, above MSL; a manifold at 21' or lower needs pre-approved hoses

RAIL_SPOTS = 24
RAIL_MAX_CARS = 30
RAIL_PUMP_BPH = 3500.0           # each of three 12" rail lines has one 3,500 bph pump

# --------------------------------------------------------------------------- lines (DECK slides 27, 32, 34, 43-44; SCADA volumes)
# Each SCADA segment: (name as exported, line-fill bbl, west node, east node, always-in-route).
# "est" marks a volume not yet seen in an export (copied from the sister line).


def _seg(name: str, bbl: float, w: str, e: str, always: bool = False, est: bool = False) -> dict[str, Any]:
    return {"name": name, "bbl": float(bbl), "w": w, "e": e, "always": always, "est": est}


LINE_SEGMENTS: dict[str, list[dict[str, Any]]] = {
    "BD1A": [
        _seg("BD1A MANIFOLD 10-BRIDGE 6", 779, "M10", "B6"),
        _seg("BD1A BRIDGE 6 TO BRIDGE 5", 415, "B6", "B5"),
        _seg("BD1A BRIDGE 5 TO END", 632, "B5", "END"),
        _seg("COASTGUARD VALVE TO BD1", 60, "END", "DOCK"),
    ],
    "BD1B": [
        _seg("BD1B MANIFOLD 10-BRIDGE 6", 780, "M10", "B6"),
        _seg("BD1B BRIDGE 6 TO BRIDGE 5", 415, "B6", "B5"),
        _seg("BD1B BRIDGE 5 TO END", 647, "B5", "END"),
        _seg("COASTGUARD VALVE TO BD1", 58, "END", "DOCK"),
    ],
    "BD2A": [
        _seg("BD2A MANIFOLD 10-BRIDGE 6", 773, "M10", "B6"),
        _seg("BD2A BRIDGE 6 TO BRIDGE 5", 414, "B6", "B5"),
        _seg("BD2A BRIDGE 5 TO END", 637, "B5", "END"),
        _seg("COASTGUARD VALVE TO BD2", 182, "END", "DOCK"),
    ],
    "BD2B": [
        _seg("BD2B MANIFOLD 10-BRIDGE 6", 773, "M10", "B6", est=True),
        _seg("BD2B BRIDGE 6 TO BRIDGE 5", 414, "B6", "B5", est=True),
        _seg("BD2B BRIDGE 5 TO END", 637, "B5", "END", est=True),
        _seg("COASTGUARD VALVE TO BD2", 182, "END", "DOCK"),
    ],
    "BD3A": [
        _seg("BD3A MANIFOLD 10-BRIDGE 6", 763, "M10", "B6"),
        _seg("BD3A BRIDGE 6 TO BRIDGE 5", 411, "B6", "B5"),
        _seg("BD3A BRIDGE 5 TO END", 631, "B5", "END"),
        _seg("COASTGUARD VALVE TO BD3", 181, "END", "DOCK"),
    ],
    "BD3B": [
        _seg("BD3B MANIFOLD 10-BRIDGE 6", 763, "M10", "B6", est=True),
        _seg("BD3B BRIDGE 6 TO BRIDGE 5", 411, "B6", "B5", est=True),
        _seg("BD3B BRIDGE 5 TO END", 632, "B5", "END"),
        _seg("COASTGUARD VALVE TO BD3", 181, "END", "DOCK"),
    ],
    "SD1B_MAIN": [
        _seg("SD1B MANIFOLD10 - BRIDGE6", 3665, "M10", "B6"),
        _seg("SD1B BRIDGE 6 TO BRIDGE 5", 2099, "B6", "B5"),
        _seg("SD1B BRIDGE 5 TO END", 2702, "B5", "END"),
        _seg("COASTGUARD VALVE TO SD1", 1738, "END", "DOCK"),
        _seg("MANIFOLD 1 TO SPINE", 412, "M1", "M1", always=True),
    ],
    "SD2A_MAIN": [
        _seg("SD2A MANIFOLD 10-BRIDGE 6", 3668, "M10", "B6"),
        _seg("SD2A BRIDGE 6 TO BRIDGE 5", 2097, "B6", "B5"),
        _seg("SD2A BRIDGE 5 TO END", 2689, "B5", "END"),
        _seg("COASTGUARD VALVE TO SD2", 1723, "END", "DOCK"),
        _seg("MANIFOLD 1 TO SPINE", 410, "M1", "M1", always=True),
    ],
    "SD12_SEG": [
        _seg("MANIFOLD 10 TO BRIDGE 6", 487, "M10", "B6"),
        _seg("BRIDGE 6 TO MANIFOLD 5", 170, "B6", "M5"),
        _seg("MANIFOLD 5 TO MANIFOLD 4", 71, "M5", "M4"),
        _seg("MANIFOLD 4 TO BRIDGE 5", 35, "M4", "B5"),
        _seg("BRDIGE 5 TO BRIDGE 4", 83, "B5", "B4"),      # spelled this way in the export
        _seg("BRIDGE 4 TO END", 280, "B4", "END"),
        _seg("COASTGUARD VALVE TO SD1/2", 212, "END", "DOCK"),
    ],
    "SD12_20": [
        _seg("MANIFOLD 3 TO END", 593, "M3", "END"),
        _seg("COASTGUARD VALVE TO SD1/2", 538, "END", "DOCK"),
    ],
    "SPINE_XFER": [
        _seg("MANIFOLD 10 TO MANIFOLD 9", 153, "M10", "M9"),
        _seg("MANIFOLD 9 TO MANIFOLD 8", 160, "M9", "M8"),
        _seg("MANIFOLD 8 TO MANIFOLD 7", 104, "M8", "M7"),
        _seg("MANIFOLD 7 TO MANIFOLD 6", 106, "M7", "M6"),
        _seg("MANIFOLD 6 TO BRIDGE 6", 244, "M6", "B6"),
        _seg("BRIDGE 6 TO MANIFOLD 5", 281, "B6", "M5"),
        _seg("MANIFOLD 5 TO BRIDGE 5", 140, "M5", "B5"),
        _seg("BRIDGE 5 TO MANIFOLD 3", 274, "B5", "M3"),
        _seg("MANIFOLD 3 TO MANIFOLD 2", 163, "M3", "M2"),
        _seg("MANIFOLD 2 TO MANIFOLD 1", 186, "M2", "M1"),
    ],
    "RAIL_RC": [
        _seg("RC PUMP DISCHARGE TO SPIN", 108, "M8", "M8", always=True),
        _seg("MANIFOLD 10 TO BRIDGE 6", 489, "M10", "B6"),
        _seg("BRIDGE 6 TO MANIFOLD 5", 171, "B6", "M5"),
    ],
    "NO_LINE": [],
}

# Lines dedicated to LSFO (0.50% S or less) and stripped by stripper C.
LSFO_DEDICATED = frozenset({"BD1A", "BD3A", "SD12_SEG"})

# The dock each line serves (the 12" LSFO line reaches both ship docks, so it has no single dock).
LINE_DOCK: dict[str, str] = {
    "BD1A": "BD1", "BD1B": "BD1", "BD2A": "BD2", "BD2B": "BD2", "BD3A": "BD3", "BD3B": "BD3",
    "SD1B_MAIN": "SD1", "SD2A_MAIN": "SD2", "RAIL_RC": "RAIL",
}


def line_serves_dock(corridor_id: str | None, dock_id: str | None) -> bool:
    if not corridor_id or not dock_id:
        return False
    if corridor_id in ("SD12_SEG", "SD12_20"):
        return dock_id in ("SD1", "SD2")
    return LINE_DOCK.get(corridor_id) == dock_id

# Segment names that several pipes share; the line-fill volume tells them apart.
_GENERIC_BY_VOLUME: dict[str, list[tuple[float, str]]] = {
    "MANIFOLD 10 TO BRIDGE 6": [(489.0, "RAIL_RC"), (487.0, "SD12_SEG")],
    "BRIDGE 6 TO MANIFOLD 5": [(171.0, "RAIL_RC"), (170.0, "SD12_SEG"), (281.0, "SPINE_XFER")],
    "MANIFOLD 5 TO BRIDGE 5": [(140.0, "SPINE_XFER"), (98.0, "SD12_SEG")],
    "BRIDGE 5 TO END": [(361.0, "SD12_SEG")],
    "COASTGUARD VALVE TO SD1/2": [(212.0, "SD12_SEG"), (538.0, "SD12_20")],
}
_SD12_20_ONLY = ("MANIFOLD 3 TO END",)
_SD12_ONLY = (
    "BRIDGE 4 TO END", "BRDIGE 5 TO BRIDGE 4", "BRIDGE 5 TO BRIDGE 4",
    "MANIFOLD 4 TO BRIDGE 5", "MANIFOLD 5 TO MANIFOLD 4",
    "COAST GUARD VALVE TO BD1", "COASTGUARD VALVE TO BK2/3", "COASTGUARD VALVE TO BD2/3",
)
_XFER_ONLY = (
    "MANIFOLD 10 TO MANIFOLD 9", "MANIFOLD 9 TO MANIFOLD 8", "MANIFOLD 8 TO MANIFOLD 7", "MANIFOLD 7 TO MANIFOLD 6",
    "MANIFOLD 6 TO BRIDGE 6", "BRIDGE 5 TO MANIFOLD 3", "MANIFOLD 3 TO MANIFOLD 2", "MANIFOLD 2 TO MANIFOLD 1",
)
_NAMED_PREFIX = (
    ("BD1A", "BD1A"), ("BD1B", "BD1B"), ("BD2A", "BD2A"), ("BD2B", "BD2B"), ("BD3A", "BD3A"), ("BD3B", "BD3B"),
    ("SD1B", "SD1B_MAIN"), ("SD1A", "SD1B_MAIN"), ("SD2A", "SD2A_MAIN"), ("SD2B", "SD2A_MAIN"),
)


def _normalize_cg_segment(segment: str | None) -> str:
    return " ".join(str(segment or "").upper().split()).replace("COAST GUARD", "COASTGUARD")


def has_coastguard_valve(segments: list[str]) -> bool:
    """True when an order crossed any Coast Guard isolation valve out to a marine dock."""
    return any("COASTGUARD" in _normalize_cg_segment(s) for s in segments)


def coastguard_dock(segments: list[str]) -> str | None:
    """Dock endpoint read from Coast Guard valve segment(s), normalizing 'COAST GUARD' and SCADA 'BK2/3' -> 'BD2/3'.

    Returns one of 'SD1', 'SD2', 'SD1/2', 'BD1', 'BD2', 'BD3', 'BD2/3', or None.
    When an order on the 12" MDO/Bunker header lists both the SD1/2 trunk and a specific branch stub
    (e.g. COASTGUARD VALVE TO SD1/2 + COAST GUARD VALVE TO BD1), the specific branch dock wins.
    """
    found: list[str] = []
    for raw in segments:
        norm = _normalize_cg_segment(raw)
        if "COASTGUARD" not in norm:
            continue
        tail = norm.split(" TO ", 1)[1] if " TO " in norm else norm
        dock: str | None = None
        if "SD1/2" in tail:
            dock = "SD1/2"
        elif "SD1" in tail:
            dock = "SD1"
        elif "SD2" in tail:
            dock = "SD2"
        elif "BK2/3" in tail or "BD2/3" in tail:
            dock = "BD2/3"
        elif "BD1" in tail:
            dock = "BD1"
        elif "BD2" in tail:
            dock = "BD2"
        elif "BD3" in tail:
            dock = "BD3"
        if dock and dock not in found:
            found.append(dock)
    if not found:
        return None
    specific = [d for d in found if d != "SD1/2"]
    return specific[0] if specific else found[0]


def classify_segments(segments: list[str], volumes: list[float | None] | None = None) -> str:
    """Which line a portal order ran on, from its SCADA segment names (and volumes where names are shared).

    "NO LINE" rows are the tank rows every order carries, so they only decide the answer when nothing else is there.
    """
    names = [str(s or "").upper().strip() for s in segments]
    vols = list(volumes or [])
    vols += [None] * (len(names) - len(vols))
    real = [(n, v) for n, v in zip(names, vols) if n and n != "NO LINE"]
    if not real:
        return "NO_LINE"
    joined = " | ".join(n for n, _ in real)
    if "RC PUMP DISCHARGE" in joined:
        return "RAIL_RC"
    for prefix, cid in _NAMED_PREFIX:
        if any(n.startswith(prefix + " ") for n, _ in real):
            return cid
    if any(n in _SD12_20_ONLY for n, _ in real):
        return "SD12_20"
    if any(n in _SD12_ONLY for n, _ in real):
        return "SD12_SEG"
    if any(n in _XFER_ONLY for n, _ in real):
        return "SPINE_XFER"
    votes: dict[str, int] = {}
    for n, v in real:
        options = _GENERIC_BY_VOLUME.get(n)
        if not options:
            continue
        if v is None:
            continue
        best = min(options, key=lambda o: abs(o[0] - float(v)))
        if abs(best[0] - float(v)) <= 3.0:
            votes[best[1]] = votes.get(best[1], 0) + 1
    if votes:
        return max(votes.items(), key=lambda kv: kv[1])[0]
    if any(n in ("COASTGUARD VALVE TO SD1/2", "BRIDGE 5 TO END") for n, _ in real):
        return "SD12_SEG"
    return "SPINE_XFER"


def classify_order_routing(
    segments: list[str],
    volumes: list[float | None] | None = None,
) -> dict[str, Any]:
    """Classify both the physical pipe occupied and the marine dock / transfer routing of a portal order.

    Returns {corridor_id, dock_id, has_cg_valve, is_jumpered, is_dock_line_transfer, note}.
    """
    corridor_id = classify_segments(segments, volumes)
    has_cg = has_coastguard_valve(segments)
    cg_dock = coastguard_dock(segments) if has_cg else None
    is_dock_line = corridor_id.startswith(("BD", "SD"))
    is_dock_line_transfer = bool(is_dock_line and not has_cg)
    is_jumpered = False
    dock_id: str | None = None
    note = ""

    if is_dock_line_transfer:
        dock_id = None
        note = f"Internal transfer via idle {corridor_id} line (no Coastguard valve)"
    elif corridor_id == "SD12_20":
        dock_id = cg_dock or "SD1/2"
        note = '20" Area 1 VGO / Fuel Oil ship line'
    elif corridor_id == "SD12_SEG":
        dock_id = cg_dock or "SD1/2"
        if dock_id and dock_id.startswith("BD"):
            note = f'12" header stub to {dock_id}'
    elif corridor_id.startswith("BD"):
        expected = LINE_DOCK.get(corridor_id)
        if cg_dock and cg_dock != expected:
            is_jumpered = True
            dock_id = cg_dock
            note = f"Jumpered {corridor_id} -> {cg_dock}"
        else:
            dock_id = cg_dock or expected
    elif corridor_id.startswith("SD"):
        expected = LINE_DOCK.get(corridor_id)
        if cg_dock and cg_dock != expected and not line_serves_dock(corridor_id, cg_dock):
            is_jumpered = True
            dock_id = cg_dock
            note = f"Jumpered {corridor_id} -> {cg_dock}"
        else:
            dock_id = cg_dock or expected
    elif corridor_id == "RAIL_RC":
        dock_id = "RAIL"

    return {
        "corridor_id": corridor_id,
        "dock_id": dock_id,
        "has_cg_valve": has_cg,
        "is_jumpered": is_jumpered,
        "is_dock_line_transfer": is_dock_line_transfer,
        "note": note,
    }


# --------------------------------------------------------------------------- routes


def manifold_of(tank_id: str | None) -> str | None:
    return TANK_MANIFOLD.get(str(tank_id or "").strip())


def area_of(tank_id: str | None) -> int | None:
    return MANIFOLD_AREA.get(manifold_of(tank_id) or "")


def pair_partner(tank_id: str | None) -> str | None:
    return PAIR_PARTNER.get(str(tank_id or "").strip())


def _pos(node: str | None) -> int | None:
    return NODE_POS.get(node or "")


def route_span(corridor_id: str | None, tank_ids: list[str], peer_tank_ids: list[str] | None = None) -> tuple[int, int] | None:
    """(west, east) positions on the spine that a movement occupies, or None when it uses no line."""
    cid = corridor_id or ""
    if cid in ("", "NO_LINE"):
        return None
    tank_pos = sorted(p for p in (_pos(manifold_of(t)) for t in tank_ids) if p is not None)
    if cid == "SPINE_XFER":
        allpos = sorted(tank_pos + [p for p in (_pos(manifold_of(t)) for t in (peer_tank_ids or [])) if p is not None])
        if len(allpos) < 2 or allpos[0] == allpos[-1]:
            return None
        return allpos[0], allpos[-1]
    if cid == "RAIL_RC":
        if not tank_pos:
            return NODE_POS["M8"], NODE_POS["M5"]
        return min(NODE_POS["M8"], tank_pos[0]), max(NODE_POS["M8"], tank_pos[-1])
    if cid == "SD12_20":
        west = tank_pos[0] if tank_pos else NODE_POS["M3"]
        return west, NODE_POS["DOCK"]
    west = tank_pos[0] if tank_pos else NODE_POS["M10"]
    return west, NODE_POS["DOCK"]


def route_linefill(corridor_id: str | None, tank_ids: list[str], peer_tank_ids: list[str] | None = None) -> float:
    """Line-fill of just the segments a movement touches (the whole line when the tanks are unknown)."""
    segs = LINE_SEGMENTS.get(corridor_id or "", [])
    if not segs:
        return 0.0
    span = route_span(corridor_id, tank_ids, peer_tank_ids)
    if span is None:
        return round(sum(s["bbl"] for s in segs), 1)
    a, b = span
    total = 0.0
    for s in segs:
        w, e = NODE_POS[s["w"]], NODE_POS[s["e"]]
        if s["always"] or (w < b and e > a):
            total += s["bbl"]
    return round(total, 1)


def route_description(
    corridor_id: str | None,
    tank_ids: list[str],
    dock_id: str | None,
    outbound: bool,
    peer_tank_ids: list[str] | None = None,
    source_ids: list[str] | None = None,
    sink_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Where the oil goes, for display: the tanks (with manifold), the bridges crossed in order, and the far end.

    For a tank-to-tank transfer, source_ids / sink_ids say which of our tanks give and which receive; an end with
    none of our tanks is another customer's tank (named when the movement text names it).
    """
    cid = corridor_id or ""

    def bit(t: str) -> str:
        return f"{t} ({manifold_of(t)})" if manifold_of(t) else t

    tank_bits = [bit(t) for t in tank_ids]
    if cid in ("", "NO_LINE"):
        return {"bridges": [], "text": " + ".join(tank_bits) + (" (no line)" if tank_bits else "No line"), "span": None}
    span = route_span(cid, tank_ids, peer_tank_ids)
    bridges: list[str] = []
    if span:
        a, b = span
        bridges = [n for n in ("B6", "B5", "B4") if a < NODE_POS[n] < b]
    dock = DOCKS.get(dock_id or "")
    if cid == "SPINE_XFER":
        peers = [bit(t) for t in (peer_tank_ids or [])]
        if source_ids is None and sink_ids is None:
            ends = tank_bits + peers
            far = " to ".join(ends) if len(ends) >= 2 else (ends[0] if ends else "transfer line")
        else:
            other = peers or ["another customer's tank"]
            src = [bit(t) for t in (source_ids or [])] or other
            dst = [bit(t) for t in (sink_ids or [])] or other
            far = f"{' + '.join(src)} to {' + '.join(dst)}"
        mid = " via " + ", ".join(NODE_LABEL[b] for b in bridges) if bridges else ""
        return {"bridges": bridges, "text": f"{far}{mid}", "span": span}
    if cid == "RAIL_RC":
        hops = ["Rail rack (M8)", *[NODE_LABEL[b] for b in bridges], " + ".join(tank_bits) or "M5"]
        return {"bridges": bridges, "text": " > ".join(hops), "span": span}
    if dock and dock.get("bridge"):
        bridges = [*bridges, dock["bridge"]]
    dock_name = dock["name"] if dock else "Ship Dock 1/2"
    hops = [" + ".join(tank_bits) or "Tank", *[NODE_LABEL[b] for b in bridges], dock_name]
    if not outbound:
        hops.reverse()
    return {"bridges": bridges, "text": " > ".join(hops), "span": span}


def dock_and_berth(section_dock: str | None, dock_code: str | None = None) -> tuple[str | None, str | None]:
    """Read a portal Dock Scheduler heading ("BARGE DOCK 1A", "SHIP DOCK 2") as (dock, berth position).

    The letter after a barge dock number is where the barge lies at that dock, not which 16" line it pumps on.
    """
    sec = " ".join(str(section_dock or "").upper().split())
    code = "".join(str(dock_code or "").upper().split())
    for text, is_ship in ((sec, "SHIP DOCK" in sec), (code, code.startswith("SHIPDOCK"))):
        if not text:
            continue
        digits = [ch for ch in text if ch.isdigit()]
        if not digits:
            continue
        num = digits[0]
        if is_ship:
            return (f"SD{num}", None) if num in "12" else (None, None)
        if "BARGE" in text or text.startswith("BAR"):
            if num not in "123":
                return None, None
            tail = text[text.index(num) + 1:].strip()
            berth = tail[:1] if tail[:1] in ("A", "B") else None
            return f"BD{num}", berth
    return None, None


def spans_overlap(a: tuple[int, int] | None, b: tuple[int, int] | None) -> bool:
    if not a or not b:
        return False
    return a[0] < b[1] and b[0] < a[1]


def topology_payload() -> dict[str, Any]:
    """Everything the Terminal tab needs to draw the site and explain the rules."""
    return {
        "spine": list(SPINE_NODES[:13]),
        "node_labels": NODE_LABEL,
        "tank_manifold": TANK_MANIFOLD,
        "manifold_area": MANIFOLD_AREA,
        "area_names": {str(k): v for k, v in AREA_NAME.items()},
        "pairs": PAIR_PARTNER,
        "pair_rules": list(PAIR_RULES),
        "docks": DOCKS,
        "lsfo_dedicated": sorted(LSFO_DEDICATED),
        "settle_hours_inbound": SETTLE_HOURS_INBOUND,
        "slow_fill_bph": SLOW_FILL_BPH,
        "rail": {"spots": RAIL_SPOTS, "max_cars": RAIL_MAX_CARS, "pump_bph": RAIL_PUMP_BPH},
        "strippers": {"common": COMMON_STRIPPERS, "lsfo": LSFO_STRIPPERS},
    }
