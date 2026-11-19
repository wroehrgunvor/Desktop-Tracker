"""Projection engine, guardrails, stage checklists and roll-ups.

The dataset is small (tens of movements per month), so every computation works on a
full in-memory snapshot loaded per request.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import lists
from .constants import (
    FINAL_REPORT, PRE_GAUGE_STAGES, STAGES, contract_bbl, default_bbl_per_unit, grade_family,
)

MISMATCH_TOL = 0.10
BALANCE_TOL = 0.05  # how far apart the two sides of a movement may be before it is flagged
LOOKAHEAD_DAYS = 14


def parse_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def deal_bbl(leg: dict) -> float | None:
    if leg.get("contract_qty") is None:
        return None
    return contract_bbl(leg["contract_qty"], leg.get("contract_unit"), leg.get("grade"), leg.get("est_bbl_per_unit"))


def effective_bbl(tank_leg: dict) -> float:
    if tank_leg.get("actual_bbl") is not None:
        return float(tank_leg["actual_bbl"])
    return float(tank_leg.get("planned_bbl") or 0.0)


# --------------------------------------------------------------------------- dataset

@dataclass
class Dataset:
    tanks: list[dict]
    movements: dict[int, dict]
    deals: dict[int, list[dict]]
    legs: dict[int, list[dict]]
    docs: dict[int, list[dict]]
    unassigned_docs: list[dict]
    gauges: list[dict]
    added: dict[str, list[str]] = field(default_factory=dict)  # what the desk added to the drop-down lists
    terms: dict[str, dict] = field(default_factory=dict)  # monthly volume of each term contract, by contract #
    done: dict[tuple[int, str], dict] = field(default_factory=dict)  # To Do lines ticked off by hand, by (movement, line)
    tank_by_id: dict[str, dict] = field(init=False)

    def __post_init__(self):
        self.tank_by_id = {t["id"]: t for t in self.tanks}


# The order deal legs take by themselves: buys, then sells, then the rest, each in the order they were entered.
DEAL_AUTO_ORDER = "CASE side WHEN 'BUY' THEN 0 WHEN 'SELL' THEN 1 ELSE 2 END, id"


def load(conn) -> Dataset:
    def rows(sql):
        return [dict(r) for r in conn.execute(sql)]

    deals, legs, docs = defaultdict(list), defaultdict(list), defaultdict(list)
    # Legs dragged into place keep that order; the rest follow automatically, buys before sells.
    for d in rows(f"SELECT * FROM deal_legs ORDER BY sort_order IS NULL, sort_order, {DEAL_AUTO_ORDER}"):
        deals[d["movement_id"]].append(d)
    for t in rows("SELECT * FROM tank_legs ORDER BY id"):
        legs[t["movement_id"]].append(t)
    unassigned = []
    # A certificate filed on the COAs tab belongs to a tank, so it is not waiting to be linked to a movement.
    filed_coas = {r["document_id"] for r in rows("SELECT document_id FROM coas")}
    for d in rows("SELECT * FROM documents ORDER BY added_at, id"):
        if d["movement_id"] is not None:
            docs[d["movement_id"]].append(d)
        elif d["id"] not in filed_coas:
            unassigned.append(d)
    movements = {
        m["id"]: m
        for m in rows("SELECT * FROM movements ORDER BY move_date, sort_order, id")
    }
    try:
        terms = {t["term_stem"]: t for t in rows("SELECT * FROM term_contracts")}
    except sqlite3.OperationalError:  # a database from before term contracts had a monthly volume
        terms = {}
    try:
        done = {(r["movement_id"], r["line"]): r for r in rows("SELECT * FROM todo_done")}
    except sqlite3.OperationalError:  # a database from before To Do lines could be ticked off
        done = {}
    return Dataset(
        terms=terms,
        done=done,
        tanks=rows("SELECT * FROM tanks ORDER BY sort_order"),
        movements=movements,
        deals=deals,
        legs=legs,
        docs=docs,
        unassigned_docs=unassigned,
        gauges=rows("SELECT * FROM gauges ORDER BY gauge_date, tank_id"),
        added=lists.added(conn),
    )


# --------------------------------------------------------------------------- projection

@dataclass
class Projection:
    start: date
    end: date
    eod: dict[date, dict[str, float]]
    prior_book: dict[tuple[date, str], float]
    tank_ids: list[str]
    # Within a day, in the order its movements are listed: what a tank holds right after each movement,
    # and the lowest and highest it stands that day (after any of its movements, or at the close).
    after: dict[tuple[int, str], float] = field(default_factory=dict)  # (movement id, tank)
    span: dict[tuple[date, str], tuple[float, float]] = field(default_factory=dict)  # (day, tank) -> (lowest, highest)

    def balance(self, day: date, tank_id: str) -> float:
        if day in self.eod:
            return self.eod[day][tank_id]
        if day < self.start:
            return 0.0
        return self.eod[self.end][tank_id]

    def extremes(self, day: date, tank_id: str) -> tuple[float, float]:
        close = self.balance(day, tank_id)
        return self.span.get((day, tank_id), (close, close))


def project(ds: Dataset, end: date, include_potential=True, skip_gauge_ids=()) -> Projection:
    """Daily end-of-day balances. A gauge on day D replaces the book balance at EOD of D.
    Also the balance after each movement in the course of its day, taking the day's movements in their order."""
    deltas: dict[tuple[date, str], float] = defaultdict(float)
    moves: dict[date, list[tuple[int, dict[str, float]]]] = defaultdict(list)  # a day's movements, in order: net per tank
    dates: list[date] = []
    for m in ds.movements.values():  # loaded by date, then the order of the rows within the day
        if m["is_potential"] and not include_potential:
            continue
        d = parse_date(m["move_date"])
        net: dict[str, float] = defaultdict(float)
        for leg in ds.legs.get(m["id"], []):
            deltas[(d, leg["tank_id"])] += effective_bbl(leg)
            net[leg["tank_id"]] += effective_bbl(leg)
            dates.append(d)
        if net:
            moves[d].append((m["id"], net))
    gauges: dict[tuple[date, str], float] = {}
    for g in ds.gauges:
        if g["id"] in skip_gauge_ids:
            continue
        d = parse_date(g["gauge_date"])
        gauges[(d, g["tank_id"])] = float(g["gauged_bbl"])
        dates.append(d)

    start = min(dates) if dates else end
    end = max(end, start)
    tank_ids = [t["id"] for t in ds.tanks]
    bal = {t: 0.0 for t in tank_ids}
    eod: dict[date, dict[str, float]] = {}
    prior: dict[tuple[date, str], float] = {}
    after: dict[tuple[int, str], float] = {}
    span: dict[tuple[date, str], tuple[float, float]] = {}

    def stands(day, t, level):
        low, high = span.get((day, t), (level, level))
        span[(day, t)] = (min(low, level), max(high, level))

    day = start
    while day <= end:
        run = dict(bal)  # as the day opens
        for mid, net in moves.get(day, ()):
            for t, v in net.items():
                if t in run:
                    run[t] += v
                    after[(mid, t)] = run[t]
                    stands(day, t, run[t])
        for t in tank_ids:
            book = bal[t] + deltas.get((day, t), 0.0)
            if (day, t) in gauges:
                prior[(day, t)] = book
                book = gauges[(day, t)]
            bal[t] = book
            if (day, t) in span:
                stands(day, t, book)
        eod[day] = dict(bal)
        day += timedelta(days=1)
    return Projection(start, end, eod, prior, tank_ids, after, span)


def horizon(ds: Dataset, today: date, extra_days=LOOKAHEAD_DAYS) -> date:
    last = today
    for m in ds.movements.values():
        d = parse_date(m["move_date"])
        if d and d > last:
            last = d
    return max(last, today) + timedelta(days=extra_days)


def limit_state(tank: dict, bal: float) -> str | None:
    if bal > tank["gross_safe_fill"] + 1e-6:
        return "danger"
    if bal < tank["min_circ"] - 1e-6:
        return "warning"
    return None


# --------------------------------------------------------------------------- deal economics

def deal_position(ds: Dataset, movement_id: int) -> dict:
    """Net commercial barrels (BUY positive, SELL negative) for a movement."""
    commercial = [d for d in ds.deals.get(movement_id, []) if d["side"] in ("BUY", "SELL")]
    buys = sells = 0.0
    known = True
    for d in commercial:
        bbl = deal_bbl(d)
        if bbl is None:
            known = False
            continue
        if d["side"] == "BUY":
            buys += bbl
        else:
            sells += bbl
    has_buy = any(d["side"] == "BUY" for d in commercial)
    has_sell = any(d["side"] == "SELL" for d in commercial)
    net = buys - sells
    gross = max(buys, sells)
    if has_buy and has_sell:
        pass_through = (not known) or (gross > 0 and abs(net) <= MISMATCH_TOL * gross)
    else:
        pass_through = False
    return {
        "commercial": bool(commercial),
        "known": known and bool(commercial),
        "buys": buys,
        "sells": sells,
        "net": net,
        "has_buy": has_buy,
        "has_sell": has_sell,
        "pass_through": pass_through,
    }


def movement_balance(ds: Dataset, movement_id: int) -> dict | None:
    """Barrels arriving on a movement (bought, or out of a tank) against barrels leaving it (sold, or into a tank).

    None when there is nothing to compare: a contract quantity is missing, or everything entered is of one kind
    (only a buy, only tank receipts, ...).
    """
    buys = sells = 0.0
    for d in ds.deals.get(movement_id, []):
        if d["side"] not in ("BUY", "SELL"):
            continue
        bbl = deal_bbl(d)
        if bbl is None:
            return None
        if d["side"] == "BUY":
            buys += bbl
        else:
            sells += bbl
    moved = [effective_bbl(leg) for leg in ds.legs.get(movement_id, [])]
    tank_out = -sum(v for v in moved if v < 0)
    tank_in = sum(v for v in moved if v > 0)
    if sum(1 for v in (buys, sells, tank_out, tank_in) if v > 0) < 2:
        return None
    arriving, leaving = buys + tank_out, sells + tank_in
    gap = abs(arriving - leaving)
    return {
        "buys": buys, "tank_out": tank_out, "sells": sells, "tank_in": tank_in,
        "arriving": arriving, "leaving": leaving, "gap": gap, "gap_pct": gap / max(arriving, leaving),
        "balanced": gap <= BALANCE_TOL * max(arriving, leaving),
    }


def _balance_side(parts: list[tuple[str, float]]) -> str:
    named = [f"{label} {_fmt(v)}" for label, v in parts if v > 0]
    total = sum(v for _, v in parts)
    return f"{_fmt(total)} bbl" + (f" ({' + '.join(named)})" if named else "")


def dominant_grade(ds: Dataset, movement_id: int) -> str | None:
    weights = defaultdict(float)
    for d in ds.deals.get(movement_id, []):
        if d.get("grade"):
            weights[d["grade"]] += abs(deal_bbl(d) or 1.0)
    if weights:
        return max(weights, key=weights.get)
    for leg in ds.legs.get(movement_id, []):
        tank = ds.tank_by_id.get(leg["tank_id"])
        if tank:
            return tank["grade"]
    return None


def suggest_provisional_leg(ds: Dataset, m: dict, proj: Projection) -> dict | None:
    pos = deal_position(ds, m["id"])
    if not pos["commercial"] or pos["pass_through"] or abs(pos["net"]) < 0.5:
        return None
    family = grade_family(dominant_grade(ds, m["id"]) or "LSFO")
    candidates = [t for t in ds.tanks if t["grade"] == family] or ds.tanks
    day = parse_date(m["move_date"])
    net = pos["net"]
    if net > 0:
        best = max(candidates, key=lambda t: t["gross_safe_fill"] - proj.balance(day, t["id"]))
    else:
        best = max(candidates, key=lambda t: proj.balance(day, t["id"]) - t["min_circ"])
    return {"tank_id": best["id"], "planned_bbl": round(net, 2)}


# --------------------------------------------------------------------------- guardrails

def _fmt(v: float) -> str:
    return f"{v:,.0f}"


def analyze(ds: Dataset, today: date, settings: dict) -> tuple[dict[int, list[dict]], Projection]:
    proj = project(ds, horizon(ds, today), include_potential=True)
    paperwork_since = parse_date(settings.get("paperwork_since")) or date.min
    out: dict[int, list[dict]] = {}
    for m in ds.movements.values():
        warns: list[dict] = []
        mid = m["id"]
        day = parse_date(m["move_date"])
        legs = ds.legs.get(mid, [])
        pos = deal_position(ds, mid)
        bostco_physical = m["location"] == "BOSTCO" and m["movement_type"] != "BOOKOUT"

        # Tank limit breach (projected, i.e. today or later): what the tank holds right after this movement, taking
        # the day's movements in the order they are listed. So a tank that goes over in the course of a day is
        # flagged on the movement that takes it over, also when a later movement brings it back by the close.
        if day >= today:
            for tank_id in sorted({leg["tank_id"] for leg in legs}):
                tank = ds.tank_by_id[tank_id]
                close = proj.balance(day, tank_id)
                bal = proj.after.get((mid, tank_id), close)
                state = limit_state(tank, bal)
                where = f"{tank_id} at {_fmt(bal)} bbl after this movement on {day:%d-%b}"
                closing = "" if abs(close - bal) < 0.5 else (
                    f"; the day closes at {_fmt(close)}" + ("" if limit_state(tank, close) else ", back within limits"))
                if state == "danger":
                    warns.append({
                        "code": "tank_limit", "severity": "danger", "tank_id": tank_id,
                        "title": f"{tank_id} over safe fill",
                        "detail": f"{where}, {_fmt(bal - tank['gross_safe_fill'])} over Gross Safe Fill "
                                  f"{_fmt(tank['gross_safe_fill'])}{closing}",
                    })
                elif state == "warning":
                    warns.append({
                        "code": "tank_limit", "severity": "warning", "tank_id": tank_id,
                        "title": f"{tank_id} below min circulation",
                        "detail": f"{where}, {_fmt(tank['min_circ'] - bal)} under Min Circ {_fmt(tank['min_circ'])}{closing}",
                    })

        # The two sides do not balance: what is bought or drawn from tanks against what is sold or put into tanks.
        # Not once the movement is Actualized: what is physically delivered rarely matches what was nominated.
        bal = movement_balance(ds, mid) if m["stage"] != "Actualized" else None
        if bal and not bal["balanced"]:
            warns.append({
                "code": "unbalanced", "severity": "warning",
                "title": "Volumes don't balance",
                "detail": f"In {_balance_side([('bought', bal['buys']), ('out of tanks', bal['tank_out'])])}, "
                          f"out {_balance_side([('sold', bal['sells']), ('into tanks', bal['tank_in'])])}: "
                          f"{_fmt(bal['gap'])} bbl apart ({bal['gap_pct']:.0%})",
                "gap_bbl": round(bal["gap"]),
            })

        # Unallocated BOSTCO deal. A movement with both a buy and a sell does not need a tank:
        # the product goes straight from one counterparty to the other.
        if (bostco_physical and not legs and pos["commercial"] and not (pos["has_buy"] and pos["has_sell"])
                and m["stage"] in ("Booked", "Planned")):
            suggestion = suggest_provisional_leg(ds, m, proj) if pos["known"] else None
            detail = "BOSTCO deal has no tank allocation"
            if suggestion:
                detail += f" — suggest {suggestion['planned_bbl']:+,.0f} bbl in {suggestion['tank_id']}"
            elif not pos["known"]:
                detail += " — enter contract quantity to estimate barrels"
            warns.append({
                "code": "unallocated", "severity": "warning",
                "title": "Unallocated BOSTCO deal", "detail": detail,
                "action": {"type": "provisional_leg", **suggestion} if suggestion else None,
            })

        # Open paperwork
        if paperwork_since <= day < today:
            missing = paperwork_gaps(ds, m)
            if missing:
                warns.append({
                    "code": "paperwork", "severity": "info",
                    "title": "Open paperwork", "detail": "Missing " + ", ".join(missing),
                    "missing": missing,
                })
        out[mid] = warns
    return out, proj


def is_physical(m: dict) -> bool:
    """Oil actually moves on everything but a bookout — including a movement type added in Settings."""
    return m["movement_type"] != "BOOKOUT"


def has_final_report(ds: Dataset, movement_id: int) -> bool:
    return any(d["doc_type"] == FINAL_REPORT for d in ds.docs.get(movement_id, []))


def paperwork_gaps(ds: Dataset, m: dict) -> list[str]:
    """What a movement that is past its date still needs before it can be forgotten about."""
    missing = []
    if not (m.get("linkage") or "").strip():
        missing.append("Linkage")
    legs = ds.legs.get(m["id"], [])
    if any(leg["actual_bbl"] is None for leg in legs):
        missing.append("Actual bbl")
    # The one document every physical movement ends with is the inspector's final report.
    if is_physical(m) and not has_final_report(ds, m["id"]):
        missing.append(FINAL_REPORT)
    return missing


# --------------------------------------------------------------------------- stage checklist & reminders

def stage_checklist(ds: Dataset, m: dict) -> list[dict]:
    mid = m["id"]
    deals = ds.deals.get(mid, [])
    legs = ds.legs.get(mid, [])
    bostco = m["location"] == "BOSTCO" and m["movement_type"] != "BOOKOUT"
    physical = is_physical(m)
    transport = (m.get("transport") or "").strip()
    pos = deal_position(ds, mid)

    # label, met, and the key the To Do list knows the item by (TODO_TEXT)
    steps = {
        "Booked": [
            ("Deal leg(s) logged", bool(deals), "deal"),
            ("Quantities entered", all(d.get("contract_qty") is not None for d in deals) if deals else False, "qty"),
        ],
        "Planned": [
            ("Tank allocation assigned",
             bool(legs) or not bostco or (pos["has_buy"] and pos["has_sell"]), "tank"),
        ],
        "Nominated": [
            ("Transport nominated (not TBN)", bool(transport) and transport.upper() != "TBN", "transport"),
            ("Inspector appointed", bool(m.get("inspector")), "inspector"),
        ],
        "Gauged": [
            ("Shore actual bbl on every tank leg",
             all(leg["actual_bbl"] is not None for leg in legs) if legs else not bostco, "actuals"),
        ],
        "Actualized": [
            ("Linkage confirmed", bool((m.get("linkage") or "").strip()), "linkage"),
        ],
    }
    if bostco:
        steps["Nominated"].append(("T4 # assigned", bool((m.get("t4_number") or "").strip()), "t4"))
    if physical:
        steps["Actualized"].append(("Inspector's final report on file", has_final_report(ds, mid), "report"))

    current = STAGES.index(m["stage"])
    return [
        {
            "stage": stage,
            "reached": i <= current,
            "items": [{"label": label, "ok": bool(ok), "key": key} for label, ok, key in steps[stage]],
        }
        for i, stage in enumerate(STAGES)
    ]


def stage_gaps(ds: Dataset, m: dict) -> list[str]:
    """Unmet requirements for every stage up to and including the current one."""
    gaps = []
    for step in stage_checklist(ds, m):
        if step["reached"]:
            gaps.extend(f"{step['stage']}: {it['label']}" for it in step["items"] if not it["ok"])
    return gaps


def incoterm_reminders(ds: Dataset, m: dict) -> list[dict]:
    laycan = parse_date(m.get("window_start")) or parse_date(m["move_date"])
    transport = (m.get("transport") or "").strip()
    vessel_named = bool(transport) and transport.upper() != "TBN"
    docs = {d["doc_type"] for d in ds.docs.get(m["id"], [])}
    has_t4 = bool((m.get("t4_number") or "").strip())
    has_inspector = bool(m.get("inspector"))
    out = []
    seen = set()
    for d in ds.deals.get(m["id"], []):
        inco, side = d.get("incoterm"), d["side"]
        if inco not in ("FOB", "DAP", "CIF") or side not in ("BUY", "SELL"):
            continue
        key = (inco, side, bool(d.get("is_platts_window")))
        if key in seen:
            continue
        seen.add(key)
        who = d.get("counterparty") or "counterparty"
        items = []

        def item(text, ok, key, by, due=None):
            # key: what it is about, as the stage checklist names it; by: ours to do ("us") or the counterparty's ("them")
            items.append({"text": text, "due": due.isoformat() if due else None, "ok": ok, "key": key, "by": by})

        day_before = laycan - timedelta(days=1) if laycan else None
        if inco == "FOB" and side == "SELL":
            platts = bool(d.get("is_platts_window"))
            item("Our BOSTCO terminal nomination" + (" (72h pre-laycan, Platts window)" if platts else ""),
                 has_t4, "t4", "us", laycan - timedelta(days=3) if platts and laycan else None)
            item(f"COA to {who} (day before laycan)", "COA" in docs, "coa", "us", day_before)
            item(f"{who} nominates vessel/barge", vessel_named, "transport", "them")
        elif inco == "FOB" and side == "BUY":
            item(f"We nominate vessel/barge to {who}", vessel_named, "transport", "us")
            item(f"{who} terminal nomination + COA (day before laycan)", "COA" in docs, "coa", "them", day_before)
        elif side == "BUY":  # DAP / CIF purchase: seller delivers to us
            item(f"{who} nominates vessel/barge/railcars & ETA", vessel_named, "transport", "them")
            item("We clear dock/track at terminal", has_t4, "t4", "us")
            item("We appoint inspector", has_inspector, "inspector", "us")
        else:  # DAP / CIF sale: we deliver
            item(f"We nominate vessel/barge/railcars & ETA to {who}", vessel_named, "transport", "us")
            item(f"{who} clears dock/track & appoints inspector", has_inspector, "inspector", "them")
        out.append({"incoterm": inco, "side": side, "counterparty": d.get("counterparty"), "deal_id": d["id"],
                    "items": items})
    return out


# --------------------------------------------------------------------------- the To Do list

TODO_TEXT = {
    "deal": "Log the deal leg(s)", "qty": "Enter the contract quantities", "tank": "Assign a tank",
    "transport": "Name the transport (still TBN)", "inspector": "Appoint the inspector", "t4": "Get the T4 #",
    "actuals": "Enter the shore actuals", "linkage": "Confirm the linkage",
    "report": "File the inspector's final report",
}
PAPERWORK_KEYS = {"Linkage": "linkage", "Actual bbl": "actuals", FINAL_REPORT: "report"}
# Deal legs ticked as having a price adjustment: the box on the leg, the To Do key, and what the line calls it.
ADJUSTMENTS = (("api_slider", "api_adj", "API"), ("visc_slider", "visc_adj", "viscosity"))
ADJUSTMENT_HINT = ("Work it out on the Adjustments tab from the final inspection figures. "
                   "HELM keeps no prices, so tick this line off once it is settled.")
TODO_GROUPS = ("overdue", "today", "tomorrow", "week", "later", "closeout")


def _todo_group(due: date, today: date) -> str:
    days = (due - today).days
    if days < 0:
        return "overdue"
    if days <= 1:
        return "tomorrow" if days else "today"
    return "week" if days <= 7 else "later"


def todo(ds: Dataset, today: date, warnings: dict[int, list[dict]], since: date = date.min) -> list[dict]:
    """Every open action, one line each, in the order it is needed. The list is not stored: a line goes when its
    data is in. A line can also be ticked off by hand (ds.done); it is then returned with who did so and when
    under "done", for the caller to leave off the list, and stays that way until it is put back.

    A movement still to come: what the stage checklist wants before the move (deal, tank, transport, inspector, T4 #),
    with the incoterm saying whose job each is and when (COA the day before laycan, ...), needed by the laycan
    unless the incoterm rule gives a date; and its tank-limit and not-balanced flags.
    A movement whose date has passed: what is left to close it out (the paperwork rule), and, for each deal leg
    ticked as having an API or viscosity slider, working out that adjustment. Nothing about an adjustment is stored,
    so that line only goes when it is ticked off (or the box on the leg is unticked). Like the paperwork, it is
    left alone for movements before `since`.

    "line" names a line within its movement, and is what a tick is kept under: the checklist key ("tank", "report",
    "unbalanced"); for an incoterm's line or an adjustment the key and the deal leg it comes from ("coa:leg12"), so
    the COA to one counterparty is not the COA to another; for a tank limit the tank and which limit
    ("tank_limit:30-1:warning").
    """
    order = {g: i for i, g in enumerate(TODO_GROUPS)}
    out = []
    for m in ds.movements.values():
        mid = m["id"]
        day = parse_date(m["move_date"])
        warns = warnings.get(mid, [])
        lines: list[tuple] = []  # key, text, whose job, needed by, severity, detail, line
        flags = [(w["code"], w["title"], "us", day, w["severity"], w["detail"],
                  f"tank_limit:{w['tank_id']}:{w['severity']}" if w["code"] == "tank_limit" else w["code"])
                 for w in warns if w["code"] in ("tank_limit", "unbalanced")]
        if day < today:
            lines += flags  # only not-balanced: a tank limit is flagged from today on
            for w in warns:
                if w["code"] == "paperwork":
                    lines += [(PAPERWORK_KEYS[x], TODO_TEXT[PAPERWORK_KEYS[x]], "us", day, None, None, PAPERWORK_KEYS[x])
                              for x in w["missing"]]
            if day >= since:
                for d in ds.deals.get(mid, []):
                    whom = f" with {d['counterparty']}" if d.get("counterparty") else ""
                    lines += [(key, f"Work out the {name} adjustment{whom}", "us", day, None, ADJUSTMENT_HINT,
                               f"{key}:leg{d['id']}") for box, key, name in ADJUSTMENTS if d.get(box)]
        elif m["stage"] != "Actualized":
            laycan = parse_date(m.get("window_start")) or day
            bostco = m["location"] == "BOSTCO" and m["movement_type"] != "BOOKOUT"
            covered = set()  # checklist items the incoterm already words, with whose job they are
            for reminder in incoterm_reminders(ds, m):
                for it in reminder["items"]:
                    if it["key"] == "t4" and not bostco:
                        continue  # a T4 # is BOSTCO's
                    covered.add(it["key"])
                    if not it["ok"]:
                        lines.append((it["key"], it["text"], it["by"], parse_date(it["due"]) or laycan, None, None,
                                      f"{it['key']}:leg{reminder['deal_id']}"))
            unmet = [it["key"] for step in stage_checklist(ds, m) if step["stage"] in PRE_GAUGE_STAGES
                     for it in step["items"] if not it["ok"]]
            hint = next((w["detail"] for w in warns if w["code"] == "unallocated"), None)
            for key in unmet:
                if key not in covered and not (key == "qty" and "deal" in unmet):
                    lines.append((key, TODO_TEXT[key], "us", laycan, None, hint if key == "tank" else None, key))
            lines += flags
        counterparties = list(dict.fromkeys(
            d["counterparty"] for d in ds.deals.get(mid, []) if d.get("counterparty") and d["side"] != "INTERNAL"))
        seen = set()
        for key, text, by, due, severity, detail, line in lines:
            if text in seen:
                continue
            seen.add(text)
            mark = ds.done.get((mid, line))
            out.append({
                "line": line,
                "done": {"by": mark["done_by"], "at": mark["done_at"]} if mark else None,
                "movement_id": mid, "move_code": m["move_code"], "move_date": m["move_date"],
                "description": (m.get("description") or "").strip().split("\n")[0].strip(),
                "movement_type": m["movement_type"], "transport": m.get("transport"), "stage": m["stage"],
                "is_potential": bool(m["is_potential"]), "counterparties": counterparties,
                "key": key, "text": text, "by": by, "due": due.isoformat(),
                "group": "closeout" if day < today else _todo_group(due, today),
                "severity": severity, "detail": detail,
            })
    out.sort(key=lambda x: (order[x["group"]], x["due"], x["move_date"], x["movement_id"], x["by"] != "us"))
    return out


# --------------------------------------------------------------------------- serialisation

def leg_view(leg: dict) -> dict:
    v = dict(leg)
    v["effective_bbl"] = effective_bbl(leg)
    v["is_actual"] = leg["actual_bbl"] is not None
    v["delta_vs_planned"] = (
        leg["actual_bbl"] - leg["planned_bbl"]
        if leg["actual_bbl"] is not None and leg["planned_bbl"] is not None else None
    )
    v["outturn_pct"] = (
        (leg["actual_bbl"] - leg["bol_bbl"]) / abs(leg["bol_bbl"]) * 100
        if leg["actual_bbl"] is not None and leg["bol_bbl"] else None
    )
    return v


def deal_view(d: dict) -> dict:
    v = dict(d)
    v["bbl_equiv"] = deal_bbl(d)
    v["default_bbl_per_unit"] = default_bbl_per_unit(d.get("contract_unit"), d.get("grade"))
    return v


def movement_summary(ds: Dataset, m: dict, warnings: list[dict]) -> dict:
    s = dict(m)
    s["is_potential"] = bool(m["is_potential"])
    s["deals"] = [deal_view(d) for d in ds.deals.get(m["id"], [])]
    s["tank_legs"] = [leg_view(t) for t in ds.legs.get(m["id"], [])]
    docs = ds.docs.get(m["id"], [])
    s["doc_count"] = len(docs)
    s["doc_types"] = sorted({d["doc_type"] for d in docs})
    s["warnings"] = warnings
    return s


def tank_strip(ds: Dataset, proj: Projection, today: date) -> list[dict]:
    out = []
    for t in ds.tanks:
        current = proj.balance(today, t["id"])
        worst = None
        first: dict[str, str] = {}
        for i in range(0, LOOKAHEAD_DAYS + 1):
            day = today + timedelta(days=i)
            low, high = proj.extremes(day, t["id"])  # in the course of the day, not only at its close
            state = limit_state(t, high) if limit_state(t, high) == "danger" else limit_state(t, low)
            if state:
                first.setdefault(state, day.isoformat())
            if state == "danger":
                excess = high - t["gross_safe_fill"]
                if worst is None or worst["kind"] != "danger" or excess > worst["excess"]:
                    worst = {"kind": "danger", "date": day.isoformat(), "bbl": high, "excess": excess}
            elif state == "warning" and (worst is None or worst["kind"] == "warning"):
                short = t["min_circ"] - low
                if worst is None or short > worst["excess"]:
                    worst = {"kind": "warning", "date": day.isoformat(), "bbl": low, "excess": short}
        if worst:
            worst["since"] = first[worst["kind"]]  # first day of that breach within the look-ahead
        out.append({
            **t,
            "current_bbl": current,
            "pct_net": current / t["gross_safe_fill"] * 100 if t["gross_safe_fill"] else 0,
            "ullage_bbl": t["gross_safe_fill"] - current,
            "worst_breach": worst,
            "lookahead_days": LOOKAHEAD_DAYS,
        })
    return out


LIFTED_STAGES = ("Gauged", "Actualized")  # the oil has moved


def term_summary(ds: Dataset, month: str | None = None) -> list[dict]:
    """Term contracts and their liftings; for `month` (YYYY-MM), what was lifted and what is still scheduled
    against the contract's monthly volume. Liftings count at their contract quantity."""
    groups: dict[str, dict] = {}
    for mid, deals in ds.deals.items():
        m = ds.movements.get(mid)
        if not m:
            continue
        for d in deals:
            stem = d.get("term_stem")
            if not stem:
                continue
            g = groups.setdefault(stem, {
                "term_stem": stem, "sides": set(), "counterparties": set(), "grades": set(),
                "liftings": [],
            })
            g["sides"].add(d["side"])
            if d.get("counterparty"):
                g["counterparties"].add(d["counterparty"])
            if d.get("grade"):
                g["grades"].add(d["grade"])
            g["liftings"].append({
                "lifting_no": d.get("term_lifting_no"),
                "trade_number": d.get("trade_number"),
                "movement_id": mid,
                "move_code": m["move_code"],
                "move_date": m["move_date"],
                "stage": m["stage"],
                "grade": d.get("grade"),
                "bbl_equiv": deal_bbl(d),
                "description": m.get("description"),
            })
    out = []
    for g in groups.values():
        lifts = sorted(g["liftings"], key=lambda x: (x["lifting_no"] or 0, x["move_date"]))
        numbers = [x["lifting_no"] for x in lifts if x["lifting_no"] is not None]
        contract = ds.terms.get(g["term_stem"])
        in_month = [x for x in lifts if month and x["move_date"][:7] == month]
        lifted = sum(x["bbl_equiv"] or 0 for x in in_month if x["stage"] in LIFTED_STAGES)
        scheduled = sum(x["bbl_equiv"] or 0 for x in in_month if x["stage"] not in LIFTED_STAGES)
        # A monthly volume in MT is converted at the grade of the contract's latest lifting.
        grade = max(lifts, key=lambda x: x["move_date"])["grade"]
        monthly_bbl = contract_bbl(contract["monthly_qty"], contract["monthly_unit"], grade) if contract else None
        out.append({
            "monthly_qty": contract["monthly_qty"] if contract else None,
            "monthly_unit": contract["monthly_unit"] if contract else None,
            "month": {
                "month": month, "liftings": len(in_month), "lifted_bbl": lifted, "scheduled_bbl": scheduled,
                "monthly_bbl": monthly_bbl,
                "remaining_bbl": monthly_bbl - lifted - scheduled if monthly_bbl is not None else None,
            },
            "term_stem": g["term_stem"],
            "side": "/".join(sorted(g["sides"])),
            "counterparty": ", ".join(sorted(g["counterparties"])) or None,
            "grade": ", ".join(sorted(g["grades"])) or None,
            "lifting_count": len(lifts),
            "latest_lifting_no": max(numbers) if numbers else None,
            "last_date": max(x["move_date"] for x in lifts),
            "total_bbl": sum(x["bbl_equiv"] or 0 for x in lifts),
            "missing_numbers": sorted(set(range(1, max(numbers) + 1)) - set(numbers)) if numbers else [],
            "liftings": lifts,
        })
    # contracts with something in the month first, then the most recently lifted
    out.sort(key=lambda g: g["last_date"], reverse=True)
    out.sort(key=lambda g: not (g["month"]["liftings"] or g["monthly_qty"]))
    return out


def next_move_code(conn, move_date) -> str:
    d = parse_date(move_date)
    prefix = f"FO-{d:%y%m}-"
    best = 0
    for row in conn.execute("SELECT move_code FROM movements WHERE move_code LIKE ?", (prefix + "%",)):
        tail = row["move_code"][len(prefix):]
        if tail.isdigit():
            best = max(best, int(tail))
    return f"{prefix}{best + 1:03d}"
