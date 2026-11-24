"""Read-only team snapshot: <CloudRoot>/Fuel Oil Schedule - Latest.xlsx (written atomically)."""
from __future__ import annotations

from io import BytesIO
import json
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import coa, config, db, domain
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

    # Vessel & Barge COAs
    unit_records = domain_unit_records(ds)
    _append_vessel_barge_sheet(wb, unit_records)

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


# --------------------------------------------------------------------------- Cargo / Barge Quality Tracking Sheet

QUALITY_SPEC_COLS = [
    # (spec_key, header, width, number_format, group)
    ("api", "API (°API)", 11, "0.00", "grav"),
    ("sg", "SG (60/60°F)", 12, "0.0000", "grav"),
    ("visc50", "Visc 50°C (cSt)", 14, "#,##0.0", "visc"),
    ("visc100", "Visc 100°C (cSt)", 14, "#,##0.0", "visc"),
    ("visc40", "Visc 40°C (cSt)", 13, "#,##0.0", "visc"),
    ("sulfur", "Sulfur (wt%)", 12, "0.000", "sulf"),
    ("carbon", "MCR (wt%)", 11, "0.00", "mcr"),
    ("_metals_total", "Metals Total (ppm)", 16, "#,##0.0", "metals"),
    ("vanadium", "V (ppm)", 10, "#,##0.0", "metals"),
    ("nickel", "Ni (ppm)", 10, "#,##0.0", "metals"),
    ("sodium", "Na (ppm)", 10, "#,##0.0", "metals"),
    ("iron", "Fe (ppm)", 10, "#,##0.0", "metals"),
    ("_alsi_eff", "Al+Si (ppm)", 12, "#,##0.0", "metals"),
    ("aluminium", "Al (ppm)", 10, "#,##0.0", "metals"),
    ("silicon", "Si (ppm)", 10, "#,##0.0", "metals"),
    ("calcium", "Ca (ppm)", 10, "#,##0.0", "metals"),
    ("zinc", "Zn (ppm)", 10, "#,##0.0", "metals"),
    ("phosphorus", "P (ppm)", 10, "#,##0.0", "metals"),
    ("potassium", "K (ppm)", 10, "#,##0.0", "metals"),
    ("copper", "Cu (ppm)", 10, "#,##0.0", "metals"),
    ("chlorides", "Chlorides (ppm)", 14, "0.00", "other"),
    ("nitrogen", "Nitrogen (ppm)", 13, "#,##0", "other"),
    ("ash", "Ash (wt%)", 11, "0.000", "other"),
    ("asphaltenes", "Asphaltenes (wt%)", 15, "0.00", "other"),
    ("sediment", "Sediment (wt%)", 13, "0.000", "other"),
    ("water", "Water (vol%)", 12, "0.00", "other"),
    ("bsw", "BS&W (vol%)", 12, "0.00", "other"),
    ("_flash_f", "Flash (°F)", 12, "0.0", "other"),
    ("_flash_c", "Flash (°C)", 12, "0.0", "other"),
    ("_pour_f", "Pour (°F)", 11, "0.0", "other"),
    ("_pour_c", "Pour (°C)", 11, "0.0", "other"),
    ("density", "Density @ 15°C", 14, "#,##0.0", "other"),
    ("h2s", "H2S liq (ppm)", 12, "0.00", "other"),
    ("h2s_vapor", "H2S vap (ppm)", 12, "0.0", "other"),
    ("tan", "TAN (mg KOH/g)", 13, "0.00", "other"),
    ("ccai", "CCAI", 10, "0.0", "other"),
]


def _cell_spec_val(raw):
    """Numeric float when uncensored so Excel can chart/average it directly; preserved string when < or >."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if coa.is_censored(text):
        return text
    num = coa.spec_number(text)
    return num if num is not None else text


def domain_unit_records(ds: domain.Dataset) -> list[dict]:
    """Flatten all delivery_units across movements with movement & commercial deal metadata."""
    docs_by_id = {}
    for d_list in ds.docs.values():
        for d in d_list:
            docs_by_id[d["id"]] = d
    for d in ds.unassigned_docs:
        docs_by_id[d["id"]] = d

    records = []
    for mid, m in ds.movements.items():
        u_list = ds.units.get(mid, [])
        if not u_list:
            continue
        m_deals = ds.deals.get(mid, [])
        m_legs = ds.legs.get(mid, [])
        tank_bbl = sum(abs(domain.effective_bbl(l)) for l in m_legs)
        deal_bbls = [domain.deal_bbl(d) for d in m_deals if domain.deal_bbl(d) is not None]
        fallback_bbl = tank_bbl if tank_bbl > 0 else (max(deal_bbls) if deal_bbls else None)

        cps = list(dict.fromkeys(d["counterparty"] for d in m_deals if d.get("counterparty")))
        sides = list(dict.fromkeys(d["side"] for d in m_deals if d.get("side") and d["side"] != "INTERNAL"))
        if not sides and m_deals:
            sides = [m_deals[0]["side"]]
        grades = list(dict.fromkeys(d["grade"] for d in m_deals if d.get("grade")))
        trades = list(dict.fromkeys(d["trade_number"] for d in m_deals if d.get("trade_number")))
        stems = list(dict.fromkeys(d["term_stem"] for d in m_deals if d.get("term_stem")))

        for u in u_list:
            specs = json.loads(u.get("specs") or "[]") if isinstance(u.get("specs"), str) else list(u.get("specs") or [])
            api_val, sg_val, api_src = coa.api_and_sg(specs)
            mb = coa.metals_breakdown(specs)
            doc = docs_by_id.get(u.get("document_id")) if u.get("document_id") else None
            eff_vol = u["volume_bbl"] if u.get("volume_bbl") is not None else (
                round(fallback_bbl / len(u_list), 2) if fallback_bbl is not None and len(u_list) == 1 else None
            )
            spec_map = {s["key"]: s["value"] for s in specs if isinstance(s, dict) and s.get("key")}
            records.append({
                "id": u["id"],
                "movement_id": mid,
                "move_code": m["move_code"],
                "move_date": m["move_date"],
                "stage": m["stage"],
                "is_potential": bool(m["is_potential"]),
                "movement_type": m["movement_type"],
                "location": m["location"],
                "description": m.get("description") or "",
                "unit_type": u["unit_type"],
                "name": u["name"],
                "volume_bbl": u.get("volume_bbl"),
                "effective_volume_bbl": eff_vol,
                "sample_date": u.get("sample_date"),
                "effective_date": u.get("sample_date") or m["move_date"],
                "lab": u.get("lab"),
                "document_id": u.get("document_id"),
                "filename": doc["filename"] if doc else None,
                "doc_type": doc["doc_type"] if doc else None,
                "notes": u.get("notes"),
                "sort_order": u.get("sort_order", 0),
                "specs": specs,
                "spec_map": spec_map,
                "api": round(api_val, 2) if api_val is not None else None,
                "sg": round(sg_val, 4) if sg_val is not None else None,
                "api_source": api_src,
                "alsi_effective": mb["alsi_effective"],
                "metals_total": mb["metals_total"],
                "counterparties": cps,
                "counterparty": " / ".join(cps) if cps else "",
                "sides": sides,
                "side": "/".join(sides) if sides else "",
                "grades": grades,
                "grade": "/".join(grades) if grades else "",
                "trade_numbers": trades,
                "trade_number": " / ".join(trades) if trades else "",
                "term_stems": stems,
                "updated_at": u.get("updated_at"),
                "updated_by": u.get("updated_by"),
            })
    return records


def _unit_spec_cell(rec: dict, key: str):
    if key == "api":
        raw = rec["spec_map"].get("api")
        return _cell_spec_val(raw) if raw is not None else rec.get("api")
    if key == "sg":
        raw = rec["spec_map"].get("sg")
        return _cell_spec_val(raw) if raw is not None else rec.get("sg")
    if key == "_alsi_eff":
        raw = rec["spec_map"].get("alsi")
        return _cell_spec_val(raw) if raw is not None else rec.get("alsi_effective")
    if key == "_metals_total":
        return rec.get("metals_total")
    if key in ("_flash_f", "_flash_c", "_pour_f", "_pour_c"):
        base_key = "flash" if key.startswith("_flash") else "pour"
        want_f = key.endswith("_f")
        spec_obj = next((s for s in (rec.get("specs") or []) if isinstance(s, dict) and s.get("key") == base_key), None)
        if not spec_obj:
            return None
        tp = coa.temp_pair(spec_obj.get("value"), spec_obj.get("unit"))
        if tp is not None:
            if tp["censored"]:
                return tp["f"] if want_f else tp["c"]
            return round(tp["f_num"] if want_f else tp["c_num"], 1)
        # Unitless legacy manual entry: preserve value in the °F column rather than dropping it
        return _cell_spec_val(spec_obj.get("value")) if want_f else None
    return _cell_spec_val(rec["spec_map"].get(key))


def _append_vessel_barge_sheet(wb: Workbook, records: list[dict]) -> None:
    fixed_headers = [
        ("Move Date", 11), ("Sample Date", 11), ("Move Code", 13), ("Side", 8), ("Counterparty", 20),
        ("Grade", 11), ("Carrier", 9), ("Vessel / Barge", 20), ("Volume (bbl)", 13),
    ]
    core_keys = [c for c in QUALITY_SPEC_COLS if c[0] in (
        "api", "sg", "visc50", "visc100", "sulfur", "carbon", "_metals_total",
        "vanadium", "nickel", "sodium", "iron", "_alsi_eff", "calcium", "zinc",
        "ash", "asphaltenes", "sediment", "water", "_flash_f", "_flash_c", "_pour_f", "_pour_c", "h2s", "ccai",
    )]
    tail_headers = [("Location", 12), ("Trade #", 18), ("Lab", 12), ("COA File", 28), ("Notes", 34)]
    headers = [h for h, _ in fixed_headers] + [h for _, h, _, _, _ in core_keys] + [h for h, _ in tail_headers]
    widths = [w for _, w in fixed_headers] + [w for _, _, w, _, _ in core_keys] + [w for _, w in tail_headers]
    ws = _sheet(wb, "Vessel & Barge COAs", headers, widths)
    ordered = sorted(records, key=lambda r: (r["effective_date"], r["move_date"], r["movement_id"], r["sort_order"], r["id"]))
    for rec in ordered:
        vol = rec["volume_bbl"] if rec["volume_bbl"] is not None else rec["effective_volume_bbl"]
        row = [
            domain.parse_date(rec["move_date"]),
            domain.parse_date(rec["sample_date"]) if rec.get("sample_date") else None,
            rec["move_code"], rec["side"], rec["counterparty"], rec["grade"],
            rec["unit_type"], rec["name"], vol,
            *[_unit_spec_cell(rec, k) for k, _, _, _, _ in core_keys],
            rec["location"], rec["trade_number"], rec.get("lab"), rec.get("filename"), rec.get("notes"),
        ]
        ws.append(row)
        r_idx = ws.max_row
        ws.cell(r_idx, 1).number_format = "dd-mmm-yy"
        ws.cell(r_idx, 2).number_format = "dd-mmm-yy"
        ws.cell(r_idx, 9).number_format = "#,##0"
        for i, (_, _, _, fmt, _) in enumerate(core_keys):
            cell = ws.cell(r_idx, 10 + i)
            if isinstance(cell.value, (int, float)):
                cell.number_format = fmt
    if ws.max_row >= 2:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{ws.max_row}"


def build_quality_tracking_workbook(records: list[dict], summary: dict, filter_label: str = "") -> bytes:
    """Standalone, unlocked Excel Quality Tracking Sheet for analysts (chronological, numeric, with summary stats)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Quality Tracker"

    # Include any custom specs present in these records alongside standard QUALITY_SPEC_COLS
    known_keys = {k for k, _, _, _, _ in QUALITY_SPEC_COLS} | {"alsi", "flash", "pour"}
    extra_specs: list[tuple[str, str]] = []
    seen_extra: set[str] = set()
    for rec in records:
        for s in rec.get("specs") or []:
            k = s.get("key")
            if k and k not in known_keys and k not in seen_extra:
                seen_extra.add(k)
                u_str = f" ({s['unit']})" if s.get("unit") else ""
                lbl = f"{s.get('label') or k}{u_str}"
                extra_specs.append((k, lbl))

    spec_cols = list(QUALITY_SPEC_COLS) + [(k, lbl, 14, "0.00", "custom") for k, lbl in extra_specs]
    lead_cols = [
        ("Move Date", 12), ("Sample Date", 12), ("Counterparty", 20), ("Vessel / Barge", 20),
        ("Carrier", 9), ("Side", 8), ("Grade", 11), ("Volume (bbl)", 13),
    ]
    tail_cols = [
        ("Location", 12), ("Trade #", 18), ("Move Code", 13), ("Stage", 11),
        ("Lab", 12), ("COA File", 28), ("Notes", 36),
    ]
    headers = [h for h, _ in lead_cols] + [h for _, h, _, _, _ in spec_cols] + [h for h, _ in tail_cols]
    widths = [w for _, w in lead_cols] + [w for _, _, w, _, _ in spec_cols] + [w for _, w in tail_cols]

    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # Title banner (Rows 1-2)
    title_fill = PatternFill("solid", fgColor="1E293B")
    sub_fill = PatternFill("solid", fgColor="F1F5F9")
    ws["A1"] = f"Cargo Quality Tracking Sheet{f' — {filter_label}' if filter_label else ''}"
    ws["A1"].font = Font(bold=True, size=13, color="FFFFFF")
    for c in range(1, min(len(headers) + 1, 18)):
        ws.cell(1, c).fill = title_fill
    vol_str = f"{summary.get('total_bbl', 0):,.0f} bbl" if summary.get("total_bbl") else "—"
    ws["A2"] = (
        f"Deliveries: {summary.get('count', len(records))}  |  With specs: {summary.get('with_specs', 0)}  |  "
        f"Total volume: {vol_str}  |  Exported {datetime.now():%Y-%m-%d %H:%M} from HELM"
    )
    ws["A2"].font = Font(italic=True, size=10, color="334155")
    for c in range(1, min(len(headers) + 1, 18)):
        ws.cell(2, c).fill = sub_fill

    # Summary block (Rows 4-6: Weighted/Mean Avg, Min, Max)
    stats = summary.get("stats") or {}
    metals_stat = summary.get("metals_total")
    alsi_vals = [r["alsi_effective"] for r in records if r.get("alsi_effective") is not None]
    sum_fill = PatternFill("solid", fgColor="EEF2FF")
    thin_bottom = Border(bottom=Side(style="thin", color="CBD5E1"))

    def stat_for(key: str, field: str):
        if key == "_metals_total":
            return metals_stat.get(field) if metals_stat else None
        if key == "_alsi_eff":
            st = stats.get("alsi")
            if st:
                return st.get(field)
            if not alsi_vals:
                return None
            if field == "avg":
                return round(sum(alsi_vals) / len(alsi_vals), 1)
            return round(min(alsi_vals) if field == "min" else max(alsi_vals), 1)
        st = stats.get(key)
        return st.get(field) if st else None

    for offset, (row_label, stat_key) in enumerate((
        ("Weighted / Mean Avg", "avg"),
        ("Minimum", "min"),
        ("Maximum", "max"),
    )):
        r_num = 4 + offset
        ws.cell(r_num, 3, row_label).font = Font(bold=(offset == 0), italic=(offset > 0), color="1E293B")
        if offset == 0 and summary.get("total_bbl"):
            c_vol = ws.cell(r_num, 8, summary["total_bbl"])
            c_vol.number_format = "#,##0"
            c_vol.font = Font(bold=True)
        for i, (k, _, _, fmt, _) in enumerate(spec_cols):
            val = stat_for(k, stat_key)
            cell = ws.cell(r_num, len(lead_cols) + 1 + i, val)
            if isinstance(val, (int, float)):
                cell.number_format = fmt
            if offset == 0:
                cell.font = Font(bold=True)
        for c in range(1, len(headers) + 1):
            ws.cell(r_num, c).fill = sum_fill
            if offset == 2:
                ws.cell(r_num, c).border = thin_bottom

    # Header row at Row 8 (distinct subtle group tints for API/SG, Visc, Sulfur, MCR, Metals)
    group_fills = {
        "lead": PatternFill("solid", fgColor="E2E8F0"),
        "grav": PatternFill("solid", fgColor="DBEAFE"),
        "visc": PatternFill("solid", fgColor="E0F2FE"),
        "sulf": PatternFill("solid", fgColor="FEF3C7"),
        "mcr": PatternFill("solid", fgColor="FCE7F3"),
        "metals": PatternFill("solid", fgColor="EDE9FE"),
        "other": PatternFill("solid", fgColor="F1F5F9"),
        "custom": PatternFill("solid", fgColor="F1F5F9"),
        "tail": PatternFill("solid", fgColor="E2E8F0"),
    }
    header_row = 8
    header_border = Border(top=Side(style="medium", color="64748B"), bottom=Side(style="medium", color="64748B"))
    for idx, text in enumerate(headers, start=1):
        cell = ws.cell(header_row, idx, text)
        cell.font = Font(bold=True, color="0F172A")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = header_border
        if idx <= len(lead_cols):
            grp = "lead"
        elif idx <= len(lead_cols) + len(spec_cols):
            grp = spec_cols[idx - len(lead_cols) - 1][4]
        else:
            grp = "tail"
        cell.fill = group_fills.get(grp, group_fills["other"])
    ws.row_dimensions[header_row].height = 26
    ws.freeze_panes = "E9"

    # Data rows (chronological oldest -> newest so turnaround charts plot naturally over time)
    ordered = sorted(records, key=lambda r: (r["effective_date"], r["move_date"], r["movement_id"], r["sort_order"], r["id"]))
    for rec in ordered:
        vol = rec["volume_bbl"] if rec["volume_bbl"] is not None else rec["effective_volume_bbl"]
        row_vals = [
            domain.parse_date(rec["move_date"]),
            domain.parse_date(rec["sample_date"]) if rec.get("sample_date") else None,
            rec["counterparty"],
            rec["name"],
            rec["unit_type"],
            rec["side"],
            rec["grade"],
            vol,
            *[_unit_spec_cell(rec, k) for k, _, _, _, _ in spec_cols],
            rec["location"],
            rec["trade_number"],
            rec["move_code"],
            STAGE_LABELS.get(rec["stage"], rec["stage"]),
            rec.get("lab"),
            rec.get("filename"),
            rec.get("notes"),
        ]
        ws.append(row_vals)
        r_idx = ws.max_row
        ws.cell(r_idx, 1).number_format = "dd-mmm-yy"
        ws.cell(r_idx, 2).number_format = "dd-mmm-yy"
        ws.cell(r_idx, 8).number_format = "#,##0"
        for i, (_, _, _, fmt, _) in enumerate(spec_cols):
            c = ws.cell(r_idx, len(lead_cols) + 1 + i)
            if isinstance(c.value, (int, float)):
                c.number_format = fmt

    last_row = max(ws.max_row, header_row)
    ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(headers))}{last_row}"

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

