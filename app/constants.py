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
INCOTERMS = ["FOB", "DAP", "CIF", "N/A"]
UNITS = ["BBL", "KB", "MT", "CARS"]
FINAL_REPORT = "Final inspection report"
INSPECTOR_UPDATE = "Inspector update"
DOC_TYPES = ["Recap", "Nomination/T4", INSPECTOR_UPDATE, FINAL_REPORT, "COA", "NOR/SOF", "BOL", "COQ", "Invoice",
             "Other"]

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

LINKAGE_RE = re.compile(r"\d{6}FUO")
T4_RE = re.compile(r"KM[EI]-[A-Z]+-[A-Z ]+-\d{3}-[A-Z]{3}")
TRADE_RE = re.compile(r"Z[PS]\d[\d.]*\d|(?<![\dA-Z.])3\d{7}(?!\d)")
TERM_RE = re.compile(r"^(Z[PS]\d+)\.(\d+)$")
# Spot deals are booked as an 8-digit deal number (the trader's "B* 33177410") and later show up
# as ZS/ZP + YYMM + that same number (ZS261133177410).
SPOT_TRADE_RE = re.compile(r"^(?:Z[PS]\d{4})?(3\d{7})$")


# MT quantities are entered in thousands of metric tons, the way they are said on the desk ("7 mt"), as KB is for barrels.
UNIT_SCALE = {"MT": 1000.0}


def default_bbl_per_unit(unit, grade):
    """Barrels in one KB, one rail car, or one metric ton, until a leg is given its own figure.

    Barrels per metric ton is 6.2898 / density (kg/l at 15 C):
    * HSFO 6.35 - the Platts and CME conversion for fuel oil, i.e. the 0.991 maximum density of RMG 380.
    * Low sulphur 6.65 - Platts prices 0.5% marine fuel at 6.35 as well, but that is its maximum density;
      material actually delivered averages about 0.95 (6.62) and is often lighter.
    A rail car of heavy fuel oil is limited by weight, not volume: about 194,000 lb in a 286,000 lb car, or 550-560 bbl.
    """
    if unit == "KB":
        return 1000.0
    if unit == "CARS":
        return 550.0
    if unit == "MT":
        return 6.35 if grade == "HSFO" else 6.65
    return 1.0


def contract_bbl(qty, unit, grade=None, factor=None):
    """Barrels in a contract quantity: 7 MT of LSFO is 7 x 1,000 x 6.65 = 46,550 bbl."""
    return float(qty) * UNIT_SCALE.get(unit, 1.0) * float(factor or default_bbl_per_unit(unit, grade))


def grade_family(grade):
    """Tank grade bucket a commercial grade is stored in."""
    return "HSFO" if grade == "HSFO" else "LSFO"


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
