"""Projection engine, guardrails, stage checklists and roll-ups.

The dataset is small (tens of movements per month), so every computation works on a
full in-memory snapshot loaded per request.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import lists
from .constants import (
    FINAL_REPORT, STAGES, contract_bbl, default_bbl_per_unit, grade_family,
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
    return Dataset(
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

    def balance(self, day: date, tank_id: str) -> float:
        if day in self.eod:
            return self.eod[day][tank_id]
        if day < self.start:
            return 0.0
        return self.eod[self.end][tank_id]


def project(ds: Dataset, end: date, include_potential=True, skip_gauge_ids=()) -> Projection:
    """Daily end-of-day balances. A gauge on day D replaces the book balance at EOD of D."""
    deltas: dict[tuple[date, str], float] = defaultdict(float)
    dates: list[date] = []
    for m in ds.movements.values():
        if m["is_potential"] and not include_potential:
            continue
        d = parse_date(m["move_date"])
        for leg in ds.legs.get(m["id"], []):
            deltas[(d, leg["tank_id"])] += effective_bbl(leg)
            dates.append(d)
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
    day = start
    while day <= end:
        for t in tank_ids:
            book = bal[t] + deltas.get((day, t), 0.0)
            if (day, t) in gauges:
                prior[(day, t)] = book
                book = gauges[(day, t)]
            bal[t] = book
        eod[day] = dict(bal)
        day += timedelta(days=1)
    return Projection(start, end, eod, prior, tank_ids)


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

        # Tank limit breach (projected, i.e. today or later)
        if day >= today:
            for tank_id in sorted({leg["tank_id"] for leg in legs}):
                tank = ds.tank_by_id[tank_id]
                bal = proj.balance(day, tank_id)
                state = limit_state(tank, bal)
                if state == "danger":
                    warns.append({
                        "code": "tank_limit", "severity": "danger",
                        "title": f"{tank_id} over safe fill",
                        "detail": f"{tank_id} closes {_fmt(bal)} bbl on {day:%d-%b}, "
                                  f"{_fmt(bal - tank['gross_safe_fill'])} over Gross Safe Fill {_fmt(tank['gross_safe_fill'])}",
                    })
                elif state == "warning":
                    warns.append({
                        "code": "tank_limit", "severity": "warning",
                        "title": f"{tank_id} below min circulation",
                        "detail": f"{tank_id} closes {_fmt(bal)} bbl on {day:%d-%b}, "
                                  f"{_fmt(tank['min_circ'] - bal)} under Min Circ {_fmt(tank['min_circ'])}",
                    })

        # The two sides do not balance: what is bought or drawn from tanks against what is sold or put into tanks.
        bal = movement_balance(ds, mid)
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

    steps = {
        "Booked": [
            ("Deal leg(s) logged", bool(deals)),
            ("Quantities entered", all(d.get("contract_qty") is not None for d in deals) if deals else False),
        ],
        "Planned": [
            ("Tank allocation assigned",
             bool(legs) or not bostco or (pos["has_buy"] and pos["has_sell"])),
        ],
        "Nominated": [
            ("Transport nominated (not TBN)", bool(transport) and transport.upper() != "TBN"),
            ("Inspector appointed", bool(m.get("inspector"))),
        ],
        "Gauged": [
            ("Shore actual bbl on every tank leg",
             all(leg["actual_bbl"] is not None for leg in legs) if legs else not bostco),
        ],
        "Actualized": [
            ("Linkage confirmed", bool((m.get("linkage") or "").strip())),
        ],
    }
    if bostco:
        steps["Nominated"].append(("T4 # assigned", bool((m.get("t4_number") or "").strip())))
    if physical:
        steps["Actualized"].append(("Inspector's final report on file", has_final_report(ds, mid)))

    current = STAGES.index(m["stage"])
    return [
        {
            "stage": stage,
            "reached": i <= current,
            "items": [{"label": label, "ok": bool(ok)} for label, ok in steps[stage]],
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
        if inco == "FOB" and side == "SELL":
            platts = bool(d.get("is_platts_window"))
            items.append({
                "text": "Our BOSTCO terminal nomination" + (" (72h pre-laycan, Platts window)" if platts else ""),
                "due": (laycan - timedelta(days=3)).isoformat() if platts and laycan else None,
                "ok": has_t4,
            })
            items.append({"text": f"COA to {who} (day before laycan)",
                          "due": (laycan - timedelta(days=1)).isoformat() if laycan else None,
                          "ok": "COA" in docs})
            items.append({"text": f"{who} nominates vessel/barge", "due": None, "ok": vessel_named})
        elif inco == "FOB" and side == "BUY":
            items.append({"text": f"We nominate vessel/barge to {who}", "due": None, "ok": vessel_named})
            items.append({"text": f"{who} terminal nomination + COA (day before laycan)",
                          "due": (laycan - timedelta(days=1)).isoformat() if laycan else None,
                          "ok": "COA" in docs})
        elif side == "BUY":  # DAP / CIF purchase: seller delivers to us
            items.append({"text": f"{who} nominates vessel/barge/railcars & ETA", "due": None, "ok": vessel_named})
            items.append({"text": "We clear dock/track at terminal", "due": None, "ok": has_t4})
            items.append({"text": "We appoint inspector", "due": None, "ok": has_inspector})
        else:  # DAP / CIF sale: we deliver
            items.append({"text": f"We nominate vessel/barge/railcars & ETA to {who}", "due": None, "ok": vessel_named})
            items.append({"text": f"{who} clears dock/track & appoints inspector", "due": None, "ok": has_inspector})
        out.append({"incoterm": inco, "side": side, "counterparty": d.get("counterparty"), "items": items})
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
            bal = proj.balance(day, t["id"])
            state = limit_state(t, bal)
            if state:
                first.setdefault(state, day.isoformat())
            if state == "danger":
                excess = bal - t["gross_safe_fill"]
                if worst is None or worst["kind"] != "danger" or excess > worst["excess"]:
                    worst = {"kind": "danger", "date": day.isoformat(), "bbl": bal, "excess": excess}
            elif state == "warning" and (worst is None or worst["kind"] == "warning"):
                short = t["min_circ"] - bal
                if worst is None or short > worst["excess"]:
                    worst = {"kind": "warning", "date": day.isoformat(), "bbl": bal, "excess": short}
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


def term_summary(ds: Dataset) -> list[dict]:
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
                "bbl_equiv": deal_bbl(d),
                "description": m.get("description"),
            })
    out = []
    for g in groups.values():
        lifts = sorted(g["liftings"], key=lambda x: (x["lifting_no"] or 0, x["move_date"]))
        numbers = [x["lifting_no"] for x in lifts if x["lifting_no"] is not None]
        out.append({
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
    out.sort(key=lambda g: g["last_date"], reverse=True)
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
