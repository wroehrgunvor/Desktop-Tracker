"""Certificates of analysis (COA / COQ): the specs a tank's latest certificate gives, and how current it is.

Reading is best-effort: labs lay their certificates out differently, so whatever is found in the file's
text is only ever a proposal that the user checks before it is saved. Nothing in this module writes.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .constants import INSPECTORS
from .domain import effective_bbl, parse_date

MAX_SPECS = 60
COA_DOC_TYPES = ("COA", "COQ")


# --------------------------------------------------------------------------- what a certificate reports

def _viscosity_key(line: str) -> str:
    """Viscosity is quoted at a temperature; the temperature decides which spec it is."""
    if re.search(r"\b50\s*(?:°|deg\.?)?\s*C\b|\b122\s*(?:°|deg\.?)?\s*F\b", line, re.I):
        return "visc50"
    if re.search(r"\b40\s*(?:°|deg\.?)?\s*C\b|\b10[04]\s*(?:°|deg\.?)?\s*F\b", line, re.I):
        return "visc40"
    if re.search(r"\b100\s*(?:°|deg\.?)?\s*C\b|\b21[02]\s*(?:°|deg\.?)?\s*F\b", line, re.I):
        return "visc100"
    return "visc"


# key: (label, usual unit, plausible range). The order is the order specs are shown in.
SPECS = {
    "api": ("API gravity", "°API", (-5, 70)),
    "sg": ("Specific gravity", "", (0.6, 1.3)),
    "density": ("Density @ 15°C", "kg/m³", (0.6, 1300)),
    "visc50": ("Viscosity @ 50°C", "cSt", (0.3, 100000)),
    "visc40": ("Viscosity @ 40°C", "cSt", (0.3, 100000)),
    "visc100": ("Viscosity @ 100°C", "cSt", (0.3, 100000)),
    "visc": ("Viscosity", "cSt", (0.3, 100000)),
    "sulfur": ("Sulfur", "wt%", (0, 10)),
    "flash": ("Flash point", "", (-40, 700)),
    "pour": ("Pour point", "", (-80, 200)),
    "water": ("Water", "vol%", (0, 100)),
    "bsw": ("BS&W", "vol%", (0, 100)),
    "sediment": ("Sediment", "wt%", (0, 10)),
    "ash": ("Ash", "wt%", (0, 10)),
    "carbon": ("Carbon residue", "wt%", (0, 40)),
    "asphaltenes": ("Asphaltenes", "wt%", (0, 40)),
    "vanadium": ("Vanadium", "mg/kg", (0, 3000)),
    "sodium": ("Sodium", "mg/kg", (0, 3000)),
    "alsi": ("Aluminium + silicon", "mg/kg", (0, 3000)),
    "aluminium": ("Aluminium", "mg/kg", (0, 3000)),
    "silicon": ("Silicon", "mg/kg", (0, 3000)),
    "calcium": ("Calcium", "mg/kg", (0, 3000)),
    "zinc": ("Zinc", "mg/kg", (0, 3000)),
    "phosphorus": ("Phosphorus", "mg/kg", (0, 3000)),
    "nickel": ("Nickel", "mg/kg", (0, 3000)),
    "iron": ("Iron", "mg/kg", (0, 3000)),
    "h2s": ("H2S", "ppm", (0, 5000)),
    "tan": ("Acid number", "mg KOH/g", (0, 30)),
    "ccai": ("CCAI", "", (700, 1000)),
}
CATALOG = [{"key": k, "label": label, "unit": unit} for k, (label, unit, _) in SPECS.items()]
_LABEL_TO_KEY = {label.lower(): k for k, (label, _, _) in SPECS.items()}

# How each spec is named on a certificate, most specific first (H2S before sulfur, BS&W before water...).
_NAMES = [
    ("h2s", r"hydrogen\s+sul(?:f|ph)ide|\bH2S\b"),
    ("bsw", r"\bBS\s*&\s*W\b|sediment\s*(?:and|&)\s*water|water\s*(?:and|&)\s*sediment"),
    ("alsi", r"alumin(?:i)?um\s*(?:\+|plus|and|&)\s*silicon|\bAl\s*\+\s*Si\b"),
    ("sg", r"\b(?:specific|relative)\s+(?:gravity|density)\b|\bsp\.?\s*gr\b\.?"),
    ("api", r"\bAPI\s*(?:gravity|grav\b\.?|@|at\s+60)|\bgravity\s*,?\s*API\b|°\s*API\b"),
    ("density", r"\bdensity\b"),
    ("visc", r"\bviscosity\b|\bvisc\b\.?"),
    ("sulfur", r"\bsul(?:f|ph)ur\b"),
    ("flash", r"\bflash\s*point\b|\bflash\b(?=.*\b(?:PMCC|COC|closed|open)\b)"),
    ("pour", r"\bpour\s*point\b"),
    ("sediment", r"\bsediment\b|\bTS[PEA]\b"),
    ("water", r"\bwater\b"),
    ("ash", r"\bash\b"),
    ("carbon", r"carbon\s+residue|\bMCR\b|\bCCR\b|\bconradson\b"),
    ("asphaltenes", r"\basphaltenes?\b"),
    ("vanadium", r"\bvanadium\b"),
    ("sodium", r"\bsodium\b"),
    ("aluminium", r"\balumin(?:i)?um\b"),
    ("silicon", r"\bsilicon\b"),
    ("calcium", r"\bcalcium\b"),
    ("zinc", r"\bzinc\b"),
    ("phosphorus", r"\bphosphorus\b"),
    ("nickel", r"\bnickel\b"),
    ("iron", r"\biron\b"),
    ("tan", r"\bacid\s+number\b|\bTAN\b"),
    ("ccai", r"\bCCAI\b"),
]
_NAME_RES = [(key, re.compile(pattern, re.I)) for key, pattern in _NAMES]
# Lines that mention a spec word but are about something else (quantity reports talk about free water).
_NOT_A_SPEC = re.compile(r"free\s+water|water\s*cut|fresh\s*water|sea\s*water|ballast|water\s+measurements|"
                         r"low\s+sul(?:f|ph)ur\s+fuel|high\s+sul(?:f|ph)ur\s+fuel|sul(?:f|ph)ur\s+cap", re.I)

_UNITS = [
    (r"mg\s*KOH\s*/\s*g", "mg KOH/g"),
    (r"mg\s*/\s*kg", "mg/kg"),
    (r"\bw?ppm\b", "ppm"),
    (r"\bcSt\b|mm[2²]\s*/\s*s", "cSt"),
    (r"kg\s*/\s*m[3³]", "kg/m³"),
    (r"kg\s*/\s*l\b|g\s*/\s*ml|g\s*/\s*cm[3³]", "kg/L"),
    (r"%\s*\(?\s*(?:m/m|mass|wt|w/w)|\b(?:wt|mass|m/m|w/w)\.?\s*%", "wt%"),
    (r"%\s*\(?\s*(?:v/v|vol)|\bvol\.?\s*%", "vol%"),
    (r"°\s*C\b|\bdeg\.?\s*C\b", "°C"),
    (r"°\s*F\b|\bdeg\.?\s*F\b", "°F"),
]
_UNIT_RES = [(re.compile(pattern, re.I), unit) for pattern, unit in _UNITS]

# The temperature a test was run at ("@ 50 °C", "60/60 F") is neither the result nor its unit.
_TEST_TEMPS = [
    re.compile(r"(?:@|\bat)\s*\d+(?:\.\d+)?\s*(?:°|deg\.?|degrees)?\s*[CF]\b", re.I),
    re.compile(r"\b\d{1,3}\s*/\s*\d{1,3}\s*(?:°?\s*[CF]\b)?", re.I),
]
# Other numbers on a result line that are not the result: test methods, limits, symbols.
# A limit written "0.50 max" is removed before one written "max 0.50", so that the result which follows
# "0.50 max" in the next column is not mistaken for a "max <number>" limit.
_NOISE = _TEST_TEMPS + [
    re.compile(r"\b(?:ASTM|ISO|IP|EN|UOP|IEC|DIN|GOST|API\s+MPMS)\b[\s\-:]*[A-Z]{0,2}\s*\d+(?:[\-/.:]\d+)*[a-z]?", re.I),
    re.compile(r"\bD\s?-?\d{2,5}(?:[\-/]\d+)?[a-z]?\b"),
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:°|deg\.?)\s*[CF]\b", re.I),
    re.compile(r"[<>≤≥]?\s*-?\d[\d,]*\.?\d*\s*(?:max|min)(?:imum)?\b\.?", re.I),
    re.compile(r"\b(?:max|min)(?:imum)?\b\.?\s*:?\s*[<>≤≥]?\s*-?\d[\d,]*\.?\d*", re.I),
    re.compile(r"\([^()\d]*[A-Za-z][^()]{0,10}\)"),   # (T), (S), (Na), (Al+Si), (H2S), (PMCC)
    re.compile(r"\bH2S\b|mm2\s*/\s*s|kg\s*/\s*m3|g\s*/\s*cm3", re.I),
]
_NUMBER = re.compile(r"(?<![\w.])([<>≤≥]?\s*-?\d[\d,]*\.?\d*)(?![\d/]|\.\d)")


def _strip_noise(text: str) -> str:
    for pattern in _NOISE:
        text = pattern.sub(" ", text)
    return text


def _unit_in(text: str) -> str | None:
    for pattern in _TEST_TEMPS:
        text = pattern.sub(" ", text)
    for pattern, unit in _UNIT_RES:
        if pattern.search(text):
            return unit
    return None


def _numbers(text: str, bounds) -> list[str]:
    """Result-like numbers in a piece of text that are plausible for the spec, as written (keeps < and >)."""
    out = []
    for match in _NUMBER.finditer(_strip_noise(text)):
        raw = re.sub(r"\s+", "", match.group(1)).replace("≤", "<").replace("≥", ">").rstrip(",.")
        try:
            number = float(raw.lstrip("<>").replace(",", ""))
        except ValueError:
            continue
        if bounds[0] <= number <= bounds[1]:
            out.append(raw.replace(",", "") if re.fullmatch(r"[<>]?-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw) else raw)
    return out


def _spec_on(line: str):
    """(key, where the name ends) for the first spec this line names, or None."""
    if _NOT_A_SPEC.search(line):
        return None
    for key, pattern in _NAME_RES:
        match = pattern.search(line)
        if match:
            return (_viscosity_key(line) if key == "visc" else key), match.end()
    return None


def read_specs(text: str) -> list[dict]:
    """Specs found in a certificate's text. Handles "name ... result" on one line and one cell per line."""
    lines = [line.strip() for line in text.splitlines()]
    found: dict[str, dict] = {}
    for i, line in enumerate(lines):
        if not line or len(line) > 220:
            continue
        hit = _spec_on(line)
        if not hit:
            continue
        key, name_end = hit
        if key in found:
            continue
        bounds = SPECS[key][2]
        unit = _unit_in(line)
        values = _numbers(line[name_end:], bounds)
        value = values[-1] if values else None  # the result is normally the last column
        if value is None:
            # One cell per line: the result follows, after any method / unit / "typical" cells.
            seen = 0
            for nxt in lines[i + 1:i + 9]:
                if not nxt:
                    continue
                seen += 1
                if seen > 5 or _spec_on(nxt):
                    break
                unit = unit or _unit_in(nxt)
                values = _numbers(nxt, bounds)
                if values and not re.search(r"[A-Za-z]{4,}", _strip_noise(nxt)):
                    value = values[0]
                    break
            if value is not None and unit is None:
                # the unit cell often comes right after the result
                after = [x for x in lines[i + 1:i + 9] if x]
                for nxt in after[:seen + 1]:
                    unit = unit or _unit_in(nxt)
        if value is None:
            continue
        label, default_unit, _ = SPECS[key]
        if key == "density" and unit in (None, "kg/m³", "kg/L"):
            unit = "kg/L" if float(value.lstrip("<>")) < 2 else "kg/m³"
        if key in ("api", "sg", "ccai"):
            unit = default_unit
        found[key] = {"key": key, "label": label, "value": value, "unit": unit if unit is not None else default_unit}
    return [found[k] for k in SPECS if k in found]


# --------------------------------------------------------------------------- date, tank, lab

_MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
_DATE_RES = [
    ("ymd", re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")),
    ("dmy_word", re.compile(r"(?<!\d)(\d{1,2})[\s\-/.]{0,3}([A-Za-z]{3,9})\.?[\s\-/.,]{0,3}(\d{4}|\d{2})(?!\d)")),
    ("mdy_word", re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})(?!\d)")),
    ("mdy", re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})(?!\d)")),
]
_DATE_LABELS = [
    ("sample date", re.compile(r"sampl\w*\s*(?:date|on\b|drawn|taken)|date\s*(?:of\s*)?(?:sampl\w*|drawn|taken)|"
                               r"drawn\s*on|date\s*drawn", re.I)),
    ("analysis date", re.compile(r"(?:analy[sz]\w*|test\w*|completed)\s*date|date\s*(?:of\s*)?(?:analy\w*|test\w*)|"
                                 r"date\s*(?:completed|tested|analy[sz]ed)", re.I)),
    ("report date", re.compile(r"(?:report|issue\w*|certificate)\s*date|date\s*(?:of\s*)?(?:report|issue)|\bdated?\b", re.I)),
]


def _year(text: str) -> int:
    year = int(text)
    return year + 2000 if year < 100 else year


def _dates_in(text: str, today: date) -> list[tuple[int, date]]:
    """(position, date) for every plausible date written in the text. Numeric dates are read US-style (m/d/y)."""
    out = []
    for kind, pattern in _DATE_RES:
        for m in pattern.finditer(text):
            try:
                if kind == "ymd":
                    found = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                elif kind == "dmy_word":
                    found = date(_year(m.group(3)), _MONTHS[m.group(2)[:3].upper()], int(m.group(1)))
                elif kind == "mdy_word":
                    found = date(int(m.group(3)), _MONTHS[m.group(1)[:3].upper()], int(m.group(2)))
                else:
                    month, day = int(m.group(1)), int(m.group(2))
                    if month > 12:
                        month, day = day, month
                    found = date(_year(m.group(3)), month, day)
            except (KeyError, ValueError):
                continue
            if today - timedelta(days=5 * 366) <= found <= today + timedelta(days=7):
                out.append((m.start(), found))
    return sorted(out)


def find_sample_date(text: str, today: date) -> tuple[date | None, str | None]:
    """The date the certificate speaks for: when sampled if it says, else analysed, else reported."""
    dates = _dates_in(text, today)
    if not dates:
        return None, None
    for source, pattern in _DATE_LABELS:
        for label in pattern.finditer(text):
            near = [d for pos, d in dates if label.end() <= pos <= label.end() + 90]
            if near:
                return near[0], source
    return None, None


def find_tank(filename: str, text: str, tank_ids: list[str]) -> str | None:
    """The one tank the certificate is about; None when it names none, or several equally."""
    def count(where: str, tank_id: str) -> int:
        return len(re.findall(r"(?<![\w.\-/])" + re.escape(tank_id) + r"(?![\w\-/]|\.\d)", where))

    for where in (filename, text):
        counts = {t: count(where, t) for t in tank_ids}
        best = max(counts.values(), default=0)
        if best:
            top = [t for t, n in counts.items() if n == best]
            return top[0] if len(top) == 1 else None
    return None


_LABS = [name for name in INSPECTORS if name != "N/A"] + ["SAYBOLT", "BUREAU VERITAS", "COTECNA", "OILTEST"]


def find_lab(text: str, sender: str = "") -> str | None:
    """The lab or inspector that issued it: from the sender's address if it is an email, else the first one named."""
    address = sender.upper()
    for name in _LABS:
        if name.replace(" ", "") in address:
            return name
    head = text[:6000].upper()
    hits = [(m.start(), name) for name in _LABS for m in [re.search(r"\b" + name.replace(" ", r"\s*") + r"\b", head)] if m]
    return min(hits)[1] if hits else None


def propose(filename: str, text: str, tank_ids: list[str], today: date, sent=None, sender: str = "") -> dict:
    """Everything that could be read from a certificate, for the user to check. Nothing is written."""
    sample_date, source = find_sample_date(text, today)
    if sample_date is None and sent is not None:
        sample_date, source = sent.date(), "the email's date"
    return {
        "tank_id": find_tank(filename, text, tank_ids),
        "sample_date": sample_date.isoformat() if sample_date else None,
        "date_source": source,
        "lab": find_lab(text, sender),
        "specs": read_specs(text),
        "text_found": len(text.strip()) > 40,
    }


# --------------------------------------------------------------------------- saving, and how current it is

def clean_specs(raw) -> list[dict]:
    """Specs as typed in the review dialog -> what is stored. Raises ValueError with a message for the user."""
    if not isinstance(raw, list):
        raise ValueError("Specs must be a list")
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each spec needs a name and a value")
        label = " ".join(str(item.get("label") or "").split())[:60]
        value = " ".join(str(item.get("value") if item.get("value") is not None else "").split())[:40]
        unit = " ".join(str(item.get("unit") or "").split())[:20]
        if not label and not value:
            continue  # an empty row in the dialog
        if not label:
            raise ValueError(f"Name the spec that has the value {value}")
        if not value:
            raise ValueError(f"Enter a value for {label}, or remove the row")
        key = item.get("key") if item.get("key") in SPECS and SPECS[item["key"]][0].lower() == label.lower() else None
        key = key or _LABEL_TO_KEY.get(label.lower()) or "x_" + re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
        if key in seen:
            raise ValueError(f"{label} is listed twice")
        seen.add(key)
        out.append({"key": key, "label": SPECS[key][0] if key in SPECS else label, "value": value, "unit": unit})
    if len(out) > MAX_SPECS:
        raise ValueError(f"At most {MAX_SPECS} specs per certificate")
    order = {k: i for i, k in enumerate(SPECS)}
    return sorted(out, key=lambda s: order.get(s["key"], len(order)))


def received_since(ds, tank_id: str, sample_date: str, today: date) -> dict:
    """Product that has come into the tank after the certificate's date: the reason a COA goes out of date."""
    start = parse_date(sample_date)
    moves, total = [], 0.0
    for m in ds.movements.values():
        day = parse_date(m["move_date"])
        if m["is_potential"] or not (start < day <= today):
            continue  # a "potential" movement has not happened and may never
        bbl = sum(effective_bbl(leg) for leg in ds.legs.get(m["id"], []) if leg["tank_id"] == tank_id)
        if bbl > 0:
            total += bbl
            moves.append({"movement_id": m["id"], "move_code": m["move_code"], "move_date": m["move_date"],
                          "description": (m.get("description") or "").split("\n")[0], "bbl": bbl})
    return {"bbl": total, "count": len(moves), "movements": moves}
