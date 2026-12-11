"""Physical blending calculations shared by Studio and Platts. No database or UI dependencies."""
import math
import re

PLANNING_SG_FALLBACK = 0.955
DEFAULT_WALTHER_SLOPE = 3.5
VISC_TEMP_KEYS = {40: "visc40", 50: "visc50", 100: "visc100"}
_TEST_TEMP = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*(?:°|deg(?:rees?)?\.?)?\s*(C(?:elsius)?|F(?:ahrenheit)?)\b", re.I)


def qualified_viscosity_key(row):
    """Canonical key for a kinematic reading. Unknown/conflicting temperatures are not 50°C."""
    key = row.get("key")
    temps = set()
    for field in ("reported_label", "label", "unit"):
        for num, scale in _TEST_TEMP.findall(str(row.get(field) or "")):
            c = float(num) if scale.upper().startswith("C") else (float(num) - 32) * 5 / 9
            temps.add(round(c, 4))
    declared = re.fullmatch(r"visc(\d+)", str(key))
    if declared:
        temps.add(int(declared[1]))
    if len(temps) != 1 or next(iter(temps)) not in VISC_TEMP_KEYS:
        location = "/".join(f"{t:g}°C" for t in sorted(temps)) if temps else "unstated temperature"
        return None, f"Viscosity at {location} not used for 50°C prediction"
    unit = _TEST_TEMP.sub("", str(row.get("unit") or "")).lower()
    unit = re.sub(r"\bat\b|[\s@()^]", "", unit).replace("²", "2")
    if unit not in ("", "cst", "centistokes", "centistoke", "mm2/s", "mm2/sec"):
        return None, f"Viscosity unit {row['unit']} is not kinematic cSt or mm²/s"
    return VISC_TEMP_KEYS[next(iter(temps))], None


def clean_walther_slope(raw):
    try:
        slope = float(raw)
    except (ValueError, TypeError):
        return DEFAULT_WALTHER_SLOPE
    return max(1., min(8., slope)) if math.isfinite(slope) else DEFAULT_WALTHER_SLOPE


def synthetic_viscosity_specs(specs):
    """A forecast snapshot is not a lab measurement, even when old rows lack provenance."""
    return [{**s, "evidence": "predicted"} if s.get("key") in (*VISC_TEMP_KEYS.values(), "visc")
            and s.get("evidence") in (None, "", "measured") else s for s in specs]


def _walther_slope(v1, t1, v2, t2):
    return (_d7152_index(v1) - _d7152_index(v2)) / math.log10((t2 + 273.15) / (t1 + 273.15))


def walther_visc_at_temp(v1, t1_c, t_target_c, v2=None, t2_c=None, default_slope=DEFAULT_WALTHER_SLOPE):
    """D341-style Walther correlation: log10(log10(v + 0.7)) = A − B log10(T in K)."""
    b = (_walther_slope(v1, t1_c, v2, t2_c) if v2 is not None and t2_c is not None
         and abs(t2_c - t1_c) > 1.0 else default_slope)
    return _cst_from_d7152(_d7152_index(v1) - b * math.log10((t_target_c + 273.15) / (t1_c + 273.15)))


def viscosity_at_temp(norm, target_temp_c=50, slope=DEFAULT_WALTHER_SLOPE, censored_mode="at_limit"):
    """Resolve each component at `target_temp_c` (50°C or 40°C) before mixing. Never fit Walther to a bound."""
    t_key = VISC_TEMP_KEYS.get(int(target_temp_c), f"visc{int(target_temp_c)}")
    direct_method = f"at_{int(target_temp_c)}c"

    def result(value, evidence, method, temps, values, note=None, b=None):
        return {"value_cst": value, "evidence": evidence, "method": method, "source_temps_c": temps,
                "source_values_cst": values, "target_temp_c": int(target_temp_c), "walther_slope": b, "note": note}

    r = norm.get(t_key)
    if r and not r["op"] and .2 < r["num"] < float("inf"):
        ev = r.get("evidence") or "measured"
        src = result(r["num"], ev, direct_method, [int(target_temp_c)], [r["num"]], r.get("visc_note"))
        if ev == "predicted" or "coverage_volume_pct" in r:
            src["coverage_volume_pct"] = r.get("coverage_volume_pct")
        return src
    pairs = [(t, norm[k]["num"]) for t, k in VISC_TEMP_KEYS.items() if t != int(target_temp_c) and k in norm
             and not norm[k]["op"] and .3 < norm[k]["num"] < float("inf")]
    if pairs:
        t, v = pairs[0]
        if len(pairs) == 2:
            t2, v2 = pairs[1]
            b = _walther_slope(v, t, v2, t2)
            method, basis = "walther_two_point", "fitted"
        else:
            method, basis, b = "walther_one_point", "assumed", clean_walther_slope(slope)
        try:
            translated = round(walther_visc_at_temp(v, t, float(target_temp_c), default_slope=b), 2)
        except OverflowError:
            translated = None
        if translated is not None and math.isfinite(translated):
            desc = " and ".join(f"{num:g} cSt @ {temp}°C" for temp, num in pairs)
            return {**result(translated, "estimated", method, [p[0] for p in pairs], [p[1] for p in pairs],
                             f"Walther estimate from {desc} ({basis} B={b:.5g})", b),
                    "source_evidence": [norm[VISC_TEMP_KEYS[t]]["evidence"] for t, _ in pairs]}
    # Retain Studio's explicit policy for a known-temperature qualification only.
    if r and r["op"]:
        factor = ({"half_limit": .5, "zero": 0.}.get(censored_mode, 1.) if r["op"] == "<" else 1.)
        if r["num"] * factor > .2:
            return result(r["num"] * factor, "assumption", "reported_bound", [int(target_temp_c)], [r["num"]],
                          f"{int(target_temp_c)}°C reporting bound {r['raw']} cSt used as a planning assumption")
    other_temps = tuple(t for t in VISC_TEMP_KEYS if t != int(target_temp_c))
    issues = [*(norm.get("_viscosity_issues") or []),
              *(f"Censored {t}°C viscosity not used for Walther translation" for t in other_temps
                if VISC_TEMP_KEYS[t] in norm and norm[VISC_TEMP_KEYS[t]]["op"])]
    return result(None, "missing", "unavailable", [], [], "; ".join(issues) or None)


def viscosity_at_50(norm, slope=DEFAULT_WALTHER_SLOPE, censored_mode="at_limit"):
    """Resolve each component before mixing. Do not fit a temperature curve to a reporting bound."""
    return viscosity_at_temp(norm, 50, slope=slope, censored_mode=censored_mode)


def viscosity_at_40(norm, slope=DEFAULT_WALTHER_SLOPE, censored_mode="at_limit"):
    """Resolve each component at 40°C (ISO 8217 Table 1 distillate basis) before mixing."""
    return viscosity_at_temp(norm, 40, slope=slope, censored_mode=censored_mode)


def viscosity_blend_spec(value, basis, sources):
    """COA-shaped model result retaining its input temperatures without claiming a blend measurement."""
    sources = list(sources)
    weights = [(vol, s.get("coverage_volume_pct", 100)) for _, vol, s in sources if s["value_cst"] is not None]
    pct = (min(100., sum(vol * part for vol, part in weights) / sum(vol for _, vol, _ in sources))
           if all(isinstance(part, (int, float)) and 0 <= part <= 100 for _, part in weights) else None)
    notes = [f"{label}: {s['note']}" for label, _, s in sources if s["note"]]
    if pct is None:
        notes.append("Inherited viscosity coverage unknown")
    elif pct < 99.999999:
        notes.append(f"{pct:g}% of input volume represented")
    return {"key": "visc50", "label": "Viscosity @ 50°C", "value": f"{round(value, 1):g}", "unit": "cSt",
            "visc_basis": basis, "evidence": "predicted", "coverage_volume_pct": pct,
            "visc_note": "; ".join(notes) or None,
            "viscosity_sources": [{"source": label, **s} for label, _, s in sources]}


def _vbi_from_cst(v):
    return 14.534 * math.log(math.log(max(v, 0.25) + 0.8)) + 10.975


def _cst_from_vbi(idx):
    return math.exp(math.exp((idx - 10.975) / 14.534)) - 0.8


def _d7152_index(v):
    return math.log10(math.log10(max(float(v), 0.300001) + 0.7))


def _cst_from_d7152(idx):
    return max(0.25, 10.0 ** (10.0 ** idx) - 0.7)


def blend_viscosity(items, basis="vol"):
    """Blend (volume, specific gravity, cSt) triples with known viscosities at the same temperature."""
    if basis not in ("vol", "mass", "linear"):
        raise ValueError("visc_basis must be vol, mass or linear")
    total = numerator = 0.0
    for vol, sg, visc in items:
        weight = vol * sg if basis == "mass" else vol
        idx = (_d7152_index(visc) if basis == "mass" else
               _vbi_from_cst(visc) if basis == "vol" else visc)
        numerator += weight * idx
        total += weight
    idx = numerator / total
    return _cst_from_d7152(idx) if basis == "mass" else _cst_from_vbi(idx) if basis == "vol" else idx


SEDIMENT_LABELS = {
    "tsp": "Total sediment potential (TSP)",
    "tsa": "Total sediment accelerated (TSA)",
    "tse": "Total sediment existent (TSE)",
    "sediment": "Sediment (method unspecified)",
}


def synthetic_sediment(specs):
    """Keep known represented mass in derived sources; never infer it from a synthetic value."""
    return [{**s, "evidence": "baseline", "coverage_mass_pct": 0.0}
            if s.get("key") in SEDIMENT_LABELS and s.get("evidence") != "baseline" else s for s in specs]


def sediment_coverage(row):
    """Unknown representation in an old derived snapshot is not evidence for 100% of its mass."""
    if row.get("evidence") not in ("measured", "reported_bound", "baseline"):
        return 0.0
    val = row.get("coverage_mass_pct", 100.0 if row["evidence"] != "baseline" else 0.0)
    if isinstance(val, bool):
        return 0.0
    try:
        val = float(val)
    except (ValueError, TypeError):
        return 0.0
    return val if math.isfinite(val) and 0 <= val <= 100 else 0.0


def sediment_baselines(mass_norms):
    """Same-method loading on represented mass; never a model of blend stability or a blend COA.

    Coverage denominators include every active stream. A nested reading represents only
    its covered fraction. Numerical limits remain bounds regardless of Studio censor settings.
    """
    mass_norms = list(mass_norms)
    total = sum(m for m, _ in mass_norms)
    result = []
    for key, label in SEDIMENT_LABELS.items():
        parts = [(m * (sediment_coverage(norm[key]) / 100), norm[key])
                 for m, norm in mass_norms if key in norm]
        parts = [(w, row) for w, row in parts if w > 0]
        if not parts:
            continue
        represented = sum(w for w, _ in parts)
        ops = {row["op"] for _, row in parts}
        # With both censor directions there is no finite upper limit. Non-negativity
        # supplies a conservative lower bound of zero for the upper-censored terms only.
        op = "≥" if ">" in ops else "≤" if "<" in ops else ""
        val = sum(w * (0.0 if op == "≥" and row["op"] == "<" else row["num"])
                  for w, row in parts) / represented
        result.append({
            "key": key, "method": key if key != "sediment" else "unspecified",
            "label": label, "unit": "wt%", "value": op + f"{val:.12g}",
            "bound_kind": {"": "point", "≤": "upper", "≥": "lower"}[op],
            "evidence": "baseline", "coverage_mass_pct": min(100.0, 100.0 * (represented / total)),
        })
    return result
