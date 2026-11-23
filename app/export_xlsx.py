"""Read-only team snapshot: <CloudRoot>/Fuel Oil Schedule - Latest.xlsx (written atomically)."""
from __future__ import annotations

import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import config, db, domain
from .constants import STAGE_LABELS

EXPORT_NAME = "Fuel Oil Schedule - Latest.xlsx"
HEADER_FILL = PatternFill("solid", fgColor="FFDC6D")
PLANNED_FILL = PatternFill("solid", fgColor="FFFF00")
ACTUAL_FILL = PatternFill("solid", fgColor="DCEDD5")  # the sheet's light green for an actual volume
GAUGE_FILL = PatternFill("solid", fgColor="B4C6E7")
DANGER_FILL = PatternFill("solid", fgColor="F8CBAD")
WARN_FILL = PatternFill("solid", fgColor="FFE699")
NUM = "#,##0.00;[Red]-#,##0.00"


def export_path() -> Path:
    return Path(config.load_settings()["cloud_root"]) / EXPORT_NAME


def _sheet(wb, title, headers, widths=None):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for i, _ in enumerate(headers, start=1):
        c = ws.cell(1, i)
        c.font = Font(bold=True)
        c.fill = HEADER_FILL
        c.alignment = Alignment(vertical="center", wrap_text=True)
    ws.freeze_panes = "B2"
    for i, w in enumerate(widths or [], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    return ws


def build_workbook(conn, today: date | None = None) -> Workbook:
    today = today or date.today()
    settings = config.load_settings()
    ds = domain.load(conn)
    warnings, proj = domain.analyze(ds, today, settings)
    tank_ids = [t["id"] for t in ds.tanks]
    wb = Workbook()
    wb.remove(wb.active)

    # Schedule (mirrors the original Terminal sheet layout)
    fixed = ["Date", "Stage", "Potential", "Movement Type", "Description", "Trade #", "T4 #", "Transport",
             "Incoterm", "Location", "Linkage", "IOR"]
    headers = [*fixed, *tank_ids, "", *[f"{t} bal" for t in tank_ids], "Warnings", "Move Code"]
    ws = _sheet(wb, "Schedule", headers,
                [11, 11, 9, 14, 48, 22, 26, 22, 9, 12, 14, 12] + [11] * len(tank_ids) + [2]
                + [12] * len(tank_ids) + [40, 13])
    events = []
    for m in ds.movements.values():
        events.append((m["move_date"], 0, m["sort_order"], m["id"], "move", m))
    by_date: dict[str, dict[str, dict]] = {}
    for g in ds.gauges:
        by_date.setdefault(g["gauge_date"], {})[g["tank_id"]] = g
    for d, gs in by_date.items():
        events.append((d, 1, 0, 0, "gauge", gs))
    events.sort(key=lambda e: e[:4])

    running = {t: 0.0 for t in tank_ids}
    first_col_tank = len(fixed) + 1
    first_col_bal = first_col_tank + len(tank_ids) + 1
    for day, _, _, _, kind, obj in events:
        if kind == "gauge":
            for t, g in obj.items():
                running[t] = g["gauged_bbl"]
            row = [domain.parse_date(day), "", "", "", "MONTH END GAUGE", "", "", "", "", "BOSTCO", "", ""]
            row += [None] * len(tank_ids) + [None] + [running[t] for t in tank_ids] + ["", ""]
            ws.append(row)
            for c in range(1, len(headers) + 1):
                ws.cell(ws.max_row, c).fill = GAUGE_FILL
            continue
        m = obj
        legs = ds.legs.get(m["id"], [])
        per_tank: dict[str, float] = {}
        planned_only: set[str] = set()
        for leg in legs:
            per_tank[leg["tank_id"]] = per_tank.get(leg["tank_id"], 0.0) + domain.effective_bbl(leg)
            if leg["actual_bbl"] is None:
                planned_only.add(leg["tank_id"])
        for t, v in per_tank.items():
            running[t] += v
        deals = ds.deals.get(m["id"], [])
        trades = "\n".join(
            f"{d['side']} {d.get('trade_number') or ''} {d.get('counterparty') or ''}".strip() for d in deals
        )
        incoterms = "/".join(sorted({d["incoterm"] for d in deals if d.get("incoterm")}))
        warn = "; ".join(w["title"] for w in warnings.get(m["id"], []))
        row = [domain.parse_date(m["move_date"]), STAGE_LABELS.get(m["stage"], m["stage"]), "Yes" if m["is_potential"] else "",
               m["movement_type"], m.get("description"), trades, m.get("t4_number"), m.get("transport"),
               incoterms, m["location"], m.get("linkage"), m.get("inspector")]
        row += [per_tank.get(t) for t in tank_ids] + [None] + [running[t] for t in tank_ids] + [warn, m["move_code"]]
        ws.append(row)
        r = ws.max_row
        for i, t in enumerate(tank_ids):
            if t in planned_only:
                ws.cell(r, first_col_tank + i).fill = PLANNED_FILL
            elif t in per_tank:
                ws.cell(r, first_col_tank + i).fill = ACTUAL_FILL
        for i, t in enumerate(tank_ids):
            tank = ds.tank_by_id[t]
            state = domain.limit_state(tank, running[t])
            if state:
                ws.cell(r, first_col_bal + i).fill = DANGER_FILL if state == "danger" else WARN_FILL
    for row in ws.iter_rows(min_row=2):
        row[0].number_format = "dd-mmm-yy"
        for c in row[first_col_tank - 1:first_col_bal - 1 + len(tank_ids)]:
            c.number_format = NUM
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=c.column in (5, 6, 7))
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{ws.max_row}"

    # Daily balances
    ws = _sheet(wb, "Daily Balances", ["Date", *tank_ids, "LSFO total", "HSFO total"], [11] + [12] * 8)
    end = domain.horizon(ds, today)
    day = proj.start
    while day <= end:
        bal = [proj.balance(day, t) for t in tank_ids]
        lsfo = sum(b for t, b in zip(tank_ids, bal) if ds.tank_by_id[t]["grade"] == "LSFO")
        hsfo = sum(b for t, b in zip(tank_ids, bal) if ds.tank_by_id[t]["grade"] == "HSFO")
        ws.append([day, *bal, lsfo, hsfo])
        r = ws.max_row
        ws.cell(r, 1).number_format = "dd-mmm-yy"
        for i, t in enumerate(tank_ids):
            c = ws.cell(r, 2 + i)
            c.number_format = NUM
            state = domain.limit_state(ds.tank_by_id[t], bal[i])
            if state:
                c.fill = DANGER_FILL if state == "danger" else WARN_FILL
        for c in (ws.cell(r, 8), ws.cell(r, 9)):
            c.number_format = NUM
        day += timedelta(days=1)

    # Deal legs
    ws = _sheet(wb, "Deal Legs", ["Move Code", "Date", "Side", "Trade #", "Counterparty", "Grade", "Incoterm",
                                  "Qty", "Unit", "Bbl/unit", "Bbl equiv", "Platts", "Term stem", "Lifting #",
                                  "Quota month", "Notes"], [13, 11, 9, 20, 20, 12, 9, 10, 7, 9, 12, 7, 15, 9, 12, 40])
    for m in ds.movements.values():
        for d in ds.deals.get(m["id"], []):
            ws.append([m["move_code"], domain.parse_date(m["move_date"]), d["side"], d.get("trade_number"),
                       d.get("counterparty"), d.get("grade"), d.get("incoterm"), d.get("contract_qty"),
                       d.get("contract_unit"), d.get("est_bbl_per_unit"), domain.deal_bbl(d),
                       "Yes" if d.get("is_platts_window") else "", d.get("term_stem"), d.get("term_lifting_no"),
                       d.get("term_month"), d.get("notes")])
            ws.cell(ws.max_row, 2).number_format = "dd-mmm-yy"
            ws.cell(ws.max_row, 11).number_format = NUM

    # Term contracts (for the month of `today`)
    cur_month = today.isoformat()[:7]
    ws = _sheet(wb, "Term Contracts", ["Counterparty", "Grade", "Side", "Incoterm", "Status", "Period", "Tolerance",
                                       f"Target ({cur_month})", "Unit", "Target bbl", "Lifted bbl", "Scheduled bbl",
                                       "Left bbl", "Deal / Contract #", "Notes"],
                [22, 12, 9, 10, 11, 17, 11, 14, 7, 13, 13, 13, 14, 18, 40])
    for t in domain.term_summary(ds, cur_month, include_archived=False):
        if t["period_status"] == "past":
            continue
        md = t["month_detail"]
        mo = t["month"]
        period = f"{t['start_month'] or ''}..{t['end_month'] or ''}" if (t["start_month"] or t["end_month"]) else ""
        tol_str = f"±{t['tolerance_pct']:g}%" if t.get("tolerance_pct") is not None else None
        left_val = 0.0 if md.get("within_tolerance") else mo["remaining_bbl"]
        st_label = "Satisfied (in tol.)" if md.get("within_tolerance") else t["period_status"].capitalize()
        ws.append([t["counterparty"], t["grade"], t["side"], t["incoterm"], st_label, period, tol_str,
                   md["effective_qty"], md["effective_unit"] if md["effective_qty"] is not None else None,
                   mo["monthly_bbl"], mo["lifted_bbl"], mo["scheduled_bbl"], left_val,
                   t["display_stem"], md.get("notes") or t.get("notes")])
        r = ws.max_row
        for c in (10, 11, 12, 13):
            ws.cell(r, c).number_format = NUM

    # Tank legs
    ws = _sheet(wb, "Tank Legs", ["Move Code", "Date", "Tank", "Planned", "BOL", "Actual", "Effective", "SG",
                                  "Outturn %", "Notes"], [13, 11, 8, 12, 12, 12, 12, 8, 10, 40])
    for m in ds.movements.values():
        for leg in ds.legs.get(m["id"], []):
            v = domain.leg_view(leg)
            ws.append([m["move_code"], domain.parse_date(m["move_date"]), leg["tank_id"], leg["planned_bbl"],
                       leg["bol_bbl"], leg["actual_bbl"], v["effective_bbl"], leg["measured_sg"],
                       round(v["outturn_pct"], 3) if v["outturn_pct"] is not None else None, leg.get("notes")])
            r = ws.max_row
            ws.cell(r, 2).number_format = "dd-mmm-yy"
            for c in range(4, 8):
                ws.cell(r, c).number_format = NUM

    # Gauges
    ws = _sheet(wb, "Gauges", ["Date", "Tank", "Gauged", "Prior book", "Variance", "Notes"], [11, 8, 13, 13, 12, 50])
    for g in ds.gauges:
        d = domain.parse_date(g["gauge_date"])
        prior = proj.prior_book.get((d, g["tank_id"]))
        has_prior = prior is not None and d > proj.start
        ws.append([d, g["tank_id"], g["gauged_bbl"], prior if has_prior else None,
                   g["gauged_bbl"] - prior if has_prior else None, g.get("notes")])
        r = ws.max_row
        ws.cell(r, 1).number_format = "dd-mmm-yy"
        for c in (3, 4, 5):
            ws.cell(r, c).number_format = NUM

    # Documents
    ws = _sheet(wb, "Documents", ["Move Code", "Type", "Filename", "Path (relative to cloud root)", "Added"],
                [13, 22, 40, 70, 18])
    for d in sorted([*[x for v in ds.docs.values() for x in v], *ds.unassigned_docs], key=lambda x: x["added_at"]):
        m = ds.movements.get(d["movement_id"]) if d["movement_id"] else None
        ws.append([m["move_code"] if m else "(unassigned)", d["doc_type"], d["filename"], d["rel_path"], d["added_at"]])

    info = wb.create_sheet("About", 0)
    info["A1"] = "HELM (Hub for Logistics, Execution, and Movements) — read-only snapshot"
    info["A1"].font = Font(bold=True, size=14)
    info["A3"] = "Generated"
    info["B3"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    info["A4"] = "Source"
    info["B4"] = "Edit data in HELM; changes made in this file are not imported back."
    info["A5"] = "Colours"
    info["B5"] = "Yellow tank cell = planned (no actual yet). Red balance = over Gross Safe Fill. Amber = under Min Circ."
    info.column_dimensions["A"].width = 14
    info.column_dimensions["B"].width = 100

    for sheet in wb.worksheets:
        sheet.protection.sheet = True
        sheet.protection.autoFilter = False
        sheet.protection.sort = False
        sheet.protection.formatColumns = False
    return wb


def write_snapshot(path: Path | None = None) -> Path:
    path = path or export_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with db.session() as conn:
        wb = build_workbook(conn)
    tmp = path.with_name(f".{path.stem}.{os.getpid()}.tmp.xlsx")
    wb.save(tmp)
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if attempt == 7:
                tmp.unlink(missing_ok=True)
                raise PermissionError(
                    f"'{path.name}' is locked (open in Excel?). Close it and export again."
                ) from None
            time.sleep(0.25 * (attempt + 1))
    config.update_state(last_export_at=datetime.now().isoformat(timespec="seconds"), last_export_error=None)
    return path
