"""Offline binary blend trial. No imports from Scylla and no write access to its database.

freeze: lock predictions using retained-stock results already available.
score: compare that file with later lab reports without fitting anything to them.
See docs/tsp-pilot/README.md for the input templates and interpretation.
"""
import argparse
import csv
import json
import math
import sys
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean


VERSION = "local-tsp-shadow/1"
MODELS = ("linear_mass", "local_curve", "published_grid")
TANKS = ("200-7", "100-16")  # second tank's percentage on the declared basis
COLS = ("lot_200_7", "lot_100_16", "stream_count", "pct_100_16", "basis", "sample_type",
        "sample_id", "report_ref", "revision", "reported_at", "assay", "procedure", "value_wt_pct")

# Sultanbekov et al., Energies 14 (2021) 8422, Table 3, not Table 5's fitted values.
# Rows: measured n-paraffins 55..70 wt%; columns: asphaltenes 0.5..3.5 wt%.
GRID = (
    (.02, .02, .02, .02, .02, .02, .02), (.02, .02, .02, .02, .02, .02, .02),
    (.02, .02, .02, .02, .02, .02, .02), (.02, .02, .02, .02, .02, .02, .11),
    (.02, .02, .02, .03, .02, .05, .21), (.02, .02, .02, .04, .06, .12, .39),
    (.02, .02, .04, .08, .12, .33, .85), (.05, .07, .09, .17, .32, .65, 1.54),
    (.13, .17, .22, .47, .62, 1.28, 2.49), (.20, .23, .35, .69, 1.10, 2.22, 3.50),
    (.25, .41, .62, .98, 1.73, 3.08, 3.75), (.29, .57, 1.01, 1.52, 2.48, 3.19, 3.68),
    (.33, .71, 1.19, 2.18, 2.55, 3.25, 3.70), (.39, .89, 1.59, 2.20, 2.59, 3.22, 3.60),
    (.47, 1.11, 1.56, 2.22, 2.63, 3.22, 3.58), (.58, 1.06, 1.54, 2.17, 2.57, 3.17, 3.61),
)


def number(x, name, lo=0, hi=100):
    try:
        v = float(x)
        if not isinstance(x, bool) and math.isfinite(v) and lo <= v <= hi:
            return v
    except (TypeError, ValueError):
        pass
    raise ValueError(f"{name} must be a number in [{lo}, {hi}]")


def timestamp(raw):
    d = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("reported/freeze timestamps must include an offset or Z")
    return d.astimezone(timezone.utc)


def present(value):
    return isinstance(value, str) and bool(value.strip())


def point(value):
    # Never substitute zero or a detection limit for a pending/bounded TSP.
    if value is None or str(value).strip().lower() in ("", "pending", "nd", "n/d", "trace", "not detected"):
        return None
    if str(value).strip().startswith(("<", ">", "≤", "≥")):
        return None
    return number(value, "reported TSP (wt%)")


def interp(points, x):
    keys = sorted(points)
    if not keys or not keys[0] <= x <= keys[-1]:
        return None
    if x in points:
        return points[x]
    i = bisect_left(keys, x)
    a, b = keys[i-1:i+1]
    return points[a] + (points[b] - points[a]) * (x-a) / (b-a)


def grid(chem, now):
    if not chem:
        return None
    if not (chem.get("comparable_to_table3") is True and chem.get("evidence") == "measured"
            and all(present(chem.get(k)) for k in ("source_ref", "n_paraffins_method", "asphaltenes_method",
                                                    "comparability_note", "available_at"))
            and timestamp(chem["available_at"]) <= now):
        return None
    n = number(chem.get("n_paraffins_wt_pct"), "measured n-paraffins")
    a = number(chem.get("asphaltenes_wt_pct"), "method-qualified asphaltenes")
    if not (55 <= n <= 70 and .5 <= a <= 3.5):
        return None
    return interp({55+i: interp({(j+1)/2: v for j, v in enumerate(row)}, a)
                   for i, row in enumerate(GRID)}, n)


def mass_fraction(pct, plan):
    v = pct / 100
    if plan["basis"] == "mass":
        return v
    d = plan["density_kg_m3"]
    return v*d[TANKS[1]] / ((1-v)*d[TANKS[0]] + v*d[TANKS[1]])


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not set(COLS) <= set(reader.fieldnames or ()):
            raise ValueError(f"{path}: missing required CSV headers; use the pilot template")
        return list(reader)


def reports(rows, plan, frozen_at, phase):
    """Collapse certificate revisions, keeping preparation identity. Never pool methods or lot pairs."""
    excluded = Counter()
    groups = defaultdict(dict)
    for r in rows:
        if (r["lot_200_7"], r["lot_100_16"]) != tuple(plan["lots"][k] for k in TANKS):
            excluded["different_lots"] += 1
            continue
        if r["assay"].strip().lower() != "tsp" or r["procedure"].strip().casefold() != plan["procedure"].strip().casefold():
            excluded["different_assay_or_procedure"] += 1
            continue
        pct = number(r["pct_100_16"], "actual 100-16 percentage")
        kind = r["sample_type"]
        allowed = (("retained_stock",) if pct in (0, 100) else ("hand_blend",)) if phase == "fit" else (plan["sample_type"],)
        if (kind not in allowed or r["basis"] != plan["basis"] or
                int(r["stream_count"]) != (1 if pct in (0, 100) else 2)):
            excluded["different_recipe_basis_or_sample_type"] += 1
            continue
        if phase != "fit" and pct not in plan["target_pct"]:
            excluded["not_frozen_ratio"] += 1
            continue
        if not present(r["sample_id"]) or not present(r["report_ref"]):
            raise ValueError("Every result needs its preparation/sample ID and certificate reference")
        at = timestamp(r["reported_at"])
        if phase == "fit" and at > frozen_at:
            excluded["reported_after_freeze"] += 1
            continue
        rev = int(r["revision"])
        if rev < 1:
            raise ValueError("Use revision 1 or higher")
        entry = (at, pct, point(r["value_wt_pct"]), r["report_ref"])
        series = groups[r["sample_id"].strip()]
        if rev in series and entry != series[rev]:
            raise ValueError("Conflicting copies of the same sample and revision")
        series[rev] = entry
    latest, known_ratios = [], set()
    for sample, series in groups.items():
        versions = [series[k] for k in sorted(series)]
        if len({v[1] for v in versions}) != 1 or any(b[0] < a[0] for a, b in zip(versions, versions[1:])):
            raise ValueError(f"Inconsistent recipe or revision chronology for {sample}")
        at, pct, value, ref = versions[-1]
        if phase == "score" and any(v[0] <= frozen_at and v[2] is not None for v in versions):
            excluded["outcome_already_known_at_freeze"] += 1
            known_ratios.add(pct)
        elif value is None:
            excluded["pending_or_not_a_point"] += 1
        else:
            latest.append({"sample_id": sample, "pct": pct, "value": value, "certificate": ref,
                           "revision": max(series), "available_at": at.isoformat()})
    if known_ratios:
        # A later preparation/revision at a disclosed ratio does not restore blindness.
        eligible = [r for r in latest if r["pct"] not in known_ratios]
        excluded["repeat_of_disclosed_ratio"] += len(latest) - len(eligible)
        latest = eligible
    return latest, dict(excluded)


def freeze(plan, rows, at):
    if (not present(plan.get("study_id")) or set(plan.get("lots", {})) != set(TANKS)
            or not all(present(v) for v in plan["lots"].values())):
        raise ValueError("Supply the study ID and the retained lot IDs for exactly 200-7 and 100-16")
    if not present(plan.get("procedure")) or plan.get("basis") not in ("mass", "volume"):
        raise ValueError("Supply the thermal TSP procedure and the lab's mass or volume basis")
    if plan.get("sample_type") not in ("hand_blend", "final_composite"):
        raise ValueError("Score a hand blend or a representative final composite; not a tank level")
    if plan["basis"] == "volume":
        number(plan.get("reference_temperature_c"), "common density reference temperature (°C)", -50, 150)
        if not present(plan.get("density_source_ref")):
            raise ValueError("Volume plans require measured stock densities and their source")
        d = {k: number(plan.get("density_kg_m3", {}).get(k), f"{k} density kg/m³", 1, 2000) for k in TANKS}
        plan = {**plan, "density_kg_m3": d}
    targets = [number(v, "held-out percentage") for v in plan["target_pct"]]
    if not targets or len(set(targets)) != len(targets) or any(t in (0, 100) for t in targets):
        raise ValueError("Declare unique, interior holdout ratios")
    threshold = number(plan.get("limit_wt_pct", .10), "TSP maximum")
    band = plan.get("error_band_wt_points")
    plan = {**plan, "target_pct": targets, "limit_wt_pct": threshold,
            "error_band_wt_points": None if band is None else number(band, "predeclared error-band half-width")}
    readings, excluded = reports(rows, plan, at, "fit")
    anchors = defaultdict(list)
    for r in readings:
        if r["pct"] in targets:
            raise ValueError("A held-out ratio is already in calibration: keep all of its repeats blind")
        anchors[mass_fraction(r["pct"], plan)].append(r["value"])
    knots = {x: mean(vals) for x, vals in anchors.items()}
    preds = []
    for pct in targets:
        x = mass_fraction(pct, plan)
        # A two-endpoint 'curve' adds no information beyond the linear baseline.
        has_interior = any(0 < k < 1 for k in knots)
        chem = next((v for v in plan.get("chemistry", []) if v.get("pct_100_16") == pct), None)
        preds.append({"pct": pct, "mass_fraction_100_16": x,
                      "linear_mass": interp({k: knots[k] for k in (0., 1.)}, x) if {0., 1.} <= knots.keys() else None,
                      "local_curve": interp(knots, x) if has_interior else None,
                      "published_grid": grid(chem, at)})
    for p in preds:
        for model in MODELS:
            if p[model] is not None:
                p[model] = round(p[model], 12)  # prevent a float ulp from changing an inclusive limit
    return {"version": VERSION, "frozen_at": at.isoformat(), "plan": plan, "calibration": readings,
            "excluded_calibration": excluded, "predictions": preds}


def metrics(groups, model):
    observed = [r for r in groups if r["observed_mean"] is not None]
    covered = [r for r in observed if r[model] is not None]
    deltas = [r[model] - r["observed_mean"] for r in covered]
    banded = [r for r in covered if r["error_band"] is not None]
    return {"planned_groups": len(groups), "quantified_groups": len(observed), "predicted_and_scored": len(covered),
            "prediction_coverage": len(covered)/len(observed) if observed else None,
            "bias_wt_points": mean(deltas) if covered else None,
            "mae_wt_points": mean(map(abs, deltas)) if covered else None,
            # Report a miss if *any* independently prepared repeat crosses the limit.
            "false_pass_groups": sum(r[model] <= r["limit"] < r["observed_max"] for r in covered),
            "false_fail_groups": sum(r["observed_min"] <= r["limit"] < r[model] for r in covered),
            "groups_with_prespecified_band": len(banded),
            "all_repeats_in_band_fraction": mean(max(abs(r[model]-r[k]) for k in ("observed_min", "observed_max"))
                                                 <= r["error_band"] + 1e-12 for r in banded) if banded else None}


def score(forecasts, rows, cutoff=None):
    groups, exclusions, seen, calibration_ids, used = [], {}, set(), set(), set()
    earlier_lots = set()
    for f in forecasts:
        if f["version"] != VERSION:
            raise ValueError("Unsupported frozen forecast format")
        plan = f["plan"]
        pair = tuple(plan["lots"][t] for t in TANKS)
        calibration_ids.update((pair, r["sample_id"]) for r in f["calibration"])
        if cutoff and timestamp(f["frozen_at"]) < cutoff:
            earlier_lots.update(zip(TANKS, pair))
    for f in sorted(forecasts, key=lambda a: timestamp(a["frozen_at"])):
        plan, at = f["plan"], timestamp(f["frozen_at"])
        pair = tuple(plan["lots"][t] for t in TANKS)
        readings, excluded = reports(rows, plan, at, "score")
        if plan["study_id"] in exclusions:
            raise ValueError("Each frozen study must have a unique ID")
        exclusions[plan["study_id"]] = excluded
        cohort = ("all" if not cutoff else "earlier" if at < cutoff else
                  "later_shared_lot" if any(k in earlier_lots for k in zip(TANKS, pair)) else "later_distinct_lots")
        for p in f["predictions"]:
            key = pair, plan["sample_type"], plan["procedure"].casefold(), round(p["mass_fraction_100_16"], 9)
            if key in seen:
                raise ValueError("Multiple forecasts for the same lot, ratio and sample type; select one")
            seen.add(key)
            selected = [r for r in readings if r["pct"] == p["pct"]]
            for r in selected:
                ident = pair, r["sample_id"]
                if ident in calibration_ids or ident in used:
                    raise ValueError(f"Sample {r['sample_id']} was reused; not an independent holdout")
                used.add(ident)
            vals = [r["value"] for r in selected]
            groups.append({**p, "study_id": plan["study_id"], "lots": pair, "frozen_at": f["frozen_at"],
                           "cohort": cohort, "sample_type": plan["sample_type"], "basis": plan["basis"],
                           "limit": plan["limit_wt_pct"], "error_band": plan["error_band_wt_points"],
                           "preparations": selected, "observed_mean": mean(vals) if vals else None,
                           "observed_min": min(vals, default=None), "observed_max": max(vals, default=None)})
    def summary(data):
        shared = [g for g in data if g["linear_mass"] is not None and g["local_curve"] is not None]
        return {"source_lot_pairs": len({g["lots"] for g in data}),
                "models": {k: metrics(data, k) for k in MODELS},
                "paired_baseline_vs_curve": {k: metrics(shared, k) for k in MODELS[:2]}}
    return {"mode": "offline_only", "groups": groups, "excluded_by_study": exclusions,
            "overall": summary(groups),
            "by_sample_type": {s: summary([g for g in groups if g["sample_type"] == s])
                               for s in sorted({g["sample_type"] for g in groups})},
            "by_cohort": {c: summary([g for g in groups if g["cohort"] == c])
                          for c in sorted({g["cohort"] for g in groups})}}


def load(path):
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="action", required=True)
    p = cmds.add_parser("freeze", help="write a new prospective prediction file; never overwrite")
    for name in ("plan", "calibration_csv", "output"):
        p.add_argument(name, type=Path)
    p = cmds.add_parser("score", help="print grouped held-out results as JSON")
    p.add_argument("actuals_csv", type=Path)
    p.add_argument("forecasts", nargs="+", type=Path)
    p.add_argument("--holdout-after", help="UTC timestamp separating earlier and later source lots")
    args = parser.parse_args(argv)
    try:
        if args.action == "freeze":
            f = freeze(load(args.plan), read_csv(args.calibration_csv), datetime.now(timezone.utc))
            text = json.dumps(f, indent=2, allow_nan=False)
            with args.output.open("x", encoding="utf-8") as out:
                out.write(text + "\n")
            print(f"Frozen {len(f['predictions'])} shadow prediction(s) in {args.output}")
        else:
            report = score([load(p) for p in args.forecasts], read_csv(args.actuals_csv),
                           timestamp(args.holdout_after) if args.holdout_after else None)
            print(json.dumps(report, indent=2, allow_nan=False))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main(sys.argv[1:])
