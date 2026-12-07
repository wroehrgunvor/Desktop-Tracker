"""Reconcile a Charybdis recipe with planned tank legs, never with deal or measurement records."""
import hashlib
import json
from collections import defaultdict

from fastapi import HTTPException


def draws(components):
    out = defaultdict(float)
    for c in components:
        if c["source_kind"] == "TANK" and c["tank_id"] and (c["volume_bbl"] or 0) > 0:
            out[c["tank_id"]] += c["volume_bbl"]
    return {k: round(v, 2) for k, v in out.items()}


def plan(conn, mid, mode, sources, receiver, total):
    move = conn.execute("SELECT * FROM movements WHERE id=?", (mid,)).fetchone()
    if not move or move["movement_type"] == "BOOKOUT" or move["stage"] == "Actualized":
        raise HTTPException(422, "Choose an open physical movement to allocate.")
    if not sources:
        raise HTTPException(422, "Add at least one shore tank draw.")
    xfer = move["movement_type"] == "TANK TRANSFER"
    targets = {tid: -v for tid, v in sources.items()}
    if mode == "two_step_platts" or xfer:
        if not receiver or not any(t != receiver for t in sources):
            raise HTTPException(422, "Select a receiving tank and at least one different source tank.")
        if mode == "two_step_platts":
            if xfer:
                raise HTTPException(422, "A two-step load needs an outbound movement, not a transfer.")
            targets = {receiver: -round(total or sum(v for t, v in sources.items() if t != receiver), 2)}
        else:
            targets.pop(receiver, None)
            targets[receiver] = -sum(targets.values())
    legs = [dict(r) for r in conn.execute("SELECT * FROM tank_legs WHERE movement_id=? ORDER BY id", (mid,))]
    by_tank = defaultdict(list)
    for leg in legs:
        by_tank[leg["tank_id"]].append(leg)
    ops, rows, conflicts = [], [], []
    for tid in dict.fromkeys([*targets, *by_tank]):
        group = by_tank[tid]
        # An outbound allocation does not change positive receipt legs on the same movement.
        eligible = [l for l in group if xfer or (l["actual_bbl"] if l["actual_bbl"] is not None
                    else l["planned_bbl"] if l["planned_bbl"] is not None else l["bol_bbl"] or 0) <= 0]
        fixed = [l for l in eligible if l["actual_bbl"] is not None]
        editable = [l for l in eligible if l["actual_bbl"] is None]
        actual = sum(l["actual_bbl"] for l in fixed)
        desired = targets.get(tid, 0)
        # A plain load can have finished draws not in the recipe for its remaining tanks.
        # A transfer or single-tank preblend, however, must still balance as modeled.
        remainder = (0 if tid not in targets and not xfer and mode != "two_step_platts"
                     else round(desired - actual, 2))
        if fixed and remainder and (not editable or remainder * desired <= 0 or actual * desired < 0):
            # Never invent a second draw beside an actual, including a recorded actual of zero.
            conflicts.append(f"Tank {tid}: recorded {actual:,.2f} bbl; recipe calls for {desired:,.2f}. "
                             "Keep the recorded amount in the recipe.")
        if not eligible and not desired:
            continue
        for i, leg in enumerate(editable):
            value = remainder if i == 0 and remainder else None
            if value is None and all(leg[k] is None for k in ("bol_bbl", "measured_sg", "notes")):
                ops.append(("delete", leg["id"], None))
            elif value != leg["planned_bbl"]:
                ops.append(("update", leg["id"], value))
        if remainder and not editable and not fixed:
            ops.append(("insert", tid, remainder))
        rows.append({"tank_id": tid, "old_plan": sum(l["planned_bbl"] or 0 for l in editable),
                     "new_plan": remainder if editable or not fixed else 0,
                     "actual": actual if fixed else None})
    snapshot = [mid, move["move_date"], move["stage"], legs, targets]
    return {"move_code": move["move_code"], "rows": rows, "conflicts": conflicts,
            "token": hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()}, ops


def apply(conn, mid, mode, sources, receiver, total, payload, note):
    preview, ops = plan(conn, mid, mode, sources, receiver, total)
    if payload.get("preview_token") and payload["preview_token"] != preview["token"]:
        raise HTTPException(409, "Allocation changed since preview. Reopen the preview to see the current legs.")
    if preview["conflicts"]:
        raise HTTPException(409, " ".join(preview["conflicts"]))
    for op, key, value in ops:
        if op == "delete":
            conn.execute("DELETE FROM tank_legs WHERE id=?", (key,))
        elif op == "update":
            conn.execute("UPDATE tank_legs SET planned_bbl=? WHERE id=?", (value, key))
        else:
            conn.execute("INSERT INTO tank_legs (movement_id,tank_id,planned_bbl,notes) VALUES (?,?,?,?)",
                         (mid, key, value, note))
