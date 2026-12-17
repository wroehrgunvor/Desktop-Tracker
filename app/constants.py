"""Enumerations, seed data and identifier patterns shared by backend modules."""
import re

STAGES = ["Booked", "Planned", "Nominated", "Gauged", "Actualized"]
# What the stages are called on screen and in the Excel snapshot (static/js/util.js has the same list).
STAGE_LABELS = {"Booked": "New Deal", "Planned": "Confirmed", "Gauged": "In Progress"}
MOVEMENT_TYPES = ["VESSEL", "BARGE", "RAIL", "TANK TRANSFER", "BOOKOUT"]
LOCATIONS = ["BOSTCO", "HOFTI", "MT AIRY", "FREEPORT", "ROCKY POINT", "BOOKOUT"]
INSPECTORS = ["AMSPEC", "NMK", "CAMIN", "INTERTEK", "INSPECTORATE", "SGS", "N/A"]
SIDES = ["BUY", "SELL", "INTERNAL"]
GRADES = ["HSFO", "LSFO", "VLSFO", "CUTTERSTOCK"]
INCOTERMS = ["FOB", "DAP", "CFR", "CIF", "DDP", "FCA", "CPT", "CIP", "DPU", "FAS", "EXW", "N/A"]
SEA_INCOTERMS = ("FAS", "FOB", "CFR", "CIF")
SEA_TO_ANY_INCOTERM = {"FAS": "FCA", "FOB": "FCA", "CFR": "CPT", "CIF": "CIP"}
# Incoterms 2020 reference for petroleum shipments: full title, transport mode ("sea" = vessel/barge only,
# "any" = vessel, barge, rail, truck, pipeline or terminal), and freight, risk, insurance and customs division.
INCOTERM_INFO = {
    "FOB": {
        "name": "Free On Board",
        "mode": "sea",
        "rule": "Seller clears export & loads on board buyer's vessel/barge; buyer books freight & bears risk from loading.",
    },
    "FAS": {
        "name": "Free Alongside Ship",
        "mode": "sea",
        "rule": "Seller clears export & places cargo alongside vessel (quay/lightering barge); buyer loads, books freight & bears risk from alongside.",
    },
    "CFR": {
        "name": "Cost and Freight",
        "mode": "sea",
        "rule": "Seller books & pays freight to destination port, but risk passes to buyer on board at load port (no seller insurance).",
    },
    "CIF": {
        "name": "Cost, Insurance and Freight",
        "mode": "sea",
        "rule": "Seller books freight & minimum Clause C cargo insurance to destination port; risk still passes on board at load port.",
    },
    "FCA": {
        "name": "Free Carrier",
        "mode": "any",
        "rule": "Seller clears export & loads/hands over to buyer's carrier (rail, truck, barge, pipeline); buyer pays main carriage & bears risk from handover.",
    },
    "CPT": {
        "name": "Carriage Paid To",
        "mode": "any",
        "rule": "Seller books & pays carriage to destination, but risk passes to buyer on handover to first carrier at origin (no seller insurance).",
    },
    "CIP": {
        "name": "Carriage and Insurance Paid To",
        "mode": "any",
        "rule": "Seller books carriage & Clause A cargo insurance to destination; risk passes on handover to first carrier at origin.",
    },
    "DAP": {
        "name": "Delivered at Place",
        "mode": "any",
        "rule": "Seller arranges carriage & bears transit risk to destination ready for unloading; buyer clears import, duties & unloads.",
    },
    "DPU": {
        "name": "Delivered at Place Unloaded",
        "mode": "any",
        "rule": "Seller arranges carriage, bears transit & discharge risk, and unloads/discharges at destination; buyer clears import & duties.",
    },
    "DDP": {
        "name": "Delivered Duty Paid",
        "mode": "any",
        "rule": "Seller bears all carriage, transit risk, import customs clearance & duties to destination ready for unloading; buyer unloads.",
    },
    "EXW": {
        "name": "Ex Works",
        "mode": "any",
        "rule": "Seller places product at buyer's disposal at depot/tank; buyer arranges loading, carrier, carriage & export/import clearance.",
    },
    "N/A": {
        "name": "Not applicable",
        "mode": "any",
        "rule": "Internal tank transfer, blend or bookout with no commercial delivery term.",
    },
}
UNITS = ["BBL", "KB", "MT", "CARS"]
UNIT_TYPES = ["VESSEL", "BARGE", "RAIL", "TRUCK", "TRANSFER"]
BLEND_STATUSES = ["potential", "template", "scheduled", "executed", "archived"]
BLEND_MODES = ["in_tank", "inline_out", "floating", "what_if"]
BLEND_UNITS = ["BBL", "KB", "MT", "CARS", "PCT"]
BLEND_SOURCE_KINDS = ["TANK", "HEEL", "VESSEL", "BARGE", "RAIL", "TRUCK", "TRANSFER", "COUNTERPARTY_AVG", "BLEND", "ADHOC"]
FINAL_REPORT = "Final inspection report"
INSPECTOR_UPDATE = "Inspector update"
DOC_TYPES = ["Recap", "Nomination/T4", INSPECTOR_UPDATE, FINAL_REPORT, "COA", "NOR/SOF", "BOL", "COQ", "Invoice",
             "Month-End Gauge", "Reconciliation", "Other"]

PRE_GAUGE_STAGES = ("Booked", "Planned", "Nominated")
PHYSICAL_TYPES = ("VESSEL", "BARGE", "RAIL", "TANK TRANSFER")

TANK_SEED = [
    # id, grade, gross, net, min_circ, rate_in, rate_out, rate_strip
    ("30-1", "LSFO", 28470, 27800, 6000, 7500, 5000, 1500),
    ("30-2", "LSFO", 28418, 27800, 6000, 7500, 5000, 1500),
    ("100-14", "HSFO", 94741, 92000, 16200, 24000, 7500, 2500),
    ("100-16", "LSFO", 93815.51, 91000, 16200, 24000, 7500, 2500),
    ("200-3", "LSFO", 191749, 186500, 31700, 24000, 12000, 5000),
    ("200-7", "HSFO", 192116, 186500, 32600, 24000, 12000, 5000),
]

# One id per pipe-to-a-place at BOSTCO, named as SCADA names the pipe (BD1A = 16" line 1A to Barge Dock 1).
BOSTCO_CORRIDOR_IDS = (
    "BD1A", "BD1B", "BD2A", "BD2B", "BD3A", "BD3B",
    "SD1B_MAIN", "SD2A_MAIN", "SD12_SEG", "SD12_20",
    "SPINE_XFER", "RAIL_RC", "NO_LINE",
)

DELAY_CATEGORIES = (
    "terminal_qa",
    "corridor",
    "ullage",
    "physics",
    "counterparty",
    "weather",
    "other",
)

DELAY_CATEGORY_LABELS = {
    "terminal_qa": "Terminal Queue / QA Hold",
    "corridor": "Line, Dock or Stripper Wait",
    "ullage": "Tank Working-Ullage Domino",
    "physics": "Strip / Verify / Backload Physics",
    "counterparty": "Counterparty / Carrier Timing",
    "weather": "Weather / Fog / Channel Closure",
    "other": "Other Operational Delay",
}

TANK_LEASE_SEED = {
    "30-1": {
        "nominal_shell_bbl": 30000.0,
        "is_active_lease": 1,
        "mwc_usd": 22500.0,
        "lease_end": "2027-08-31",
        "notice_days": 120,
        "notice_deadline": "2027-05-03",
        "allowed_corridors": ["BD1A", "SD12_SEG", "RAIL_RC", "SPINE_XFER", "NO_LINE"],
    },
    "30-2": {
        "nominal_shell_bbl": 30000.0,
        "is_active_lease": 1,
        "mwc_usd": 22500.0,
        "lease_end": "2027-08-31",
        "notice_days": 120,
        "notice_deadline": "2027-05-03",
        "allowed_corridors": ["SD12_SEG", "BD1A", "BD1B", "SPINE_XFER"],
    },
    "100-14": {
        "nominal_shell_bbl": 100000.0,
        "is_active_lease": 1,
        "mwc_usd": 77576.05,
        "lease_end": "Month-to-Month",
        "notice_days": 25,
        "notice_deadline": "25d prior to month-end",
        "allowed_corridors": ["SD1B_MAIN", "SD2A_MAIN", "BD1B", "BD2A", "SPINE_XFER", "RAIL_RC"],  # HSFO: not the LSFO-only 1A
    },
    "100-16": {
        "nominal_shell_bbl": 100000.0,
        "is_active_lease": 1,
        "mwc_usd": 75000.0,
        "lease_end": "2027-08-31",
        "notice_days": 120,
        "notice_deadline": "2027-05-03",
        "allowed_corridors": ["BD1A", "BD1B", "SD12_SEG", "RAIL_RC", "SPINE_XFER"],
    },
    "200-3": {
        "nominal_shell_bbl": 200000.0,
        "is_active_lease": 1,
        "mwc_usd": 150000.0,
        "lease_end": "2027-08-31",
        "notice_days": 120,
        "notice_deadline": "2027-05-03",
        "allowed_corridors": ["BD1A", "BD1B", "SD12_SEG", "SD12_20", "SD1B_MAIN", "SPINE_XFER"],
    },
    "200-7": {
        "nominal_shell_bbl": 200000.0,
        "is_active_lease": 0,
        "mwc_usd": 0.0,
        "lease_end": "Exited",
        "notice_days": 0,
        "notice_deadline": "Exited",
        "allowed_corridors": ["BD2A", "BD3B", "BD1B", "SD12_20", "SD1B_MAIN", "SPINE_XFER"],
    },
}


def default_nominal_shell(gross_safe_fill: float) -> float:
    """Nominal contract shell capacity (bbl) inferred from gross safe fill when unset."""
    g = float(gross_safe_fill or 0.0)
    if g <= 0:
        return 0.0
    if g < 50_000:
        return 30_000.0
    if g < 150_000:
        return 100_000.0
    return 200_000.0


def default_critical_heel(gross_safe_fill: float, min_circ: float | None = None) -> float:
    """Default unpumpable critical-zone floor by shore tank capacity (~1k for 30k tanks, ~2k for 100k, ~3k for 200k)."""
    g = float(gross_safe_fill or 0.0)
    if g < 50_000:
        val = 1000.0
    elif g < 150_000:
        val = 2000.0
    else:
        val = 3000.0
    if min_circ is not None and float(min_circ) >= 0:
        val = min(val, float(min_circ))
    return val

LINKAGE_RE = re.compile(r"\d{6}FUO")
_LINKAGE_RUN = re.compile(r"(?:\d{6}FUO\s+)+\d{6}FUO")


def linkage_list(text) -> list[str]:
    """The linkage numbers in a movement's linkage text, in order, each once. A movement can have as many as it
    needs (one per grade, one for product in transit); they are kept as "048845FUO / 048846FUO". They may be
    typed one per line or with / , ; between them, and numbers with only spaces between them are split as well."""
    out = []
    for part in re.split(r"[/,;\n]+", str(text or "").upper()):
        part = part.strip()
        for one in part.split() if _LINKAGE_RUN.fullmatch(part) else [part]:
            if one and one not in out:
                out.append(one)
    return out

T4_RE = re.compile(r"KM[EI]-[A-Z]+-[A-Z ]+-\d{3}-[A-Z]{3}")
_T4_RUN = re.compile(rf"(?:{T4_RE.pattern}\s+)+{T4_RE.pattern}")


def t4_list(text) -> list[str]:
    """The T4 nomination numbers in a movement's T4 text, in order, each once. A movement can carry as many as it
    needs (for example one per tank, barge or grade); they are kept as "A / B / C". They may be typed one per line
    or with / , ; between them, and full T4 numbers with only spaces between them are split as well."""
    out = []
    for part in re.split(r"[/,;\n]+", str(text or "").upper()):
        part = part.strip()
        items = ([re.sub(r"\s+", " ", m).strip() for m in T4_RE.findall(part)]
                 if _T4_RUN.fullmatch(part) else [part])
        for one in items:
            if one and one not in out:
                out.append(one)
    return out


_NA_TOKEN = "\x00NA\x00"


def _split_multi_list(text) -> list[str]:
    """Split a multi-value enum field ("BOSTCO / HOFTI", "AMSPEC / NMK", or a list) in order, each once.
    Preserves the built-in "N/A" inspector token intact when splitting on slashes."""
    if isinstance(text, (list, tuple)):
        raw_items = text
    else:
        s = str(text or "").strip().upper()
        if not s:
            return []
        s = re.sub(r"\bN/A\b", _NA_TOKEN, s)
        raw_items = re.split(r"[/,;\n]+", s)
    out = []
    for item in raw_items:
        val = " ".join(str(item or "").replace(_NA_TOKEN, "N/A").upper().split())
        if val and val not in out:
            out.append(val)
    return out


def location_list(text) -> list[str]:
    """Locations on a movement, in order, each once (stored as "BOSTCO / HOFTI")."""
    return _split_multi_list(text)


def inspector_list(text) -> list[str]:
    """Inspection companies on a movement, in order, each once (stored as "AMSPEC / NMK")."""
    return _split_multi_list(text)


def has_location(movement_or_text, location: str) -> bool:
    """True when `location` is among the movement's locations."""
    raw = movement_or_text.get("location") if isinstance(movement_or_text, dict) else movement_or_text
    return location.strip().upper() in location_list(raw)


def has_inspector(movement_or_text, inspector: str) -> bool:
    """True when `inspector` is among the movement's inspectors."""
    raw = movement_or_text.get("inspector") if isinstance(movement_or_text, dict) else movement_or_text
    return inspector.strip().upper() in inspector_list(raw)


def primary_location(text, default: str = "BOSTCO") -> str:
    """First location on a movement (used where a single terminal code is required)."""
    items = location_list(text)
    return items[0] if items else default


TRADE_RE = re.compile(r"Z[PS]\d[\d.]*\d|(?<![\dA-Z.])3\d{7}(?!\d)")
TERM_RE = re.compile(r"^(Z[PS]\d+)\.(\d+)$")
# Spot deals are booked as an 8-digit deal number (the trader's "B* 33177410") and later show up
# as ZS/ZP + YYMM + that same number (ZS261133177410).
SPOT_TRADE_RE = re.compile(r"^(?:Z[PS]\d{4})?(3\d{7})$")


# The desk's API gravity conversion table (-14.9 to 90 API in steps of 0.1) is these three formulas, so any API
# gives the table's figure. static/js/convert.js has the same ones for the Adjustments tab.
WATER_LB_PER_GAL = 8.32828  # a US gallon of water at 60 F, weighed in air (NBS Circular 410)
LB_PER_MT = 2204.62125
GAL_PER_BBL = 42
API_MIN, API_MAX = -14.9, 90.0  # the range the table covers
TYPICAL_API = {"HSFO": 11.0}  # the API a metric ton is converted at until a leg is given its own
TYPICAL_API_OTHER = 20.0


def sg_from_api(api):
    """Specific gravity 60/60 F."""
    return 141.5 / (131.5 + float(api))


def api_from_sg(sg):
    return 141.5 / float(sg) - 131.5


def lb_per_gal(api):
    return sg_from_api(api) * WATER_LB_PER_GAL


def bbl_per_mt(api):
    """Barrels in a metric ton at an API gravity, to the four decimals a deal leg keeps: 6.7482 at 20 API."""
    return round(LB_PER_MT / (lb_per_gal(api) * GAL_PER_BBL), 4)


def default_bbl_per_unit(unit, grade):
    """Barrels in one KB, one rail car, or one metric ton, until a leg is given its own figure.

    An MT quantity is in single metric tons: 7,000 MT (7 kt) of LSFO is about 47 kb.
    Barrels per metric ton come from the API table at a typical API, until the leg's own API is typed in:
    * HSFO at 11 API, 6.3473 - in practice the 6.35 that Platts, CME and BP use for residual fuel oil.
    * Everything else at 20 API, 6.7482 - the contract API of the desk's low sulphur deals.
    A rail car of heavy fuel oil is limited by weight, not volume: about 194,000 lb in a 286,000 lb car, or 550-560 bbl.
    """
    if unit == "KB":
        return 1000.0
    if unit == "CARS":
        return 550.0
    if unit == "MT":
        return bbl_per_mt(TYPICAL_API.get(grade, TYPICAL_API_OTHER))
    return 1.0


def contract_bbl(qty, unit, grade=None, factor=None):
    """Barrels in a contract quantity: 7,000 MT of LSFO is 7,000 x 6.7482 = 47,237 bbl."""
    return float(qty) * float(factor or default_bbl_per_unit(unit, grade))


def grade_family(grade):
    """Tank grade bucket a commercial grade is stored in."""
    return "HSFO" if grade == "HSFO" else "LSFO"


def default_unit_type(movement_type: str | None) -> str:
    """Default delivery_units.unit_type for a movement's movement_type."""
    mt = (movement_type or "").strip().upper()
    if mt == "VESSEL":
        return "VESSEL"
    if mt == "RAIL":
        return "RAIL"
    if mt == "TRUCK":
        return "TRUCK"
    if mt == "TANK TRANSFER":
        return "TRANSFER"
    return "BARGE"


def trade_core(trade_number):
    """The 8-digit deal number inside a spot trade number, or None (term liftings have no such core)."""
    m = SPOT_TRADE_RE.match((trade_number or "").strip().upper())
    return m.group(1) if m else None


def parse_term(trade_number):
    """Split a term-contract trade number like ZS260619454.006 into (stem, lifting_no)."""
    if not trade_number:
        return None, None
    m = TERM_RE.match(trade_number.strip())
    if not m:
        return None, None
    return m.group(1), int(m.group(2))
