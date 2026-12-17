"""Projection engine, guardrails, stage checklists and roll-ups.

The dataset is small (tens of movements per month), so every computation works on a
full in-memory snapshot loaded per request.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import bostco, bostco_dock_log, lists, platts_specs
from .constants import (
    FINAL_REPORT, INCOTERM_INFO, PRE_GAUGE_STAGES, SEA_INCOTERMS, SEA_TO_ANY_INCOTERM, STAGES, contract_bbl,
    default_bbl_per_unit, default_critical_heel, grade_family, has_location, primary_location,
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
    terms: dict[str, dict] = field(default_factory=dict)  # term contracts, by contract # (term_stem)
    term_months: dict[tuple[str, str], dict] = field(default_factory=dict)  # per-month overrides, by (term_stem, YYYY-MM)
    done: dict[tuple[int, str], dict] = field(default_factory=dict)  # To Do lines ticked off by hand, by (movement, line)
    units: dict[int, list[dict]] = field(default_factory=dict)  # per-delivery vessels & barges, by movement_id
    tank_coas: dict[str, dict] = field(default_factory=dict)  # latest COA per shore tank_id (with parsed specs_list)
    tank_coas_by_tank: dict[str, list[dict]] = field(default_factory=dict)  # all COAs per tank_id (sample_date DESC, id DESC)
    coas: list[dict] = field(default_factory=list)  # all filed COA rows
    delays_by_move: dict[int, list[dict]] = field(default_factory=dict)  # movement_delays grouped by movement_id
    dock_logs_by_move: dict[int, dict] = field(default_factory=dict)  # latest BOSTCO Dock Scheduler row per linked movement
    dock_rate_obs: list[dict] = field(default_factory=list)  # finished dock-log visits (dock, kind, direction, bbls, hours)
    platts_checks: dict[int, dict] = field(default_factory=dict)  # populated during analyze() for Platts SELL moves
    bostco_checks: dict[int, dict] = field(default_factory=dict)  # populated during analyze() for terminal/TSA execution checks
    month_ends: dict[str, dict] = field(default_factory=dict)  # month-end reconciliation state, by YYYY-MM
    month_end_docs: dict[str, list[dict]] = field(default_factory=dict)  # month-end reconciliation documents, by YYYY-MM
    tank_by_id: dict[str, dict] = field(init=False)

    def __post_init__(self):
        self.tank_by_id = {t["id"]: t for t in self.tanks}


# The order deal legs take by themselves: buys, then sells, then the rest, each in the order they were entered.
DEAL_AUTO_ORDER = "CASE side WHEN 'BUY' THEN 0 WHEN 'SELL' THEN 1 ELSE 2 END, id"


def load(conn) -> Dataset:
    def rows(sql):
        return [dict(r) for r in conn.execute(sql)]

    deals, legs, docs, units = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list)
    # Legs dragged into place keep that order; the rest follow automatically, buys before sells.
    for d in rows(f"SELECT * FROM deal_legs ORDER BY sort_order IS NULL, sort_order, {DEAL_AUTO_ORDER}"):
        deals[d["movement_id"]].append(d)
    for t in rows("SELECT * FROM tank_legs ORDER BY id"):
        legs[t["movement_id"]].append(t)
    try:
        unit_rows = rows("SELECT * FROM delivery_units ORDER BY sort_order, id")
    except sqlite3.OperationalError:
        unit_rows = []
    for u in unit_rows:
        units[u["movement_id"]].append(u)
    unassigned = []
    # A certificate filed on the COAs tab or against a delivery vessel/barge is already filed, not waiting.
    try:
        coa_rows = rows("SELECT * FROM coas ORDER BY sample_date DESC, id DESC")
    except sqlite3.OperationalError:
        coa_rows = []
    filed_coas = {r["document_id"] for r in coa_rows}
    filed_coas.update(u["document_id"] for u in unit_rows if u.get("document_id") is not None)
    tank_coas: dict[str, dict] = {}
    tank_coas_by_tank: dict[str, list[dict]] = defaultdict(list)
    for r in coa_rows:
        tid = r.get("tank_id")
        if tid:
            try:
                sp = json.loads(r.get("specs") or "[]")
            except (TypeError, ValueError):
                sp = []
            entry = {**r, "specs_list": sp if isinstance(sp, list) else []}
            tank_coas_by_tank[tid].append(entry)
            if tid not in tank_coas:
                tank_coas[tid] = entry
    try:
        me_rows = rows("SELECT * FROM month_ends")
    except sqlite3.OperationalError:
        me_rows = []
    month_ends = {r["month"]: r for r in me_rows}
    try:
        me_doc_links = rows("SELECT month, document_id FROM month_end_docs")
    except sqlite3.OperationalError:
        me_doc_links = []
    doc_to_me_month = {r["document_id"]: r["month"] for r in me_doc_links}
    month_end_docs: dict[str, list[dict]] = defaultdict(list)

    for d in rows("SELECT * FROM documents ORDER BY added_at, id"):
        if d["movement_id"] is not None:
            docs[d["movement_id"]].append(d)
        elif d["id"] in doc_to_me_month:
            month_end_docs[doc_to_me_month[d["id"]]].append(d)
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
        term_months = {(r["term_stem"], r["month"]): r for r in rows("SELECT * FROM term_months")}
    except sqlite3.OperationalError:
        term_months = {}
    try:
        done = {(r["movement_id"], r["line"]): r for r in rows("SELECT * FROM todo_done")}
    except sqlite3.OperationalError:  # a database from before To Do lines could be ticked off
        done = {}
    delays_by_move: dict[int, list[dict]] = defaultdict(list)
    try:
        for dr in rows("SELECT * FROM movement_delays ORDER BY id"):
            if dr.get("movement_id") is not None:
                delays_by_move[dr["movement_id"]].append(dr)
    except sqlite3.OperationalError:
        pass
    dock_logs_by_move, dock_rate_obs = bostco_dock_log.load_for_dataset(conn)
    return Dataset(
        dock_logs_by_move=dock_logs_by_move,
        dock_rate_obs=dock_rate_obs,
        terms=terms,
        term_months=term_months,
        done=done,
        units=units,
        tank_coas=tank_coas,
        tank_coas_by_tank=dict(tank_coas_by_tank),
        coas=coa_rows,
        delays_by_move=dict(delays_by_move),
        month_ends=month_ends,
        month_end_docs=dict(month_end_docs),
        tanks=[{**r, "critical_heel": tank_critical_heel(r)} for r in rows("SELECT * FROM tanks ORDER BY sort_order")],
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


def project(
    ds: Dataset,
    end: date,
    include_potential=True,
    skip_gauge_ids=(),
    exclude_movement_ids=(),
) -> Projection:
    """Daily end-of-day balances. A gauge on day D replaces the book balance at EOD of D.
    Also the balance after each movement in the course of its day, taking the day's movements in their order."""
    excl_moves = set(exclude_movement_ids) if exclude_movement_ids else set()
    deltas: dict[tuple[date, str], float] = defaultdict(float)
    moves: dict[date, list[tuple[int, dict[str, float]]]] = defaultdict(list)  # a day's movements, in order: net per tank
    dates: list[date] = []
    for m in ds.movements.values():  # loaded by date, then the order of the rows within the day
        if m["id"] in excl_moves:
            continue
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
    for g in ds.gauges:
        d = parse_date(g["gauge_date"])
        if d and d > last:
            last = d
    return max(last, today) + timedelta(days=extra_days)


def month_last_day(ym: str) -> date:
    """Last calendar day of a YYYY-MM month (handles 28/29/30/31-day months)."""
    s = str(ym or "").strip()
    if len(s) != 7 or s[4] != "-":
        raise ValueError(f"Invalid month {ym!r} (expected YYYY-MM)")
    y, m = int(s[:4]), int(s[5:7])
    if m < 1 or m > 12:
        raise ValueError(f"Invalid month {ym!r}")
    if m == 12:
        return date(y, 12, 31)
    return date(y, m + 1, 1) - timedelta(days=1)


def month_end_summary(ds: Dataset, proj: Projection, ym: str) -> dict:
    """BOSTCO ending gauges, book comparison, reconciliation status and paperwork for one YYYY-MM month."""
    end_day = month_last_day(ym)
    end_iso = end_day.isoformat()
    me = ds.month_ends.get(ym) or {}
    docs = ds.month_end_docs.get(ym, [])
    day_gauges = {g["tank_id"]: g for g in ds.gauges if g["gauge_date"] == end_iso}
    has_moves_on_or_before = any(
        (md := parse_date(m["move_date"])) is not None and md <= end_day and bool(ds.legs.get(m["id"]))
        for m in ds.movements.values()
    )
    has_prior_history = end_day > proj.start or has_moves_on_or_before

    tanks_map: dict[str, dict] = {}
    tanks_list: list[dict] = []
    lsfo_bbl = 0.0
    hsfo_bbl = 0.0
    variances: list[float] = []
    lsfo_variances: list[float] = []
    hsfo_variances: list[float] = []
    gauged_count = 0

    for t in ds.tanks:
        tid = t["id"]
        g = day_gauges.get(tid)
        if g is not None:
            gauged_count += 1
            gauged_bbl = float(g["gauged_bbl"])
            prior = proj.prior_book.get((end_day, tid)) if has_prior_history else None
            book_bbl = float(prior) if prior is not None else None
            variance_bbl = round(gauged_bbl - book_bbl, 2) if book_bbl is not None else None
            if variance_bbl is not None:
                variances.append(variance_bbl)
                if t["grade"] == "HSFO":
                    hsfo_variances.append(variance_bbl)
                else:
                    lsfo_variances.append(variance_bbl)
            eff = gauged_bbl
        else:
            gauged_bbl = None
            book_bbl = float(proj.balance(end_day, tid))
            variance_bbl = None
            eff = book_bbl

        if t["grade"] == "HSFO":
            hsfo_bbl += eff
        else:
            lsfo_bbl += eff

        entry = {
            "tank_id": tid,
            "grade": t["grade"],
            "gross_safe_fill": t["gross_safe_fill"],
            "min_circ": t["min_circ"],
            "gauged_bbl": gauged_bbl,
            "gauge_id": g["id"] if g else None,
            "gauge_notes": g.get("notes") if g else None,
            "book_bbl": book_bbl,
            "effective_bbl": eff,
            "variance_bbl": variance_bbl,
            "state": limit_state(t, eff),
        }
        tanks_map[tid] = entry
        tanks_list.append(entry)

    return {
        "month": ym,
        "end_date": end_iso,
        "reconciled": bool(me.get("reconciled")),
        "reconciled_at": me.get("reconciled_at"),
        "lsfo_linkage": me.get("lsfo_linkage"),
        "hsfo_linkage": me.get("hsfo_linkage"),
        "notes": me.get("notes"),
        "updated_at": me.get("updated_at"),
        "updated_by": me.get("updated_by"),
        "tanks": tanks_map,
        "tanks_list": tanks_list,
        "gauged_count": gauged_count,
        "total_tanks": len(ds.tanks),
        "has_gauges": gauged_count > 0,
        "lsfo_bbl": round(lsfo_bbl, 2),
        "hsfo_bbl": round(hsfo_bbl, 2),
        "lsfo_variance_bbl": round(sum(lsfo_variances), 2) if lsfo_variances else None,
        "hsfo_variance_bbl": round(sum(hsfo_variances), 2) if hsfo_variances else None,
        "net_variance_bbl": round(sum(variances), 2) if variances else None,
        "doc_count": len(docs),
        "doc_types": sorted({d["doc_type"] for d in docs}),
        "documents": [
            {
                "id": d["id"],
                "doc_type": d["doc_type"],
                "filename": d["filename"],
                "rel_path": d["rel_path"],
                "added_at": d["added_at"],
                "notes": d.get("notes"),
            }
            for d in docs
        ],
    }


def tank_critical_heel(tank: dict) -> float:
    """Unpumpable critical-zone floor (bbl). Falls back to 1k / 2k / 3k by tank size if unset."""
    if tank.get("critical_heel") is not None:
        return max(0.0, float(tank["critical_heel"]))
    return default_critical_heel(tank["gross_safe_fill"], tank.get("min_circ"))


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
    tol = BALANCE_TOL
    for d in ds.deals.get(movement_id, []):
        tc = ds.terms.get(d.get("term_stem") or "")
        if tc and tc.get("tolerance_pct") is not None:
            tol = max(tol, float(tc["tolerance_pct"]) / 100.0)
    return {
        "buys": buys, "tank_out": tank_out, "sells": sells, "tank_in": tank_in,
        "arriving": arriving, "leaving": leaving, "gap": gap, "gap_pct": gap / max(arriving, leaving),
        "balanced": gap <= tol * max(arriving, leaving),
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
    bostco_warns, bostco_checks = bostco.evaluate_schedule(ds, proj, today)
    ds.bostco_checks = bostco_checks
    paperwork_since = parse_date(settings.get("paperwork_since")) or date.min
    out: dict[int, list[dict]] = {}
    for m in ds.movements.values():
        warns: list[dict] = []
        mid = m["id"]
        day = parse_date(m["move_date"])
        legs = ds.legs.get(mid, [])
        pos = deal_position(ds, mid)
        bostco_physical = has_location(m, "BOSTCO") and m["movement_type"] != "BOOKOUT"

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

        # Platts outbound delivery spec check (upcoming deals only: flags when assigned tank/blend/barge is off-spec)
        pcheck = platts_specs.evaluate_movement(ds, m, today)
        if pcheck is not None:
            ds.platts_checks[mid] = pcheck
            bw = pcheck.get("board_warning")
            if bw:
                warns.append(bw)
            # Keep the existing off-spec alarm and its acknowledged To Do identity
            # distinct from obtaining a representative assay. Only the current
            # result counts: a measured cargo may supersede a shore prediction.
            unresolved = [(leg, r) for leg in pcheck["legs"] for r in leg["rows"]
                          if r["status"] == "unverified" and r["key"] in platts_specs.SEDIMENT_LABELS]
            assays = list(dict.fromkeys(r["short"] for _, r in unresolved))
            pcheck["unverified_assays"] = assays
            if assays:
                details = []
                for leg, r in unresolved:
                    side = "loaded" if r.get("loaded_status") else "shore"
                    details.append(f"{leg.get(side + '_label') or leg['profile_short']}: {r['label']} — "
                                   f"{r.get(side + '_reading') or 'not reported'} ({r['limit']}). {r['note'] or ''}".strip())
                names = ", ".join(assays)
                warns.append({"code": "platts_verify", "severity": "warning",
                              "title": f"Platts: {names} unverified — obtain a representative lab result",
                              "short": f"{names} unverified", "detail": "; ".join(dict.fromkeys(details))})

        # BOSTCO / Terminal lockout, working-ullage & TSA guardrails
        for bw in bostco_warns.get(mid, ()):
            warns.append(bw)

        # Open paperwork
        if paperwork_since <= day and in_closeout(ds, m, today):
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


def in_closeout(ds: Dataset, m: dict, today: date) -> bool:
    day = parse_date(m["move_date"])
    if day > today:
        return False
    if not has_location(m, "BOSTCO") or not is_physical(m):
        return day < today
    legs = ds.legs.get(m["id"], [])
    return bool(m["stage"] in ("Gauged", "Actualized") or m.get("completed_at")
                or has_final_report(ds, m["id"])
                or (legs and all(l["actual_bbl"] is not None for l in legs)))


def paperwork_gaps(ds: Dataset, m: dict) -> list[str]:
    """What a movement that is past its date still needs before it can be forgotten about."""
    missing = []
    if not (m.get("linkage") or "").strip():
        missing.append("Linkage")
    legs = ds.legs.get(m["id"], [])
    sides = {d["side"] for d in ds.deals.get(m["id"], []) if d["side"] in ("BUY", "SELL")}
    shore_expected = has_location(m, "BOSTCO") and is_physical(m) and (
        len(sides) == 1 or m["movement_type"] == "TANK TRANSFER")
    if any(leg["actual_bbl"] is None for leg in legs) or (not legs and shore_expected):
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
    bostco = has_location(m, "BOSTCO") and m["movement_type"] != "BOOKOUT"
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
        ] if physical else [],
        "Gauged": [
            ("Shore actual bbl on every tank leg",
             all(leg["actual_bbl"] is not None for leg in legs) if legs else not bostco or (pos["has_buy"] and pos["has_sell"]), "actuals"),
        ],
        "Actualized": [
            ("Linkage confirmed", bool((m.get("linkage") or "").strip()), "linkage"),
        ],
    }
    if m["movement_type"] == "TANK TRANSFER":
        steps["Nominated"] = [it for it in steps["Nominated"] if it[2] != "transport"]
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


LEGACY_INCOTERM_INFO = {
    "DES": {
        "name": "Delivered Ex Ship (legacy; Incoterms 2020 uses DAP)",
        "mode": "sea",
        "rule": "Seller delivers on arriving vessel at destination port & bears sea risk; buyer clears import & discharges.",
    },
}


def incoterm_reminders(ds: Dataset, m: dict) -> list[dict]:
    if not is_physical(m):
        return []
    laycan = parse_date(m.get("window_start")) or parse_date(m["move_date"])
    bostco = has_location(m, "BOSTCO") and m["movement_type"] != "BOOKOUT"
    mtype = m.get("movement_type") or ""
    transport = (m.get("transport") or "").strip()
    vessel_named = bool(transport) and transport.upper() != "TBN"
    docs = {d["doc_type"] for d in ds.docs.get(m["id"], [])}
    has_t4 = bool((m.get("t4_number") or "").strip())
    has_inspector = bool(m.get("inspector"))
    has_shipping_doc = bool(docs & {"BOL", FINAL_REPORT, "Invoice"})
    out = []
    for d in ds.deals.get(m["id"], []):
        inco, side = (d.get("incoterm") or "").strip().upper(), d["side"]
        if not inco or inco == "N/A" or side not in ("BUY", "SELL"):
            continue
        platts = bool(d.get("is_platts_window"))
        who = d.get("counterparty") or "counterparty"
        items = []

        def item(text, ok, key, by, due=None):
            # key: what it is about, as the stage checklist names it; by: ours to do ("us") or the counterparty's ("them")
            if key == "coa" and by == "us":
                # Filing a certificate doesn't prove it was sent to this buyer.
                ok = False  # acknowledgement is applied by todo(), not inferred from the file
            items.append({"text": text, "due": due.isoformat() if due else None, "ok": ok, "key": key, "by": by})

        day_before = laycan - timedelta(days=1) if laycan else None
        platts_due = laycan - timedelta(days=3) if platts and laycan else None
        nom_label = "Our BOSTCO terminal nomination" + (" (72h pre-laycan, Platts window)" if platts else "")

        # --- Origin / buyer-arranged main carriage: FOB, FAS, FCA, EXW ---
        if inco == "FOB" and side == "SELL":
            if bostco:
                item(nom_label, has_t4, "t4", "us", platts_due)
            item(f"COA to {who} (day before laycan)", "COA" in docs, "coa", "us", day_before)
            item(f"{who} nominates vessel/barge", vessel_named, "transport", "them")
        elif inco == "FOB" and side == "BUY":
            item(f"We nominate vessel/barge to {who}", vessel_named, "transport", "us")
            item(f"{who} terminal nomination + COA (day before laycan)", "COA" in docs, "coa", "them", day_before)
        elif inco == "FAS" and side == "SELL":
            if bostco:
                item(nom_label, has_t4, "t4", "us", platts_due)
            item(f"COA to {who} (day before laycan)", "COA" in docs, "coa", "us", day_before)
            item(f"{who} nominates vessel & loads alongside", vessel_named, "transport", "them")
        elif inco == "FAS" and side == "BUY":
            item(f"We nominate vessel & loading to {who}", vessel_named, "transport", "us")
            item(f"{who} alongside delivery + COA (day before laycan)", "COA" in docs, "coa", "them", day_before)
        elif inco == "FCA" and side == "SELL":
            if bostco:
                item(nom_label, has_t4, "t4", "us", platts_due)
            item(f"COA to {who} (day before laycan)", "COA" in docs, "coa", "us", day_before)
            item(f"{who} nominates carrier (rail/truck/barge)", vessel_named, "transport", "them")
        elif inco == "FCA" and side == "BUY":
            item(f"We nominate carrier to {who}", vessel_named, "transport", "us")
            item(f"{who} loads carrier + COA (day before laycan)", "COA" in docs, "coa", "them", day_before)
        elif inco == "EXW" and side == "SELL":
            if bostco:
                item("Our BOSTCO tank release (T4)", has_t4, "t4", "us")
            item(f"COA to {who} (day before laycan)", "COA" in docs, "coa", "us", day_before)
            item(f"{who} arranges pickup, loading & export", vessel_named, "transport", "them")
        elif inco == "EXW" and side == "BUY":
            item(f"We arrange carrier, loading & export at {who}", vessel_named, "transport", "us")
            item(f"{who} tank release + COA (day before laycan)", "COA" in docs, "coa", "them", day_before)

        # --- Seller-paid carriage, risk passes at load port / origin handover: CFR, CIF, CPT, CIP ---
        elif inco in ("CFR", "CIF") and side == "SELL":
            if bostco:
                item(nom_label, has_t4, "t4", "us", platts_due)
            item(f"We nominate vessel/barge & ETA to {who}", vessel_named, "transport", "us")
            item(f"COA to {who} (day before laycan)", "COA" in docs, "coa", "us", day_before)
            if inco == "CIF":
                item(f"Clause C insurance & B/L to {who}", has_shipping_doc, "insurance", "us")
        elif inco in ("CFR", "CIF") and side == "BUY":
            item(f"{who} nominates vessel/barge & ETA", vessel_named, "transport", "them")
            coa_label = (f"{who} COA & Clause C insurance (day before laycan)" if inco == "CIF"
                         else f"{who} loadport COA (day before laycan)")
            item(coa_label, "COA" in docs, "coa", "them", day_before)
            if bostco:
                item("We clear dock at terminal", has_t4, "t4", "us")
            item("We appoint discharge inspector", has_inspector, "inspector", "us")
        elif inco in ("CPT", "CIP") and side == "SELL":
            if bostco:
                item(nom_label, has_t4, "t4", "us", platts_due)
            item(f"We nominate carrier & ETA to {who}", vessel_named, "transport", "us")
            item(f"COA to {who} (day before laycan)", "COA" in docs, "coa", "us", day_before)
            if inco == "CIP":
                item(f"Clause A insurance & shipping doc to {who}", has_shipping_doc, "insurance", "us")
        elif inco in ("CPT", "CIP") and side == "BUY":
            item(f"{who} nominates carrier & ETA", vessel_named, "transport", "them")
            coa_label = (f"{who} COA & Clause A insurance (day before laycan)" if inco == "CIP"
                         else f"{who} origin COA (day before laycan)")
            item(coa_label, "COA" in docs, "coa", "them", day_before)
            if bostco:
                item("We clear dock/track at terminal", has_t4, "t4", "us")
            item("We appoint inspector", has_inspector, "inspector", "us")

        # --- Destination / delivered terms, seller bears transit risk: DAP, DPU, DDP (+ legacy DES) ---
        elif inco == "DPU" and side == "BUY":
            item(f"{who} nominates transport, ETA & unloads", vessel_named, "transport", "them")
            if bostco:
                item("We clear dock/track & import customs", has_t4, "t4", "us")
            item("We appoint inspector", has_inspector, "inspector", "us")
        elif inco == "DPU" and side == "SELL":
            item(f"We nominate transport, ETA & unload at {who}", vessel_named, "transport", "us")
            item(f"COA to {who} (day before laycan)", "COA" in docs, "coa", "us", day_before)
            item(f"{who} clears import & receiving tank", has_inspector, "inspector", "them")
        elif inco == "DDP" and side == "BUY":
            item(f"{who} nominates transport, ETA & clears duties", vessel_named, "transport", "them")
            if bostco:
                item("We clear dock/track at terminal", has_t4, "t4", "us")
            item("We appoint inspector", has_inspector, "inspector", "us")
        elif inco == "DDP" and side == "SELL":
            item(f"We nominate vessel/barge/railcars & ETA to {who}", vessel_named, "transport", "us")
            item("We clear import customs & pay duties (DDP)", has_shipping_doc, "customs", "us")
            item(f"{who} clears dock/track & appoints inspector", has_inspector, "inspector", "them")
        elif inco in ("DAP", "DES") and side == "BUY":
            item(f"{who} nominates vessel/barge/railcars & ETA", vessel_named, "transport", "them")
            if bostco:
                item("We clear dock/track at terminal", has_t4, "t4", "us")
            item("We appoint inspector", has_inspector, "inspector", "us")
        elif inco in ("DAP", "DES") and side == "SELL":
            item(f"We nominate vessel/barge/railcars & ETA to {who}", vessel_named, "transport", "us")
            item(f"{who} clears dock/track & appoints inspector", has_inspector, "inspector", "them")
        else:
            continue

        info = INCOTERM_INFO.get(inco) or LEGACY_INCOTERM_INFO.get(inco) or {}
        mode_note = None
        if inco in SEA_INCOTERMS and mtype and mtype not in ("VESSEL", "BARGE", "TANK TRANSFER", "BOOKOUT"):
            equiv = SEA_TO_ANY_INCOTERM[inco]
            mode_note = f"{inco} is a sea/inland-waterway rule — for {mtype.lower()} moves Incoterms 2020 uses {equiv}."
        out.append({
            "incoterm": inco, "name": info.get("name"), "summary": info.get("rule"), "mode_note": mode_note,
            "side": side, "counterparty": d.get("counterparty"), "deal_id": d["id"], "items": items,
        })
    return out


# --------------------------------------------------------------------------- the To Do list

TODO_TEXT = {
    "deal": "Log the deal leg(s)", "qty": "Enter the contract quantities", "tank": "Assign a tank",
    "transport": "Name the transport (still TBN)", "inspector": "Appoint the inspector", "t4": "Get the T4 #",
    "actuals": "Enter the shore actuals", "linkage": "Confirm the linkage",
    "report": "File the inspector's final report",
}
PAPERWORK_KEYS = {"Linkage": "linkage", "Actual bbl": "actuals", FINAL_REPORT: "report"}
# Deal legs ticked as having a price adjustment: the box on the leg, the To Do key, what the line calls it, and its hint.
ADJUSTMENT_HINT = ("Open Calculator with this deal leg and the final inspection figures. "
                   "Scylla keeps no prices, so tick this line off once it is settled.")
FLASH_ADJUSTMENT_HINT = ("Work it out from the final inspection figures. "
                         "Scylla keeps no prices, so tick this line off once it is settled.")
ADJUSTMENTS = (
    ("api_slider", "api_adj", "API", ADJUSTMENT_HINT),
    ("visc_slider", "visc_adj", "viscosity", ADJUSTMENT_HINT),
    ("flash_slider", "flash_adj", "flash point", FLASH_ADJUSTMENT_HINT),
)
TODO_GROUPS = ("overdue", "today", "tomorrow", "week", "later", "closeout")


def _todo_group(due: date, today: date) -> str:
    days = (due - today).days
    if days < 0:
        return "overdue"
    if days <= 1:
        return "tomorrow" if days else "today"
    return "week" if days <= 7 else "later"


def todo(ds: Dataset, today: date, warnings: dict[int, list[dict]], since: date = date.min,
         movement_id: int | None = None) -> list[dict]:
    """Every open action, one line each, in the order it is needed. The list is not stored: a line goes when its
    data is in. A line can also be ticked off by hand (ds.done); it is then returned with who did so and when
    under "done", for the caller to leave off the list, and stays that way until it is put back.

    A movement still to come: what the stage checklist wants before the move (deal, tank, transport, inspector, T4 #),
    with the incoterm saying whose job each is and when (COA the day before laycan, ...), needed by the laycan
    unless the incoterm rule gives a date; and its tank-limit and not-balanced flags.
    At closeout (BOSTCO physical moves need evidence, not just yesterday's date): missing paperwork and, for each deal leg
    ticked as having an API, viscosity or flash point slider, working out that adjustment. Nothing about an adjustment is stored,
    so that line only goes when it is ticked off (or the box on the leg is unticked). Like the paperwork, it is
    left alone for movements before `since`.

    "line" names a line within its movement, and is what a tick is kept under: the checklist key ("tank", "report",
    "unbalanced"); for an incoterm's line or an adjustment the key and the deal leg it comes from ("coa:leg12"), so
    the COA to one counterparty is not the COA to another; for a tank limit the tank and which limit
    ("tank_limit:30-1:warning").
    """
    order = {g: i for i, g in enumerate(TODO_GROUPS)}
    out = []
    for m in (ds.movements.values() if movement_id is None else [ds.movements[movement_id]]):
        mid = m["id"]
        day = parse_date(m["move_date"])
        if day < since and day < today:
            continue
        closing = in_closeout(ds, m, today)
        warns = warnings.get(mid, [])
        lines: list[tuple] = []  # key, text, whose job, needed by, severity, detail, line
        flags = [(w["code"], w["title"], "us", day, w["severity"], w["detail"],
                  f"tank_limit:{w['tank_id']}:{w['severity']}" if w["code"] == "tank_limit"
                  else (f"{w['code']}:{w['title'][:36]}" if w["code"] in ("bostco_lockout", "bostco_tsa") else w["code"]))
                 for w in warns if w["code"] in ("tank_limit", "unbalanced", "platts_spec", "platts_verify", "bostco_lockout", "bostco_tsa")]
        if closing:
            lines += flags  # only not-balanced: a tank limit is flagged from today on
            for w in warns:
                if w["code"] == "paperwork":
                    lines += [(PAPERWORK_KEYS[x], TODO_TEXT[PAPERWORK_KEYS[x]], "us", day, None, None, PAPERWORK_KEYS[x])
                              for x in w["missing"]]
            if day >= since:
                for d in ds.deals.get(mid, []):
                    whom = f" with {d['counterparty']}" if d.get("counterparty") else ""
                    lines += [(key, f"Work out the {name} adjustment{whom}", "us", day, None, hint,
                               f"{key}:leg{d['id']}") for box, key, name, hint in ADJUSTMENTS if d.get(box)]
        elif m["stage"] != "Actualized":
            laycan = parse_date(m.get("window_start")) or day
            bostco = has_location(m, "BOSTCO") and m["movement_type"] != "BOOKOUT"
            covered = set()  # checklist items the incoterm already words, with whose job they are
            for reminder in incoterm_reminders(ds, m) if is_physical(m) else ():
                rule_tip = (f"{reminder['incoterm']} — {reminder['name']}: {reminder['summary']}"
                            if reminder.get("name") and reminder.get("summary") else reminder.get("summary"))
                for it in reminder["items"]:
                    if it["key"] == "t4" and not bostco:
                        continue  # a T4 # is BOSTCO's
                    covered.add(it["key"])
                    if not it["ok"]:
                        lines.append((it["key"], it["text"], it["by"], parse_date(it["due"]) or laycan, None, rule_tip,
                                      f"{it['key']}:leg{reminder['deal_id']}"))
            unmet = [it["key"] for step in stage_checklist(ds, m) if step["stage"] in PRE_GAUGE_STAGES
                     for it in step["items"] if not it["ok"]]
            hint = next((w["detail"] for w in warns if w["code"] == "unallocated"), None)
            for key in unmet:
                if key not in covered and not (key == "qty" and "deal" in unmet):
                    lines.append((key, TODO_TEXT[key], "us", laycan, None, hint if key == "tank" else None, key))
            lines += flags
            # At nomination, surface the applicable evidence exception, not every
            # routine terminal checklist item (order, fleet call, etc.) as a second queue.
            if bostco and (m.get("t4_number") or m.get("bostco_order_nbr") or m["stage"] == "Nominated"):
                rules = {w.get("rule") for w in warns}
                gates = ds.bostco_checks.get(mid, {}).get("gates", [])
                for gate in gates:
                    if gate["status"] == "ok":
                        continue
                    if gate["key"] == "h2s" and not rules & {"TSA_H2S_MAX", "TSA_H2S_TREATMENT"}:
                        reason = next((e for e in gate.get("evidence", []) if e["status"] == gate["status"]), {})
                        label = f"Verify cargo COA: {reason.get('name') or gate['label']}"
                        lines.append(("cargo_gate", label, "us", laycan,
                                      "danger" if gate["status"] == "danger" else "warning",
                                      reason.get("missing") or gate["detail"], "cargo_gate"))
                    elif gate["key"] == "fit" and "VESSEL_FIT" not in rules:
                        lines.append(("fit", "Verify vessel dimensions for the nominated dock", "us", laycan,
                                      "warning", gate["detail"], "fit"))
            if bostco and day < today:
                lines.append(("schedule", "Confirm movement status or revise its date", "us", day, None,
                              "No completed pumping, final report, final shore actuals or closeout stage is recorded.",
                              "schedule"))
        counterparties = list(dict.fromkeys(
            d["counterparty"] for d in ds.deals.get(mid, []) if d.get("counterparty") and d["side"] != "INTERNAL"))
        seen = set()
        for key, text, by, due, severity, detail, line in lines:
            # One field can satisfy several legs' common nomination; external
            # deliveries and settlements, on the other hand, belong to the leg.
            identity = (key, text, by, due) if key in {"t4", "transport", "inspector"} else line
            if identity in seen:
                continue
            seen.add(identity)
            warning = next((w for w in warns if w["code"] == key and w["title"] == text), {})
            if warning.get("rule") and (mid, line) not in ds.done:
                line = f"{key}:{warning['rule']}"
            mark = ds.done.get((mid, line))
            leg_match = re.search(r":leg(\d+)$", line)
            task_tank = line.split(":")[1] if key == "tank_limit" else None
            deal_id = int(leg_match[1]) if leg_match else None
            if key == "qty":
                deal_id = next((d["id"] for d in ds.deals.get(mid, []) if d.get("contract_qty") is None), None)
            out.append({
                "target": {"key": key, "dealId": deal_id, "tankId": task_tank, "rule": warning.get("rule")},
                "line": line,
                "done": {"by": mark["done_by"], "at": mark["done_at"]} if mark else None,
                "movement_id": mid, "move_code": m["move_code"], "move_date": m["move_date"],
                "description": (m.get("description") or "").strip().split("\n")[0].strip(),
                "movement_type": m["movement_type"], "transport": m.get("transport"), "stage": m["stage"],
                "is_potential": bool(m["is_potential"]), "counterparties": counterparties,
                "key": key, "text": text, "by": by, "due": due.isoformat(),
                "group": "closeout" if closing else _todo_group(due, today),
                "severity": severity, "detail": detail,
            })
    out.sort(key=lambda x: (order[x["group"]], x["due"], x["move_date"], x["movement_id"], x["by"] != "us"))
    return out


def unresolved_action(x: dict) -> bool:
    # A tick can attest to an external action, not provide a missing recorded fact.
    return (not x["done"] or x["severity"] in ("danger", "warning")
            or x.get("key") in {"actuals", "tank", "deal", "qty", "t4", "transport", "inspector", "report", "linkage"})


def next_action(lines: list[dict]) -> dict | None:
    candidates = (x for x in lines if unresolved_action(x))
    return min(candidates, key=lambda x: (
        0 if x["severity"] == "danger" else 1 if x["severity"] == "warning" else 2,
        x["due"], x["by"] != "us",
    ), default=None)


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
    units = ds.units.get(m["id"], [])
    s["unit_count"] = len(units)
    s["unit_coa_count"] = sum(1 for u in units if u.get("specs") and u["specs"] != "[]")
    pcheck = ds.platts_checks.get(m["id"])
    s["platts_status"] = (
        {
            "status": pcheck["status"],
            "profile_code": pcheck["profile_code"],
            "profile_short": pcheck["profile_short"],
            "primary_source": pcheck["primary_source"],
            "tooltip": pcheck["tooltip"],
            "unverified_assays": pcheck.get("unverified_assays", []),
        }
        if pcheck else None
    )
    bcheck = ds.bostco_checks.get(m["id"])
    if bcheck:
        ex = bcheck["execution"]
        s["corridor_name"] = ex.get("corridor_name")
        s["corridor_inferred"] = ex.get("corridor_inferred")
        s["berth_wait_hours"] = ex.get("berth_wait_hours")
        s["notice_lag_hours"] = ex.get("notice_lag_hours")
        s["logged_delay_hours"] = ex.get("logged_delay_hours")
        s["logged_delay_count"] = ex.get("logged_delay_count")
        s["bostco_status"] = bcheck["status"]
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
_Z_STEM_RE = re.compile(r"^Z[PS]\d+$")


def _lifting_tank_figures(ds: Dataset, m: dict, deal: dict) -> tuple[float | None, float | None, bool]:
    """Informational (planned_bbl, actual_bbl, shared) from tank legs on `m` matching `deal`'s direction and grade."""
    side = deal.get("side")
    if side not in ("BUY", "SELL"):
        return None, None, False
    sign = 1 if side == "BUY" else -1
    tlegs = [
        leg for leg in ds.legs.get(m["id"], [])
        if (leg.get("actual_bbl") or 0) * sign > 0 or (leg.get("planned_bbl") or 0) * sign > 0
    ]
    if not tlegs:
        return None, None, False
    family = grade_family(deal["grade"]) if deal.get("grade") else None
    if family:
        by_grade = [leg for leg in tlegs if ds.tank_by_id.get(leg["tank_id"], {}).get("grade") == family]
        if by_grade:
            tlegs = by_grade
    siblings = [
        x for x in ds.deals.get(m["id"], [])
        if x["side"] == side and (not family or not x.get("grade") or grade_family(x["grade"]) == family)
    ]
    shared = len(siblings) > 1
    share = 1.0
    if shared:
        my_bbl = deal_bbl(deal)
        sib_bbls = [deal_bbl(x) for x in siblings]
        total_sib = sum(b for b in sib_bbls if b is not None)
        if my_bbl is not None and all(b is not None for b in sib_bbls) and total_sib > 0:
            share = my_bbl / total_sib
        else:
            return None, None, True
    planned = (
        round(abs(sum(float(leg["planned_bbl"]) for leg in tlegs if leg.get("planned_bbl") is not None)) * share, 2)
        if any(leg.get("planned_bbl") is not None for leg in tlegs) else None
    )
    actual = (
        round(abs(sum(float(leg["actual_bbl"]) for leg in tlegs)) * share, 2)
        if all(leg.get("actual_bbl") is not None for leg in tlegs) else None
    )
    return planned, actual, shared


AUTO_STEM_PREFIX = "TC-"


def is_auto_stem(stem: str | None) -> bool:
    """True when a term contract's `term_stem` was auto-generated from Counterparty + Grade rather than a deal #."""
    return bool(stem and stem.startswith(AUTO_STEM_PREFIX))


def _shift_ym(ym: str, delta: int) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    total = (y * 12 + (m - 1)) + delta
    ny, nm = divmod(total, 12)
    return f"{ny:04d}-{nm + 1:02d}"


def _ym_span(start_ym: str, end_ym: str, limit: int = 18) -> list[str]:
    out = []
    cur = start_ym
    while cur <= end_ym and len(out) < limit:
        out.append(cur)
        cur = _shift_ym(cur, 1)
    return out


def term_summary(ds: Dataset, month: str | None = None, include_archived: bool = False) -> list[dict]:
    """Term contracts and their liftings; for `month` (YYYY-MM), what was lifted and what is still scheduled
    against the contract's monthly volume. Liftings count at their nominated (contract) quantity.

    Contracts are identified and sorted primarily by Counterparty then Grade, and classified as
    `active`, `upcoming`, `past`, or `archived` relative to `month`.
    """
    groups: dict[str, dict] = {}
    for stem in ds.terms:
        groups[stem] = {
            "term_stem": stem, "sides": set(), "counterparties": set(), "grades": set(),
            "liftings": [],
        }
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
            planned_tank, actual_tank, shared_tank = _lifting_tank_figures(ds, m, d)
            eff_month = d.get("term_month") or m["move_date"][:7]
            g["liftings"].append({
                "deal_id": d["id"],
                "lifting_no": d.get("term_lifting_no"),
                "trade_number": d.get("trade_number"),
                "movement_id": mid,
                "move_code": m["move_code"],
                "move_date": m["move_date"],
                "term_month": d.get("term_month"),
                "effective_month": eff_month,
                "stage": m["stage"],
                "movement_type": m["movement_type"],
                "location": m["location"],
                "transport": m.get("transport"),
                "side": d["side"],
                "counterparty": d.get("counterparty"),
                "grade": d.get("grade"),
                "incoterm": d.get("incoterm"),
                "contract_qty": d.get("contract_qty"),
                "contract_unit": d.get("contract_unit"),
                "est_bbl_per_unit": d.get("est_bbl_per_unit"),
                "bbl_equiv": deal_bbl(d),
                "planned_tank_bbl": planned_tank,
                "actual_bbl": actual_tank,
                "tank_shared": shared_tank,
                "notes": d.get("notes"),
                "description": m.get("description"),
            })
    out = []
    for g in groups.values():
        stem = g["term_stem"]
        contract = ds.terms.get(stem)
        archived = bool(contract.get("archived")) if contract else False
        if archived and not include_archived:
            continue
        lifts = sorted(g["liftings"], key=lambda x: (x["lifting_no"] or 0, x["move_date"], x["deal_id"]))
        numbers = [x["lifting_no"] for x in lifts if x["lifting_no"] is not None]
        latest = max(lifts, key=lambda x: x["move_date"]) if lifts else None

        explicit_side = contract.get("side") if contract else None
        side = explicit_side or ("/".join(sorted(g["sides"])) if g["sides"] else "SELL")
        counterparty = (contract.get("counterparty") if contract else None) or (
            ", ".join(sorted(g["counterparties"])) or None
        )
        grade = (contract.get("grade") if contract else None) or (", ".join(sorted(g["grades"])) or None)
        incoterm = (contract.get("incoterm") if contract else None) or (latest.get("incoterm") if latest else None)
        start_month = contract.get("start_month") if contract else None
        end_month = contract.get("end_month") if contract else None
        tolerance_pct = contract.get("tolerance_pct") if contract else None
        notes = contract.get("notes") if contract else None

        has_deal_stem = not is_auto_stem(stem)
        display_stem = stem if has_deal_stem else None
        if counterparty and grade:
            title = f"{counterparty} · {grade}"
        elif counterparty:
            title = counterparty
        elif grade and display_stem:
            title = f"{grade} ({display_stem})"
        else:
            title = grade or display_stem or stem

        base_qty = contract["monthly_qty"] if contract else None
        base_unit = contract["monthly_unit"] if contract and base_qty is not None else (
            contract.get("monthly_unit") if contract else None
        )
        # A monthly volume in MT is converted at the contract's explicit grade, or the grade of its latest lifting.
        conv_grade = (contract.get("grade") if contract else None) or (latest["grade"] if latest else None)

        def calc_for_month(ym: str | None) -> tuple[dict, dict]:
            ym_in_period = bool(
                not ym or ((not start_month or ym >= start_month) and (not end_month or ym <= end_month))
            )
            ym_row = ds.term_months.get((stem, ym)) if ym else None
            if ym_row and ym_row.get("target_qty") is not None:
                ym_qty = ym_row["target_qty"]
                ym_unit = ym_row.get("target_unit") or (contract.get("monthly_unit") if contract else None) or "KB"
                ym_ovr = True
            elif ym_in_period and base_qty is not None:
                ym_qty = base_qty
                ym_unit = contract["monthly_unit"]
                ym_ovr = False
            else:
                ym_qty = None
                ym_unit = (contract.get("monthly_unit") if contract else None) or "KB"
                ym_ovr = False

            ym_bbl = contract_bbl(ym_qty, ym_unit, conv_grade) if ym_qty is not None else None
            ym_lifts = [x for x in lifts if ym and x["effective_month"] == ym]
            ym_lifted = sum(x["bbl_equiv"] or 0 for x in ym_lifts if x["stage"] in LIFTED_STAGES)
            ym_sched = sum(x["bbl_equiv"] or 0 for x in ym_lifts if x["stage"] not in LIFTED_STAGES)
            ym_nom = ym_lifted + ym_sched
            ym_rem = ym_bbl - ym_nom if ym_bbl is not None else None
            ym_tol = (
                ym_bbl * float(tolerance_pct) / 100.0
                if ym_bbl is not None and tolerance_pct is not None else None
            )
            ym_within = bool(
                ym_tol is not None and ym_rem is not None and (ym_nom > 0 or ym_bbl == 0) and abs(ym_rem) <= ym_tol + 1e-6
            )
            return (
                {
                    "month": ym,
                    "liftings": len(ym_lifts),
                    "lifted_bbl": ym_lifted,
                    "scheduled_bbl": ym_sched,
                    "monthly_bbl": ym_bbl,
                    "remaining_bbl": ym_rem,
                },
                {
                    "in_period": ym_in_period,
                    "effective_qty": ym_qty,
                    "effective_unit": ym_unit if ym_qty is not None else (base_unit or "KB"),
                    "is_override": ym_ovr,
                    "override_qty": ym_row["target_qty"] if ym_row else None,
                    "override_unit": ym_row.get("target_unit") if ym_row else None,
                    "notes": ym_row.get("notes") if ym_row else None,
                    "nominated_bbl": ym_nom,
                    "actual_bbl": sum(x["actual_bbl"] or 0 for x in ym_lifts if x["actual_bbl"] is not None),
                    "tolerance_bbl": ym_tol,
                    "within_tolerance": ym_within,
                },
            )

        mo_summary, mo_detail = calc_for_month(month)
        lift_months = [x["effective_month"] for x in lifts if x.get("effective_month")]
        has_month_activity = bool(mo_summary["liftings"]) or mo_detail["is_override"]

        if archived:
            period_status = "archived"
        elif not month or has_month_activity:
            period_status = "active"
        elif start_month and month < start_month:
            period_status = "upcoming"
        elif end_month and month > end_month:
            period_status = "past"
        elif contract is not None:
            period_status = "active"
        elif lift_months and min(lift_months) > month:
            period_status = "upcoming"
        elif lift_months and max(lift_months) < month:
            period_status = "past"
        else:
            period_status = "active"

        # Build compact multi-month timeline across the contract's period + active/override months
        timeline_months: set[str] = set(lift_months)
        for (s_key, m_key) in ds.term_months:
            if s_key == stem and m_key:
                timeline_months.add(m_key)
        if start_month and end_month:
            timeline_months.update(_ym_span(start_month, end_month, limit=18))
        elif month:
            anchor = start_month if (start_month and start_month > month) else month
            for d_m in (-1, 0, 1, 2):
                cand = _shift_ym(anchor, d_m)
                if (not start_month or cand >= start_month) and (not end_month or cand <= end_month):
                    timeline_months.add(cand)
        if month:
            timeline_months.add(month)

        # Keep the desk's comparison window even for long or open-ended terms.
        # A missing month isn't interchangeable with a zero nomination.
        visible_months = set(sorted(timeline_months)[-18:])
        if month:
            visible_months.update(_shift_ym(month, i) for i in range(-2, 4))
        months_overview = []
        for ym in sorted(visible_months):
            ym_mo, ym_md = calc_for_month(ym)
            months_overview.append({
                "month": ym,
                "in_period": ym_md["in_period"],
                "is_override": ym_md["is_override"],
                "effective_qty": ym_md["effective_qty"],
                "effective_unit": ym_md["effective_unit"],
                "monthly_bbl": ym_mo["monthly_bbl"],
                "lifted_bbl": ym_mo["lifted_bbl"],
                "scheduled_bbl": ym_mo["scheduled_bbl"],
                "nominated_bbl": ym_md["nominated_bbl"],
                "remaining_bbl": ym_mo["remaining_bbl"],
                "within_tolerance": ym_md["within_tolerance"],
                "liftings": ym_mo["liftings"],
                "missing_qty": sum(x["bbl_equiv"] is None for x in lifts if x["effective_month"] == ym),
                "notes": ym_md["notes"],
            })

        next_no = (max(numbers) + 1) if numbers else 1
        has_dot_trades = has_deal_stem and (
            bool(_Z_STEM_RE.match(stem)) or any((x.get("trade_number") or "").startswith(f"{stem}.") for x in lifts)
        )
        out.append({
            "term_stem": stem,
            "has_deal_stem": has_deal_stem,
            "display_stem": display_stem,
            "title": title,
            "period_status": period_status,
            "is_manual": bool(contract),
            "archived": archived,
            "side": side,
            "explicit_side": explicit_side,
            "counterparty": counterparty,
            "explicit_counterparty": contract.get("counterparty") if contract else None,
            "grade": grade,
            "explicit_grade": contract.get("grade") if contract else None,
            "incoterm": incoterm,
            "explicit_incoterm": contract.get("incoterm") if contract else None,
            "monthly_qty": base_qty,
            "monthly_unit": base_unit,
            "tolerance_pct": tolerance_pct,
            "start_month": start_month,
            "end_month": end_month,
            "notes": notes,
            "month": mo_summary,
            "month_detail": mo_detail,
            "months_overview": months_overview,
            "parcel_factors": {u: default_bbl_per_unit(u, grade.split(", ")[0] if grade else None)
                               for u in ("BBL", "KB", "MT", "CARS")},
            "lifting_count": len(lifts),
            "latest_lifting_no": max(numbers) if numbers else None,
            "next_lifting_no": next_no,
            "next_trade_number": f"{stem}.{next_no:03d}" if has_dot_trades else None,
            "last_lifting_qty": latest.get("contract_qty") if latest else None,
            "last_lifting_unit": latest.get("contract_unit") if latest else None,
            "default_movement_type": latest["movement_type"] if latest else "BARGE",
            "default_location": primary_location(latest["location"]) if latest else "BOSTCO",
            "last_date": latest["move_date"] if latest else "",
            "total_bbl": sum(x["bbl_equiv"] or 0 for x in lifts),
            "missing_numbers": sorted(set(range(1, max(numbers) + 1)) - set(numbers)) if numbers else [],
            "liftings": lifts,
        })

    status_rank = {"active": 0, "upcoming": 1, "past": 2, "archived": 3}
    out.sort(key=lambda t: (
        status_rank.get(t["period_status"], 9),
        0 if t["counterparty"] else 1,
        (t["counterparty"] or "").lower(),
        (t["grade"] or "").lower(),
        0 if t["side"] == "BUY" else 1,
        t["start_month"] or "",
        t["term_stem"],
    ))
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


def next_blend_code(conn, ref_date) -> str:
    d = parse_date(ref_date) or date.today()
    prefix = f"BLD-{d:%y%m}-"
    best = 0
    for row in conn.execute("SELECT blend_code FROM blends WHERE blend_code LIKE ?", (prefix + "%",)):
        tail = (row["blend_code"] or "")[len(prefix):]
        if tail.isdigit():
            best = max(best, int(tail))
    return f"{prefix}{best + 1:03d}"
