"""Work out what an incoming email or PDF would change on the schedule.

Three kinds of document are understood, as a saved email (with or without a PDF attached) or as the
PDF on its own:

* a deal recap (broker confirm or a trader's forwarded recap)  -> a new Booked movement, or the
  differences against the movement that already carries the deal
* a Transport4 (T4) nomination                                  -> T4 #, planned tank legs, inspector,
  stage Nominated
* an inspector's update / final report                          -> the day the oil actually moved and,
  from the report PDF, the gauged barrels in and out of each tank (the actuals), stage Gauged

Nothing in this module writes to the database. ``propose`` returns a Proposal whose changes each carry
the operations that would apply them; api.py shows the proposal and applies only what the user ticks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from . import domain, vault
from .constants import (
    FINAL_REPORT, INCOTERMS, INSPECTOR_UPDATE, PRE_GAUGE_STAGES, T4_RE, TRADE_RE, contract_bbl,
    has_location, inspector_list, location_list, t4_list, trade_core,
)
from .mailread import Message

KIND_LABELS = {"recap": "Deal recap", "t4": "T4 nomination", "inspector": "Inspector update / report"}
OUR_NAMES = re.compile(r"GUNVOR|CENTALION", re.I)
OUR_DOMAINS = ("gunvorgroup.com", "centalion.com")
UNIT_WORDS = {"KB": "kb", "BBL": "bbl", "MT": "mt", "CARS": "cars"}

MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}


# --------------------------------------------------------------------------- small helpers

def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _num(text) -> float | None:
    try:
        return float(str(text).replace(",", "").strip())
    except ValueError:
        return None


def _mk(year, month, day) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except (TypeError, ValueError):
        return None


def _year(text) -> int:
    y = int(text)
    return y + 2000 if y < 100 else y


def fmt_day(d) -> str:
    d = domain.parse_date(d)
    return f"{d.day} {d:%b}" if d else ""


def fmt_window(a, b) -> str:
    a, b = domain.parse_date(a), domain.parse_date(b)
    if not a:
        return ""
    if not b or a == b:
        return fmt_day(a)
    if (a.year, a.month) == (b.year, b.month):
        return f"{a.day}–{b.day} {a:%b}"
    return f"{fmt_day(a)} – {fmt_day(b)}"


def fmt_qty(qty, unit) -> str:
    if qty is None:
        return ""
    number = f"{qty:,.0f}" if float(qty).is_integer() else f"{qty:,.2f}".rstrip("0").rstrip(".")
    return f"{number} {UNIT_WORDS.get(unit, (unit or '').lower())}".strip()


def fmt_bbl(value, signed=False) -> str:
    if value is None:
        return ""
    sign = ("+" if value > 0 else "−" if value < 0 else "") if signed else ""
    body = f"{abs(value):,.2f}".rstrip("0").rstrip(".") if abs(value) % 1 else f"{abs(value):,.0f}"
    return f"{sign}{body} bbl"


def _noun(msg: Message) -> str:
    """What to call the file in messages: an email, or a PDF / text file dropped on its own."""
    return "email" if msg.is_mail else "document"


def _sentence(parts) -> str:
    text = ", ".join(parts)
    return text[:1].upper() + text[1:]


def movement_label(m: dict) -> str:
    first = ((m.get("description") or "").strip().split("\n") or [""])[0]
    return " · ".join(x for x in (m["move_code"], fmt_day(m["move_date"]), first[:70]) if x)


# --------------------------------------------------------------------------- proposal objects

@dataclass
class Change:
    id: str
    label: str
    before: str | None
    after: str
    checked: bool = True
    fixed: bool = False            # part of creating a new movement; cannot be unticked
    ops: list = field(default_factory=list)

    def public(self) -> dict:
        return {"id": self.id, "label": self.label, "from": self.before, "to": self.after,
                "checked": self.checked, "fixed": self.fixed}


@dataclass
class Proposal:
    kind: str
    doc_type: str | None = None
    facts: list = field(default_factory=list)
    mode: str = "choose"           # existing | new | choose
    movement_id: int | None = None
    reason: str = ""
    candidates: list = field(default_factory=list)
    allow_new: bool = False
    new_movement: dict | None = None
    changes: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    milestones: dict = field(default_factory=dict)

    def fact(self, label, value) -> None:
        if value not in (None, ""):
            self.facts.append({"label": label, "value": str(value)})


def _candidate(m: dict, reason: str) -> dict:
    return {"movement_id": m["id"], "move_code": m["move_code"], "move_date": m["move_date"],
            "label": movement_label(m), "reason": reason}


# --------------------------------------------------------------------------- dates in free text

_SEP = r"\s*(?:-|–|—|to|thru|through)\s*"
_WORD = r"([A-Za-z]{3,9})\.?"
_WINDOW_PATTERNS = [
    # 12 Nov - 17 Nov, 2026
    (re.compile(rf"(\d{{1,2}})\s*{_WORD}(?:,?\s*(\d{{4}}))?{_SEP}(\d{{1,2}})\s*{_WORD},?\s*(\d{{4}})?"),
     lambda g: ((g[0], g[1], g[2] or g[5]), (g[3], g[4], g[5]))),
    # 12-17 Nov 2026
    (re.compile(rf"(\d{{1,2}}){_SEP}(\d{{1,2}})\s+{_WORD},?\s*(\d{{4}})?"),
     lambda g: ((g[0], g[2], g[3]), (g[1], g[2], g[3]))),
    # Nov 12-17, 2026
    (re.compile(rf"{_WORD}\s+(\d{{1,2}}){_SEP}(\d{{1,2}})(?!\d),?\s*(\d{{4}})?"),
     lambda g: ((g[1], g[0], g[3]), (g[2], g[0], g[3]))),
    # 11/12 - 11/17  or  11/12/2026 - 11/17/2026 (US month/day)
    (re.compile(rf"(\d{{1,2}})/(\d{{1,2}})(?:/(\d{{2,4}}))?{_SEP}(\d{{1,2}})/(\d{{1,2}})(?:/(\d{{2,4}}))?"),
     lambda g: ((g[1], g[0], g[2] or g[5]), (g[4], g[3], g[5]))),
    # single day: 12 Nov 2026 / Nov 12, 2026 / 11/12/2026
    (re.compile(rf"(\d{{1,2}})\s*{_WORD},?\s*(\d{{4}})?"), lambda g: ((g[0], g[1], g[2]), None)),
    (re.compile(rf"{_WORD}\s+(\d{{1,2}})(?!\d),?\s*(\d{{4}})?"), lambda g: ((g[1], g[0], g[2]), None)),
    (re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2,4})"), lambda g: ((g[1], g[0], g[2]), None)),
]


def _month_no(token) -> int | None:
    token = str(token)
    if token.isdigit():
        return int(token) if 1 <= int(token) <= 12 else None
    return MONTHS.get(token[:3].upper())


def parse_window(text: str, default_year: int) -> tuple[date, date] | None:
    """A laycan such as '12 Nov - 17 Nov, 2026', '12-17 Nov' or 'Nov 12-17, 2026' -> (start, end)."""
    for pattern, build in _WINDOW_PATTERNS:
        for match in pattern.finditer(text or ""):
            first, second = build(match.groups())
            dates = []
            for part in (first, second):
                if part is None:
                    continue
                day, month, year = part
                month = _month_no(month)
                dates.append(_mk(_year(year) if year else default_year, month, day) if month else None)
            if not dates or any(d is None for d in dates):
                continue
            start, end = dates[0], dates[-1]
            if end < start:
                end = _mk(end.year + 1, end.month, end.day) or end
            if (end - start).days <= 120:
                return start, end
    return None


# --------------------------------------------------------------------------- deal recap

RECAP_LABELS = {
    "DATE": "date", "DEAL DATE": "date", "TRADE DATE": "date",
    "BC#": "ref", "BC REF": "ref", "BROKER REF": "ref",
    "SELLER": "seller", "BUYER": "buyer",
    "PRODUCT": "product", "GRADE": "product",
    "QUANTITY": "quantity", "VOLUME": "quantity", "QTY": "quantity",
    "TOLERANCE": "tolerance",
    "TERMS": "terms", "INCOTERM": "terms", "INCOTERMS": "terms", "INCOTERMS 2020": "terms",
    "INCOTERM 2020": "terms", "DELIVERY TERMS": "terms", "TRADE TERMS": "terms", "SHIPPING TERMS": "terms",
    "DELIVERY BASIS": "terms",
    "LOCATION": "location", "TERMINAL": "terminal",
    "LAYCAN": "laycan", "DELIVERY": "laycan", "DELIVERY WINDOW": "laycan", "DELIVERY DATES": "laycan",
    "PUBLIC DOCK": "public_dock",
    "PRICING": "pricing", "PRICE": "pricing", "PRICING BASIS": "pricing", "PRICING DIFFERENTIAL": "pricing",
    "PRICING DATES": "pricing_dates",
    "QUANTITY DETERMINATION": "qty_basis", "QUALITY DETERMINATION": "quality", "QUALITY": "quality",
    "CREDIT": "credit", "PAYMENT TERMS": "payment", "PAYMENT": "payment",
    "GT&CS": "gtc", "NOTES": "notes", "SPECIFICATIONS": "notes",
    "SELLER COMMISSION": "commission", "BUYER COMMISSION": "commission",
}
_LABEL_ALT = "|".join(re.escape(label) for label in sorted(RECAP_LABELS, key=len, reverse=True))
_COLON_RE = re.compile(rf"^({_LABEL_ALT})\s*:\s*(\S.*)$", re.I)          # "Quantity: 9 railcars"
_INLINE_RE = re.compile(rf"^({_LABEL_ALT})\s+(\S.*)$")                    # "QUANTITY 20,000 BBL" (PDF text)
_SELLER_BUYER_RE = re.compile(r"^SELLER\s+(?!COMMISSION)(.+?)\s+BUYER\s+(.+)$")
_QTY_RE = re.compile(
    r"^[~≈\s]*(\d[\d,]*(?:\.\d+)?)\s*"
    r"(k\s?bbls?|m\s?bbls?|kb|mb|bbls?|barrels?|kts?|mts?|metric\s+tons?|rail\s*cars?|cars?)?(?![A-Za-z])", re.I)
_APPROX_BBL_RE = re.compile(r"[~≈]\s*(\d[\d,]*(?:\.\d+)?)\s*(?:bbls?|barrels?)", re.I)
_DEAL_DATE_RE = re.compile(r"^(\d{1,2})-([A-Za-z]{3})-(\d{2,4})\b")
_DEAL_NO_RE = re.compile(r"(?m)^\s*B\s*\*\s*#?:?\s*(3\d{7})\b")
_FROM_LINE_RE = re.compile(r"(?m)^\s*From:\s*(.*?)<\s*([^<>\s]+@[^<>\s]+?)\s*>")
_SUFFIX_RE = re.compile(
    r"\b(L\.?L\.?C|INC|INCORPORATED|CORP|CORPORATION|COMPANY|CO|LTD|LIMITED|L\.?P|S\.?A|B\.?V|GMBH|PLC)\b\.?", re.I)

LOCATION_PATTERNS = [
    (r"\bBOSTCO\b", "BOSTCO"), (r"\bHFOTCO\b|\bHOFTI\b", "HOFTI"), (r"\bM(?:OUN)?T\.?\s*AIRY\b", "MT AIRY"),
    (r"\bFREEPORT\b", "FREEPORT"), (r"\bROCKY\s*POINT\b", "ROCKY POINT"),
]
GRADE_PATTERNS = [
    (r"\bVLSFO\b", "VLSFO"), (r"\bHSFO\b|HIGH\s+SULPH?UR", "HSFO"),
    (r"\bLSFO\b|\bLSSR\b|LOW\s+SULPH?UR", "LSFO"), (r"CUTTER", "CUTTERSTOCK"),
]


def recap_fields(text: str) -> dict[str, list[list[str]]]:
    """Label -> every value found for it, in order. Handles the three layouts the desk receives:
    one cell per line (label, then its value lines), 'Label: value', and 'LABEL value' (PDF text)."""
    out: dict[str, list[list[str]]] = {}
    current = None
    for raw in (text or "").split("\n"):
        line = raw.strip()
        if not line:
            continue
        bare = line.rstrip(":").strip().upper()
        if bare in RECAP_LABELS:
            current = []
            out.setdefault(RECAP_LABELS[bare], []).append(current)
            continue
        both = _SELLER_BUYER_RE.match(line)
        if both:
            out.setdefault("seller", []).append([both.group(1).strip()])
            out.setdefault("buyer", []).append([both.group(2).strip()])
            current = None
            continue
        match = _COLON_RE.match(line) or _INLINE_RE.match(line)
        if match:
            out.setdefault(RECAP_LABELS[match.group(1).upper()], []).append([match.group(2).strip()])
            current = None
            continue
        if current is not None and len(current) < 8:
            current.append(line)
    return out


@dataclass
class Recap:
    trade: str | None = None
    ref: str | None = None
    deal_date: date | None = None
    seller: str | None = None
    buyer: str | None = None
    side: str | None = None
    counterparty: str | None = None
    counterparty_legal: str | None = None
    product: str | None = None
    grade: str | None = None
    qty: float | None = None
    unit: str | None = None
    bbl_per_unit: float | None = None
    qty_text: str | None = None
    incoterm: str | None = None
    location: str | None = None
    location_text: str | None = None
    window_start: date | None = None
    window_end: date | None = None

    @property
    def bbl(self) -> float | None:
        if self.qty is None or not self.unit:
            return None
        return contract_bbl(self.qty, self.unit, self.grade, self.bbl_per_unit)

    @property
    def found(self) -> int:
        return sum(1 for v in (self.qty, self.product, self.window_start, self.counterparty or self.side,
                               self.incoterm) if v)


def _first(fields, key, test=lambda value: True):
    for lines in fields.get(key, []):
        if lines and test(lines):
            return lines
    return None


def parse_quantity(text: str):
    """'20,000 BBL' -> (20, 'KB', None);  '7,000 MT' or '7 kt' -> (7000, 'MT', None);  '9 railcars(~4725bbl)' -> (9, 'CARS', 525)."""
    match = _QTY_RE.match(text or "")
    if not match:
        return None
    number = _num(match.group(1))
    unit = re.sub(r"\s+", "", (match.group(2) or "").upper())
    if number is None or number <= 0:
        return None
    if "CAR" in unit:
        approx = _APPROX_BBL_RE.search(text)
        per_car = round(_num(approx.group(1)) / number, 2) if approx and _num(approx.group(1)) else None
        return number, "CARS", per_car
    if unit.startswith(("KB", "MB")):
        return number, "KB", None
    if unit.startswith("KT"):  # a kiloton is 1,000 metric tons
        return number * 1000, "MT", None
    if unit.startswith("M"):  # MT, MTS, METRICTONS
        return number, "MT", None
    if unit.startswith(("BBL", "BARREL")) or not unit:
        if number >= 1000:
            return round(number / 1000, 4), "KB", None
        return (number, "BBL", None) if unit else None
    return None


def short_counterparty(legal: str, known) -> str:
    """'Shell Trading US Company' -> 'Shell' when the desk already uses that name; else drop LLC / Inc."""
    target = _norm(legal)
    matches = [k for k in known if len(_norm(k)) >= 2 and target.startswith(_norm(k))]
    if matches:
        return max(matches, key=lambda k: len(_norm(k)))
    cleaned = " ".join(_SUFFIX_RE.sub("", legal.replace(",", " ")).split())
    return cleaned or legal.strip()


def _counterparty_from_senders(msg: Message, known) -> str | None:
    """A recap typed into an email has no SELLER / BUYER block; the other side is whoever sent it."""
    addresses = [address for _, address in _FROM_LINE_RE.findall(msg.body)]
    if msg.sender_email:
        addresses.append(msg.sender_email)
    for address in addresses:
        domain_name = address.rsplit("@", 1)[-1].lower()
        if domain_name.endswith(OUR_DOMAINS):
            continue
        label = _norm(domain_name.split(".")[0])
        matches = [k for k in known if len(_norm(k)) >= 4 and _norm(k) in label]
        if matches:
            return max(matches, key=lambda k: len(_norm(k)))
    return None


_COMMERCIAL_INCOTERMS = tuple(c for c in INCOTERMS if c != "N/A")
_INCOTERM_CODE_RE = re.compile(r"\b(" + "|".join(_COMMERCIAL_INCOTERMS) + r")\b", re.I)
_INCOTERM_PHRASES = (
    (r"\bC\s*&\s*F\b|\bCNF\b", "CFR"),
    (r"\b(?:DAT|DEQ)\b", "DPU"),
    (r"\b(?:DES|DAF|DDU)\b", "DAP"),
    (r"\bDELIVERED\s+AT\s+PLACE\s+UNLOADED\b|\bDELIVERED\s+AT\s+TERMINAL\b", "DPU"),
    (r"\bDELIVERED\s+DUTY\s+PAID\b", "DDP"),
    (r"\bDELIVERED\s+AT\s+PLACE\b", "DAP"),
    (r"\bCOST[,\s]+INSURANCE\s+(?:AND|&)\s+FREIGHT\b", "CIF"),
    (r"\bCOST\s+(?:AND|&)\s+FREIGHT\b", "CFR"),
    (r"\bCARRIAGE\s+(?:AND|&)\s+INSURANCE\s+PAID(?:\s+TO)?\b", "CIP"),
    (r"\bCARRIAGE\s+PAID\s+TO\b", "CPT"),
    (r"\bFREE\s+ALONGSIDE(?:\s+SHIP)?\b", "FAS"),
    (r"\bFREE\s+ON\s+BOARD\b", "FOB"),
    (r"\bFREE\s+CARRIER\b", "FCA"),
    (r"\bEX[\s-]+(?:WORKS|WAREHOUSE|TANK)\b", "EXW"),
)


def parse_incoterm(text: str, extra=()) -> str | None:
    """Read an Incoterm from a recap's Terms / Delivery line (code, full title, or common oil shorthand)."""
    raw = (text or "").strip()
    if not raw:
        return None
    for code in sorted((str(x).strip().upper() for x in extra if x), key=len, reverse=True):
        if code and re.search(rf"(?<![A-Z0-9]){re.escape(code)}(?![A-Z0-9])", raw, re.I):
            return code
    hit = _INCOTERM_CODE_RE.search(raw)
    if hit:
        return hit.group(1).upper()
    for pattern, mapped in _INCOTERM_PHRASES:
        if re.search(pattern, raw, re.I):
            return mapped
    return None


def parse_recap(msg: Message, known_counterparties=(), today: date | None = None, added_incoterms=()) -> Recap:
    today = today or date.today()
    year = msg.sent.year if msg.sent else today.year
    fields = recap_fields(msg.body)
    for attachment in msg.attachments:
        for key, values in recap_fields(attachment.text()).items():
            fields.setdefault(key, []).extend(values)
    r = Recap()

    number = _DEAL_NO_RE.search(msg.body)
    if number:
        r.trade = number.group(1)
    else:  # a trade number typed above the forwarded recap; for a PDF, one put in the file name
        head = re.split(r"(?m)^\s*From:", msg.body, maxsplit=1)[0] if msg.is_mail else msg.subject
        found = TRADE_RE.search(head.upper())
        if found:
            r.trade = found.group(0).rstrip(".")

    ref = _first(fields, "ref", lambda v: re.fullmatch(r"[A-Z0-9-]{6,}", v[0].upper()) is not None)
    r.ref = ref[0] if ref else None
    deal_date = _first(fields, "date", lambda v: _DEAL_DATE_RE.match(v[0]) is not None)
    if deal_date:
        day, month, yr = _DEAL_DATE_RE.match(deal_date[0]).groups()
        r.deal_date = _mk(_year(yr), _month_no(month) or 0, day)

    seller, buyer = _first(fields, "seller"), _first(fields, "buyer")
    r.seller, r.buyer = (seller[0] if seller else None), (buyer[0] if buyer else None)
    we_sell = bool(r.seller and OUR_NAMES.search(r.seller))
    we_buy = bool(r.buyer and OUR_NAMES.search(r.buyer))
    if we_sell and r.buyer and not we_buy:
        r.side, r.counterparty_legal = "SELL", r.buyer
    elif we_buy and r.seller and not we_sell:
        r.side, r.counterparty_legal = "BUY", r.seller
    if not r.side:
        subject = msg.subject.upper()
        if re.search(r"\b(GUNVOR|CENTALION)\s+(BUYS?|BOUGHT|PURCHASE[SD]?)\b", subject):
            r.side = "BUY"
        elif re.search(r"\b(GUNVOR|CENTALION)\s+(SELLS?|SOLD)\b", subject):
            r.side = "SELL"
        elif re.search(r"\bSELLER\s+CONFIRM", subject):
            r.side = "SELL"
        elif re.search(r"\bBUYER\s+CONFIRM", subject):
            r.side = "BUY"
    if r.counterparty_legal:
        r.counterparty = short_counterparty(r.counterparty_legal, known_counterparties)
    else:
        r.counterparty = _counterparty_from_senders(msg, known_counterparties)

    product = _first(fields, "product")
    if product:
        r.product = " ".join(product[:2]) if len(product[0]) < 3 else product[0]
        for pattern, grade in GRADE_PATTERNS:
            if re.search(pattern, r.product.upper()):
                r.grade = grade
                break

    # The first QUANTITY is the volume; a second one on broker recaps is the measurement basis.
    for lines in fields.get("quantity", []):
        parsed = parse_quantity(" ".join(lines[:2]))
        if parsed:
            r.qty, r.unit, r.bbl_per_unit = parsed
            r.qty_text = " ".join(lines[:2])
            break

    for lines in fields.get("terms", []):
        inco = parse_incoterm(" ".join(lines[:2]), added_incoterms)
        if inco:
            r.incoterm = inco
            break

    for key in ("terminal", "location"):
        for lines in fields.get(key, []):
            text = " ".join(lines[:2])
            r.location_text = r.location_text or text
            for pattern, location in LOCATION_PATTERNS:
                if not r.location and re.search(pattern, text.upper()):
                    r.location, r.location_text = location, text
    for lines in fields.get("laycan", []):
        window = parse_window(" ".join(lines[:2]), year)
        if window:
            r.window_start, r.window_end = window
            break
    # Recaps often combine Incoterm and named place on one line ("DELIVERY: CFR BOSTCO" or "TERMS: FCA Houston").
    if not r.incoterm:
        for key in ("laycan", "terminal", "location"):
            for lines in fields.get(key, []):
                text = " ".join(lines[:2])
                if key == "laycan" and parse_window(text, year):
                    continue
                inco = parse_incoterm(text, added_incoterms)
                if inco:
                    r.incoterm = inco
                    break
            if r.incoterm:
                break
    if not r.location:
        for key in ("terms", "laycan"):
            for lines in fields.get(key, []):
                text = " ".join(lines[:2])
                for pattern, location in LOCATION_PATTERNS:
                    if re.search(pattern, text.upper()):
                        r.location = location
                        r.location_text = r.location_text or text
                        break
                if r.location:
                    break
            if r.location:
                break
    return r


def _same_trade(a, b) -> bool:
    a, b = (a or "").strip().upper(), (b or "").strip().upper()
    if not a or not b:
        return False
    return a == b or (trade_core(a) is not None and trade_core(a) == trade_core(b))


def _same_party(a, b) -> bool:
    a, b = _norm(a), _norm(b)
    return bool(a and b) and (a == b or a.startswith(b) or b.startswith(a))


def _recap_matches(ds, r: Recap, reference: date):
    """(strong, likely): movements already carrying this deal, by trade number or by its shape."""
    strong, likely = [], []
    for m in ds.movements.values():
        deals = ds.deals.get(m["id"], [])
        if r.trade and any(_same_trade(d.get("trade_number"), r.trade) for d in deals):
            strong.append(_candidate(m, f"Trade # {r.trade} is already on {m['move_code']}"))
            continue
        if not (r.side and r.counterparty):
            continue
        best = None
        day = domain.parse_date(m["move_date"])
        for d in deals:
            if d["side"] != r.side or not _same_party(d.get("counterparty"), r.counterparty):
                continue
            if r.trade and d.get("trade_number"):
                continue  # that leg is a different, already numbered deal
            score, why = 2, [f"{r.side.lower()} · {d['counterparty']}"]
            leg_bbl = domain.deal_bbl(d)
            if leg_bbl and r.bbl:
                if abs(leg_bbl - r.bbl) <= 0.10 * r.bbl:
                    score += 2
                    why.append("same volume")
                else:
                    score -= 1
            if r.window_start:
                if not (r.window_start - timedelta(days=7) <= day <= (r.window_end or r.window_start) + timedelta(days=7)):
                    continue
                score += 2
                why.append("date fits the laycan")
            elif abs((day - reference).days) > 45:
                continue
            if r.grade and d.get("grade") == r.grade:
                score += 1
                why.append("same grade")
            if best is None or score > best[0]:
                best = (score, why)
        if best:
            likely.append({**_candidate(m, "Looks like this deal: " + ", ".join(best[1])), "score": best[0]})
    likely.sort(key=lambda c: -c["score"])
    return strong, likely


def _leg_note(r: Recap) -> str:
    bits = ["Recap" + (f" BC# {r.ref}" if r.ref else "")]
    if r.product and r.product.upper() != (r.grade or ""):
        bits.append(f"product {r.product}")
    return "; ".join(bits)


def _leg_fields(r: Recap) -> dict:
    values = {"side": r.side, "trade_number": r.trade, "counterparty": r.counterparty, "grade": r.grade,
              "incoterm": r.incoterm, "contract_qty": r.qty, "contract_unit": r.unit or "KB",
              "est_bbl_per_unit": r.bbl_per_unit, "notes": _leg_note(r)}
    return {k: v for k, v in values.items() if v is not None}


def _leg_sentence(r: Recap) -> str:
    who = f"{'from' if r.side == 'BUY' else 'to'} {r.counterparty}" if r.counterparty else ""
    bits = [(r.side or "").capitalize(), fmt_qty(r.qty, r.unit), r.grade or "", who]
    text = " ".join(b for b in bits if b)
    for extra in (r.incoterm, f"trade {r.trade}" if r.trade else None):
        if extra:
            text += f" · {extra}"
    return text


def _recap_description(r: Recap) -> str:
    us = "Centalion"
    parties = f"{r.counterparty or 'TBC'} to {us}" if r.side == "BUY" else f"{us} to {r.counterparty or 'TBC'}"
    qty = ""
    if r.qty is not None:
        number = f"{r.qty:g}"
        qty = {"KB": f"{number}kb", "MT": f"{number}mt", "CARS": f"- {number} Cars"}.get(r.unit, fmt_qty(r.qty, r.unit))
    product = r.product if r.product and len(r.product) <= 12 else (r.grade or "").replace("CUTTERSTOCK", "Cutterstock")
    window = ""
    if r.window_start:
        end = r.window_end or r.window_start
        window = (f"{r.window_start:%b} {r.window_start.day}-{end.day}" if r.window_start.month == end.month
                  else f"{r.window_start:%b} {r.window_start.day} - {end:%b} {end.day}")
    return " ".join(x for x in (parties, qty, product, window) if x)


def _recap_changes_existing(ds, m: dict, r: Recap, p: Proposal) -> None:
    deals = ds.deals.get(m["id"], [])
    commercial = [d for d in deals if d["side"] in ("BUY", "SELL")]
    conflict = lambda d: bool(r.trade and d.get("trade_number") and not _same_trade(d["trade_number"], r.trade))  # noqa: E731
    leg = next((d for d in deals if _same_trade(d.get("trade_number"), r.trade)), None)
    if leg is None:
        pool = [d for d in commercial if (not r.side or d["side"] == r.side)
                and _same_party(d.get("counterparty"), r.counterparty) and not conflict(d)]
        pool.sort(key=lambda d: 0 if (r.grade and d.get("grade") == r.grade) else 1)
        leg = pool[0] if pool else None
    if (leg is None and len(commercial) == 1 and (not r.side or commercial[0]["side"] == r.side)
            and not (r.counterparty and commercial[0].get("counterparty")) and not conflict(commercial[0])):
        leg = commercial[0]

    if leg is None:
        if not r.side:
            p.notes.append("Could not tell from the recap whether this is a buy or a sell, so no deal leg is proposed.")
        else:
            p.changes.append(Change("deal.add", "Add deal leg", None, _leg_sentence(r),
                                    ops=[("deal_insert", _leg_fields(r))]))
    else:
        tag = f" ({leg['side'].lower()} · {leg.get('counterparty') or 'no counterparty'})" if len(deals) > 1 else ""

        def deal_change(key, label, before, after, values, checked=True):
            p.changes.append(Change(f"deal.{key}", label + tag, before, after, checked=checked,
                                    ops=[("deal_update", leg["id"], values)]))

        if r.trade and not (leg.get("trade_number") or "").strip():
            deal_change("trade", "Trade #", "blank", r.trade, {"trade_number": r.trade})
        elif conflict(leg):
            p.notes.append(f"The deal leg already carries trade # {leg['trade_number']}; the recap says {r.trade}. "
                           "Left as it is.")
        if r.counterparty and not (leg.get("counterparty") or "").strip():
            deal_change("counterparty", "Counterparty", "blank", r.counterparty, {"counterparty": r.counterparty})
        if r.grade and leg.get("grade") != r.grade:
            deal_change("grade", "Grade", leg.get("grade") or "blank",
                        r.grade + (f" (recap says {r.product})" if r.product and r.product.upper() != r.grade else ""),
                        {"grade": r.grade}, checked=not leg.get("grade"))
        if r.incoterm and leg.get("incoterm") != r.incoterm:
            deal_change("incoterm", "Incoterm", leg.get("incoterm") or "blank", r.incoterm, {"incoterm": r.incoterm})
        if r.qty is not None and r.unit:
            factor = r.bbl_per_unit or (leg.get("est_bbl_per_unit") if leg.get("contract_unit") == r.unit else None)
            new_bbl, old_bbl = contract_bbl(r.qty, r.unit, r.grade or leg.get("grade"), factor), domain.deal_bbl(leg)
            if old_bbl is None or abs(new_bbl - old_bbl) > 0.005 * max(abs(new_bbl), 1):
                values = {"contract_qty": r.qty, "contract_unit": r.unit}
                if r.bbl_per_unit:
                    values["est_bbl_per_unit"] = r.bbl_per_unit
                before = (f"{fmt_qty(leg['contract_qty'], leg['contract_unit'])} (≈ {fmt_bbl(old_bbl)})"
                          if old_bbl is not None else "blank")
                deal_change("quantity", "Quantity", before, f"{fmt_qty(r.qty, r.unit)} (≈ {fmt_bbl(new_bbl)})", values)

    if r.window_start:
        new = (r.window_start.isoformat(), (r.window_end or r.window_start).isoformat())
        if (m.get("window_start"), m.get("window_end")) != new:
            p.changes.append(Change("move.window", "Laycan / window",
                                    fmt_window(m.get("window_start"), m.get("window_end")) or "not set",
                                    fmt_window(*new),
                                    ops=[("movement", {"window_start": new[0], "window_end": new[1]})]))
    if r.location and r.location not in location_list(m["location"]):
        p.changes.append(Change("move.location", "Location", m["location"], r.location, checked=False,
                                ops=[("movement", {"location": r.location})]))
    if not p.changes:
        p.notes.append(f"{m['move_code']} already matches this recap — nothing to change.")


def _propose_recap(msg, ds, choice, linked_id, today) -> Proposal:
    known = sorted({d["counterparty"] for deals in ds.deals.values() for d in deals if d.get("counterparty")})
    r = parse_recap(msg, known, today, ds.added.get("incoterms", ()))
    reference = msg.sent.date() if msg.sent else today
    strong, likely = _recap_matches(ds, r, reference)
    p = Proposal(kind="recap", doc_type="Recap", allow_new=not strong)
    p.fact("Deal number", r.trade)
    p.fact("Broker ref", r.ref)
    p.fact("Deal date", fmt_day(r.deal_date) if r.deal_date else None)
    if r.side:
        p.fact("We", "sell" if r.side == "SELL" else "buy")
    if r.counterparty_legal and r.counterparty and _norm(r.counterparty_legal) != _norm(r.counterparty):
        p.fact("Counterparty", f"{r.counterparty_legal} → {r.counterparty}")
    else:
        p.fact("Counterparty", r.counterparty_legal or r.counterparty)
    p.fact("Product", f"{r.product} → {r.grade}" if r.product and r.grade and r.product.upper() != r.grade
           else r.product)
    if r.qty is not None:
        p.fact("Quantity", f"{r.qty_text} → {fmt_qty(r.qty, r.unit)}"
               + (f" at {r.bbl_per_unit:g} bbl each" if r.bbl_per_unit else ""))
    p.fact("Terms", r.incoterm)
    p.fact("Terminal", r.location_text)
    p.fact("Laycan", fmt_window(r.window_start, r.window_end))
    p.candidates = strong + [{k: v for k, v in c.items() if k != "score"} for c in likely[:5]]
    if r.found < 2:
        p.notes.append(f"Could not find deal terms (quantity, product, laycan, counterparty) in this {_noun(msg)}.")
        if not strong and choice is None and linked_id not in ds.movements:
            p.mode = "choose"
            return p

    if choice == "new" and p.allow_new:
        p.mode = "new"
    elif isinstance(choice, int) and choice in ds.movements:
        p.mode, p.movement_id = "existing", choice
    elif linked_id in ds.movements:
        p.mode, p.movement_id, p.reason = "existing", linked_id, "Filed on this movement"
        other = next((c for c in strong if c["movement_id"] != linked_id), None)
        if other and not any(c["movement_id"] == linked_id for c in strong):
            p.notes.append(f"{other['reason']} — check this is the right movement.")
    elif len(strong) == 1:
        p.mode, p.movement_id, p.reason = "existing", strong[0]["movement_id"], strong[0]["reason"]
    elif strong:
        p.mode, p.reason = "choose", f"Trade # {r.trade} is on more than one movement — pick one"
    elif likely and likely[0]["score"] >= 5 and (len(likely) == 1 or likely[0]["score"] > likely[1]["score"]):
        p.mode, p.movement_id, p.reason = "existing", likely[0]["movement_id"], likely[0]["reason"]
    elif likely:
        p.mode, p.reason = "choose", "This may already be on the schedule — pick the movement, or create a new one"
    else:
        p.mode, p.reason = "new", "No movement carries this deal yet"

    if p.allow_new:
        start = r.window_start or reference
        notes = (f"Created from recap {_noun(msg)}" + (f" (BC# {r.ref})" if r.ref else "")
                 + (f": {msg.subject}" if msg.subject else ""))
        p.new_movement = {
            "move_date": start.isoformat(),
            "movement_type": "RAIL" if r.unit == "CARS" else None,
            "location": r.location or "BOSTCO",
            "location_assumed": r.location is None,
            "description": _recap_description(r),
            "window_start": r.window_start.isoformat() if r.window_start else None,
            "window_end": (r.window_end or r.window_start).isoformat() if r.window_start else None,
            "notes": notes[:300],
        }
    if p.mode == "new":
        if r.side:
            p.changes.append(Change("deal.add", "Deal leg", None, _leg_sentence(r), fixed=True,
                                    ops=[("deal_insert", _leg_fields(r))]))
        else:
            p.notes.append("Could not tell whether this is a buy or a sell — add the deal leg by hand.")
        if r.window_start:
            p.changes.append(Change("move.window", "Laycan / window", None,
                                    fmt_window(r.window_start, r.window_end), fixed=True))
        if r.location is None:
            p.notes.append("The recap does not name one of our locations; BOSTCO is assumed — change it if needed.")
        if not r.window_start:
            p.notes.append("No laycan in the recap; the movement is dated "
                           + ("from the email" if msg.sent else "today") + " — set the real date.")
    elif p.mode == "existing":
        _recap_changes_existing(ds, ds.movements[p.movement_id], r, p)
    return p


# --------------------------------------------------------------------------- T4 nomination

INSPECTOR_ALIASES = [
    (r"INSPECTORATE|\bITE\b|BUREAU\s*VERITAS", "INSPECTORATE"), (r"AMSPEC", "AMSPEC"), (r"\bNMK\b", "NMK"),
    (r"CAMIN", "CAMIN"), (r"INTERTEK|CALEB\s*BRETT", "INTERTEK"), (r"\bSGS\b", "SGS"),
]
INSPECTOR_DOMAINS = [
    ("bureauveritas", "INSPECTORATE", "Bureau Veritas"), ("inspectorate", "INSPECTORATE", "Inspectorate"),
    ("camincargo", "CAMIN", "Camin Cargo"), ("nmkresources", "NMK", "NMK Resources"),
    ("amspec", "AMSPEC", "AmSpec"), ("intertek", "INTERTEK", "Intertek"), ("sgs.", "SGS", "SGS"),
]
_NUMBER_CELL = re.compile(r"^\d[\d,]*(?:\.\d+)?$")
_TANK_LIKE = re.compile(r"\b\d{2,3}-\d{1,2}\b")


def _added_inspector(text: str, added) -> str | None:
    """An inspection company added in Settings, found by the name it was given ("OIL TEST" in oiltest.com)."""
    where = _norm(text)
    return next((name for name in added if len(_norm(name)) >= 3 and _norm(name) in where), None)


def inspector_named(text: str, added=()) -> str | None:
    upper = (text or "").upper()
    for pattern, name in INSPECTOR_ALIASES:
        if re.search(pattern, upper):
            return name
    return _added_inspector(text, added)


def inspector_company(sender_domain: str, added=()):
    """(tracker inspector code, display name) for an inspection company's email domain."""
    for needle, code, name in INSPECTOR_DOMAINS:
        if needle in (sender_domain or "") + ".":
            return code, name
    name = _added_inspector(sender_domain, added)
    return (name, name) if name else None


@dataclass
class T4Nom:
    number: str | None = None
    version: str | None = None
    header: dict = field(default_factory=dict)
    volume: float | None = None
    inspector: str | None = None
    inspector_text: str | None = None
    remark: str | None = None
    vac_truck: bool = False
    is_reply: bool = False
    events: list = field(default_factory=list)   # {type, bbl, tank (ours or None), other}
    legs: dict = field(default_factory=dict)     # our tank -> signed barrels
    problems: list = field(default_factory=list)
    created_at: datetime | None = None


_VAC_TRUCK_RE = re.compile(r"\b(vac(?:uum)?[\s-]*truck|via\s+truck|by\s+truck)\b", re.I)


def _t4_number(text: str) -> str | None:
    found = T4_RE.search((text or "").upper().replace("_", "-"))
    return re.sub(r"\s+", " ", found.group(0)).strip() if found else None


def parse_t4(msg: Message, tank_ids, inspectors=()) -> T4Nom:
    """Read a Transport4 nomination email. Its tables arrive as one cell per line.
    `inspectors` are the inspection companies added in Settings."""
    t = T4Nom()
    text = msg.body + ("\n" + msg.attachment_text() if msg.attachments else "")
    cells = [c.strip() for c in text.split("\n") if c.strip()]
    start = next((i for i, c in enumerate(cells) if re.match(r"(?i)^Nomination:\s*KM", c)), None)
    if start is not None:
        t.number = _t4_number(cells[start])
        cells = cells[start:]
    t.number = t.number or _t4_number(msg.subject) or _t4_number(text)
    version = re.search(r"(?i)\bVer\.?\s*(\d+(?:\.\d+)?)", msg.subject)
    t.version = version.group(1) if version else None
    t.is_reply = bool(
        msg.is_mail
        and re.match(r"(?i)^\s*re\s*:", msg.subject or "")
        and not msg.sender_domain.endswith("transport4.com")
    )

    for i, cell in enumerate(cells):
        if cell == "Carrier" and "Shipper" in cells[i + 1:i + 3]:
            labels = []
            for label in cells[i:i + 16]:
                labels.append(label)
                if label.lower() == "units":
                    break
            values = cells[i + len(labels):i + 2 * len(labels)]
            header = dict(zip(labels, values))
            volumes = [_num(header.get(k)) for k in ("Volume In", "Volume Out") if _NUMBER_CELL.match(header.get(k, ""))]
            if volumes:
                t.header, t.volume = header, max(volumes)
            break
    for i, cell in enumerate(cells[:-1]):
        if re.fullmatch(r"(?i)Inspector\s*\d*", cell) and not t.inspector_text:
            t.inspector_text = cells[i + 1]
            t.inspector = inspector_named(cells[i + 1], inspectors)
        elif cell.lower() == "batch remark" and not t.remark and not cells[i + 1].lower().startswith("legacy batch"):
            t.remark = cells[i + 1]

    stops = ("report created on", "created by", "last major chg")
    starts = [i for i, c in enumerate(cells) if c in ("Source", "Destination", "Origin")
              and any(_NUMBER_CELL.match(x) for x in cells[i + 1:i + 3])]
    for n, i in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(cells)
        block = []
        for cell in cells[i + 1:end]:
            if cell.lower().startswith(stops):
                break
            block.append(cell)
        qty_at = next(k for k, c in enumerate(block) if _NUMBER_CELL.match(c))
        qty = _num(block[qty_at])
        units = block[qty_at + 1] if qty_at + 1 < len(block) else ""
        ours = next((c for c in block[qty_at + 1:] if c in tank_ids), None)
        other = next((c for c in block[qty_at + 1:] if c not in tank_ids
                      and (_TANK_LIKE.fullmatch(c) or (re.search(r"(?i)\btank\b", c) and _TANK_LIKE.search(c)))), None)
        kind = "Source" if cells[i] in ("Source", "Origin") else "Destination"
        t.events.append({"type": kind, "bbl": qty, "tank": ours, "other": other, "units": units})
        if ours is None:
            continue
        if not units.lower().startswith(("barrel", "bbl")):
            t.problems.append(f"{kind} volume for {ours} is in {units or 'unknown units'}, not barrels — not used.")
            continue
        t.legs[ours] = t.legs.get(ours, 0.0) + (-qty if kind == "Source" else qty)
    if t.volume is None and t.events:
        t.volume = max(e["bbl"] for e in t.events)
    t.vac_truck = bool(_VAC_TRUCK_RE.search(t.remark or "") or _VAC_TRUCK_RE.search(text[:6000]))
    created_match = re.search(
        r"(?i)Report\s+Created\s+On:\s*(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AP]M)?",
        text,
    )
    if created_match:
        mo, dy, yr, hh, mm, _ss, ampm = created_match.groups()
        hour = int(hh)
        if ampm:
            ampm_u = ampm.upper()
            if ampm_u == "PM" and hour < 12:
                hour += 12
            elif ampm_u == "AM" and hour == 12:
                hour = 0
        day_obj = _mk(yr, mo, dy)
        if day_obj and 0 <= hour <= 23 and 0 <= int(mm) <= 59:
            t.created_at = datetime.combine(day_obj, time(hour, int(mm)))
    elif msg.sent and t.number:
        t.created_at = msg.sent.replace(tzinfo=None) if msg.sent.tzinfo else msg.sent
    return t


def _t4_candidates(ds, t: T4Nom, reference: date) -> list[dict]:
    out = []
    for m in ds.movements.values():
        if not has_location(m, "BOSTCO") or m["movement_type"] == "BOOKOUT" or m["stage"] not in PRE_GAUGE_STAGES:
            continue
        legs = ds.legs.get(m["id"], [])
        score, why = 0, []
        for tank, bbl in t.legs.items():
            if any(leg["tank_id"] == tank and (domain.effective_bbl(leg) > 0) == (bbl > 0) for leg in legs):
                score += 3
                why.append(f"moves tank {tank} the same way")
        moved = abs(sum(domain.effective_bbl(leg) for leg in legs)) or abs(domain.deal_position(ds, m["id"])["net"])
        if t.volume and moved and abs(moved - t.volume) <= 0.10 * t.volume:
            score += 2
            why.append("same volume")
        remark = _norm(t.remark)
        if remark and any(len(_norm(d.get("counterparty"))) >= 3 and _norm(d["counterparty"]) in remark
                          for d in ds.deals.get(m["id"], [])):
            score += 2
            why.append("counterparty is in the batch remark")
        if not (m.get("t4_number") or "").strip():
            score += 1
            why.append("no T4 # yet")
        if abs((domain.parse_date(m["move_date"]) - reference).days) > 14:
            score -= 3
        if score >= 3:
            out.append({**_candidate(m, _sentence(why)), "score": score})
    out.sort(key=lambda c: -c["score"])
    return [{k: v for k, v in c.items() if k != "score"} for c in out[:5]]


def _t4_changes(ds, m: dict, t: T4Nom, p: Proposal) -> None:
    existing = t4_list(m.get("t4_number"))
    if t.number and t.number.upper() not in existing:
        next_t4 = " / ".join([*existing, t.number.upper()])
        p.changes.append(Change("t4.number", "T4 #", " / ".join(existing) or "blank", next_t4,
                                ops=[("movement", {"t4_number": next_t4})]))
    legs = ds.legs.get(m["id"], [])
    for tank, bbl in t.legs.items():
        existing = next((leg for leg in legs if leg["tank_id"] == tank), None)
        if existing is None:
            p.changes.append(Change(f"t4.leg.{tank}", f"Tank {tank}", "not allocated", f"planned {fmt_bbl(bbl, True)}",
                                    ops=[("leg_insert", {"tank_id": tank, "planned_bbl": bbl,
                                                         "notes": f"T4 nomination {t.number or ''}".strip()})]))
        elif existing["actual_bbl"] is not None:
            p.notes.append(f"Tank {tank} already has an actual ({fmt_bbl(existing['actual_bbl'], True)}); left alone.")
        elif existing["planned_bbl"] is None or abs(existing["planned_bbl"] - bbl) > 0.5:
            p.changes.append(Change(f"t4.leg.{tank}", f"Tank {tank} planned",
                                    fmt_bbl(existing["planned_bbl"], True) or "blank", fmt_bbl(bbl, True),
                                    ops=[("leg_update", existing["id"], {"planned_bbl": bbl})]))
    if t.legs:
        for leg in legs:
            if leg["tank_id"] not in t.legs and leg["actual_bbl"] is None:
                p.changes.append(Change(f"t4.drop.{leg['id']}", f"Tank {leg['tank_id']} (not in this nomination)",
                                        f"planned {fmt_bbl(leg['planned_bbl'], True) or '—'}", "remove", checked=False,
                                        ops=[("leg_delete", leg["id"])]))
    existing_insp = inspector_list(m.get("inspector"))
    if t.inspector and t.inspector not in existing_insp:
        next_insp = " / ".join([*existing_insp, t.inspector])
        p.changes.append(Change("t4.inspector", "Inspector", " / ".join(existing_insp) or "blank", next_insp,
                                checked=not existing_insp, ops=[("movement", {"inspector": next_insp})]))
    if t.vac_truck and m.get("corridor_id") != "NO_LINE":
        p.changes.append(Change("t4.vac_truck", "BOSTCO line", m.get("corridor_id") or "auto", "No pipe (vac truck)",
                                checked=True, ops=[("movement", {"corridor_id": "NO_LINE"})]))
    if m["stage"] in ("Booked", "Planned"):
        p.changes.append(Change("t4.stage", "Stage", m["stage"], "Nominated", ops=[("movement", {"stage": "Nominated"})]))
    if t.is_reply:
        for ch in p.changes:
            ch.checked = False
        p.notes.insert(0, "This is a reply on a T4 thread (not a direct Transport4 push) — confirm it carries the latest version before applying.")
    if not p.changes:
        p.notes.append(f"{m['move_code']} already matches this nomination — nothing to change.")


def _propose_t4(msg, ds, choice, linked_id, today) -> Proposal:
    tank_ids = [t["id"] for t in ds.tanks]
    t = parse_t4(msg, tank_ids, ds.added.get("inspectors", ()))
    p = Proposal(kind="t4", doc_type="Nomination/T4")
    p.fact("Nomination", f"{t.number}" + (f" (version {t.version})" if t.version else "") if t.number else None)
    p.fact("Volume", fmt_bbl(t.volume) if t.volume else None)
    for event in t.events:
        where = f"our tank {event['tank']}" if event["tank"] else (event["other"] or "not one of our tanks")
        p.fact(event["type"], f"{fmt_bbl(event['bbl'])} · {where}")
    p.fact("Inspector", f"{t.inspector_text} → {t.inspector}" if t.inspector and t.inspector_text != t.inspector
           else t.inspector_text)
    p.fact("Batch remark", t.remark)
    if t.vac_truck:
        p.fact("Transfer method", "Vac truck (no BOSTCO pipeline occupied)")
    if t.created_at:
        p.milestones["nominated_at"] = t.created_at.strftime("%Y-%m-%dT%H:%M")
        p.fact("Nominated at", _stamp(t.created_at))
    p.notes.extend(t.problems)
    if not t.number:
        p.notes.append(f"No T4 nomination number was found in this {_noun(msg)}.")
    elif not t.events:
        p.notes.append("The nomination's event table could not be read, so no tank legs are proposed.")
    elif not t.legs and not t.problems:
        p.notes.append("None of the nominated events is on one of our tanks, so no tank legs are proposed.")

    reference = msg.sent.date() if msg.sent else today
    carrying = [m for m in ds.movements.values() if t.number and t.number.upper() in t4_list(m.get("t4_number"))]
    p.candidates = [_candidate(m, f"Already carries {t.number}") for m in carrying]
    if t.number:
        p.candidates += [c for c in _t4_candidates(ds, t, reference)
                         if c["movement_id"] not in {m["id"] for m in carrying}]
    if isinstance(choice, int) and choice in ds.movements:
        p.mode, p.movement_id = "existing", choice
    elif linked_id in ds.movements:
        p.mode, p.movement_id, p.reason = "existing", linked_id, "Filed on this movement"
    elif len(carrying) == 1:
        p.mode, p.movement_id, p.reason = "existing", carrying[0]["id"], f"{carrying[0]['move_code']} carries this T4 #"
    else:
        p.mode = "choose"
        p.reason = ("Pick the movement this nomination is for" if t.number
                    else f"Pick a movement to file this {_noun(msg)} on")
    if p.mode == "existing" and t.number:
        _t4_changes(ds, ds.movements[p.movement_id], t, p)
    return p


# --------------------------------------------------------------------------- inspector time log

_LOG_DATES = [  # how a time-log line starts -> (year, month, day)
    (re.compile(r"^(\d{1,2})-([A-Za-z]{3})-(\d{4})\b\s*"), lambda g: (g[2], _month_no(g[1]), g[0])),  # 9-Nov-2026
    (re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})(?!\d)\s*"), lambda g: (_year(g[2]), g[0], g[1])),    # 11/9/26 (US)
    (re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b\s*"),                                 # November 9, 2026
     lambda g: (g[2], _month_no(g[0]), g[1])),
]
_LOG_TIME = re.compile(r"^(?:([01]?\d|2[0-3]):([0-5]\d)|([01]\d|2[0-3])([0-5]\d))(?![\d:/-])\s*")
_MAIL_HEADER = re.compile(r"^(From|Sent|To|Cc|Subject|Date):", re.I)
_OPERATION = r"LOAD|DISCHARG|TRANSFER|PUMP|DELIVER|RECEI[PV]|CARGO\s+OPERATION"
_NOT_THE_CARGO = re.compile(
    r"LINE\s+(DISPLACEMENT|VERIF|PUSH|FILL|PACK|WASH)|INSPECTION|CALCULATION|SAMPL|HOSE|MEETING|GAUG|\bL/?D\b"
    r"|DOCUMENT|PAPERWORK|\bARMS?\b")
_END = re.compile(r"\b(COMPLET\w*|FINISH\w*|ENDED)\b")
_START = re.compile(r"\b(COMMENC\w*|START\w*|BEGAN|BEGUN|RESUM\w*)\b")


@dataclass
class Span:
    start: datetime | None = None
    start_text: str = ""
    end: datetime | None = None
    end_text: str = ""


def time_log(text: str) -> list[tuple[date, time | None, str]]:
    """Dated lines of an inspector's time log: (date, time, description).

    Handles '9-Nov-2026 22:15 Commenced…', '11/5/26 1030 Finished loading', 'November 9, 2026 21:00
    Transfer commenced', and the cell-per-line layout where a date line is followed by time lines and
    description lines."""
    events = []
    day, pending = None, None
    for raw in (text or "").split("\n"):
        line = raw.strip()
        if not line:
            continue
        if _MAIL_HEADER.match(line):
            day, pending = None, None  # a quoted email starts; its dates are not log dates
            continue
        dated = False
        match = parsed = None
        for pattern, parts in _LOG_DATES:
            match = pattern.match(line)
            if match:
                year, month, number = parts(match.groups())
                parsed = _mk(year, month, number) if month else None
                break
        if match and parsed:
            day, pending, dated = parsed, None, True
            line = line[match.end():]
            if not line:
                continue
        if day is None:
            continue
        clock = _LOG_TIME.match(line)
        if clock:
            hour, minute = (clock.group(1), clock.group(2)) if clock.group(1) else (clock.group(3), clock.group(4))
            at = time(int(hour), int(minute))
            rest = line[clock.end():].strip()
            if rest:
                events.append((day, at, rest))
                pending = None
            else:
                pending = at
        elif pending is not None:
            events.append((day, pending, line))
            pending = None
        elif dated:
            events.append((day, None, line))
    return events


def operation_span(msg: Message, tank_ids) -> Span:
    """When the cargo operation started and finished, from the time log in the email and its PDFs."""
    span = Span()
    ours = set(tank_ids)
    for day, at, text in time_log(msg.body) + time_log(msg.attachment_text()):
        upper = text.upper()
        if not re.search(_OPERATION, upper) or _NOT_THE_CARGO.search(upper):
            continue
        tanks = set(_TANK_LIKE.findall(upper))
        if tanks and not tanks & ours:
            continue  # another shipper's parcel on the same vessel
        when = datetime.combine(day, at or time(0, 0))
        if _END.search(upper):
            if span.end is None or when > span.end:
                span.end, span.end_text = when, text
        elif _START.search(upper):
            if span.start is None or when < span.start:
                span.start, span.start_text = when, text
    if span.end and span.start and span.start > span.end:
        span.start, span.start_text = None, ""
    return span


_ARRIVAL_RE = re.compile(
    r"\b(ARRIV\w*|NOR\s+TENDER\w*|\bNOR\b|END\s+OF\s+SEA\s+PASSAGE|\bEOSP\b|ANCHOR\w*|CONSTRUCTIV\w*\s+PLAC\w*)\b"
)
_BERTH_RE = re.compile(
    r"\b(ALL\s+FAST|BERTH\w*|DOCK\w*|MOOR\w*|FIRST\s+LINE|SPOTTED\s+(AT|ON))\b"
)
_DEPART_RE = re.compile(
    r"\b(CAST\s+OFF|UNBERTHED|UNDOCKED|SAILED|(?:VESSEL|BARGE|SHIP)S?\s+(?:WAS\s+|WERE\s+)?"
    r"(?:RELEASED|DEPARTED))\b|^DEPARTED(?:\s+(?:DOCK|BERTH|TERMINAL))?[.! ]*$"
)
_HOSE_OFF_RE = re.compile(r"\b(?:HOSES?[- ]+(?:(?:WAS|WERE)\s+)?(?:OFF|DISCONNECTED)|"
                          r"DISCONNECTED\s+(?:CARGO\s+)?HOSES?)\b")
_LINE_CLEAR_RE = re.compile(
    r"(LINE\s+(?:STRIP\w*|CLEAR\w*|BLOW\w*)\s+(?:COMPLET\w*|FINISH\w*)"
    r"|(?:COMPLET\w*|FINISH\w*)\s+(?:SHORE\s+)?LINE\s+(?:STRIP\w*|CLEAR\w*|BLOW\w*)"
    r"|GAUG\w*\s+CLOS\w*\s+SHORE\s+TANK|CLOS\w*\s+SHORE\s+TANK"
    r"|(?:SHORE\s+)?LINE\s+(?:IS\s+)?CLEARED\b)"
)
_PAUSE_START_RE = re.compile(
    r"\b(SUSPEND\w*|STOPP?\w*\s+(CARGO|LOAD\w*|DISCHARG\w*|TRANSFER|PUMP\w*|FOR)|SHUT\s*DOWN)\b"
)
_PAUSE_RESUME_RE = re.compile(r"\b(RESUM\w*|RE-?START\w*|CONTINU\w*)\b")


def extract_milestones(msg: Message, tank_ids=()) -> dict:
    """Extract sub-day operational milestones and mid-operation pause hours from inspector time logs.

    Keeps vessel departure (``departed_at``) separate from shore line strip / tank closeout
    (``line_cleared_at``), because vessels are often released before BOSTCO strips the shore line.
    """
    span = operation_span(msg, tank_ids)
    entries = [
        (datetime.combine(day, at), text)
        for day, at, text in (time_log(msg.body) + time_log(msg.attachment_text()))
        if at is not None
    ]
    entries.sort(key=lambda item: item[0])

    tendered: datetime | None = None
    berthed: datetime | None = None
    departed: datetime | None = None
    hose_off: datetime | None = None
    line_cleared: datetime | None = None
    pause_total_h = 0.0
    pause_reasons: list[str] = []
    open_pause: tuple[datetime, str] | None = None

    for when, text in entries:
        upper = text.upper()
        if re.search(r"\b(?:EXPECT\w*|ESTIMATED|PLANNED|NOT|AWAITING|PENDING|WILL)\b", upper):
            continue
        if _ARRIVAL_RE.search(upper) and "DEPART" not in upper:
            if tendered is None or when < tendered:
                tendered = when
        if _BERTH_RE.search(upper) and not (_DEPART_RE.search(upper) or _HOSE_OFF_RE.search(upper)):
            if berthed is None or when < berthed:
                berthed = when
        if _HOSE_OFF_RE.search(upper):
            hose_off = when
        if _DEPART_RE.search(upper) and not re.search(r"\b(?:INSPECTOR|PILOT|CREW|SURVEYOR)\s+DEPARTED\b", upper):
            if span.end is None or when >= span.end:
                if departed is None or when > departed:
                    departed = when
        if _LINE_CLEAR_RE.search(upper):
            if span.end is None or when >= span.end:
                if line_cleared is None or when > line_cleared:
                    line_cleared = when

        if open_pause is None and _PAUSE_START_RE.search(upper):
            if (span.start is None or when >= span.start) and (span.end is None or when <= span.end):
                open_pause = (when, text.strip())
        elif open_pause is not None and (_PAUSE_RESUME_RE.search(upper) or (span.end and when == span.end)):
            dur_h = (when - open_pause[0]).total_seconds() / 3600.0
            if 0.05 <= dur_h <= 120.0:
                pause_total_h += dur_h
                pause_reasons.append(open_pause[1][:80])
            open_pause = None

    if berthed and span.start and berthed > span.start:
        berthed = None
    if tendered and berthed and tendered > berthed:
        tendered = berthed
    elif tendered and span.start and tendered > span.start:
        tendered = None

    out: dict = {}
    if tendered:
        out["tendered_at"] = tendered.strftime("%Y-%m-%dT%H:%M")
    if berthed:
        out["berthed_at"] = berthed.strftime("%Y-%m-%dT%H:%M")
    if span.start and span.start.time() != time(0, 0):
        out["commenced_at"] = span.start.strftime("%Y-%m-%dT%H:%M")
    elif span.start:
        out["commenced_at"] = span.start.strftime("%Y-%m-%dT%H:%M")
    if span.end:
        out["completed_at"] = span.end.strftime("%Y-%m-%dT%H:%M")
    if departed:
        out["departed_at"] = departed.strftime("%Y-%m-%dT%H:%M")
    if hose_off:
        out["hose_off_at"] = hose_off.strftime("%Y-%m-%dT%H:%M")
    if line_cleared:
        out["line_cleared_at"] = line_cleared.strftime("%Y-%m-%dT%H:%M")
    if pause_total_h >= 0.1:
        out["pause_hours"] = round(pause_total_h, 2)
        if pause_reasons:
            out["pause_reason"] = "; ".join(dict.fromkeys(pause_reasons))[:140]
    return out


def _stamp(when: datetime) -> str:
    return f"{fmt_day(when.date())} {when:%H:%M}"


# --------------------------------------------------------------------------- inspector report: tank volumes

_N2 = r"-?\d{1,3}(?:,\d{3})*\.\d{2}"                                   # 16,995.66
_STATED = re.compile(rf"(?<![\d.,]){_N2}(?![\d,])")
_NMK_TANK = re.compile(r"^(\S+)\s+Gauge\b")                             # "200-3 Gauge HT Gauge BBLS ..."
_NMK_ROW = re.compile(rf"^([OC])\s+\d{{1,2}}/\d{{1,2}}\b.*?({_N2})\s*$")  # "O 11/10 16:30 ... 187,076.51"
_AMSPEC_TANK = re.compile(rf"^(\S+)" + rf"\s+({_N2})" * 6 + r"\s*$")    # tank, open TOV/water/GSV, close TOV/water/GSV
_AMSPEC_TRANSFER = re.compile(r"(?m)^SHORE_TANK:\s*(\S+)\s+to\s+(\S+)\s*$")
_ADDRESS_DOMAIN = re.compile(r"@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")


def _gauged(text: str, ours: set):
    """(tank, opening GSV, closing GSV, signed change) for each of our tanks, in the report layouts the
    desk receives. The change is closing minus opening: negative when the tank delivered."""
    lines = [line.strip() for line in text.split("\n")]
    for i, line in enumerate(lines):
        # NMK: a gauge table per tank, an "O" (open) and a "C" (close) row, each ending in its GSV
        tank = _NMK_TANK.match(line)
        if tank and tank.group(1) in ours:
            rows = {}
            for following in lines[i + 1:i + 4]:
                row = _NMK_ROW.match(following)
                if row:
                    rows.setdefault(row.group(1), _num(row.group(2)))
            if len(rows) == 2:
                yield tank.group(1), rows["O"], rows["C"], rows["C"] - rows["O"]
            continue
        # AmSpec: one line per tank
        tank = _AMSPEC_TANK.match(line)
        if tank and tank.group(1) in ours:
            opened, closed = _num(tank.group(4)), _num(tank.group(7))
            yield tank.group(1), opened, closed, closed - opened
            continue
        # Camin: a block of cells per tank; open / close values come in pairs, and the block ends with the
        # tank's GSV after any line adjustment ("Adj: GSV")
        if line == "Tank:" and i + 1 < len(lines) and lines[i + 1] in ours:
            block = []
            for following in lines[i + 2:]:
                if following == "Tank:" or re.match(r"Page \d+ of \d+", following):
                    break
                block.append(following)
            values = [_num(cell) for cell in block if re.fullmatch(_N2, cell)]
            have = {round(v, 2) for v in values}
            big = [v for v in values if v >= 100]
            pair = next(((a, b) for a, b in zip(big, big[1:]) if a != b and round(abs(a - b), 2) in have), None)
            adjusted = (next((_num(cell) for cell in block[block.index("Adj:") + 1:] if re.fullmatch(_N2, cell)), None)
                        if "Adj:" in block else None)
            if pair and adjusted and 0.9 * abs(pair[0] - pair[1]) <= adjusted <= 1.02 * abs(pair[0] - pair[1]):
                yield lines[i + 1], pair[0], pair[1], adjusted if pair[1] > pair[0] else -adjusted


def tank_volumes(text: str, tank_ids) -> dict[str, float]:
    """Our tank -> barrels it received (+) or delivered (−), GSV at 60 °F, from an inspector's report.

    Only figures the report itself states are used: a change worked out from the opening and closing
    gauges counts only when the same number is printed in the report."""
    ours = set(tank_ids)
    stated = {round(abs(_num(x)), 2) for x in _STATED.findall(text or "")}
    found: dict[str, list] = {}
    for tank, opened, closed, change in _gauged(text or "", ours):
        if abs(change) >= 1 and round(abs(change), 2) in stated:
            found.setdefault(tank, []).append((opened, closed, change))
    out = {}
    for tank, entries in found.items():
        kept = []
        for entry in sorted(entries, key=lambda e: -abs(e[2])):
            # a gauge taken part-way (after the transfer, before the line strip) shares the opening or
            # the closing gauge of the whole operation and is already counted in it
            if not any(abs(entry[0] - k[0]) < 0.02 or abs(entry[1] - k[1]) < 0.02 for k in kept):
                kept.append(entry)
        out[tank] = round(sum(e[2] for e in kept), 2)
    # AmSpec tank-to-tank transfer: the summary's Delivered / Received figures fill in a tank whose line was not read
    transfer = _AMSPEC_TRANSFER.search(text or "")
    if transfer:
        for tank, label, sign in ((transfer.group(1), "Delivered", -1), (transfer.group(2), "Received", 1)):
            figure = re.search(rf"(?m)^{label}:\s*({_N2})\s*$", text)
            if tank in ours and tank not in out and figure and _num(figure.group(1)) >= 1:
                out[tank] = sign * _num(figure.group(1))
    return out


def inspector_in_text(text: str, added=()):
    """(tracker inspector code, display name) from the email addresses printed in a report."""
    counts: dict[tuple, int] = {}
    for found in _ADDRESS_DOMAIN.findall(text or ""):
        company = inspector_company(found.lower(), added)
        if company:
            counts[company] = counts.get(company, 0) + 1
    return max(counts, key=counts.get) if counts else None


def _volume_changes(ds, m: dict, volumes: dict, final: bool, p: Proposal) -> None:
    """Actual barrels per tank from the report, against what the movement carries."""
    legs = ds.legs.get(m["id"], [])
    for tank, bbl in volumes.items():
        leg = next((x for x in legs if x["tank_id"] == tank), None)
        if leg is None:
            p.changes.append(Change(f"vol.{tank}", f"Tank {tank}", "not allocated", f"actual {fmt_bbl(bbl, True)}",
                                    checked=final,
                                    ops=[("leg_insert", {"tank_id": tank, "actual_bbl": bbl,
                                                         "notes": "From the inspector's report"})]))
        elif leg["actual_bbl"] is None:
            planned = leg["planned_bbl"]
            flipped = bool(planned) and (planned > 0) != (bbl > 0)
            if flipped:
                p.notes.append(f"Tank {tank} is planned {fmt_bbl(planned, True)} but the report shows "
                               f"{fmt_bbl(bbl, True)} — the other direction. Left unticked; check it.")
            p.changes.append(Change(f"vol.{tank}", f"Tank {tank} actual",
                                    f"planned {fmt_bbl(planned, True)}" if planned is not None else "blank",
                                    fmt_bbl(bbl, True), checked=final and not flipped,
                                    ops=[("leg_update", leg["id"], {"actual_bbl": bbl})]))
        elif abs(leg["actual_bbl"] - bbl) > 0.5:
            p.changes.append(Change(f"vol.{tank}", f"Tank {tank} actual", f"actual {fmt_bbl(leg['actual_bbl'], True)}",
                                    fmt_bbl(bbl, True), checked=False,
                                    ops=[("leg_update", leg["id"], {"actual_bbl": bbl})]))
            p.notes.append(f"Tank {tank} already has an actual that differs from the report; the report's figure is "
                           "offered but left unticked.")
    if not final:
        p.notes.append("This is not a final report, so its volumes are left unticked.")
    # Every tank leg has its shore actual once these are applied: that is what "Gauged" means.
    if (final and volumes and m["stage"] in PRE_GAUGE_STAGES
            and all(leg["actual_bbl"] is not None or leg["tank_id"] in volumes for leg in legs)):
        p.changes.append(Change("report.stage", "Stage", m["stage"], "Gauged", ops=[("movement", {"stage": "Gauged"})]))


_MONTH_FULL_RE = re.compile(
    r"\b(JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER)\b", re.I
)
_RATE_CAP_RE = re.compile(
    r"(?:(?:max(?:imum)?\s+(?:pumping\s+|loading\s+|discharge\s+)?rate|rate\s+cap|capped\s+(?:receipt|loading|discharge|pumping)?\s*at)"
    r"[^\d\n]{0,18}(\d{1,2},?\d{3})\s*(?:bbls?/hr|bph)"
    r"|(\d{1,2},?\d{3})\s*(?:bbls?/hr|bph)\s*max(?:imum)?)",
    re.I,
)
_SHORELINE_RE = re.compile(
    r"\b((?:36|20|16|12)[\s\"'-]*(?:inch|in)?[\s-]*(?:[AB]\b\s*)?(?:shore\s*line|F\.?O\.?\s*line|fuel\s*oil\s*line|VGO(?:\s*line)?|LSFO(?:\s*line)?)"
    r"|36[AB]\s+shore\s*line)\b(?:[^\d\n]{0,24}(\d{1,2},?\d{3})\s*bbls?)?",
    re.I,
)


def _inspector_ops_context(msg: Message) -> dict:
    """Extract rate caps, named shore lines, delay categories and month-mismatch warnings from inspector emails."""
    combined = (msg.body or "") + "\n" + (msg.attachment_text() or "")
    out: dict = {"rate_cap": None, "shorelines": [], "line_mismatch": False, "delay_tags": [], "month_mismatch": None}

    cap_m = _RATE_CAP_RE.search(combined)
    if cap_m:
        val = _num(cap_m.group(1) or cap_m.group(2))
        if val and 500 <= val <= 25000:
            out["rate_cap"] = round(val)

    seen_lines: set[str] = set()
    for m in _SHORELINE_RE.finditer(combined):
        lbl = re.sub(r"\s+", " ", m.group(1)).strip()
        fill = m.group(2)
        key = lbl.upper()
        if key not in seen_lines:
            seen_lines.add(key)
            out["shorelines"].append(f"{lbl} ({fill} bbl)" if fill else lbl)
        if re.search(r"(?i)12[\s\"'-]*(?:inch|in)?\s*VGO", lbl):
            out["line_mismatch"] = True

    upper = combined.upper()
    if re.search(r"\b(LIGHTNING|WEATHER|STORM|HIGH\s+WIND)\b", upper):
        out["delay_tags"].append("weather / lightning stop")
    if re.search(r"\b(AWAITING\s+(?:TERMINAL|BERTH)|BERTH\s+(?:CONGESTION|UNAVAILABLE|WAIT))\b", upper):
        out["delay_tags"].append("berth / terminal wait")
    if re.search(r"\b(TANK\s+SWITCH|NEXT\s+TANK\s+UNAVAILABLE|STORAGE\s+SPACE|TANK\s+FULL|TOPPED\s+OFF)\b", upper):
        out["delay_tags"].append("tank switch / storage space stop")

    # Guard against subject-vs-body reporting month mismatch (e.g. "NOVEMBER 2026 MONTH END INVENTORY" with "SEPTEMBER" in body)
    subj_months = {MONTHS[m.group(1)[:3].upper()]: m.group(1).title() for m in _MONTH_FULL_RE.finditer(msg.subject or "")}
    body_head = re.split(r"(?m)^\s*From:", msg.body or "", maxsplit=1)[0][:1500]
    body_months = {MONTHS[m.group(1)[:3].upper()]: m.group(1).title() for m in _MONTH_FULL_RE.finditer(body_head)}
    if len(subj_months) == 1 and len(body_months) == 1:
        sm, sm_name = next(iter(subj_months.items()))
        bm, bm_name = next(iter(body_months.items()))
        gap = min((sm - bm) % 12, (bm - sm) % 12)
        if gap >= 2:
            out["month_mismatch"] = (sm_name, bm_name)
    return out


def _propose_inspector(msg, ds, choice, linked_id, today) -> Proposal:
    tank_ids = [t["id"] for t in ds.tanks]
    span = operation_span(msg, tank_ids)
    milestones = extract_milestones(msg, tank_ids)
    ops_ctx = _inspector_ops_context(msg)
    # The report itself: the PDF attached to the inspector's email, or the PDF dropped on its own.
    report = msg.attachment_text() if msg.is_mail else msg.body
    volumes = tank_volumes(report, tank_ids)
    guess = vault.guess_doc_type(msg.subject)
    if guess not in (FINAL_REPORT, INSPECTOR_UPDATE):  # a report with gauged tank volumes is the final one
        guess = FINAL_REPORT if volumes else INSPECTOR_UPDATE
    p = Proposal(kind="inspector", doc_type=guess, milestones=milestones)
    final = p.doc_type == FINAL_REPORT
    added = ds.added.get("inspectors", ())
    company = inspector_company(msg.sender_domain, added) or inspector_in_text(report, added)
    p.fact("Inspector", company[1] if company else None)
    p.fact("Report", "Final report" if final else "Update")
    if span.start:
        p.fact("Started", f"{_stamp(span.start)} — {span.start_text[:60]}")
    if span.end:
        p.fact("Completed", f"{_stamp(span.end)} — {span.end_text[:60]}")
    else:
        p.notes.append(f"No completion time was found in this {_noun(msg)}, so the movement date is left alone.")
    if milestones.get("hose_off_at"):
        p.fact("Hose off", milestones["hose_off_at"].replace("T", " "))
    if milestones.get("departed_at"):
        p.fact("Vessel released / departed", milestones["departed_at"].replace("T", " "))
    if milestones.get("line_cleared_at"):
        p.fact("Line stripped / shore closed", milestones["line_cleared_at"].replace("T", " "))
    if ops_ctx["shorelines"]:
        p.fact("Shore line cited", ", ".join(ops_ctx["shorelines"][:3]))
    if ops_ctx["rate_cap"]:
        p.fact("Quoted rate cap", f"{ops_ctx['rate_cap']:,.0f} bbl/hr")
    if ops_ctx["delay_tags"]:
        p.fact("Delays noted", ", ".join(ops_ctx["delay_tags"]))
    if ops_ctx["line_mismatch"]:
        p.notes.append("Report cites a 12-inch VGO line (BOSTCO 101 lists VGO as 20-inch) — reconcile with BOSTCO before changing the line.")
    if ops_ctx["month_mismatch"]:
        sm_name, bm_name = ops_ctx["month_mismatch"]
        p.notes.append(f"Reporting-period check: subject says {sm_name} while the body header says {bm_name} — verify the period before applying.")
    for tank, bbl in volumes.items():
        p.fact(f"Tank {tank}", f"{fmt_bbl(bbl, True)} — {'received' if bbl > 0 else 'delivered'}, shore tank GSV")
    if final and not volumes and (report or "").strip():
        p.notes.append("Tank volumes could not be read from this report's layout — enter the actuals by hand.")

    keys = vault.find_keys(msg.subject + "\n" + msg.body)
    index = vault.build_index(ds)
    scores: dict[int, list[str]] = {}
    for kind, values in keys.items():
        for value in values:
            for mid in index[kind].get(value, ()):
                scores.setdefault(mid, []).append({"t4": "T4 # ", "linkage": "Linkage ", "trade": "Trade # "}[kind] + value)
    keyed = [_candidate(ds.movements[mid], ", ".join(sorted(set(hits)))) for mid, hits in scores.items()]

    # No reference number in the email or report (NMK quotes only its own file #): suggest movements around
    # the operation dates that move the same tanks, or share the inspector, the location or the barge / vessel.
    done = span.end.date() if span.end else (msg.sent.date() if msg.sent else today)
    began = span.start.date() if span.start else done
    head = (msg.subject + "\n" + re.split(r"(?m)^\s*From:", msg.body, maxsplit=1)[0]).upper()
    place = next((loc for pattern, loc in LOCATION_PATTERNS if re.search(pattern, head)), None)
    # A PDF report is full of figures; only its file name is searched for barge numbers.
    numbers = set(re.findall(r"\b\d{3,5}\b", head if msg.is_mail else msg.subject.upper()))
    nearby = []
    by_tanks, by_volume = set(), set()
    # movements whose actuals are already this report's volumes (typed in by hand, or read from it before)
    carrying = {m["id"] for m in ds.movements.values() if volumes and all(
        any(leg["tank_id"] == tank and leg["actual_bbl"] is not None and abs(leg["actual_bbl"] - bbl) <= 0.5
            for leg in ds.legs.get(m["id"], [])) for tank, bbl in volumes.items())}
    for m in ds.movements.values():
        day = domain.parse_date(m["move_date"])
        if m["id"] in scores or not (began - timedelta(days=10) <= day <= done + timedelta(days=3)):
            continue
        rank, why = 0, []
        legs = ds.legs.get(m["id"], [])
        if volumes and all(any(leg["tank_id"] == tank and (domain.effective_bbl(leg) > 0) == (bbl > 0) for leg in legs)
                           for tank, bbl in volumes.items()):
            rank += 4
            why.append(f"moves tank {' and '.join(volumes)} the same way")
            by_tanks.add(m["id"])
            if all(any(leg["tank_id"] == tank and abs(domain.effective_bbl(leg) - bbl) <= 0.10 * abs(bbl) for leg in legs)
                   for tank, bbl in volumes.items()):
                rank += 1
                why.append("same volume")
                by_volume.add(m["id"])
        transport = (m.get("transport") or "").upper()
        transport_numbers = set(re.findall(r"\b\d{3,5}\b", transport))
        name = re.sub(r"[^A-Z ]", "", transport).strip()
        if transport_numbers and transport_numbers <= numbers:
            rank += 3
            why.append("same barge / vessel numbers")
        elif m["movement_type"] == "VESSEL" and len(name) >= 5 and name != "TBN" and name in head:
            rank += 3
            why.append(f"vessel is named in the {_noun(msg)}")
        if company and company[0] in inspector_list(m.get("inspector")):
            rank += 2
            why.append(f"{company[1]} job")
        if place and place in location_list(m["location"]):
            rank += 1
            why.append(f"at {place}")
        if rank >= 2:
            nearby.append((-rank, abs((day - done).days), _candidate(m, _sentence(why))))
    nearby.sort(key=lambda item: item[:2])
    p.candidates = keyed or (
        [_candidate(ds.movements[mid], "Already carries this report's volumes") for mid in sorted(carrying)]
        + [c for _, _, c in nearby if c["movement_id"] not in carrying])[:5]

    if isinstance(choice, int) and choice in ds.movements:
        p.mode, p.movement_id = "existing", choice
    elif linked_id in ds.movements:
        p.mode, p.movement_id, p.reason = "existing", linked_id, "Filed on this movement"
    elif len(keyed) == 1:
        p.mode, p.movement_id, p.reason = "existing", keyed[0]["movement_id"], "Matched on " + keyed[0]["reason"]
    elif not keyed and len(carrying) == 1:
        (only,) = carrying
        p.mode, p.movement_id = "existing", only
        p.reason = f"{ds.movements[only]['move_code']} already carries this report's volumes"
    elif not keyed and not carrying and (len(by_volume) == 1 or len(by_tanks) == 1):
        # no reference number in the report, but only one movement around these dates moves these tanks this way
        (only,) = by_volume if len(by_volume) == 1 else by_tanks
        best = next(c for _, _, c in nearby if c["movement_id"] == only)
        p.mode, p.movement_id, p.reason = "existing", only, best["reason"]
    else:
        p.mode, p.reason = "choose", "Pick the movement this report is for"

    if p.mode == "existing":
        m = ds.movements[p.movement_id]
        if volumes:
            _volume_changes(ds, m, volumes, final, p)
        existing_insp = inspector_list(m.get("inspector"))
        if company and company[0] not in existing_insp:
            next_insp = " / ".join([*existing_insp, company[0]])
            p.changes.append(Change("report.inspector", "Inspector", " / ".join(existing_insp) or "blank", next_insp,
                                    checked=not existing_insp,
                                    ops=[("movement", {"inspector": next_insp})]))
        if ops_ctx["rate_cap"] and m.get("vessel_rate_cap_bph") != ops_ctx["rate_cap"]:
            p.changes.append(Change(
                "report.rate_cap", "Vessel / shore rate cap", str(m.get("vessel_rate_cap_bph") or "blank"), f"{ops_ctx['rate_cap']:,.0f} bbl/hr",
                checked=False, ops=[("movement", {"vessel_rate_cap_bph": float(ops_ctx["rate_cap"])})],
            ))
    if p.mode == "existing" and span.end:
        m = ds.movements[p.movement_id]
        day, done = domain.parse_date(m["move_date"]), span.end.date()
        began = span.start.date() if span.start else done
        if abs((done - day).days) > 60:
            p.notes.append(f"The report's dates ({fmt_day(done)}) are far from this movement ({fmt_day(day)}); "
                           "the date is left alone — check this is the right movement.")
        elif began <= day <= done:
            p.notes.append(f"The movement is dated {fmt_day(day)}, inside the operation ({fmt_window(began, done)}) — "
                           "date left as it is.")
        else:
            p.changes.append(Change("date.move", "Movement date", fmt_day(day),
                                    f"{fmt_day(done)} (completed {span.end:%H:%M})",
                                    ops=[("movement", {"move_date": done.isoformat()})]))
            p.notes.append("Only the movement date changes — tank balances follow it. The laycan / window stays as it is.")
    if p.mode == "existing" and carrying and p.movement_id not in carrying:
        # the same barrels must not land on two movements
        for change in p.changes:
            change.checked = False
        codes = ", ".join(sorted(ds.movements[mid]["move_code"] for mid in carrying))
        p.notes.insert(0, f"{codes} already carries this report's volumes as its actuals, so everything is left unticked "
                          f"here — check the report belongs to {ds.movements[p.movement_id]['move_code']}.")
    return p


# --------------------------------------------------------------------------- entry points

_RECAP_SUBJECT = re.compile(r"\b(SELLER|BUYER)\s+CONFIRM|\bBC\s*REF\b|\bDEAL\s+RECAP\b", re.I)
_RECAP_SOFT_SUBJECT = re.compile(r"\b(buys?|sells?|bought|sold)\b|\brecap\b|\bconfirm(ation)?\b", re.I)
_FINAL_SUBJECT = re.compile(r"FINAL[\s_*-]*(INSPECTION[\s_-]*)?REP(O?R)?T", re.I)
_UPDATE_SUBJECT = re.compile(r"\bUPDATE\b|\bPRELIM|\bUNCONFIRMED\b", re.I)
_T4_SUBJECT = re.compile(r"\bT4\s+(?:Major\s+Version\s+Change\s+)?Nom\b", re.I)


def _recap_label_count(text: str) -> int:
    fields = recap_fields(text)
    return sum(1 for key in ("quantity", "product", "laycan", "seller", "buyer", "pricing", "payment") if key in fields)


def detect(msg: Message, tank_ids=(), inspectors=()) -> str:
    subject = msg.subject or ""
    if _RECAP_SUBJECT.search(subject):
        return "recap"
    if _FINAL_SUBJECT.search(subject):
        return "inspector"
    from_inspector = inspector_company(msg.sender_domain, inspectors) is not None
    update = bool(_UPDATE_SUBJECT.search(subject))
    has_t4_table = bool(re.search(r"(?i)Nomination:\s*KM", msg.body) and "Nominated Events" in msg.body)
    is_reply_non_t4 = bool(re.match(r"(?i)^\s*re\s*:", subject) and not msg.sender_domain.endswith("transport4.com"))
    t4_like = bool(
        msg.sender_domain.endswith("transport4.com")
        or has_t4_table
        or (_T4_SUBJECT.search(subject) and not is_reply_non_t4)
    )
    if from_inspector and (update or not t4_like):
        return "inspector"
    if (update or from_inspector) and operation_span(msg, tank_ids).end:
        return "inspector"
    if t4_like:
        return "t4"
    # A PDF on its own has no sender or subject line to go by: an inspector's report shows itself by its
    # gauged tank volumes or its time log.
    if not msg.is_mail and (tank_volumes(msg.body, tank_ids) or operation_span(msg, tank_ids).end):
        return "inspector"
    labels = _recap_label_count(msg.body)
    if labels >= 3 and (_RECAP_SOFT_SUBJECT.search(subject) or re.search(r"(?i)\brecap\b", msg.body[:8000])):
        return "recap"
    if not msg.is_mail and labels >= 4:
        return "recap"
    return "unknown"


def propose(msg: Message, ds, *, kind: str | None = None, choice=None, linked_id: int | None = None,
            today: date | None = None) -> Proposal:
    """What this email would change. ``choice`` is the movement picked in the dialog (an id or 'new');
    ``linked_id`` is the movement the document is already filed on, used when nothing was picked."""
    today = today or date.today()
    if kind not in KIND_LABELS:
        kind = detect(msg, [t["id"] for t in ds.tanks], ds.added.get("inspectors", ()))
    if kind == "recap":
        return _propose_recap(msg, ds, choice, linked_id, today)
    if kind == "t4":
        return _propose_t4(msg, ds, choice, linked_id, today)
    if kind == "inspector":
        return _propose_inspector(msg, ds, choice, linked_id, today)
    p = Proposal(kind="unknown")
    p.notes.append("This does not look like a deal recap, a T4 nomination or an inspector report, "
                   "so nothing was read from it.")
    if isinstance(choice, int) and choice in ds.movements:
        p.mode, p.movement_id = "existing", choice
    elif linked_id in ds.movements:
        p.mode, p.movement_id = "existing", linked_id
    return p
