"""
Core analytics, portal order rollup, ORDER_NBR congestion velocity,
Prepaid Throughput tracker, and BOSTCO Piping/Ullage Lockout Engine.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(ts[:19], fmt)
        except ValueError:
            continue
    return None


def _fmt_iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M")


def build_portal_orders_rollup(
    events: list[dict[str, Any]],
    corridors_by_id: dict[str, dict[str, Any]],
    matched_noms_by_order: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Group raw line_segment_events rows into enriched ORDER_NBR objects."""
    grouped: dict[int, list[dict[str, Any]]] = {}
    for ev in events:
        grouped.setdefault(int(ev["order_nbr"]), []).append(ev)

    orders: list[dict[str, Any]] = []
    for order_nbr, rows in grouped.items():
        rows_sorted = sorted(rows, key=lambda r: (r["order_sequence_nbr"], r["id"]))
        first = rows_sorted[0]
        corridor_id = first["corridor_id"]
        # Prefer non-NO_LINE corridor if mixed (e.g. BD2A + NO LINE container tag)
        for r in rows_sorted:
            if r["corridor_id"] != "NO_LINE":
                corridor_id = r["corridor_id"]
                break

        c_meta = corridors_by_id.get(corridor_id, {})
        tracked_rows = [r for r in rows_sorted if r["tracked"].upper() == "Y" and r["line_segment"].upper() != "NO LINE"]
        noline_rows = [r for r in rows_sorted if r["line_segment"].upper() == "NO LINE" or r["tracked"].upper() == "N"]
        line_fill_bbl = round(sum(float(r["volume_bbl"]) for r in tracked_rows), 1)

        containers = sorted({r["container"] for r in rows_sorted if r["container"]})
        statuses = sorted({f"{r['before_status']} -> {r['after_status']}" for r in tracked_rows or rows_sorted})
        close_iso = first["event_iso"]

        orders.append(
            {
                "order_nbr": order_nbr,
                "closeout_ts": first["event_ts"],
                "closeout_iso": close_iso,
                "month_key": close_iso[:7] if len(close_iso) >= 7 else "Unknown",
                "corridor_id": corridor_id,
                "corridor_name": c_meta.get("name", corridor_id),
                "group_id": c_meta.get("group_id", "other"),
                "mode": c_meta.get("mode", "other"),
                "dock_node": c_meta.get("dock_node", "NONE"),
                "tracked_segment_count": len(tracked_rows),
                "noline_count": len(noline_rows),
                "line_fill_bbl": line_fill_bbl,
                "containers": containers,
                "status_flow": ", ".join(statuses),
                "shared_nodes": c_meta.get("shared_nodes", []),
                "matched_nomination": matched_noms_by_order.get(order_nbr),
                "segments": [
                    {
                        "line_segment": r["line_segment"],
                        "volume_bbl": r["volume_bbl"],
                        "container": r["container"],
                        "before_status": r["before_status"],
                        "after_status": r["after_status"],
                        "order_full": r["order_full"],
                        "tracked": r["tracked"],
                    }
                    for r in rows_sorted
                ],
            }
        )

    # Sort chronologically by closeout_iso, then order_nbr
    orders.sort(key=lambda o: (o["closeout_iso"], o["order_nbr"]))

    # Compute idle gap from prior Gunvor closeout + out-of-sequence execution flags
    max_seen_order_nbr = 0
    prev_dt: datetime | None = None
    for idx, o in enumerate(orders):
        dt = _parse_iso(o["closeout_iso"])
        if prev_dt and dt:
            gap_hrs = round((dt - prev_dt).total_seconds() / 3600.0, 1)
        else:
            gap_hrs = 0.0
        o["gap_hours_from_prev"] = gap_hrs
        if dt:
            prev_dt = dt

        # An order is "jumped ahead" if a higher ORDER_NBR closed BEFORE a lower ORDER_NBR later in the list
        later_lower = [
            later["order_nbr"]
            for later in orders[idx + 1 :]
            if later["order_nbr"] < o["order_nbr"]
        ]
        o["jumped_ahead_of"] = later_lower
        o["was_delayed_behind_newer"] = o["order_nbr"] < max_seen_order_nbr
        if o["order_nbr"] > max_seen_order_nbr:
            max_seen_order_nbr = o["order_nbr"]

    return orders


def compute_congestion_thermometer(orders: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Estimate terminal-wide BOSTCO order velocity (total orders/day across all customers)
    from sequential ORDER_NBR increments over ~6-day intervals.
    """
    valid = [o for o in orders if _parse_iso(o["closeout_iso"]) is not None]
    if len(valid) < 2:
        return {"overall_orders_per_day": 0.0, "gunvor_share_pct": 0.0, "windows": []}

    valid.sort(key=lambda o: o["closeout_iso"])
    first_dt = _parse_iso(valid[0]["closeout_iso"])
    last_dt = _parse_iso(valid[-1]["closeout_iso"])
    min_ord = min(o["order_nbr"] for o in valid)
    max_ord = max(o["order_nbr"] for o in valid)

    total_span_days = max(0.5, (last_dt - first_dt).total_seconds() / 86400.0) if (first_dt and last_dt) else 1.0
    total_terminal_orders = max(1, max_ord - min_ord)
    overall_rate = round(total_terminal_orders / total_span_days, 1)
    gunvor_share = round((len(valid) / total_terminal_orders) * 100.0, 2)

    # Build ~5-7 day buckets anchored on monotonic envelope orders
    anchors: list[dict[str, Any]] = [valid[0]]
    for o in valid[1:]:
        prev_anchor = anchors[-1]
        dt_cur = _parse_iso(o["closeout_iso"])
        dt_prev = _parse_iso(prev_anchor["closeout_iso"])
        if not dt_cur or not dt_prev:
            continue
        days_diff = (dt_cur - dt_prev).total_seconds() / 86400.0
        if days_diff >= 4.8 and o["order_nbr"] > prev_anchor["order_nbr"]:
            anchors.append(o)

    if anchors[-1]["order_nbr"] != valid[-1]["order_nbr"]:
        dt_last = _parse_iso(valid[-1]["closeout_iso"])
        dt_prev = _parse_iso(anchors[-1]["closeout_iso"])
        if dt_last and dt_prev and (dt_last - dt_prev).total_seconds() / 86400.0 >= 1.8:
            anchors.append(valid[-1])

    windows: list[dict[str, Any]] = []
    for i in range(1, len(anchors)):
        a0 = anchors[i - 1]
        a1 = anchors[i]
        d0 = _parse_iso(a0["closeout_iso"])
        d1 = _parse_iso(a1["closeout_iso"])
        if not d0 or not d1:
            continue
        days = max(0.5, (d1 - d0).total_seconds() / 86400.0)
        delta_ord = max(0, a1["order_nbr"] - a0["order_nbr"])
        rate = round(delta_ord / days, 1)
        gunvor_in_window = sum(
            1
            for o in valid
            if a0["closeout_iso"] < o["closeout_iso"] <= a1["closeout_iso"]
        )
        windows.append(
            {
                "label": f"{d0.strftime('%b %d')}–{d1.strftime('%b %d')}",
                "start_iso": a0["closeout_iso"],
                "end_iso": a1["closeout_iso"],
                "days": round(days, 1),
                "delta_terminal_orders": delta_ord,
                "gunvor_orders": gunvor_in_window,
                "terminal_orders_per_day": rate,
            }
        )

    return {
        "min_order_nbr": min_ord,
        "max_order_nbr": max_ord,
        "total_terminal_orders": total_terminal_orders,
        "gunvor_orders": len(valid),
        "gunvor_share_pct": gunvor_share,
        "overall_orders_per_day": overall_rate,
        "windows": windows,
    }


def evaluate_schedule_and_lockouts(
    tanks: list[dict[str, Any]],
    corridors_by_id: dict[str, dict[str, Any]],
    planned_movements: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Compute movement windows, sequential tank stock trajectories, Prepaid Throughput,
    and operational lockout / TSA compliance alerts.
    """
    tanks_by_id = {t["tank_id"]: dict(t) for t in tanks}

    # Enrich movements with exact timestamps
    enriched_moves: list[dict[str, Any]] = []
    for m in planned_movements:
        c_meta = corridors_by_id.get(m["corridor_id"], {})
        start_dt = _parse_iso(m["planned_start_iso"]) or datetime.now()
        tender_dt = _parse_iso(m["tender_iso"]) or start_dt

        pre_backload_hrs = 18.0 if int(m.get("backload_first") or 0) == 1 else 0.0
        extra_grade_hrs = 8.0 if int(m.get("multi_grade") or 0) == 1 else 0.0
        pump_hrs = float(m.get("est_pump_hrs") or 0.0)
        verify_hrs = float(m.get("est_verify_hrs") or 0.0) + extra_grade_hrs
        strip_hrs = float(m.get("est_strip_hrs") or 0.0)

        active_hrs = pre_backload_hrs + pump_hrs + verify_hrs
        total_lock_hrs = active_hrs + strip_hrs

        pump_end_dt = start_dt + timedelta(hours=active_hrs)
        lock_end_dt = start_dt + timedelta(hours=total_lock_hrs)
        pre_berth_wait_hrs = max(0.0, round((start_dt - tender_dt).total_seconds() / 3600.0, 1))

        em = dict(m)
        em.update(
            {
                "corridor_name": c_meta.get("name", m["corridor_id"]),
                "dock_node": c_meta.get("dock_node", "NONE"),
                "shared_nodes": c_meta.get("shared_nodes", []),
                "line_fill_bbl": c_meta.get("default_line_fill_bbl", 0),
                "pre_backload_hrs": pre_backload_hrs,
                "effective_verify_hrs": round(verify_hrs, 1),
                "total_lock_hrs": round(total_lock_hrs, 1),
                "pump_end_iso": _fmt_iso(pump_end_dt),
                "lock_end_iso": _fmt_iso(lock_end_dt),
                "pre_berth_wait_hrs": pre_berth_wait_hrs,
                "_start_dt": start_dt,
                "_tender_dt": tender_dt,
                "_pump_end_dt": pump_end_dt,
                "_lock_end_dt": lock_end_dt,
            }
        )
        enriched_moves.append(em)

    enriched_moves.sort(key=lambda x: (x["planned_start_iso"], x["id"]))
    moves_by_id = {m["id"]: m for m in enriched_moves}

    alerts: list[dict[str, Any]] = []
    active_moves = [m for m in enriched_moves if m["status"] != "completed"]

    # 1. Sequential Tank Working-Ullage & Heel Trajectory
    running_stock = {tid: float(t["current_stock_bbl"]) for tid, t in tanks_by_id.items()}
    tank_projections: dict[str, list[dict[str, Any]]] = {tid: [] for tid in tanks_by_id}

    for m in active_moves:
        src = m["tank_id"]
        dst = m.get("target_tank_id") or ""
        vol = float(m["volume_bbl"])
        direction = m["direction"]

        if direction == "inbound" and src in running_stock:
            before = running_stock[src]
            after = before + vol
            running_stock[src] = after
            m["projected_tank_after_bbl"] = round(after, 0)
            t_spec = tanks_by_id[src]
            strip_buffer = 650.0 if m["corridor_id"] != "NO_LINE" else 0.0
            overflow = (after + strip_buffer) - float(t_spec["working_capacity_bbl"])
            tank_projections[src].append(
                {"move_id": m["id"], "conveyance": m["conveyance_name"], "ts": m["lock_end_iso"], "stock_bbl": round(after, 0)}
            )
            if overflow > 0:
                alerts.append(
                    {
                        "severity": "danger",
                        "category": "ullage",
                        "move_ids": [m["id"]],
                        "tank_id": src,
                        "corridor_id": m["corridor_id"],
                        "title": f"Tank {src} Working-Ullage Overflow (+{int(round(overflow)):,} BBL)",
                        "detail": (
                            f"{m['conveyance_name']} ({int(vol):,} BBL inbound + shoreline strip) pushes Tank {src} "
                            f"to {int(round(after + strip_buffer)):,} BBL vs {int(t_spec['working_capacity_bbl']):,} BBL "
                            f"working capacity — risking a mid-discharge stop (WEB 280/281 pattern). Schedule an out-transfer first."
                        ),
                    }
                )
        elif direction == "outbound" and src in running_stock:
            before = running_stock[src]
            after = before - vol
            running_stock[src] = max(0.0, after)
            m["projected_tank_after_bbl"] = round(max(0.0, after), 0)
            t_spec = tanks_by_id[src]
            heel_shortfall = float(t_spec["heel_min_bbl"]) - after
            tank_projections[src].append(
                {"move_id": m["id"], "conveyance": m["conveyance_name"], "ts": m["lock_end_iso"], "stock_bbl": round(max(0.0, after), 0)}
            )
            if heel_shortfall > 0:
                alerts.append(
                    {
                        "severity": "danger",
                        "category": "heel",
                        "move_ids": [m["id"]],
                        "tank_id": src,
                        "corridor_id": m["corridor_id"],
                        "title": f"Tank {src} Suction Heel Breach (-{int(round(heel_shortfall)):,} BBL)",
                        "detail": (
                            f"{m['conveyance_name']} ({int(vol):,} BBL outbound) draws Tank {src} below minimum suction heel "
                            f"({int(t_spec['heel_min_bbl']):,} BBL)."
                        ),
                    }
                )
        elif direction == "internal":
            if src in running_stock:
                running_stock[src] = max(0.0, running_stock[src] - vol)
                tank_projections[src].append(
                    {"move_id": m["id"], "conveyance": m["conveyance_name"], "ts": m["lock_end_iso"], "stock_bbl": round(running_stock[src], 0)}
                )
            if dst and dst in running_stock and dst != src:
                running_stock[dst] += vol
                m["projected_tank_after_bbl"] = round(running_stock[dst], 0)
                t_spec = tanks_by_id[dst]
                overflow = running_stock[dst] - float(t_spec["working_capacity_bbl"])
                tank_projections[dst].append(
                    {"move_id": m["id"], "conveyance": m["conveyance_name"], "ts": m["lock_end_iso"], "stock_bbl": round(running_stock[dst], 0)}
                )
                if overflow > 0:
                    alerts.append(
                        {
                            "severity": "danger",
                            "category": "ullage",
                            "move_ids": [m["id"]],
                            "tank_id": dst,
                            "corridor_id": m["corridor_id"],
                            "title": f"Receiving Tank {dst} Transfer Overflow (+{int(round(overflow)):,} BBL)",
                            "detail": f"Internal transfer {m['conveyance_name']} exceeds Tank {dst} working capacity ({int(t_spec['working_capacity_bbl']):,} BBL).",
                        }
                    )

    # 2. Pairwise Corridor, Berth, Spine & Rail Lockout Checks
    for i in range(len(active_moves)):
        m1 = active_moves[i]

        # Predecessor check
        pred_id = m1.get("predecessor_id")
        if pred_id and pred_id in moves_by_id:
            pred = moves_by_id[pred_id]
            if pred["status"] != "completed" and pred["_lock_end_dt"] > m1["_start_dt"]:
                lag_hrs = round((pred["_lock_end_dt"] - m1["_start_dt"]).total_seconds() / 3600.0, 1)
                alerts.append(
                    {
                        "severity": "danger",
                        "category": "predecessor",
                        "move_ids": [pred["id"], m1["id"]],
                        "tank_id": m1["tank_id"],
                        "corridor_id": m1["corridor_id"],
                        "title": f"Predecessor Domino Slip ({lag_hrs}h overlap)",
                        "detail": (
                            f"{m1['conveyance_name']} is scheduled to start at {m1['planned_start_iso'].replace('T', ' ')} before "
                            f"prerequisite '{pred['conveyance_name']}' finishes stripping ({pred['lock_end_iso'].replace('T', ' ')})."
                        ),
                    }
                )

        # Rail weekend operating hours + >3 day storage fee check (TSA Sch A-1 §1.3 & Am. 9 §1.5)
        if m1["mode"] == "rail" or m1["corridor_id"] == "RAIL_RC":
            if m1["_start_dt"].weekday() >= 5 or m1["_pump_end_dt"].weekday() >= 5:
                alerts.append(
                    {
                        "severity": "warning",
                        "category": "rail_hours",
                        "move_ids": [m1["id"]],
                        "tank_id": m1["tank_id"],
                        "corridor_id": "RAIL_RC",
                        "title": "Weekend Rail Service Blackout (TSA Schedule A-1 §1.3)",
                        "detail": (
                            f"{m1['conveyance_name']} spans Saturday/Sunday, but BOSTCO rail service runs Monday–Friday "
                            f"(holidays excluded). Move start to weekday morning."
                        ),
                    }
                )
            dwell_days = (m1["_lock_end_dt"] - m1["_tender_dt"]).total_seconds() / 86400.0
            cars = int(m1.get("railcar_count") or max(1, round(float(m1["volume_bbl"]) / 650)))
            if dwell_days > 3.0:
                billable_days = max(1, int(round(dwell_days - 3.0)))
                est_fee = cars * 100 * billable_days
                alerts.append(
                    {
                        "severity": "warning",
                        "category": "rail_storage",
                        "move_ids": [m1["id"]],
                        "tank_id": m1["tank_id"],
                        "corridor_id": "RAIL_RC",
                        "title": f"Railcar Storage Fee Exposure (${est_fee:,} est. · Am. 9 §1.5)",
                        "detail": (
                            f"{m1['conveyance_name']} ({cars} cars) dwells {dwell_days:.1f} days from placement to release "
                            f"(>3-day free window -> $100/car/day = ${cars * 100:,}/day)."
                        ),
                    }
                )

        # TSA H2S check (Schedule A-1 §1.1(b))
        h2s = float(m1.get("h2s_vapor_ppm") or 0.0)
        if h2s > 100.0:
            alerts.append(
                {
                    "severity": "danger",
                    "category": "h2s_spec",
                    "move_ids": [m1["id"]],
                    "tank_id": m1["tank_id"],
                    "corridor_id": m1["corridor_id"],
                    "title": f"H2S Exceeds 100 ppm TSA Ceiling ({h2s:g} ppm)",
                    "detail": (
                        f"{m1['conveyance_name']} vapor H2S ({h2s:g} ppm) exceeds ASTM D-5705 100 ppm max in Schedule A-1 §1.1(b). "
                        f"BOSTCO may refuse receipt under Section 2.1."
                    ),
                }
            )
        elif h2s > 10.0:
            alerts.append(
                {
                    "severity": "warning",
                    "category": "h2s_spec",
                    "move_ids": [m1["id"]],
                    "tank_id": m1["tank_id"],
                    "corridor_id": m1["corridor_id"],
                    "title": f"Pre-Book H2S Scavenger Additive ({h2s:g} ppm > 10.0 ppm)",
                    "detail": (
                        f"{m1['conveyance_name']} is at {h2s:g} ppm vapor H2S. Under TSA Schedule A-1 §1.1(b), additive treatment "
                        f"is required >10.0 ppm — submit treatment orders with nomination so BOSTCO cannot hold berthing days later."
                    ),
                }
            )
        elif 5.0 <= h2s <= 10.0 and m1["direction"] == "inbound":
            alerts.append(
                {
                    "severity": "info",
                    "category": "h2s_spec",
                    "move_ids": [m1["id"]],
                    "tank_id": m1["tank_id"],
                    "corridor_id": m1["corridor_id"],
                    "title": f"H2S Within Spec ({h2s:g} ppm <= 10.0 ppm) — MMLP 327/328 Guardrail",
                    "detail": (
                        f"{m1['conveyance_name']} is <=10.0 ppm. Neither scavenger treatment nor compartment sampling is required "
                        f"by TSA Schedule A-1 §1.1(b). Demand written policy under Sec. 2.8 & cite Sec. 1.3 prompt Notice if held."
                    ),
                }
            )

        # Pairwise time-window overlap checks
        for j in range(i + 1, len(active_moves)):
            m2 = active_moves[j]
            overlap_start = max(m1["_start_dt"], m2["_start_dt"])
            overlap_end = min(m1["_lock_end_dt"], m2["_lock_end_dt"])
            if overlap_end <= overlap_start:
                continue

            overlap_hrs = round((overlap_end - overlap_start).total_seconds() / 3600.0, 1)
            shared = sorted(set(m1["shared_nodes"]) & set(m2["shared_nodes"]))

            # Same dock / BD1 self-queuing
            if m1["dock_node"] != "NONE" and m1["dock_node"] == m2["dock_node"]:
                is_exact_line = m1["corridor_id"] == m2["corridor_id"]
                alerts.append(
                    {
                        "severity": "danger" if is_exact_line else "warning",
                        "category": "berth_overlap",
                        "move_ids": [m1["id"], m2["id"]],
                        "tank_id": f"{m1['tank_id']} / {m2['tank_id']}",
                        "corridor_id": m1["corridor_id"],
                        "title": (
                            f"{m1['dock_node']} {'Header Lockout' if is_exact_line else 'Paired Berth Contention'} "
                            f"({overlap_hrs}h overlap)"
                        ),
                        "detail": (
                            f"'{m1['conveyance_name']}' ({m1['corridor_id']}) and '{m2['conveyance_name']}' ({m2['corridor_id']}) "
                            f"overlap for {overlap_hrs}h (including strip). "
                            + (
                                "Ask BOSTCO whether one barge can route to BD2A/BD3A or stagger start after line strip."
                                if m1["dock_node"] == "BD1"
                                else "Stagger berth call past shoreline strip completion."
                            )
                        ),
                    }
                )
            # Rail vs Marine/Spine lockout on M10 -> B6 -> M5
            elif ("RAIL_RC" in (m1["corridor_id"], m2["corridor_id"])) and any(n in shared for n in ("M10", "B6", "M5")):
                alerts.append(
                    {
                        "severity": "danger",
                        "category": "rail_lockout",
                        "move_ids": [m1["id"], m2["id"]],
                        "tank_id": f"{m1['tank_id']} / {m2['tank_id']}",
                        "corridor_id": "RAIL_RC",
                        "title": f"Railcar Header Lockout on {' -> '.join(shared)} ({overlap_hrs}h)",
                        "detail": (
                            f"'{m1['conveyance_name']}' and '{m2['conveyance_name']}' contend for shared spine nodes "
                            f"({', '.join(shared)}) or active tankage (Whytecliff late-Nov pattern). Rail unloading will be held."
                        ),
                    }
                )
            # Same tank active simultaneously
            elif m1["tank_id"] == m2["tank_id"] or (
                m1.get("target_tank_id") and m1.get("target_tank_id") in (m2["tank_id"], m2.get("target_tank_id"))
            ):
                alerts.append(
                    {
                        "severity": "warning",
                        "category": "active_tank",
                        "move_ids": [m1["id"], m2["id"]],
                        "tank_id": m1["tank_id"],
                        "corridor_id": m1["corridor_id"],
                        "title": f"Concurrent Operations on Active Tank ({overlap_hrs}h overlap)",
                        "detail": (
                            f"'{m1['conveyance_name']}' and '{m2['conveyance_name']}' overlap for {overlap_hrs}h on the same tank "
                            f"(including shoreline strip/settle gauges)."
                        ),
                    }
                )
            # Spine transfer vs Marine bridge contention
            elif "SPINE_XFER" in (m1["corridor_id"], m2["corridor_id"]) and any(n in shared for n in ("B6", "M5", "B5")):
                alerts.append(
                    {
                        "severity": "warning",
                        "category": "spine_contention",
                        "move_ids": [m1["id"], m2["id"]],
                        "tank_id": f"{m1['tank_id']} / {m2['tank_id']}",
                        "corridor_id": "SPINE_XFER",
                        "title": f"Manifold Spine Contention on {', '.join(shared)} ({overlap_hrs}h)",
                        "detail": (
                            f"Internal transfer and marine move overlap across {', '.join(shared)} — confirm BOSTCO header "
                            f"segregation so transfer isn't held waiting on line."
                        ),
                    }
                )

    # 3. Prepaid Throughput Tracker (Amendment No. 9 §1.3: 1x nominal shell/mo inbound incl. tank transfers)
    throughput_summary: list[dict[str, Any]] = []
    for t in tanks:
        if not int(t.get("is_active_lease") or 0):
            continue
        tid = t["tank_id"]
        shell = float(t["shell_capacity_bbl"])
        inbound_planned = sum(
            float(m["volume_bbl"])
            for m in enriched_moves
            if (
                (m["direction"] == "inbound" and m["tank_id"] == tid)
                or (m["direction"] == "internal" and m.get("target_tank_id") == tid)
            )
            and int(m.get("counts_prepaid_inbound") or 1) == 1
        )
        excess_bbl = max(0.0, inbound_planned - shell)
        excess_usd = round(excess_bbl * 0.24, 2)
        throughput_summary.append(
            {
                "tank_id": tid,
                "shell_prepaid_bbl": shell,
                "working_capacity_bbl": float(t["working_capacity_bbl"]),
                "current_stock_bbl": float(t["current_stock_bbl"]),
                "projected_ending_stock_bbl": round(running_stock.get(tid, float(t["current_stock_bbl"])), 0),
                "scheduled_inbound_bbl": round(inbound_planned, 0),
                "remaining_free_turn_bbl": round(max(0.0, shell - inbound_planned), 0),
                "excess_bbl": round(excess_bbl, 0),
                "excess_fee_usd": excess_usd,
                "utilization_pct": round((inbound_planned / shell) * 100.0, 1) if shell > 0 else 0.0,
                "mwc_usd": float(t["mwc_usd"]),
                "notice_deadline": t["notice_deadline"],
            }
        )

    # Strip private datetime keys before JSON serialization
    clean_moves = []
    for m in enriched_moves:
        cm = {k: v for k, v in m.items() if not k.startswith("_")}
        clean_moves.append(cm)

    return {
        "movements": clean_moves,
        "alerts": alerts,
        "throughput": throughput_summary,
        "tank_projections": tank_projections,
    }
