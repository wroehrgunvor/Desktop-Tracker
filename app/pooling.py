"""Multi-stage, multi-parcel fuel oil pooling & joint optimization (Misener & Floudas, 2009).

Models and jointly optimizes:
  - `x[i][l]`: incoming supply `i` routed into intermediate tank pool `l`
  - `y[l][j]`: barrels drawn from mixed intermediate tank `l` into outgoing parcel `j`
  - `z[i][j]`: optional direct bypass from incoming supply `i` onto outgoing parcel `j`
on a single unified ledger with full physics parity against `app.blending.predict_blend`.

Supports incoming supplies and/or intermediate tank pools (e.g. Low-S, Intermediate-S,
High-S shore tanks), and 1..K outgoing parcels (e.g. 0.50% VLSFO, 1.00% No. 6 / ECA FO,
1.60% LatAm FO, 3.50% HSFO, or custom contract specs).

Design invariants:
- Every incoming supply lot is allocated at most once across all pools and all parcel bypasses.
- Opening tank inventory (`opening_bbl`) is held as fixed physical inventory, separate
  from the post-draw floor (`critical_heel` or `min_circ` per `drain_floor_mode`).
- After mixing in pool `l`, every draw `y[l][j]` to any outgoing parcel `j` and the ending
  stock `V_l - sum_j y[l][j]` carry identical source proportions (Misener & Floudas §2.1).
- Every candidate solution is replayed through `blending.predict_blend` at Stage 1 (each
  intermediate pool) and Stage 2 (each outgoing parcel) so reported qualities, compatibility
  screens, shrinkage, assay coverage, and economics match Charybdis Studio exactly.
- Solver reports `"Best feasible plan found"` unless its objective matches the valid
  disaggregated RLT/PQ super-pool LP relaxation bound within 0.1%, in which case it
  certifies global optimality.
"""
from __future__ import annotations

import copy
import math
import random
from typing import Any

from . import blending


def _fnum(val: Any, default: float = 0.0) -> float:
    if val in (None, ""):
        return default
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _fopt(val: Any) -> float | None:
    if val in (None, ""):
        return None
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _drain_floor(pool: dict, drain_floor_mode: str) -> float:
    if drain_floor_mode == "min_circ":
        mc = _fopt(pool.get("min_circ"))
        ch = _fopt(pool.get("critical_heel"))
        return max(0.0, mc if mc is not None else (ch or 0.0))
    ch = _fopt(pool.get("critical_heel"))
    return max(0.0, ch or 0.0)


def _normalize_single_parcel(
    pr: dict,
    idx: int,
    *,
    total_parcels: int,
    plan_name: str,
    default_date: str | None,
    default_location: str,
    default_cfg: dict,
    default_headroom: float,
) -> dict:
    vmode = str(pr.get("volume_mode") or "exact").strip().lower()
    if vmode not in ("exact", "range", "free"):
        vmode = "exact"
    default_lbl = plan_name if total_parcels == 1 else f"Parcel {idx + 1}"
    name = str(pr.get("name") or pr.get("label") or default_lbl).strip()[:100]
    p_cfg = blending.clean_model_config(pr.get("model_config") or default_cfg)
    raw_custom = pr.get("custom_limits")
    clean_custom = blending.clean_custom_limits(raw_custom) if isinstance(raw_custom, dict) else None
    allowed_pools = pr.get("allowed_pool_ids")
    allowed_clean = [str(x) for x in allowed_pools if x not in (None, "")] if isinstance(allowed_pools, list) else None

    return {
        "id": str(pr.get("id") or f"parcel_{idx + 1}"),
        "name": name,
        "target_date": str(pr.get("target_date") or default_date or "")[:10] or None,
        "location": str(pr.get("location") or default_location).strip().upper(),
        "target_grade": pr.get("target_grade") or None,
        "volume_mode": vmode,
        "target_total_bbl": _fopt(pr.get("target_total_bbl")),
        "min_total_bbl": _fopt(pr.get("min_total_bbl")),
        "max_total_bbl": _fopt(pr.get("max_total_bbl")),
        "spec_profile": str(pr.get("spec_profile") or "USGC_MF_05").strip().upper(),
        "custom_limits": clean_custom,
        "sell_price_per_bbl": _fopt(pr.get("sell_price_per_bbl")),
        "sell_price_per_mt": _fopt(pr.get("sell_price_per_mt")),
        "delivery_temp_f": _fopt(pr.get("delivery_temp_f")),
        "econ_sliders": pr.get("econ_sliders") if isinstance(pr.get("econ_sliders"), dict) else None,
        "headroom_pct": blending._clean_float(pr.get("headroom_pct"), default_headroom, 0.0, 25.0),
        "soft_specs": list(pr.get("soft_specs") or []),
        "missing_spec_policy": pr.get("missing_spec_policy") or None,
        "allowed_pool_ids": allowed_clean,
        "model_config": p_cfg,
    }


def normalize_staged_plan(raw: dict) -> dict:
    """Normalize and sanitize a staged plan payload (1..K outgoing parcels) into canonical form."""
    legacy_parcel = raw.get("parcel") if isinstance(raw.get("parcel"), dict) else {}
    raw_parcels_list = raw.get("parcels")
    if isinstance(raw_parcels_list, list) and len(raw_parcels_list) > 0:
        first_p = raw_parcels_list[0] if isinstance(raw_parcels_list[0], dict) else {}
    else:
        first_p = legacy_parcel

    cfg = blending.clean_model_config(
        raw.get("model_config") or legacy_parcel.get("model_config") or first_p.get("model_config")
    )
    drain_mode = cfg.get("drain_floor_mode", "critical_heel")
    plan_name = str(raw.get("name") or legacy_parcel.get("name") or "Staged Blend Plan").strip()[:100]
    default_date = str(raw.get("target_date") or legacy_parcel.get("target_date") or first_p.get("target_date") or "")[:10] or None
    default_location = str(raw.get("location") or legacy_parcel.get("location") or first_p.get("location") or "BOSTCO").strip().upper()
    default_headroom = blending._clean_float(
        raw.get("headroom_pct", legacy_parcel.get("headroom_pct", first_p.get("headroom_pct"))), 0.0, 0.0, 25.0
    )

    feeds: list[dict] = []
    for idx, f in enumerate(raw.get("feeds") or []):
        if not isinstance(f, dict):
            continue
        avail = max(0.0, _fnum(f.get("avail_bbl"), 0.0))
        min_use = max(0.0, min(avail, _fnum(f.get("min_use_bbl"), 0.0)))
        allowed = f.get("allowed_tank_ids")
        allowed_clean = [str(t) for t in allowed if t not in (None, "")] if isinstance(allowed, list) else None
        feeds.append({
            "id": str(f.get("id") or f"feed_{idx + 1}"),
            "label": str(f.get("label") or f"Supply {idx + 1}").strip()[:80],
            "source_kind": str(f.get("source_kind") or "ADHOC").strip().upper(),
            "tank_id": f.get("tank_id") or None,
            "delivery_unit_id": f.get("delivery_unit_id") or None,
            "coa_id": f.get("coa_id") or None,
            "source_blend_id": f.get("source_blend_id") or None,
            "source_forecast_id": f.get("source_forecast_id") or None,
            "source_evidence": f.get("source_evidence") or None,
            "grade": f.get("grade") or None,
            "avail_bbl": avail,
            "min_use_bbl": min_use,
            "cost_per_bbl": _fopt(f.get("cost_per_bbl")),
            "allow_bypass": bool(f.get("allow_bypass", True)),
            "allowed_tank_ids": allowed_clean,
            "solvency_role": blending.clean_solvency_role(f.get("solvency_role")),
            "specs": copy.deepcopy(blending._parse_specs_list(f.get("specs") or f.get("specs_snapshot") or [])),
        })

    pools: list[dict] = []
    for idx, p in enumerate(raw.get("pools") or []):
        if not isinstance(p, dict):
            continue
        tid = str(p.get("tank_id") or f"POOL-{idx + 1}").strip()
        opening = max(0.0, _fnum(p.get("opening_bbl"), 0.0))
        safe_fill = _fopt(p.get("gross_safe_fill"))
        if safe_fill is not None:
            safe_fill = max(opening, safe_fill)
        crit_heel = max(0.0, _fnum(p.get("critical_heel"), 0.0))
        min_circ = _fopt(p.get("min_circ"))
        if min_circ is not None:
            min_circ = max(0.0, min_circ)
        floor = _drain_floor({"critical_heel": crit_heel, "min_circ": min_circ}, drain_mode)
        pools.append({
            "id": str(p.get("id") or tid),
            "tank_id": tid,
            "label": str(p.get("label") or f"Tank {tid}").strip()[:80],
            "grade": p.get("grade") or None,
            "coa_id": p.get("coa_id") or None,
            "opening_bbl": opening,
            "opening_cost_per_bbl": _fopt(p.get("opening_cost_per_bbl")),
            "opening_solvency_role": blending.clean_solvency_role(p.get("opening_solvency_role")),
            "opening_specs": copy.deepcopy(blending._parse_specs_list(p.get("opening_specs") or p.get("specs") or [])),
            "gross_safe_fill": safe_fill,
            "critical_heel": crit_heel,
            "min_circ": min_circ,
            "drain_floor_bbl": floor,
            "transfer_cost_per_bbl": max(0.0, _fnum(p.get("transfer_cost_per_bbl"), 0.0)),
            "min_draw_bbl": max(0.0, _fnum(p.get("min_draw_bbl"), 0.0)),
            "max_draw_bbl": _fopt(p.get("max_draw_bbl")),
        })

    raw_p_items = (
        [x for x in raw_parcels_list if isinstance(x, dict)]
        if isinstance(raw_parcels_list, list) and any(isinstance(x, dict) for x in raw_parcels_list)
        else [legacy_parcel]
    )
    parcels = [
        _normalize_single_parcel(
            pr,
            j,
            total_parcels=len(raw_p_items),
            plan_name=plan_name,
            default_date=default_date,
            default_location=default_location,
            default_cfg=cfg,
            default_headroom=default_headroom,
        )
        for j, pr in enumerate(raw_p_items)
    ]

    n_f = len(feeds)
    n_p = len(pools)
    n_j = len(parcels)
    flows_raw = raw.get("flows") if isinstance(raw.get("flows"), dict) else {}

    raw_rec = flows_raw.get("receipts") or []
    receipts: list[list[float]] = []
    for i in range(n_f):
        row = raw_rec[i] if i < len(raw_rec) and isinstance(raw_rec[i], list) else []
        receipts.append([max(0.0, _fnum(row[l] if l < len(row) else 0.0, 0.0)) for l in range(n_p)])

    # `bypass`: canonical 2D `[n_f][n_j]`; gracefully upgrades legacy 1D `[n_f]` into column 0
    raw_byp = flows_raw.get("bypass") or []
    bypass: list[list[float]] = []
    for i in range(n_f):
        entry = raw_byp[i] if i < len(raw_byp) else None
        if isinstance(entry, list):
            bypass.append([max(0.0, _fnum(entry[j] if j < len(entry) else 0.0, 0.0)) for j in range(n_j)])
        else:
            row = [0.0] * n_j
            if n_j >= 1 and entry is not None:
                row[0] = max(0.0, _fnum(entry, 0.0))
            bypass.append(row)

    # `draws`: canonical 2D `[n_p][n_j]`; gracefully upgrades legacy 1D `[n_p]` into column 0
    raw_drw = flows_raw.get("draws") or []
    draws: list[list[float]] = []
    for l in range(n_p):
        entry = raw_drw[l] if l < len(raw_drw) else None
        if isinstance(entry, list):
            draws.append([max(0.0, _fnum(entry[j] if j < len(entry) else 0.0, 0.0)) for j in range(n_j)])
        else:
            row = [0.0] * n_j
            if n_j >= 1 and entry is not None:
                row[0] = max(0.0, _fnum(entry, 0.0))
            draws.append(row)

    return {
        "name": plan_name,
        "target_date": default_date,
        "location": default_location,
        "headroom_pct": default_headroom,
        "model_config": cfg,
        "feeds": feeds,
        "pools": pools,
        "parcels": parcels,
        "parcel": parcels[0],  # backwards-compatible alias for single-parcel callers
        "flows": {
            "receipts": receipts,
            "bypass": bypass,
            "draws": draws,
        },
    }


def _feed_allowed_in_pool(feed: dict, pool: dict) -> bool:
    allowed = feed.get("allowed_tank_ids")
    if allowed is None:
        return True
    return str(pool["tank_id"]) in allowed or str(pool["id"]) in allowed


def _pool_allowed_in_parcel(pool: dict, parcel: dict) -> bool:
    allowed = parcel.get("allowed_pool_ids")
    if allowed is None:
        return True
    return str(pool["tank_id"]) in allowed or str(pool["id"]) in allowed


def _effective_sell_price_bbl(parcel: dict, pred_prelim: dict | None = None) -> float | None:
    if parcel.get("sell_price_per_bbl") is not None:
        return float(parcel["sell_price_per_bbl"])
    if parcel.get("sell_price_per_mt") is not None and pred_prelim:
        tot_bbl = float(pred_prelim.get("total_bbl") or 0.0)
        tot_mt = float(pred_prelim.get("total_mt") or 0.0)
        if tot_bbl > 1e-6 and tot_mt > 1e-9:
            return float(parcel["sell_price_per_mt"]) * (tot_mt / tot_bbl)
    return None


def evaluate_staged_plan(raw_plan: dict) -> dict:
    """Evaluate a complete multi-stage, multi-parcel plan (Stage 1 pools + Stage 2 parcels) with Studio physics."""
    plan = normalize_staged_plan(raw_plan)
    feeds = plan["feeds"]
    pools = plan["pools"]
    parcels = plan["parcels"]
    flows = plan["flows"]
    receipts = flows["receipts"]
    bypass = flows["bypass"]
    draws = flows["draws"]
    cfg = plan["model_config"]
    n_p = len(pools)
    n_j = len(parcels)

    ledger_issues: list[str] = []

    # 1. Feed availability & routing ledger checks
    feed_summary: list[dict] = []
    for i, f in enumerate(feeds):
        routed_pools = sum(receipts[i])
        byp_vec = bypass[i]
        byp_tot = sum(byp_vec)
        used = routed_pools + byp_tot
        if byp_tot > 1e-6 and not f["allow_bypass"]:
            ledger_issues.append(f"{f['label']}: shore loop (direct bypass of {byp_tot:,.1f} bbl) is disabled.")
        for l, p in enumerate(pools):
            if receipts[i][l] > 1e-6 and not _feed_allowed_in_pool(f, p):
                ledger_issues.append(f"{f['label']}: routing to {p['label']} is not permitted.")
        if used > f["avail_bbl"] + 1e-4:
            ledger_issues.append(
                f"{f['label']}: allocated {used:,.1f} bbl exceeds available supply {f['avail_bbl']:,.1f} bbl."
            )
        if used < f["min_use_bbl"] - 1e-4:
            ledger_issues.append(
                f"{f['label']}: allocated {used:,.1f} bbl is below required minimum {f['min_use_bbl']:,.1f} bbl."
            )
        feed_summary.append({
            "id": f["id"],
            "label": f["label"],
            "avail_bbl": round(f["avail_bbl"], 2),
            "min_use_bbl": round(f["min_use_bbl"], 2),
            "to_pools_bbl": [round(receipts[i][l], 2) for l in range(n_p)],
            "bypass_by_parcel_bbl": [round(byp_vec[j], 2) for j in range(n_j)],
            "bypass_bbl": round(byp_tot, 2),
            "used_bbl": round(used, 2),
            "remaining_bbl": round(max(0.0, f["avail_bbl"] - used), 2),
            "cost_per_bbl": f["cost_per_bbl"],
        })

    # 2. Stage 1 — Evaluate each intermediate tank mixing event through `blending.predict_blend`
    pool_results: list[dict] = []
    pool_preds: list[dict | None] = []
    pool_drawables: list[float] = []
    pool_delivered_costs: list[float | None] = []
    total_transfer_cost = 0.0
    total_ending_bbl = 0.0
    total_ending_value = 0.0
    ending_priced_bbl = 0.0

    for l, p in enumerate(pools):
        stage1_comps: list[dict] = []
        source_vols: list[tuple[str, str, float]] = []
        if p["opening_bbl"] > 1e-6:
            stage1_comps.append({
                "source_kind": "HEEL",
                "tank_id": p["tank_id"],
                "coa_id": p.get("coa_id"),
                "label": f"{p['label']} Opening Heel",
                "volume_bbl": p["opening_bbl"],
                "input_qty": p["opening_bbl"],
                "input_unit": "BBL",
                "is_fixed": True,
                "cost_per_bbl": p["opening_cost_per_bbl"],
                "solvency_role": p["opening_solvency_role"],
                "specs": copy.deepcopy(p["opening_specs"]),
            })
            source_vols.append(("opening", f"{p['label']} Opening Heel", p["opening_bbl"]))

        receipts_total = 0.0
        for i, f in enumerate(feeds):
            x_il = receipts[i][l]
            if x_il > 1e-6:
                receipts_total += x_il
                stage1_comps.append({
                    "source_kind": f["source_kind"],
                    "tank_id": f.get("tank_id"),
                    "delivery_unit_id": f.get("delivery_unit_id"),
                    "coa_id": f.get("coa_id"),
                    "source_blend_id": f.get("source_blend_id"),
                    "source_forecast_id": f.get("source_forecast_id"),
                    "source_evidence": f.get("source_evidence"),
                    "label": f["label"],
                    "volume_bbl": x_il,
                    "input_qty": x_il,
                    "input_unit": "BBL",
                    "cost_per_bbl": f["cost_per_bbl"],
                    "solvency_role": f["solvency_role"],
                    "specs": copy.deepcopy(f["specs"]),
                })
                source_vols.append((f["id"], f["label"], x_il))

        post_gross = p["opening_bbl"] + receipts_total
        if p["gross_safe_fill"] is not None and post_gross > p["gross_safe_fill"] + 1e-3:
            ledger_issues.append(
                f"{p['label']}: post-receipt volume {post_gross:,.1f} bbl exceeds safe fill {p['gross_safe_fill']:,.1f} bbl."
            )

        pred_pool = None
        if stage1_comps:
            pred_pool = blending.predict_blend(
                stage1_comps,
                model_config=cfg,
                spec_profile=parcels[0]["spec_profile"],
                custom_limits=parcels[0]["custom_limits"],
                receiving_tank={
                    "id": p["tank_id"],
                    "gross_safe_fill": p["gross_safe_fill"],
                    "critical_heel": p["critical_heel"],
                    "min_circ": p["min_circ"],
                } if p["gross_safe_fill"] is not None else None,
                blend_mode="in_tank",
                delivery_temp_f=parcels[0]["delivery_temp_f"],
            )

        post_net = float(pred_pool["total_bbl"]) if pred_pool else 0.0
        floor = p["drain_floor_bbl"]
        drawable = max(0.0, post_net - floor)
        draw_vec = draws[l]
        draw_total = sum(draw_vec)

        for j, pr_cfg in enumerate(parcels):
            if draw_vec[j] > 1e-6 and not _pool_allowed_in_parcel(p, pr_cfg):
                ledger_issues.append(f"{p['label']}: draw to {pr_cfg['name']} is not permitted.")

        if draw_total > drawable + 1e-3:
            floor_lbl = "min circulation" if cfg.get("drain_floor_mode") == "min_circ" else "critical heel"
            ledger_issues.append(
                f"{p['label']}: total draw {draw_total:,.1f} bbl exceeds drawable {drawable:,.1f} bbl "
                f"(post-receipt {post_net:,.1f} bbl minus {floor_lbl} {floor:,.1f} bbl)."
            )
        if draw_total < p["min_draw_bbl"] - 1e-3:
            ledger_issues.append(
                f"{p['label']}: total draw {draw_total:,.1f} bbl is below minimum draw {p['min_draw_bbl']:,.1f} bbl."
            )
        if p["max_draw_bbl"] is not None and draw_total > p["max_draw_bbl"] + 1e-3:
            ledger_issues.append(
                f"{p['label']}: total draw {draw_total:,.1f} bbl exceeds max draw cap {p['max_draw_bbl']:,.1f} bbl."
            )

        ending = max(0.0, post_net - draw_total)
        draw_frac = (draw_total / post_net) if post_net > 1e-9 else 0.0
        pool_avg_cost = pred_pool["economics"]["avg_cost_per_bbl"] if (pred_pool and pred_pool.get("economics")) else None
        xfer = p["transfer_cost_per_bbl"]
        total_transfer_cost += xfer * draw_total
        total_ending_bbl += ending
        if pool_avg_cost is not None:
            total_ending_value += ending * pool_avg_cost
            ending_priced_bbl += ending

        source_shares = []
        if post_gross > 1e-9:
            for skey, slbl, svol in source_vols:
                share = svol / post_gross
                source_shares.append({
                    "id": skey,
                    "label": slbl,
                    "in_tank_bbl": round(svol, 2),
                    "share_pct": round(100.0 * share, 2),
                    "in_draw_bbl": round(draw_total * share, 2),
                    "in_draws_by_parcel_bbl": [round(draw_vec[j] * share, 2) for j in range(n_j)],
                    "in_ending_bbl": round(ending * share, 2),
                })

        compat = pred_pool.get("compatibility") if pred_pool else None
        deliv_cost = (pool_avg_cost + xfer) if pool_avg_cost is not None else (xfer if xfer > 0 else None)
        pool_preds.append(pred_pool)
        pool_drawables.append(drawable)
        pool_delivered_costs.append(deliv_cost)

        pool_results.append({
            "id": p["id"],
            "tank_id": p["tank_id"],
            "label": p["label"],
            "opening_bbl": round(p["opening_bbl"], 2),
            "receipts_bbl": round(receipts_total, 2),
            "post_receipt_gross_bbl": round(post_gross, 2),
            "post_receipt_net_bbl": round(post_net, 2),
            "gross_safe_fill": p["gross_safe_fill"],
            "fill_pct": round(100.0 * post_gross / p["gross_safe_fill"], 1) if p["gross_safe_fill"] else None,
            "drain_floor_bbl": round(floor, 2),
            "drawable_bbl": round(drawable, 2),
            "draw_bbl": round(draw_total, 2),
            "draws_by_parcel_bbl": [round(draw_vec[j], 2) for j in range(n_j)],
            "draw_fraction_pct": round(100.0 * draw_frac, 2),
            "ending_bbl": round(ending, 2),
            "avg_cost_per_bbl": pool_avg_cost,
            "transfer_cost_per_bbl": xfer,
            "delivered_cost_per_bbl": round(deliv_cost, 4) if deliv_cost is not None else None,
            "headline": pred_pool["headline"] if pred_pool else {},
            "predicted_specs": pred_pool["predicted_specs"] if pred_pool else [],
            "compatibility": compat,
            "compatibility_risk": compat.get("level") if compat else "unassessed",
            "source_shares": source_shares,
        })

    # 3. Stage 2 — Evaluate EVERY outgoing parcel `j` through `blending.predict_blend`
    parcel_evaluations: list[dict] = []
    total_parcel_gross = 0.0
    total_parcel_net = 0.0
    total_off_spec = 0
    total_unverified = 0

    priced_cost_num = 0.0
    priced_cost_den = 0.0
    priced_margin_sum = 0.0
    priced_margin_den = 0.0
    any_margin = False

    for j, pr_cfg in enumerate(parcels):
        p_comps: list[dict] = []
        for l, p in enumerate(pools):
            y_lj = draws[l][j]
            pred_pool = pool_preds[l]
            if y_lj > 1e-6 and pred_pool:
                other_draws = sum(draws[l][m] for m in range(n_j) if m != j)
                avail_for_j = max(0.0, pool_drawables[l] - other_draws)
                p_comps.append({
                    "source_kind": "BLEND",
                    "tank_id": p["tank_id"],
                    "source_evidence": "predicted",
                    "label": f"{p['label']} (Mixed Pool)",
                    "volume_bbl": y_lj,
                    "input_qty": y_lj,
                    "input_unit": "BBL",
                    "max_bbl": avail_for_j,
                    "cost_per_bbl": pool_delivered_costs[l],
                    "specs": copy.deepcopy(pred_pool["predicted_specs"]),
                })

        for i, f in enumerate(feeds):
            z_ij = bypass[i][j]
            if z_ij > 1e-6:
                p_comps.append({
                    "source_kind": f["source_kind"],
                    "tank_id": f.get("tank_id"),
                    "delivery_unit_id": f.get("delivery_unit_id"),
                    "coa_id": f.get("coa_id"),
                    "source_blend_id": f.get("source_blend_id"),
                    "source_forecast_id": f.get("source_forecast_id"),
                    "source_evidence": f.get("source_evidence"),
                    "label": f"{f['label']} (Shore loop)",
                    "volume_bbl": z_ij,
                    "input_qty": z_ij,
                    "input_unit": "BBL",
                    "cost_per_bbl": f["cost_per_bbl"],
                    "solvency_role": f["solvency_role"],
                    "specs": copy.deepcopy(f["specs"]),
                })

        p_model_cfg = pr_cfg.get("model_config") or cfg
        pred_j = None
        if p_comps:
            sell_bbl = pr_cfg["sell_price_per_bbl"]
            if sell_bbl is None and pr_cfg["sell_price_per_mt"] is not None:
                prelim = blending.predict_blend(
                    p_comps,
                    model_config=p_model_cfg,
                    spec_profile=pr_cfg["spec_profile"],
                    custom_limits=pr_cfg["custom_limits"],
                    blend_mode="inline_out",
                )
                sell_bbl = _effective_sell_price_bbl(pr_cfg, prelim)
            pred_j = blending.predict_blend(
                p_comps,
                model_config=p_model_cfg,
                spec_profile=pr_cfg["spec_profile"],
                custom_limits=pr_cfg["custom_limits"],
                blend_mode="inline_out",
                sell_price_per_bbl=sell_bbl,
                delivery_temp_f=pr_cfg["delivery_temp_f"],
                econ_sliders=pr_cfg["econ_sliders"],
            )

        p_gross = sum(draws[l][j] for l in range(n_p)) + sum(bypass[i][j] for i in range(len(feeds)))
        p_net = float(pred_j["total_bbl"]) if pred_j else 0.0
        total_parcel_gross += p_gross
        total_parcel_net += p_net

        p_issues: list[str] = []
        prefix = f"{pr_cfg['name']}: " if n_j > 1 else "Parcel "
        if pr_cfg["volume_mode"] == "exact" and pr_cfg["target_total_bbl"] is not None:
            if abs(p_gross - pr_cfg["target_total_bbl"]) > max(1.0, pr_cfg["target_total_bbl"] * 1e-4):
                msg = f"{prefix}gross volume {p_gross:,.1f} bbl differs from exact target {pr_cfg['target_total_bbl']:,.1f} bbl."
                p_issues.append(msg)
                ledger_issues.append(msg)
        elif pr_cfg["volume_mode"] == "range":
            if pr_cfg["min_total_bbl"] is not None and p_gross < pr_cfg["min_total_bbl"] - 1.0:
                msg = f"{prefix}volume {p_gross:,.1f} bbl is below minimum {pr_cfg['min_total_bbl']:,.1f} bbl."
                p_issues.append(msg)
                ledger_issues.append(msg)
            if pr_cfg["max_total_bbl"] is not None and p_gross > pr_cfg["max_total_bbl"] + 1.0:
                msg = f"{prefix}volume {p_gross:,.1f} bbl exceeds maximum {pr_cfg['max_total_bbl']:,.1f} bbl."
                p_issues.append(msg)
                ledger_issues.append(msg)

        eval_obj = pred_j.get("evaluation") if (pred_j and isinstance(pred_j.get("evaluation"), dict)) else {}
        p_off = len(eval_obj.get("breaches") or [])
        p_unv = len(eval_obj.get("unverified") or [])
        total_off_spec += p_off
        total_unverified += p_unv

        econ = pred_j["economics"] if (pred_j and pred_j.get("economics")) else {}
        p_cost = econ.get("avg_cost_per_bbl")
        p_margin_bbl = econ.get("margin_per_bbl")
        p_tot_margin = econ.get("margin_total_usd")
        vol_wt = p_net if p_net > 1e-6 else p_gross
        if p_cost is not None and vol_wt > 1e-6:
            priced_cost_num += float(p_cost) * vol_wt
            priced_cost_den += vol_wt
        if p_tot_margin is not None:
            any_margin = True
            priced_margin_sum += float(p_tot_margin)
            if vol_wt > 1e-6:
                priced_margin_den += vol_wt

        p_headroom = {}
        for row in (eval_obj.get("rows") or []):
            rk = row.get("key")
            if rk in ("sulfur", "visc50", "api", "density_api", "flash", "pour") and row.get("num") is not None:
                p_headroom[rk] = {
                    "label": row.get("label"),
                    "predicted": row.get("num"),
                    "limit": row.get("limit"),
                    "margin_text": row.get("note") or "",
                    "status": row.get("status"),
                }

        p_feasible = (len(p_issues) == 0) and (p_off == 0) and (p_gross > 1e-6)
        parcel_evaluations.append({
            "id": pr_cfg["id"],
            "name": pr_cfg["name"],
            "spec_profile": pr_cfg["spec_profile"],
            "custom_limits": pr_cfg["custom_limits"],
            "volume_mode": pr_cfg["volume_mode"],
            "target_total_bbl": pr_cfg["target_total_bbl"],
            "sell_price_per_bbl": pr_cfg["sell_price_per_bbl"],
            "feasible": p_feasible,
            "issues": p_issues,
            "off_spec_count": p_off,
            "unverified_count": p_unv,
            "gross_bbl": round(p_gross, 2),
            "net_bbl": round(p_net, 2),
            "avg_cost_per_bbl": p_cost,
            "margin_per_bbl": p_margin_bbl,
            "total_margin": p_tot_margin,
            "headline": pred_j["headline"] if pred_j else {},
            "compatibility_risk": pred_j["compatibility"].get("level") if (pred_j and pred_j.get("compatibility")) else "unassessed",
            "headroom": p_headroom,
            "draws_from_pools_bbl": [round(draws[l][j], 2) for l in range(n_p)],
            "bypass_from_feeds_bbl": [round(bypass[i][j], 2) for i in range(len(feeds))],
            "prediction": pred_j,
        })

    high_compat_pools = [pr["label"] for pr in pool_results if pr["compatibility_risk"] == "high"]
    feasible_parcels = sum(1 for pe in parcel_evaluations if pe["feasible"])
    all_parcels_positive = all(pe["gross_bbl"] > 1e-6 for pe in parcel_evaluations)
    plan_feasible = (len(ledger_issues) == 0) and (total_off_spec == 0) and all_parcels_positive and (len(parcel_evaluations) > 0)

    avg_cost_portfolio = round(priced_cost_num / priced_cost_den, 4) if priced_cost_den > 1e-6 else None
    margin_bbl_portfolio = round(priced_margin_sum / priced_margin_den, 4) if (any_margin and priced_margin_den > 1e-6) else None
    tot_margin_portfolio = round(priced_margin_sum, 2) if any_margin else None

    return {
        "feasible": plan_feasible,
        "ledger_issues": ledger_issues,
        "off_spec_count": total_off_spec,
        "unverified_count": total_unverified,
        "high_compat_pools": high_compat_pools,
        "flows": {
            "receipts": [[round(v, 2) for v in row] for row in receipts],
            "bypass": [[round(v, 2) for v in row] for row in bypass],
            "draws": [[round(v, 2) for v in row] for row in draws],
        },
        "feeds": feed_summary,
        "pools": pool_results,
        "parcels": parcel_evaluations,
        "parcel": parcel_evaluations[0]["prediction"] if parcel_evaluations else None,
        "summary": {
            "parcel_count": n_j,
            "feasible_parcel_count": feasible_parcels,
            "parcel_gross_bbl": round(total_parcel_gross, 2),
            "parcel_net_bbl": round(total_parcel_net, 2),
            "avg_cost_per_bbl": avg_cost_portfolio,
            "margin_per_bbl": margin_bbl_portfolio,
            "total_margin": tot_margin_portfolio,
            "total_transfer_cost": round(total_transfer_cost, 2),
            "total_ending_bbl": round(total_ending_bbl, 2),
            "total_ending_value": round(total_ending_value, 2) if ending_priced_bbl > 0 else None,
            "total_feed_used_bbl": round(sum(f["used_bbl"] for f in feed_summary), 2),
            "headroom": parcel_evaluations[0]["headroom"] if parcel_evaluations else {},
        },
    }


def _parcel_vol_bounds(parcel: dict, pools: list[dict], feeds: list[dict]) -> tuple[float, float | None]:
    vm = parcel["volume_mode"]
    if vm == "exact":
        tgt = parcel["target_total_bbl"]
        if tgt is None or tgt <= 0:
            raise ValueError(f"{parcel['name']}: set a positive Target Volume (or switch Volume Mode to Range / Free).")
        return float(tgt), float(tgt)
    if vm == "range":
        lo = float(parcel["min_total_bbl"] or 0.0)
        hi = float(parcel["max_total_bbl"]) if parcel["max_total_bbl"] is not None else None
        if hi is not None and hi < lo - 1e-6:
            raise ValueError(f"{parcel['name']}: minimum volume ({lo:,.0f} bbl) exceeds maximum ({hi:,.0f} bbl).")
        return max(0.0, lo), hi
    lo = 1.0
    hi = sum(
        (p["gross_safe_fill"] if p["gross_safe_fill"] is not None else (p["opening_bbl"] + sum(f["avail_bbl"] for f in feeds)))
        for p in pools
    ) + sum(f["avail_bbl"] for f in feeds if f["allow_bypass"])
    return lo, hi


def _parcel_sulfur_cap(profile: dict) -> float | None:
    for r in profile.get("rules") or ():
        if r.get("key") == "sulfur" and r.get("max") is not None:
            return float(r["max"])
    return None


def _elem_unit_objective_by_parcel(
    elem_props: list[dict],
    elem_costs: list[float],
    parcels: list[dict],
    profiles: list[dict],
    cfg: dict,
    objective: str,
    giveaway_spec: str = "sulfur",
) -> list[list[float]]:
    """Return `[n_parcels][n_elem]` unit objective coefficients (minimization-oriented) BEFORE pool transfer cost."""
    n_e = len(elem_props)
    obj = (objective or "min_cost").strip().lower()
    shrink_f = max(0.5, 1.0 - float(cfg.get("shrinkage_pct") or 0.0) / 100.0)
    out: list[list[float]] = []

    for j, pr in enumerate(parcels):
        if obj == "max_volume":
            out.append([-1.0] * n_e)
            continue

        if obj == "max_margin":
            sell_bbl = pr.get("sell_price_per_bbl")
            sell_mt = pr.get("sell_price_per_mt")
            row = []
            for e in range(n_e):
                sg = elem_props[e]["sg"]
                rev = 0.0
                if sell_bbl is not None:
                    rev = float(sell_bbl) * shrink_f
                elif sell_mt is not None:
                    api_v = elem_props[e].get("api")
                    bpm = blending.bbl_per_mt(api_v) if api_v is not None else blending.bbl_per_mt(blending.api_from_sg(sg))
                    rev = float(sell_mt) / bpm
                row.append(elem_costs[e] - rev)
            out.append(row)
            continue

        if obj in ("min_giveaway", "min_sulfur_giveaway"):
            key = giveaway_spec or "sulfur"
            s_cap = _parcel_sulfur_cap(profiles[j])
            # Tighter sulfur specs (e.g. 0.5% and 1.0% vs 3.5%) receive higher priority weight so low-S molecules go where needed
            wt = (1.0 / max(0.15, s_cap)) if s_cap is not None else 0.25
            row = []
            for e in range(n_e):
                p = elem_props[e]
                if key == "visc50" and p["visc50"] is not None:
                    v = p["visc50"]
                    val = blending._vbi_from_cst(v) if cfg.get("visc_basis") != "linear" else v
                    row.append(-val)
                else:
                    s = p["sulfur"] if p["sulfur"] is not None else 0.0
                    row.append(-wt * (s * p["sg"]))
            out.append(row)
            continue

        # Default: min_cost
        out.append([elem_costs[e] for e in range(n_e)])

    return out


def _score_evaluated(ev: dict, objective: str, desk_flows: dict | None = None) -> tuple[int, float]:
    """Return lexicographic score `(penalty_rank, primary_value)` where LOWER is strictly better."""
    if not ev or ev["summary"]["parcel_gross_bbl"] <= 1e-6:
        return (9999, 1e18)
    unfilled = sum(1 for pe in ev["parcels"] if pe["gross_bbl"] <= 1e-6)
    issues = len(ev["ledger_issues"]) + ev["off_spec_count"] + unfilled * 5
    obj = (objective or "min_cost").strip().lower()
    sm = ev["summary"]

    if obj == "max_volume":
        val = -float(sm["parcel_gross_bbl"])
    elif obj == "max_margin":
        if sm["total_margin"] is not None:
            val = -float(sm["total_margin"])
        elif sm["avg_cost_per_bbl"] is not None:
            val = float(sm["avg_cost_per_bbl"]) * float(sm["parcel_gross_bbl"])
        else:
            val = -float(sm["parcel_gross_bbl"])
    elif obj in ("min_giveaway", "min_sulfur_giveaway"):
        # Weighted sulfur utilization across parcels
        tot_s_score = 0.0
        for pe in ev["parcels"]:
            s_val = (pe.get("headline") or {}).get("sulfur")
            if s_val is not None:
                tot_s_score -= float(s_val) * float(pe["gross_bbl"] or 1.0)
        val = tot_s_score
    elif obj == "min_change" and desk_flows:
        dr = sum(
            abs(ev["flows"]["receipts"][i][l] - desk_flows["receipts"][i][l])
            for i in range(len(ev["flows"]["receipts"]))
            for l in range(len(ev["flows"]["receipts"][i]))
        )
        db = sum(
            abs(ev["flows"]["bypass"][i][j] - desk_flows["bypass"][i][j])
            for i in range(len(ev["flows"]["bypass"]))
            for j in range(len(ev["flows"]["bypass"][i]))
        )
        dd = sum(
            abs(ev["flows"]["draws"][l][j] - desk_flows["draws"][l][j])
            for l in range(len(ev["flows"]["draws"]))
            for j in range(len(ev["flows"]["draws"][l]))
        )
        val = dr + db + dd
    else:
        if sm["avg_cost_per_bbl"] is not None:
            val = float(sm["avg_cost_per_bbl"]) * float(sm["parcel_net_bbl"] or sm["parcel_gross_bbl"])
        else:
            val = float(sm["total_transfer_cost"])

    return (issues, val)


def _solve_alpha_fixed_lp(
    plan: dict,
    alphas: list[list[float]],
    spec_rows_by_parcel: list[list[dict]],
    c_by_parcel: list[list[float]],
    objective: str,
    vol_bounds: list[tuple[float, float | None]],
    desk_flows: dict | None = None,
) -> dict | None:
    """Exact LP in `(x[i][l], z[i][j])` when 2D pool draw fractions `alphas[l][j] = y[l][j] / V[l]` are fixed."""
    feeds = plan["feeds"]
    pools = plan["pools"]
    parcels = plan["parcels"]
    n_f = len(feeds)
    n_p = len(pools)
    n_j = len(parcels)

    def idx_x(i: int, l: int) -> int:
        return i * n_p + l

    def idx_z(i: int, j: int) -> int:
        return n_f * n_p + i * n_j + j

    base_vars = n_f * n_p + n_f * n_j
    is_l1 = (objective == "min_change" and desk_flows is not None)
    n_vars = base_vars * 2 if is_l1 else base_vars

    use_xfer = objective in ("min_cost", "max_margin")
    c = [0.0] * n_vars
    if is_l1:
        for k in range(base_vars):
            c[base_vars + k] = 1.0
    else:
        for i in range(n_f):
            for l in range(n_p):
                xfer = pools[l]["transfer_cost_per_bbl"] if use_xfer else 0.0
                c[idx_x(i, l)] = sum(alphas[l][j] * (c_by_parcel[j][i] + xfer) for j in range(n_j))
            for j in range(n_j):
                c[idx_z(i, j)] = c_by_parcel[j][i]

    bounds: list[tuple[float, float | None]] = [(0.0, None)] * n_vars
    for i, f in enumerate(feeds):
        for l, p in enumerate(pools):
            if not _feed_allowed_in_pool(f, p):
                bounds[idx_x(i, l)] = (0.0, 0.0)
            else:
                cap = f["avail_bbl"]
                if p["gross_safe_fill"] is not None:
                    cap = min(cap, max(0.0, p["gross_safe_fill"] - p["opening_bbl"]))
                bounds[idx_x(i, l)] = (0.0, cap)
        for j in range(n_j):
            bounds[idx_z(i, j)] = (0.0, f["avail_bbl"] if f["allow_bypass"] else 0.0)

    a_ub: list[list[float]] = []
    b_ub: list[float] = []
    a_eq: list[list[float]] = []
    b_eq: list[float] = []

    # 1. Single-ledger feed availability & minimum usage across all pools & all parcel bypasses
    for i, f in enumerate(feeds):
        row = [0.0] * n_vars
        for l in range(n_p):
            row[idx_x(i, l)] = 1.0
        for j in range(n_j):
            row[idx_z(i, j)] = 1.0
        a_ub.append(row)
        b_ub.append(f["avail_bbl"])
        if f["min_use_bbl"] > 1e-6:
            a_ub.append([-v for v in row])
            b_ub.append(-f["min_use_bbl"])

    # 2. Pool safe fill, drain floor, and total min/max draw bounds
    for l, p in enumerate(pools):
        for j, pr in enumerate(parcels):
            if alphas[l][j] > 1e-9 and not _pool_allowed_in_parcel(p, pr):
                return None
        al_tot = sum(alphas[l])
        if al_tot > 1.0 + 1e-9:
            return None

        if p["gross_safe_fill"] is not None:
            row = [0.0] * n_vars
            for i in range(n_f):
                row[idx_x(i, l)] = 1.0
            a_ub.append(row)
            b_ub.append(max(0.0, p["gross_safe_fill"] - p["opening_bbl"]))

        if al_tot > 1e-9 and p["drain_floor_bbl"] > 1e-6:
            if 1.0 - al_tot <= 1e-9:
                return None
            row = [0.0] * n_vars
            for i in range(n_f):
                row[idx_x(i, l)] = -(1.0 - al_tot)
            a_ub.append(row)
            b_ub.append((1.0 - al_tot) * p["opening_bbl"] - p["drain_floor_bbl"])

        if p["min_draw_bbl"] > 1e-6:
            if al_tot <= 1e-9:
                return None
            row = [0.0] * n_vars
            for i in range(n_f):
                row[idx_x(i, l)] = -al_tot
            a_ub.append(row)
            b_ub.append(al_tot * p["opening_bbl"] - p["min_draw_bbl"])

        if p["max_draw_bbl"] is not None and al_tot > 1e-9:
            row = [0.0] * n_vars
            for i in range(n_f):
                row[idx_x(i, l)] = al_tot
            a_ub.append(row)
            b_ub.append(p["max_draw_bbl"] - al_tot * p["opening_bbl"])

    # 3. Per-parcel volume balances & spec constraints
    for j in range(n_j):
        vol_lo, vol_hi = vol_bounds[j]
        heel_to_j = sum(alphas[l][j] * pools[l]["opening_bbl"] for l in range(n_p))
        v_row = [0.0] * n_vars
        for i in range(n_f):
            for l in range(n_p):
                v_row[idx_x(i, l)] = alphas[l][j]
            v_row[idx_z(i, j)] = 1.0

        if vol_hi is not None and abs(vol_hi - vol_lo) <= 1e-6:
            a_eq.append(v_row)
            b_eq.append(vol_lo - heel_to_j)
        else:
            if vol_lo > 1e-6:
                a_ub.append([-v for v in v_row])
                b_ub.append(-(vol_lo - heel_to_j))
            if vol_hi is not None:
                a_ub.append(v_row)
                b_ub.append(vol_hi - heel_to_j)

        for sr in spec_rows_by_parcel[j]:
            if sr.get("is_soft"):
                continue
            coeffs = sr["coeffs"]
            rhs = -sum(alphas[l][j] * pools[l]["opening_bbl"] * coeffs[n_f + l] for l in range(n_p))
            row = [0.0] * n_vars
            for i in range(n_f):
                for l in range(n_p):
                    row[idx_x(i, l)] = alphas[l][j] * coeffs[i]
                row[idx_z(i, j)] = coeffs[i]
            a_ub.append(row)
            b_ub.append(rhs)

    # 4. L1 minimal-change constraints
    if is_l1 and desk_flows is not None:
        for i in range(n_f):
            for l in range(n_p):
                k = idx_x(i, l)
                t_val = desk_flows["receipts"][i][l]
                r1 = [0.0] * n_vars
                r1[k] = 1.0
                r1[base_vars + k] = -1.0
                a_ub.append(r1)
                b_ub.append(t_val)
                r2 = [0.0] * n_vars
                r2[k] = -1.0
                r2[base_vars + k] = -1.0
                a_ub.append(r2)
                b_ub.append(-t_val)
            for j in range(n_j):
                kz = idx_z(i, j)
                tz = desk_flows["bypass"][i][j]
                r1 = [0.0] * n_vars
                r1[kz] = 1.0
                r1[base_vars + kz] = -1.0
                a_ub.append(r1)
                b_ub.append(tz)
                r2 = [0.0] * n_vars
                r2[kz] = -1.0
                r2[base_vars + kz] = -1.0
                a_ub.append(r2)
                b_ub.append(-tz)

    sol = blending.solve_linear_program(c, a_ub, b_ub, a_eq, b_eq, bounds)
    if sol.get("status") != "optimal" or sol.get("x") is None:
        return None
    xv = sol["x"]
    rec = [[max(0.0, xv[idx_x(i, l)]) for l in range(n_p)] for i in range(n_f)]
    byp = [[max(0.0, xv[idx_z(i, j)]) for j in range(n_j)] for i in range(n_f)]
    drw = [
        [
            max(0.0, alphas[l][j] * (pools[l]["opening_bbl"] + sum(rec[i][l] for i in range(n_f))))
            for j in range(n_j)
        ]
        for l in range(n_p)
    ]
    return {"receipts": rec, "bypass": byp, "draws": drw}


def _solve_draws_given_receipts_lp(
    plan: dict,
    receipts: list[list[float]],
    spec_rows_by_parcel: list[list[dict]],
    c_by_parcel: list[list[float]],
    objective: str,
    vol_bounds: list[tuple[float, float | None]],
) -> dict | None:
    """Exact LP in `(y[l][j], z[i][j])` across all outgoing parcels when receipts `x[i][l]` are fixed."""
    feeds = plan["feeds"]
    pools = plan["pools"]
    parcels = plan["parcels"]
    n_f = len(feeds)
    n_p = len(pools)
    n_j = len(parcels)

    pool_vol = [pools[l]["opening_bbl"] + sum(receipts[i][l] for i in range(n_f)) for l in range(n_p)]
    use_xfer = objective in ("min_cost", "max_margin")

    def idx_y(l: int, j: int) -> int:
        return l * n_j + j

    def idx_z(i: int, j: int) -> int:
        return n_p * n_j + i * n_j + j

    n_vars = n_p * n_j + n_f * n_j
    c = [0.0] * n_vars
    for l in range(n_p):
        vl = pool_vol[l]
        xfer = pools[l]["transfer_cost_per_bbl"] if use_xfer else 0.0
        for j in range(n_j):
            if vl > 1e-9:
                num = pools[l]["opening_bbl"] * c_by_parcel[j][n_f + l] + sum(
                    receipts[i][l] * c_by_parcel[j][i] for i in range(n_f)
                )
                c[idx_y(l, j)] = num / vl + xfer
    for i in range(n_f):
        for j in range(n_j):
            c[idx_z(i, j)] = c_by_parcel[j][i]

    bounds: list[tuple[float, float | None]] = [(0.0, None)] * n_vars
    a_ub: list[list[float]] = []
    b_ub: list[float] = []
    a_eq: list[list[float]] = []
    b_eq: list[float] = []

    # Pool total draw caps across all parcels j
    for l, p in enumerate(pools):
        drawable = max(0.0, pool_vol[l] - p["drain_floor_bbl"])
        hi_tot = min(drawable, p["max_draw_bbl"]) if p["max_draw_bbl"] is not None else drawable
        lo_tot = p["min_draw_bbl"]
        if lo_tot > hi_tot + 1e-5:
            return None
        row = [0.0] * n_vars
        for j, pr in enumerate(parcels):
            if not _pool_allowed_in_parcel(p, pr) or pool_vol[l] <= 1e-9:
                bounds[idx_y(l, j)] = (0.0, 0.0)
            else:
                bounds[idx_y(l, j)] = (0.0, hi_tot)
            row[idx_y(l, j)] = 1.0
        a_ub.append(row)
        b_ub.append(hi_tot)
        if lo_tot > 1e-6:
            a_ub.append([-v for v in row])
            b_ub.append(-lo_tot)

    # Feed remaining bypass caps across all parcels j
    for i, f in enumerate(feeds):
        used_rec = sum(receipts[i])
        if used_rec > f["avail_bbl"] + 1e-4:
            return None
        rem = max(0.0, f["avail_bbl"] - used_rec)
        min_z = max(0.0, f["min_use_bbl"] - used_rec)
        hi_z = rem if f["allow_bypass"] else 0.0
        if min_z > hi_z + 1e-5:
            return None
        row = [0.0] * n_vars
        for j in range(n_j):
            bounds[idx_z(i, j)] = (0.0, hi_z)
            row[idx_z(i, j)] = 1.0
        if hi_z > 0.0:
            a_ub.append(row)
            b_ub.append(hi_z)
        if min_z > 1e-6:
            a_ub.append([-v for v in row])
            b_ub.append(-min_z)

    # Per-parcel volume balances & blended spec constraints
    for j in range(n_j):
        vol_lo, vol_hi = vol_bounds[j]
        v_row = [0.0] * n_vars
        for l in range(n_p):
            v_row[idx_y(l, j)] = 1.0
        for i in range(n_f):
            v_row[idx_z(i, j)] = 1.0

        if vol_hi is not None and abs(vol_hi - vol_lo) <= 1e-6:
            a_eq.append(v_row)
            b_eq.append(vol_lo)
        else:
            if vol_lo > 1e-6:
                a_ub.append([-v for v in v_row])
                b_ub.append(-vol_lo)
            if vol_hi is not None:
                a_ub.append(v_row)
                b_ub.append(vol_hi)

        for sr in spec_rows_by_parcel[j]:
            if sr.get("is_soft"):
                continue
            coeffs = sr["coeffs"]
            row = [0.0] * n_vars
            for l in range(n_p):
                vl = pool_vol[l]
                if vl > 1e-9:
                    row[idx_y(l, j)] = (
                        pools[l]["opening_bbl"] * coeffs[n_f + l]
                        + sum(receipts[i][l] * coeffs[i] for i in range(n_f))
                    ) / vl
            for i in range(n_f):
                row[idx_z(i, j)] = coeffs[i]
            a_ub.append(row)
            b_ub.append(0.0)

    sol = blending.solve_linear_program(c, a_ub, b_ub, a_eq, b_eq, bounds)
    if sol.get("status") != "optimal" or sol.get("x") is None:
        return None
    xv = sol["x"]
    return {
        "receipts": [list(r) for r in receipts],
        "draws": [[max(0.0, xv[idx_y(l, j)]) for j in range(n_j)] for l in range(n_p)],
        "bypass": [[max(0.0, xv[idx_z(i, j)]) for j in range(n_j)] for i in range(n_f)],
    }


def _solve_joint_slp_step(
    plan: dict,
    cur_flows: dict,
    spec_rows_by_parcel: list[list[dict]],
    c_by_parcel: list[list[float]],
    objective: str,
    vol_bounds: list[tuple[float, float | None]],
    trust_alpha: float = 0.12,
) -> list[dict]:
    """First-order Trust-Region SLP step (§3.1) jointly varying `x[i][l]`, `alpha[l][j]`, and `z[i][j]`."""
    feeds = plan["feeds"]
    pools = plan["pools"]
    parcels = plan["parcels"]
    n_f = len(feeds)
    n_p = len(pools)
    n_j = len(parcels)

    rec0 = cur_flows["receipts"]
    drw0 = cur_flows["draws"]
    v0 = [pools[l]["opening_bbl"] + sum(rec0[i][l] for i in range(n_f)) for l in range(n_p)]
    al0 = [
        [(drw0[l][j] / v0[l]) if v0[l] > 1e-9 else 0.0 for j in range(n_j)]
        for l in range(n_p)
    ]

    def idx_x(i: int, l: int) -> int:
        return i * n_p + l

    def idx_z(i: int, j: int) -> int:
        return n_f * n_p + i * n_j + j

    def idx_a(l: int, j: int) -> int:
        return n_f * n_p + n_f * n_j + l * n_j + j

    n_vars = n_f * n_p + n_f * n_j + n_p * n_j
    use_xfer = objective in ("min_cost", "max_margin")

    c = [0.0] * n_vars
    for l in range(n_p):
        xfer = pools[l]["transfer_cost_per_bbl"] if use_xfer else 0.0
        for j in range(n_j):
            a_coeff = pools[l]["opening_bbl"] * (c_by_parcel[j][n_f + l] + xfer)
            for i in range(n_f):
                c[idx_x(i, l)] += al0[l][j] * (c_by_parcel[j][i] + xfer)
                a_coeff += rec0[i][l] * (c_by_parcel[j][i] + xfer)
            c[idx_a(l, j)] = a_coeff
    for i in range(n_f):
        for j in range(n_j):
            c[idx_z(i, j)] = c_by_parcel[j][i]

    bounds: list[tuple[float, float | None]] = [(0.0, None)] * n_vars
    for i, f in enumerate(feeds):
        for l, p in enumerate(pools):
            if not _feed_allowed_in_pool(f, p):
                bounds[idx_x(i, l)] = (0.0, 0.0)
            else:
                cap = f["avail_bbl"]
                if p["gross_safe_fill"] is not None:
                    cap = min(cap, max(0.0, p["gross_safe_fill"] - p["opening_bbl"]))
                bounds[idx_x(i, l)] = (0.0, cap)
        for j in range(n_j):
            bounds[idx_z(i, j)] = (0.0, f["avail_bbl"] if f["allow_bypass"] else 0.0)
    for l, p in enumerate(pools):
        for j, pr in enumerate(parcels):
            if not _pool_allowed_in_parcel(p, pr):
                bounds[idx_a(l, j)] = (0.0, 0.0)
            else:
                bounds[idx_a(l, j)] = (max(0.0, al0[l][j] - trust_alpha), min(1.0, al0[l][j] + trust_alpha))

    a_ub: list[list[float]] = []
    b_ub: list[float] = []
    a_eq: list[list[float]] = []
    b_eq: list[float] = []

    # Feed bounds
    for i, f in enumerate(feeds):
        row = [0.0] * n_vars
        for l in range(n_p):
            row[idx_x(i, l)] = 1.0
        for j in range(n_j):
            row[idx_z(i, j)] = 1.0
        a_ub.append(row)
        b_ub.append(f["avail_bbl"])
        if f["min_use_bbl"] > 1e-6:
            a_ub.append([-v for v in row])
            b_ub.append(-f["min_use_bbl"])

    # Pool simplex cap sum_j alpha_{l,j} <= 1, safe fill, linearized drain floor, and total min/max draw
    for l, p in enumerate(pools):
        a_sum_row = [0.0] * n_vars
        for j in range(n_j):
            a_sum_row[idx_a(l, j)] = 1.0
        a_ub.append(a_sum_row)
        b_ub.append(1.0)

        if p["gross_safe_fill"] is not None:
            row = [0.0] * n_vars
            for i in range(n_f):
                row[idx_x(i, l)] = 1.0
            a_ub.append(row)
            b_ub.append(max(0.0, p["gross_safe_fill"] - p["opening_bbl"]))

        al_tot0 = sum(al0[l])
        sum_x0 = sum(rec0[i][l] for i in range(n_f))
        const_y_tot = -al_tot0 * sum_x0

        if p["drain_floor_bbl"] > 1e-6:
            row = [0.0] * n_vars
            for i in range(n_f):
                row[idx_x(i, l)] = al_tot0 - 1.0
            for j in range(n_j):
                row[idx_a(l, j)] = v0[l]
            a_ub.append(row)
            b_ub.append(p["opening_bbl"] - p["drain_floor_bbl"] - const_y_tot)

        if p["min_draw_bbl"] > 1e-6:
            row = [0.0] * n_vars
            for i in range(n_f):
                row[idx_x(i, l)] = -al_tot0
            for j in range(n_j):
                row[idx_a(l, j)] = -v0[l]
            a_ub.append(row)
            b_ub.append(const_y_tot - p["min_draw_bbl"])

        if p["max_draw_bbl"] is not None:
            row = [0.0] * n_vars
            for i in range(n_f):
                row[idx_x(i, l)] = al_tot0
            for j in range(n_j):
                row[idx_a(l, j)] = v0[l]
            a_ub.append(row)
            b_ub.append(p["max_draw_bbl"] - const_y_tot)

    # Per-parcel linearized volume balance & spec constraints
    for j in range(n_j):
        vol_lo, vol_hi = vol_bounds[j]
        const_tot_j = -sum(al0[l][j] * sum(rec0[i][l] for i in range(n_f)) for l in range(n_p))
        v_row = [0.0] * n_vars
        for i in range(n_f):
            for l in range(n_p):
                v_row[idx_x(i, l)] = al0[l][j]
            v_row[idx_z(i, j)] = 1.0
        for l in range(n_p):
            v_row[idx_a(l, j)] = v0[l]

        if vol_hi is not None and abs(vol_hi - vol_lo) <= 1e-6:
            a_eq.append(v_row)
            b_eq.append(vol_lo - const_tot_j)
        else:
            if vol_lo > 1e-6:
                a_ub.append([-v for v in v_row])
                b_ub.append(-(vol_lo - const_tot_j))
            if vol_hi is not None:
                a_ub.append(v_row)
                b_ub.append(vol_hi - const_tot_j)

        for sr in spec_rows_by_parcel[j]:
            if sr.get("is_soft"):
                continue
            coeffs = sr["coeffs"]
            row = [0.0] * n_vars
            const_s = 0.0
            for l in range(n_p):
                a_c = pools[l]["opening_bbl"] * coeffs[n_f + l]
                for i in range(n_f):
                    row[idx_x(i, l)] = al0[l][j] * coeffs[i]
                    a_c += rec0[i][l] * coeffs[i]
                    const_s -= al0[l][j] * rec0[i][l] * coeffs[i]
                row[idx_a(l, j)] = a_c
            for i in range(n_f):
                row[idx_z(i, j)] = coeffs[i]
            a_ub.append(row)
            b_ub.append(-const_s)

    sol = blending.solve_linear_program(c, a_ub, b_ub, a_eq, b_eq, bounds)
    if sol.get("status") != "optimal" or sol.get("x") is None:
        return []
    xv = sol["x"]

    new_al: list[list[float]] = []
    for l in range(n_p):
        raw_row = [max(0.0, xv[idx_a(l, j)]) for j in range(n_j)]
        s = sum(raw_row)
        if s > 0.999:
            raw_row = [v * 0.999 / s for v in raw_row]
        new_al.append(raw_row)

    new_rec = [[max(0.0, xv[idx_x(i, l)]) for l in range(n_p)] for i in range(n_f)]

    # Project onto exact mass-balance feasible points via both Step A (fixed new_al) and Step B (fixed new_rec)
    out: list[dict] = []
    cand_a = _solve_alpha_fixed_lp(plan, new_al, spec_rows_by_parcel, c_by_parcel, objective, vol_bounds)
    if cand_a:
        out.append(cand_a)
    cand_b = _solve_draws_given_receipts_lp(plan, new_rec, spec_rows_by_parcel, c_by_parcel, objective, vol_bounds)
    if cand_b:
        out.append(cand_b)
    return out


def _solve_pooling_relaxation_bound(
    plan: dict,
    spec_rows_by_parcel: list[list[dict]],
    c_by_parcel: list[list[float]],
    objective: str,
    vol_bounds: list[tuple[float, float | None]],
) -> tuple[float | None, dict | None]:
    """Disaggregated PQ/RLT super-pool LP relaxation across all pools and all outgoing parcels (§3.3–3.4).

    Returns `(relax_bound_value, hint_dict)` where `hint_dict` provides primal-extracted `receipts`
    and `alphas` seeds to warm-start the biconvex/SLP multi-parcel solver!
    """
    if objective not in ("min_cost", "max_margin", "max_volume"):
        return None, None
    feeds = plan["feeds"]
    pools = plan["pools"]
    parcels = plan["parcels"]
    n_f = len(feeds)
    n_p = len(pools)
    n_j = len(parcels)

    # Variables:
    #   x[i, l]       : n_f * n_p
    #   u[i, l, j]    : n_f * n_p * n_j
    #   h[l, j]       : n_p * n_j
    #   z[i, j]       : n_f * n_j
    off_u = n_f * n_p
    off_h = off_u + n_f * n_p * n_j
    off_z = off_h + n_p * n_j
    n_vars = off_z + n_f * n_j

    def idx_x(i: int, l: int) -> int:
        return i * n_p + l

    def idx_u(i: int, l: int, j: int) -> int:
        return off_u + (i * n_p + l) * n_j + j

    def idx_h(l: int, j: int) -> int:
        return off_h + l * n_j + j

    def idx_z(i: int, j: int) -> int:
        return off_z + i * n_j + j

    use_xfer = objective in ("min_cost", "max_margin")
    c = [0.0] * n_vars
    for l in range(n_p):
        xfer = pools[l]["transfer_cost_per_bbl"] if use_xfer else 0.0
        for j in range(n_j):
            c[idx_h(l, j)] = c_by_parcel[j][n_f + l] + xfer
            for i in range(n_f):
                c[idx_u(i, l, j)] = c_by_parcel[j][i] + xfer
    for i in range(n_f):
        for j in range(n_j):
            c[idx_z(i, j)] = c_by_parcel[j][i]

    # Tightest valid upper bound on pool draw fraction alpha_l <= (V_l^max - F_l) / V_l^max
    total_feed_avail = sum(f["avail_bbl"] for f in feeds)
    alpha_bar: list[float] = []
    for p in pools:
        v_max = p["opening_bbl"] + total_feed_avail
        if p["gross_safe_fill"] is not None:
            v_max = min(v_max, p["gross_safe_fill"])
        ab = max(0.0, min(1.0, (v_max - p["drain_floor_bbl"]) / max(v_max, 1e-9))) if v_max > 1e-9 else 0.0
        alpha_bar.append(ab)

    bounds: list[tuple[float, float | None]] = [(0.0, None)] * n_vars
    for i, f in enumerate(feeds):
        for l, p in enumerate(pools):
            allowed_fp = _feed_allowed_in_pool(f, p)
            cap = f["avail_bbl"]
            if p["gross_safe_fill"] is not None:
                cap = min(cap, max(0.0, p["gross_safe_fill"] - p["opening_bbl"]))
            bounds[idx_x(i, l)] = (0.0, cap if allowed_fp else 0.0)
            for j, pr in enumerate(parcels):
                ok = allowed_fp and _pool_allowed_in_parcel(p, pr)
                bounds[idx_u(i, l, j)] = (0.0, cap * alpha_bar[l] if ok else 0.0)
        for j in range(n_j):
            bounds[idx_z(i, j)] = (0.0, f["avail_bbl"] if f["allow_bypass"] else 0.0)

    for l, p in enumerate(pools):
        for j, pr in enumerate(parcels):
            ok = _pool_allowed_in_parcel(p, pr)
            bounds[idx_h(l, j)] = (0.0, p["opening_bbl"] * alpha_bar[l] if ok else 0.0)

    a_ub: list[list[float]] = []
    b_ub: list[float] = []
    a_eq: list[list[float]] = []
    b_eq: list[float] = []

    # sum_j u_{i,l,j} <= alpha_bar_l * x_{i,l}
    for i in range(n_f):
        for l in range(n_p):
            row = [0.0] * n_vars
            for j in range(n_j):
                row[idx_u(i, l, j)] = 1.0
            row[idx_x(i, l)] = -alpha_bar[l]
            a_ub.append(row)
            b_ub.append(0.0)

    # sum_j h_{l,j} <= alpha_bar_l * H_l
    for l, p in enumerate(pools):
        row = [0.0] * n_vars
        for j in range(n_j):
            row[idx_h(l, j)] = 1.0
        a_ub.append(row)
        b_ub.append(alpha_bar[l] * p["opening_bbl"])

    # Feed availability & min use
    for i, f in enumerate(feeds):
        row = [0.0] * n_vars
        for l in range(n_p):
            row[idx_x(i, l)] = 1.0
        for j in range(n_j):
            row[idx_z(i, j)] = 1.0
        a_ub.append(row)
        b_ub.append(f["avail_bbl"])
        if f["min_use_bbl"] > 1e-6:
            a_ub.append([-v for v in row])
            b_ub.append(-f["min_use_bbl"])

    # Pool safe fill, drain floor, and min/max total draw
    for l, p in enumerate(pools):
        if p["gross_safe_fill"] is not None:
            row = [0.0] * n_vars
            for i in range(n_f):
                row[idx_x(i, l)] = 1.0
            a_ub.append(row)
            b_ub.append(max(0.0, p["gross_safe_fill"] - p["opening_bbl"]))

        if p["drain_floor_bbl"] > 1e-6:
            row = [0.0] * n_vars
            for j in range(n_j):
                row[idx_h(l, j)] = 1.0
                for i in range(n_f):
                    row[idx_u(i, l, j)] = 1.0
            for i in range(n_f):
                row[idx_x(i, l)] = -1.0
            a_ub.append(row)
            b_ub.append(p["opening_bbl"] - p["drain_floor_bbl"])

        if p["min_draw_bbl"] > 1e-6:
            row = [0.0] * n_vars
            for j in range(n_j):
                row[idx_h(l, j)] = -1.0
                for i in range(n_f):
                    row[idx_u(i, l, j)] = -1.0
            a_ub.append(row)
            b_ub.append(-p["min_draw_bbl"])

        if p["max_draw_bbl"] is not None:
            row = [0.0] * n_vars
            for j in range(n_j):
                row[idx_h(l, j)] = 1.0
                for i in range(n_f):
                    row[idx_u(i, l, j)] = 1.0
            a_ub.append(row)
            b_ub.append(p["max_draw_bbl"])

    # Per-parcel volume balances & spec constraints
    for j in range(n_j):
        vol_lo, vol_hi = vol_bounds[j]
        v_row = [0.0] * n_vars
        for l in range(n_p):
            v_row[idx_h(l, j)] = 1.0
            for i in range(n_f):
                v_row[idx_u(i, l, j)] = 1.0
        for i in range(n_f):
            v_row[idx_z(i, j)] = 1.0

        if vol_hi is not None and abs(vol_hi - vol_lo) <= 1e-6:
            a_eq.append(v_row)
            b_eq.append(vol_lo)
        else:
            if vol_lo > 1e-6:
                a_ub.append([-v for v in v_row])
                b_ub.append(-vol_lo)
            if vol_hi is not None:
                a_ub.append(v_row)
                b_ub.append(vol_hi)

        for sr in spec_rows_by_parcel[j]:
            if sr.get("is_soft"):
                continue
            coeffs = sr["coeffs"]
            row = [0.0] * n_vars
            for l in range(n_p):
                row[idx_h(l, j)] = coeffs[n_f + l]
                for i in range(n_f):
                    row[idx_u(i, l, j)] = coeffs[i]
            for i in range(n_f):
                row[idx_z(i, j)] = coeffs[i]
            a_ub.append(row)
            b_ub.append(0.0)

    sol = blending.solve_linear_program(c, a_ub, b_ub, a_eq, b_eq, bounds)
    if sol.get("status") != "optimal" or sol.get("fun") is None or sol.get("x") is None:
        return None, None

    xv = sol["x"]
    rel_rec = [[max(0.0, xv[idx_x(i, l)]) for l in range(n_p)] for i in range(n_f)]
    rel_al: list[list[float]] = []
    for l, p in enumerate(pools):
        vl = p["opening_bbl"] + sum(rel_rec[i][l] for i in range(n_f))
        row_al = []
        for j in range(n_j):
            ylj = xv[idx_h(l, j)] + sum(xv[idx_u(i, l, j)] for i in range(n_f))
            row_al.append(max(0.0, min(0.99, ylj / vl)) if vl > 1e-6 else 0.0)
        s = sum(row_al)
        if s > 0.995:
            row_al = [v * 0.995 / s for v in row_al]
        rel_al.append(row_al)

    return float(sol["fun"]), {"receipts": rel_rec, "alphas": rel_al}


def _direct_benchmark(
    plan: dict,
    elem_props: list[dict],
    elem_costs: list[float],
    spec_rows_by_parcel: list[list[dict]],
    c_by_parcel: list[list[float]],
    vol_bounds: list[tuple[float, float | None]],
) -> dict | None:
    """Multi-parcel direct-blending benchmark LP (splitting supplies + drawable heels directly onto all K parcels)."""
    feeds = plan["feeds"]
    pools = plan["pools"]
    parcels = plan["parcels"]
    cfg = plan["model_config"]
    n_f = len(feeds)
    n_p = len(pools)
    n_e = n_f + n_p
    n_j = len(parcels)
    if n_e == 0 or n_j == 0:
        return None

    # Variables: w[e, j] = barrels of elementary source e sent directly to parcel j
    def idx_w(e: int, j: int) -> int:
        return e * n_j + j

    n_vars = n_e * n_j
    c = [0.0] * n_vars
    for e in range(n_e):
        for j in range(n_j):
            c[idx_w(e, j)] = c_by_parcel[j][e]

    elem_avail = [f["avail_bbl"] for f in feeds] + [
        max(0.0, p["opening_bbl"] - p["drain_floor_bbl"]) for p in pools
    ]
    elem_min = [f["min_use_bbl"] for f in feeds] + [0.0] * n_p

    bounds: list[tuple[float, float | None]] = [(0.0, elem_avail[e // n_j]) for e in range(n_vars)]
    a_ub: list[list[float]] = []
    b_ub: list[float] = []
    a_eq: list[list[float]] = []
    b_eq: list[float] = []

    for e in range(n_e):
        row = [0.0] * n_vars
        for j in range(n_j):
            row[idx_w(e, j)] = 1.0
        a_ub.append(row)
        b_ub.append(elem_avail[e])
        if elem_min[e] > 1e-6:
            a_ub.append([-v for v in row])
            b_ub.append(-elem_min[e])

    for j in range(n_j):
        vol_lo, vol_hi = vol_bounds[j]
        v_row = [0.0] * n_vars
        for e in range(n_e):
            v_row[idx_w(e, j)] = 1.0
        if vol_hi is not None and abs(vol_hi - vol_lo) <= 1e-6:
            a_eq.append(v_row)
            b_eq.append(vol_lo)
        else:
            if vol_lo > 1e-6:
                a_ub.append([-v for v in v_row])
                b_ub.append(-vol_lo)
            if vol_hi is not None:
                a_ub.append(v_row)
                b_ub.append(vol_hi)

        for sr in spec_rows_by_parcel[j]:
            if sr.get("is_soft"):
                continue
            coeffs = sr["coeffs"]
            row = [0.0] * n_vars
            for e in range(n_e):
                row[idx_w(e, j)] = coeffs[e]
            a_ub.append(row)
            b_ub.append(0.0)

    sol = blending.solve_linear_program(c, a_ub, b_ub, a_eq, b_eq, bounds)
    if sol.get("status") != "optimal" or sol.get("x") is None:
        return {
            "feasible": False,
            "status": sol.get("status") or "infeasible",
            "parcel_gross_bbl": 0.0,
            "parcel_net_bbl": 0.0,
            "avg_cost_per_bbl": None,
            "margin_per_bbl": None,
            "total_margin": None,
            "headline": {},
            "parcels": [],
            "off_spec_count": 0,
        }

    xv = sol["x"]
    tot_gross = 0.0
    tot_net = 0.0
    cost_num = 0.0
    cost_den = 0.0
    margin_sum = 0.0
    margin_den = 0.0
    any_margin = False
    off_tot = 0
    direct_parcels: list[dict] = []

    for j, pr in enumerate(parcels):
        comps_j: list[dict] = []
        for i, f in enumerate(feeds):
            v = xv[idx_w(i, j)]
            if v > 1e-4:
                comps_j.append({
                    "source_kind": f["source_kind"],
                    "label": f["label"],
                    "volume_bbl": v,
                    "input_qty": v,
                    "input_unit": "BBL",
                    "cost_per_bbl": f["cost_per_bbl"],
                    "specs": copy.deepcopy(f["specs"]),
                })
        for l, p in enumerate(pools):
            v = xv[idx_w(n_f + l, j)]
            if v > 1e-4:
                comps_j.append({
                    "source_kind": "TANK",
                    "label": f"{p['label']} Opening Stock",
                    "volume_bbl": v,
                    "input_qty": v,
                    "input_unit": "BBL",
                    "cost_per_bbl": p["opening_cost_per_bbl"],
                    "specs": copy.deepcopy(p["opening_specs"]),
                })

        pred_j = None
        if comps_j:
            p_cfg = pr.get("model_config") or cfg
            sell_bbl = pr["sell_price_per_bbl"]
            if sell_bbl is None and pr["sell_price_per_mt"] is not None:
                prelim = blending.predict_blend(
                    comps_j, model_config=p_cfg, spec_profile=pr["spec_profile"], custom_limits=pr["custom_limits"], blend_mode="inline_out"
                )
                sell_bbl = _effective_sell_price_bbl(pr, prelim)
            pred_j = blending.predict_blend(
                comps_j,
                model_config=p_cfg,
                spec_profile=pr["spec_profile"],
                custom_limits=pr["custom_limits"],
                blend_mode="inline_out",
                sell_price_per_bbl=sell_bbl,
                delivery_temp_f=pr["delivery_temp_f"],
                econ_sliders=pr["econ_sliders"],
            )

        g_j = sum(c_it["volume_bbl"] for c_it in comps_j)
        n_j_vol = float(pred_j["total_bbl"]) if pred_j else 0.0
        tot_gross += g_j
        tot_net += n_j_vol
        ev_obj = (pred_j.get("evaluation") or {}) if pred_j else {}
        off_j = len(ev_obj.get("breaches") or [])
        off_tot += off_j
        econ = (pred_j.get("economics") or {}) if pred_j else {}
        wt = n_j_vol if n_j_vol > 1e-6 else g_j
        if econ.get("avg_cost_per_bbl") is not None and wt > 1e-6:
            cost_num += float(econ["avg_cost_per_bbl"]) * wt
            cost_den += wt
        if econ.get("margin_total_usd") is not None:
            any_margin = True
            margin_sum += float(econ["margin_total_usd"])
            if wt > 1e-6:
                margin_den += wt
        direct_parcels.append({
            "id": pr["id"],
            "name": pr["name"],
            "feasible": (off_j == 0) and (g_j > 1e-6),
            "gross_bbl": round(g_j, 2),
            "headline": pred_j["headline"] if pred_j else {},
            "avg_cost_per_bbl": econ.get("avg_cost_per_bbl"),
            "margin_per_bbl": econ.get("margin_per_bbl"),
            "total_margin": econ.get("margin_total_usd"),
        })

    return {
        "feasible": off_tot == 0 and all(dp["gross_bbl"] > 1e-6 for dp in direct_parcels),
        "status": "optimal",
        "parcel_gross_bbl": round(tot_gross, 2),
        "parcel_net_bbl": round(tot_net, 2),
        "avg_cost_per_bbl": round(cost_num / cost_den, 4) if cost_den > 1e-6 else None,
        "margin_per_bbl": round(margin_sum / margin_den, 4) if (any_margin and margin_den > 1e-6) else None,
        "total_margin": round(margin_sum, 2) if any_margin else None,
        "headline": direct_parcels[0]["headline"] if direct_parcels else {},
        "parcels": direct_parcels,
        "off_spec_count": off_tot,
    }


def _tier_specialized_receipt_seeds(plan: dict, elem_props: list[dict]) -> list[list[list[float]]]:
    """Build physically motivated receipt partitions (Low-S/Mid-S/High-S and Low-Visc/High-Visc tank tiers)."""
    feeds = plan["feeds"]
    pools = plan["pools"]
    n_f = len(feeds)
    n_p = len(pools)
    if n_f == 0 or n_p == 0:
        return []

    seeds: list[list[list[float]]] = []
    for key_fn in (
        lambda idx_e: float(elem_props[idx_e].get("sulfur") if elem_props[idx_e].get("sulfur") is not None else 1.0),
        lambda idx_e: float(elem_props[idx_e].get("visc50") if elem_props[idx_e].get("visc50") is not None else 100.0),
    ):
        # Order pools by opening property (or pool index when empty)
        pool_order = sorted(
            range(n_p),
            key=lambda l: (key_fn(n_f + l) if pools[l]["opening_bbl"] > 1e-6 else float(l) * 10.0, l),
        )
        feed_order = sorted(range(n_f), key=lambda i: (key_fn(i), i))

        for fill_ratio in (1.0, 0.7):
            rec = [[0.0] * n_p for _ in range(n_f)]
            rem_room = [
                max(0.0, (pools[l]["gross_safe_fill"] - pools[l]["opening_bbl"]) * fill_ratio)
                if pools[l]["gross_safe_fill"] is not None
                else sum(f["avail_bbl"] for f in feeds)
                for l in range(n_p)
            ]
            for rank_f, i in enumerate(feed_order):
                # Map feed rank onto matching pool rank first, then spill to nearest neighbors
                target_pos = min(n_p - 1, int(round(rank_f * (n_p - 1) / max(1, n_f - 1))))
                neighbor_ranks = sorted(range(n_p), key=lambda pos: abs(pos - target_pos))
                rem_f = feeds[i]["avail_bbl"] * fill_ratio
                for pos in neighbor_ranks:
                    l = pool_order[pos]
                    if not _feed_allowed_in_pool(feeds[i], pools[l]):
                        continue
                    take = min(rem_f, rem_room[l])
                    if take > 1e-3:
                        rec[i][l] = take
                        rem_room[l] -= take
                        rem_f -= take
                    if rem_f <= 1e-3:
                        break
            seeds.append(rec)

    return seeds


def _sheet_flows(plan: dict, flows: dict) -> dict:
    """Quantize solver routes before checking them, preserving shared source totals."""
    def rounded_row(row, limit, tolerance=1e-6):
        # Round cumulative volume so a split cannot gain a hundredth on every
        # leg. Only clip rounding excess, never hide an infeasible allocation.
        total = 0.0
        previous = 0
        cap = math.floor(limit * 100 + 1e-6)
        result = []
        for value in row:
            total += value
            cents = round(total * 100)
            if total <= limit + tolerance:
                cents = min(cents, cap)
            result.append((cents - previous) / 100)
            previous = cents
        return result

    receipts, bypass, draws = [], [], []
    n_p = len(plan["pools"])
    for i, feed in enumerate(plan["feeds"]):
        row = rounded_row(flows["receipts"][i] + flows["bypass"][i], feed["avail_bbl"])
        receipts.append(row[:n_p])
        bypass.append(row[n_p:])
    for l, pool in enumerate(plan["pools"]):
        available = pool["opening_bbl"] + sum(r[l] for r in receipts) - pool["drain_floor_bbl"]
        if pool["max_draw_bbl"] is not None:
            available = min(available, pool["max_draw_bbl"])
        # Individually rounded receipts can reduce drawable volume slightly.
        draws.append(rounded_row(flows["draws"][l], max(0.0, available), 0.01 * len(receipts) + 1e-6))
    return {"receipts": receipts, "bypass": bypass, "draws": draws}


def optimize_staged_plan(
    raw_plan: dict,
    *,
    objective: str = "max_margin",
    giveaway_spec: str = "sulfur",
    avoid_high_compat_risk: bool = False,
) -> dict:
    """Jointly optimize incoming receipts `x[i][l]`, bypass `z[i][j]`, and pool draws `y[l][j]` across 1..K parcels."""
    plan = normalize_staged_plan(raw_plan)
    feeds = plan["feeds"]
    pools = plan["pools"]
    parcels = plan["parcels"]
    if not feeds and not pools:
        raise ValueError("Select incoming parcels or tanks with opening stock.")
    if not pools and not any(f["allow_bypass"] and f["avail_bbl"] > 0 for f in feeds):
        raise ValueError("Select a tank or enable shore looping on an available incoming parcel.")
    if not parcels:
        raise ValueError("Add at least one outgoing parcel before optimizing.")

    obj = (objective or "max_margin").strip().lower()
    any_sell = any(pr["sell_price_per_bbl"] is not None or pr["sell_price_per_mt"] is not None for pr in parcels)
    if obj == "max_margin" and not any_sell:
        obj = "min_cost"

    vol_bounds = [_parcel_vol_bounds(pr, pools, feeds) for pr in parcels]
    cfg = plan["model_config"]
    profiles = [blending.build_effective_profile(pr["spec_profile"], pr["custom_limits"]) for pr in parcels]

    n_f = len(feeds)
    n_p = len(pools)
    n_j = len(parcels)

    elem_props = [
        blending._extract_stream_props(f["specs"], cfg["censored_mode"], walther_slope=cfg["walther_slope"])
        for f in feeds
    ] + [
        blending._extract_stream_props(p["opening_specs"], cfg["censored_mode"], walther_slope=cfg["walther_slope"])
        for p in pools
    ]
    # Unlike viscosity, sulfur lives in the normalized COA. Both the giveaway
    # objective and sulfur-tier routing seeds use this resolved reading.
    for props in elem_props:
        props["sulfur"] = blending._reading_num(props["norm"], "sulfur", cfg["censored_mode"])
    elem_costs = [float(f["cost_per_bbl"] or 0.0) for f in feeds] + [
        float(p["opening_cost_per_bbl"] or 0.0) for p in pools
    ]

    spec_rows_by_parcel = []
    for j, pr in enumerate(parcels):
        aims_j = blending.compute_headroom_aims(profiles[j], headroom_pct=pr["headroom_pct"])
        p_cfg = pr.get("model_config") or cfg
        spec_rows_by_parcel.append(
            blending._build_linear_spec_constraints(
                elem_props,
                profiles[j],
                p_cfg,
                spec_aims=aims_j,
                soft_specs=set(pr["soft_specs"] or ()),
                missing_policy=pr["missing_spec_policy"],
            )
        )

    c_by_parcel = _elem_unit_objective_by_parcel(
        elem_props, elem_costs, parcels, profiles, cfg, obj, giveaway_spec
    )

    desk_eval = evaluate_staged_plan(plan)
    desk_flows = copy.deepcopy(plan["flows"])

    # With no mixing stage the problem is linear. Keep routing permissions,
    # minimum use and shared limits (the hypothetical benchmark omits some).
    if not pools or not feeds:
        if not pools:
            routes = _solve_alpha_fixed_lp(
                plan, [], spec_rows_by_parcel, c_by_parcel, obj, vol_bounds, desk_flows
            )
        else:
            routes = _solve_draws_given_receipts_lp(
                plan, [], spec_rows_by_parcel, c_by_parcel, obj, vol_bounds
            )
        if obj == "min_change" and desk_eval["feasible"]:
            routes = desk_flows
        best = evaluate_staged_plan({**plan, "flows": _sheet_flows(plan, routes or desk_flows)})
        label = "Feasible route" if best["feasible"] else "No feasible route found"
        direct = _direct_benchmark(plan, elem_props, elem_costs, spec_rows_by_parcel, c_by_parcel, vol_bounds)
        return _optimization_result(obj, desk_eval, best, direct, label, None, None)

    # 1. Solve Disaggregated PQ/RLT LP Relaxation for valid optimality bound AND warm-start seeds
    relax_val, relax_hint = _solve_pooling_relaxation_bound(
        plan, spec_rows_by_parcel, c_by_parcel, obj, vol_bounds
    )

    max_al_pool = []
    for p in pools:
        cap = p["gross_safe_fill"] if p["gross_safe_fill"] is not None else max(p["opening_bbl"] + 50000.0, 50000.0)
        max_al_pool.append(max(0.05, min(0.98, (cap - p["drain_floor_bbl"]) / max(cap, 1.0))))

    def clamp_alpha_matrix(mat: list[list[float]]) -> list[list[float]]:
        out = []
        for l in range(n_p):
            row = [max(0.0, float(mat[l][j])) for j in range(n_j)]
            s = sum(row)
            cap = max_al_pool[l]
            if s > cap and s > 1e-9:
                row = [v * cap / s for v in row]
            out.append(row)
        return out

    # 2. Build 2D alpha seeds `[n_p][n_j]`
    alpha_seeds: list[list[list[float]]] = []

    # Desk alpha matrix
    desk_al = []
    for l, p in enumerate(pools):
        vl = p["opening_bbl"] + sum(desk_flows["receipts"][i][l] for i in range(n_f))
        desk_al.append([(desk_flows["draws"][l][j] / vl) if vl > 1e-6 else (0.5 / n_j) for j in range(n_j)])
    if any(desk_al[l][j] > 1e-6 for l in range(n_p) for j in range(n_j)):
        alpha_seeds.append(clamp_alpha_matrix(desk_al))

    if relax_hint and relax_hint.get("alphas"):
        alpha_seeds.append(clamp_alpha_matrix(relax_hint["alphas"]))

    if n_j == 1:
        alpha_seeds.append([[max_al_pool[l]] for l in range(n_p)])
        for lvl in (0.85, 0.7, 0.5, 0.3):
            alpha_seeds.append([[min(lvl, max_al_pool[l])] for l in range(n_p)])
        if n_p >= 2:
            for hi_l in range(n_p):
                for hi_v, lo_v in ((0.85, 0.25), (0.9, 0.15), (0.75, 0.0), (0.8, 0.4), (0.6, 0.2)):
                    alpha_seeds.append([[min(hi_v if l == hi_l else lo_v, max_al_pool[l])] for l in range(n_p)])
            if n_p == 2:
                for a0 in (0.15, 0.35, 0.55, 0.75, 0.9):
                    for a1 in (0.15, 0.35, 0.55, 0.75, 0.9):
                        alpha_seeds.append([[min(a0, max_al_pool[0])], [min(a1, max_al_pool[1])]])
    else:
        # Equal share & sulfur-affinity matrices across multiple parcels
        for tot_lvl in (0.9, 0.7, 0.5):
            alpha_seeds.append(
                clamp_alpha_matrix([[tot_lvl / n_j for _ in range(n_j)] for _ in range(n_p)])
            )
        # Dedicated / diagonal & neighbor-sharing pool-to-parcel matrices
        parcel_s_order = sorted(
            range(n_j),
            key=lambda j: (_parcel_sulfur_cap(profiles[j]) if _parcel_sulfur_cap(profiles[j]) is not None else 5.0, j),
        )
        pool_s_order = sorted(
            range(n_p),
            key=lambda l: (
                elem_props[n_f + l]["sulfur"] if pools[l]["opening_bbl"] > 1e-6
                and elem_props[n_f + l]["sulfur"] is not None else float(l),
                l,
            ),
        )
        for main_wt, side_wt in ((0.75, 0.15), (0.85, 0.05), (0.55, 0.25)):
            mat = [[0.0] * n_j for _ in range(n_p)]
            for rank_j, j in enumerate(parcel_s_order):
                p_pos = min(n_p - 1, int(round(rank_j * (n_p - 1) / max(1, n_j - 1))))
                l_main = pool_s_order[p_pos]
                mat[l_main][j] += main_wt
                for adj in (p_pos - 1, p_pos + 1):
                    if 0 <= adj < n_p:
                        mat[pool_s_order[adj]][j] += side_wt
            alpha_seeds.append(clamp_alpha_matrix(mat))

    rng = random.Random(42)
    for _ in range(14):
        mat = []
        for l in range(n_p):
            raw_r = [rng.uniform(0.02, 1.0) for _ in range(n_j)]
            tot_u = rng.uniform(0.25, max_al_pool[l])
            s = sum(raw_r)
            mat.append([v * tot_u / s for v in raw_r])
        alpha_seeds.append(clamp_alpha_matrix(mat))

    # Deduplicate alpha seeds
    seen_al: set[tuple[float, ...]] = set()
    unique_alpha_seeds: list[list[list[float]]] = []
    for mat in alpha_seeds:
        key = tuple(round(mat[l][j], 3) for l in range(n_p) for j in range(n_j))
        if key not in seen_al:
            seen_al.add(key)
            unique_alpha_seeds.append(mat)

    best_eval: dict | None = None
    best_score: tuple[int, float] = (9999, 1e18)

    def consider(cand_flows: dict | None) -> dict | None:
        nonlocal best_eval, best_score
        if not cand_flows:
            return None
        ev = evaluate_staged_plan({**plan, "flows": _sheet_flows(plan, cand_flows)})
        sc = _score_evaluated(ev, obj, desk_flows)
        if avoid_high_compat_risk and ev["high_compat_pools"]:
            sc = (sc[0] + len(ev["high_compat_pools"]), sc[1])
        if best_eval is None or sc < best_score:
            best_score = sc
            best_eval = ev
        return ev

    consider(desk_flows)
    top_candidates: list[tuple[tuple[int, float], dict]] = []

    def alternate_refine(cur: dict) -> None:
        for _ in range(3):
            nxt = _solve_draws_given_receipts_lp(
                plan, cur["receipts"], spec_rows_by_parcel, c_by_parcel, obj, vol_bounds
            )
            if not nxt:
                break
            cur = nxt
            new_al = []
            for l, p in enumerate(pools):
                vl = p["opening_bbl"] + sum(cur["receipts"][i][l] for i in range(n_f))
                new_al.append([(cur["draws"][l][j] / vl) if vl > 1e-6 else 0.0 for j in range(n_j)])
            nxt2 = _solve_alpha_fixed_lp(
                plan, new_al, spec_rows_by_parcel, c_by_parcel, obj, vol_bounds, desk_flows
            )
            if nxt2:
                cur = nxt2
        ev = consider(cur)
        if ev is not None:
            top_candidates.append((_score_evaluated(ev, obj, desk_flows), cur))

    # 3A. Run receipt-first multi-start seeds (Relaxation receipts + Sulfur/Visc tank-tier seeds + Desk receipts)
    receipt_seeds: list[list[list[float]]] = [desk_flows["receipts"]]
    if any(f["allow_bypass"] for f in feeds) and any(map(any, desk_flows["receipts"])):
        # A fully committed desk ledger must not hide a better shore-loop route.
        receipt_seeds.append([[0.0] * n_p for _ in feeds])
    if relax_hint and relax_hint.get("receipts"):
        receipt_seeds.append(relax_hint["receipts"])
    receipt_seeds.extend(_tier_specialized_receipt_seeds(plan, elem_props))

    for rec_seed in receipt_seeds:
        init_b = _solve_draws_given_receipts_lp(
            plan, rec_seed, spec_rows_by_parcel, c_by_parcel, obj, vol_bounds
        )
        if init_b:
            consider(init_b)
            alternate_refine(init_b)

    # 3B. Run alpha-first multi-start seeds
    for seed_al in unique_alpha_seeds:
        init_a = _solve_alpha_fixed_lp(
            plan, seed_al, spec_rows_by_parcel, c_by_parcel, obj, vol_bounds, desk_flows
        )
        if init_a:
            alternate_refine(init_a)

    # 4. Polish top 4 distinct candidates with Joint Trust-Region SLP (§3.1)
    top_candidates.sort(key=lambda t: t[0])
    for _, start_flows in top_candidates[:4]:
        cur = start_flows
        cur_ev = evaluate_staged_plan({**plan, "flows": cur})
        cur_sc = _score_evaluated(cur_ev, obj, desk_flows)
        trust = 0.16
        for _ in range(6):
            slp_cands = _solve_joint_slp_step(
                plan, cur, spec_rows_by_parcel, c_by_parcel, obj, vol_bounds, trust_alpha=trust
            )
            if not slp_cands:
                trust *= 0.5
                continue
            improved = False
            for cand in slp_cands:
                ev_c = consider(cand)
                sc_c = _score_evaluated(ev_c, obj, desk_flows) if ev_c else (9999, 1e18)
                if avoid_high_compat_risk and ev_c and ev_c["high_compat_pools"]:
                    sc_c = (sc_c[0] + len(ev_c["high_compat_pools"]), sc_c[1])
                if (sc_c[0] < cur_sc[0]) or (sc_c[0] == cur_sc[0] and sc_c[1] < cur_sc[1] - 1e-6):
                    cur = cand
                    cur_sc = sc_c
                    improved = True
            if not improved:
                trust *= 0.5
            if trust < 0.01:
                break

    # 5. Compute optimality gap vs valid PQ/RLT LP relaxation bound
    cert_label = "No feasible staged plan found"
    gap_pct = None
    if best_eval and best_eval["feasible"]:
        opt_val = _score_evaluated(best_eval, obj, desk_flows)[1]
        if obj in ("max_volume", "max_margin", "min_cost") and relax_val is not None and math.isfinite(relax_val) and math.isfinite(opt_val):
            denom = max(1.0, abs(relax_val), abs(opt_val))
            raw_gap = max(0.0, opt_val - relax_val)
            gap_pct = round(100.0 * raw_gap / denom, 2)
            if gap_pct <= 0.1:
                cert_label = "Global optimum certified (within 0.1% of PQ LP relaxation bound)"
            else:
                cert_label = f"Best feasible plan found ({gap_pct:.1f}% gap to PQ super-pool LP relaxation bound)"
        else:
            cert_label = "Best feasible plan found (multi-start biconvex + SLP)"
    elif best_eval:
        cert_label = "Closest infeasible staged plan (review ledger or parcel spec blockers)"

    direct = _direct_benchmark(plan, elem_props, elem_costs, spec_rows_by_parcel, c_by_parcel, vol_bounds)
    return _optimization_result(obj, desk_eval, best_eval, direct, cert_label, gap_pct, relax_val)


def _optimization_result(obj, desk_eval, best_eval, direct, cert_label, gap_pct, relax_val):
    deltas = None
    if best_eval and desk_eval:
        bs = best_eval["summary"]
        ds = desk_eval["summary"]
        deltas = {
            "parcel_gross_bbl": round(bs["parcel_gross_bbl"] - ds["parcel_gross_bbl"], 2),
            "avg_cost_per_bbl": (
                round(bs["avg_cost_per_bbl"] - ds["avg_cost_per_bbl"], 4)
                if bs["avg_cost_per_bbl"] is not None and ds["avg_cost_per_bbl"] is not None
                else None
            ),
            "margin_per_bbl": (
                round(bs["margin_per_bbl"] - ds["margin_per_bbl"], 4)
                if bs["margin_per_bbl"] is not None and ds["margin_per_bbl"] is not None
                else None
            ),
            "total_margin": (
                round(bs["total_margin"] - ds["total_margin"], 2)
                if bs["total_margin"] is not None and ds["total_margin"] is not None
                else None
            ),
            "total_transfer_cost": round(bs["total_transfer_cost"] - ds["total_transfer_cost"], 2),
            "total_ending_bbl": round(bs["total_ending_bbl"] - ds["total_ending_bbl"], 2),
        }

    return {
        "objective": obj,
        "certificate": cert_label,
        "optimality_gap_pct": gap_pct,
        "relaxation_bound": round(relax_val, 2) if relax_val is not None else None,
        "desk": desk_eval,
        "optimized": best_eval,
        "direct_benchmark": direct,
        "deltas": deltas,
    }
