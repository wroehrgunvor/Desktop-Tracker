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
    today = today or config.today_local()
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
    me_by_date: dict[str, str] = {}
    for ym in sorted(set(ds.month_ends.keys()) | set(ds.month_end_docs.keys())):
        end_iso = domain.month_last_day(ym).isoformat()
        me_by_date[end_iso] = ym
        by_date.setdefault(end_iso, {})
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
            ym = me_by_date.get(day) or (day[:7] if day == domain.month_last_day(day[:7]).isoformat() else None)
            me = ds.month_ends.get(ym) if ym else None
            me_docs = ds.month_end_docs.get(ym, []) if ym else []
            stage_lbl = "Reconciled" if (me and me.get("reconciled")) else ("Gauged" if obj else "Open")
            desc = "MONTH END GAUGE — BOSTCO"
            if me and me.get("notes"):
                desc = f"{desc} · {me['notes'].splitlines()[0]}"
            doc_note = f"{len(me_docs)} reconciliation doc{'s' if len(me_docs) != 1 else ''}" if me_docs else ""
            row = [domain.parse_date(day), stage_lbl, "", "MONTH END", desc, "", "", "", "", "BOSTCO", "", ""]
            row += [obj[t]["gauged_bbl"] if t in obj else None for t in tank_ids] + [None] + [running[t] for t in tank_ids] + [doc_note, f"ME-{ym}" if ym else ""]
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

    # Cargo & Parcel COAs
    unit_records = domain_unit_records(ds)
    _append_cargo_parcel_sheet(wb, unit_records)

    # Documents
    ws = _sheet(wb, "Documents", ["Move Code", "Type", "Filename", "Path (relative to cloud root)", "Added"],
                [13, 22, 40, 70, 18])
    me_doc_month = {d["id"]: ym for ym, dl in ds.month_end_docs.items() for d in dl}
    all_docs = [
        *[x for v in ds.docs.values() for x in v],
        *[x for v in ds.month_end_docs.values() for x in v],
        *ds.unassigned_docs,
    ]
    for d in sorted(all_docs, key=lambda x: x["added_at"]):
        m = ds.movements.get(d["movement_id"]) if d["movement_id"] else None
        if m:
            owner = m["move_code"]
        elif d["id"] in me_doc_month:
            owner = f"MONTH-END {me_doc_month[d['id']]}"
        else:
            owner = "(unassigned)"
        ws.append([owner, d["doc_type"], d["filename"], d["rel_path"], d["added_at"]])

    info = wb.create_sheet("About", 0)
    info["A1"] = "HELM (Hub for Logistics, Execution, and Movements) — read-only snapshot"
    info["A1"].font = Font(bold=True, size=14)
    info["A3"] = "Generated"
    info["B3"] = config.now_local().strftime("%Y-%m-%d %H:%M")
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
    config.update_state(last_export_at=config.now_local().isoformat(timespec="seconds"), last_export_error=None)
    return path


# --------------------------------------------------------------------------- Cargo & Parcel Quality Tracking Sheet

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


def _append_cargo_parcel_sheet(wb: Workbook, records: list[dict]) -> None:
    fixed_headers = [
        ("Move Date", 11), ("Sample Date", 11), ("Move Code", 13), ("Side", 8), ("Counterparty", 20),
        ("Grade", 11), ("Carrier", 10), ("Cargo / Parcel", 20), ("Volume (bbl)", 13),
    ]
    core_keys = [c for c in QUALITY_SPEC_COLS if c[0] in (
        "api", "sg", "visc50", "visc100", "sulfur", "carbon", "_metals_total",
        "vanadium", "nickel", "sodium", "iron", "_alsi_eff", "calcium", "zinc",
        "ash", "asphaltenes", "sediment", "water", "_flash_f", "_flash_c", "_pour_f", "_pour_c", "h2s", "ccai",
    )]
    tail_headers = [("Location", 12), ("Trade #", 18), ("Lab", 12), ("COA File", 28), ("Notes", 34)]
    headers = [h for h, _ in fixed_headers] + [h for _, h, _, _, _ in core_keys] + [h for h, _ in tail_headers]
    widths = [w for _, w in fixed_headers] + [w for _, _, w, _, _ in core_keys] + [w for _, w in tail_headers]
    ws = _sheet(wb, "Cargo & Parcel COAs", headers, widths)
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
        ("Move Date", 12), ("Sample Date", 12), ("Counterparty", 20), ("Cargo / Parcel", 20),
        ("Carrier", 10), ("Side", 8), ("Grade", 11), ("Volume (bbl)", 13),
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
    ws["A1"] = f"Cargo & Parcel Quality Tracking Sheet{f' — {filter_label}' if filter_label else ''}"
    ws["A1"].font = Font(bold=True, size=13, color="FFFFFF")
    for c in range(1, min(len(headers) + 1, 18)):
        ws.cell(1, c).fill = title_fill
    vol_str = f"{summary.get('total_bbl', 0):,.0f} bbl" if summary.get("total_bbl") else "—"
    ws["A2"] = (
        f"Cargo / Parcels: {summary.get('count', len(records))}  |  With specs: {summary.get('with_specs', 0)}  |  "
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


def build_charybdis_blend_workbook(
    draft: dict,
    eval_res: dict,
    tanks: list[dict] | None = None,
    saved_blends: list[dict] | None = None,
    hub_only: bool = False,
) -> bytes:
    """Build an unlocked, analyst/trader-ready Excel Blend Sheet (.xlsx) for Charybdis."""
    wb = Workbook()
    wb.remove(wb.active)

    navy_fill = PatternFill("solid", fgColor="0F172A")
    sec_fill = PatternFill("solid", fgColor="E2E8F0")
    sub_fill = PatternFill("solid", fgColor="F8FAFC")
    tot_fill = PatternFill("solid", fgColor="EFF6FF")
    ok_font = Font(bold=True, color="15803D")
    over_font = Font(bold=True, color="DC2626")
    thin_line = Border(bottom=Side(style="thin", color="CBD5E1"))
    med_hdr = Border(top=Side(style="medium", color="475569"), bottom=Side(style="medium", color="475569"))

    if not hub_only:
        ws = wb.create_sheet("Blend Sheet")
        study_name = str(draft.get("name") or "Charybdis Blend Study")
        blend_code = draft.get("blend_code") or "Unsaved Study"
        target_date = draft.get("target_date") or date.today().isoformat()
        mode_map = {
            "in_tank": "In-Tank Blend",
            "inline_out": "Inline Outbound Cargo / Parcel",
            "floating": "Floating / B2B Parcel",
            "what_if": "What-If Lab Study",
        }
        mode_lbl = mode_map.get(str(draft.get("blend_mode") or ""), str(draft.get("blend_mode") or ""))
        hl = eval_res.get("headline") or {}
        econ = eval_res.get("economics") or {}
        hyd = eval_res.get("hydraulics") or {}
        tot_bbl = float(eval_res.get("total_bbl") or 0.0)
        tot_mt = float(eval_res.get("total_mt") or 0.0)
        tgt_bbl = float(draft["target_total_bbl"]) if draft.get("target_total_bbl") else None

        # Banner
        ws.cell(1, 1, f"CHARYBDIS BLEND SHEET — {study_name}").font = Font(bold=True, size=13, color="FFFFFF")
        for col_i in range(1, 17):
            ws.cell(1, col_i).fill = navy_fill
        ws.row_dimensions[1].height = 24

        # Summary Block (Rows 3-6)
        meta_pairs = [
            ("Blend Code", blend_code, "Target Volume (bbl)", tgt_bbl, "#,##0"),
            ("Blend Date", target_date, "Allocated Volume (bbl)", round(tot_bbl, 1), "#,##0.0"),
            ("Mode", mode_lbl, "Remaining to Target (bbl)", round(tgt_bbl - tot_bbl, 1) if tgt_bbl is not None else None, "+#,##0.0;-#,##0.0;0"),
            ("Grade / Location", f"{draft.get('target_grade') or 'LSFO'} · {draft.get('location') or 'BOSTCO'}", "Total Mass (mt)", round(tot_mt, 2), "#,##0.00"),
        ]
        if draft.get("receiving_tank_id") or hyd:
            recv_id = hyd.get("receiving_tank_id") or draft.get("receiving_tank_id")
            meta_pairs.append((
                "Receiving Tank",
                f"Tank {recv_id}" + (f" (Final {hyd.get('final_tank_bbl', 0):,.0f} / {hyd.get('gross_safe_fill', 0):,.0f} bbl)" if hyd else ""),
                "Ullage Remaining (bbl)",
                hyd.get("ullage_remaining_bbl"),
                "#,##0.0",
            ))
        if econ.get("avg_cost_per_bbl") is not None or draft.get("sell_price_per_bbl") is not None:
            meta_pairs.append((
                "Blend Cost ($/bbl)",
                econ.get("avg_cost_per_bbl"),
                "Margin ($/bbl)",
                econ.get("margin_per_bbl"),
                "$#,##0.00;[Red]-$#,##0.00",
            ))

        r_cur = 3
        for k1, v1, k2, v2, num_fmt in meta_pairs:
            ws.cell(r_cur, 1, k1).font = Font(bold=True, color="475569")
            c_v1 = ws.cell(r_cur, 2, v1)
            if isinstance(v1, (int, float)):
                c_v1.number_format = "$#,##0.00"
            c_v1.font = Font(bold=True, color="0F172A")
            ws.cell(r_cur, 4, k2).font = Font(bold=True, color="475569")
            c_v2 = ws.cell(r_cur, 5, v2)
            if isinstance(v2, (int, float)) and num_fmt:
                c_v2.number_format = num_fmt
            c_v2.font = Font(bold=True, color="0F172A")
            for ci in range(1, 7):
                ws.cell(r_cur, ci).fill = sub_fill
            r_cur += 1

        # Section 1: Component Streams Recipe
        r_cur += 1
        ws.cell(r_cur, 1, "1. COMPONENT STREAMS & ASSUMED INPUT QUALITIES").font = Font(bold=True, size=11, color="0F172A")
        r_cur += 1
        comp_headers = [
            "#", "Source", "Stream / Tank", "Volume (bbl)", "% of Target", "Vol %",
            "Mass (mt)", "Wt %", "Max Drainable (bbl)", "Cost ($/bbl)", "Stream Cost ($)",
            "API (°API)", "SG", "Visc @ 50°C (cSt)", "Sulfur (wt%)", "Flash (°F)", "Pour (°F)", "Al+Si (mg/kg)",
        ]
        hdr_row = r_cur
        for ci, text in enumerate(comp_headers, start=1):
            cell = ws.cell(hdr_row, ci, text)
            cell.font = Font(bold=True, color="0F172A")
            cell.fill = sec_fill
            cell.border = med_hdr
            cell.alignment = Alignment(vertical="center", wrap_text=True, horizontal="right" if ci >= 4 else "left")
        ws.row_dimensions[hdr_row].height = 24

        comps = eval_res.get("components") or []
        first_data_row = hdr_row + 1
        tot_row = first_data_row + max(len(comps), 1)
        tgt_cell_val = tgt_bbl if (tgt_bbl and tgt_bbl > 0) else None

        if not comps:
            r_cur += 1
            ws.cell(r_cur, 3, "No active streams")
        else:
            for idx_c, c in enumerate(comps, start=1):
                r_cur += 1
                by_k = {s.get("key"): s.get("value") for s in (c.get("specs") or []) if isinstance(s, dict)}
                alsi_num = c.get("alsi") if c.get("alsi") is not None else coa.spec_number(by_k.get("alsi"))
                vol_v = float(c.get("volume_bbl") or 0.0)
                cost_r = c.get("cost_per_bbl")
                vals = [
                    idx_c,
                    c.get("source_kind") or "TANK",
                    c.get("label") or f"Stream {idx_c}",
                    vol_v,
                    f"=IF({tgt_cell_val or 0}>0, D{r_cur}/{tgt_cell_val or 1}, 0)" if tgt_cell_val else None,
                    f"=IF($D${tot_row}>0, D{r_cur}/$D${tot_row}, 0)",
                    float(c.get("mass_mt") or 0.0),
                    f"=IF($G${tot_row}>0, G{r_cur}/$G${tot_row}, 0)",
                    c.get("max_bbl"),
                    cost_r,
                    f"=IF(ISNUMBER(J{r_cur}), D{r_cur}*J{r_cur}, \"\")" if cost_r is not None else None,
                    c.get("api"),
                    c.get("sg"),
                    c.get("visc50"),
                    c.get("sulfur"),
                    c.get("flash_f"),
                    c.get("pour_f"),
                    alsi_num,
                ]
                for ci, val in enumerate(vals, start=1):
                    ws.cell(r_cur, ci, val).border = thin_line
                ws.cell(r_cur, 4).number_format = "#,##0.0"
                ws.cell(r_cur, 5).number_format = "0.0%"
                ws.cell(r_cur, 6).number_format = "0.0%"
                ws.cell(r_cur, 7).number_format = "#,##0.00"
                ws.cell(r_cur, 8).number_format = "0.0%"
                ws.cell(r_cur, 9).number_format = "#,##0"
                ws.cell(r_cur, 10).number_format = "$#,##0.00"
                ws.cell(r_cur, 11).number_format = "$#,##0"
                ws.cell(r_cur, 12).number_format = "0.00"
                ws.cell(r_cur, 13).number_format = "0.0000"
                ws.cell(r_cur, 14).number_format = "0.0"
                ws.cell(r_cur, 15).number_format = "0.000"
                ws.cell(r_cur, 16).number_format = "0.0"
                ws.cell(r_cur, 17).number_format = "0.0"
                ws.cell(r_cur, 18).number_format = "0.0"

        # Total / Blended Row
        r_cur = tot_row
        last_comp_row = tot_row - 1
        ws.cell(r_cur, 3, "TOTAL / BLENDED COMPOSITE").font = Font(bold=True, color="0F172A")
        if comps:
            ws.cell(r_cur, 4, f"=SUM(D{first_data_row}:D{last_comp_row})").number_format = "#,##0.0"
            if tgt_cell_val:
                ws.cell(r_cur, 5, f"=D{r_cur}/{tgt_cell_val}").number_format = "0.0%"
            ws.cell(r_cur, 6, 1.0).number_format = "0.0%"
            ws.cell(r_cur, 7, f"=SUM(G{first_data_row}:G{last_comp_row})").number_format = "#,##0.00"
            ws.cell(r_cur, 8, 1.0).number_format = "0.0%"
            if any(c.get("cost_per_bbl") is not None for c in comps):
                ws.cell(r_cur, 10, econ.get("avg_cost_per_bbl")).number_format = "$#,##0.00"
                ws.cell(r_cur, 11, f"=SUM(K{first_data_row}:K{last_comp_row})").number_format = "$#,##0"
        ws.cell(r_cur, 12, hl.get("api")).number_format = "0.00"
        ws.cell(r_cur, 13, hl.get("sg")).number_format = "0.0000"
        ws.cell(r_cur, 14, hl.get("visc50")).number_format = "0.0"
        ws.cell(r_cur, 15, hl.get("sulfur")).number_format = "0.000"
        ws.cell(r_cur, 16, hl.get("flash_f")).number_format = "0.0"
        ws.cell(r_cur, 17, hl.get("pour_f")).number_format = "0.0"
        ws.cell(r_cur, 18, hl.get("alsi")).number_format = "0.0"
        for ci in range(1, len(comp_headers) + 1):
            ws.cell(r_cur, ci).fill = tot_fill
            ws.cell(r_cur, ci).font = Font(bold=True, color="0F172A")
            ws.cell(r_cur, ci).border = med_hdr

        # Section 2: Blended Quality vs. Target Specs
        r_cur += 2
        ws.cell(r_cur, 1, "2. BLENDED QUALITY VS. TARGET SPECS").font = Font(bold=True, size=11, color="0F172A")
        r_cur += 1
        q_headers = ["Property", "Blended Value", "Unit", "Target Min", "Target Max", "Margin / Variance", "Basis / Correlation"]
        for ci, text in enumerate(q_headers, start=1):
            c_cell = ws.cell(r_cur, ci, text)
            c_cell.font = Font(bold=True, color="0F172A")
            c_cell.fill = sec_fill
            c_cell.border = med_hdr
            c_cell.alignment = Alignment(horizontal="right" if ci in (2, 4, 5, 6) else "left", vertical="center")

        cfg = eval_res.get("model_config") or draft.get("model_config") or {}
        cl = draft.get("custom_limits") or {}
        visc_basis_lbl = {"linear": "Linear Volume Avg", "mass": "ASTM D7152 Mass VBI"}.get(cfg.get("visc_basis"), "Refutas VBI (Volumetric)")
        flash_basis_lbl = {"min": "Conservative Min", "texaco": "OMS Texaco (-0.07)", "custom": f"Custom Rankine (x={cfg.get('flash_exponent')})"}.get(cfg.get("flash_method"), "OMS Ethyl (-0.06)")
        pour_basis_lbl = {"max": "Worst-Case Max", "generic": "ASTM D5949 Generic", "custom": f"Custom Rankine (x={cfg.get('pour_exponent')})"}.get(cfg.get("pour_method"), "OMS Ethyl (+0.08)")
        trace_lbl = "Mass-wt (missing diluted as 0)" if cfg.get("missing_spec_mode") == "zero_trace" else "Mass-wt"

        q_rows = [
            ("sulfur", "Sulfur", hl.get("sulfur"), "wt%", "0.000", 3, "Mass-wt"),
            ("visc50", "Viscosity @ 50°C", hl.get("visc50"), "cSt", "0.0", 1, visc_basis_lbl),
            ("api", "API Gravity", hl.get("api"), "°API", "0.00", 2, "Volumetric SG"),
            ("sg", "Specific Gravity", hl.get("sg"), "", "0.0000", 4, "Volumetric"),
            ("density", "Density @ 15°C", hl.get("density"), "kg/m³", "0.0", 1, "ASTM D1250"),
            ("flash", "Flash Point", hl.get("flash_f"), "°F", "0.0", 1, flash_basis_lbl),
            ("pour", "Pour Point", hl.get("pour_f"), "°F", "0.0", 1, pour_basis_lbl),
            ("alsi", "Al + Si (Cat Fines)", hl.get("alsi"), "mg/kg", "0.0", 1, trace_lbl),
            ("water", "Water", hl.get("water"), "vol%", "0.00", 2, "Vol-wt"),
            ("sediment", "TSP / Sediment", hl.get("sediment"), "wt%", "0.00", 2, trace_lbl),
            ("carbon", "Carbon Residue (MCR)", hl.get("carbon"), "wt%", "0.00", 2, "Mass-wt"),
            ("ash", "Ash", hl.get("ash"), "wt%", "0.000", 3, trace_lbl),
            ("vanadium", "Vanadium", hl.get("vanadium"), "mg/kg", "0.0", 1, trace_lbl),
            ("sodium", "Sodium", hl.get("sodium"), "mg/kg", "0.0", 1, trace_lbl),
            ("ccai", "CCAI", hl.get("ccai"), "", "0", 0, "ISO 8217"),
        ]
        for key, lbl, val, unit, nfmt, dp, basis_txt in q_rows:
            lim = cl.get(key) or {}
            if val is None and not lim and key not in ("sulfur", "visc50", "api", "density", "flash", "pour", "alsi"):
                continue
            r_cur += 1
            t_min = lim.get("min")
            t_max = lim.get("max")
            if key in ("flash", "pour") and lim.get("scale") == "C":
                t_min = round(float(t_min) * 9.0 / 5.0 + 32.0, 1) if t_min is not None else None
                t_max = round(float(t_max) * 9.0 / 5.0 + 32.0, 1) if t_max is not None else None
            margin_txt = None
            is_over = False
            if val is not None and (t_min is not None or t_max is not None):
                fv = float(val)
                if t_max is not None and fv > float(t_max) + 1e-9:
                    margin_txt = f"+{fv - float(t_max):.{dp}f} over max"
                    is_over = True
                elif t_min is not None and fv < float(t_min) - 1e-9:
                    margin_txt = f"-{float(t_min) - fv:.{dp}f} under min"
                    is_over = True
                elif t_min is not None and t_max is not None:
                    m_val = min(fv - float(t_min), float(t_max) - fv)
                    margin_txt = f"{m_val:.{dp}f} margin"
                elif t_max is not None:
                    margin_txt = f"{float(t_max) - fv:.{dp}f} under max"
                else:
                    margin_txt = f"+{fv - float(t_min):.{dp}f} above min"

            ws.cell(r_cur, 1, lbl).font = Font(bold=True, color="0F172A")
            c_b = ws.cell(r_cur, 2, val)
            if isinstance(val, (int, float)):
                c_b.number_format = nfmt
            c_b.font = Font(bold=True)
            ws.cell(r_cur, 3, unit)
            c_lo = ws.cell(r_cur, 4, t_min)
            if isinstance(t_min, (int, float)):
                c_lo.number_format = nfmt
            c_hi = ws.cell(r_cur, 5, t_max)
            if isinstance(t_max, (int, float)):
                c_hi.number_format = nfmt
            c_m = ws.cell(r_cur, 6, margin_txt)
            c_m.alignment = Alignment(horizontal="right")
            if margin_txt:
                c_m.font = over_font if is_over else ok_font
            ws.cell(r_cur, 7, basis_txt)
            for ci in range(1, 8):
                ws.cell(r_cur, ci).border = thin_line
                if is_over:
                    ws.cell(r_cur, ci).fill = DANGER_FILL

        # Section 3: Blend Assumptions Summary
        r_cur += 2
        ws.cell(r_cur, 1, "3. BLEND ASSUMPTIONS").font = Font(bold=True, size=11, color="0F172A")
        r_cur += 1
        assump_rows = [
            ("Viscosity Blending Model", visc_basis_lbl),
            ("Walther Temp Extrapolation Slope (B)", cfg.get("walther_slope", 3.5)),
            ("Flash Point Correlation", flash_basis_lbl),
            ("Pour Point Correlation", pour_basis_lbl),
            ("Unreported Trace Specs", "Dilute missing as 0 (clean cutter)" if cfg.get("missing_spec_mode") == "zero_trace" else "Average reported streams only"),
            ("Non-Detect (< X) COA Readings", cfg.get("censored_mode", "at_limit")),
            ("Volume Shrinkage (%)", f"{hl.get('shrinkage_pct', cfg.get('shrinkage_pct', 0))}% ({'Auto API' if cfg.get('auto_shrinkage') else 'Manual'})"),
            ("Shore Tank Drain Floor", "Min Circulation Floor" if cfg.get("drain_floor_mode") == "min_circ" else "Critical Zone Heel (1-3 kb)"),
            ("Calibration Offsets (Visc / S / API / Flash / Pour)",
             f"Visc {cfg.get('visc_bias_cst', 0):+g} cSt · S {cfg.get('sulfur_bias_wt', 0):+g} wt% · API {cfg.get('api_bias', 0):+g}° · Flash {cfg.get('flash_bias_f', 0):+g}°F · Pour {cfg.get('pour_bias_f', 0):+g}°F"),
        ]
        for k_lbl, v_lbl in assump_rows:
            ws.cell(r_cur, 1, k_lbl).font = Font(bold=True, color="475569")
            ws.cell(r_cur, 3, v_lbl)
            ws.cell(r_cur, 1).fill = sub_fill
            ws.cell(r_cur, 2).fill = sub_fill
            ws.cell(r_cur, 3).fill = sub_fill
            r_cur += 1

        col_widths = [5, 11, 26, 15, 13, 10, 12, 10, 18, 12, 14, 11, 10, 16, 13, 11, 11, 13]
        for ci, w in enumerate(col_widths, start=1):
            ws.column_dimensions[get_column_letter(ci)].width = w

        # Optional Tab 2: 2-Stream Mixing Curve
        sw = eval_res.get("sweep")
        if sw and sw.get("points"):
            ws_sw = _sheet(
                wb,
                "Mixing Curve",
                [
                    "Stream A %", "Stream A (bbl)", "Stream B (bbl)",
                    "Visc @ 50°C (Refutas)", "Visc @ 50°C (Linear)", "Sulfur (wt%)",
                    "API (°API)", "Flash (°F)", "Pour (°F)", "Cost ($/bbl)",
                ],
                [13, 15, 15, 20, 19, 14, 12, 12, 12, 13],
            )
            for pt in sw["points"]:
                ws_sw.append([
                    (pt.get("pct_a") or 0) / 100.0,
                    pt.get("vol_a_bbl"),
                    pt.get("vol_b_bbl"),
                    pt.get("visc50"),
                    pt.get("visc50_linear"),
                    pt.get("sulfur"),
                    pt.get("api"),
                    pt.get("flash_f"),
                    pt.get("pour_f"),
                    pt.get("cost_per_bbl"),
                ])
                rr = ws_sw.max_row
                ws_sw.cell(rr, 1).number_format = "0%"
                ws_sw.cell(rr, 2).number_format = "#,##0"
                ws_sw.cell(rr, 3).number_format = "#,##0"
                ws_sw.cell(rr, 4).number_format = "0.0"
                ws_sw.cell(rr, 5).number_format = "0.0"
                ws_sw.cell(rr, 6).number_format = "0.000"
                ws_sw.cell(rr, 7).number_format = "0.00"
                ws_sw.cell(rr, 8).number_format = "0.0"
                ws_sw.cell(rr, 9).number_format = "0.0"
                ws_sw.cell(rr, 10).number_format = "$#,##0.00"

    # Saved Blends Tab (when exporting from Hub / Library or when saved blends exist)
    if saved_blends is not None and (hub_only or len(saved_blends) > 0):
        ws_b = _sheet(
            wb,
            "Saved Blends",
            [
                "Blend Code", "Name", "Status", "Mode", "Blend Date", "Location", "Grade",
                "Receiving Tank", "Total (bbl)", "Total (mt)", "API (°API)", "Visc @ 50°C (cSt)",
                "Sulfur (wt%)", "Flash (°F)", "Pour (°F)", "Al+Si (mg/kg)", "Cost ($/bbl)", "Recipe Summary",
            ],
            [14, 28, 12, 13, 12, 11, 9, 14, 13, 11, 11, 16, 13, 11, 11, 13, 12, 44],
        )
        for b in saved_blends:
            b_hl = b.get("headline") or {}
            b_ec = b.get("economics") or {}
            recipe_txt = " + ".join(
                f"{c.get('label')}: {c.get('volume_bbl', 0):,.0f} bbl ({c.get('vol_pct', 0):.0f}%)"
                for c in (b.get("components") or [])
            )
            ws_b.append([
                b.get("blend_code"),
                b.get("name"),
                b.get("status"),
                b.get("blend_mode"),
                b.get("target_date"),
                b.get("location"),
                b.get("target_grade"),
                b.get("receiving_tank_id") or "",
                b.get("total_bbl"),
                b.get("total_mt"),
                b_hl.get("api"),
                b_hl.get("visc50"),
                b_hl.get("sulfur"),
                b_hl.get("flash_f"),
                b_hl.get("pour_f"),
                b_hl.get("alsi"),
                b_ec.get("avg_cost_per_bbl"),
                recipe_txt,
            ])
            rr = ws_b.max_row
            ws_b.cell(rr, 9).number_format = "#,##0"
            ws_b.cell(rr, 10).number_format = "#,##0.0"

    # Shore Tank Pool Snapshot Tab (as of blend / snapshot date)
    if tanks:
        snap_date = str(draft.get("target_date") or date.today().isoformat())[:10]
        ws_t = _sheet(
            wb,
            f"Shore Tanks ({snap_date})",
            [
                "Tank", "Grade", "Book Balance (bbl)", "Drainable to Crit Heel (bbl)",
                "Above Min Circ (bbl)", "Critical Heel (bbl)", "Min Circ (bbl)",
                "Net Safe Fill (bbl)", "Gross Safe Fill (bbl)", "Ullage (bbl)",
                "COA Sample Date", "Spec Basis", "API (°API)", "Visc @ 50°C (cSt)",
                "Sulfur (wt%)", "Flash (°F)", "Pour (°F)", "Al+Si (mg/kg)",
            ],
            [9, 9, 17, 22, 18, 16, 14, 16, 17, 14, 14, 24, 11, 16, 13, 11, 11, 13],
        )
        for tk in tanks:
            c_info = tk.get("coa") or {}
            ws_t.append([
                tk.get("id"),
                tk.get("grade"),
                tk.get("projected_bbl"),
                tk.get("pumpable_bbl"),
                tk.get("above_min_circ_bbl"),
                tk.get("critical_heel"),
                tk.get("min_circ"),
                tk.get("net_safe_fill"),
                tk.get("gross_safe_fill"),
                tk.get("ullage_bbl"),
                c_info.get("sample_date"),
                c_info.get("coa_basis") or ("Lab COA" if c_info else "No COA"),
                c_info.get("api"),
                c_info.get("visc50"),
                c_info.get("sulfur"),
                c_info.get("flash_f"),
                c_info.get("pour_f"),
                c_info.get("alsi"),
            ])
            rr = ws_t.max_row
            for col_n in range(3, 11):
                ws_t.cell(rr, col_n).number_format = "#,##0"

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_delay_workbook_bytes(conn, today: date | None = None, month: str | None = None) -> bytes:
    """Unlocked commercial delay & berth-sequence evidence workbook (.xlsx) across HELM terminals & BOSTCO."""
    from . import bostco, bostco_dock_log

    today = today or config.today_local()
    ds = domain.load(conn)
    warnings, proj = domain.analyze(ds, today, config.load_settings())
    ledger = bostco.delay_ledger_and_analytics(conn, ds, today=today)
    orders = bostco.portal_orders_rollup(conn, ds)
    dock_rollup = bostco_dock_log.dock_logs_rollup(conn)
    thermometer = bostco.congestion_thermometer(orders)
    throughput = bostco.prepaid_throughput_summary(ds, month or today.isoformat()[:7], today=today)

    wb = Workbook()
    wb.remove(wb.active)

    # Sheet 1: Delay & TSA Evidence Ledger (All Terminals)
    ws_d = _sheet(
        wb,
        "Delay Ledger",
        [
            "Location", "Move Code", "Move Date", "Movement / Conveyance", "Counterparty",
            "Tanks", "Dock / Line", "Category", "Lost Hours", "Lost Days",
            "Vapor H2S (ppm)", "Portal Order #", "Applicable TSA / Contract Clause",
            "Fee Credit / Exposure ($)", "Delay Root Cause & Sequence Summary", "Forward Planning Rule",
        ],
        [12, 13, 12, 30, 18, 16, 14, 24, 11, 10, 13, 15, 30, 16, 52, 42],
    )
    for r in ledger["delays"]:
        ws_d.append([
            r.get("location"),
            r.get("move_code") or "—",
            r.get("move_date") or r.get("date_window") or "",
            r.get("move_label"),
            r.get("counterparty") or "",
            r.get("tanks_text") or "",
            r.get("corridor_name") or r.get("corridor_id") or "",
            r.get("category_label"),
            r.get("lost_hours"),
            round(float(r.get("lost_hours") or 0.0) / 24.0, 2),
            r.get("h2s_ppm"),
            r.get("bostco_order_text") or "",
            r.get("tsa_clause") or "",
            r.get("cost_exposure_usd"),
            r.get("summary") or "",
            r.get("planning_rule") or "",
        ])
        rr = ws_d.max_row
        ws_d.cell(rr, 9).number_format = "0.0"
        ws_d.cell(rr, 10).number_format = "0.00"
        ws_d.cell(rr, 14).number_format = "$#,##0.00"
        if (r.get("lost_hours") or 0) >= 72:
            ws_d.cell(rr, 9).fill = DANGER_FILL
        elif (r.get("lost_hours") or 0) >= 24:
            ws_d.cell(rr, 9).fill = WARN_FILL
        for col_i in (4, 13, 15, 16):
            ws_d.cell(rr, col_i).alignment = Alignment(vertical="top", wrap_text=True)
    if ws_d.max_row >= 2:
        ws_d.auto_filter.ref = f"A1:P{ws_d.max_row}"

    # Sheet 2: Operational Milestones & Turnaround
    ws_m = _sheet(
        wb,
        "Movement Milestones",
        [
            "Move Code", "Date", "Stage", "Location", "Type", "Transport / Description",
            "Tanks", "Dock / Line", "Nominated At", "Terminal Cleared", "Notice Lag (h)",
            "Tendered / NOR", "Berthed", "Berth Wait (h)", "Commenced", "Completed",
            "Pause (h)", "Active Pump (h)", "Rate (bbl/h)", "Line Cleared", "Strip (h)",
            "Logged Delays (h)", "Portal Order #",
        ],
        [13, 11, 11, 12, 11, 30, 15, 14, 17, 17, 12, 17, 17, 12, 17, 17, 10, 12, 11, 17, 10, 13, 13],
    )
    for m in sorted(ds.movements.values(), key=lambda x: (x["move_date"], x["sort_order"]), reverse=True):
        chk = ds.bostco_checks.get(m["id"]) or {}
        ex = chk.get("execution") or bostco.movement_execution(ds, m, today=today)
        has_ts = any(m.get(k) for k in ("nominated_at", "tendered_at", "berthed_at", "commenced_at", "completed_at", "line_cleared_at"))
        if not has_ts and ex.get("logged_delay_hours", 0) <= 0 and m.get("location") != "BOSTCO":
            continue
        tanks_s = ", ".join(dict.fromkeys(l["tank_id"] for l in ds.legs.get(m["id"], [])))
        ws_m.append([
            m["move_code"],
            domain.parse_date(m["move_date"]),
            STAGE_LABELS.get(m["stage"], m["stage"]),
            m["location"],
            m["movement_type"],
            m.get("transport") or m.get("description") or "",
            tanks_s,
            ex.get("corridor_name") or "",
            (m.get("nominated_at") or "").replace("T", " "),
            (m.get("terminal_cleared_at") or "").replace("T", " "),
            ex.get("notice_lag_hours"),
            (m.get("tendered_at") or "").replace("T", " "),
            (m.get("berthed_at") or "").replace("T", " "),
            ex.get("berth_wait_hours"),
            (m.get("commenced_at") or "").replace("T", " "),
            (m.get("completed_at") or "").replace("T", " "),
            ex.get("pause_hours"),
            ex.get("active_pump_hours"),
            ex.get("achieved_rate_bbl_hr"),
            (m.get("line_cleared_at") or "").replace("T", " "),
            ex.get("strip_hours") if ex.get("strip_is_actual") else None,
            ex.get("logged_delay_hours") or None,
            m.get("bostco_order_nbr"),
        ])
        rr = ws_m.max_row
        ws_m.cell(rr, 2).number_format = "dd-mmm-yy"
        if (ex.get("berth_wait_hours") or 0) >= 24:
            ws_m.cell(rr, 14).fill = WARN_FILL

    # Sheet 3: BOSTCO Portal Line Segment Audit
    ws_p = _sheet(
        wb,
        "BOSTCO Portal Audit",
        [
            "Order #", "Order Seq", "Closeout Timestamp", "Line", "Segments",
            "Static Linefill (BBL)", "Status Transition", "Container",
            "Idle Gap vs Prior (h)", ">=48h Idle Gap?", "Out of Sequence?",
            "Jumped By (Orders)", "Linked HELM Move", "Piping Route Chain",
        ],
        [11, 13, 18, 15, 10, 16, 16, 12, 16, 13, 14, 14, 24, 58],
    )
    for o in orders:
        ws_p.append([
            o["order_nbr"],
            o["order_full"],
            (o["closeout_iso"] or "").replace("T", " "),
            o["corridor_name"],
            o["segment_count"],
            o["total_linefill_bbl"],
            o["status_transition"],
            o["containers"] or "",
            o["gap_from_prev_hours"],
            "YES" if o["is_idle_gap"] else "",
            "OUT-OF-SEQ" if o["out_of_sequence"] else "",
            o["jumped_by_orders"] or None,
            o["move_label"] or "",
            o["route_chain"] or "",
        ])
        rr = ws_p.max_row
        if o["is_idle_gap"]:
            ws_p.cell(rr, 9).fill = WARN_FILL
            ws_p.cell(rr, 10).fill = WARN_FILL
        if o["out_of_sequence"]:
            ws_p.cell(rr, 11).fill = DANGER_FILL

    # Sheet 4: BOSTCO Historical Dock Scheduler Log & Achieved Rates
    ws_dl = _sheet(
        wb,
        "BOSTCO Dock Log",
        [
            "Dock & Berth (portal heading)", "Dock Code", "Likely Line", "Type", "Vessel / Barge", "Direction",
            "Shore Tanks", "Multi-Grade?", "Parcel BBL", "Tender #", "Ready / NOR",
            "Call Dock", "Docked At", "Berth Wait (h)", "Hose On", "Start Pump",
            "Pre-Pump Hold (h)", "Finish Pump", "Active Pump (h)", "Achieved Rate (bbl/h)",
            "Hose Off / Departed", "Dock Occupancy (h)", "Inspector", "Linked HELM Move",
        ],
        [16, 13, 12, 9, 24, 11, 16, 12, 13, 10, 17, 17, 17, 13, 17, 17, 15, 17, 14, 18, 17, 16, 13, 28],
    )
    cor_names = {c["id"]: c["short_name"] for c in bostco.CORRIDOR_CATALOG}
    for dl in dock_rollup.get("entries") or []:
        ws_dl.append([
            dl.get("section_dock") or "",
            dl.get("dock_code") or "",
            cor_names.get(dl.get("corridor_id"), dl.get("corridor_id") or ""),
            dl.get("movement_type") or "",
            dl.get("vessel_name") or "",
            dl.get("direction") or "",
            ", ".join(dl.get("tank_ids") or []) or dl.get("tanks_raw") or "",
            "Yes" if dl.get("multi_grade") else "",
            dl.get("bbls"),
            dl.get("tender_nbr") or "",
            (dl.get("ready_at") or dl.get("nor_at") or "").replace("T", " "),
            (dl.get("call_dock_at") or "").replace("T", " "),
            (dl.get("docked_at") or "").replace("T", " "),
            dl.get("berth_wait_hrs"),
            (dl.get("hose_on_at") or "").replace("T", " "),
            (dl.get("start_at") or "").replace("T", " "),
            dl.get("pre_pump_hrs"),
            (dl.get("finish_at") or "").replace("T", " ") if not dl.get("finish_missing") else "— (Hose Off)",
            dl.get("active_pump_hrs"),
            dl.get("achieved_rate_bbl_hr"),
            (dl.get("hose_off_at") or "").replace("T", " "),
            dl.get("dock_occupancy_hrs"),
            dl.get("inspector") or dl.get("inspector_raw") or "",
            dl.get("move_label") or dl.get("move_code") or "",
        ])
        rr = ws_dl.max_row
        ws_dl.cell(rr, 9).number_format = "#,##0"
        for col_h in (14, 17, 19, 22):
            ws_dl.cell(rr, col_h).number_format = "0.00"
        ws_dl.cell(rr, 20).number_format = "#,##0.0"
        if (dl.get("berth_wait_hrs") or 0) >= 24:
            ws_dl.cell(rr, 14).fill = WARN_FILL
        if (dl.get("pre_pump_hrs") or 0) >= 12:
            ws_dl.cell(rr, 17).fill = WARN_FILL
    if ws_dl.max_row >= 2:
        ws_dl.auto_filter.ref = f"A1:X{ws_dl.max_row}"

    # Sheet 5: BOSTCO Prepaid 1x Shell Throughput & Lease Terms
    ws_tp = _sheet(
        wb,
        f"BOSTCO Throughput ({throughput['month']})",
        [
            "Tank", "Grade", "Active Lease?", "Nominal Shell (BBL)", "Net Working Fill (BBL)",
            "Inbound Receipts (BBL)", "Inbound Transfers (BBL)", "Total Inbound (BBL)",
            "1x Turn Utilization %", "Remaining Free Headroom (BBL)", "Excess Throughput (BBL)",
            "Excess Fee @ $0.24/bbl", "Monthly Base MWC ($)", "Lease End", "Renewal Notice Deadline",
        ],
        [10, 9, 12, 16, 17, 17, 17, 16, 16, 18, 17, 18, 18, 16, 22],
    )
    for t in throughput["tanks"]:
        ws_tp.append([
            t["tank_id"],
            t["grade"],
            "Yes" if t["is_active_lease"] else "Exited",
            t["nominal_shell_bbl"],
            t["net_safe_fill"],
            t["receipt_bbl"],
            t["transfer_in_bbl"],
            t["total_inbound_bbl"],
            t["utilization_pct"] / 100.0,
            t["headroom_bbl"],
            t["excess_bbl"],
            t["excess_fee_usd"],
            t["mwc_usd"],
            t["lease_end"],
            t["notice_deadline"],
        ])
        rr = ws_tp.max_row
        for ci in (4, 5, 6, 7, 8, 10, 11):
            ws_tp.cell(rr, ci).number_format = "#,##0"
        ws_tp.cell(rr, 9).number_format = "0.0%"
        ws_tp.cell(rr, 12).number_format = "$#,##0.00"
        ws_tp.cell(rr, 13).number_format = "$#,##0.00"
        if t["excess_bbl"] > 0:
            ws_tp.cell(rr, 11).fill = DANGER_FILL
            ws_tp.cell(rr, 12).fill = DANGER_FILL
        elif t["utilization_pct"] >= 85.0:
            ws_tp.cell(rr, 9).fill = WARN_FILL

    # Sheet 5: BOSTCO Background Congestion Velocity
    if thermometer.get("windows"):
        ws_v = _sheet(
            wb,
            "BOSTCO Order Velocity",
            ["Window Start", "Window End", "Span (Days)", "BOSTCO Total Order Delta", "BOSTCO Orders / Day", "Gunvor Orders", "Gunvor Share %", "Congestion Regime"],
            [14, 14, 12, 20, 18, 14, 14, 16],
        )
        for w in thermometer["windows"]:
            ws_v.append([
                w["start"], w["end"], w["days"], w["order_delta"], w["orders_per_day"],
                w["gunvor_orders"], w["gunvor_share_pct"] / 100.0, w["regime"].upper(),
            ])
            ws_v.cell(ws_v.max_row, 7).number_format = "0.0%"

    out = BytesIO()
    wb.save(out)
    return out.getvalue()



