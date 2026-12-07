"""Identify the source of a reading without mistaking a recipe, log or shore sample for a cargo COA."""
import json
import re
from collections import Counter


def predicted(u):
    # Both original Charybdis formats predate an explicit lab marker.
    return (str(u.get("lab") or "").upper() == "CHARYBDIS PREDICTED"
            or str(u.get("notes") or "").startswith(("Predicted blend quality from Charybdis", "Predicted post-blend specs for ")))


def tank_sample(ds, tid, on):
    hist = ds.tank_coas_by_tank.get(tid) or [ds.tank_coas.get(tid)]
    return next((r for r in hist if r and r.get("sample_date") and r["sample_date"] <= on), None)


def nomination_sources(reminder, out):
    """Source records for the COA obligation, distinct from evidence it was sent to the buyer."""
    from .constants import grade_family
    deal = next((d for d in out["deals"] if d["id"] == reminder.get("deal_id")), {})
    grades = set(d.get("grade") for d in out["deals"] if d["side"] == reminder["side"] and d.get("grade"))
    if reminder["side"] == "SELL":
        draws = [l["tank_id"] for l in out["tank_legs"] if l["effective_bbl"] < 0]
        if len(grades) > 1 and deal.get("grade"):
            draws = [tid for tid in draws if out["tank_context"][tid]["grade"] == grade_family(deal["grade"])]
        if draws:
            result = []
            for tid in dict.fromkeys(draws):
                c = out["tank_context"][tid].get("shore_coa")
                if not c:
                    result.append({"label": f"Tank {tid}: COA missing", "document_id": None})
                    continue
                f = c["freshness"]
                label = f"Tank {tid}: {c.get('filename') or c.get('lab') or 'COA'} ({c['sample_date']})"
                if f["total_bbl"]:
                    label += " (receipt since sample; verify freshness)"
                elif f.get("same_sample_day_bbl"):
                    label += " (same-day receipt; verify sampling order)"
                result.append({"label": label, "document_id": c["document_id"]})
            return result
    evidence = []
    for u in out["delivery_units"]:
        desc = ("prediction only; measured COA missing" if u["predicted"] else
                u.get("filename") or "COA file missing")
        if u.get("sample_date") and not u["predicted"]:
            desc += f" ({u['sample_date']})"
        evidence.append({"document_id": u.get("document_id"), "label": f"{u['name']}: {desc}"})
    for name in out["transport_unit_candidates"]:
        evidence.append({"document_id": None, "label": f"{name}: parcel COA missing"})
    # A generic movement attachment can be useful but cannot identify which parcel it certifies.
    known_ids = {u.get("document_id") for u in out["delivery_units"]} | {
        ctx["shore_coa"]["document_id"] for ctx in out["tank_context"].values() if ctx.get("shore_coa")}
    for doc in out["documents"]:
        if doc["doc_type"] in ("COA", "COQ") and doc["id"] not in known_ids:
            evidence.append({"document_id": doc["id"], "label": f"{doc['filename']} (parcel not identified)"})
    return evidence or [{"document_id": None, "label": "No shore or parcel COA identified"}]


def parcel_evidence(ds, m):
    from . import coa
    expected_type = m["movement_type"]
    out, seen = [], set()
    units = [u for u in ds.units.get(m["id"], []) if u["unit_type"] == expected_type]
    cert_count = Counter(u["document_id"] for u in units if u.get("document_id"))
    for u in units:
        name = u["name"]
        seen.add(name.upper())
        raw = u.get("specs")
        specs = json.loads(raw or "[]") if isinstance(raw, str) else raw or []
        readings = [s for s in specs if s.get("key") == "h2s_vapor" or
                    (s.get("key") == "h2s" and "vapor" in (s.get("label") or "").lower())]
        vapor = next((s for s in readings if coa.spec_number(s.get("value")) is not None
                      and (s.get("unit") or "").strip().lower() in ("ppm", "ppmv")), None)
        status, missing = "todo", []
        if predicted(u):
            missing.append("prediction only; need measured cargo COA")
        elif u.get("sample_date") and u["sample_date"] > m["move_date"]:
            missing.append("sample is after movement date")
        else:
            if not u.get("document_id"):
                missing.append("attach parcel COA")
            elif cert_count[u["document_id"]] > 1:
                missing.append("shared COA; verify a separate reading for this parcel")
            if not vapor:
                missing.append("vapour H₂S (D5705, ppmv)")
            else:
                raw_val = str(vapor["value"]).strip()
                n = coa.spec_number(raw_val)
                op = re.match(r"[<>≤≥]", raw_val)
                op = op.group() if op else ""
                if (op in ("<", "≤") and n > 10) or (op in (">", "≥") and n < 100) or (op == "≥" and n == 100):
                    missing.append("confirm threshold from reported range")
                elif (op == ">" and n >= 100) or (op in ("", "≥") and n > 100):
                    status = "danger"
                elif n > 10:
                    status = "warn"
                elif not missing:
                    status = "ok"
        out.append({"name": name, "document_id": u.get("document_id"), "sample_date": u.get("sample_date"),
                    "lab": u.get("lab"), "reading": f"{vapor['value']} {vapor['unit']}" if vapor and not predicted(u) else None,
                    "missing": ", ".join(missing), "status": status})
    for name in coa.split_transport_names(m.get("transport")):
        if name.upper() not in seen:
            out.append({"name": name, "missing": "parcel COA with vapour H₂S", "status": "todo"})
    return out or [{"name": "Rail cut" if expected_type == "RAIL" else "Discharging parcel",
                    "missing": "identify parcel and file its COA with vapour H₂S", "status": "todo"}]
