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
from .blend_math import SEDIMENT_LABELS
from .constants import GAL_PER_BBL, LB_PER_MT, STAGE_LABELS, WATER_LB_PER_GAL, has_location
from .platts_specs import _sediment_reading, component_sediment_specs
from .quality_evidence import predicted as predicted_source

_SOURCE_FIELDS = {
    "source_lot": "Source lot", "feedstock_origin": "Feedstock origin", "feedstock_family": "Stated feedstock family",
    "source_ref": "Source reference", "source_evidence": "Source evidence", "source_forecast_id": "Source forecast ID",
    "solvency_role": "Solvency role",
}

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
            lk_parts = []
            if me and me.get("lsfo_linkage"):
                lk_parts.append(f"LS: {me['lsfo_linkage']}")
            if me and me.get("hsfo_linkage"):
                lk_parts.append(f"HS: {me['hsfo_linkage']}")
            lk_text = " / ".join(lk_parts)
            row = [domain.parse_date(day), stage_lbl, "", "MONTH END", desc, "", "", "", "", "BOSTCO", lk_text, ""]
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
    _append_sediment_inputs(wb, unit_records)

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
    info["A1"] = "Scylla (Fuel Oil Operations Tracker) — read-only snapshot"
    info["A1"].font = Font(bold=True, size=14)
    info["A3"] = "Generated"
    info["B3"] = config.now_local().strftime("%Y-%m-%d %H:%M")
    info["A4"] = "Source"
    info["B4"] = "Edit data in Scylla; changes made in this file are not imported back."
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
    *((key, f"{label} (wt%)", 23, "0.0000", "other") for key, label in SEDIMENT_LABELS.items()),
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
    if key in SEDIMENT_LABELS:
        rows = [s for s in rec.get("specs") or [] if s.get("key") == key]
        if len(rows) > 1:
            return "Multiple readings — see Sediment Inputs"
        if rows:
            reading = rows[0]
            value = _reported_sediment(reading)
            unit = str(reading.get("unit") or "").lower().replace(" ", "")
            if unit not in ("", "wt%", "%wt", "%", "%m/m", "%(m/m)", "mass%", "%mass"):
                value = f"{value} {reading['unit']}"
            if reading.get("_override") or reading.get("evidence") in ("assumption", "assumed"):
                return f"{value} (assumed, unverified)"
            if reading.get("evidence") == "baseline" or _derived_source(rec):
                return f"{value} (baseline, unverified)"
            if reading.get("evidence") in ("inherited", "predicted"):
                return f"{value} ({reading['evidence']}, unverified)"
            return value
        value = _sediment_cell_value(rec["spec_map"].get(key))
        return f"{value} (baseline, unverified)" if value is not None and _derived_source(rec) else value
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
        "ash", "asphaltenes", *SEDIMENT_LABELS, "water", "_flash_f", "_flash_c", "_pour_f", "_pour_c", "h2s", "ccai",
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
        f"Total volume: {vol_str}  |  Exported {datetime.now():%Y-%m-%d %H:%M} from Scylla"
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
        if key in SEDIMENT_LABELS and any(
            _unit_spec_cell(rec, key) is not None and not isinstance(_unit_spec_cell(rec, key), (int, float))
            for rec in records
        ):
            # Preserve the individual readings; don't roll bounds or baselines into point statistics.
            return None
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

    _append_sediment_inputs(wb, records)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _viscosity_label(cfg):
    return {"linear": "Linear average, volume-weighted", "mass": "ASTM D7152-style (+0.7), mass-weighted"}.get(
        (cfg or {}).get("visc_basis"), "Refutas VBI (+0.8), volume-weighted")


def _sediment_cell_value(raw):
    """Keep inequalities, qualifiers and pending texts verbatim; point values remain numeric."""
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
        if 0 <= value <= 100:
            return value
    except (ValueError, TypeError):
        pass
    return str(raw)


def _derived_source(rec):
    return bool(rec.get("source_blend_id") or rec.get("predicted") or rec.get("source_kind") in ("BLEND", "COUNTERPARTY_AVG")
                or rec.get("source_evidence") in ("predicted", "historical_average") or predicted_source(rec))


def _reported_sediment(reading):
    raw = str(reading.get("value") if reading.get("value") is not None else "").strip()
    q = reading.get("qualifier")
    if q in ("<", ">", "≤", "≥", "<=", ">=") and isinstance(_sediment_cell_value(raw), (int, float)):
        raw = f"{q}{raw}"
    if reading.get("status") in ("pending", "nondetect") and not coa.is_censored(raw):
        if not raw:
            return reading["status"]
        if isinstance(_sediment_cell_value(raw), (int, float)):
            return f"{reading['status']} ({raw})"
    return _sediment_cell_value(raw)


def _append_sediment_inputs(wb, records):
    """One row per original reading: no last-record-wins across samples or certificate revisions."""
    ws = None
    for rec in records:
        for s in rec.get("specs") or []:
            if not isinstance(s, dict) or s.get("key") not in SEDIMENT_LABELS:
                continue
            if ws is None:
                ws = _sheet(wb, "Sediment Inputs", [
                    "Stream / Parcel", "Source", "Assay", "Reported name", "Reading", "Unit", "Evidence",
                    "Represented mass of this input (%)", "Method", "Procedure", "Sample ID", "COA revision",
                    "Replicate", "Lab", "Sample date", "COA file", "COA ID", "Source document ID",
                ], [30, 20, 32, 32, 18, 12, 32, 23, 24, 21, 24, 18, 16, 20, 16, 40, 14, 20])
            prepared, = component_sediment_specs([s], synthetic=_derived_source(rec))
            parsed = _sediment_reading(s["key"], prepared)
            coverage = parsed["coverage_mass_pct"] if parsed else 0
            if prepared.get("evidence") == "assumption":
                ev = "Assumed input · not measured"
            elif not parsed:
                ev = "No usable assay result"
            elif sum(row.get("key") == s["key"] for row in rec["specs"] if isinstance(row, dict)) > 1:
                ev, coverage = "Multiple readings · no representative result", 0
            elif parsed["evidence"] == "baseline":
                ev = "Planning baseline · not measured on blend"
            else:
                ev = "Reported bound" if parsed["op"] else s.get("evidence") or "COA-reported input"
            ws.append([rec.get("label") or rec.get("name"), rec.get("move_code") or rec.get("source_kind"),
                       SEDIMENT_LABELS[s["key"]], s.get("reported_label") or s.get("label"),
                       _reported_sediment(s), s.get("unit"), ev, coverage,
                       s.get("method"), s.get("procedure"), s.get("sample_id"), s.get("coa_revision"),
                       s.get("replicate_id"), rec.get("lab"), rec.get("sample_date"), rec.get("filename"),
                       rec.get("coa_id"), s.get("source_document_id") or rec.get("document_id")])
    if ws:
        ws.auto_filter.ref = ws.dimensions


def _sediment_readout(result, key):
    if result.get("sediment_evidence") is not None:
        # Current results are authoritative, including the absence of an assay.
        ev = result["sediment_evidence"].get(key, {})
        raw, pct = ev.get("value"), ev.get("coverage_mass_pct", 0)
    else:
        specs = result.get("current_prediction_specs", result.get("predicted_specs"))
        spec = next((s for s in specs or [] if s.get("key") == key), {})
        row = next((r for r in (result.get("evaluation") or {}).get("rows") or [] if r.get("key") == key), {})
        raw = spec.get("value") if spec.get("evidence") == "baseline" else None
        pct = spec.get("coverage_mass_pct") if spec.get("evidence") == "baseline" else row.get("coverage_mass_pct")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 <= pct <= 100:
        pct = None
    return _sediment_cell_value(raw), pct


_SENSITIVITY_CORE = {
    "visc50": "Viscosity @ 50°C (cSt)", "sulfur": "Sulfur (wt%)", "api": "API gravity (°API)",
    "flash_f": "Flash point (°F)", "pour_f": "Pour point (°F)", "alsi": "Al + Si (mg/kg)",
    "water": "Water (vol%)", "cost_per_bbl": "Blend cost ($/bbl)",
}
_SENSITIVITY_OPTIONAL = {
    "margin_per_bbl": "Margin ($/bbl)", "net_sell_per_bbl": "Net sale price ($/bbl)",
    "slider_adj_per_bbl": "Price adjustment ($/bbl)", "density": "Density @ 15°C (kg/m³)",
    "ccai": "CCAI (index)", "bsw": "BS&W (vol%)", "ash": "Ash (wt%)", "carbon": "Carbon residue (wt%)",
    "visc40": "Viscosity @ 40°C (cSt)", "visc100": "Viscosity @ 100°C (cSt)",
}


def _append_blend_sensitivity(wb, draft, result, comps):
    """Write the evaluated scenarios, never an interpolation or another call to the model."""
    s = result["sensitivity"]
    points = s.get("points") or []
    current = s.get("current") or {}
    current_pct = current.get("pct", s.get("current_pct"))
    preview = s.get("preview_pct", (draft.get("sensitivity") or {}).get("preview_pct"))
    comps = comps or draft.get("components") or []
    n_streams = max([len(comps), *(len(p["volumes_bbl"]) for p in points)])
    names = [(comps[i].get("label") if i < len(comps) else None) or f"Stream {i + 1}" for i in range(n_streams)]
    metrics = dict(_SENSITIVITY_CORE)
    for k, label in _SENSITIVITY_OPTIONAL.items():
        if any(p["values"].get(k) is not None or any(p["by_key"].get(k, {}).get(side) is not None
               for side in ("lo", "hi")) for p in points):
            metrics[k] = label
    for k, meta in (s.get("metric_meta") or {}).items():
        if k not in metrics and k not in _SENSITIVITY_OPTIONAL and k not in SEDIMENT_LABELS:
            # Additional native assay keys are present only for active contract
            # targets. Keep the column even when its values are all unknown.
            metrics[k] = f"{meta['label']} ({meta['unit']})" if meta["unit"] else meta["label"]
    headers = [
        "Scenario", "Stream A share of variable pool (%)",
        *(f"Stream {i + 1}: {name} (gross bbl)" for i, name in enumerate(names)),
        "Modeled net blend (bbl)", *metrics.values(), "Price coverage (%)", "Model status", "Quantity blockers",
        "Missing / unverified metrics", "Sediment verification",
    ]
    ws = _sheet(wb, "Blend Sensitivity", headers,
                [32, 27, *[23 for _ in names], 22, *[21 for _ in metrics], 20, 17, 54, 65, 50])
    ws.row_dimensions[1].height = 42

    def append(row):
        ws.append(row)
        # Quantity blockers, stream names and assumptions are literal text, not Excel formulas.
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    for p in points:
        pct, vals, quality = p["pct"], p["values"], p["by_key"]
        markers = [label for value, label in ((current_pct, "Current"), (preview, "Preview")) if value == pct]
        notes = []
        for key, label in metrics.items():
            row = quality.get(key, {})
            if vals.get(key) is None or row.get("status") == "unverified":
                note = "not modeled" if vals.get(key) is None else "unverified"
                cov = row.get("coverage_pct")
                if cov is not None:
                    pct_text = ">99.99" if 99.99 < cov < 100 else "<0.01" if 0 < cov < .01 else f"{cov:.2f}"
                    note += f", {pct_text}% coverage"
                notes.append(f"{label}: {note}")
        notes.extend(f"{key}: unverified contract target" for key in p.get("other_unverified_targets", []))
        sediment = [("unspecified sediment" if key == "sediment" else key.upper()) for key in SEDIMENT_LABELS if key in quality]
        volumes = p["volumes_bbl"]
        append([" + ".join(markers) or "Modeled", pct, *(volumes + [None] * (n_streams - len(volumes))), p.get("net_bbl"),
                *(vals.get(k) for k in metrics), quality.get("cost_per_bbl", {}).get("coverage_pct"),
                p.get("status"), "; ".join(p["issues"]) or None, "; ".join(notes) or None,
                f"Unverified ({', '.join(sediment)}); representative blend lab test required." if sediment else None])
        if markers:
            ws.cell(ws.max_row, 1).font = Font(bold=True, color="1E40AF")
        if p["issues"]:
            ws.cell(ws.max_row, len(headers) - 2).fill = WARN_FILL
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{ws.max_row}"

    def name(i):
        return f"#{i + 1}: {names[i]}" if type(i) is int and 0 <= i < len(names) else None

    a, b = s.get("comp_a_idx"), s.get("comp_b_idx")
    current_vols = current.get("volumes_bbl") or [c.get("volume_bbl") or 0 for c in comps]
    balancing = ([b] if name(b) else []) if s.get("mode") == "pair" else [
        i for i in s.get("adjustable_indices", []) if i != a and name(i) and i < len(current_vols) and (current_vols[i] or 0) > 0]
    held = [i for i in range(len(names)) if i != a and i not in balancing]
    ws.append([])
    append(["Sensitivity settings", "Value"])
    for c in ws[ws.max_row][:2]:
        c.font, c.fill = Font(bold=True), HEADER_FILL
    for key, value in [
        ("Mode", s.get("mode")), ("Stream A", name(a)),
        ("Balancing streams", "; ".join(name(i) for i in balancing) or None),
        ("Held streams", "; ".join(name(i) for i in held) or None),
        ("Quantity basis", "Stream A's share of the variable pool of gross input barrels (0–100), before shrinkage."),
        ("Balance rule", "Only A and B exchange barrels." if s.get("mode") == "pair" else
         "Other active adjustable streams retain their current gross-barrel proportions; inactive streams stay at zero."),
        ("Variable pool (gross bbl)", s.get("pool_bbl")), ("Whole recipe (gross bbl)", s.get("total_bbl")),
        ("Current modeled blend (net bbl)", result.get("total_bbl")),
        ("Current share (%)", current_pct), ("Requested preview (%)", preview),
        ("Unavailable reason", s.get("reason")), ("Operating mode", draft.get("blend_mode") or "in_tank"),
        ("Target date", draft.get("target_date")), ("Draft target (bbl)", draft.get("target_total_bbl")),
        ("Quality profile", (result.get("profile") or {}).get("code")),
        ("Viscosity model", _viscosity_label(result.get("model_config"))),
        ("Whole railcars", draft.get("whole_railcars", True)),
        ("Sell price ($/bbl)", draft.get("sell_price_per_bbl")),
        ("Model settings", result.get("model_config")), ("Contract limits", draft.get("custom_limits")),
        ("Quality sliders", draft.get("sliders")), ("Pricing sliders", draft.get("econ_sliders")),
    ]:
        append([key, json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, dict) else value])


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
            *_SOURCE_FIELDS.values(), "Viscosity input evidence / source temperature",
        ]
        hdr_row = r_cur
        for ci, text in enumerate(comp_headers, start=1):
            cell = ws.cell(hdr_row, ci, text)
            cell.font = Font(bold=True, color="0F172A")
            cell.fill = sec_fill
            cell.border = med_hdr
            cell.alignment = Alignment(vertical="center", wrap_text=True, horizontal="right" if ci >= 4 else "left")
        ws.row_dimensions[hdr_row].height = 24

        raw_comps = draft.get("components") or []
        comps = []
        for i, c in enumerate(eval_res.get("components") or []):
            # predict_blend enriches streams in input order and infers feedstock_family.
            # Refer to the request, never the inferred family, for stated provenance.
            idx = c.get("index", i)
            raw = raw_comps[idx] if 0 <= idx < len(raw_comps) else {}
            comps.append({**c, **{k: raw.get(k) for k in _SOURCE_FIELDS}, "specs": c.get("specs", raw.get("specs"))})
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
                vsrc = c.get("viscosity_source") or {}
                vsource_text = " · ".join(filter(None, (vsrc.get("evidence"), vsrc.get("note")
                    or ", ".join(f"{v:g} cSt @ {t}°C" for t, v in zip(
                        vsrc.get("source_temps_c", []), vsrc.get("source_values_cst", []))))))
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
                    *(c.get(k) for k in _SOURCE_FIELDS), vsource_text or "Not documented",
                ]
                for ci, val in enumerate(vals, start=1):
                    ws.cell(r_cur, ci, val).border = thin_line
                    if ci > 18 and isinstance(val, str):
                        ws.cell(r_cur, ci).data_type = "s"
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
            if (any(c.get("cost_per_bbl") is not None for c in comps) and
                    (not isinstance(eval_res.get("sensitivity"), dict) or econ.get("all_costed"))):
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
        q_headers = ["Property", "Blended Value", "Unit", "Target Min", "Target Max", "Margin / Verification",
                     "Basis / Correlation", "Measured input mass (%)", "Input mass without matching assay (%)"]
        for ci, text in enumerate(q_headers, start=1):
            c_cell = ws.cell(r_cur, ci, text)
            c_cell.font = Font(bold=True, color="0F172A")
            c_cell.fill = sec_fill
            c_cell.border = med_hdr
            c_cell.alignment = Alignment(horizontal="right" if ci in (2, 4, 5, 6) else "left", vertical="center")

        cfg = eval_res.get("model_config") or draft.get("model_config") or {}
        cl = dict(draft.get("custom_limits") or {})
        envelope = (eval_res.get("profile") or {}).get("envelope") or {}
        for rule in (eval_res.get("evaluation") or {}).get("rows") or []:
            if rule.get("key") in SEDIMENT_LABELS:
                cl.setdefault(rule["key"], {"min": rule.get("lo"), "max": rule.get("hi")})
        for key in SEDIMENT_LABELS:
            bounds = {side: envelope[f"{key}_{side}"] for side in ("min", "max") if envelope.get(f"{key}_{side}") is not None}
            if bounds:
                cl.setdefault(key, bounds)
        visc_basis_lbl = _viscosity_label(cfg)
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
            *((k, label, _sediment_readout(eval_res, k)[0], "wt%", "0.0000", 4,
               "Planning baseline on represented input mass only") for k, label in SEDIMENT_LABELS.items()),
            ("carbon", "Carbon Residue (MCR)", hl.get("carbon"), "wt%", "0.00", 2, "Mass-wt"),
            ("ash", "Ash", hl.get("ash"), "wt%", "0.000", 3, trace_lbl),
            ("vanadium", "Vanadium", hl.get("vanadium"), "mg/kg", "0.0", 1, trace_lbl),
            ("sodium", "Sodium", hl.get("sodium"), "mg/kg", "0.0", 1, trace_lbl),
            ("fame", "FAME Content", hl.get("fame"), "wt%", "0.00", 2, "Mass-wt (bio)"),
            ("organic_chlorides", "Organic Chlorides (EN 14077)", hl.get("organic_chlorides"), "mg/kg", "0.0", 1, trace_lbl),
            ("ccai", "CCAI", hl.get("ccai"), "", "0", 0, "ISO 8217"),
            ("vgc", "Viscosity-Gravity Constant (VGC)", hl.get("vgc"), "", "0.000", 3, "ISO 8217 Annex K"),
            ("net_energy", "Net Specific Energy", hl.get("net_energy"), "MJ/kg", "0.00", 2, "ISO 8217 Annex J / D240"),
        ]
        for key, lbl, val, unit, nfmt, dp, basis_txt in q_rows:
            lim = cl.get(key) or {}
            observed_input = key in SEDIMENT_LABELS and any(c.get("volume_bbl", 0) > 0
                        and any(s.get("key") == key for s in c.get("specs") or []) for c in comps)
            if val is None and not lim and not observed_input and key not in ("sulfur", "visc50", "api", "density", "flash", "pour", "alsi"):
                continue
            r_cur += 1
            t_min = lim.get("min")
            t_max = lim.get("max")
            if key in ("flash", "pour") and lim.get("scale") == "C":
                t_min = round(float(t_min) * 9.0 / 5.0 + 32.0, 1) if t_min is not None else None
                t_max = round(float(t_max) * 9.0 / 5.0 + 32.0, 1) if t_max is not None else None
            margin_txt = None
            is_over = False
            if key in SEDIMENT_LABELS:
                margin_txt = "Unverified · blend lab needed"
                _, pct = _sediment_readout(eval_res, key)
                ws.cell(r_cur, 8, pct if pct is not None else "Unavailable")
                ws.cell(r_cur, 9, (100 - pct) if pct is not None else "Unavailable")
                if val is None:
                    basis_txt = "No matching input baseline"
            elif val is not None and (t_min is not None or t_max is not None):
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
            if key in SEDIMENT_LABELS:
                c_m.fill = WARN_FILL
            elif margin_txt:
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
            ("Unreported Trace Specs (excludes sediment)", "Dilute missing as 0 (clean cutter)" if cfg.get("missing_spec_mode") == "zero_trace" else "Average reported streams only"),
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

        compat = eval_res.get("compatibility")
        if isinstance(compat, dict) and compat:
            r_cur += 1
            ws.cell(r_cur, 1, "4. COMPATIBILITY & SEDIMENT STABILITY SCREEN (SCREENING ONLY — NOT A TSP VERIFICATION)").font = Font(bold=True, size=11, color="0F172A")
            r_cur += 1
            roles = compat.get("roles") or {}
            sbn_in = compat.get("sbn_in") or {}
            sara = compat.get("sara") or {}
            pval = compat.get("p_value") or {}
            spot = compat.get("spot_test") or {}
            compat_rows = [
                ("Screen Status", f"{compat.get('label') or 'Unscreened'} — {compat.get('summary') or ''}"),
                ("Desk Solvency Mix (vol%)",
                 f"Stabilizer {roles.get('stabilizer_vol_pct', 0):g}% · Asphaltenic {roles.get('asphaltenic_vol_pct', 0):g}% · "
                 f"Neutral {roles.get('neutral_vol_pct', 0):g}% · Paraffinic {roles.get('paraffinic_vol_pct', 0):g}% · "
                 f"Unspecified {roles.get('unspecified_vol_pct', 0):g}%"),
            ]
            if sbn_in:
                compat_rows.append((
                    "ASTM D7157 SBN / IN",
                    f"SBN mix {sbn_in.get('sbn_mix') if sbn_in.get('sbn_mix') is not None else '—'} ({sbn_in.get('sbn_coverage_vol_pct', 0):g}% vol) vs "
                    f"Max IN {sbn_in.get('max_in') if sbn_in.get('max_in') is not None else '—'} ({sbn_in.get('in_coverage_vol_pct', 0):g}% vol)"
                    + (f" · Ratio {sbn_in['ratio']:.2f} (margin {sbn_in['margin']:+g})" if sbn_in.get("ratio") is not None else ""),
                ))
            if sara:
                compat_rows.append((
                    "SARA / Colloidal Instability Index (CII)",
                    (f"CII {sara['cii']:.2f} ({sara.get('status')}, {sara.get('coverage_mass_pct', 0):g}% mass, {sara.get('asphaltene_basis') or 'asph'})"
                     if sara.get("cii") is not None else "Incomplete SARA fractions")
                    + f" · Sat {sara.get('saturates_wt') if sara.get('saturates_wt') is not None else '—'} / "
                      f"Arom {sara.get('aromatics_wt') if sara.get('aromatics_wt') is not None else '—'} / "
                      f"Res {sara.get('resins_wt') if sara.get('resins_wt') is not None else '—'} / "
                      f"Asph {sara.get('asphaltenes_wt') if sara.get('asphaltenes_wt') is not None else '—'} wt%",
                ))
            if pval:
                compat_rows.append((
                    "Min Component P-value",
                    f"{pval.get('min_value'):g} ({pval.get('min_stream')}) · not linearly averaged",
                ))
            if spot:
                compat_rows.append((
                    "Worst Input Spot Test (D4740)",
                    f"#{spot.get('max_rating'):g} ({spot.get('worst_stream')})",
                ))
            compat_rows.append(("Disclaimer", compat.get("disclaimer") or "Screening indicator only; verify contractual TSP via lab COA."))
            for k_lbl, v_lbl in compat_rows:
                ws.cell(r_cur, 1, k_lbl).font = Font(bold=True, color="475569")
                ws.cell(r_cur, 3, v_lbl)
                fill_use = DANGER_FILL if (k_lbl == "Screen Status" and compat.get("level") == "high") else (
                    WARN_FILL if (k_lbl == "Screen Status" and compat.get("level") == "watch") else sub_fill
                )
                for ci in (1, 2, 3):
                    ws.cell(r_cur, ci).fill = fill_use
                r_cur += 1

        col_widths = [33, 18, 26, 15, 13, 32, 52, 23, 36, 12, 14, 11, 10, 16, 13, 11, 11, 13, 21, 24, 28, 20, 26, 24, 22, 65]
        for ci, w in enumerate(col_widths, start=1):
            ws.column_dimensions[get_column_letter(ci)].width = w

        # Current full-recipe report takes precedence, including a reason-only response.
        sw = eval_res.get("sweep")
        if isinstance(eval_res.get("sensitivity"), dict):
            _append_blend_sensitivity(wb, draft, eval_res, comps)
        elif sw and sw.get("points"):
            ws_sw = _sheet(
                wb,
                "Mixing Curve",
                [
                    "Stream A %", "Stream A (bbl)", "Stream B (bbl)",
                    f"Visc @ 50°C (cSt) · {visc_basis_lbl}", "Visc @ 50°C (cSt) · Linear volume average (unadjusted)", "Sulfur (wt%)",
                    "API (°API)", "Flash (°F)", "Pour (°F)", "Cost ($/bbl)",
                ],
                [13, 15, 15, 52, 52, 14, 12, 12, 12, 13],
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

        _append_sediment_inputs(wb, comps)

    # Saved Blends Tab (when exporting from Hub / Library or when saved blends exist)
    if saved_blends is not None and (hub_only or len(saved_blends) > 0):
        ws_b = _sheet(
            wb,
            "Saved Blends",
            [
                "Blend Code", "Name", "Status", "Mode", "Blend Date", "Location", "Grade",
                "Receiving Tank", "Total (bbl)", "Total (mt)", "API (°API)", "Visc @ 50°C (cSt)",
                "Sulfur (wt%)", "Flash (°F)", "Pour (°F)", "Al+Si (mg/kg)", "Cost ($/bbl)", "Recipe Summary",
                "Viscosity method / basis", "Sediment planning baselines (unverified)",
            ],
            [14, 28, 12, 13, 12, 11, 9, 14, 13, 11, 11, 16, 13, 11, 11, 13, 12, 44, 44, 84],
        )
        for b in saved_blends:
            b_hl = b.get("headline") or {}
            b_ec = b.get("economics") or {}
            targets = set(b.get("custom_limits") or {}) | {r["key"] for r in (b.get("evaluation") or {}).get("rows") or []}
            sed_notes = []
            for key, label in SEDIMENT_LABELS.items():
                value, pct = _sediment_readout(b, key)
                if value is not None or key in targets:
                    coverage = (f"{pct:g}% measured input mass · {100 - pct:g}% without matching assay"
                                if pct is not None else "measured coverage unavailable")
                    sed_notes.append(f"{label}: {str(value) + ' wt%' if value is not None else 'no baseline'} · {coverage}")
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
                _viscosity_label(b.get("model_config")),
                "; ".join(sed_notes),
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
    """Unlocked commercial delay & berth-sequence evidence workbook (.xlsx) across Scylla terminals & BOSTCO."""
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
        if not has_ts and ex.get("logged_delay_hours", 0) <= 0 and not has_location(m, "BOSTCO"):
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
            "Jumped By (Orders)", "Linked Scylla Move", "Piping Route Chain",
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
            "Hose Off / Departed", "Dock Occupancy (h)", "Inspector", "Linked Scylla Move",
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


# --------------------------------------------------------------------------- Tank Projection Snapshot (Volume + Latest COA Specs)

_SNAPSHOT_CORE_SPEC_KEYS = {
    "api", "sg", "density", "visc50", "visc100", "sulfur", "carbon",
    "_metals_total", "vanadium", "nickel", "sodium", "iron", "_alsi_eff",
    "water", "_flash_f", "_flash_c", "_pour_f", "_pour_c", "h2s", "ccai",
}
_SNAPSHOT_TEMP_KEYS = {
    "flash": ("_flash_f", "Flash (°F)", "_flash_c", "Flash (°C)"),
    "pour": ("_pour_f", "Pour (°F)", "_pour_c", "Pour (°C)"),
    "cloud": ("_cloud_f", "Cloud (°F)", "_cloud_c", "Cloud (°C)"),
    "aniline": ("_aniline_f", "Aniline (°F)", "_aniline_c", "Aniline (°C)"),
}
_SNAPSHOT_TEMP_LOOKUP = {
    col_k: (base_k, col_k.endswith("_f"))
    for base_k, (kf, _, kc, _) in _SNAPSHOT_TEMP_KEYS.items()
    for col_k in (kf, kc)
}


def _safe_text(cell) -> None:
    """Prevent Excel from interpreting user/lab text (e.g. '=...', '+...', '<0.5') as a formula."""
    if isinstance(cell.value, str):
        cell.data_type = "s"


def _snapshot_receipts_since(
    ds: domain.Dataset,
    tank_id: str,
    sample_date: str,
    as_of_iso: str,
    include_potential: bool = True,
) -> dict:
    """Positive receipts into `tank_id` strictly after `sample_date` and on or before `as_of_iso`."""
    actual_bbl = 0.0
    scheduled_bbl = 0.0
    potential_bbl = 0.0
    moves = []
    for m in ds.movements.values():
        d_str = m["move_date"]
        if not (sample_date < d_str <= as_of_iso):
            continue
        is_pot = bool(m.get("is_potential"))
        if is_pot and not include_potential:
            continue
        bbl = 0.0
        for leg in ds.legs.get(m["id"], []):
            if leg["tank_id"] == tank_id:
                eff = domain.effective_bbl(leg)
                if eff > 0:
                    bbl += eff
                    if is_pot:
                        potential_bbl += eff
                    elif leg.get("actual_bbl") is None:
                        scheduled_bbl += eff
                    else:
                        actual_bbl += eff
        if bbl > 0:
            moves.append({
                "move_code": m["move_code"],
                "move_date": d_str,
                "bbl": round(bbl, 2),
                "is_potential": is_pot,
            })
    firm_bbl = actual_bbl + scheduled_bbl
    total_bbl = firm_bbl + (potential_bbl if include_potential else 0.0)
    return {
        "total_bbl": round(total_bbl, 2),
        "firm_bbl": round(firm_bbl, 2),
        "actual_bbl": round(actual_bbl, 2),
        "scheduled_bbl": round(scheduled_bbl, 2),
        "potential_bbl": round(potential_bbl, 2),
        "count": len(moves),
        "moves": moves,
    }


def build_tank_snapshot_data(
    conn,
    on: date | None = None,
    today: date | None = None,
    include_potential: bool = True,
) -> dict:
    """Assemble date-true tank volumes and all specs from each tank's most recent COA on or before `on`."""
    today = today or config.today_local()
    as_of = on or today
    as_of_iso = as_of.isoformat()
    ds = domain.load(conn)

    try:
        doc_names = {
            r["id"]: r["filename"]
            for r in conn.execute("SELECT id, filename FROM documents WHERE id IN (SELECT document_id FROM coas)")
        }
    except Exception:
        doc_names = {}

    proj_end = max(as_of, today)
    proj = domain.project(ds, proj_end, include_potential=include_potential)
    proj_firm = proj if not include_potential else domain.project(ds, proj_end, include_potential=False)

    last_gauge_by_tank: dict[str, dict] = {}
    for g in ds.gauges:
        if g["gauge_date"] <= as_of_iso:
            last_gauge_by_tank[g["tank_id"]] = g

    last_move_by_tank: dict[str, str] = {}
    for m in ds.movements.values():
        if m.get("is_potential") and not include_potential:
            continue
        if m["move_date"] <= as_of_iso:
            for leg in ds.legs.get(m["id"], []):
                last_move_by_tank[leg["tank_id"]] = m["move_date"]

    tanks_out: list[dict] = []
    for tk in ds.tanks:
        tid = tk["id"]
        bal = float(proj.balance(as_of, tid))
        firm_bal = float(proj_firm.balance(as_of, tid))
        gross_sf = float(tk["gross_safe_fill"])
        net_sf = float(tk["net_safe_fill"])
        min_circ = float(tk["min_circ"])
        crit_heel = float(tk.get("critical_heel") if tk.get("critical_heel") is not None else domain.tank_critical_heel(tk))
        ullage = gross_sf - bal
        above_min_circ = bal - min_circ
        drainable = max(0.0, bal - crit_heel)
        pct_safe_fill = round((bal / gross_sf) * 100.0, 1) if gross_sf > 0 else None
        state_str = domain.limit_state(tk, bal)

        last_g = last_gauge_by_tank.get(tid)
        gauged_on_date = bool(last_g and last_g["gauge_date"] == as_of_iso)
        if gauged_on_date:
            vol_basis = "Physical gauge (on date)"
        else:
            prefix = "Projected" if as_of > today else "Book"
            vol_basis = f"{prefix} (from {last_g['gauge_date']} gauge)" if last_g else f"{prefix} (no prior gauge)"
            if not include_potential:
                vol_basis += " · firm only"

        hist = ds.tank_coas_by_tank.get(tid, [])
        coa_row = next((c for c in hist if (c.get("sample_date") or "") <= as_of_iso), None)
        coa_obj = None
        sg_val = None
        if coa_row is not None:
            specs = list(coa_row.get("specs_list") or [])
            api_val, sg_val, api_src = coa.api_and_sg(specs)
            mb = coa.metals_breakdown(specs)
            spec_map: dict[str, str] = {}
            for s in specs:
                if isinstance(s, dict) and s.get("key") and s["key"] not in spec_map:
                    spec_map[s["key"]] = s.get("value")
            sample_d = domain.parse_date(coa_row["sample_date"])
            age_days = (as_of - sample_d).days if sample_d else None
            rec_since = _snapshot_receipts_since(ds, tid, coa_row["sample_date"], as_of_iso, include_potential=include_potential)
            coa_obj = {
                "id": coa_row["id"],
                "document_id": coa_row["document_id"],
                "sample_date": coa_row["sample_date"],
                "age_days": age_days,
                "lab": coa_row.get("lab") or "",
                "filename": doc_names.get(coa_row["document_id"]) or "",
                "notes": coa_row.get("notes") or "",
                "specs": specs,
                "spec_map": spec_map,
                "spec_count": len(specs),
                "api": round(api_val, 2) if api_val is not None else None,
                "sg": round(sg_val, 4) if sg_val is not None else None,
                "api_source": api_src,
                "alsi_effective": mb["alsi_effective"],
                "metals_total": mb["metals_total"],
                "received_since": rec_since,
            }

        est_mass_mt = None
        if sg_val is not None and 0.6 < sg_val < 1.3:
            bpm = LB_PER_MT / (sg_val * WATER_LB_PER_GAL * GAL_PER_BBL)
            est_mass_mt = round(bal / bpm, 2)

        tanks_out.append({
            "id": tid,
            "grade": tk["grade"],
            "volume_bbl": round(bal, 2),
            "firm_bbl": round(firm_bal, 2),
            "est_mass_mt": est_mass_mt,
            "pct_safe_fill": pct_safe_fill,
            "ullage_bbl": round(ullage, 2),
            "above_min_circ_bbl": round(above_min_circ, 2),
            "drainable_bbl": round(drainable, 2),
            "gross_safe_fill": round(gross_sf, 2),
            "net_safe_fill": round(net_sf, 2),
            "min_circ": round(min_circ, 2),
            "critical_heel": round(crit_heel, 2),
            "limit_state": state_str,
            "gauged_on_date": gauged_on_date,
            "last_gauge_date": last_g["gauge_date"] if last_g else None,
            "last_gauge_bbl": round(float(last_g["gauged_bbl"]), 2) if last_g else None,
            "last_movement_date": last_move_by_tank.get(tid),
            "volume_basis": vol_basis,
            "coa": coa_obj,
        })

    def _sum_grade(grade: str | None, field: str) -> float:
        return round(sum(t[field] for t in tanks_out if grade is None or t["grade"] == grade), 2)

    def _sum_mt(grade: str | None) -> float | None:
        vals = [t["est_mass_mt"] for t in tanks_out if (grade is None or t["grade"] == grade) and t["est_mass_mt"] is not None]
        return round(sum(vals), 2) if vals else None

    return {
        "as_of_date": as_of_iso,
        "today": today.isoformat(),
        "is_future": as_of > today,
        "include_potential": bool(include_potential),
        "tanks": tanks_out,
        "totals": {
            "total_tanks": len(tanks_out),
            "tanks_with_coa": sum(1 for t in tanks_out if t["coa"] is not None),
            "total_bbl": _sum_grade(None, "volume_bbl"),
            "lsfo_bbl": _sum_grade("LSFO", "volume_bbl"),
            "hsfo_bbl": _sum_grade("HSFO", "volume_bbl"),
            "total_firm_bbl": _sum_grade(None, "firm_bbl"),
            "lsfo_firm_bbl": _sum_grade("LSFO", "firm_bbl"),
            "hsfo_firm_bbl": _sum_grade("HSFO", "firm_bbl"),
            "total_mt": _sum_mt(None),
            "lsfo_mt": _sum_mt("LSFO"),
            "hsfo_mt": _sum_mt("HSFO"),
        },
    }


_QUALITY_SPEC_UNIT = {
    "api": ("API Gravity", "°API"),
    "sg": ("Specific Gravity (60/60°F)", ""),
    "visc50": ("Viscosity @ 50°C", "cSt"),
    "visc100": ("Viscosity @ 100°C", "cSt"),
    "visc40": ("Viscosity @ 40°C", "cSt"),
    "sulfur": ("Sulfur", "wt%"),
    "carbon": ("Carbon Residue (MCR)", "wt%"),
    "_metals_total": ("Metals Total", "ppm"),
    "vanadium": ("Vanadium (V)", "ppm"),
    "nickel": ("Nickel (Ni)", "ppm"),
    "sodium": ("Sodium (Na)", "ppm"),
    "iron": ("Iron (Fe)", "ppm"),
    "_alsi_eff": ("Al + Si", "ppm"),
    "aluminium": ("Aluminium (Al)", "ppm"),
    "silicon": ("Silicon (Si)", "ppm"),
    "calcium": ("Calcium (Ca)", "ppm"),
    "zinc": ("Zinc (Zn)", "ppm"),
    "phosphorus": ("Phosphorus (P)", "ppm"),
    "potassium": ("Potassium (K)", "ppm"),
    "copper": ("Copper (Cu)", "ppm"),
    "chlorides": ("Chlorides", "ppm"),
    "nitrogen": ("Nitrogen", "ppm"),
    "ash": ("Ash", "wt%"),
    "asphaltenes": ("Asphaltenes", "wt%"),
    **{k: (label, "wt%") for k, label in SEDIMENT_LABELS.items()},
    "water": ("Water", "vol%"),
    "bsw": ("BS&W", "vol%"),
    "_flash_f": ("Flash Point", "°F"),
    "_flash_c": ("Flash Point", "°C"),
    "_pour_f": ("Pour Point", "°F"),
    "_pour_c": ("Pour Point", "°C"),
    "_cloud_f": ("Cloud Point", "°F"),
    "_cloud_c": ("Cloud Point", "°C"),
    "_aniline_f": ("Aniline Point", "°F"),
    "_aniline_c": ("Aniline Point", "°C"),
    "density": ("Density @ 15°C", "kg/m³"),
    "h2s": ("H2S (liquid)", "ppm"),
    "h2s_vapor": ("H2S (vapor)", "ppm"),
    "tan": ("Acid Number (TAN)", "mg KOH/g"),
    "ccai": ("CCAI", ""),
}


def _tank_snapshot_spec_columns(tanks: list[dict]) -> list[tuple[str, str, int, str, str, str, str]]:
    """Determine all spec columns for the Tank Snapshot sheet: core columns + every spec reported on any tank COA.

    Each tuple is (key, col_header, width, num_fmt, group, matrix_prop, matrix_unit).
    """
    present_keys: set[str] = set()
    spec_meta: dict[str, tuple[str, str]] = {}
    for tk in tanks:
        c = tk.get("coa")
        if not c:
            continue
        for s in c.get("specs") or []:
            if not isinstance(s, dict) or not s.get("key"):
                continue
            k = s["key"]
            present_keys.add(k)
            if k not in spec_meta:
                spec_meta[k] = (s.get("label") or k, s.get("unit") or "")

    cols: list[tuple[str, str, int, str, str, str, str]] = []
    covered_raw_keys: set[str] = {"alsi", "flash", "pour"}
    for k, hdr, width, nfmt, grp in QUALITY_SPEC_COLS:
        if k in _SNAPSHOT_CORE_SPEC_KEYS or k in present_keys:
            m_prop, m_unit = _QUALITY_SPEC_UNIT.get(k, (hdr, ""))
            if k == "density" and spec_meta.get("density", ("", ""))[1]:
                m_unit = spec_meta["density"][1]
            cols.append((k, hdr, width, nfmt, grp, m_prop, m_unit))
            covered_raw_keys.add(k)

    # Add every remaining spec present on any tank's COA (canonical coa.SPECS order first, then custom x_*).
    spec_order = {k: i for i, k in enumerate(coa.SPECS)}
    remaining = sorted(
        (k for k in present_keys if k not in covered_raw_keys),
        key=lambda k: (spec_order.get(k, len(spec_order)), k),
    )
    for k in remaining:
        if k in _SNAPSHOT_TEMP_KEYS:
            kf, hf, kc, hc = _SNAPSHOT_TEMP_KEYS[k]
            pf, uf = _QUALITY_SPEC_UNIT[kf]
            pc, uc = _QUALITY_SPEC_UNIT[kc]
            cols.append((kf, hf, 13, "0.0", "other", pf, uf))
            cols.append((kc, hc, 13, "0.0", "other", pc, uc))
            continue
        if k in coa.SPECS:
            base_lbl, default_unit, _ = coa.SPECS[k]
            unit = spec_meta.get(k, (base_lbl, default_unit))[1] or default_unit
            hdr = f"{base_lbl} ({unit})" if unit else base_lbl
            cols.append((k, hdr, max(13, min(26, len(hdr) + 3)), "0.00", "other", base_lbl, unit))
        else:
            lbl, unit = spec_meta.get(k, (k, ""))
            hdr = f"{lbl} ({unit})" if unit else lbl
            cols.append((k, hdr, max(14, min(28, len(hdr) + 3)), "0.00", "custom", lbl, unit))
    return cols


def _tank_spec_cell(coa_obj: dict | None, key: str):
    """Cell value for a tank's COA spec column: numeric float when uncensored, verbatim string when qualified/text."""
    if not coa_obj:
        return None
    specs = coa_obj.get("specs") or []
    spec_map = coa_obj.get("spec_map") or {}
    if key in SEDIMENT_LABELS:
        rows = [s for s in specs if isinstance(s, dict) and s.get("key") == key]
        if len(rows) > 1:
            return "Multiple readings — see All COA Readings"
        if rows:
            reading = rows[0]
            val = _reported_sediment(reading)
            unit = str(reading.get("unit") or "").lower().replace(" ", "")
            if unit not in ("", "wt%", "%wt", "%", "%m/m", "%(m/m)", "mass%", "%mass"):
                return f"{val} {reading['unit']}"
            return val
        return None
    if key == "api":
        raw = spec_map.get("api")
        return _cell_spec_val(raw) if raw is not None else coa_obj.get("api")
    if key == "sg":
        raw = spec_map.get("sg")
        return _cell_spec_val(raw) if raw is not None else coa_obj.get("sg")
    if key == "_alsi_eff":
        raw = spec_map.get("alsi")
        return _cell_spec_val(raw) if raw is not None else coa_obj.get("alsi_effective")
    if key == "_metals_total":
        return coa_obj.get("metals_total")
    if key in _SNAPSHOT_TEMP_LOOKUP:
        base_key, want_f = _SNAPSHOT_TEMP_LOOKUP[key]
        rows = [s for s in specs if isinstance(s, dict) and s.get("key") == base_key]
        if not rows:
            return None
        if len(rows) > 1:
            return "Multiple readings — see All COA Readings"
        tp = coa.temp_pair(rows[0].get("value"), rows[0].get("unit"))
        if tp is not None:
            if tp["censored"]:
                return tp["f"] if want_f else tp["c"]
            return round(tp["f_num"] if want_f else tp["c_num"], 1)
        return _cell_spec_val(rows[0].get("value")) if want_f else None
    rows = [s for s in specs if isinstance(s, dict) and s.get("key") == key]
    if not rows:
        return None
    if len(rows) > 1:
        return "Multiple readings — see All COA Readings"
    return _cell_spec_val(rows[0].get("value"))


def _spec_num_fmt(key: str, val, default_fmt: str) -> str:
    if key == "density" and isinstance(val, (int, float)) and val < 2:
        return "0.0000"
    return default_fmt


def build_tank_snapshot_workbook(snapshot: dict) -> bytes:
    """Unlocked 3-sheet Excel Tank Projection Snapshot (.xlsx):
    1. Tank Snapshot    — one row per tank: EOD volume, capacity, COA metadata, all COA specs + grade totals.
    2. Specs Matrix     — tanks as columns, volume + every reported COA spec as rows (side-by-side view).
    3. All COA Readings — normalized table of every individual spec reading and lab metadata.
    """
    wb = Workbook()
    tanks = snapshot.get("tanks") or []
    totals = snapshot.get("totals") or {}
    as_of_iso = str(snapshot.get("as_of_date") or "")[:10]
    inc_pot = bool(snapshot.get("include_potential", True))
    spec_cols = _tank_snapshot_spec_columns(tanks)

    title_fill = PatternFill("solid", fgColor="1E293B")
    sub_fill = PatternFill("solid", fgColor="F1F5F9")
    tot_fill = PatternFill("solid", fgColor="EFF6FF")
    sec_fill = PatternFill("solid", fgColor="E2E8F0")
    header_border = Border(top=Side(style="medium", color="64748B"), bottom=Side(style="medium", color="64748B"))
    thin_line = Border(bottom=Side(style="thin", color="CBD5E1"))
    group_fills = {
        "lead": PatternFill("solid", fgColor="E2E8F0"),
        "vol": PatternFill("solid", fgColor="DCFCE7"),
        "coa": PatternFill("solid", fgColor="EDE9FE"),
        "grav": PatternFill("solid", fgColor="DBEAFE"),
        "visc": PatternFill("solid", fgColor="E0F2FE"),
        "sulf": PatternFill("solid", fgColor="FEF3C7"),
        "mcr": PatternFill("solid", fgColor="FCE7F3"),
        "metals": PatternFill("solid", fgColor="F3E8FF"),
        "other": PatternFill("solid", fgColor="F1F5F9"),
        "custom": PatternFill("solid", fgColor="F1F5F9"),
    }

    # ------------------------------------------------------------ Sheet 1: Tank Snapshot
    ws = wb.active
    ws.title = "Tank Snapshot"

    lead_cols = [
        ("Tank", 10, "lead"),
        ("Grade", 9, "lead"),
        ("Volume (bbl)", 15, "vol"),
        ("Firm Volume (bbl)", 16, "vol"),
        ("Est. Mass (mt)", 14, "vol"),
        ("% Safe Fill", 11, "vol"),
        ("Ullage (bbl)", 14, "vol"),
        ("Above Min Circ (bbl)", 18, "vol"),
        ("Drainable (bbl)", 15, "vol"),
        ("Gross Safe Fill (bbl)", 18, "vol"),
        ("Net Safe Fill (bbl)", 16, "vol"),
        ("Min Circ (bbl)", 14, "vol"),
        ("Critical Heel (bbl)", 16, "vol"),
        ("Limit Status", 15, "vol"),
        ("Volume Basis", 30, "vol"),
        ("Last Gauge Date", 14, "vol"),
        ("Last Gauge (bbl)", 15, "vol"),
        ("COA Sample Date", 14, "coa"),
        ("COA Age (days)", 13, "coa"),
        ("Lab", 14, "coa"),
        ("Receipts Since COA (bbl)", 20, "coa"),
        ("COA File", 30, "coa"),
    ]
    headers = [h for h, _, _ in lead_cols] + [h for _, h, _, _, _, _, _ in spec_cols]
    widths = [w for _, w, _ in lead_cols] + [w for _, _, w, _, _, _, _ in spec_cols]
    for ci, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(ci)].width = w

    basis_note = "End-of-Day incl. potential" if inc_pot else "End-of-Day firm only (potential excluded)"
    ws["A1"] = f"TANK PROJECTION SNAPSHOT — As of {as_of_iso}{'' if inc_pot else ' (Firm Only)'}"
    ws["A1"].font = Font(bold=True, size=13, color="FFFFFF")
    ws.row_dimensions[1].height = 24
    for ci in range(1, min(len(headers) + 1, 22)):
        ws.cell(1, ci).fill = title_fill
    ws["A2"] = (
        f"Tanks: {totals.get('total_tanks', len(tanks))} ({totals.get('tanks_with_coa', 0)} with COA on or before {as_of_iso})  |  "
        f"Total: {totals.get('total_bbl', 0):,.2f} bbl (LSFO: {totals.get('lsfo_bbl', 0):,.2f} · HSFO: {totals.get('hsfo_bbl', 0):,.2f})  |  "
        f"Basis: {basis_note}  |  Exported {config.now_local():%Y-%m-%d %H:%M} from Scylla"
    )
    ws["A2"].font = Font(italic=True, size=10, color="334155")
    for ci in range(1, min(len(headers) + 1, 22)):
        ws.cell(2, ci).fill = sub_fill

    header_row = 4
    for ci, text in enumerate(headers, start=1):
        cell = ws.cell(header_row, ci, text)
        cell.font = Font(bold=True, color="0F172A")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = header_border
        grp = lead_cols[ci - 1][2] if ci <= len(lead_cols) else spec_cols[ci - len(lead_cols) - 1][4]
        cell.fill = group_fills.get(grp, group_fills["other"])
    ws.row_dimensions[header_row].height = 28
    ws.freeze_panes = "C5"

    limit_labels = {"danger": "Over safe fill", "warning": "Under min circ", None: "Within limits"}
    first_data_row = header_row + 1
    for tk in tanks:
        c = tk.get("coa")
        rec_since_bbl = (c.get("received_since") or {}).get("total_bbl") if c else None
        pct_frac = (tk["volume_bbl"] / tk["gross_safe_fill"]) if tk.get("gross_safe_fill") else None
        row_vals = [
            tk["id"],
            tk["grade"],
            tk["volume_bbl"],
            tk["firm_bbl"],
            tk.get("est_mass_mt"),
            pct_frac,
            tk["ullage_bbl"],
            tk["above_min_circ_bbl"],
            tk["drainable_bbl"],
            tk["gross_safe_fill"],
            tk["net_safe_fill"],
            tk["min_circ"],
            tk["critical_heel"],
            limit_labels.get(tk.get("limit_state"), "Within limits"),
            tk.get("volume_basis"),
            domain.parse_date(tk["last_gauge_date"]) if tk.get("last_gauge_date") else None,
            tk.get("last_gauge_bbl"),
            domain.parse_date(c["sample_date"]) if c and c.get("sample_date") else None,
            c.get("age_days") if c else None,
            c.get("lab") if c else None,
            rec_since_bbl if (rec_since_bbl is not None and rec_since_bbl > 0) else (0.0 if c else None),
            c.get("filename") if c else None,
            *[_tank_spec_cell(c, k) for k, _, _, _, _, _, _ in spec_cols],
        ]
        ws.append(row_vals)
        r_idx = ws.max_row
        for cell in ws[r_idx]:
            cell.border = thin_line
            _safe_text(cell)
        ws.cell(r_idx, 1).font = Font(bold=True, color="0F172A")
        for col_i in (3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 17, 21):
            cell = ws.cell(r_idx, col_i)
            if isinstance(cell.value, (int, float)):
                cell.number_format = NUM
        if isinstance(ws.cell(r_idx, 6).value, (int, float)):
            ws.cell(r_idx, 6).number_format = "0.0%"
        for date_col in (16, 18):
            if ws.cell(r_idx, date_col).value is not None:
                ws.cell(r_idx, date_col).number_format = "dd-mmm-yy"
        if isinstance(ws.cell(r_idx, 19).value, (int, float)):
            ws.cell(r_idx, 19).number_format = "#,##0"
        st = tk.get("limit_state")
        if st:
            fill = DANGER_FILL if st == "danger" else WARN_FILL
            ws.cell(r_idx, 3).fill = fill
            ws.cell(r_idx, 14).fill = fill
        if rec_since_bbl and rec_since_bbl > 0:
            ws.cell(r_idx, 21).fill = WARN_FILL
        for i, (k, _, _, nfmt, _, _, _) in enumerate(spec_cols):
            sc = ws.cell(r_idx, len(lead_cols) + 1 + i)
            if isinstance(sc.value, (int, float)):
                sc.number_format = _spec_num_fmt(k, sc.value, nfmt)

    last_tank_row = ws.max_row
    if last_tank_row >= first_data_row:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(headers))}{last_tank_row}"

    # Grade totals + Grand total rows (volume & capacity sums only; specs stay per-tank)
    if tanks:
        ws.append([])
        grades_present = list(dict.fromkeys(tk["grade"] for tk in tanks))
        summary_groups = [(f"{g} Total", [tk for tk in tanks if tk["grade"] == g]) for g in grades_present]
        if len(grades_present) > 1:
            summary_groups.append(("All Tanks Total", tanks))
        for label, grp_tanks in summary_groups:
            vol_s = round(sum(t["volume_bbl"] for t in grp_tanks), 2)
            firm_s = round(sum(t["firm_bbl"] for t in grp_tanks), 2)
            mt_vals = [t["est_mass_mt"] for t in grp_tanks if t.get("est_mass_mt") is not None]
            mt_s = round(sum(mt_vals), 2) if mt_vals else None
            gross_s = round(sum(t["gross_safe_fill"] for t in grp_tanks), 2)
            net_s = round(sum(t["net_safe_fill"] for t in grp_tanks), 2)
            min_s = round(sum(t["min_circ"] for t in grp_tanks), 2)
            heel_s = round(sum(t["critical_heel"] for t in grp_tanks), 2)
            ullage_s = round(sum(t["ullage_bbl"] for t in grp_tanks), 2)
            above_s = round(sum(t["above_min_circ_bbl"] for t in grp_tanks), 2)
            drain_s = round(sum(t["drainable_bbl"] for t in grp_tanks), 2)
            pct_s = (vol_s / gross_s) if gross_s > 0 else None
            ws.append([
                label,
                f"{len(grp_tanks)} tank{'s' if len(grp_tanks) != 1 else ''}",
                vol_s, firm_s, mt_s, pct_s, ullage_s, above_s, drain_s, gross_s, net_s, min_s, heel_s,
            ])
            rr = ws.max_row
            for ci in range(1, len(lead_cols) + 1):
                c_tot = ws.cell(rr, ci)
                c_tot.fill = tot_fill
                c_tot.font = Font(bold=True, color="0F172A")
                c_tot.border = header_border if label == "All Tanks Total" else thin_line
            for col_i in (3, 4, 5, 7, 8, 9, 10, 11, 12, 13):
                if isinstance(ws.cell(rr, col_i).value, (int, float)):
                    ws.cell(rr, col_i).number_format = NUM
            if isinstance(ws.cell(rr, 6).value, (int, float)):
                ws.cell(rr, 6).number_format = "0.0%"

    # ------------------------------------------------------------ Sheet 2: Specs Matrix (Tanks as Columns)
    ws_m = wb.create_sheet("Specs Matrix")
    m_headers = ["Property", "Unit", *(f"{tk['id']} ({tk['grade']})" for tk in tanks)]
    ws_m.column_dimensions["A"].width = 30
    ws_m.column_dimensions["B"].width = 13
    for idx_t in range(len(tanks)):
        ws_m.column_dimensions[get_column_letter(3 + idx_t)].width = 18

    ws_m["A1"] = f"TANK VOLUME & COA SPECS MATRIX — As of {as_of_iso}{'' if inc_pot else ' (Firm Only)'}"
    ws_m["A1"].font = Font(bold=True, size=13, color="FFFFFF")
    ws_m.row_dimensions[1].height = 24
    for ci in range(1, max(len(m_headers) + 1, 8)):
        ws_m.cell(1, ci).fill = title_fill
    ws_m["A2"] = f"Side-by-side tank volumes and all specs from each tank's most recent COA on or before {as_of_iso}"
    ws_m["A2"].font = Font(italic=True, size=10, color="334155")
    for ci in range(1, max(len(m_headers) + 1, 8)):
        ws_m.cell(2, ci).fill = sub_fill

    for ci, text in enumerate(m_headers, start=1):
        cell = ws_m.cell(4, ci, text)
        cell.font = Font(bold=True, color="0F172A")
        cell.fill = sec_fill
        cell.border = header_border
        cell.alignment = Alignment(vertical="center", horizontal="right" if ci >= 3 else "left", wrap_text=True)
    ws_m.row_dimensions[4].height = 24
    ws_m.freeze_panes = "C5"

    def _matrix_section(title: str) -> None:
        ws_m.append([title])
        rr = ws_m.max_row
        ws_m.cell(rr, 1).font = Font(bold=True, size=10, color="1E293B")
        for ci in range(1, len(m_headers) + 1):
            ws_m.cell(rr, ci).fill = sub_fill

    def _matrix_row(prop: str, unit: str, values: list, nfmt: str | None = None, is_date: bool = False, bold_vals: bool = False) -> int:
        ws_m.append([prop, unit, *values])
        rr = ws_m.max_row
        ws_m.cell(rr, 1).font = Font(bold=bold_vals, color="0F172A")
        ws_m.cell(rr, 2).font = Font(color="475569")
        for ci in range(1, len(m_headers) + 1):
            cell = ws_m.cell(rr, ci)
            cell.border = thin_line
            _safe_text(cell)
            if ci >= 3:
                cell.alignment = Alignment(horizontal="right" if not isinstance(cell.value, str) else "right", vertical="center")
                if bold_vals:
                    cell.font = Font(bold=True, color="0F172A")
                if is_date and cell.value is not None:
                    cell.number_format = "dd-mmm-yy"
                elif nfmt and isinstance(cell.value, (int, float)):
                    cell.number_format = nfmt
        return rr

    _matrix_section("VOLUME & CAPACITY")
    r_vol = _matrix_row(f"Volume as of {as_of_iso}", "bbl", [tk["volume_bbl"] for tk in tanks], NUM, bold_vals=True)
    for idx_t, tk in enumerate(tanks):
        if tk.get("limit_state"):
            ws_m.cell(r_vol, 3 + idx_t).fill = DANGER_FILL if tk["limit_state"] == "danger" else WARN_FILL
    _matrix_row("Firm Volume", "bbl", [tk["firm_bbl"] for tk in tanks], NUM)
    _matrix_row("Est. Mass", "mt", [tk.get("est_mass_mt") for tk in tanks], NUM)
    _matrix_row("% Safe Fill", "%", [(tk["volume_bbl"] / tk["gross_safe_fill"]) if tk.get("gross_safe_fill") else None for tk in tanks], "0.0%")
    _matrix_row("Ullage (Room to Safe Fill)", "bbl", [tk["ullage_bbl"] for tk in tanks], NUM)
    _matrix_row("Above Min Circulation", "bbl", [tk["above_min_circ_bbl"] for tk in tanks], NUM)
    _matrix_row("Drainable to Crit Heel", "bbl", [tk["drainable_bbl"] for tk in tanks], NUM)
    _matrix_row("Gross Safe Fill", "bbl", [tk["gross_safe_fill"] for tk in tanks], NUM)
    _matrix_row("Net Safe Fill", "bbl", [tk["net_safe_fill"] for tk in tanks], NUM)
    _matrix_row("Min Circulation", "bbl", [tk["min_circ"] for tk in tanks], NUM)
    _matrix_row("Critical Heel", "bbl", [tk["critical_heel"] for tk in tanks], NUM)
    _matrix_row("Limit Status", "", [limit_labels.get(tk.get("limit_state"), "Within limits") for tk in tanks])
    _matrix_row("Volume Basis", "", [tk.get("volume_basis") for tk in tanks])
    _matrix_row("Last Gauge Date", "", [domain.parse_date(tk["last_gauge_date"]) if tk.get("last_gauge_date") else None for tk in tanks], is_date=True)
    _matrix_row("Last Gauge", "bbl", [tk.get("last_gauge_bbl") for tk in tanks], NUM)

    _matrix_section(f"MOST RECENT COA (ON OR BEFORE {as_of_iso})")
    _matrix_row("COA Sample Date", "", [domain.parse_date(tk["coa"]["sample_date"]) if tk.get("coa") else None for tk in tanks], is_date=True, bold_vals=True)
    _matrix_row("COA Age (as of snapshot)", "days", [tk["coa"]["age_days"] if tk.get("coa") else None for tk in tanks], "#,##0")
    _matrix_row("Lab", "", [tk["coa"]["lab"] if tk.get("coa") else None for tk in tanks])
    r_rec = _matrix_row("Receipts Since COA", "bbl", [((tk["coa"].get("received_since") or {}).get("total_bbl") if tk.get("coa") else None) for tk in tanks], NUM)
    for idx_t, tk in enumerate(tanks):
        rec_v = ((tk.get("coa") or {}).get("received_since") or {}).get("total_bbl") or 0
        if rec_v > 0:
            ws_m.cell(r_rec, 3 + idx_t).fill = WARN_FILL
    _matrix_row("COA File", "", [tk["coa"]["filename"] if tk.get("coa") else None for tk in tanks])
    _matrix_row("COA Notes", "", [tk["coa"]["notes"] if (tk.get("coa") and tk["coa"].get("notes")) else None for tk in tanks])

    _matrix_section("ALL COA SPECS")
    any_spec_row = False
    for k, _, _, nfmt, _, prop_name, unit_str in spec_cols:
        vals = [_tank_spec_cell(tk.get("coa"), k) for tk in tanks]
        if all(v is None for v in vals):
            continue
        any_spec_row = True
        rr = _matrix_row(prop_name, unit_str, vals, nfmt, bold_vals=(k == "sulfur"))
        for idx_t, v in enumerate(vals):
            if isinstance(v, (int, float)):
                ws_m.cell(rr, 3 + idx_t).number_format = _spec_num_fmt(k, v, nfmt)
    if not any_spec_row:
        ws_m.append([f"No COA specs on or before {as_of_iso}"])

    # ------------------------------------------------------------ Sheet 3: All COA Readings (Normalized, 100% lossless)
    ws_r = _sheet(
        wb,
        "All COA Readings",
        [
            "Tank", "Grade", "Volume (bbl)", "COA Sample Date", "Lab", "COA File",
            "Spec Key", "Property", "Reported Label", "Value", "Unit",
            "Status", "Qualifier", "Method", "Procedure", "Sample ID",
            "COA Revision", "Replicate", "Evidence",
        ],
        [10, 9, 14, 14, 14, 30, 18, 26, 28, 16, 12, 12, 10, 20, 18, 20, 14, 14, 24],
    )
    for tk in tanks:
        c = tk.get("coa")
        if not c:
            continue
        sample_d = domain.parse_date(c["sample_date"]) if c.get("sample_date") else None
        for s in c.get("specs") or []:
            if not isinstance(s, dict):
                continue
            raw_val = s.get("value")
            cell_val = _reported_sediment(s) if s.get("key") in SEDIMENT_LABELS else _cell_spec_val(raw_val)
            ws_r.append([
                tk["id"],
                tk["grade"],
                tk["volume_bbl"],
                sample_d,
                c.get("lab") or "",
                c.get("filename") or "",
                s.get("key") or "",
                s.get("label") or s.get("key") or "",
                s.get("reported_label") or "",
                cell_val,
                s.get("unit") or "",
                s.get("status") or "",
                s.get("qualifier") or "",
                s.get("method") or "",
                s.get("procedure") or "",
                s.get("sample_id") or "",
                s.get("coa_revision") or "",
                s.get("replicate_id") or "",
                s.get("evidence") or "",
            ])
            rr = ws_r.max_row
            for cell in ws_r[rr]:
                _safe_text(cell)
            ws_r.cell(rr, 3).number_format = NUM
            if sample_d is not None:
                ws_r.cell(rr, 4).number_format = "dd-mmm-yy"
    if ws_r.max_row >= 2:
        ws_r.auto_filter.ref = f"A1:S{ws_r.max_row}"

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()




