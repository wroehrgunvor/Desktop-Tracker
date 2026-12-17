"""Reconcile source observations with the movement, without treating a repeat import as consent.

Callers supply proposed values from the original evidence. A choice is valid only for the same
source, movement, field and pair of values. No migration infers provenance for historical data.
"""
import hashlib
import json

from .constants import inspector_list


LABELS = {
    "nominated_at": "Nomination", "tendered_at": "Ready / NOR", "berthed_at": "Berthed",
    "terminal_cleared_at": "Terminal clearance / call dock", "commenced_at": "Pumping started",
    "completed_at": "Pumping completed", "hose_off_at": "Hose off", "departed_at": "Vessel departure",
    "line_cleared_at": "Shore line clearance", "pause_hours": "Pause hours", "pause_reason": "Pause reason",
    "corridor_id": "Line", "multi_grade": "Multi-grade", "inspector": "Inspector",
    "bostco_order_nbr": "BOSTCO order",
}


def result():
    return {"linked": [], "changed": [], "review": [], "delays": []}


def merge(*results):
    # One current review per source even across overlapping files; changes are the actual writes
    # in the transaction, and a linked delay remains one record regardless of how many sources cite it.
    links, changes, reviews, delays = {}, {}, {}, {}
    for r in results:
        key = lambda e: (e["source"], e["source_id"])
        for source in {key(e) for e in r["linked"] + r["review"]}:
            reviews[source] = []
        for e in r["linked"]:
            links[key(e)] = {**e, "new": e["new"] or links.get(key(e), {}).get("new", False)}
        for e in r["review"]:
            reviews[key(e)].append(e)
        changes.update((e["token"], e) for e in r["changed"])
        delays.update((d["id"], d) for d in r["delays"])
    return {"linked": list(links.values()), "changed": list(changes.values()),
            "review": [e for batch in reviews.values() for e in batch], "delays": list(delays.values())}


def source(kind, sid, label, movement=None):
    return {"source": kind, "source_id": sid, "source_label": label,
            "movement_id": movement["id"] if movement else None,
            "move_code": movement["move_code"] if movement else None}


def document(doc, movement):
    return {**source("document", doc["id"], doc["filename"], movement), "evidence_key": doc["sha256"]}


def linked(conn, out, ref, new=False):
    out["linked"].append({**ref, "new": bool(new)})
    seen = {d["id"] for d in out["delays"]}
    out["delays"].extend(dict(r) for r in conn.execute(
        "SELECT id, movement_id, category, summary, lost_hours FROM movement_delays WHERE movement_id=? ORDER BY id",
        (ref["movement_id"],)) if r["id"] not in seen)


def item(ref, field, label, current, incoming, extra=None):
    token = hashlib.sha256(json.dumps([ref["source"], ref["source_id"], ref["movement_id"],
                                       ref.get("evidence_key"), field, current, incoming, extra],
                                      sort_keys=True).encode()).hexdigest()
    return {**ref, "field": field, "label": label, "current": current, "incoming": incoming, "token": token}


def kept(conn, entry):
    return conn.execute(
        "SELECT 1 FROM import_review_choices WHERE movement_id=? AND source=? AND source_id=? AND field=? AND token=?",
        tuple(entry[k] for k in ("movement_id", "source", "source_id", "field", "token"))).fetchone() is not None


def keep(conn, entry):
    conn.execute(
        "INSERT INTO import_review_choices(movement_id,source,source_id,field,token) VALUES(?,?,?,?,?) "
        "ON CONFLICT(movement_id,source,source_id,field) DO UPDATE SET token=excluded.token",
        tuple(entry[k] for k in ("movement_id", "source", "source_id", "field", "token")))


def apply_field(conn, entry):
    field = entry["field"]
    if field not in LABELS:
        raise ValueError("Not a movement observation")
    conn.execute(f"UPDATE movements SET {field}=?, updated_at=strftime('%Y-%m-%dT%H:%M:%S','now','localtime') "
                 "WHERE id=?", (entry["incoming"], entry["movement_id"]))


def reconcile(conn, ref, movement, proposals, *, write=True):
    """Return (blank fills, discrepancies); preview is read-only. Only actual blanks auto-fill."""
    fills, conflicts = [], []
    for field, incoming in proposals.items():
        if field not in LABELS or field not in movement or incoming in (None, ""):
            continue
        current = movement[field]
        if current == incoming or (field.endswith("_at") and str(current) == f"{incoming}:00"):
            continue
        if field == "inspector" and str(incoming).strip().upper() in inspector_list(current):
            continue
        entry = item(ref, field, LABELS[field], current, incoming)
        if kept(conn, entry):
            continue
        if current is None or (isinstance(current, str) and not current.strip()):
            if write:
                apply_field(conn, entry)
            fills.append(entry)
        else:
            conflicts.append(entry)
    return fills, conflicts
