"""Seed importer for `Fuel Oil Schedule sample.xlsx` (Terminal sheet).

    .venv\\Scripts\\python.exe importer.py                 # import into the configured DB
    .venv\\Scripts\\python.exe importer.py --reset         # wipe movements/gauges first
    .venv\\Scripts\\python.exe importer.py --verify-only   # re-check balances vs Excel

The source workbook is opened read-only and never saved.
Cell conventions: yellow (FFFFFF00) tank cells -> planned_bbl, other tank cells -> actual_bbl,
orange (FFFFC000) Linkage cells -> stage Actualized, rows with hard-coded T:Y -> month-end gauges.
"""
from __future__ import annotations

import argparse
import re
import sys
import warnings
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
from openpyxl.utils.datetime import from_excel

from app import config, db, domain
from app.constants import (
    INSPECTORS, LINKAGE_RE, LOCATIONS, TANK_SEED, TRADE_RE, default_bbl_per_unit, parse_term,
)

DEFAULT_SOURCE = r"c:\Users\wroehr\Downloads\Fuel Oil Schedule sample.xlsx"
SHEET = "Terminal"
START_ROW = 291
YELLOW = "FFFFFF00"
ORANGE = "FFFFC000"
TOLERANCE = 0.01

COL = {k: i for i, k in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXY", start=1)}
TANK_COLS = ["M", "N", "O", "P", "Q", "R"]
BAL_COLS = ["T", "U", "V", "W", "X", "Y"]

OUR_ENTITIES = r"(?:gunvor|centalion)"
MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6, "JUL": 7, "AUG": 8,
    "SEP": 9, "SPT": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}
_MONTH = (r"(?:JAN(?:UARY)?|FEB(?:RUARY)?|MAR(?:CH)?|APR(?:IL)?|MAY|JUNE?|JULY?|AUG(?:UST)?"
          r"|SEPT?(?:EMBER)?|SPT|OCT(?:OBER)?|NOV(?:EMBER)?|DEC(?:EMBER)?)(?![A-Z])")
MONTH_WORD_RE = re.compile(rf"^{_MONTH}\.?$", re.I)
WINDOW_RE = re.compile(
    rf"\b({_MONTH})\.?\s*(\d{{1,2}})(?:ST|ND|RD|TH)?"
    rf"\s*(?:-|TO)\s*(?:({_MONTH})\.?\s*)?(\d{{1,2}})(?!\d)",
    re.I,
)
QTY_RE = re.compile(
    r"(?<![\w.\-])(\d+(?:[.,]\d+)?|\.\d+)(?:\s*-\s*(\d+(?:\.\d+)?))?\s*(KB|K\b|KT|KMT|MT|BBLS?)\b", re.I
)
UNIT_WORD_RE = re.compile(r"^(KB|KT|KMT|MT|BBLS?|CARS?)$", re.I)
CARS_RE = re.compile(r"(\d+)\s+(?:[A-Za-z]+\s+)?(?:rail)?cars\b|railcars\s*\((\d+)\)", re.I)
GRADE_RE = re.compile(r"\b(VLSFO|LSFO|LFSO|HSFO|CUTTERSTOCK)\b", re.I)
STOP_WORDS = {
    "load", "loads", "loading", "platts", "tank", "barge", "vessel", "term", "deal", "for", "into",
    "directly", "mt", "airy", "rocky", "hofti", "hoft", "bostco", "exact", "balance", "in", "transit",
    "lsfo", "hsfo", "vlsfo", "lfso", "cutterstock", "to", "from", "-", "&", "w/", "additional",
    "railcars", "cars", "inbound", "outbound", "rail",
}
CP_ALIASES = {
    "bunker1": "Bunker One", "bunker 1": "Bunker One", "bunker one": "Bunker One",
    "traf": "Trafigura", "grey rock": "Greyrock", "greyrock": "Greyrock",
    "century aluminu trading": "Century Aluminum", "stryker fuels": "Stryker",
}


# --------------------------------------------------------------------------- cell helpers

def fill_rgb(cell) -> str | None:
    f = cell.fill
    if f is None or f.fill_type is None:
        return None
    color = f.fgColor
    return color.rgb if color is not None and color.type == "rgb" else None


def text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    s = str(value).replace("\xa0", " ")
    lines = [ln.strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def to_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and 20000 < value < 80000:
        return from_excel(value).date()
    return None


def tidy_name(raw: str) -> str | None:
    raw = re.sub(r"\(.*?\)", " ", raw)
    tokens = raw.replace(",", " ").split()
    words = []
    for idx, w in enumerate(tokens):
        if w.lower().strip(".:") in STOP_WORDS or QTY_RE.fullmatch(w) or MONTH_WORD_RE.match(w):
            break
        if re.fullmatch(r"[\d\-./]+(KB|kb)?", w):
            nxt = tokens[idx + 1] if idx + 1 < len(tokens) else ""
            # keep short suffixes like "Bunker 1", stop at quantities like "45 KB"
            if not (words and re.fullmatch(r"\d{1,2}", w) and not UNIT_WORD_RE.match(nxt)):
                break
        words.append(w.strip(".:"))
    name = " ".join(words).strip(" -")
    if not name or not re.search(r"[A-Za-z]", name):
        return None
    if name.islower() or (name.isupper() and len(name.replace(" ", "")) > 4):
        name = " ".join(p if len(p) <= 3 and p.isupper() else p.capitalize() for p in name.split())
    return CP_ALIASES.get(name.lower(), name)


def find_qty(s: str):
    """Return (qty, unit, raw) from free text, preferring explicit volumes."""
    m = QTY_RE.search(s)
    if m:
        lo = float(m.group(1).replace(",", ""))
        hi = float(m.group(2)) if m.group(2) else None
        qty = (lo + hi) / 2 if hi else lo
        unit = m.group(3).upper()
        if unit in ("KB", "K"):
            if qty >= 1000:  # e.g. "47,250KB" is written in barrels
                return qty, "BBL", m.group(0)
            return qty, "KB", m.group(0)
        if unit.startswith("BBL"):
            return qty, "BBL", m.group(0)
        # KT / KMT / "7mt": desk shorthand for thousand metric tons
        return (qty * 1000 if qty < 1000 else qty), "MT", m.group(0)
    m = CARS_RE.search(s)
    if m:
        return float(m.group(1) or m.group(2)), "CARS", m.group(0)
    return None, None, None


def find_grade(s: str) -> str | None:
    m = GRADE_RE.search(s)
    if not m:
        return None
    g = m.group(1).upper()
    return "LSFO" if g == "LFSO" else g


# --------------------------------------------------------------------------- deal parsing

@dataclass
class Intent:
    side: str
    counterparty: str | None
    qty: float | None = None
    unit: str | None = None
    grade: str | None = None
    platts: bool = False
    raw: str = ""
    used: bool = False


def intents_from_description(desc: str) -> list[Intent]:
    out: list[Intent] = []
    for line in desc.splitlines():
        qty, unit, _ = find_qty(line)
        grade = find_grade(line)
        platts = "PLATTS" in line.upper()
        found: list[tuple[str, str | None]] = []
        body = re.sub(r"^\s*(rocky point|mt\.? airy|hofti?)\s*-\s*", "", line, flags=re.I)
        m_in = re.search(rf"^(.*?)\s+to\s+{OUR_ENTITIES}\b(.*)$", body, re.I)
        m_out = re.search(rf"\b{OUR_ENTITIES}\s+to\s+(.+)$", body, re.I)
        if m_in and m_in.group(1).strip():
            left = re.sub(r"^\s*(buy|purchase)\s+", "", m_in.group(1), flags=re.I)
            found.append(("BUY", tidy_name(left)))
            rest = re.match(r"\s*to\s+(.+)", m_in.group(2), re.I)
            if rest:
                found.append(("SELL", tidy_name(rest.group(1))))
        elif m_out:
            found.append(("SELL", tidy_name(m_out.group(1))))
        elif re.search(r"\bbuys?\b.*\bfrom\s+(\w+)", body, re.I):
            found.append(("BUY", tidy_name(re.search(r"\bfrom\s+(.+)$", body, re.I).group(1))))
        elif re.match(r"^\s*(buy|purchase)\b", body, re.I):
            rest = re.sub(r"^\s*(buy|purchase)\s*", "", body, flags=re.I)
            frm = re.search(r"\bfrom\s+(.+)$", rest, re.I)
            found.append(("BUY", tidy_name(frm.group(1) if frm else rest)))
        elif re.search(r"\b(sell|sale)\b", body, re.I):
            to = re.search(r"\bto\s+(.+)$", body, re.I)
            found.append(("SELL", tidy_name(to.group(1)) if to else None))
        for side, cp in found:
            out.append(Intent(side, cp, qty, unit, grade, platts, line))
    return out


@dataclass
class TradeRef:
    number: str | None
    side: str | None
    counterparty: str | None = None
    qty: float | None = None
    unit: str | None = None
    grade: str | None = None
    raw: str = ""
    side_inferred: bool = False


def trades_from_column(trade_text: str) -> list[TradeRef]:
    refs = []
    for line in trade_text.splitlines():
        numbers = TRADE_RE.findall(line)
        if not numbers:
            continue
        rest = line
        for n in numbers:
            rest = rest.replace(n, " ")
        rest = re.sub(r"\b3(?=\s)|^\s*3", " ", rest)
        rest = re.sub(r"[-:]", " ", rest)
        side_kw = None
        if re.search(r"\b(sell|sale)\b", rest, re.I):
            side_kw = "SELL"
        elif re.search(r"\b(buy|purchase)\b", rest, re.I):
            side_kw = "BUY"
        qty, unit, _ = find_qty(rest)
        grade = find_grade(rest)
        cleaned = re.sub(r"\b(buy|sell|sale|purchase|term|deal|exact|balance|to|load)\b", " ", rest, flags=re.I)
        cleaned = QTY_RE.sub(" ", cleaned)
        cleaned = GRADE_RE.sub(" ", cleaned)
        cp = tidy_name(cleaned)
        for n in numbers:
            side = "BUY" if n.startswith("ZP") else "SELL" if n.startswith("ZS") else side_kw
            refs.append(TradeRef(n.rstrip("."), side, cp, qty, unit, grade, line))
    return refs


def _cp_match(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    a, b = a.lower(), b.lower()
    return a.startswith(b[:4]) or b.startswith(a[:4])


def build_deals(trade_text: str, desc: str, mtype: str, incoterm: str | None,
                fallback_grade: str | None) -> list[dict]:
    refs = trades_from_column(trade_text)
    intents = intents_from_description(desc)

    if not refs:
        upper = trade_text.upper()
        if mtype == "TANK TRANSFER" and (upper.startswith("X") or "INTERNAL" in upper or not trade_text):
            if not intents:
                qty, unit, _ = find_qty(desc)
                return [_deal("INTERNAL", None, None, qty, unit, find_grade(desc) or fallback_grade,
                              "N/A", False, "Internal tank transfer")]
        if intents:
            refs = [TradeRef(None, it.side) for it in intents]
        elif re.search(r"\bBUY\b", upper):
            refs = [TradeRef(None, "BUY")]
        elif re.search(r"\b(SELL|SALE)\b", upper):
            refs = [TradeRef(None, "SELL")]
        else:
            return []

    # Unknown-side numbers (bare 3xxxxxxx): use description lines in order
    for i, ref in enumerate(refs):
        if ref.side is None:
            if len(refs) == len(intents):
                ref.side = intents[i].side
            else:
                free = [it for it in intents if not any(r.side == it.side for r in refs if r is not ref)]
                ref.side = (free[0].side if free else "BUY")
                ref.side_inferred = True

    # Pair trades with description intents: counterparty match first, then order per side.
    pairs: list[tuple[TradeRef, Intent | None]] = []
    for ref in refs:
        match = next((it for it in intents if not it.used and it.side == ref.side
                      and _cp_match(it.counterparty, ref.counterparty)), None)
        pairs.append((ref, match))
        if match:
            match.used = True
    for idx, (ref, match) in enumerate(pairs):
        if match is None and not ref.counterparty:
            match = next((it for it in intents if not it.used and it.side == ref.side), None)
            if match:
                match.used = True
                pairs[idx] = (ref, match)
    for idx, (ref, match) in enumerate(pairs):
        if match is None:
            match = next((it for it in intents if not it.used and it.side == ref.side), None)
            if match and match.counterparty and ref.counterparty and not _cp_match(match.counterparty, ref.counterparty):
                match = None
            if match:
                match.used = True
                pairs[idx] = (ref, match)

    # One trade, one description line: trust the trade # for side, the text for the rest.
    if len(pairs) == 1 and pairs[0][1] is None:
        if len(intents) == 1:
            pairs[0] = (pairs[0][0], intents[0])
        elif not intents and pairs[0][0].qty is None:
            qty, unit, _ = find_qty(desc)
            pairs[0][0].qty, pairs[0][0].unit = qty, unit

    deals = []
    for ref, it in pairs:
        cp = ref.counterparty or (it.counterparty if it else None)
        qty, unit = (ref.qty, ref.unit) if ref.qty is not None else ((it.qty, it.unit) if it else (None, None))
        grade = ref.grade or (it.grade if it else None) or fallback_grade
        platts = bool(it and it.platts)
        notes = []
        if ref.side_inferred:
            notes.append("Side inferred from sheet text — verify")
        if it and it.raw:
            notes.append(f"Sheet: {it.raw}")
        deals.append(_deal(ref.side, ref.number, cp, qty, unit, grade, incoterm, platts, "; ".join(notes) or None))
    return deals


def _deal(side, number, cp, qty, unit, grade, incoterm, platts, notes) -> dict:
    unit = unit or ("BBL" if qty is not None else "KB")
    stem, lifting = parse_term(number)
    return {
        "side": side,
        "trade_number": number,
        "counterparty": cp,
        "grade": grade,
        "incoterm": incoterm if side != "INTERNAL" else "N/A",
        "contract_qty": qty,
        "contract_unit": unit,
        "est_bbl_per_unit": default_bbl_per_unit(unit, grade),
        "is_platts_window": 1 if platts else 0,
        "term_stem": stem,
        "term_lifting_no": lifting,
        "notes": notes,
    }


# --------------------------------------------------------------------------- movement mapping

def map_type(b: str, f: str, c: str, h: str) -> str:
    v = b.upper().strip()
    if "BOOKOUT" in h.upper() or (v == "N/A" and "BOOKOUT" in (h + f).upper()):
        return "BOOKOUT"
    if v in ("VESSEL", "SHIP", "TT/VESSEL"):
        return "VESSEL"
    if v == "BARGE":
        return "BARGE"
    if v == "RAIL":
        return "RAIL"
    if v in ("TT", "TANK TRANSFER", "PIPELINE", "TRANSFER"):
        return "TANK TRANSFER"
    for hint in (f.upper(), c.upper()):
        if "RAIL" in hint:
            return "RAIL"
        if "PTO" in hint or "TRANSFER" in hint:
            return "TANK TRANSFER"
        if "BARGE" in hint or "KIRBY" in hint:
            return "BARGE"
    return "VESSEL"


def map_location(h: str, c: str, f: str, has_legs: bool) -> tuple[str, str | None]:
    note = None
    found = []
    for line in h.upper().splitlines():
        line = line.replace(".", "").strip()
        line = {"HOFT": "HOFTI"}.get(line, line)
        if line in LOCATIONS:
            found.append(line)
    if len(found) > 1:
        note = "Sheet location: " + " / ".join(found)
    if found:
        if has_legs and "BOSTCO" in found:
            return "BOSTCO", note
        return found[0], note
    hint = (c + " " + f).upper().replace(".", "")
    if "BOOKOUT" in hint:
        return "BOOKOUT", None
    if not has_legs:
        for key, loc in (("ROCKY POINT", "ROCKY POINT"), ("MT AIRY", "MT AIRY"), ("HOFT", "HOFTI"),
                         ("FREEPORT", "FREEPORT")):
            if key in hint:
                return loc, None
    return "BOSTCO", None


def map_inspector(j: str) -> tuple[str | None, str | None]:
    if not j:
        return None, None
    lines = [ln.strip().upper() for ln in j.splitlines() if ln.strip()]
    first = lines[0]
    note = f"Sheet inspector: {' / '.join(lines)}" if len(lines) > 1 else None
    if first in INSPECTORS:
        return first, note
    return None, f"Sheet inspector: {j.strip()}"


def parse_window(desc: str, move_date: date) -> tuple[str | None, str | None]:
    m = WINDOW_RE.search(desc)
    if not m:
        return None, None
    m1 = MONTHS[m.group(1).upper()[:3]]
    m2 = MONTHS[m.group(3).upper()[:3]] if m.group(3) else m1
    best = None
    for year in (move_date.year - 1, move_date.year, move_date.year + 1):
        try:
            s = date(year, m1, int(m.group(2)))
            e = date(year if m2 >= m1 else year + 1, m2, int(m.group(4)))
        except ValueError:
            return None, None
        if e < s:
            continue
        score = abs((s - move_date).days)
        if best is None or score < best[0]:
            best = (score, s, e)
    if best is None or best[0] > 60:
        return None, None
    return best[1].isoformat(), best[2].isoformat()


def clean_t4(e: str) -> str | None:
    if not e:
        return None
    lines = [ln.strip() for ln in e.splitlines() if ln.strip()]
    lines = [ln for ln in lines if ln.upper() not in ("N/A", "X", "BUY/SELL")]
    return " / ".join(lines) or None


def clean_linkage(i: str) -> str | None:
    found = LINKAGE_RE.findall(i or "")
    return " / ".join(dict.fromkeys(found)) or None


# --------------------------------------------------------------------------- workbook reading

@dataclass
class SheetData:
    movements: list[dict] = field(default_factory=list)
    gauges: list[dict] = field(default_factory=list)
    excel_eod: dict[date, dict[str, float]] = field(default_factory=dict)
    excel_eod_row: dict[date, int] = field(default_factory=dict)
    formula_notes: list[str] = field(default_factory=list)
    tank_ids: list[str] = field(default_factory=list)


def read_workbook(source: Path, start_row: int = START_ROW) -> SheetData:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb_f = openpyxl.load_workbook(source, data_only=False)
        wb_v = openpyxl.load_workbook(source, data_only=True)
    ws, wv = wb_f[SHEET], wb_v[SHEET]
    data = SheetData()
    data.tank_ids = [text(ws.cell(5, COL[c]).value) for c in TANK_COLS]
    if data.tank_ids != [text(ws.cell(5, COL[c]).value) for c in BAL_COLS]:
        raise ValueError("Tank headers in M:R and T:Y do not line up")

    prev_row = None
    for r in range(start_row, ws.max_row + 1):
        d = to_date(wv.cell(r, COL["A"]).value)
        if d is None:
            continue
        t_formula = ws.cell(r, COL["T"]).value
        balances = {}
        for tid, c in zip(data.tank_ids, BAL_COLS):
            v = wv.cell(r, COL[c]).value
            balances[tid] = float(v) if isinstance(v, (int, float)) else None
        if all(v is not None for v in balances.values()):
            data.excel_eod[d] = balances
            data.excel_eod_row[d] = r

        # Formula-chain irregularities (e.g. =T309+M311 skipping row 310)
        if isinstance(t_formula, str) and t_formula.startswith("=") and prev_row is not None:
            for c in BAL_COLS:
                f = ws.cell(r, COL[c]).value
                if isinstance(f, str):
                    m = re.fullmatch(rf"={c}(\d+)\+[A-Z]+{r}", f.replace("$", ""))
                    if m and int(m.group(1)) != prev_row:
                        data.formula_notes.append(f"{c}{r} is {f} (expected {c}{prev_row}+...)")
        prev_row = r

        is_gauge = isinstance(t_formula, (int, float))
        if is_gauge:
            note_bits = [text(ws.cell(r, COL["C"]).value)]
            if clean_linkage(text(ws.cell(r, COL["I"]).value)):
                note_bits.append("Linkage " + clean_linkage(text(ws.cell(r, COL["I"]).value)))
            if text(ws.cell(r, COL["J"]).value):
                note_bits.append(text(ws.cell(r, COL["J"]).value))
            note = f"Excel row {r}: " + "; ".join(b for b in note_bits if b)
            for tid, c in zip(data.tank_ids, BAL_COLS):
                data.gauges.append({"gauge_date": d.isoformat(), "tank_id": tid,
                                    "gauged_bbl": float(ws.cell(r, COL[c]).value), "notes": note})
            continue

        cells = {k: text(ws.cell(r, COL[k]).value) for k in "BCDEFGHIJKL"}
        legs = []
        for tid, c in zip(data.tank_ids, TANK_COLS):
            raw = ws.cell(r, COL[c]).value
            val = wv.cell(r, COL[c]).value
            if not isinstance(val, (int, float)) or val == 0:
                continue
            planned = fill_rgb(ws.cell(r, COL[c])) == YELLOW
            note = f"Excel formula {raw}" if isinstance(raw, str) and raw.startswith("=") else None
            legs.append({"tank_id": tid, "planned_bbl": float(val),
                         "actual_bbl": None if planned else float(val), "notes": note})
        if not legs and not any(cells.values()):
            continue
        data.movements.append(_movement_from_row(r, d, cells, legs, fill_rgb(ws.cell(r, COL["I"]))))
    return data


def _movement_from_row(r: int, d: date, cells: dict, legs: list[dict], linkage_fill: str | None) -> dict:
    b, c, dcol, e, f, g, h, i, j, k, l = (cells[x] for x in "BCDEFGHIJKL")
    mtype = map_type(b, f, c, h)
    location, loc_note = map_location(h, c, f, bool(legs))
    if mtype == "BOOKOUT":
        location = "BOOKOUT"
    inspector, insp_note = map_inspector(j)
    linkage = clean_linkage(i)
    t4 = clean_t4(e)
    transport = " / ".join(f.splitlines()) or None
    incoterm = g.upper() if g.upper() in ("FOB", "DAP", "CIF", "N/A") else None
    leg_grades = {domain_grade(leg["tank_id"]) for leg in legs}
    fallback_grade = leg_grades.pop() if len(leg_grades) == 1 else None
    deals = build_deals(dcol, c, mtype, incoterm, fallback_grade)

    has_planned = any(leg["actual_bbl"] is None for leg in legs)
    has_actual = any(leg["actual_bbl"] is not None for leg in legs)
    nominated = (bool(transport) and transport.upper() != "TBN" and bool(inspector)
                 and (bool(t4) or location != "BOSTCO"))
    if linkage and linkage_fill == ORANGE:
        stage = "Actualized"
    elif has_actual and not has_planned:
        stage = "Gauged"
    elif nominated:
        stage = "Nominated"
    elif has_planned:
        stage = "Planned"
    else:
        stage = "Booked"

    ws_, we_ = parse_window(c, d)
    notes = [f"Imported from Excel row {r}"]
    for extra in (loc_note, insp_note):
        if extra:
            notes.append(extra)
    if dcol and not deals:
        notes.append(f"Sheet trade #: {dcol}")
    # The inspector file # (K) and demurrage (L) columns are no longer tracked; anything in them is kept as a note.
    if k:
        notes.append(f"Inspector file #: {k}")
    if l:
        notes.append(f"Sheet demurrage: {l}")
    return {
        "row": r,
        "move_date": d.isoformat(),
        "window_start": ws_,
        "window_end": we_,
        "stage": stage,
        "movement_type": mtype,
        "location": location,
        "description": c or None,
        "transport": transport,
        "t4_number": t4,
        "linkage": linkage,
        "inspector": inspector,
        "notes": "\n".join(notes),
        "deals": deals,
        "legs": legs,
    }


_TANK_GRADES = {t[0]: t[1] for t in TANK_SEED}


def domain_grade(tank_id: str) -> str | None:
    return _TANK_GRADES.get(tank_id)


# --------------------------------------------------------------------------- DB writes

def backfill_term_counterparties(movements: list[dict]) -> None:
    known: dict[str, str] = {}
    for m in movements:
        for d in m["deals"]:
            if d["term_stem"] and d["counterparty"]:
                known.setdefault(d["term_stem"], d["counterparty"])
    for m in movements:
        for d in m["deals"]:
            if d["term_stem"] and not d["counterparty"] and d["term_stem"] in known:
                d["counterparty"] = known[d["term_stem"]]


def write_to_db(conn, data: SheetData, source: Path) -> dict:
    backfill_term_counterparties(data.movements)
    counters: dict[str, int] = {}
    with conn:
        for g in data.gauges:
            conn.execute(
                "INSERT INTO gauges (gauge_date, tank_id, gauged_bbl, notes) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(gauge_date, tank_id) DO UPDATE SET gauged_bbl = excluded.gauged_bbl, notes = excluded.notes",
                (g["gauge_date"], g["tank_id"], g["gauged_bbl"], g["notes"]),
            )
        for order, m in enumerate(data.movements):
            d = date.fromisoformat(m["move_date"])
            key = f"{d:%y%m}"
            counters[key] = counters.get(key, 0) + 1
            code = f"FO-{key}-{counters[key]:03d}"
            cur = conn.execute(
                """INSERT INTO movements (move_code, move_date, window_start, window_end, stage, is_potential,
                       movement_type, location, description, transport, t4_number, linkage, inspector,
                       notes, sort_order)
                   VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (code, m["move_date"], m["window_start"], m["window_end"], m["stage"], m["movement_type"],
                 m["location"], m["description"], m["transport"], m["t4_number"], m["linkage"],
                 m["inspector"], m["notes"], order),
            )
            mid = cur.lastrowid
            for dl in m["deals"]:
                conn.execute(
                    """INSERT INTO deal_legs (movement_id, side, trade_number, counterparty, grade, incoterm,
                           contract_qty, contract_unit, est_bbl_per_unit, is_platts_window, term_stem,
                           term_lifting_no, notes)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (mid, dl["side"], dl["trade_number"], dl["counterparty"], dl["grade"], dl["incoterm"],
                     dl["contract_qty"], dl["contract_unit"], dl["est_bbl_per_unit"], dl["is_platts_window"],
                     dl["term_stem"], dl["term_lifting_no"], dl["notes"]),
                )
            for leg in m["legs"]:
                conn.execute(
                    "INSERT INTO tank_legs (movement_id, tank_id, planned_bbl, actual_bbl, notes) VALUES (?, ?, ?, ?, ?)",
                    (mid, leg["tank_id"], leg["planned_bbl"], leg["actual_bbl"], leg["notes"]),
                )
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('seed_import', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f"{source.name} rows {START_ROW}+ imported {datetime.now():%Y-%m-%d %H:%M}",),
        )
    return {"movements": len(data.movements), "gauges": len(data.gauges)}


# --------------------------------------------------------------------------- verification

def verify(conn, data: SheetData, tolerance: float = TOLERANCE) -> list[str]:
    ds = domain.load(conn)
    last = max(data.excel_eod)
    proj = domain.project(ds, last, include_potential=True)
    problems = []
    for d in sorted(data.excel_eod):
        for tid in data.tank_ids:
            expected = data.excel_eod[d][tid]
            got = proj.balance(d, tid)
            if abs(got - expected) > tolerance:
                problems.append(
                    f"{d} {tid}: tracker {got:,.2f} vs Excel {expected:,.2f} (row {data.excel_eod_row[d]})"
                )
    return problems


def gauge_variances(conn) -> list[str]:
    ds = domain.load(conn)
    if not ds.gauges:
        return []
    last = max(domain.parse_date(g["gauge_date"]) for g in ds.gauges)
    proj = domain.project(ds, last)
    lines = []
    for g in ds.gauges:
        d = domain.parse_date(g["gauge_date"])
        prior = proj.prior_book.get((d, g["tank_id"]))
        if prior is not None and d > proj.start:
            lines.append(f"{d} {g['tank_id']:>6}: gauge {g['gauged_bbl']:>12,.2f}  book {prior:>12,.2f}  "
                         f"variance {g['gauged_bbl'] - prior:>+10,.2f}")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default=DEFAULT_SOURCE)
    ap.add_argument("--db", help="Target SQLite path (defaults to configured live DB)")
    ap.add_argument("--reset", action="store_true", help="Delete existing movements and gauges first")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    source = Path(args.source)
    if not source.exists():
        print(f"Source workbook not found: {source}", file=sys.stderr)
        return 2
    target = Path(args.db) if args.db else Path(config.load_settings()["db_path"])
    data = read_workbook(source)
    conn = db.connect(target)
    db.init_db(conn)
    try:
        if not args.verify_only:
            existing = conn.execute("SELECT COUNT(*) FROM movements").fetchone()[0]
            if existing and not args.reset:
                print(f"{target} already has {existing} movements. Use --reset to re-import.", file=sys.stderr)
                return 3
            if args.reset:
                with conn:
                    conn.execute("DELETE FROM movements")
                    conn.execute("DELETE FROM gauges")
            counts = write_to_db(conn, data, source)
            print(f"Imported {counts['movements']} movements and {counts['gauges']} gauge readings into {target}")
            stages: dict[str, int] = {}
            for m in data.movements:
                stages[m["stage"]] = stages.get(m["stage"], 0) + 1
            print("Stages: " + ", ".join(f"{k} {v}" for k, v in stages.items()))

        for note in data.formula_notes:
            print(f"Note: Excel formula irregularity {note}")
        problems = verify(conn, data)
        days = len(data.excel_eod)
        if problems:
            print(f"BALANCE CHECK FAILED: {len(problems)} mismatches across {days} days")
            for p in problems[:50]:
                print("  " + p)
            return 1
        print(f"Balance check OK: {days} days x {len(data.tank_ids)} tanks match Excel T:Y within {TOLERANCE} bbl")
        if not args.quiet:
            for line in gauge_variances(conn):
                print("  " + line)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
