"""Charybdis Blending Engine: petroleum quality models, sensitivity sweeps, and pure-Python LP optimization.

Implements:
  - Refutas (volume-fraction) and ASTM D7152 (mass-fraction) Viscosity Blending Index (VBI),
    equivalent to OMS omsQLibs Fuel Oil Viscosity Index, plus ASTM D341 Walther cross-temperature translation.
  - OMS Scaled Rankine Flash Point Blending Index (Ethyl x=-0.06, Texaco x=-0.07, or conservative min).
  - OMS Scaled Rankine Pour / Cloud Point Blending Index (Ethyl x=0.08, Generic ASTM D5949, or conservative max).
  - Volumetric vs. gravimetric mass-balance weighting across HELM's 37-spec COA catalog.
  - Derived ISO 8217 CCAI and Asphaltene / Paraffinic compatibility screening.
  - Expanded Platts Americas specification profiles + custom contract target limits.
  - 2-component closed-form algebraic target inversion, 21-point mixing-ratio sensitivity sweep,
    and a zero-dependency Two-Phase Simplex LP solver with OMS-style soft-constraint slack diagnostics.
"""
from __future__ import annotations

import copy
import json
import math
from typing import Any

from . import coa
from .constants import API_MAX, API_MIN, api_from_sg, bbl_per_mt, default_bbl_per_unit, sg_from_api
from .platts_specs import (
    PLATTS_PROFILES,
    _c_to_f,
    _check_bounds,
    _cst_from_vbi,
    _extract_normalized,
    _f_to_c,
    _format_limit,
    _parse_specs_list,
    _vbi_from_cst,
)

# --------------------------------------------------------------------------- Expanded Americas & Custom Profiles

EXTRA_PROFILES: dict[str, dict] = {
    "NYH_NO6_10": {
        "code": "NYH_NO6_10",
        "name": "FO No. 6 1.0%S NYH",
        "short_name": "NYH No. 6 1.0%S",
        "symbols": "PUAAO00",
        "basis": "USAC NYH Utility No. 6 · max 1.00% S · min 10.0 °API · max 60°F Pour",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 1.00, "guard_max": 0.95, "short": "S"},
            {"key": "api", "label": "API gravity", "unit": "°API", "min": 10.0, "max": 19.0,
             "guard_min": 10.4, "guard_max": 18.6, "slider": "api_slider", "short": "API"},
            {"key": "visc50", "label": "Viscosity @ 50°C", "unit": "cSt", "min": 65.0, "max": 425.0,
             "guard_min": 75.0, "guard_max": 400.0, "slider": "visc_slider", "short": "Visc"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.8,
             "slider": "flash_slider", "short": "Flash"},
            {"key": "pour", "label": "Pour point", "kind": "temp", "max_c": 15.6, "guard_max_c": 13.0, "short": "Pour"},
            {"key": "alsi", "label": "Al + Si (cat fines)", "unit": "mg/kg", "max": 80.0, "guard_max": 72.0, "short": "Al+Si"},
            {"key": "water", "label": "Water", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "Water"},
            {"key": "bsw", "label": "BS&W", "unit": "vol%", "max": 1.00, "guard_max": 0.85, "short": "BS&W"},
            {"key": "sediment", "label": "Total Sediment", "unit": "wt%", "max": 0.10, "guard_max": 0.08, "short": "TSP"},
            {"key": "ash", "label": "Ash", "unit": "wt%", "max": 0.10, "guard_max": 0.085, "short": "Ash"},
            {"key": "vanadium", "label": "Vanadium", "unit": "mg/kg", "max": 150.0, "guard_max": 135.0, "short": "V"},
            {"key": "sodium", "label": "Sodium", "unit": "mg/kg", "max": 60.0, "guard_max": 52.0, "short": "Na"},
            {"key": "asphaltenes", "label": "Asphaltenes", "unit": "wt%", "max": 8.0, "guard_max": 7.2, "short": "Asph"},
        ],
    },
    "USGC_VGO_05": {
        "code": "USGC_VGO_05",
        "name": "USGC Low-Sulfur VGO 0.5%S",
        "short_name": "USGC VGO 0.5%S",
        "symbols": "AAYMW00",
        "basis": "USGC FCC Feed VGO · max 0.50% S · min 180°F Aniline · max 0.70% CCR",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 0.50, "guard_max": 0.47, "short": "S"},
            {"key": "api", "label": "API gravity", "unit": "°API", "min": 21.0, "max": 30.0,
             "guard_min": 21.5, "guard_max": 29.5, "short": "API"},
            {"key": "aniline", "label": "Aniline point", "kind": "temp", "min_c": 82.2, "guard_min_c": 84.0, "short": "Aniline"},
            {"key": "carbon", "label": "Carbon residue (CCR)", "unit": "wt%", "max": 0.70, "guard_max": 0.62, "short": "CCR"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 65.6, "guard_min_c": 68.0, "short": "Flash"},
            {"key": "bsw", "label": "BS&W", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "BS&W"},
            {"key": "vanadium", "label": "Vanadium", "unit": "mg/kg", "max": 1.0, "guard_max": 0.8, "short": "V"},
            {"key": "nickel", "label": "Nickel", "unit": "mg/kg", "max": 1.0, "guard_max": 0.8, "short": "Ni"},
            {"key": "sodium", "label": "Sodium", "unit": "mg/kg", "max": 1.0, "guard_max": 0.8, "short": "Na"},
        ],
    },
    "USGC_VGO_20": {
        "code": "USGC_VGO_20",
        "name": "USGC High-Sulfur VGO 2.0%S",
        "short_name": "USGC VGO 2.0%S",
        "symbols": "AUVGO00",
        "basis": "USGC High-Sulfur VGO · max 2.00% S · min 180°F Aniline · max 0.70% CCR",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 2.00, "guard_max": 1.90, "short": "S"},
            {"key": "api", "label": "API gravity", "unit": "°API", "min": 19.0, "max": 28.0,
             "guard_min": 19.5, "guard_max": 27.5, "short": "API"},
            {"key": "aniline", "label": "Aniline point", "kind": "temp", "min_c": 82.2, "guard_min_c": 84.0, "short": "Aniline"},
            {"key": "carbon", "label": "Carbon residue (CCR)", "unit": "wt%", "max": 0.70, "guard_max": 0.62, "short": "CCR"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 65.6, "guard_min_c": 68.0, "short": "Flash"},
            {"key": "bsw", "label": "BS&W", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "BS&W"},
        ],
    },
    "USGC_LS_SRFO": {
        "code": "USGC_LS_SRFO",
        "name": "USGC Straight Run LSFO 0.3%S",
        "short_name": "LS Straight Run",
        "symbols": "AALGK00",
        "basis": "USGC Straight Run Fuel Oil · max 0.30% S · 20–22 °API · max 60°F Pour",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 0.30, "guard_max": 0.28, "short": "S"},
            {"key": "api", "label": "API gravity", "unit": "°API", "min": 20.0, "max": 22.0,
             "guard_min": 20.2, "guard_max": 21.8, "short": "API"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 65.6, "guard_min_c": 68.0, "short": "Flash"},
            {"key": "pour", "label": "Pour point", "kind": "temp", "max_c": 15.6, "guard_max_c": 13.0, "short": "Pour"},
            {"key": "bsw", "label": "BS&W", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "BS&W"},
        ],
    },
    "LATAM_FO_16": {
        "code": "LATAM_FO_16",
        "name": "LatAm / Colombia Fuel Oil 1.6%S",
        "short_name": "LatAm FO 1.6%S",
        "symbols": "PUAXA00",
        "basis": "FOB Colombia / Caribbean Fuel Oil · max 1.60% S · max 380 cSt @ 50°C",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 1.60, "guard_max": 1.52, "short": "S"},
            {"key": "visc50", "label": "Viscosity @ 50°C", "unit": "cSt", "max": 380.0, "guard_max": 360.0, "short": "Visc"},
            {"key": "density_api", "label": "Density / API", "max_density": 991.0, "guard_density": 989.0,
             "min_api": 11.3, "guard_api": 11.8, "short": "API/Dens"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.8, "short": "Flash"},
            {"key": "pour", "label": "Pour point", "kind": "temp", "max_c": 30.0, "guard_max_c": 26.7, "short": "Pour"},
            {"key": "water", "label": "Water", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "Water"},
            {"key": "alsi", "label": "Al + Si (cat fines)", "unit": "mg/kg", "max": 60.0, "guard_max": 52.0, "short": "Al+Si"},
        ],
    },
    "CUSTOM": {
        "code": "CUSTOM",
        "name": "Custom Contract Target Specs",
        "short_name": "Custom Specs",
        "symbols": "CUSTOM",
        "basis": "User-defined min / max contract limits",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "rules": [],
    },
}

BLEND_PROFILES: dict[str, dict] = {**PLATTS_PROFILES, **EXTRA_PROFILES}

def _profile_envelope(p: dict) -> dict:
    """Numeric limit envelope for plotting spec windows & bullet gauges in HELM and Charybdis."""
    env: dict[str, float | None] = {
        "sulfur_max": None,
        "sulfur_guard_max": None,
        "visc50_min": None,
        "visc50_max": None,
        "visc50_guard_min": None,
        "visc50_guard_max": None,
        "api_min": None,
        "api_max": None,
        "density_max": None,
        "flash_min_f": None,
        "pour_max_f": None,
        "alsi_max": None,
    }
    for r in p.get("rules", []):
        k = r["key"]
        if k == "sulfur":
            env["sulfur_max"] = r.get("max")
            env["sulfur_guard_max"] = r.get("guard_max")
        elif k == "visc50":
            env["visc50_min"] = r.get("min")
            env["visc50_max"] = r.get("max")
            env["visc50_guard_min"] = r.get("guard_min")
            env["visc50_guard_max"] = r.get("guard_max")
        elif k == "density_api":
            env["api_min"] = r.get("min_api")
            env["density_max"] = r.get("max_density")
        elif k == "api":
            env["api_min"] = r.get("min")
            env["api_max"] = r.get("max")
        elif k == "density":
            env["density_max"] = r.get("max")
        elif k == "flash" and r.get("min_c") is not None:
            env["flash_min_f"] = round(r["min_c"] * 9.0 / 5.0 + 32.0, 1)
        elif k == "pour" and r.get("max_c") is not None:
            env["pour_max_f"] = round(r["max_c"] * 9.0 / 5.0 + 32.0, 1)
        elif k == "alsi":
            env["alsi_max"] = r.get("max")
    return env


BLEND_PROFILE_META = [
    {
        "code": p["code"],
        "name": p["name"],
        "short_name": p["short_name"],
        "symbols": p["symbols"],
        "basis": p["basis"],
        "forbid_hand_blend": bool(p.get("forbid_hand_blend")),
        "in_platts_deal": p["code"] in PLATTS_PROFILES,
        "envelope": _profile_envelope(p),
    }
    for p in BLEND_PROFILES.values()
]

DEFAULT_MODEL_CONFIG = {
    "visc_basis": "vol",       # 'vol' (Classic Refutas / OMS) | 'mass' (ASTM D7152)
    "flash_method": "ethyl",   # 'ethyl' (x=-0.06) | 'texaco' (x=-0.07) | 'min'
    "pour_method": "ethyl",    # 'ethyl' (x=0.08) | 'generic' (1/12.8852) | 'max'
    "censored_mode": "at_limit",  # 'at_limit' (<0.05 -> 0.05) | 'half_limit' (<0.05 -> 0.025)
}

CUSTOM_RULE_CATALOG = {
    "sulfur": {"label": "Sulfur", "unit": "wt%", "short": "S"},
    "visc50": {"label": "Viscosity @ 50°C", "unit": "cSt", "short": "Visc"},
    "visc40": {"label": "Viscosity @ 40°C", "unit": "cSt", "short": "Visc 40"},
    "visc100": {"label": "Viscosity @ 100°C", "unit": "cSt", "short": "Visc 100"},
    "api": {"label": "API gravity", "unit": "°API", "short": "API"},
    "density": {"label": "Density @ 15°C", "unit": "kg/m³", "short": "Dens"},
    "flash": {"label": "Flash point", "kind": "temp", "short": "Flash"},  # bounds entered in °F by default
    "pour": {"label": "Pour point", "kind": "temp", "short": "Pour"},     # bounds entered in °F by default
    "aniline": {"label": "Aniline point", "kind": "temp", "short": "Aniline"},
    "alsi": {"label": "Al + Si (cat fines)", "unit": "mg/kg", "short": "Al+Si"},
    "water": {"label": "Water", "unit": "vol%", "short": "Water"},
    "bsw": {"label": "BS&W", "unit": "vol%", "short": "BS&W"},
    "sediment": {"label": "TSP / Sediment", "unit": "wt%", "short": "TSP"},
    "carbon": {"label": "Carbon residue (MCR)", "unit": "wt%", "short": "MCR"},
    "ash": {"label": "Ash", "unit": "wt%", "short": "Ash"},
    "vanadium": {"label": "Vanadium", "unit": "mg/kg", "short": "V"},
    "sodium": {"label": "Sodium", "unit": "mg/kg", "short": "Na"},
    "nickel": {"label": "Nickel", "unit": "mg/kg", "short": "Ni"},
    "asphaltenes": {"label": "Asphaltenes", "unit": "wt%", "short": "Asph"},
    "h2s": {"label": "H2S", "unit": "mg/kg", "short": "H2S"},
    "tan": {"label": "Acid number", "unit": "mg KOH/g", "short": "TAN"},
    "ccai": {"label": "CCAI", "unit": "", "short": "CCAI"},
}


def clean_model_config(raw: Any) -> dict:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    out = dict(DEFAULT_MODEL_CONFIG)
    if raw.get("visc_basis") in ("vol", "mass"):
        out["visc_basis"] = raw["visc_basis"]
    if raw.get("flash_method") in ("ethyl", "texaco", "min"):
        out["flash_method"] = raw["flash_method"]
    if raw.get("pour_method") in ("ethyl", "generic", "max"):
        out["pour_method"] = raw["pour_method"]
    if raw.get("censored_mode") in ("at_limit", "half_limit"):
        out["censored_mode"] = raw["censored_mode"]
    return out


def clean_custom_limits(raw: Any) -> dict[str, dict]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict] = {}
    for k, bounds in raw.items():
        if k not in CUSTOM_RULE_CATALOG or not isinstance(bounds, dict):
            continue
        entry: dict[str, Any] = {}
        for bk in ("min", "max"):
            v = bounds.get(bk)
            if v is None or v == "":
                continue
            try:
                entry[bk] = float(v)
            except (TypeError, ValueError):
                continue
        if bounds.get("scale") in ("C", "F"):
            entry["scale"] = bounds["scale"]
        if entry.get("min") is not None or entry.get("max") is not None:
            out[k] = entry
    return out


def build_effective_profile(profile_code: str | None, custom_limits: dict | None = None) -> dict:
    """Return a profile dict merging `BLEND_PROFILES[code]` with any `custom_limits` overrides."""
    code = (profile_code or "USGC_MF_05").strip().upper()
    base = copy.deepcopy(BLEND_PROFILES.get(code, BLEND_PROFILES["USGC_MF_05"]))
    clim = clean_custom_limits(custom_limits)
    if not clim:
        return base

    by_key = {r["key"]: r for r in base["rules"]}
    for k, b in clim.items():
        meta = CUSTOM_RULE_CATALOG[k]
        is_temp = meta.get("kind") == "temp"
        scale = b.get("scale", "F")
        if is_temp:
            rule = by_key.get(k) or {"key": k, "label": meta["label"], "kind": "temp", "short": meta["short"]}
            rule.pop("min_c", None)
            rule.pop("max_c", None)
            rule.pop("guard_min_c", None)
            rule.pop("guard_max_c", None)
            if "min" in b:
                rule["min_c"] = round(b["min"] if scale == "C" else _f_to_c(b["min"]), 2)
            if "max" in b:
                rule["max_c"] = round(b["max"] if scale == "C" else _f_to_c(b["max"]), 2)
            by_key[k] = rule
        else:
            # If overriding 'api' on a profile that uses 'density_api', replace density_api with explicit api
            if k == "api" and "density_api" in by_key and "min" in b:
                by_key.pop("density_api", None)
            rule = by_key.get(k) or {"key": k, "label": meta["label"], "unit": meta["unit"], "short": meta["short"]}
            rule.pop("min", None)
            rule.pop("max", None)
            rule.pop("guard_min", None)
            rule.pop("guard_max", None)
            if "min" in b:
                rule["min"] = b["min"]
            if "max" in b:
                rule["max"] = b["max"]
            by_key[k] = rule

    base["rules"] = list(by_key.values())
    return base


# --------------------------------------------------------------------------- Physics & Quality Index Helpers

def walther_visc_at_temp(v1: float, t1_c: float, t_target_c: float, v2: float | None = None, t2_c: float | None = None) -> float:
    """ASTM D341 Walther viscosity-temperature equation: log10(log10(v + 0.7)) = A - B * log10(T_K)."""
    def w(v: float) -> float:
        return math.log10(math.log10(max(v, 0.21) + 0.7))

    def inv_w(w_val: float) -> float:
        return max(0.25, (10.0 ** (10.0 ** w_val)) - 0.7)

    tk1 = t1_c + 273.15
    tkt = t_target_c + 273.15
    w1 = w(v1)
    if v2 is not None and t2_c is not None and abs(t2_c - t1_c) > 1.0:
        tk2 = t2_c + 273.15
        w2 = w(v2)
        b_slope = (w1 - w2) / (math.log10(tk2) - math.log10(tk1))
    else:
        # Typical petroleum distillate / fuel oil Walther slope B ~ 3.5
        b_slope = 3.5
    wt = w1 - b_slope * (math.log10(tkt) - math.log10(tk1))
    return inv_w(wt)


def flash_index(flash_f: float, method: str = "ethyl") -> float:
    """OMS Scaled Rankine Flash Point Index (pp. 34-35). Scale = 600 °R prevents float underflow."""
    x = -0.07 if method == "texaco" else -0.06
    r = max(flash_f + 460.0, 480.0)
    return (r / 600.0) ** (1.0 / x)


def flash_from_index(idx: float, method: str = "ethyl") -> float:
    x = -0.07 if method == "texaco" else -0.06
    return 600.0 * (max(idx, 1e-12) ** x) - 460.0


def pour_index(pour_f: float, method: str = "ethyl") -> float:
    """OMS Scaled Rankine Pour / Cloud Point Index (pp. 36-38). Scale = 500 °R."""
    x = (1.0 / 12.8852) if method == "generic" else 0.08
    r = max(pour_f + 460.0, 360.0)
    return (r / 500.0) ** (1.0 / x)


def pour_from_index(idx: float, method: str = "ethyl") -> float:
    x = (1.0 / 12.8852) if method == "generic" else 0.08
    return 500.0 * (max(idx, 1e-12) ** x) - 460.0


def calc_ccai(density_15_kgm3: float, visc50_cst: float) -> float:
    """ISO 8217 Calculated Carbon Aromaticity Index from Density @ 15°C (kg/m³) and Viscosity @ 50°C (cSt)."""
    if visc50_cst <= 0.2:
        return round(density_15_kgm3 - 80.6, 1)
    return round(density_15_kgm3 - 140.7 * math.log10(math.log10(visc50_cst + 0.85)) - 80.6, 1)


def _reading_num(norm: dict, key: str, censored_mode: str = "at_limit") -> float | None:
    r = norm.get(key)
    if not r:
        return None
    val = float(r["num"])
    if r.get("op") == "<" and censored_mode == "half_limit":
        return val * 0.5
    return val


def _extract_stream_props(specs_raw: Any, censored_mode: str = "at_limit") -> dict:
    """Normalize a stream's COA specs and derive SG, API, Density@15C, Visc@50C (with Walther fallback), Flash & Pour."""
    specs = _parse_specs_list(specs_raw)
    norm = _extract_normalized(specs)

    # Temperature normalization for cloud & aniline (platts_specs._extract_normalized already handles flash & pour)
    for tkey in ("cloud", "aniline"):
        tr = norm.get(tkey)
        if tr and "c_num" not in tr:
            sc = tr.get("scale") or ""
            if sc not in ("C", "F"):
                sc = "F" if tr["num"] > 95 else "C"
            c_val = tr["num"] if sc == "C" else _f_to_c(tr["num"])
            f_val = tr["num"] if sc == "F" else _c_to_f(tr["num"])
            tr["c_num"] = round(c_val, 1)
            tr["f_num"] = round(f_val, 1)

    sg = norm.get("_sg_val")
    api = norm.get("_api_val")
    dens = norm.get("_dens_kgm3")
    if sg is None and dens is not None:
        sg = round(dens / 999.0, 5)
    if sg is None:
        sg = 0.955  # fallback fuel-oil SG if completely untyped
    if api is None:
        api = round(api_from_sg(sg), 2)
    if dens is None:
        dens = round(sg * 999.0, 1)

    # Viscosity resolution at 50°C
    v50 = _reading_num(norm, "visc50", censored_mode)
    v40 = _reading_num(norm, "visc40", censored_mode)
    v100 = _reading_num(norm, "visc100", censored_mode)
    v_generic = _reading_num(norm, "visc", censored_mode)
    visc_note = None
    if v50 is None or v50 <= 0.2:
        if v40 and v40 > 0.2 and v100 and v100 > 0.2:
            v50 = round(walther_visc_at_temp(v40, 40.0, 50.0, v100, 100.0), 2)
            visc_note = f"Walther exact from 40°C ({v40:g}) & 100°C ({v100:g})"
        elif v40 and v40 > 0.2:
            v50 = round(walther_visc_at_temp(v40, 40.0, 50.0), 2)
            visc_note = f"Walther est. from 40°C ({v40:g} cSt)"
        elif v100 and v100 > 0.2:
            v50 = round(walther_visc_at_temp(v100, 100.0, 50.0), 2)
            visc_note = f"Walther est. from 100°C ({v100:g} cSt)"
        elif v_generic and v_generic > 0.2:
            v50 = v_generic
            visc_note = "Assumed @ 50°C"

    return {
        "specs": specs,
        "norm": norm,
        "sg": sg,
        "api": api,
        "dens15": dens,
        "visc50": v50 if (v50 and v50 > 0.2) else None,
        "visc40": v40 if (v40 and v40 > 0.2) else None,
        "visc100": v100 if (v100 and v100 > 0.2) else None,
        "visc_note": visc_note,
        "flash_f": norm["flash"]["f_num"] if "flash" in norm and "f_num" in norm["flash"] else None,
        "pour_f": norm["pour"]["f_num"] if "pour" in norm and "f_num" in norm["pour"] else None,
        "cloud_f": norm["cloud"]["f_num"] if "cloud" in norm and "f_num" in norm["cloud"] else None,
        "aniline_f": norm["aniline"]["f_num"] if "aniline" in norm and "f_num" in norm["aniline"] else None,
    }


def resolve_component_bbl(comp: dict, props: dict, target_total_bbl: float | None = None) -> float:
    """Resolve a component's effective barrels from `input_qty` + `input_unit` (or `volume_bbl`)."""
    unit = str(comp.get("input_unit") or "BBL").strip().upper()
    raw_qty = comp.get("input_qty")
    if raw_qty is None:
        return max(0.0, float(comp.get("volume_bbl") or 0.0))
    qty = max(0.0, float(raw_qty))
    if unit == "KB":
        return qty * 1000.0
    if unit == "CARS":
        return qty * default_bbl_per_unit("CARS", None)
    if unit == "MT":
        api_v = max(API_MIN, min(API_MAX, float(props["api"])))
        return qty * bbl_per_mt(api_v)
    if unit == "PCT":
        basis = float(target_total_bbl) if (target_total_bbl and target_total_bbl > 0) else 50000.0
        return (qty / 100.0) * basis
    return qty


# --------------------------------------------------------------------------- Blend Prediction & Evaluation

MASS_SPEC_DEFS = (
    ("sulfur", "Sulfur", "wt%", 3),
    ("sediment", "Sediment", "wt%", 2),
    ("carbon", "Carbon residue", "wt%", 2),
    ("ash", "Ash", "wt%", 3),
    ("alsi", "Aluminium + silicon", "mg/kg", 1),
    ("aluminium", "Aluminium", "mg/kg", 1),
    ("silicon", "Silicon", "mg/kg", 1),
    ("vanadium", "Vanadium", "mg/kg", 1),
    ("nickel", "Nickel", "mg/kg", 1),
    ("sodium", "Sodium", "mg/kg", 1),
    ("iron", "Iron", "mg/kg", 1),
    ("calcium", "Calcium", "mg/kg", 1),
    ("zinc", "Zinc", "mg/kg", 1),
    ("phosphorus", "Phosphorus", "mg/kg", 1),
    ("potassium", "Potassium", "mg/kg", 1),
    ("copper", "Copper", "mg/kg", 1),
    ("chlorides", "Chlorides", "mg/kg", 1),
    ("nitrogen", "Nitrogen", "mg/kg", 1),
    ("h2s", "H2S", "mg/kg", 2),
    ("tan", "Acid number", "mg KOH/g", 2),
    ("asphaltenes", "Asphaltenes", "wt%", 2),
)

VOL_SPEC_DEFS = (
    ("water", "Water", "vol%", 2),
    ("bsw", "BS&W", "vol%", 2),
)


def evaluate_profile_specs(specs: list[dict], profile: dict, sliders: dict | None = None) -> dict:
    """Evaluate a COA-shaped `specs` list against an effective profile dict (Platts or Custom)."""
    sliders = sliders or {}
    norm = _extract_normalized(specs)
    for tkey in ("cloud", "aniline"):
        tr = norm.get(tkey)
        if tr and "c_num" not in tr:
            sc = tr.get("scale") or ("F" if tr["num"] > 95 else "C")
            c_val = tr["num"] if sc == "C" else _f_to_c(tr["num"])
            f_val = tr["num"] if sc == "F" else _c_to_f(tr["num"])
            tr["c_num"] = round(c_val, 1)
            tr["f_num"] = round(f_val, 1)
            tr["display"] = f"{tr['f_num']:g} °F ({tr['c_num']:g} °C)"

    spec_count = sum(1 for k in norm if not k.startswith("_"))
    rows: list[dict] = []
    extra_alerts: list[dict] = []

    for rule in profile.get("rules", []):
        rkey = rule["key"]
        slider_field = rule.get("slider")
        has_slider = bool(slider_field and sliders.get(slider_field))
        limit_str = _format_limit(rule)

        r_lo = r_hi = r_glo = r_ghi = None
        if rkey == "density_api":
            dens = norm.get("_dens_kgm3")
            api_val = norm.get("_api_val")
            if dens is not None:
                r_hi, r_ghi = rule["max_density"], rule.get("guard_density")
                st, direction = _check_bounds(dens, "", hi=r_hi, guard_hi=r_ghi)
                disp = f"{dens:g} kg/m³" + (f" ({api_val:g} °API)" if api_val is not None else "")
                num_val = dens
            elif api_val is not None:
                r_lo, r_glo = rule["min_api"], rule.get("guard_api")
                st, direction = _check_bounds(api_val, "", lo=r_lo, guard_lo=r_glo)
                disp = f"{api_val:g} °API"
                num_val = api_val
            else:
                continue
        elif rule.get("kind") == "temp":
            tr = norm.get(rkey)
            if not tr or "c_num" not in tr:
                continue
            st, direction = _check_bounds(
                tr["c_num"],
                tr.get("op", ""),
                lo=rule.get("min_c"),
                hi=rule.get("max_c"),
                guard_lo=rule.get("guard_min_c"),
                guard_hi=rule.get("guard_max_c"),
            )
            disp = tr["display"]
            num_val = tr["f_num"]
            r_lo = round(_c_to_f(rule["min_c"]), 1) if rule.get("min_c") is not None else None
            r_hi = round(_c_to_f(rule["max_c"]), 1) if rule.get("max_c") is not None else None
            r_glo = round(_c_to_f(rule["guard_min_c"]), 1) if rule.get("guard_min_c") is not None else None
            r_ghi = round(_c_to_f(rule["guard_max_c"]), 1) if rule.get("guard_max_c") is not None else None
        else:
            if rkey == "api":
                api_v = norm.get("_api_val")
                if api_v is None:
                    continue
                op = (norm.get("api") or {}).get("op", "")
                num_val = api_v
                disp = f"{op}{num_val:g} °API"
            elif rkey == "density":
                dens_v = norm.get("_dens_kgm3")
                if dens_v is None:
                    continue
                op = ""
                num_val = dens_v
                disp = f"{num_val:g} kg/m³"
            elif rkey == "water" and "water" not in norm and "bsw" in norm:
                if any(x["key"] == "bsw" for x in profile["rules"]):
                    continue
                tr = norm["bsw"]
                op, num_val = tr["op"], tr["num"]
                disp = f"{op}{num_val:g} vol% (BS&W)"
            else:
                tr = norm.get(rkey)
                if not tr:
                    continue
                op, num_val = tr["op"], tr["num"]
                u = rule.get("unit") or tr["unit"]
                disp = f"{op}{num_val:g}" + (f" {u}" if u else "")

            r_lo, r_hi = rule.get("min"), rule.get("max")
            r_glo, r_ghi = rule.get("guard_min"), rule.get("guard_max")
            st, direction = _check_bounds(
                num_val,
                op,
                lo=r_lo,
                hi=r_hi,
                guard_lo=r_glo,
                guard_hi=r_ghi,
            )

        note = None
        if st == "fail" and has_slider:
            st = "slider"
            slider_lbl = {"api_slider": "API", "visc_slider": "Viscosity", "flash_slider": "Flash"}[slider_field]
            note = f"Outside benchmark ({limit_str}), covered by {slider_lbl} slider"
        elif st == "fail":
            note = f"{'Below' if direction == 'low' else 'Above'} limit ({limit_str})"
        elif st == "warn":
            note = f"Inside guard band ({limit_str})"

        rows.append({
            "key": rkey,
            "label": rule["label"],
            "short": rule["short"],
            "reading": disp,
            "num": num_val,
            "lo": r_lo,
            "hi": r_hi,
            "guard_lo": r_glo,
            "guard_hi": r_ghi,
            "limit": limit_str,
            "status": st,
            "note": note,
        })

    if profile.get("check_ulo"):
        ca = norm.get("calcium")
        zn = norm.get("zinc")
        p = norm.get("phosphorus")
        ca_v = ca["num"] if (ca and not ca["op"]) else None
        zn_v = zn["num"] if (zn and not zn["op"]) else None
        p_v = p["num"] if (p and not p["op"]) else None
        if ca_v is not None and ca_v > 30.0 and ((zn_v is not None and zn_v > 15.0) or (p_v is not None and p_v > 15.0)):
            parts = [f"Ca {ca_v:g}"] + ([f"Zn {zn_v:g}"] if zn_v is not None else []) + ([f"P {p_v:g}"] if p_v is not None else [])
            rows.append({
                "key": "ulo",
                "label": "Used lube oil (Ca/Zn/P)",
                "short": "ULO",
                "reading": ", ".join(parts) + " mg/kg",
                "num": ca_v,
                "limit": "No ULO (Ca≤30 or Zn,P≤15)",
                "status": "fail",
                "note": "Exceeds ISO 8217 Used Lubricating Oil fingerprint limits",
            })

    breaches = [r for r in rows if r["status"] == "fail"]
    warns = [r for r in rows if r["status"] == "warn"]
    slider_rows = [r for r in rows if r["status"] == "slider"]
    overall = "fail" if breaches else ("warn" if warns else ("ok" if rows else "pending"))

    return {
        "status": overall,
        "spec_count": spec_count,
        "rows": rows,
        "by_key": {r["key"]: r for r in rows},
        "breaches": breaches,
        "warnings": warns,
        "slider_rows": slider_rows,
        "alerts": extra_alerts,
    }


def predict_blend(
    components: list[dict],
    *,
    model_config: dict | None = None,
    spec_profile: str | None = "USGC_MF_05",
    custom_limits: dict | None = None,
    blend_mode: str = "in_tank",
    target_total_bbl: float | None = None,
    sell_price_per_bbl: float | None = None,
    receiving_tank: dict | None = None,
    sliders: dict | None = None,
) -> dict:
    """Compute complete physical, quality, compatibility, Platts scorecard, and economic results for a blend."""
    cfg = clean_model_config(model_config)
    profile = build_effective_profile(spec_profile, custom_limits)

    enriched = []
    for idx, comp in enumerate(components or []):
        raw_specs_list = _parse_specs_list(comp.get("specs") if comp.get("specs") is not None else comp.get("specs_snapshot"))
        props = _extract_stream_props(raw_specs_list, cfg["censored_mode"])
        vol = resolve_component_bbl(comp, props, target_total_bbl)
        api_clamped = max(API_MIN, min(API_MAX, float(props["api"])))
        mt = vol / bbl_per_mt(api_clamped) if vol > 0 else 0.0
        cost_rate = float(comp["cost_per_bbl"]) if comp.get("cost_per_bbl") not in (None, "") else None
        enriched.append({
            "index": idx,
            "id": comp.get("id"),
            "source_kind": comp.get("source_kind") or "TANK",
            "tank_id": comp.get("tank_id"),
            "delivery_unit_id": comp.get("delivery_unit_id"),
            "coa_id": comp.get("coa_id"),
            "label": comp.get("label") or f"Stream {idx + 1}",
            "volume_bbl": round(vol, 2),
            "input_qty": comp.get("input_qty") if comp.get("input_qty") is not None else round(vol, 2),
            "input_unit": (comp.get("input_unit") or "BBL").upper(),
            "min_bbl": float(comp["min_bbl"]) if comp.get("min_bbl") not in (None, "") else None,
            "max_bbl": float(comp["max_bbl"]) if comp.get("max_bbl") not in (None, "") else None,
            "is_fixed": bool(comp.get("is_fixed")),
            "cost_per_bbl": cost_rate,
            "cost_total": round(vol * cost_rate, 2) if cost_rate is not None else None,
            "mass_mt": round(mt, 2),
            "sg": round(props["sg"], 5),
            "api": round(props["api"], 2),
            "dens15": round(props["dens15"], 1),
            "visc50": props["visc50"],
            "visc_note": props["visc_note"],
            "vbi50": round(_vbi_from_cst(props["visc50"]), 3) if props["visc50"] else None,
            "sulfur": _reading_num(props["norm"], "sulfur", cfg["censored_mode"]),
            "flash_f": props["flash_f"],
            "pour_f": props["pour_f"],
            "alsi": _reading_num(props["norm"], "alsi", cfg["censored_mode"]),
            "specs": raw_specs_list,
            "drift": comp.get("drift"),
            "_props": props,
        })

    active = [c for c in enriched if c["volume_bbl"] > 1e-6]
    total_vol = sum(c["volume_bbl"] for c in active)
    total_mt = sum(c["mass_mt"] for c in active)
    masses = [c["volume_bbl"] * c["sg"] for c in active]
    total_mass = sum(masses)

    for c in enriched:
        c["vol_pct"] = round(100.0 * c["volume_bbl"] / total_vol, 2) if total_vol > 0 else 0.0
        c["mass_pct"] = round(100.0 * (c["volume_bbl"] * c["sg"]) / total_mass, 2) if total_mass > 0 else 0.0
        c["equiv_cars"] = round(c["volume_bbl"] / default_bbl_per_unit("CARS", None), 1)

    if not active or total_vol <= 0:
        for c in enriched:
            c.pop("_props", None)
        return {
            "total_bbl": 0.0,
            "total_mt": 0.0,
            "components": enriched,
            "predicted_specs": [],
            "headline": {},
            "evaluation": {
                "status": "pending",
                "rows": [],
                "breaches": [],
                "warnings": [],
                "slider_rows": [],
                "alerts": [],
            },
            "economics": None,
            "hydraulics": None,
            "profile": {
            **{k: profile[k] for k in ("code", "name", "short_name", "symbols", "basis")},
            "envelope": _profile_envelope(profile),
        },
            "model_config": cfg,
        }

    blended_specs: list[dict] = []
    alerts: list[dict] = []

    # 1. Volumetric SG, API & Density @ 15°C
    b_sg = sum(c["volume_bbl"] * c["sg"] for c in active) / total_vol
    b_api = round(api_from_sg(b_sg), 2)
    b_dens = round(sum(c["volume_bbl"] * c["dens15"] for c in active) / total_vol, 1)
    blended_specs.append({"key": "api", "label": "API gravity", "value": f"{b_api:g}", "unit": "°API"})
    blended_specs.append({"key": "sg", "label": "Specific gravity", "value": f"{round(b_sg, 4):g}", "unit": ""})
    blended_specs.append({"key": "density", "label": "Density @ 15°C", "value": f"{b_dens:g}", "unit": "kg/m³"})

    # 2. Kinematic Viscosity @ 50°C (Refutas VBI vs Naive Linear) + 40°C / 100°C
    visc_weights = (
        [(c["volume_bbl"], c["visc50"]) for c in active if c["visc50"] is not None]
        if cfg["visc_basis"] == "vol"
        else [(c["volume_bbl"] * c["sg"], c["visc50"]) for c in active if c["visc50"] is not None]
    )
    b_visc50 = None
    b_vbi50 = None
    b_visc50_linear = None
    if visc_weights:
        w_sum = sum(w for w, _ in visc_weights) or 1.0
        b_vbi50 = sum(w * _vbi_from_cst(v) for w, v in visc_weights) / w_sum
        b_visc50 = round(_cst_from_vbi(b_vbi50), 2)
        v_only = [(c["volume_bbl"], c["visc50"]) for c in active if c["visc50"] is not None]
        vv_sum = sum(v for v, _ in v_only) or 1.0
        b_visc50_linear = round(sum(v * cst for v, cst in v_only) / vv_sum, 2)
        blended_specs.append({"key": "visc50", "label": "Viscosity @ 50°C", "value": f"{round(b_visc50, 1):g}", "unit": "cSt"})

    for vkey, vlbl in (("visc40", "Viscosity @ 40°C"), ("visc100", "Viscosity @ 100°C")):
        vw = (
            [(c["volume_bbl"], c["_props"][vkey]) for c in active if c["_props"][vkey] is not None]
            if cfg["visc_basis"] == "vol"
            else [(c["volume_bbl"] * c["sg"], c["_props"][vkey]) for c in active if c["_props"][vkey] is not None]
        )
        if vw and len(vw) == len(active):
            ws = sum(w for w, _ in vw) or 1.0
            bv = round(_cst_from_vbi(sum(w * _vbi_from_cst(v) for w, v in vw) / ws), 2)
            blended_specs.append({"key": vkey, "label": vlbl, "value": f"{bv:g}", "unit": "cSt"})

    for c in active:
        if c["visc_note"]:
            alerts.append({
                "severity": "info",
                "code": "visc_walther",
                "short": f"{c['label']} Walther",
                "text": f"{c['label']}: 50°C viscosity ({c['visc50']:g} cSt) derived via {c['visc_note']}",
            })

    # 3. Gravimetric (mass-weighted) properties
    headline_vals: dict[str, float | None] = {
        "api": b_api,
        "sg": round(b_sg, 4),
        "density": b_dens,
        "visc50": b_visc50,
        "vbi50": round(b_vbi50, 3) if b_vbi50 is not None else None,
        "visc50_linear": b_visc50_linear,
    }
    for k, lbl, unit, dp in MASS_SPEC_DEFS:
        pts = [
            (c["volume_bbl"] * c["sg"], _reading_num(c["_props"]["norm"], k, cfg["censored_mode"]))
            for c in active
        ]
        pts = [(w, val) for w, val in pts if val is not None]
        if pts:
            ms = sum(w for w, _ in pts) or 1.0
            avg = round(sum(w * val for w, val in pts) / ms, dp)
            blended_specs.append({"key": k, "label": lbl, "value": f"{avg:g}", "unit": unit})
            headline_vals[k] = avg

    # 4. Volumetric properties (Water, BS&W, Aniline)
    for k, lbl, unit, dp in VOL_SPEC_DEFS:
        pts = [(c["volume_bbl"], _reading_num(c["_props"]["norm"], k, cfg["censored_mode"])) for c in active]
        pts = [(v, val) for v, val in pts if val is not None]
        if pts:
            vs = sum(v for v, _ in pts) or 1.0
            avg = round(sum(v * val for v, val in pts) / vs, dp)
            blended_specs.append({"key": k, "label": lbl, "value": f"{avg:g}", "unit": unit})
            headline_vals[k] = avg

    aniline_pts = [(c["volume_bbl"], c["_props"]["aniline_f"]) for c in active if c["_props"]["aniline_f"] is not None]
    if aniline_pts:
        vs = sum(v for v, _ in aniline_pts) or 1.0
        b_an_f = round(sum(v * val for v, val in aniline_pts) / vs, 1)
        blended_specs.append({"key": "aniline", "label": "Aniline point", "value": f"{b_an_f:g}", "unit": "°F"})
        headline_vals["aniline_f"] = b_an_f

    # 5. Flash Point (OMS Scaled Index vs Conservative Min)
    flash_pts = [(c["volume_bbl"], c["flash_f"]) for c in active if c["flash_f"] is not None]
    if flash_pts:
        if cfg["flash_method"] == "min":
            b_flash_f = round(min(val for _, val in flash_pts), 1)
        else:
            vs = sum(v for v, _ in flash_pts) or 1.0
            idx_avg = sum(v * flash_index(val, cfg["flash_method"]) for v, val in flash_pts) / vs
            b_flash_f = round(flash_from_index(idx_avg, cfg["flash_method"]), 1)
        blended_specs.append({"key": "flash", "label": "Flash point", "value": f"{b_flash_f:g}", "unit": "°F"})
        headline_vals["flash_f"] = b_flash_f
        headline_vals["flash_c"] = round(_f_to_c(b_flash_f), 1)

    # 6. Pour & Cloud Point (OMS Scaled Index vs Conservative Max)
    pour_pts = [(c["volume_bbl"], c["pour_f"]) for c in active if c["pour_f"] is not None]
    if pour_pts:
        if cfg["pour_method"] == "max":
            b_pour_f = round(max(val for _, val in pour_pts), 1)
        else:
            vs = sum(v for v, _ in pour_pts) or 1.0
            idx_avg = sum(v * pour_index(val, cfg["pour_method"]) for v, val in pour_pts) / vs
            b_pour_f = round(pour_from_index(idx_avg, cfg["pour_method"]), 1)
        blended_specs.append({"key": "pour", "label": "Pour point", "value": f"{b_pour_f:g}", "unit": "°F"})
        headline_vals["pour_f"] = b_pour_f
        headline_vals["pour_c"] = round(_f_to_c(b_pour_f), 1)

    cloud_pts = [(c["volume_bbl"], c["_props"]["cloud_f"]) for c in active if c["_props"]["cloud_f"] is not None]
    if cloud_pts:
        vs = sum(v for v, _ in cloud_pts) or 1.0
        idx_avg = sum(v * pour_index(val, "ethyl") for v, val in cloud_pts) / vs
        b_cloud_f = round(pour_from_index(idx_avg, "ethyl"), 1)
        blended_specs.append({"key": "cloud", "label": "Cloud point", "value": f"{b_cloud_f:g}", "unit": "°F"})
        headline_vals["cloud_f"] = b_cloud_f

    # 7. Derived ISO 8217 CCAI (from blended Density@15C + Refutas Visc@50C)
    if b_visc50 is not None:
        b_ccai = calc_ccai(b_dens, b_visc50)
        blended_specs.append({"key": "ccai", "label": "CCAI", "value": f"{round(b_ccai):g}", "unit": ""})
        headline_vals["ccai"] = b_ccai

    # Metals sum
    mb = coa.metals_breakdown(blended_specs)
    headline_vals["metals_total"] = mb["metals_total"]
    if mb["alsi_effective"] is not None and "alsi" not in headline_vals:
        headline_vals["alsi"] = mb["alsi_effective"]

    # 8. Operational & Compatibility Checks
    # 8a. Asphaltene flocculation / TSP stability check
    paraffinic_vol = sum(
        c["volume_bbl"]
        for c in active
        if (c["_props"]["aniline_f"] is not None and c["_props"]["aniline_f"] >= 175.0) or c["api"] >= 24.0
    )
    cracked_asph = [
        c for c in active
        if (_reading_num(c["_props"]["norm"], "asphaltenes", cfg["censored_mode"]) or 0.0) >= 5.0 or c["api"] <= 8.5
    ]
    if paraffinic_vol / total_vol >= 0.15 and cracked_asph:
        p_pct = round(100.0 * paraffinic_vol / total_vol, 1)
        alerts.append({
            "severity": "warning",
            "code": "asphaltene_stability",
            "short": "TSP stability risk",
            "text": (f"Compatibility caution: {p_pct:g}% high-API / paraffinic stock mixed with heavy cracked resid "
                     f"({', '.join(c['label'] for c in cracked_asph)}) risks asphaltene flocculation and >0.10 wt% TSP sediment dropout."),
        })

    # 8b. Platts USGC 0.5%S Marine Fuel MOC hand-blend prohibition on inline multi-source loads
    if blend_mode in ("inline_out", "floating") and len(active) >= 2 and profile.get("forbid_hand_blend"):
        alerts.append({
            "severity": "warning",
            "code": "hand_blend",
            "short": "Platts MOC hand-blend",
            "text": ("Platts USGC 0.5%S Marine Fuel (AUGMA00) prohibits inline / barge hand-blends without a certified "
                     "shore-tank COA — blend into a receiving tank first and sample before loading."),
        })

    # 8c. Receiving tank safe-fill & pumpable source checks
    hydraulics = None
    if receiving_tank:
        gross = float(receiving_tank.get("gross_safe_fill") or 0.0)
        net = float(receiving_tank.get("net_safe_fill") or 0.0)
        min_circ = float(receiving_tank.get("min_circ") or 0.0)
        rate_in = float(receiving_tank.get("rate_in") or 0.0)
        # If HEEL is included in components, total_vol IS the final tank volume; otherwise add receiving tank's existing balance
        has_heel = any(c["source_kind"] == "HEEL" for c in active)
        prior_bal = float(receiving_tank.get("projected_bbl") or 0.0)
        final_tank_bbl = total_vol if has_heel else (prior_bal + total_vol)
        transferred_in = sum(c["volume_bbl"] for c in active if c["source_kind"] != "HEEL")
        fill_hours = round(transferred_in / rate_in, 1) if rate_in > 0 and transferred_in > 0 else None
        over_gross = final_tank_bbl - gross if gross > 0 and final_tank_bbl > gross + 1e-6 else 0.0
        hydraulics = {
            "receiving_tank_id": receiving_tank.get("id"),
            "final_tank_bbl": round(final_tank_bbl, 1),
            "gross_safe_fill": gross,
            "net_safe_fill": net,
            "min_circ": min_circ,
            "fill_pct": round(100.0 * final_tank_bbl / gross, 1) if gross > 0 else None,
            "ullage_remaining_bbl": round(gross - final_tank_bbl, 1) if gross > 0 else None,
            "transferred_in_bbl": round(transferred_in, 1),
            "est_fill_hours": fill_hours,
            "over_gross_bbl": round(over_gross, 1),
        }
        if over_gross > 0:
            alerts.append({
                "severity": "danger",
                "code": "over_safe_fill",
                "short": f"{receiving_tank.get('id')} over safe fill",
                "text": (f"Receiving tank {receiving_tank.get('id')} would reach {final_tank_bbl:,.0f} bbl "
                         f"(+{over_gross:,.0f} bbl above gross safe fill {gross:,.0f} bbl)."),
            })

    for c in active:
        if c["max_bbl"] is not None and c["volume_bbl"] > c["max_bbl"] + 1e-6 and c["source_kind"] != "HEEL":
            alerts.append({
                "severity": "warning",
                "code": "exceeds_pumpable",
                "short": f"{c['label']} > max",
                "text": f"{c['label']} draws {c['volume_bbl']:,.0f} bbl vs max / pumpable {c['max_bbl']:,.0f} bbl.",
            })

    eval_res = evaluate_profile_specs(blended_specs, profile, sliders=sliders)
    eval_res["alerts"] = [*alerts, *eval_res["alerts"]]
    if any(a["severity"] == "danger" for a in eval_res["alerts"]):
        eval_res["status"] = "fail"
    elif eval_res["status"] == "ok" and any(a["severity"] == "warning" for a in eval_res["alerts"]):
        eval_res["status"] = "warn"
    eval_res["fail_count"] = sum(1 for a in eval_res["alerts"] if a["severity"] == "danger")
    eval_res["warn_count"] = sum(1 for a in eval_res["alerts"] if a["severity"] == "warning")

    # 9. Economics (optional stream $/bbl costs + target sell price)
    costed_vols = [(c["volume_bbl"], c["cost_per_bbl"]) for c in active if c["cost_per_bbl"] is not None]
    economics = None
    if costed_vols or (sell_price_per_bbl is not None and sell_price_per_bbl != ""):
        c_vol_sum = sum(v for v, _ in costed_vols)
        total_cost = sum(v * r for v, r in costed_vols) if costed_vols else None
        avg_cost_bbl = (total_cost / c_vol_sum) if (total_cost is not None and c_vol_sum > 0) else None
        avg_cost_mt = (total_cost / total_mt) if (total_cost is not None and total_mt > 0 and abs(c_vol_sum - total_vol) < 1.0) else None
        sell_p = float(sell_price_per_bbl) if sell_price_per_bbl not in (None, "") else None
        margin_bbl = (sell_p - avg_cost_bbl) if (sell_p is not None and avg_cost_bbl is not None) else None
        margin_total = (margin_bbl * total_vol) if margin_bbl is not None else None
        economics = {
            "costed_bbl": round(c_vol_sum, 1),
            "all_costed": abs(c_vol_sum - total_vol) < 1.0,
            "avg_cost_per_bbl": round(avg_cost_bbl, 4) if avg_cost_bbl is not None else None,
            "avg_cost_per_mt": round(avg_cost_mt, 2) if avg_cost_mt is not None else None,
            "total_cost_usd": round(total_cost, 2) if total_cost is not None else None,
            "sell_price_per_bbl": round(sell_p, 4) if sell_p is not None else None,
            "margin_per_bbl": round(margin_bbl, 4) if margin_bbl is not None else None,
            "margin_total_usd": round(margin_total, 2) if margin_total is not None else None,
        }

    for c in enriched:
        c.pop("_props", None)

    return {
        "total_bbl": round(total_vol, 2),
        "total_mt": round(total_mt, 2),
        "components": enriched,
        "predicted_specs": blended_specs,
        "headline": headline_vals,
        "evaluation": eval_res,
        "economics": economics,
        "hydraulics": hydraulics,
        "profile": {
            **{k: profile[k] for k in ("code", "name", "short_name", "symbols", "basis")},
            "envelope": _profile_envelope(profile),
        },
        "model_config": cfg,
    }


# --------------------------------------------------------------------------- 2-Stream Target Inversion & Sweep

def solve_two_component_target(
    components: list[dict],
    *,
    comp_a_idx: int,
    comp_b_idx: int,
    target_key: str,
    target_value: float,
    total_bbl: float | None = None,
    model_config: dict | None = None,
) -> dict:
    """Exact algebraic inversion for two variable streams (accounting for any fixed heels / other streams)."""
    cfg = clean_model_config(model_config)
    n = len(components)
    if not (0 <= comp_a_idx < n and 0 <= comp_b_idx < n and comp_a_idx != comp_b_idx):
        raise ValueError("Choose two distinct blend streams")

    props = [_extract_stream_props(c.get("specs") or c.get("specs_snapshot") or [], cfg["censored_mode"]) for c in components]
    cur_vols = [resolve_component_bbl(c, p, total_bbl) for c, p in zip(components, props)]
    fixed_indices = [i for i in range(n) if i not in (comp_a_idx, comp_b_idx)]
    fixed_vol = sum(cur_vols[i] for i in fixed_indices)

    desired_total = float(total_bbl) if (total_bbl and total_bbl > fixed_vol) else sum(cur_vols)
    if desired_total <= fixed_vol + 1e-6:
        desired_total = fixed_vol + 40000.0
    var_pool_vol = desired_total - fixed_vol

    pa, pb = props[comp_a_idx], props[comp_b_idx]
    key = target_key.strip().lower()

    # Build linear equation in v_a (where v_b = var_pool_vol - v_a):
    # Sum_i coeff_i * v_i = 0  =>  coeff_a * v_a + coeff_b * (var_pool_vol - v_a) + fixed_term = 0
    def stream_coeff(idx: int) -> float | None:
        p = props[idx]
        sg = p["sg"]
        if key == "visc50":
            if p["visc50"] is None:
                return None
            t_vbi = _vbi_from_cst(float(target_value))
            w = 1.0 if cfg["visc_basis"] == "vol" else sg
            return w * (_vbi_from_cst(p["visc50"]) - t_vbi)
        if key == "api":
            t_sg = sg_from_api(float(target_value))
            return sg - t_sg
        if key == "density":
            return p["dens15"] - float(target_value)
        if key == "flash":
            if p["flash_f"] is None:
                return None
            m = "ethyl" if cfg["flash_method"] == "min" else cfg["flash_method"]
            return flash_index(p["flash_f"], m) - flash_index(float(target_value), m)
        if key == "pour":
            if p["pour_f"] is None:
                return None
            m = "ethyl" if cfg["pour_method"] == "max" else cfg["pour_method"]
            return pour_index(p["pour_f"], m) - pour_index(float(target_value), m)
        if key in ("water", "bsw"):
            val = _reading_num(p["norm"], key, cfg["censored_mode"])
            return (val - float(target_value)) if val is not None else None
        # Gravimetric specs: sulfur, alsi, vanadium, sodium, carbon, ash, sediment, asphaltenes, tan, h2s
        val = _reading_num(p["norm"], key, cfg["censored_mode"])
        return sg * (val - float(target_value)) if val is not None else None

    ca = stream_coeff(comp_a_idx)
    cb = stream_coeff(comp_b_idx)
    if ca is None or cb is None:
        raise ValueError(f"Both selected streams need '{target_key}' on their COA to solve for that target")

    fixed_term = 0.0
    for fi in fixed_indices:
        cf = stream_coeff(fi)
        if cf is not None:
            fixed_term += cf * cur_vols[fi]

    denom = ca - cb
    if abs(denom) < 1e-12:
        raise ValueError("Both streams have identical values on this property — changing their ratio will not move the blend")

    va_exact = (-fixed_term - cb * var_pool_vol) / denom
    clamped = False
    note = None
    if va_exact < 0.0 or va_exact > var_pool_vol:
        clamped = True
        va = max(0.0, min(var_pool_vol, va_exact))
        note = (f"Target {target_value:g} lies outside the achievable range between "
                f"{components[comp_a_idx].get('label', 'Stream A')} and {components[comp_b_idx].get('label', 'Stream B')} "
                f"(unclamped fraction {100.0 * va_exact / var_pool_vol:.1f}%).")
    else:
        va = va_exact
    vb = var_pool_vol - va

    updated = copy.deepcopy(components)
    for idx_u, vol_u in ((comp_a_idx, va), (comp_b_idx, vb)):
        updated[idx_u]["volume_bbl"] = round(vol_u, 2)
        updated[idx_u]["input_qty"] = round(vol_u, 2)
        updated[idx_u]["input_unit"] = "BBL"

    return {
        "solved": not clamped,
        "clamped": clamped,
        "note": note,
        "fraction_a": round(va / var_pool_vol, 4) if var_pool_vol > 0 else 0.0,
        "fraction_b": round(vb / var_pool_vol, 4) if var_pool_vol > 0 else 0.0,
        "vol_a_bbl": round(va, 2),
        "vol_b_bbl": round(vb, 2),
        "components": updated,
    }


def sweep_two_components(
    components: list[dict],
    *,
    comp_a_idx: int = 0,
    comp_b_idx: int = 1,
    steps: int = 20,
    total_bbl: float | None = None,
    model_config: dict | None = None,
    spec_profile: str | None = "USGC_MF_05",
    custom_limits: dict | None = None,
) -> dict | None:
    """Generate a mixing-ratio sensitivity curve (0% to 100% of Stream A vs Stream B, holding other streams fixed)."""
    n = len(components)
    if n < 2 or not (0 <= comp_a_idx < n and 0 <= comp_b_idx < n and comp_a_idx != comp_b_idx):
        return None
    cfg = clean_model_config(model_config)
    props = [_extract_stream_props(c.get("specs") or c.get("specs_snapshot") or [], cfg["censored_mode"]) for c in components]
    cur_vols = [resolve_component_bbl(c, p, total_bbl) for c, p in zip(components, props)]
    fixed_vol = sum(cur_vols[i] for i in range(n) if i not in (comp_a_idx, comp_b_idx))
    pool = (float(total_bbl) - fixed_vol) if (total_bbl and total_bbl > fixed_vol) else (cur_vols[comp_a_idx] + cur_vols[comp_b_idx])
    if pool <= 0:
        pool = 50000.0

    points = []
    for s in range(steps + 1):
        frac_a = s / float(steps)
        trial = copy.deepcopy(components)
        trial[comp_a_idx]["volume_bbl"] = pool * frac_a
        trial[comp_a_idx]["input_qty"] = pool * frac_a
        trial[comp_a_idx]["input_unit"] = "BBL"
        trial[comp_b_idx]["volume_bbl"] = pool * (1.0 - frac_a)
        trial[comp_b_idx]["input_qty"] = pool * (1.0 - frac_a)
        trial[comp_b_idx]["input_unit"] = "BBL"
        pred = predict_blend(
            trial,
            model_config=cfg,
            spec_profile=spec_profile,
            custom_limits=custom_limits,
        )
        hl = pred["headline"]
        points.append({
            "pct_a": round(frac_a * 100.0, 1),
            "vol_a_bbl": round(pool * frac_a, 1),
            "vol_b_bbl": round(pool * (1.0 - frac_a), 1),
            "visc50": hl.get("visc50"),
            "visc50_linear": hl.get("visc50_linear"),
            "sulfur": hl.get("sulfur"),
            "api": hl.get("api"),
            "flash_f": hl.get("flash_f"),
            "pour_f": hl.get("pour_f"),
            "alsi": hl.get("alsi"),
            "ccai": hl.get("ccai"),
            "cost_per_bbl": pred["economics"]["avg_cost_per_bbl"] if pred.get("economics") else None,
            "status": pred["evaluation"]["status"],
        })

    cur_share_a = round(100.0 * cur_vols[comp_a_idx] / (cur_vols[comp_a_idx] + cur_vols[comp_b_idx]), 1) if (cur_vols[comp_a_idx] + cur_vols[comp_b_idx]) > 0 else 50.0
    return {
        "comp_a_idx": comp_a_idx,
        "comp_b_idx": comp_b_idx,
        "label_a": components[comp_a_idx].get("label") or f"Stream {comp_a_idx + 1}",
        "label_b": components[comp_b_idx].get("label") or f"Stream {comp_b_idx + 1}",
        "pool_bbl": round(pool, 1),
        "fixed_other_bbl": round(fixed_vol, 1),
        "current_pct_a": cur_share_a,
        "points": points,
    }


# --------------------------------------------------------------------------- Pure-Python Two-Phase Simplex LP Solver

def _simplex_phase(tableau: list[list[float]], basis: list[int], n_vars: int, max_iter: int = 600) -> tuple[str, float]:
    """Run primal simplex iterations with Bland's anti-cycling tie-breaker on an augmented tableau."""
    m = len(basis)
    eps = 1e-9
    for _ in range(max_iter):
        # Reduced costs sit in the last row (minimize: negative reduced cost can improve objective)
        obj_row = tableau[m]
        entering = -1
        best_rc = -eps
        for j in range(n_vars):
            if obj_row[j] < best_rc:
                # Steepest edge with small-index tie-breaker
                best_rc = obj_row[j]
                entering = j
        if entering < 0:
            return "optimal", -obj_row[-1]

        # Minimum ratio test
        leaving = -1
        best_ratio = float("inf")
        for i in range(m):
            aij = tableau[i][entering]
            if aij > eps:
                ratio = tableau[i][-1] / aij
                if ratio < best_ratio - 1e-12 or (abs(ratio - best_ratio) <= 1e-12 and basis[i] < basis[leaving]):
                    best_ratio = ratio
                    leaving = i
        if leaving < 0:
            return "unbounded", float("-inf")

        # Pivot on (leaving, entering)
        piv = tableau[leaving][entering]
        inv_piv = 1.0 / piv
        tableau[leaving] = [v * inv_piv for v in tableau[leaving]]
        for i in range(m + 1):
            if i == leaving:
                continue
            factor = tableau[i][entering]
            if abs(factor) > 1e-15:
                row_l = tableau[leaving]
                tableau[i] = [v - factor * lv for v, lv in zip(tableau[i], row_l)]
        basis[leaving] = entering

    return "iter_limit", -tableau[m][-1]


def solve_linear_program(
    c: list[float],
    a_ub: list[list[float]],
    b_ub: list[float],
    a_eq: list[list[float]],
    b_eq: list[float],
    bounds: list[tuple[float, float | None]],
) -> dict:
    """Minimize `c^T x` subject to `A_ub x <= b_ub`, `A_eq x == b_eq`, `lo_i <= x_i <= hi_i` using Two-Phase Simplex."""
    n_orig = len(c)
    lo = [float(b[0] or 0.0) for b in bounds]
    hi = [float(b[1]) if b[1] is not None else None for b in bounds]

    # Shift x = lo + y (y >= 0), and add upper-bound rows y_j <= hi_j - lo_j
    c_y = list(c)
    const_offset = sum(ci * li for ci, li in zip(c, lo))

    ub_rows: list[list[float]] = []
    ub_rhs: list[float] = []
    for row, rhs in zip(a_ub, b_ub):
        shifted = rhs - sum(aij * lj for aij, lj in zip(row, lo))
        ub_rows.append(list(row))
        ub_rhs.append(shifted)

    for j, h_val in enumerate(hi):
        if h_val is not None:
            if h_val < lo[j] - 1e-7:
                return {"status": "infeasible", "x": None, "fun": None}
            row = [0.0] * n_orig
            row[j] = 1.0
            ub_rows.append(row)
            ub_rhs.append(max(0.0, h_val - lo[j]))

    eq_rows: list[list[float]] = []
    eq_rhs: list[float] = []
    for row, rhs in zip(a_eq, b_eq):
        shifted = rhs - sum(aij * lj for aij, lj in zip(row, lo))
        eq_rows.append(list(row))
        eq_rhs.append(shifted)

    # Convert to standard form M * z = d, d >= 0
    # Variables: [y (n_orig)] + [slacks / surpluses (len(ub_rows))] + [artificials]
    n_slacks = len(ub_rows)
    std_rows: list[list[float]] = []
    std_rhs: list[float] = []
    need_art: list[bool] = []

    for s_idx, (row, rhs) in enumerate(zip(ub_rows, ub_rhs)):
        s_vec = [0.0] * n_slacks
        if rhs >= -1e-11:
            s_vec[s_idx] = 1.0  # slack >= 0 serves directly as basic variable
            std_rows.append([*row, *s_vec])
            std_rhs.append(max(0.0, rhs))
            need_art.append(False)
        else:
            # Flip sign so RHS > 0; slack becomes -1 (surplus) and row needs an artificial variable
            s_vec[s_idx] = -1.0
            std_rows.append([*(-v for v in row), *s_vec])
            std_rhs.append(-rhs)
            need_art.append(True)

    for row, rhs in zip(eq_rows, eq_rhs):
        s_vec = [0.0] * n_slacks
        if rhs >= 0.0:
            std_rows.append([*row, *s_vec])
            std_rhs.append(rhs)
        else:
            std_rows.append([*(-v for v in row), *s_vec])
            std_rhs.append(-rhs)
        need_art.append(True)

    m = len(std_rows)
    if m == 0:
        y_sol = [0.0 if cj >= 0 else (hi[j] - lo[j] if hi[j] is not None else 0.0) for j, cj in enumerate(c_y)]
        x_sol = [lj + yj for lj, yj in zip(lo, y_sol)]
        return {"status": "optimal", "x": x_sol, "fun": sum(ci * xi for ci, xi in zip(c, x_sol))}

    n_real = n_orig + n_slacks
    art_for_row: list[int | None] = []
    n_art = 0
    for flag in need_art:
        if flag:
            art_for_row.append(n_real + n_art)
            n_art += 1
        else:
            art_for_row.append(None)

    total_cols = n_real + n_art
    tableau: list[list[float]] = []
    basis: list[int] = []
    slack_cursor = 0
    for i in range(m):
        art_col = art_for_row[i]
        art_vec = [0.0] * n_art
        if art_col is not None:
            art_vec[art_col - n_real] = 1.0
            basis.append(art_col)
        else:
            # Find which slack has +1 in this row
            basis.append(n_orig + slack_cursor)
        if i < n_slacks:
            slack_cursor += 1
        tableau.append([*std_rows[i], *art_vec, std_rhs[i]])

    # Phase 1: minimize sum of artificial variables
    if n_art > 0:
        p1_obj = [0.0] * n_real + [1.0] * n_art + [0.0]
        for i in range(m):
            if art_for_row[i] is not None:
                p1_obj = [ov - rv for ov, rv in zip(p1_obj, tableau[i])]
        tableau.append(p1_obj)
        st1, val1 = _simplex_phase(tableau, basis, total_cols)
        if st1 != "optimal" or val1 > 1e-5:
            return {"status": "infeasible", "x": None, "fun": None, "infeasibility": val1}

        # Pivot out any degenerate artificial variables still sitting in the basis at level 0
        for i in range(m):
            if basis[i] >= n_real:
                piv_j = next((j for j in range(n_real) if abs(tableau[i][j]) > 1e-8), -1)
                if piv_j >= 0:
                    piv = tableau[i][piv_j]
                    tableau[i] = [v / piv for v in tableau[i]]
                    for r_i in range(m + 1):
                        if r_i != i and abs(tableau[r_i][piv_j]) > 1e-15:
                            fac = tableau[r_i][piv_j]
                            tableau[r_i] = [v - fac * lv for v, lv in zip(tableau[r_i], tableau[i])]
                    basis[i] = piv_j

        # Strip artificial columns and Phase 1 objective row
        tableau = [[*row[:n_real], row[-1]] for row in tableau[:m]]
    else:
        tableau = [[*row[:n_real], row[-1]] for row in tableau[:m]]

    # Phase 2: minimize original objective c_y^T y
    p2_obj = [*c_y, *([0.0] * n_slacks), 0.0]
    for i in range(m):
        b_col = basis[i]
        if b_col < n_real and abs(p2_obj[b_col]) > 1e-15:
            fac = p2_obj[b_col]
            p2_obj = [ov - fac * rv for ov, rv in zip(p2_obj, tableau[i])]
    tableau.append(p2_obj)

    st2, val2 = _simplex_phase(tableau, basis, n_real)
    if st2 != "optimal":
        return {"status": st2, "x": None, "fun": None}

    y_vals = [0.0] * n_orig
    for i, b_col in enumerate(basis):
        if b_col < n_orig:
            y_vals[b_col] = max(0.0, tableau[i][-1])
    x_vals = [lj + yj for lj, yj in zip(lo, y_vals)]
    return {
        "status": "optimal",
        "x": x_vals,
        "fun": val2 + const_offset,
    }


def _build_linear_spec_constraints(
    props: list[dict],
    profile: dict,
    cfg: dict,
) -> list[dict]:
    """Convert every applicable rule in `profile` into an exact linear homogeneous constraint `a^T V <= 0`."""
    n = len(props)
    constraints: list[dict] = []

    def add_row(label: str, key: str, coeffs: list[float | None], scale_note: str):
        # Only enforce a spec constraint if at least one stream reports it; streams missing a spec assume neutral (0)
        if not any(c is not None for c in coeffs):
            return
        clean_c = [float(c) if c is not None else 0.0 for c in coeffs]
        constraints.append({"label": label, "key": key, "coeffs": clean_c, "limit": scale_note})

    for rule in profile.get("rules", []):
        rk = rule["key"]
        lim_txt = _format_limit(rule)
        if rk == "density_api":
            max_d = rule["max_density"]
            add_row("Density max", "density_api", [p["dens15"] - max_d for p in props], lim_txt)
        elif rk == "api":
            if rule.get("min") is not None:
                # API >= min_api  <=>  SG <= sg_from_api(min_api)
                max_sg = sg_from_api(rule["min"])
                add_row("API min", "api", [p["sg"] - max_sg for p in props], lim_txt)
            if rule.get("max") is not None:
                min_sg = sg_from_api(rule["max"])
                add_row("API max", "api", [min_sg - p["sg"] for p in props], lim_txt)
        elif rk == "density":
            if rule.get("max") is not None:
                add_row("Density max", "density", [p["dens15"] - rule["max"] for p in props], lim_txt)
            if rule.get("min") is not None:
                add_row("Density min", "density", [rule["min"] - p["dens15"] for p in props], lim_txt)
        elif rk == "visc50":
            if rule.get("max") is not None:
                vbi_max = _vbi_from_cst(rule["max"])
                coeffs = [
                    ((1.0 if cfg["visc_basis"] == "vol" else p["sg"]) * (_vbi_from_cst(p["visc50"]) - vbi_max))
                    if p["visc50"] is not None else None
                    for p in props
                ]
                add_row("Viscosity @ 50°C max", "visc50_max", coeffs, lim_txt)
            if rule.get("min") is not None:
                vbi_min = _vbi_from_cst(rule["min"])
                coeffs = [
                    ((1.0 if cfg["visc_basis"] == "vol" else p["sg"]) * (vbi_min - _vbi_from_cst(p["visc50"])))
                    if p["visc50"] is not None else None
                    for p in props
                ]
                add_row("Viscosity @ 50°C min", "visc50_min", coeffs, lim_txt)
        elif rk == "flash" and rule.get("min_c") is not None:
            min_f = _c_to_f(rule["min_c"])
            m = "ethyl" if cfg["flash_method"] == "min" else cfg["flash_method"]
            # Because exponent x < 0, HIGHER flash temperature = SMALLER index!
            # So T_blend >= min_f  <=>  IDX_blend <= flash_index(min_f)
            idx_max = flash_index(min_f, m)
            coeffs = [(flash_index(p["flash_f"], m) - idx_max) if p["flash_f"] is not None else None for p in props]
            add_row("Flash point min", "flash", coeffs, lim_txt)
        elif rk == "pour" and rule.get("max_c") is not None:
            max_f = _c_to_f(rule["max_c"])
            m = "ethyl" if cfg["pour_method"] == "max" else cfg["pour_method"]
            idx_max = pour_index(max_f, m)
            coeffs = [(pour_index(p["pour_f"], m) - idx_max) if p["pour_f"] is not None else None for p in props]
            add_row("Pour point max", "pour", coeffs, lim_txt)
        elif rk == "aniline" and rule.get("min_c") is not None:
            min_f = _c_to_f(rule["min_c"])
            coeffs = [(min_f - p["aniline_f"]) if p["aniline_f"] is not None else None for p in props]
            add_row("Aniline point min", "aniline", coeffs, lim_txt)
        elif rk in ("water", "bsw"):
            if rule.get("max") is not None:
                coeffs = [
                    (_reading_num(p["norm"], rk, cfg["censored_mode"]) - rule["max"])
                    if _reading_num(p["norm"], rk, cfg["censored_mode"]) is not None else None
                    for p in props
                ]
                add_row(f"{rule['label']} max", rk, coeffs, lim_txt)
        elif rk != "ccai":
            # Gravimetric specs: sulfur, alsi, vanadium, sodium, carbon, ash, sediment, asphaltenes, tan, h2s, nickel
            if rule.get("max") is not None:
                coeffs = [
                    (p["sg"] * (_reading_num(p["norm"], rk, cfg["censored_mode"]) - rule["max"]))
                    if _reading_num(p["norm"], rk, cfg["censored_mode"]) is not None else None
                    for p in props
                ]
                add_row(f"{rule['label']} max", f"{rk}_max", coeffs, lim_txt)
            if rule.get("min") is not None:
                coeffs = [
                    (p["sg"] * (rule["min"] - _reading_num(p["norm"], rk, cfg["censored_mode"])))
                    if _reading_num(p["norm"], rk, cfg["censored_mode"]) is not None else None
                    for p in props
                ]
                add_row(f"{rule['label']} min", f"{rk}_min", coeffs, lim_txt)

    return constraints


def optimize_blend(
    components: list[dict],
    *,
    objective: str = "min_cost",
    target_total_bbl: float | None = None,
    min_total_bbl: float | None = None,
    max_total_bbl: float | None = None,
    whole_railcars: bool = True,
    model_config: dict | None = None,
    spec_profile: str | None = "USGC_MF_05",
    custom_limits: dict | None = None,
    receiving_tank: dict | None = None,
) -> dict:
    """Solve multi-stream blend volumes to global optimality using exact linearized petroleum quality indices.

    Objectives:
      - 'min_cost': Minimize total blend cost ($/bbl), falling back to preserving light/low-S cutter if uncosted.
      - 'min_cutter': Minimize volume of light / low-viscosity (<35 cSt or >18 °API) cutterstock streams.
      - 'max_heavy': Maximize volume of heavy / high-sulfur / slurry streams.
      - 'min_sulfur_giveaway': Drive blended sulfur as close as feasible to the profile's sulfur ceiling.
    """
    n = len(components)
    if n == 0:
        raise ValueError("Add at least two blend streams before optimizing")

    cfg = clean_model_config(model_config)
    profile = build_effective_profile(spec_profile, custom_limits)
    props = [_extract_stream_props(c.get("specs") or c.get("specs_snapshot") or [], cfg["censored_mode"]) for c in components]
    cur_vols = [resolve_component_bbl(c, p, target_total_bbl) for c, p in zip(components, props)]

    # Determine total volume target / envelope
    cur_sum = sum(cur_vols)
    tank_cap = float(receiving_tank["gross_safe_fill"]) if (receiving_tank and receiving_tank.get("gross_safe_fill")) else None
    t_exact = float(target_total_bbl) if (target_total_bbl and float(target_total_bbl) > 0) else None
    if t_exact is None and min_total_bbl is None and max_total_bbl is None:
        t_exact = cur_sum if cur_sum > 0 else 50000.0
    if tank_cap and t_exact and t_exact > tank_cap:
        t_exact = tank_cap

    # Per-stream bounds
    bounds: list[tuple[float, float | None]] = []
    for i, c in enumerate(components):
        if c.get("is_fixed") or c.get("source_kind") == "HEEL":
            v_fix = cur_vols[i]
            bounds.append((v_fix, v_fix))
        else:
            lo_v = float(c["min_bbl"]) if c.get("min_bbl") not in (None, "") else 0.0
            hi_v = float(c["max_bbl"]) if c.get("max_bbl") not in (None, "") else tank_cap
            bounds.append((max(0.0, lo_v), hi_v))

    # Build objective vector c
    obj = objective.strip().lower()
    c_vec: list[float] = []
    for i, (comp, p) in enumerate(zip(components, props)):
        if obj == "min_cost":
            if comp.get("cost_per_bbl") not in (None, ""):
                c_vec.append(float(comp["cost_per_bbl"]))
            else:
                # Fallback proxy: light low-sulfur cutter is scarcer/more expensive than heavy high-sulfur resid
                s_val = _reading_num(p["norm"], "sulfur", cfg["censored_mode"]) or 1.0
                c_vec.append(80.0 - 5.0 * s_val + 0.4 * p["api"])
        elif obj == "min_cutter":
            is_cutter = (p["visc50"] is not None and p["visc50"] < 40.0) or p["api"] >= 18.0
            c_vec.append(1.0 if is_cutter else 0.01)
        elif obj == "max_heavy":
            s_val = _reading_num(p["norm"], "sulfur", cfg["censored_mode"]) or 0.5
            is_heavy = (p["visc50"] is not None and p["visc50"] > 150.0) or p["api"] <= 13.0 or s_val > 0.8
            c_vec.append(-1.0 if is_heavy else 0.05)
        elif obj == "min_sulfur_giveaway":
            s_val = _reading_num(p["norm"], "sulfur", cfg["censored_mode"]) or 0.0
            c_vec.append(-p["sg"] * s_val)
        else:
            c_vec.append(1.0)

    spec_cons = _build_linear_spec_constraints(props, profile, cfg)
    a_ub = [sc["coeffs"] for sc in spec_cons]
    b_ub = [0.0 for _ in spec_cons]
    a_eq: list[list[float]] = []
    b_eq: list[float] = []

    if t_exact is not None:
        a_eq.append([1.0] * n)
        b_eq.append(t_exact)
    else:
        lo_tot = float(min_total_bbl) if min_total_bbl not in (None, "") else max(1000.0, cur_sum * 0.8)
        hi_tot = float(max_total_bbl) if max_total_bbl not in (None, "") else (tank_cap or max(lo_tot, cur_sum * 1.2))
        a_ub.append([-1.0] * n)
        b_ub.append(-lo_tot)
        a_ub.append([1.0] * n)
        b_ub.append(hi_tot)

    if tank_cap is not None and t_exact is None:
        a_ub.append([1.0] * n)
        b_ub.append(tank_cap)

    lp_res = solve_linear_program(c_vec, a_ub, b_ub, a_eq, b_eq, bounds)
    relaxed = False
    violated_notes: list[str] = []

    if lp_res["status"] != "optimal":
        # OMS-style Soft-Constraint Relaxation: add non-negative slack variable s_k >= 0 to each spec constraint
        # with heavy penalty M so we always find the closest physically achievable recipe and pinpoint why it failed!
        m_spec = len(spec_cons)
        if m_spec > 0:
            big_m = 1e5
            c_soft = [*c_vec, *([big_m] * m_spec)]
            a_ub_soft: list[list[float]] = []
            b_ub_soft: list[float] = []
            for k_idx, sc in enumerate(spec_cons):
                slack_cols = [0.0] * m_spec
                slack_cols[k_idx] = -1.0  # a^T V - s_k <= 0
                a_ub_soft.append([*sc["coeffs"], *slack_cols])
                b_ub_soft.append(0.0)
            for extra_row, extra_rhs in zip(a_ub[m_spec:], b_ub[m_spec:]):
                a_ub_soft.append([*extra_row, *([0.0] * m_spec)])
                b_ub_soft.append(extra_rhs)
            a_eq_soft = [[*row, *([0.0] * m_spec)] for row in a_eq]
            bounds_soft = [*bounds, *((0.0, None) for _ in range(m_spec))]
            soft_res = solve_linear_program(c_soft, a_ub_soft, b_ub_soft, a_eq_soft, b_eq, bounds_soft)
            if soft_res["status"] == "optimal":
                relaxed = True
                x_full = soft_res["x"]
                sol_vols = x_full[:n]
                slacks = x_full[n:]
                for sc, sk in zip(spec_cons, slacks):
                    if sk > 1e-4:
                        violated_notes.append(f"{sc['label']} ({sc['limit']})")
                lp_res = {"status": "soft_optimal", "x": sol_vols}

    if lp_res.get("x") is None:
        raise ValueError("Volume bounds conflict with the target blend size (check locked heel, min/max stream barrels, and tank safe fill).")

    sol_vols = [max(0.0, float(v)) for v in lp_res["x"]]

    # Optional discrete railcar rounding for RAIL streams (550 bbl/car)
    car_bbl = default_bbl_per_unit("CARS", None)
    if whole_railcars:
        rail_idxs = [
            i for i, c in enumerate(components)
            if (c.get("source_kind") == "RAIL" or str(c.get("input_unit") or "").upper() == "CARS")
            and not c.get("is_fixed")
        ]
        if rail_idxs:
            delta_total = 0.0
            for ri in rail_idxs:
                cars = round(sol_vols[ri] / car_bbl)
                rounded_v = cars * car_bbl
                lo_r, hi_r = bounds[ri]
                if hi_r is not None and rounded_v > hi_r:
                    rounded_v = math.floor(hi_r / car_bbl) * car_bbl
                if rounded_v < lo_r:
                    rounded_v = math.ceil(lo_r / car_bbl) * car_bbl
                delta_total += (rounded_v - sol_vols[ri])
                sol_vols[ri] = rounded_v
            # Absorb rounding remainder into largest non-fixed non-rail tank/barge stream if total volume is fixed
            if t_exact is not None and abs(delta_total) > 1e-3:
                flex_idxs = [
                    i for i in range(n)
                    if i not in rail_idxs and not components[i].get("is_fixed") and components[i].get("source_kind") != "HEEL"
                ]
                if flex_idxs:
                    best_f = max(flex_idxs, key=lambda idx: sol_vols[idx])
                    lo_f, hi_f = bounds[best_f]
                    cand = sol_vols[best_f] - delta_total
                    if cand >= lo_f and (hi_f is None or cand <= hi_f):
                        sol_vols[best_f] = cand

    updated = copy.deepcopy(components)
    for i, v in enumerate(sol_vols):
        unit = str(updated[i].get("input_unit") or "BBL").upper()
        updated[i]["volume_bbl"] = round(v, 2)
        if unit == "CARS":
            updated[i]["input_qty"] = round(v / car_bbl, 2)
        elif unit == "KB":
            updated[i]["input_qty"] = round(v / 1000.0, 3)
        elif unit == "MT":
            api_cl = max(API_MIN, min(API_MAX, float(props[i]["api"])))
            updated[i]["input_qty"] = round(v / bbl_per_mt(api_cl), 2)
        elif unit == "PCT" and sum(sol_vols) > 0:
            updated[i]["input_qty"] = round(100.0 * v / sum(sol_vols), 2)
        else:
            updated[i]["input_unit"] = "BBL"
            updated[i]["input_qty"] = round(v, 2)

    pred = predict_blend(
        updated,
        model_config=cfg,
        spec_profile=spec_profile,
        custom_limits=custom_limits,
        receiving_tank=receiving_tank,
    )

    # Identify binding constraints for operator transparency
    binding = []
    tot_s = sum(sol_vols) or 1.0
    for sc in spec_cons:
        lhs = sum(ci * vi for ci, vi in zip(sc["coeffs"], sol_vols)) / tot_s
        if abs(lhs) < 1e-3:
            binding.append(sc["label"])

    summary_msg = (
        f"Infeasible to meet {', '.join(violated_notes)} strictly with these streams — showing closest achievable recipe."
        if relaxed
        else (
            f"Optimal recipe found ({', '.join(binding[:3])} at limit)."
            if binding
            else "Optimal recipe found within all specification limits."
        )
    )

    return {
        "status": "relaxed" if relaxed else "optimal",
        "objective": obj,
        "message": summary_msg,
        "violated_specs": violated_notes,
        "binding_specs": binding,
        "prediction": pred,
    }


def compute_backcast_deltas(predicted_specs: list[dict], actual_specs: list[dict]) -> list[dict]:
    """Compare a saved blend's predicted COA specs against an actual post-blend lab COA."""
    p_norm = _extract_normalized(predicted_specs)
    a_norm = _extract_normalized(actual_specs)
    compare_defs = (
        ("api", "API gravity", "°API", 2),
        ("visc50", "Viscosity @ 50°C", "cSt", 1),
        ("sulfur", "Sulfur", "wt%", 3),
        ("flash", "Flash point", "°F", 1),
        ("pour", "Pour point", "°F", 1),
        ("alsi", "Al + Si", "mg/kg", 1),
        ("sediment", "TSP / Sediment", "wt%", 2),
        ("carbon", "MCR", "wt%", 2),
        ("water", "Water", "vol%", 2),
        ("vanadium", "Vanadium", "mg/kg", 1),
        ("ccai", "CCAI", "", 0),
    )
    out = []
    for key, label, unit, dp in compare_defs:
        if key == "api":
            pv, av = p_norm.get("_api_val"), a_norm.get("_api_val")
        elif key in ("flash", "pour"):
            pv = p_norm[key]["f_num"] if key in p_norm and "f_num" in p_norm[key] else None
            av = a_norm[key]["f_num"] if key in a_norm and "f_num" in a_norm[key] else None
        else:
            pv = p_norm[key]["num"] if key in p_norm else None
            av = a_norm[key]["num"] if key in a_norm else None
        if pv is None and av is None:
            continue
        delta = round(av - pv, dp) if (pv is not None and av is not None) else None
        out.append({
            "key": key,
            "label": label,
            "unit": unit,
            "predicted": round(pv, dp) if pv is not None else None,
            "actual": round(av, dp) if av is not None else None,
            "delta": delta,
        })
    return out
