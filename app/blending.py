"""Charybdis Blending Engine: petroleum quality models, sensitivity sweeps, and pure-Python LP optimization.

Implements:
  - Refutas (volume-fraction) and ASTM D7152 (mass-fraction) Viscosity Blending Index (VBI),
    equivalent to OMS omsQLibs Fuel Oil Viscosity Index, plus ASTM D341 Walther cross-temperature translation.
  - OMS Scaled Rankine Flash Point Blending Index (Ethyl x=-0.06, Texaco x=-0.07, or conservative min).
  - OMS Scaled Rankine Pour / Cloud Point Blending Index (Ethyl x=0.08, Generic ASTM D5949, or conservative max).
  - Volumetric vs. gravimetric mass-balance weighting across Scylla's 37-spec COA catalog.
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
from .blend_math import (
    PLANNING_SG_FALLBACK, SEDIMENT_LABELS, _cst_from_d7152, _cst_from_vbi, _d7152_index, _vbi_from_cst,
    DEFAULT_WALTHER_SLOPE, blend_viscosity, clean_walther_slope, sediment_baselines,
    synthetic_viscosity_specs, viscosity_at_40, viscosity_at_50, viscosity_blend_spec, walther_visc_at_temp,
)
from .constants import API_MAX, API_MIN, api_from_sg, bbl_per_mt, default_bbl_per_unit, sg_from_api
from .platts_specs import (
    PLATTS_PROFILES,
    _c_to_f,
    _check_bounds,
    _extract_normalized,
    _f_to_c,
    _format_limit,
    _parse_specs_list,
    _sediment_rule_row,
    _unverified_sediment_alert,
    _viscosity_row,
    _viscosity_scorecard,
    component_sediment_specs,
    dens15_from_sg60,
    sg60_from_dens15,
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
            {"key": "sediment", "label": "Total Sediment (method unspecified)", "unit": "wt%", "max": 0.10, "guard_max": 0.08, "short": "Sed"},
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
             "min_api": 11.2, "guard_api": 11.7, "short": "API/Dens"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.8, "short": "Flash"},
            {"key": "pour", "label": "Pour point", "kind": "temp", "max_c": 30.0, "guard_max_c": 26.7, "short": "Pour"},
            {"key": "water", "label": "Water", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "Water"},
            {"key": "alsi", "label": "Al + Si (cat fines)", "unit": "mg/kg", "max": 60.0, "guard_max": 52.0, "short": "Al+Si"},
        ],
    },
    "PMI_Q4_TERM": {
        "code": "PMI_Q4_TERM",
        "name": "PMI Gulf/East Coast Term FO",
        "short_name": "PMI Term FO",
        "symbols": "PMI 32-OCT-26",
        "basis": "PMI Q4 Gulf/EC Term · 10–13 °API · 10–800 cSt · ≤4.5% S · Al+Si ≤60 · V ≤350",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "typicals": {"api": {"min": 11.5}, "visc50": {"max": 300.0}, "sulfur": {"max": 4.0}},
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 4.50, "guard_max": 4.30, "short": "S"},
            {"key": "api", "label": "API gravity", "unit": "°API", "min": 10.0, "max": 13.0,
             "guard_min": 10.3, "guard_max": 12.7, "slider": "api_slider", "short": "API"},
            {"key": "visc50", "label": "Viscosity @ 50°C", "unit": "cSt", "min": 10.0, "max": 800.0,
             "guard_min": 15.0, "guard_max": 760.0, "slider": "visc_slider", "short": "Visc"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.8,
             "slider": "flash_slider", "short": "Flash"},
            {"key": "water", "label": "Water", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "Water"},
            {"key": "alsi", "label": "Al + Si (cat fines)", "unit": "mg/kg", "max": 60.0, "guard_max": 52.0, "short": "Al+Si"},
            {"key": "vanadium", "label": "Vanadium", "unit": "mg/kg", "max": 350.0, "guard_max": 315.0, "short": "V"},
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

def _iso_min_api(max_dens: float) -> float:
    return round(api_from_sg(sg60_from_dens15(max_dens)), 1)


def _iso24_residual_profile(
    code: str,
    grade: str,
    *,
    table: int,
    sulfur_max: float,
    visc_min: float,
    visc_max: float,
    dens_max: float,
    ccai_max: float,
    mcr_max: float,
    pour_max_c: float,
    water_max: float,
    ash_max: float,
    v_max: float,
    na_max: float,
    alsi_max: float,
    bio: bool = False,
) -> dict:
    """Build an ISO 8217:2024 (7th Edition) Table 2, Table 3, or Table 4 residual marine fuel profile."""
    min_api = _iso_min_api(dens_max)
    tsp_only = table in (2, 3)
    sed_rule = (
        {"key": "tsp", "label": "Total Sediment Potential (TSP)", "unit": "wt%",
         "max": 0.10, "guard_max": 0.08, "iso_tsp_only": True, "short": "TSP"}
        if tsp_only else
        {"key": "sediment", "label": "Total Sediment Aged (TSP/TSA)", "unit": "wt%",
         "max": 0.10, "guard_max": 0.08, "accept_methods": ("tsp", "tsa"), "short": "Sed"}
    )
    v_guard_lo = round(visc_min + max(0.5, 0.05 * (visc_max - visc_min)), 1)
    v_guard_hi = round(visc_max - max(0.5, 0.05 * (visc_max - visc_min)), 1)
    s_guard = round(max(0.08, sulfur_max - (0.01 if sulfur_max <= 0.10 else (0.03 if sulfur_max <= 0.50 else 0.15))), 2)
    tbl_desc = (
        "Table 2 (≤0.50% S Residual — TSP Only)" if table == 2 else
        ("Table 3 (Bio-Residual RF — FAME up to 100%, TSP Only)" if table == 3 else
         "Table 4 (>0.50% S Residual HSFO — TSA or TSP)")
    )
    prof: dict[str, Any] = {
        "code": code,
        "name": f"ISO 8217:2024 {grade} ({tbl_desc.split(' — ')[0]})",
        "short_name": f"ISO24 {grade}",
        "symbols": code,
        "basis": (f"ISO 8217:2024 {tbl_desc} · {visc_min:g}–{visc_max:g} cSt @ 50°C · "
                  f"≤{dens_max:g} kg/m³ · ≤{sulfur_max:.2f}% S · CCAI ≤{ccai_max:g}"),
        "iso_edition": "2024",
        "iso_table": table,
        "forbid_hand_blend": False,
        "require_tsp": tsp_only,
        "check_ulo": True,
        "check_organic_chlorides": True,
        "allow_fame": bio,
        "fame_max_pct": None if bio else 0.5,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": sulfur_max, "guard_max": s_guard, "short": "S"},
            {"key": "visc50", "label": "Viscosity @ 50°C", "unit": "cSt",
             "min": visc_min, "max": visc_max, "guard_min": v_guard_lo, "guard_max": v_guard_hi, "short": "Visc"},
            {"key": "density_api", "label": "Density / API", "max_density": dens_max,
             "guard_density": round(dens_max - 2.0, 1), "min_api": min_api,
             "guard_api": round(min_api + 0.3, 1), "short": "API/Dens"},
            {"key": "ccai", "label": "CCAI", "unit": "", "max": ccai_max, "guard_max": ccai_max - 10.0, "short": "CCAI"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.5, "short": "Flash"},
            {"key": "h2s", "label": "H2S (liquid)", "unit": "mg/kg", "max": 2.00, "guard_max": 1.60, "short": "H2S"},
            {"key": "tan", "label": "Acid number", "unit": "mg KOH/g", "max": 2.5, "guard_max": 2.1, "short": "TAN"},
            sed_rule,
            {"key": "carbon", "label": "Carbon residue (MCR)", "unit": "wt%",
             "max": mcr_max, "guard_max": round(mcr_max - 1.0, 2), "short": "MCR"},
            {"key": "pour", "label": "Pour point", "kind": "temp",
             "max_c": pour_max_c, "guard_max_c": pour_max_c - 3.0, "short": "Pour"},
            {"key": "water", "label": "Water", "unit": "vol%",
             "max": water_max, "guard_max": round(water_max - 0.10, 2), "short": "Water"},
            {"key": "ash", "label": "Ash", "unit": "wt%",
             "max": ash_max, "guard_max": round(ash_max * 0.85, 3), "short": "Ash"},
            {"key": "vanadium", "label": "Vanadium", "unit": "mg/kg",
             "max": v_max, "guard_max": round(v_max * 0.9, 0), "short": "V"},
            {"key": "sodium", "label": "Sodium", "unit": "mg/kg",
             "max": na_max, "guard_max": round(na_max * 0.85, 0), "short": "Na"},
            {"key": "alsi", "label": "Al + Si (cat fines)", "unit": "mg/kg",
             "max": alsi_max, "guard_max": round(alsi_max - 8.0, 0), "short": "Al+Si"},
        ],
    }
    return prof


def _iso24_distillate_profile(
    code: str,
    grade: str,
    *,
    visc40_min: float,
    visc40_max: float,
    dens_max: float | None,
    cetane_idx_min: float | None,
    cetane_num_min: float | None,
    flash_min_c: float,
    pour_max_c: float | None,
    cloud_max_c: float | None,
    has_tse_water: bool,
    bio: bool,
    fame_free: bool = False,
    sulfur_max: float = 0.10,
) -> dict:
    """Build an ISO 8217:2024 (7th Edition) Table 1 distillate or bio-distillate marine fuel profile."""
    rules: list[dict[str, Any]] = [
        {"key": "sulfur", "label": "Sulfur (statutory)", "unit": "wt%",
         "max": sulfur_max, "guard_max": round(max(0.08, sulfur_max - 0.01), 2), "short": "S"},
        {"key": "visc40", "label": "Viscosity @ 40°C", "unit": "cSt",
         "min": visc40_min, "max": visc40_max,
         "guard_min": round(visc40_min + 0.2, 2), "guard_max": round(visc40_max - 0.3, 2), "short": "Visc 40"},
    ]
    if dens_max is not None:
        min_api = _iso_min_api(dens_max)
        rules.append({"key": "density_api", "label": "Density / API", "max_density": dens_max,
                      "guard_density": round(dens_max - 3.0, 1), "min_api": min_api,
                      "guard_api": round(min_api + 0.5, 1), "short": "API/Dens"})
    if cetane_idx_min is not None:
        rules.append({"key": "cetane_index", "label": "Cetane index (ISO 4264)", "unit": "",
                      "min": cetane_idx_min, "guard_min": cetane_idx_min + 1.0, "short": "CI"})
    if cetane_num_min is not None:
        rules.append({"key": "cetane_number", "label": "Cetane number", "unit": "",
                      "min": cetane_num_min, "guard_min": cetane_num_min + 1.0, "short": "CN"})
    rules.extend([
        {"key": "flash", "label": "Flash point", "kind": "temp",
         "min_c": flash_min_c, "guard_min_c": flash_min_c + 2.0, "short": "Flash"},
        {"key": "h2s", "label": "H2S (liquid)", "unit": "mg/kg", "max": 2.00, "guard_max": 1.60, "short": "H2S"},
        {"key": "tan", "label": "Acid number", "unit": "mg KOH/g", "max": 0.5, "guard_max": 0.4, "short": "TAN"},
    ])
    if has_tse_water:
        rules.append({"key": "tse", "label": "Total Sediment Existent (TSE)", "unit": "wt%",
                      "max": 0.10, "guard_max": 0.08, "short": "TSE"})
    if bio:
        rules.append({"key": "oxidation_stability_h", "label": "Oxidation stability (EN 15751)", "unit": "h",
                      "min": 8.0, "guard_min": 9.0, "short": "OxStab"})
    else:
        rules.append({"key": "oxidation_stability", "label": "Oxidation stability (ISO 12205)", "unit": "g/m³",
                      "max": 25.0, "guard_max": 20.0, "short": "OxStab"})
    rules.append({"key": "carbon", "label": "Carbon residue (MCR)", "unit": "wt%",
                  "max": 0.30, "guard_max": 0.25, "short": "MCR"})
    if cloud_max_c is not None:
        rules.append({"key": "cloud", "label": "Cloud point", "kind": "temp",
                      "max_c": cloud_max_c, "guard_max_c": cloud_max_c - 2.0, "short": "Cloud"})
    if pour_max_c is not None:
        rules.append({"key": "pour", "label": "Pour point (winter)", "kind": "temp",
                      "max_c": pour_max_c, "guard_max_c": pour_max_c - 2.0, "short": "Pour"})
    if has_tse_water:
        rules.append({"key": "water", "label": "Water", "unit": "vol%", "max": 0.30, "guard_max": 0.20, "short": "Water"})
    rules.extend([
        {"key": "ash", "label": "Ash", "unit": "wt%", "max": 0.010, "guard_max": 0.008, "short": "Ash"},
        {"key": "lubricity", "label": "Lubricity (WSD @ 60°C)", "unit": "µm",
         "max": 520.0, "guard_max": 480.0, "short": "Lub"},
    ])
    return {
        "code": code,
        "name": f"ISO 8217:2024 {grade} (Table 1 {'Bio-Distillate' if bio else 'Distillate'})",
        "short_name": f"ISO24 {grade}",
        "symbols": code,
        "basis": (f"ISO 8217:2024 Table 1 · {visc40_min:g}–{visc40_max:g} cSt @ 40°C · "
                  + (f"≤{dens_max:g} kg/m³ · " if dens_max else "")
                  + ("FAME up to 100%" if bio else ("Free of FAME" if fame_free else "FAME ≤0.5% de minimis"))),
        "iso_edition": "2024",
        "iso_table": 1,
        "fuel_type": "distillate",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "check_organic_chlorides": True,
        "allow_fame": bio,
        "fame_max_pct": None if bio else (0.0 if fame_free else 0.5),
        "rules": rules,
    }


def _iso10_residual_profile(
    code: str,
    grade: str,
    *,
    sulfur_max: float,
    visc_max: float,
    dens_max: float,
    ccai_max: float,
    mcr_max: float,
    pour_max_c: float,
    water_max: float,
    ash_max: float,
    v_max: float,
    na_max: float,
    alsi_max: float,
) -> dict:
    """Build an ISO 8217:2010 (4th Edition) Table 2 residual marine fuel profile (no min visc50, TSA or TSP)."""
    min_api = _iso_min_api(dens_max)
    return {
        "code": code,
        "name": f"ISO 8217:2010 {grade} (4th Ed Table 2)",
        "short_name": f"ISO10 {grade}",
        "symbols": code,
        "basis": (f"ISO 8217:2010 (4th Ed) Table 2 · ≤{visc_max:g} cSt @ 50°C (no min) · "
                  f"≤{dens_max:g} kg/m³ · CCAI ≤{ccai_max:g} · TSA or TSP ≤0.10%"),
        "iso_edition": "2010",
        "iso_table": 2,
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": True,
        "check_organic_chlorides": False,
        "allow_fame": False,
        "fame_max_pct": 0.1,
        "rules": [
            {"key": "sulfur", "label": "Sulfur (statutory)", "unit": "wt%",
             "max": sulfur_max, "guard_max": round(max(0.08, sulfur_max - 0.03), 2), "short": "S"},
            {"key": "visc50", "label": "Viscosity @ 50°C", "unit": "cSt",
             "max": visc_max, "guard_max": round(visc_max * 0.95, 1), "short": "Visc"},
            {"key": "density_api", "label": "Density / API", "max_density": dens_max,
             "guard_density": round(dens_max - 2.0, 1), "min_api": min_api,
             "guard_api": round(min_api + 0.3, 1), "short": "API/Dens"},
            {"key": "ccai", "label": "CCAI", "unit": "", "max": ccai_max, "guard_max": ccai_max - 10.0, "short": "CCAI"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.5, "short": "Flash"},
            {"key": "h2s", "label": "H2S (liquid)", "unit": "mg/kg", "max": 2.00, "guard_max": 1.60, "short": "H2S"},
            {"key": "tan", "label": "Acid number", "unit": "mg KOH/g", "max": 2.5, "guard_max": 2.1, "short": "TAN"},
            {"key": "sediment", "label": "Total Sediment Aged (TSP/TSA)", "unit": "wt%",
             "max": 0.10, "guard_max": 0.08, "accept_methods": ("tsp", "tsa"), "short": "Sed"},
            {"key": "carbon", "label": "Carbon residue (MCR)", "unit": "wt%",
             "max": mcr_max, "guard_max": round(max(0.5, mcr_max - 1.0), 2), "short": "MCR"},
            {"key": "pour", "label": "Pour point", "kind": "temp",
             "max_c": pour_max_c, "guard_max_c": pour_max_c - 3.0, "short": "Pour"},
            {"key": "water", "label": "Water", "unit": "vol%",
             "max": water_max, "guard_max": round(water_max - 0.10, 2), "short": "Water"},
            {"key": "ash", "label": "Ash", "unit": "wt%",
             "max": ash_max, "guard_max": round(ash_max * 0.85, 3), "short": "Ash"},
            {"key": "vanadium", "label": "Vanadium", "unit": "mg/kg",
             "max": v_max, "guard_max": round(v_max * 0.9, 0), "short": "V"},
            {"key": "sodium", "label": "Sodium", "unit": "mg/kg",
             "max": na_max, "guard_max": round(na_max * 0.85, 0), "short": "Na"},
            {"key": "alsi", "label": "Al + Si (cat fines)", "unit": "mg/kg",
             "max": alsi_max, "guard_max": round(alsi_max - 5.0, 0), "short": "Al+Si"},
        ],
    }


ISO_8217_PROFILES: dict[str, dict] = {
    # --- ISO 8217:2024 Table 2: Residual Marine Fuels ≤ 0.50% S (VLSFO -0,5 & ULSFO -0,1) ---
    "ISO24_RMA20_05": _iso24_residual_profile(
        "ISO24_RMA20_05", "RMA 20-0,5", table=2, sulfur_max=0.50, visc_min=2.0, visc_max=20.0,
        dens_max=955.0, ccai_max=860.0, mcr_max=10.00, pour_max_c=6.0, water_max=0.30,
        ash_max=0.070, v_max=150.0, na_max=50.0, alsi_max=40.0,
    ),
    "ISO24_RME180_05": _iso24_residual_profile(
        "ISO24_RME180_05", "RME 180-0,5", table=2, sulfur_max=0.50, visc_min=20.0, visc_max=180.0,
        dens_max=991.0, ccai_max=870.0, mcr_max=15.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO24_RMG380_05": _iso24_residual_profile(
        "ISO24_RMG380_05", "RMG 380-0,5", table=2, sulfur_max=0.50, visc_min=120.0, visc_max=380.0,
        dens_max=991.0, ccai_max=870.0, mcr_max=18.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO24_RMK500_05": _iso24_residual_profile(
        "ISO24_RMK500_05", "RMK 500-0,5", table=2, sulfur_max=0.50, visc_min=150.0, visc_max=500.0,
        dens_max=1010.0, ccai_max=870.0, mcr_max=20.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.150, v_max=450.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO24_RMA20_01": _iso24_residual_profile(
        "ISO24_RMA20_01", "RMA 20-0,1", table=2, sulfur_max=0.10, visc_min=2.0, visc_max=20.0,
        dens_max=955.0, ccai_max=860.0, mcr_max=10.00, pour_max_c=6.0, water_max=0.30,
        ash_max=0.070, v_max=150.0, na_max=50.0, alsi_max=40.0,
    ),
    "ISO24_RME180_01": _iso24_residual_profile(
        "ISO24_RME180_01", "RME 180-0,1", table=2, sulfur_max=0.10, visc_min=20.0, visc_max=180.0,
        dens_max=991.0, ccai_max=870.0, mcr_max=15.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO24_RMG380_01": _iso24_residual_profile(
        "ISO24_RMG380_01", "RMG 380-0,1", table=2, sulfur_max=0.10, visc_min=120.0, visc_max=380.0,
        dens_max=991.0, ccai_max=870.0, mcr_max=18.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO24_RMK500_01": _iso24_residual_profile(
        "ISO24_RMK500_01", "RMK 500-0,1", table=2, sulfur_max=0.10, visc_min=150.0, visc_max=500.0,
        dens_max=1010.0, ccai_max=870.0, mcr_max=20.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.150, v_max=450.0, na_max=100.0, alsi_max=60.0,
    ),
    # --- ISO 8217:2024 Table 3: Bio-Residual Marine Fuels (RF, FAME up to 100%, statutory 0.50% S default) ---
    "ISO24_RF20": _iso24_residual_profile(
        "ISO24_RF20", "RF 20", table=3, sulfur_max=0.50, visc_min=2.0, visc_max=20.0,
        dens_max=955.0, ccai_max=860.0, mcr_max=10.00, pour_max_c=6.0, water_max=0.30,
        ash_max=0.070, v_max=150.0, na_max=50.0, alsi_max=40.0, bio=True,
    ),
    "ISO24_RF80": _iso24_residual_profile(
        "ISO24_RF80", "RF 80", table=3, sulfur_max=0.50, visc_min=20.0, visc_max=80.0,
        dens_max=991.0, ccai_max=870.0, mcr_max=15.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0, bio=True,
    ),
    "ISO24_RF180": _iso24_residual_profile(
        "ISO24_RF180", "RF 180", table=3, sulfur_max=0.50, visc_min=80.0, visc_max=180.0,
        dens_max=991.0, ccai_max=870.0, mcr_max=15.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0, bio=True,
    ),
    "ISO24_RF380": _iso24_residual_profile(
        "ISO24_RF380", "RF 380", table=3, sulfur_max=0.50, visc_min=120.0, visc_max=380.0,
        dens_max=991.0, ccai_max=870.0, mcr_max=18.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0, bio=True,
    ),
    "ISO24_RF500": _iso24_residual_profile(
        "ISO24_RF500", "RF 500", table=3, sulfur_max=0.50, visc_min=380.0, visc_max=500.0,
        dens_max=1010.0, ccai_max=870.0, mcr_max=20.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.150, v_max=450.0, na_max=100.0, alsi_max=60.0, bio=True,
    ),
    # --- ISO 8217:2024 Table 4: Residual Marine Fuels > 0.50% S (HSFO H Grades, statutory 3.50% S default) ---
    "ISO24_RME180H": _iso24_residual_profile(
        "ISO24_RME180H", "RME 180H", table=4, sulfur_max=3.50, visc_min=20.0, visc_max=180.0,
        dens_max=991.0, ccai_max=860.0, mcr_max=15.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.070, v_max=150.0, na_max=50.0, alsi_max=50.0,
    ),
    "ISO24_RMG180H": _iso24_residual_profile(
        "ISO24_RMG180H", "RMG 180H", table=4, sulfur_max=3.50, visc_min=20.0, visc_max=180.0,
        dens_max=991.0, ccai_max=870.0, mcr_max=18.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO24_RMG380H": _iso24_residual_profile(
        "ISO24_RMG380H", "RMG 380H", table=4, sulfur_max=3.50, visc_min=120.0, visc_max=380.0,
        dens_max=991.0, ccai_max=870.0, mcr_max=18.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO24_RMK500H": _iso24_residual_profile(
        "ISO24_RMK500H", "RMK 500H", table=4, sulfur_max=3.50, visc_min=150.0, visc_max=500.0,
        dens_max=1010.0, ccai_max=870.0, mcr_max=20.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.150, v_max=450.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO24_RMK700H": _iso24_residual_profile(
        "ISO24_RMK700H", "RMK 700H", table=4, sulfur_max=3.50, visc_min=150.0, visc_max=700.0,
        dens_max=1010.0, ccai_max=870.0, mcr_max=20.00, pour_max_c=30.0, water_max=0.50,
        ash_max=0.150, v_max=450.0, na_max=100.0, alsi_max=60.0,
    ),
    # --- ISO 8217:2024 Table 1: Distillate & Bio-Distillate Marine Fuels (DM & DF Grades) ---
    "ISO24_DMX": _iso24_distillate_profile(
        "ISO24_DMX", "DMX", visc40_min=1.4, visc40_max=5.5, dens_max=None,
        cetane_idx_min=45.0, cetane_num_min=None, flash_min_c=43.0, pour_max_c=None, cloud_max_c=-16.0,
        has_tse_water=False, bio=False, fame_free=True, sulfur_max=0.10,
    ),
    "ISO24_DMA": _iso24_distillate_profile(
        "ISO24_DMA", "DMA", visc40_min=2.0, visc40_max=6.0, dens_max=890.0,
        cetane_idx_min=40.0, cetane_num_min=None, flash_min_c=60.0, pour_max_c=-6.0, cloud_max_c=None,
        has_tse_water=False, bio=False, sulfur_max=0.10,
    ),
    "ISO24_DFA": _iso24_distillate_profile(
        "ISO24_DFA", "DFA", visc40_min=2.0, visc40_max=6.0, dens_max=890.0,
        cetane_idx_min=None, cetane_num_min=40.0, flash_min_c=60.0, pour_max_c=-6.0, cloud_max_c=None,
        has_tse_water=False, bio=True, sulfur_max=0.10,
    ),
    "ISO24_DMZ": _iso24_distillate_profile(
        "ISO24_DMZ", "DMZ", visc40_min=3.0, visc40_max=6.0, dens_max=890.0,
        cetane_idx_min=40.0, cetane_num_min=None, flash_min_c=60.0, pour_max_c=-6.0, cloud_max_c=None,
        has_tse_water=False, bio=False, sulfur_max=0.10,
    ),
    "ISO24_DFZ": _iso24_distillate_profile(
        "ISO24_DFZ", "DFZ", visc40_min=3.0, visc40_max=6.0, dens_max=890.0,
        cetane_idx_min=None, cetane_num_min=40.0, flash_min_c=60.0, pour_max_c=-6.0, cloud_max_c=None,
        has_tse_water=False, bio=True, sulfur_max=0.10,
    ),
    "ISO24_DMB": _iso24_distillate_profile(
        "ISO24_DMB", "DMB", visc40_min=2.0, visc40_max=11.0, dens_max=900.0,
        cetane_idx_min=35.0, cetane_num_min=None, flash_min_c=60.0, pour_max_c=0.0, cloud_max_c=None,
        has_tse_water=True, bio=False, sulfur_max=0.50,
    ),
    "ISO24_DFB": _iso24_distillate_profile(
        "ISO24_DFB", "DFB", visc40_min=2.0, visc40_max=11.0, dens_max=900.0,
        cetane_idx_min=None, cetane_num_min=35.0, flash_min_c=60.0, pour_max_c=0.0, cloud_max_c=None,
        has_tse_water=True, bio=True, sulfur_max=0.50,
    ),
    # --- ISO 8217:2010 (4th Edition) Reference Profiles ---
    "ISO10_RMA10": _iso10_residual_profile(
        "ISO10_RMA10", "RMA 10", sulfur_max=0.50, visc_max=10.0, dens_max=920.0, ccai_max=850.0,
        mcr_max=2.50, pour_max_c=6.0, water_max=0.30, ash_max=0.040, v_max=50.0, na_max=50.0, alsi_max=25.0,
    ),
    "ISO10_RMB30": _iso10_residual_profile(
        "ISO10_RMB30", "RMB 30", sulfur_max=0.50, visc_max=30.0, dens_max=960.0, ccai_max=860.0,
        mcr_max=10.00, pour_max_c=6.0, water_max=0.50, ash_max=0.070, v_max=150.0, na_max=100.0, alsi_max=40.0,
    ),
    "ISO10_RMD80": _iso10_residual_profile(
        "ISO10_RMD80", "RMD 80", sulfur_max=0.50, visc_max=80.0, dens_max=975.0, ccai_max=860.0,
        mcr_max=14.00, pour_max_c=30.0, water_max=0.50, ash_max=0.070, v_max=150.0, na_max=100.0, alsi_max=40.0,
    ),
    "ISO10_RME180": _iso10_residual_profile(
        "ISO10_RME180", "RME 180", sulfur_max=0.50, visc_max=180.0, dens_max=991.0, ccai_max=860.0,
        mcr_max=15.00, pour_max_c=30.0, water_max=0.50, ash_max=0.070, v_max=150.0, na_max=50.0, alsi_max=50.0,
    ),
    "ISO10_RMG380": _iso10_residual_profile(
        "ISO10_RMG380", "RMG 380", sulfur_max=0.50, visc_max=380.0, dens_max=991.0, ccai_max=870.0,
        mcr_max=18.00, pour_max_c=30.0, water_max=0.50, ash_max=0.100, v_max=350.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO10_RMK700": _iso10_residual_profile(
        "ISO10_RMK700", "RMK 700", sulfur_max=3.50, visc_max=700.0, dens_max=1010.0, ccai_max=870.0,
        mcr_max=20.00, pour_max_c=30.0, water_max=0.50, ash_max=0.150, v_max=450.0, na_max=100.0, alsi_max=60.0,
    ),
    "ISO10_DMA": {
        **_iso24_distillate_profile(
            "ISO10_DMA", "DMA", visc40_min=2.0, visc40_max=6.0, dens_max=890.0,
            cetane_idx_min=40.0, cetane_num_min=None, flash_min_c=60.0, pour_max_c=-6.0, cloud_max_c=None,
            has_tse_water=False, bio=False, sulfur_max=1.50,
        ),
        "name": "ISO 8217:2010 DMA (4th Ed Table 1)",
        "short_name": "ISO10 DMA",
        "basis": "ISO 8217:2010 (4th Ed) Table 1 · 2.0–6.0 cSt @ 40°C · ≤890 kg/m³ · ≤1.50% S · FAME ≤0.1% de minimis",
        "iso_edition": "2010",
        "check_organic_chlorides": False,
        "fame_max_pct": 0.1,
    },
    "ISO10_DMB": {
        **_iso24_distillate_profile(
            "ISO10_DMB", "DMB", visc40_min=2.0, visc40_max=11.0, dens_max=900.0,
            cetane_idx_min=35.0, cetane_num_min=None, flash_min_c=60.0, pour_max_c=0.0, cloud_max_c=None,
            has_tse_water=True, bio=False, sulfur_max=2.00,
        ),
        "name": "ISO 8217:2010 DMB (4th Ed Table 1)",
        "short_name": "ISO10 DMB",
        "basis": "ISO 8217:2010 (4th Ed) Table 1 · 2.0–11.0 cSt @ 40°C · ≤900 kg/m³ · ≤2.00% S · FAME ≤0.1% de minimis",
        "iso_edition": "2010",
        "check_organic_chlorides": False,
        "fame_max_pct": 0.1,
    },
}

EXTRA_PROFILES.update(ISO_8217_PROFILES)

BLEND_PROFILES: dict[str, dict] = {**PLATTS_PROFILES, **EXTRA_PROFILES}

COUNTERPARTY_OVERLAYS: list[dict] = [
    {
        "code": "SUNOCO_API_CAP",
        "label": "Sunoco RMG 380 (API ≤ 13°)",
        "counterparty": "Sunoco",
        "deal_ref": "191126CESU1",
        "limits_patch": {"api": {"max": 13.0}},
        "econ_sliders": {"api_basis": 12.0},
        "note": "Adds 13.0° API max cap to RMG 380 HSFO. 12.0° API is a pricing basis, not a quality floor.",
    },
    {
        "code": "MAERSK_RMK500_SLIDER",
        "label": "Maersk RMK 500 (10.5° API Basis)",
        "counterparty": "Maersk",
        "deal_ref": "301126CEMA1",
        "base_preset": "RMK_500",
        "econ_sliders": {"api_basis": 10.5},
        "note": "ISO 8217:2010 RMK 500 (500 cSt, 8.5° API / 1010 kg/m³). 10.5° API fixed slider is a pricing basis, not a hard floor.",
    },
    {
        "code": "VALERO_PAJARITOS_ULO",
        "label": "Valero Pajaritos ULO",
        "counterparty": "Valero",
        "deal_ref": "BGC 2511088 / 2511092",
        "limits_patch": {
            "phosphorus": {"max": 5.0},
            "zinc": {"max": 2.0},
            "calcium": {"max": 20.0},
            "organic_chlorides": {"max": 5.0},
        },
        "forbid_h2s_scavenger": True,
        "note": "P ≤ 5, Zn ≤ 2, Ca ≤ 20 (D5708A); Org Cl ≤ 5 (D7536); no lubes, chemicals or H₂S scavenger (confirm units on original).",
    },
    {
        "code": "P66_PAJARITOS",
        "label": "P66 Pajaritos (125°F / No Scav)",
        "counterparty": "Phillips 66",
        "deal_ref": "ZS261033100893",
        "forbid_h2s_scavenger": True,
        "delivery_temp_f": 125.0,
        "soft_specs": ["flash"],
        "econ_sliders": {"flash_basis_f": 140.0},
        "note": "Untreated for H₂S; max cargo delivery temp 125°F; flash < 140°F carries a price discount (not a hard min).",
    },
    {
        "code": "MONJASA_HFO6_30",
        "label": "Monjasa HFO #6 (3.0% S)",
        "counterparty": "Monjasa",
        "deal_ref": "ZS260932785228",
        "limits_patch": {"sulfur": {"max": 3.00}},
        "note": "Tightens sulfur cap to 3.0% S per attached HFO #6 table (confirm vs 3.5% headline before reuse).",
    },
]

def _profile_envelope(p: dict) -> dict:
    """Numeric limit envelope for plotting spec windows & bullet gauges in Scylla and Charybdis."""
    env: dict[str, float | None] = {
        "sulfur_max": None,
        "sulfur_guard_max": None,
        "visc50_min": None,
        "visc50_max": None,
        "visc50_guard_min": None,
        "visc50_guard_max": None,
        "visc40_min": None,
        "visc40_max": None,
        "api_min": None,
        "api_max": None,
        "density_max": None,
        "ccai_max": None,
        "flash_min_f": None,
        "pour_max_f": None,
        "alsi_max": None,
        "carbon_max": None,
        "water_max": None,
        "ash_max": None,
        "vanadium_max": None,
        "sodium_max": None,
        "h2s_max": None,
        "tan_max": None,
        "fame_max": p.get("fame_max_pct"),
        "organic_chlorides_max": 50.0 if p.get("check_organic_chlorides") else None,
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
        elif k == "visc40":
            env["visc40_min"] = r.get("min")
            env["visc40_max"] = r.get("max")
        elif k == "density_api":
            env["api_min"] = r.get("min_api")
            env["density_max"] = r.get("max_density")
        elif k == "api":
            env["api_min"] = r.get("min")
            env["api_max"] = r.get("max")
        elif k == "density":
            env["density_max"] = r.get("max")
        elif k == "ccai":
            env["ccai_max"] = r.get("max")
        elif k == "flash" and r.get("min_c") is not None:
            env["flash_min_f"] = round(r["min_c"] * 9.0 / 5.0 + 32.0, 1)
        elif k == "pour" and r.get("max_c") is not None:
            env["pour_max_f"] = round(r["max_c"] * 9.0 / 5.0 + 32.0, 1)
        elif k in ("alsi", "carbon", "water", "ash", "vanadium", "sodium", "h2s", "tan", "fame", "organic_chlorides"):
            env[f"{k}_max"] = r.get("max")
        elif k in SEDIMENT_LABELS:
            for bound in ("min", "max"):
                if r.get(bound) is not None:
                    env[f"{k}_{bound}"] = r[bound]
    return env


BLEND_PROFILE_META = [
    {
        "code": p["code"],
        "name": p["name"],
        "short_name": p["short_name"],
        "symbols": p["symbols"],
        "basis": p["basis"],
        "iso_edition": p.get("iso_edition"),
        "iso_table": p.get("iso_table"),
        "allow_fame": bool(p.get("allow_fame")),
        "require_tsp": bool(p.get("require_tsp")),
        "forbid_hand_blend": bool(p.get("forbid_hand_blend")),
        "in_platts_deal": p["code"] in PLATTS_PROFILES,
        "envelope": _profile_envelope(p),
    }
    for p in BLEND_PROFILES.values()
]

DEFAULT_MODEL_CONFIG = {
    "visc_basis": "vol",             # 'vol' (Classic Refutas / OMS) | 'mass' (ASTM D7152) | 'linear' (Linear Vol Avg)
    "walther_slope": DEFAULT_WALTHER_SLOPE,  # Assumed B for a one-point temperature translation
    "flash_method": "ethyl",         # 'ethyl' (x=-0.06) | 'texaco' (x=-0.07) | 'min' | 'custom'
    "flash_exponent": -0.06,         # Custom Rankine exponent when flash_method == 'custom'
    "pour_method": "ethyl",          # 'ethyl' (x=0.08) | 'generic' (1/12.8852) | 'max' | 'custom'
    "pour_exponent": 0.08,           # Custom Rankine exponent when pour_method == 'custom'
    "censored_mode": "at_limit",     # 'at_limit' (<0.05 -> 0.05) | 'half_limit' (<0.05 -> 0.025) | 'zero' (<0.05 -> 0)
    "missing_spec_mode": "normalize",  # 'normalize' (avg over streams w/ data) | 'zero_trace' (unreported trace specs = 0)
    "shrinkage_pct": 0.0,            # Volumetric shrinkage/expansion % (-5.0 .. +5.0)
    "auto_shrinkage": False,         # Auto API-spread hydrocarbon shrinkage (API MPMS Ch 12.3)
    "drain_floor_mode": "critical_heel",  # 'critical_heel' (1-3 kb) | 'min_circ'
    "visc_bias_cst": 0.0,            # Calibration bias on Visc @ 50°C (cSt)
    "sulfur_bias_wt": 0.0,           # Calibration bias on Sulfur (wt%)
    "api_bias": 0.0,                 # Calibration bias on API (°API)
    "flash_bias_f": 0.0,             # Calibration bias on Flash (°F)
    "pour_bias_f": 0.0,              # Calibration bias on Pour (°F)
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
    "cloud": {"label": "Cloud point", "kind": "temp", "short": "Cloud"},
    "cfpp": {"label": "Cold Filter Plugging Point (CFPP)", "kind": "temp", "short": "CFPP"},
    "alsi": {"label": "Al + Si (cat fines)", "unit": "mg/kg", "short": "Al+Si"},
    "water": {"label": "Water", "unit": "vol%", "short": "Water"},
    "bsw": {"label": "BS&W", "unit": "vol%", "short": "BS&W"},
    **{k: {"label": label, "unit": "wt%", "short": "Sed" if k == "sediment" else k.upper()}
       for k, label in SEDIMENT_LABELS.items()},
    "carbon": {"label": "Carbon residue (MCR)", "unit": "wt%", "short": "MCR"},
    "ash": {"label": "Ash", "unit": "wt%", "short": "Ash"},
    "vanadium": {"label": "Vanadium", "unit": "mg/kg", "short": "V"},
    "sodium": {"label": "Sodium", "unit": "mg/kg", "short": "Na"},
    "nickel": {"label": "Nickel", "unit": "mg/kg", "short": "Ni"},
    "calcium": {"label": "Calcium", "unit": "mg/kg", "short": "Ca"},
    "zinc": {"label": "Zinc", "unit": "mg/kg", "short": "Zn"},
    "phosphorus": {"label": "Phosphorus", "unit": "mg/kg", "short": "P"},
    "organic_chlorides": {"label": "Organic Chlorides (EN 14077 / D7536)", "unit": "mg/kg", "short": "Org Cl"},
    "chlorides": {"label": "Total Chlorides", "unit": "mg/kg", "short": "Cl"},
    "asphaltenes": {"label": "Asphaltenes", "unit": "wt%", "short": "Asph"},
    "fame": {"label": "FAME Content", "unit": "wt%", "short": "FAME"},
    "net_energy": {"label": "Net Specific Energy", "unit": "MJ/kg", "short": "Qnp"},
    "gross_energy": {"label": "Gross Specific Energy", "unit": "MJ/kg", "short": "Qgv"},
    "vgc": {"label": "Viscosity-Gravity Constant (VGC)", "unit": "", "short": "VGC"},
    "cetane_index": {"label": "Cetane Index (ISO 4264)", "unit": "", "short": "CI"},
    "cetane_number": {"label": "Cetane Number", "unit": "", "short": "CN"},
    "lubricity": {"label": "Lubricity (WSD @ 60°C)", "unit": "µm", "short": "Lub"},
    "oxidation_stability": {"label": "Oxidation Stability (ISO 12205)", "unit": "g/m³", "short": "OxStab"},
    "oxidation_stability_h": {"label": "Oxidation Stability (EN 15751)", "unit": "h", "short": "OxStab h"},
    "h2s": {"label": "H2S", "unit": "mg/kg", "short": "H2S"},
    "tan": {"label": "Acid number", "unit": "mg KOH/g", "short": "TAN"},
    "ccai": {"label": "CCAI", "unit": "", "short": "CCAI"},
}


def _clean_float(val: Any, default: float, lo: float, hi: float) -> float:
    if val is None or val == "":
        return default
    try:
        n = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(n):
        return default
    return max(lo, min(hi, n))


def clean_model_config(raw: Any) -> dict:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    out = dict(DEFAULT_MODEL_CONFIG)
    if raw.get("visc_basis") in ("vol", "mass", "linear"):
        out["visc_basis"] = raw["visc_basis"]
    out["walther_slope"] = clean_walther_slope(raw.get("walther_slope"))
    if raw.get("flash_method") in ("ethyl", "texaco", "min", "custom"):
        out["flash_method"] = raw["flash_method"]
    out["flash_exponent"] = _clean_float(raw.get("flash_exponent"), -0.06, -0.50, -0.01)
    if raw.get("pour_method") in ("ethyl", "generic", "max", "custom"):
        out["pour_method"] = raw["pour_method"]
    out["pour_exponent"] = _clean_float(raw.get("pour_exponent"), 0.08, 0.01, 0.50)
    if raw.get("censored_mode") in ("at_limit", "half_limit", "zero"):
        out["censored_mode"] = raw["censored_mode"]
    if raw.get("missing_spec_mode") in ("normalize", "zero_trace"):
        out["missing_spec_mode"] = raw["missing_spec_mode"]
    out["shrinkage_pct"] = _clean_float(raw.get("shrinkage_pct"), 0.0, -5.0, 5.0)
    out["auto_shrinkage"] = bool(raw.get("auto_shrinkage"))
    if raw.get("drain_floor_mode") in ("critical_heel", "min_circ"):
        out["drain_floor_mode"] = raw["drain_floor_mode"]
    out["visc_bias_cst"] = _clean_float(raw.get("visc_bias_cst"), 0.0, -200.0, 200.0)
    out["sulfur_bias_wt"] = _clean_float(raw.get("sulfur_bias_wt"), 0.0, -5.0, 5.0)
    out["api_bias"] = _clean_float(raw.get("api_bias"), 0.0, -10.0, 10.0)
    out["flash_bias_f"] = _clean_float(raw.get("flash_bias_f"), 0.0, -50.0, 50.0)
    out["pour_bias_f"] = _clean_float(raw.get("pour_bias_f"), 0.0, -50.0, 50.0)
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

def flash_index(flash_f: float, method: str = "ethyl", custom_exp: float | None = None) -> float:
    """OMS Scaled Rankine Flash Point Index (pp. 34-35). Scale = 600 °R prevents float underflow."""
    if method == "custom" and custom_exp is not None:
        x = custom_exp
    else:
        x = -0.07 if method == "texaco" else -0.06
    r = max(flash_f + 460.0, 480.0)
    return (r / 600.0) ** (1.0 / x)


def flash_from_index(idx: float, method: str = "ethyl", custom_exp: float | None = None) -> float:
    if method == "custom" and custom_exp is not None:
        x = custom_exp
    else:
        x = -0.07 if method == "texaco" else -0.06
    return 600.0 * (max(idx, 1e-12) ** x) - 460.0


def pour_index(pour_f: float, method: str = "ethyl", custom_exp: float | None = None) -> float:
    """OMS Scaled Rankine Pour / Cloud Point Index (pp. 36-38). Scale = 500 °R."""
    if method == "custom" and custom_exp is not None:
        x = custom_exp
    else:
        x = (1.0 / 12.8852) if method == "generic" else 0.08
    r = max(pour_f + 460.0, 360.0)
    return (r / 500.0) ** (1.0 / x)


def pour_from_index(idx: float, method: str = "ethyl", custom_exp: float | None = None) -> float:
    if method == "custom" and custom_exp is not None:
        x = custom_exp
    else:
        x = (1.0 / 12.8852) if method == "generic" else 0.08
    return 500.0 * (max(idx, 1e-12) ** x) - 460.0


def calc_ccai(density_15_kgm3: float, visc50_cst: float) -> float:
    """ISO 8217 Calculated Carbon Aromaticity Index from Density @ 15°C (kg/m³) and Viscosity @ 50°C (cSt)."""
    if visc50_cst <= 0.2:
        return round(density_15_kgm3 - 80.6, 1)
    return round(density_15_kgm3 - 140.7 * math.log10(math.log10(visc50_cst + 0.85)) - 80.6, 1)


def calc_specific_energy(
    density_15_kgm3: float,
    sulfur_wt_pct: float = 0.0,
    water_vol_pct: float = 0.0,
    ash_wt_pct: float = 0.0,
    *,
    distillate: bool = False,
    fame_wt_pct: float | None = None,
) -> dict[str, float] | None:
    """ISO 8217:2024 Annex J / ISO 8217:2010 Annex E Net & Gross Specific Energy (MJ/kg).

    Per Clause 6.18 & Annex J.1, this empirical density-based equation is valid only for FAME-free
    petroleum marine fuels (`fame <= 0.5 wt%`); when `fame > 0.5 wt%`, returns `None` because ASTM D240
    calorimetric determination is required.
    """
    if density_15_kgm3 is None or density_15_kgm3 <= 500.0:
        return None
    if fame_wt_pct is not None and fame_wt_pct > 0.5:
        return None
    rho = float(density_15_kgm3)
    w_s = max(0.0, float(sulfur_wt_pct or 0.0))
    w_a = max(0.0, float(ash_wt_pct or 0.0))
    # Convert water % V/V to % m/m using density of water at 15°C (~999.0 kg/m³)
    w_w = max(0.0, float(water_vol_pct or 0.0)) * (999.0 / rho)
    f_hc = max(0.0, 1.0 - 0.01 * (w_w + w_a + w_s))
    if distillate:
        q_np = (46.423 - 8.792e-6 * (rho ** 2) + 3.170e-3 * rho) * f_hc + 0.0942 * w_s - 0.02449 * w_w
        q_gv = (51.916 - 8.792e-6 * (rho ** 2)) * f_hc + 0.0942 * w_s
    else:
        q_np = (46.704 - 8.802e-6 * (rho ** 2) + 3.167e-3 * rho) * f_hc + 0.0942 * w_s - 0.02449 * w_w
        q_gv = (52.190 - 8.802e-6 * (rho ** 2)) * f_hc + 0.0942 * w_s
    return {"net_mj_kg": round(q_np, 2), "gross_mj_kg": round(q_gv, 2)}


def calc_vgc(
    density_15_kgm3: float,
    *,
    visc100_cst: float | None = None,
    visc50_cst: float | None = None,
    visc40_cst: float | None = None,
    walther_slope: float = DEFAULT_WALTHER_SLOPE,
    fame_wt_pct: float | None = None,
) -> float | None:
    """ISO 8217:2024 Clause 7 & Annex K Formula (K.1) / ASTM D2501 Viscosity-Gravity Constant (VGC).

    Characterizes hydrocarbon chemical nature (~0.80 paraffinic, ~0.85 naphthenic, >=0.90 aromatic/cracked)
    for compatibility & stability screening. Per Annex K, not applicable when FAME > 0.5 wt%.
    """
    if density_15_kgm3 is None or density_15_kgm3 <= 500.0:
        return None
    if fame_wt_pct is not None and fame_wt_pct > 0.5:
        return None
    rho_kgl = float(density_15_kgm3) / 1000.0
    eta100 = visc100_cst
    if eta100 is None:
        if visc50_cst is not None and visc40_cst is not None and visc50_cst > 0.5 and visc40_cst > visc50_cst:
            # Exact two-point Walther translation to 100°C
            z40 = math.log10(math.log10(visc40_cst + 0.7))
            z50 = math.log10(math.log10(visc50_cst + 0.7))
            slope = (z40 - z50) / (math.log10(323.15) - math.log10(313.15))
            eta100 = walther_visc_at_temp(visc50_cst, 50.0, 100.0, max(1.2, min(6.5, slope)))
        elif visc50_cst is not None and visc50_cst > 0.5:
            eta100 = walther_visc_at_temp(visc50_cst, 50.0, 100.0, walther_slope)
        elif visc40_cst is not None and visc40_cst > 0.5:
            eta100 = walther_visc_at_temp(visc40_cst, 40.0, 100.0, walther_slope)

    if eta100 is not None and eta100 > 0.95:
        log_term = math.log10(eta100 - 0.8)
        denom = 0.90 - 0.097 * log_term
        if abs(denom) > 1e-6:
            return round((rho_kgl - 0.108 - 0.1255 * log_term) / denom, 3)

    # ASTM D2501 40°C correlation fallback when 100°C viscosity is below the Formula (K.1) 0.95 cSt domain
    eta40 = visc40_cst
    if eta40 is None and visc50_cst is not None and visc50_cst > 0.5:
        eta40 = walther_visc_at_temp(visc50_cst, 50.0, 40.0, walther_slope)
    if eta40 is not None and eta40 > 5.8:
        log_term40 = math.log10(eta40 - 5.5)
        denom40 = 0.94 - 0.109 * log_term40
        if abs(denom40) > 1e-6:
            return round((rho_kgl - 0.0664 - 0.1154 * log_term40) / denom40, 3)
    return None


def _reading_num(norm: dict, key: str, censored_mode: str = "at_limit") -> float | None:
    r = norm.get(key)
    if not r:
        return None
    val = float(r["num"])
    if r.get("op") == "<":
        if censored_mode == "half_limit":
            return val * 0.5
        if censored_mode == "zero":
            return 0.0
    return val


def _extract_stream_props(specs_raw: Any, censored_mode: str = "at_limit", walther_slope: float = DEFAULT_WALTHER_SLOPE) -> dict:
    """Normalize a stream's COA specs and derive SG, API, Density@15C, Visc@50C (with Walther fallback), Flash & Pour."""
    specs = _parse_specs_list(specs_raw)
    norm = _extract_normalized(specs)

    # Temperature normalization for cloud, cfpp & aniline (platts_specs._extract_normalized handles flash, pour, cloud, cfpp)
    for tkey in ("cloud", "cfpp", "aniline"):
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
        sg = round(sg60_from_dens15(dens), 5)
    if sg is None:
        sg = PLANNING_SG_FALLBACK  # fallback fuel-oil SG if completely untyped
    if api is None:
        api = round(api_from_sg(sg), 2)
    if dens is None:
        dens = round(dens15_from_sg60(sg), 1)

    # Viscosity resolution at 50°C (residual) and 40°C (distillate)
    visc_source = viscosity_at_50(norm, walther_slope, censored_mode)
    visc40_source = viscosity_at_40(norm, walther_slope, censored_mode)
    # A reporting bound is not a second point on a Walther curve, including
    # when synthetic other-temperature rows are later reused as a component.
    v40 = norm["visc40"]["num"] if "visc40" in norm and not norm["visc40"]["op"] else None
    v40_eff = v40 if (v40 and v40 > 0.2) else visc40_source["value_cst"]
    v100 = norm["visc100"]["num"] if "visc100" in norm and not norm["visc100"]["op"] else None

    return {
        "specs": specs,
        "norm": norm,
        "sg": sg,
        "api": api,
        "dens15": dens,
        "visc50": visc_source["value_cst"],
        "visc40": v40 if (v40 and v40 > 0.2) else None,
        "visc40_eff": v40_eff if (v40_eff and v40_eff > 0.2) else None,
        "visc40_source": visc40_source,
        "visc100": v100 if (v100 and v100 > 0.2) else None,
        "visc_note": visc_source["note"],
        "viscosity_source": visc_source,
        "flash_f": norm["flash"]["f_num"] if "flash" in norm and "f_num" in norm["flash"] else None,
        "pour_f": norm["pour"]["f_num"] if "pour" in norm and "f_num" in norm["pour"] else None,
        "cloud_f": norm["cloud"]["f_num"] if "cloud" in norm and "f_num" in norm["cloud"] else None,
        "cfpp_f": norm["cfpp"]["f_num"] if "cfpp" in norm and "f_num" in norm["cfpp"] else None,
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
        car_bbl = (
            float(comp["bbl_per_unit"])
            if comp.get("bbl_per_unit") not in (None, "", 0) and float(comp["bbl_per_unit"]) > 0
            else default_bbl_per_unit("CARS", None)
        )
        return qty * car_bbl
    if unit == "MT":
        # An evaluated component retains the exact conversion used by the model;
        # its displayed API and volume have already been rounded.
        if props.get("bbl_per_mt") is not None:
            return qty * props["bbl_per_mt"]
        api_v = max(API_MIN, min(API_MAX, float(props["api"])))
        return qty * bbl_per_mt(api_v)
    if unit == "PCT":
        basis = float(target_total_bbl) if (target_total_bbl and target_total_bbl > 0) else 50000.0
        return (qty / 100.0) * basis
    return qty


# --------------------------------------------------------------------------- Blend Prediction & Evaluation

MASS_SPEC_DEFS = (
    ("sulfur", "Sulfur", "wt%", 3),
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
    ("organic_chlorides", "Organic Chlorides", "mg/kg", 1),
    ("chlorides", "Chlorides", "mg/kg", 1),
    ("nitrogen", "Nitrogen", "mg/kg", 1),
    ("h2s", "H2S", "mg/kg", 2),
    ("tan", "Acid number", "mg KOH/g", 2),
    ("asphaltenes", "Asphaltenes", "wt%", 2),
    ("fame", "FAME Content", "wt%", 2),
    ("net_energy", "Net Specific Energy", "MJ/kg", 2),
    ("gross_energy", "Gross Specific Energy", "MJ/kg", 2),
)

VOL_SPEC_DEFS = (
    ("water", "Water", "vol%", 2),
    ("bsw", "BS&W", "vol%", 2),
    ("cetane_index", "Cetane Index (ISO 4264)", "", 1),
    ("cetane_number", "Cetane Number", "", 1),
    ("lubricity", "Lubricity (WSD @ 60°C)", "µm", 0),
    ("oxidation_stability", "Oxidation Stability (ISO 12205)", "g/m³", 1),
    ("oxidation_stability_h", "Oxidation Stability (EN 15751)", "h", 1),
)


def evaluate_profile_specs(specs: list[dict], profile: dict, sliders: dict | None = None, *,
                           model_config: dict | None = None) -> dict:
    """Evaluate a COA-shaped `specs` list against an effective profile dict (Platts, ISO 8217, or Custom)."""
    sliders = sliders or {}
    norm = _extract_normalized(specs)
    for tkey in ("cloud", "cfpp", "aniline"):
        tr = norm.get(tkey)
        if tr and "c_num" not in tr:
            sc = tr.get("scale") or ("F" if tr["num"] > 95 else "C")
            c_val = tr["num"] if sc == "C" else _f_to_c(tr["num"])
            f_val = tr["num"] if sc == "F" else _c_to_f(tr["num"])
            tr["c_num"] = round(c_val, 1)
            tr["f_num"] = round(f_val, 1)
            tr["display"] = f"{tr['f_num']:g} °F ({tr['c_num']:g} °C)"

    spec_count = sum(1 for k in norm if not k.startswith("_"))
    rules = profile.get("rules", [])
    has_v40_rule = any(r["key"] == "visc40" for r in rules)
    has_v50_rule = any(r["key"] == "visc50" for r in rules)
    if has_v50_rule or not has_v40_rule:
        _viscosity_scorecard(norm, model_config, target_temp_c=50)
    if has_v40_rule:
        _viscosity_scorecard(norm, model_config, target_temp_c=40)
    rows: list[dict] = []
    extra_alerts: list[dict] = []
    for rule in rules:
        if (rule["key"] == "sediment" and profile.get("require_tsp")
                and not any(r["key"] == "tsp" for r in rules)):
            # Callers may still pass the historical profile shape.
            rule = {**rule, "key": "tsp", "label": SEDIMENT_LABELS["tsp"], "short": "TSP"}
        rkey = rule["key"]
        if rkey in SEDIMENT_LABELS:
            rows.append(_sediment_rule_row(rule, norm))
            continue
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
                    if rkey in ("visc50", "visc40") and norm["_viscosity_issues"]:
                        extra_alerts.append({"severity": "warning", "code": "visc_temp", "short": "Visc temp",
                                             "text": "; ".join(norm["_viscosity_issues"])})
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

        rows.append(_viscosity_row({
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
        }, norm))

    if profile.get("check_ulo"):
        ca = norm.get("calcium")
        zn = norm.get("zinc")
        p = norm.get("phosphorus")
        ca_v = ca["num"] if (ca and not ca["op"]) else None
        zn_v = zn["num"] if (zn and not zn["op"]) else None
        p_v = p["num"] if (p and not p["op"]) else None
        if ca_v is not None and ca_v > 30.0 and ((zn_v is not None and zn_v > 15.0) or (p_v is not None and p_v > 15.0)):
            parts = [f"Ca {ca_v:g}"] + ([f"Zn {zn_v:g}"] if zn_v is not None else []) + ([f"P {p_v:g}"] if p_v is not None else [])
            ulo_24 = profile.get("iso_edition") == "2024"
            rows.append({
                "key": "ulo",
                "label": "Unrefined used lube oil (Ca/Zn/P)" if ulo_24 else "Used lube oil (Ca/Zn/P)",
                "short": "ULO",
                "reading": ", ".join(parts) + " mg/kg",
                "num": ca_v,
                "limit": "Absent (Ca≤30 or Zn,P≤15)" if ulo_24 else "No ULO (Ca≤30 or Zn,P≤15)",
                "status": "fail",
                "note": ("Exceeds ISO 8217:2024 Clause 6.16 Unrefined Used Lubricating Oil limits"
                         if ulo_24 else "Exceeds ISO 8217 Used Lubricating Oil fingerprint limits"),
            })

    # ISO 8217:2024 Clause 5.3 & 6.17 Organic Chlorides (EN 14077 ≤ 50 mg/kg when reported)
    if profile.get("check_organic_chlorides") and "organic_chlorides" in norm and not any(
        r["key"] == "organic_chlorides" for r in rules
    ):
        ocr = norm["organic_chlorides"]
        oc_st, _ = _check_bounds(ocr["num"], ocr["op"], hi=50.0, guard_hi=40.0)
        rows.append({
            "key": "organic_chlorides",
            "label": "Organic Chlorides (EN 14077)",
            "short": "Org Cl",
            "reading": f"{ocr['op']}{ocr['num']:g} mg/kg",
            "num": ocr["num"],
            "lo": None,
            "hi": 50.0,
            "guard_lo": None,
            "guard_hi": 40.0,
            "limit": "≤ 50 mg/kg",
            "status": oc_st,
            "note": ("Exceeds ISO 8217:2024 Clause 6.17 organic chlorides limit (≤ 50 mg/kg EN 14077)"
                     if oc_st == "fail" else ("Near ISO 8217:2024 organic chlorides limit (≤ 50 mg/kg)" if oc_st == "warn" else None)),
        })

    # ISO 8217 Clause 5.1 & 6.9 FAME de minimis (0.5% on 2024 RM/DMA/DMZ/DMB, 0.0% on DMX, 0.1% on 2010; Report on DF/RF)
    if "fame" in norm and not any(r["key"] == "fame" for r in rules):
        fr = norm["fame"]
        fame_max = profile.get("fame_max_pct")
        if fame_max is not None:
            f_guard = 0.45 if fame_max >= 0.5 else None
            f_st, _ = _check_bounds(fr["num"], fr["op"], hi=float(fame_max), guard_hi=f_guard)
            lim_f_str = "Free of FAME (0%)" if fame_max == 0.0 else f"≤ {fame_max:g} wt% (de minimis)"
            f_note = None
            if f_st == "fail":
                if profile.get("iso_edition") == "2024" and fame_max > 0.0:
                    f_note = f"Above ISO 8217:2024 de minimis ({lim_f_str}) — classify under DF (Table 1) or RF (Table 3) bio-marine fuel"
                else:
                    f_note = f"Above FAME limit ({lim_f_str})"
            elif f_st == "warn":
                f_note = f"Near FAME de minimis limit ({lim_f_str})"
            rows.append({
                "key": "fame",
                "label": "FAME Content",
                "short": "FAME",
                "reading": f"{fr['op']}{fr['num']:g} wt%",
                "num": fr["num"],
                "lo": None,
                "hi": float(fame_max),
                "guard_lo": None,
                "guard_hi": f_guard,
                "limit": lim_f_str,
                "status": f_st,
                "note": f_note,
            })
        elif profile.get("allow_fame"):
            rows.append({
                "key": "fame",
                "label": "FAME Content",
                "short": "FAME",
                "reading": f"{fr['op']}{fr['num']:g} wt%",
                "num": fr["num"],
                "lo": None,
                "hi": 100.0,
                "guard_lo": None,
                "guard_hi": None,
                "limit": "Report (up to 100%)",
                "status": "ok",
                "note": "Reported bio-content per ISO 8217:2024 DF/RF grade",
            })

    breaches = [r for r in rows if r["status"] == "fail"]
    warns = [r for r in rows if r["status"] == "warn"]
    slider_rows = [r for r in rows if r["status"] == "slider"]
    unverified = [r for r in rows if r["status"] == "unverified"]
    extra_alerts.extend(_unverified_sediment_alert(r) for r in unverified if r["key"] in SEDIMENT_LABELS)
    extra_alerts.extend({"severity": "warning", "code": "visc_temp", "short": "Visc temp", "text": r["note"]}
                        for r in unverified if r["key"] in ("visc50", "visc40"))
    overall = "fail" if breaches else ("warn" if warns or unverified or extra_alerts else ("ok" if rows else "pending"))

    return {
        "status": overall,
        "spec_count": spec_count,
        "rows": rows,
        "by_key": {r["key"]: r for r in rows},
        "breaches": breaches,
        "warnings": warns,
        "unverified": unverified,
        "slider_rows": slider_rows,
        "alerts": extra_alerts,
    }


def _clean_econ_sliders(raw: Any) -> dict:
    """Normalize optional commercial pricing sliders (API $/bbl per °API, Flash discount below °F)."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for k in ("api_basis", "api_slider_per_deg", "flash_basis_f", "flash_discount_per_f"):
        v = raw.get(k)
        if v not in (None, ""):
            try:
                f = float(v)
                if math.isfinite(f):
                    out[k] = f
            except (TypeError, ValueError):
                pass
    mode = str(raw.get("api_slider_mode") or "two_sided").strip().lower()
    if mode in ("two_sided", "penalty_only"):
        out["api_slider_mode"] = mode
    return out


SOLVENCY_ROLES = {
    "": "Auto / Unspecified",
    "stabilizer": "Stabilizer (aromatic)",
    "asphaltenic": "Asphaltenic (cracked)",
    "neutral": "Neutral (straight-run)",
    "paraffinic": "Paraffinic (waxy)",
}


def clean_solvency_role(val: Any) -> str:
    s = str(val or "").strip().lower()
    aliases = {
        "aromatic": "stabilizer",
        "solvent": "stabilizer",
        "peptizer": "stabilizer",
        "cracked": "asphaltenic",
        "asphaltene": "asphaltenic",
        "waxy": "paraffinic",
        "paraffin": "paraffinic",
        "straight_run": "neutral",
        "straight-run": "neutral",
    }
    s = aliases.get(s, s)
    return s if s in SOLVENCY_ROLES else ""


COMPOSITION_ARCHETYPES = {
    "aromatic_stabilizer": ("Aromatic / Stabilizer", "stabilizer"),
    "asphaltenic": ("Asphaltenic / Cracked", "asphaltenic"),
    "paraffinic": ("Paraffinic / Waxy", "paraffinic"),
    "naphthenic": ("Naphthenic / Balanced", "neutral"),
    "combo_paraffinic_aromatic": ("Combo (Paraffinic + Aromatic)", "neutral"),
    "combo_asphaltenic_paraffinic": ("Combo (Asphaltenic + Paraffinic)", "asphaltenic"),
    "mixed": ("Mixed / Intermediate", "neutral"),
    "insufficient": ("Insufficient COA Data", ""),
}


def estimate_stream_composition(comp: dict, props: dict, censored_mode: str = "at_limit") -> dict:
    """Estimate stream chemical character (asphaltenic, paraffinic, naphthenic, aromatic stabilizer, combo)
    from either extended lab chemistry (SARA, D7157 SBN/IN, P-value, Aniline, C5/C7, BMCI, Watson K)
    or a standard ISO 8217 RMG COA slate (CCAI, Pour, MCR, V+Ni, Al+Si, TSE/TSP gap).

    Always labeled as an estimate when derived from bulk RMG properties; never presented as measured SARA.
    """
    norm = props["norm"]
    has_density = any(norm.get(k) is not None for k in ("_dens_kgm3", "_sg_val", "_api_val"))
    dens15 = float(props["dens15"]) if has_density else None
    api = float(props["api"]) if has_density else None
    visc50 = float(props["visc50"]) if props.get("visc50") is not None else None
    stream_ccai = round(calc_ccai(dens15, visc50), 1) if (dens15 is not None and visc50 is not None and visc50 > 0.2) else None

    pour_f = props.get("pour_f")
    an_f = props.get("aniline_f")
    mcr = _reading_num(norm, "carbon", censored_mode)
    v_ppm = _reading_num(norm, "vanadium", censored_mode)
    ni_ppm = _reading_num(norm, "nickel", censored_mode)
    v_ni = ((v_ppm or 0.0) + (ni_ppm or 0.0)) if (v_ppm is not None or ni_ppm is not None) else None
    alsi = _reading_num(norm, "alsi", censored_mode)
    tse = _reading_num(norm, "tse", censored_mode)
    tsp = _reading_num(norm, "tsp", censored_mode)
    tsa = _reading_num(norm, "tsa", censored_mode)

    # Extended lab properties
    sbn = _reading_num(norm, "sbn", censored_mode)
    in_num = _reading_num(norm, "in_num", censored_mode)
    p_val = _reading_num(norm, "p_value", censored_mode)
    sat = _reading_num(norm, "saturates", censored_mode)
    npar = _reading_num(norm, "n_paraffins", censored_mode)
    arom = _reading_num(norm, "aromatics", censored_mode)
    resins = _reading_num(norm, "resins", censored_mode)
    asph_c7 = _reading_num(norm, "asphaltenes_c7", censored_mode)
    asph_c5 = _reading_num(norm, "asphaltenes_c5", censored_mode)
    asph_unspec = _reading_num(norm, "asphaltenes", censored_mode)
    asph_best = asph_c7 if asph_c7 is not None else (asph_unspec if asph_unspec is not None else asph_c5)
    bmci = _reading_num(norm, "bmci", censored_mode)
    watson_k = _reading_num(norm, "watson_k", censored_mode)
    vgc_lab = _reading_num(norm, "vgc", censored_mode)
    fame_val = _reading_num(norm, "fame", censored_mode)
    stream_vgc = (
        round(vgc_lab, 3) if vgc_lab is not None else (
            calc_vgc(
                dens15,
                visc100_cst=props.get("visc100"),
                visc50_cst=visc50,
                visc40_cst=props.get("visc40"),
                fame_wt_pct=fame_val,
            ) if has_density else None
        )
    )

    scores = {"paraffinic": 0.0, "naphthenic": 0.0, "asphaltenic": 0.0, "aromatic_stabilizer": 0.0}
    lab_clues: list[str] = []
    rmg_clues: list[str] = []
    warnings: list[str] = []

    # --- Tier 1: Detailed Lab Analysis ---
    if sbn is not None:
        if sbn >= 90.0 and (in_num is None or in_num <= 35.0):
            scores["aromatic_stabilizer"] += 3.5
            lab_clues.append(f"SBN {sbn:g} (high aromatic solvency)")
        elif sbn <= 45.0:
            scores["paraffinic"] += 3.0
            lab_clues.append(f"SBN {sbn:g} (low paraffinic solvency)")
        else:
            scores["naphthenic"] += 1.0
            lab_clues.append(f"SBN {sbn:g} (moderate solvency)")

    if in_num is not None:
        if in_num >= 45.0:
            scores["asphaltenic"] += 3.5
            lab_clues.append(f"IN {in_num:g} (high asphaltene insolubility)")
        elif in_num >= 30.0:
            scores["asphaltenic"] += 2.0
            lab_clues.append(f"IN {in_num:g} (moderate asphaltene demand)")

    if an_f is not None:
        if an_f <= 125.0:
            scores["aromatic_stabilizer"] += 3.0
            lab_clues.append(f"Aniline {an_f:g}°F (aromatic)")
        elif 135.0 <= an_f <= 165.0:
            scores["naphthenic"] += 2.5
            lab_clues.append(f"Aniline {an_f:g}°F (naphthenic/intermediate)")
        elif an_f >= 175.0:
            scores["paraffinic"] += 3.0
            lab_clues.append(f"Aniline {an_f:g}°F (strongly paraffinic)")

    if asph_best is not None:
        asph_tag = "C7 asphaltenes" if asph_c7 is not None else ("Asphaltenes" if asph_unspec is not None else "C5 asphaltenes")
        if asph_best >= 5.0:
            scores["asphaltenic"] += 3.5
            lab_clues.append(f"{asph_tag} {asph_best:g} wt% (high)")
        elif asph_best >= 3.0:
            scores["asphaltenic"] += 1.8
            lab_clues.append(f"{asph_tag} {asph_best:g} wt%")

    if asph_c5 is not None and asph_c7 is not None and asph_c7 >= 4.0:
        c5_c7_gap = round(asph_c5 - asph_c7, 2)
        if c5_c7_gap <= 1.5:
            warnings.append(f"Narrow C5−C7 asphaltene gap ({c5_c7_gap:g} wt%) suggests thin resin cushion on cracked asphaltenes")

    if arom is not None:
        if arom >= 50.0:
            scores["aromatic_stabilizer"] += 3.0
            lab_clues.append(f"Aromatics {arom:g} wt%")
        elif arom >= 35.0:
            scores["aromatic_stabilizer"] += 1.2
            lab_clues.append(f"Aromatics {arom:g} wt%")

    if npar is not None and npar >= 18.0:
        scores["paraffinic"] += 3.0
        lab_clues.append(f"n-Paraffins {npar:g} wt% (high wax)")

    if sat is not None and sat >= 55.0:
        if (npar is not None and npar >= 15.0) or (pour_f is not None and pour_f >= 50.0):
            scores["paraffinic"] += 2.6
            lab_clues.append(f"Saturates {sat:g} wt% + high wax/pour → paraffinic")
        elif pour_f is not None and pour_f <= 35.0:
            scores["naphthenic"] += 2.8
            lab_clues.append(f"Saturates {sat:g} wt% + low pour → naphthenic")
        else:
            scores["paraffinic"] += 1.3
            scores["naphthenic"] += 1.3
            lab_clues.append(f"Saturates {sat:g} wt% (paraffins + naphthenes)")

    if resins is not None and asph_best is not None and asph_best > 0:
        ra = resins / asph_best
        if ra < 1.5:
            warnings.append(f"Low Resin/Asphaltene ratio ({ra:.2f} < 1.5) — weak internal peptization")

    if bmci is not None:
        if bmci >= 60.0:
            scores["aromatic_stabilizer"] += 2.8
            lab_clues.append(f"BMCI {bmci:g} (aromatic)")
        elif 30.0 <= bmci <= 50.0:
            scores["naphthenic"] += 2.2
            lab_clues.append(f"BMCI {bmci:g} (naphthenic)")
        elif bmci < 30.0:
            scores["paraffinic"] += 2.5
            lab_clues.append(f"BMCI {bmci:g} (paraffinic)")

    if watson_k is not None:
        if watson_k >= 12.0:
            scores["paraffinic"] += 2.5
            lab_clues.append(f"Watson K {watson_k:g} (paraffinic)")
        elif 11.4 <= watson_k <= 11.9:
            scores["naphthenic"] += 2.0
            lab_clues.append(f"Watson K {watson_k:g} (naphthenic)")
        elif watson_k < 11.2:
            scores["aromatic_stabilizer"] += 2.5
            lab_clues.append(f"Watson K {watson_k:g} (aromatic)")

    if vgc_lab is not None:
        if vgc_lab <= 0.82:
            scores["paraffinic"] += 2.5
            lab_clues.append(f"VGC {vgc_lab:.3g} (paraffinic, ISO 8217 Annex K)")
        elif 0.83 <= vgc_lab <= 0.87:
            scores["naphthenic"] += 2.0
            lab_clues.append(f"VGC {vgc_lab:.3g} (naphthenic, ISO 8217 Annex K)")
        elif vgc_lab >= 0.90:
            scores["aromatic_stabilizer"] += 2.5
            lab_clues.append(f"VGC {vgc_lab:.3g} (aromatic/cracked, ISO 8217 Annex K)")

    if p_val is not None and p_val <= 1.25:
        scores["asphaltenic"] += 2.0
        lab_clues.append(f"P-value {p_val:g} (tight peptization)")
        if p_val <= 1.1:
            warnings.append(f"P-value {p_val:g} ≤ 1.10 indicates at-limit asphaltene stability")

    # --- Tier 2: Standard ISO 8217 RMG COA Multi-Clue Fingerprint ---
    if has_density and visc50 is not None and visc50 < 10.0:
        if dens15 >= 920.0:
            scores["aromatic_stabilizer"] += 2.6
            rmg_clues.append(f"Light visc ({visc50:g} cSt) + high density ({dens15:g} kg/m³) → aromatic cutter/LCO")
        elif dens15 <= 870.0:
            scores["paraffinic"] += 2.2
            rmg_clues.append(f"Low-density cutter ({dens15:g} kg/m³, {api:g} °API) → paraffinic diluent")
        else:
            scores["naphthenic"] += 1.4
            rmg_clues.append(f"Mid-density cutter ({dens15:g} kg/m³)")
    elif stream_ccai is not None:
        if stream_ccai < 830.0:
            scores["paraffinic"] += 2.5
            rmg_clues.append(f"CCAI {stream_ccai:.0f} (<830 paraffinic)")
        elif stream_ccai < 855.0:
            scores["naphthenic"] += 1.8
            rmg_clues.append(f"CCAI {stream_ccai:.0f} (830–855 naphthenic/balanced)")
        elif stream_ccai < 878.0:
            scores["asphaltenic"] += 1.5
            scores["aromatic_stabilizer"] += 0.8
            rmg_clues.append(f"CCAI {stream_ccai:.0f} (855–878 aromatic/cracked)")
        else:
            scores["aromatic_stabilizer"] += 2.2
            scores["asphaltenic"] += 1.0
            rmg_clues.append(f"CCAI {stream_ccai:.0f} (≥878 strongly aromatic/cracked)")

    if pour_f is not None:
        if pour_f >= 60.0:
            scores["paraffinic"] += 2.4
            rmg_clues.append(f"High pour {pour_f:g}°F (waxy / paraffinic)")
        elif pour_f >= 45.0:
            scores["paraffinic"] += 0.9
            rmg_clues.append(f"Moderate pour {pour_f:g}°F")
        elif pour_f <= 32.0 and (visc50 is None or visc50 >= 40.0):
            scores["naphthenic"] += 1.8
            rmg_clues.append(f"Low pour {pour_f:g}°F (low wax / naphthenic-aromatic)")

    est_c7_range = None
    if mcr is not None:
        if asph_best is None and mcr >= 2.0:
            est_c7_range = [round(mcr * 0.35, 1), round(mcr * 0.55, 1)]
        if mcr >= 12.0:
            scores["asphaltenic"] += 2.8
            rmg_clues.append(f"High MCR {mcr:g} wt% (asphaltenic resid)")
        elif mcr >= 8.0:
            scores["asphaltenic"] += 1.4
            rmg_clues.append(f"Elevated MCR {mcr:g} wt%")
        elif mcr <= 5.5 and (stream_ccai is None or stream_ccai < 840.0):
            scores["paraffinic"] += 1.0
            rmg_clues.append(f"Low MCR {mcr:g} wt%")

    if v_ni is not None:
        if v_ni >= 120.0:
            scores["asphaltenic"] += 1.8
            rmg_clues.append(f"High V+Ni {v_ni:g} ppm (heavy resid/asphaltenes)")
        elif v_ni <= 35.0 and (mcr is not None and mcr <= 6.0):
            scores["paraffinic"] += 0.6

    if alsi is not None and alsi >= 30.0:
        if has_density and dens15 >= 990.0 and (mcr is None or mcr <= 12.0):
            scores["aromatic_stabilizer"] += 2.8
            rmg_clues.append(f"Al+Si {alsi:g} ppm + density {dens15:g} kg/m³ (FCC slurry/CSO fingerprint)")
        else:
            scores["aromatic_stabilizer"] += 1.6
            rmg_clues.append(f"Al+Si {alsi:g} ppm (FCC slurry component present)")

    if tse is not None and (tsp is not None or tsa is not None):
        aged = max(x for x in (tsp, tsa) if x is not None)
        if tse <= 0.03 and aged >= 0.08 and (aged - tse) >= 0.05:
            scores["asphaltenic"] += 1.4
            warnings.append(f"Aged vs existent sediment jump (TSE {tse:g}% → aged {aged:g}%) signals fragile peptization")

    # --- Combo / Pre-blended Contradiction Detection ---
    has_strong_para = (pour_f is not None and pour_f >= 60.0) or scores["paraffinic"] >= 2.5
    has_strong_asph = (mcr is not None and mcr >= 10.0) or (asph_best is not None and asph_best >= 4.5) or (in_num is not None and in_num >= 40.0) or scores["asphaltenic"] >= 3.0
    has_strong_fcc_arom = (alsi is not None and alsi >= 30.0) or (stream_ccai is not None and stream_ccai >= 868.0) or scores["aromatic_stabilizer"] >= 2.8
    low_visc_high_mcr = (mcr is not None and mcr >= 10.0 and visc50 is not None and visc50 < 80.0 and has_density and dens15 < 970.0)

    total_score = sum(scores.values())
    archetype = "insufficient"
    if has_strong_asph and (has_strong_para or low_visc_high_mcr):
        archetype = "combo_asphaltenic_paraffinic"
        warnings.append("Pre-blended combo hazard: heavy asphaltenic resid mixed with waxy/paraffinic cutter — high TSP spike risk on further paraffinic dilution")
    elif has_strong_para and has_strong_fcc_arom and not has_strong_asph:
        archetype = "combo_paraffinic_aromatic"
        warnings.append("Pre-blended combo fingerprint: waxy/paraffinic base already propped up with aromatic/FCC slurry — adding more paraffinics can tip stability")
    elif total_score >= 1.2:
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        top_k, top_v = ranked[0]
        sec_k, sec_v = ranked[1]
        if top_v < 1.2:
            archetype = "insufficient"
        elif sec_v >= top_v * 0.85 and top_v < 3.0:
            archetype = "mixed"
        else:
            archetype = top_k

    # Fallback when COA lacks RMG/lab clues: check explicit feedstock_family/name hints at low confidence
    basis = "lab" if (lab_clues and not rmg_clues) else ("mixed" if (lab_clues and rmg_clues) else ("rmg_coa" if rmg_clues else "insufficient"))
    if archetype == "insufficient":
        fam = str(comp.get("feedstock_family") or "").upper()
        txt = f"{comp.get('label') or ''} {comp.get('grade') or ''}".upper()
        if any(tok in txt for tok in ("LCO", "HCO", "CLARIFIED", "DECANT", "CSO", "AROMATIC")) or fam == "SLURRY":
            archetype, basis = "aromatic_stabilizer", "name_hint"
            rmg_clues.append("Inferred from stream name/family (no chemistry on COA)")
        elif any(tok in txt for tok in ("PITCH", "VTB", "VISBROKEN", "CRACKED")) or fam == "PITCH":
            archetype, basis = "asphaltenic", "name_hint"
            rmg_clues.append("Inferred from stream name/family (no chemistry on COA)")
        elif fam in ("ATB", "LSSR") or any(tok in txt for tok in ("WAXY", "PARAFFIN", "ULSD", "MGO", "DIESEL", "VGO")):
            archetype, basis = "paraffinic", "name_hint"
            rmg_clues.append("Inferred from stream name/family (no chemistry on COA)")

    label, suggested_role = COMPOSITION_ARCHETYPES[archetype]
    top_score = max(scores.values()) if scores else 0.0
    if basis == "lab" or (len(lab_clues) >= 2) or (len(lab_clues) >= 1 and top_score >= 3.5):
        confidence = "high"
    elif basis in ("rmg_coa", "mixed") and (len(rmg_clues) + len(lab_clues)) >= 2 and top_score >= 2.8:
        confidence = "medium"
    else:
        confidence = "low"

    return {
        "archetype": archetype,
        "label": label,
        "suggested_role": suggested_role,
        "confidence": confidence,
        "basis": basis,
        "ccai": stream_ccai,
        "vgc": stream_vgc,
        "est_c7_asphaltenes_range": est_c7_range,
        "clues": (lab_clues + rmg_clues)[:5],
        "warnings": warnings,
    }


def _resolve_solvency_role(comp: dict, props: dict, censored_mode: str, comp_est: dict | None = None) -> tuple[str, str]:
    """Return `(effective_role, source)` where source is 'stated', 'inferred', or 'unspecified'."""
    stated = clean_solvency_role(comp.get("solvency_role"))
    if stated:
        return stated, "stated"
    est = comp_est or estimate_stream_composition(comp, props, censored_mode)
    suggested = est.get("suggested_role") or ""
    if suggested:
        return suggested, "inferred"
    return "", "unspecified"


def _compute_compatibility(active: list[dict], gross_vol: float, total_mass: float, censored_mode: str) -> dict:
    """Compute ASTM D7157 SBN/IN, Shell P-value / D7157 S-value, SARA CII, Spot Test, Aniline, and Desk Solvency Risk.

    All outputs are compatibility/stability screening indicators only — never a numerical TSP forecast
    or verification of a contractual TSP/TSA/TSE limit.
    """
    disclaimer = (
        "Compatibility screen only — does not predict exact TSP wt% or verify contractual TSP/TSA/TSE limits. "
        "Confirm borderline or high-risk blends with a lab hand-blend (ASTM D4740 spot test / ISO 10307-2 TSP)."
    )
    if not active or gross_vol <= 0:
        return {
            "level": "unknown",
            "label": "No active streams",
            "summary": "Add active streams to screen blend compatibility and solvency balance.",
            "drivers": [],
            "recommendation": "",
            "disclaimer": disclaimer,
            "sbn_in": None,
            "p_value": None,
            "s_value": None,
            "sara": None,
            "spot_test": None,
            "aniline": None,
            "roles": {
                "stabilizer_vol_pct": 0.0,
                "asphaltenic_vol_pct": 0.0,
                "neutral_vol_pct": 0.0,
                "paraffinic_vol_pct": 0.0,
                "unspecified_vol_pct": 0.0,
                "streams": [],
            },
        }

    # --- 1. ASTM D7157 SBN / IN ---
    sbn_pts = [(c["label"], c["volume_bbl"], c["sbn"]) for c in active if c.get("sbn") is not None]
    in_pts = [(c["label"], c["volume_bbl"], c["in_num"]) for c in active if c.get("in_num") is not None]
    sbn_in = None
    if sbn_pts or in_pts:
        sbn_vol = sum(v for _, v, _ in sbn_pts)
        in_vol = sum(v for _, v, _ in in_pts)
        sbn_cov = round(100.0 * sbn_vol / gross_vol, 1)
        in_cov = round(100.0 * in_vol / gross_vol, 1)
        sbn_mix = round(sum(v * val for _, v, val in sbn_pts) / sbn_vol, 1) if sbn_vol > 0 else None
        max_in_row = max(in_pts, key=lambda x: x[2]) if in_pts else None
        max_in = round(max_in_row[2], 1) if max_in_row else None
        max_in_stream = max_in_row[0] if max_in_row else None
        ratio = round(sbn_mix / max_in, 2) if (sbn_mix is not None and max_in is not None and max_in > 0) else None
        margin = round(sbn_mix - max_in, 1) if (sbn_mix is not None and max_in is not None) else None
        if ratio is not None:
            if ratio < 1.0:
                d_status = "incompatible"
            elif ratio < 1.3:
                d_status = "borderline"
            elif sbn_cov >= 99.9 and in_cov >= 99.9:
                d_status = "compatible"
            elif sbn_cov >= 99.9:
                d_status = "compatible_partial_in"
            else:
                d_status = "partial"
        elif sbn_mix is not None and max_in == 0.0:
            d_status = "compatible" if sbn_cov >= 99.9 else "partial"
        else:
            d_status = "partial"
        sbn_in = {
            "sbn_mix": sbn_mix,
            "sbn_coverage_vol_pct": sbn_cov,
            "max_in": max_in,
            "max_in_stream": max_in_stream,
            "in_coverage_vol_pct": in_cov,
            "ratio": ratio,
            "margin": margin,
            "complete": sbn_cov >= 99.9 and in_cov >= 99.9,
            "status": d_status,
        }

    # --- 2. P-value & S-value (never linearly averaged as a guaranteed blend value) ---
    p_pts = [
        {"label": c["label"], "value": c["p_value"], "vol_pct": c["vol_pct"], "vol": c["volume_bbl"]}
        for c in active if c.get("p_value") is not None
    ]
    p_summary = None
    if p_pts:
        worst_p = min(p_pts, key=lambda x: x["value"])
        p_cov = round(100.0 * sum(x["vol"] for x in p_pts) / gross_vol, 1)
        p_summary = {
            "min_value": worst_p["value"],
            "min_stream": worst_p["label"],
            "coverage_vol_pct": p_cov,
            "status": "unstable" if worst_p["value"] <= 1.1 else ("borderline" if worst_p["value"] <= 1.25 else "ok"),
            "streams": [{"label": x["label"], "value": x["value"], "vol_pct": x["vol_pct"]} for x in p_pts],
        }

    s_pts = [
        {"label": c["label"], "value": c["s_value"], "vol_pct": c["vol_pct"], "vol": c["volume_bbl"]}
        for c in active if c.get("s_value") is not None
    ]
    s_summary = None
    if s_pts:
        worst_s = min(s_pts, key=lambda x: x["value"])
        s_cov = round(100.0 * sum(x["vol"] for x in s_pts) / gross_vol, 1)
        s_summary = {
            "min_value": worst_s["value"],
            "min_stream": worst_s["label"],
            "coverage_vol_pct": s_cov,
            "status": "unstable" if worst_s["value"] < 1.0 else ("borderline" if worst_s["value"] < 1.3 else "ok"),
            "streams": [{"label": x["label"], "value": x["value"], "vol_pct": x["vol_pct"]} for x in s_pts],
        }

    # --- 3. SARA & Colloidal Instability Index (CII) ---
    # Strict rules: never substitute n_paraffins for total saturates; never mix C5 & C7 asphaltenes.
    def _mass_avg_key(spec_key: str) -> tuple[float | None, float]:
        pts = [
            (c["volume_bbl"] * c["sg"], _reading_num(c["_props"]["norm"], spec_key, censored_mode))
            for c in active
        ]
        pts = [(m, v) for m, v in pts if v is not None]
        if not pts or total_mass <= 0:
            return None, 0.0
        m_sum = sum(m for m, _ in pts)
        return round(sum(m * v for m, v in pts) / m_sum, 2), round(100.0 * m_sum / total_mass, 1)

    sat_val, sat_cov = _mass_avg_key("saturates")
    arom_val, arom_cov = _mass_avg_key("aromatics")
    res_val, res_cov = _mass_avg_key("resins")
    asph_candidates = []
    for akey, albl in (("asphaltenes_c7", "C7"), ("asphaltenes", "Unspecified"), ("asphaltenes_c5", "C5")):
        av, ac = _mass_avg_key(akey)
        if av is not None:
            asph_candidates.append((akey, albl, av, ac))
    # Prefer C7 when tied or highest coverage; never combine across different asphaltene methods.
    asph_basis = None
    asph_val, asph_cov = None, 0.0
    asph_mixed = False
    if asph_candidates:
        asph_candidates.sort(key=lambda x: (x[3], 1 if x[0] == "asphaltenes_c7" else (0.5 if x[0] == "asphaltenes" else 0)), reverse=True)
        asph_key, asph_basis, asph_val, asph_cov = asph_candidates[0]
        if len(asph_candidates) > 1 and asph_cov < 99.9:
            asph_mixed = True

    sara = None
    if any(v is not None for v in (sat_val, arom_val, res_val, asph_val)):
        cii = None
        ra_ratio = None
        cii_cov = 0.0
        cii_status = "incomplete"
        if all(v is not None for v in (sat_val, arom_val, res_val, asph_val)):
            cii_cov = round(min(sat_cov, arom_cov, res_cov, asph_cov), 1)
            denom = arom_val + res_val
            if denom > 0:
                cii = round((sat_val + asph_val) / denom, 2)
                if cii > 0.9:
                    cii_status = "unstable"
                elif cii >= 0.7:
                    cii_status = "borderline"
                else:
                    cii_status = "stable" if cii_cov >= 99.9 else "partial"
            if asph_val > 0:
                ra_ratio = round(res_val / asph_val, 2)
        sara = {
            "saturates_wt": sat_val,
            "saturates_cov_pct": sat_cov,
            "aromatics_wt": arom_val,
            "aromatics_cov_pct": arom_cov,
            "resins_wt": res_val,
            "resins_cov_pct": res_cov,
            "asphaltenes_wt": asph_val,
            "asphaltenes_cov_pct": asph_cov,
            "asphaltene_basis": asph_basis,
            "asphaltene_method_mixed": asph_mixed,
            "cii": cii,
            "resin_asphaltene_ratio": ra_ratio,
            "coverage_mass_pct": cii_cov,
            "complete": cii is not None and cii_cov >= 99.9,
            "status": cii_status,
        }

    # --- 4. Input Spot Test (ASTM D4740) & Aniline Point ---
    spot_pts = [
        {"label": c["label"], "value": c["spot_test"], "vol_pct": c["vol_pct"], "vol": c["volume_bbl"]}
        for c in active if c.get("spot_test") is not None
    ]
    spot_summary = None
    if spot_pts:
        worst_spot = max(spot_pts, key=lambda x: x["value"])
        spot_cov = round(100.0 * sum(x["vol"] for x in spot_pts) / gross_vol, 1)
        spot_summary = {
            "max_rating": worst_spot["value"],
            "worst_stream": worst_spot["label"],
            "coverage_vol_pct": spot_cov,
            "status": "fail" if worst_spot["value"] >= 3.0 else ("watch" if worst_spot["value"] >= 2.0 else "pass"),
            "streams": [{"label": x["label"], "value": x["value"], "vol_pct": x["vol_pct"]} for x in spot_pts],
        }

    an_pts = [(c["label"], c["volume_bbl"], c["aniline_f"]) for c in active if c.get("aniline_f") is not None]
    aniline_summary = None
    if an_pts:
        an_vol = sum(v for _, v, _ in an_pts)
        an_avg = round(sum(v * val for _, v, val in an_pts) / an_vol, 1)
        an_vals = [val for _, _, val in an_pts]
        aniline_summary = {
            "blend_f": an_avg,
            "min_f": round(min(an_vals), 1),
            "max_f": round(max(an_vals), 1),
            "spread_f": round(max(an_vals) - min(an_vals), 1) if len(an_vals) >= 2 else 0.0,
            "coverage_vol_pct": round(100.0 * an_vol / gross_vol, 1),
        }

    # --- 5. Desk Solvency Roles ---
    role_vol = {"stabilizer": 0.0, "asphaltenic": 0.0, "neutral": 0.0, "paraffinic": 0.0, "": 0.0}
    role_streams = []
    for c in active:
        eff_r = c.get("solvency_role_effective") or ""
        role_vol[eff_r] = role_vol.get(eff_r, 0.0) + c["volume_bbl"]
        role_streams.append({
            "label": c["label"],
            "role": eff_r,
            "source": c.get("solvency_role_source") or "unspecified",
            "vol_pct": c["vol_pct"],
            "composition": c.get("composition_estimate"),
        })
    stab_pct = round(100.0 * role_vol["stabilizer"] / gross_vol, 1)
    asph_pct = round(100.0 * role_vol["asphaltenic"] / gross_vol, 1)
    neut_pct = round(100.0 * role_vol["neutral"] / gross_vol, 1)
    para_pct = round(100.0 * role_vol["paraffinic"] / gross_vol, 1)
    unsp_pct = round(100.0 * role_vol[""] / gross_vol, 1)

    # --- 6. Combined Risk Classification & Drivers ---
    high_drivers: list[str] = []
    watch_drivers: list[str] = []
    good_drivers: list[str] = []

    if sbn_in:
        if sbn_in["ratio"] is not None:
            if sbn_in["ratio"] < 1.0:
                high_drivers.append(
                    f"ASTM D7157 incompatible: SBN mix {sbn_in['sbn_mix']:g} < max IN {sbn_in['max_in']:g} "
                    f"({sbn_in['max_in_stream']}, ratio {sbn_in['ratio']:.2f} < 1.0)"
                )
            elif sbn_in["ratio"] < 1.3:
                watch_drivers.append(
                    f"Tight D7157 margin: SBN/IN ratio {sbn_in['ratio']:.2f} "
                    f"(SBN mix {sbn_in['sbn_mix']:g} vs max IN {sbn_in['max_in']:g}; target ≥1.30)"
                )
            else:
                good_drivers.append(
                    f"D7157 SBN/IN ratio {sbn_in['ratio']:.2f} "
                    f"(SBN mix {sbn_in['sbn_mix']:g} vs max IN {sbn_in['max_in']:g})"
                )
        if not sbn_in["complete"]:
            watch_drivers.append(
                f"Partial D7157 coverage (SBN {sbn_in['sbn_coverage_vol_pct']:g}%, IN {sbn_in['in_coverage_vol_pct']:g}% vol)"
            )

    if sara and sara["cii"] is not None:
        if sara["cii"] > 0.9:
            high_drivers.append(
                f"SARA CII {sara['cii']:.2f} (> 0.90 unstable zone; {sara['coverage_mass_pct']:g}% mass coverage)"
            )
        elif sara["cii"] >= 0.7:
            watch_drivers.append(
                f"SARA CII {sara['cii']:.2f} (0.70–0.90 borderline zone; {sara['coverage_mass_pct']:g}% mass coverage)"
            )
        else:
            good_drivers.append(f"SARA CII {sara['cii']:.2f} (< 0.70 stable zone)")
        if not sara["complete"]:
            watch_drivers.append(f"Partial SARA coverage ({sara['coverage_mass_pct']:g}% mass)")
    elif sara and sara["asphaltene_method_mixed"]:
        watch_drivers.append("Mixed C5/C7 asphaltene methods across streams — not combined in CII")

    if p_summary:
        if p_summary["min_value"] <= 1.1:
            high_drivers.append(f"Low component P-value {p_summary['min_value']:g} on {p_summary['min_stream']} (≤ 1.10 peptization limit)")
        elif p_summary["min_value"] <= 1.25:
            watch_drivers.append(f"Tight component P-value {p_summary['min_value']:g} on {p_summary['min_stream']} (≤ 1.25)")
        else:
            good_drivers.append(f"Min component P-value {p_summary['min_value']:g}")

    if s_summary:
        if s_summary["min_value"] < 1.0:
            high_drivers.append(f"Component S-value {s_summary['min_value']:g} < 1.0 on {s_summary['min_stream']}")
        elif s_summary["min_value"] < 1.3:
            watch_drivers.append(f"Tight component S-value {s_summary['min_value']:g} on {s_summary['min_stream']}")

    if spot_summary:
        if spot_summary["max_rating"] >= 3.0:
            high_drivers.append(f"Component Spot Test #{spot_summary['max_rating']:g} on {spot_summary['worst_stream']} (ASTM D4740 ≥3 unstable)")
        elif spot_summary["max_rating"] >= 2.0:
            watch_drivers.append(f"Component Spot Test #{spot_summary['max_rating']:g} on {spot_summary['worst_stream']}")

    if len(active) >= 2 and asph_pct >= 10.0 and para_pct >= 15.0:
        if stab_pct < 10.0:
            high_drivers.append(
                f"Asphaltenic ({asph_pct:g}%) + Paraffinic ({para_pct:g}%) clash with low aromatic stabilizer ({stab_pct:g}%)"
            )
        else:
            watch_drivers.append(
                f"Asphaltenic ({asph_pct:g}%) + Paraffinic ({para_pct:g}%) present alongside {stab_pct:g}% aromatic stabilizer"
            )
    elif len(active) >= 2 and asph_pct > 0.0 and para_pct >= 10.0:
        watch_drivers.append(
            f"Paraffinic ({para_pct:g}%) mixed with asphaltenic ({asph_pct:g}%) stock — watch aromatic solvency"
        )

    if aniline_summary and aniline_summary["spread_f"] >= 50.0:
        watch_drivers.append(
            f"Wide aniline point spread ({aniline_summary['min_f']:g}–{aniline_summary['max_f']:g}°F, Δ{aniline_summary['spread_f']:g}°F)"
        )

    for c in active:
        est = c.get("composition_estimate") or {}
        for w in (est.get("warnings") or []):
            watch_drivers.append(f"{c['label']}: {w}")

    has_measured = bool(sbn_in or (sara and sara["cii"] is not None) or p_summary or s_summary or spot_summary)
    if high_drivers:
        level = "high"
        label = "High Compatibility Risk"
        summary = high_drivers[0]
        rec = "Run an ASTM D4740 hand-blend spot test (or D7157 SBN/IN check) before tank blending; consider adding an aromatic stabilizer or cutting paraffinic share."
    elif watch_drivers:
        level = "watch"
        label = "Watch / Borderline"
        summary = watch_drivers[0]
        rec = "Screen with a quick lab hand-blend spot test before committing full tank volume, and check similar past lab blends."
    elif len(active) >= 2 and not has_measured and unsp_pct >= 50.0:
        level = "unknown"
        label = "Unscreened"
        summary = f"{unsp_pct:g}% of blend volume has no solvency tag or compatibility chemistry (SBN/IN, P-value, SARA, Aniline)."
        rec = "Tag each stream's solvency role (Stabilizer / Asphaltenic / Neutral / Paraffinic) or add SBN/IN, P-value, or SARA on the COA."
    else:
        level = "low"
        label = "Low Apparent Risk"
        summary = good_drivers[0] if good_drivers else (
            "Single-stream recipe with no adverse stability readings." if len(active) == 1
            else f"No solvency clash detected ({stab_pct:g}% stabilizer, {asph_pct:g}% asphaltenic, {para_pct:g}% paraffinic)."
        )
        rec = "No red flags in the screening inputs; still verify contractual TSP/TSA/TSE via lab COA on the final composite."

    return {
        "level": level,
        "label": label,
        "summary": summary,
        "drivers": high_drivers + watch_drivers + good_drivers,
        "recommendation": rec,
        "disclaimer": disclaimer,
        "sbn_in": sbn_in,
        "p_value": p_summary,
        "s_value": s_summary,
        "sara": sara,
        "spot_test": spot_summary,
        "aniline": aniline_summary,
        "roles": {
            "stabilizer_vol_pct": stab_pct,
            "asphaltenic_vol_pct": asph_pct,
            "neutral_vol_pct": neut_pct,
            "paraffinic_vol_pct": para_pct,
            "unspecified_vol_pct": unsp_pct,
            "streams": role_streams,
        },
    }


def _infer_feedstock_family(comp: dict, props: dict, censored_mode: str) -> str:
    """Infer commercial feedstock family (ATB, LSSR, SLURRY, PITCH, CUTTER, HSFO, LSFO) from tag/label/specs."""
    explicit = str(comp.get("feedstock_family") or "").strip().upper()
    if explicit:
        return explicit
    txt = f"{comp.get('label') or ''} {comp.get('grade') or ''}".upper()
    if "SLURRY" in txt or "CSO" in txt or "DECANT" in txt:
        return "SLURRY"
    if "PITCH" in txt or "VTB" in txt or "VACUUM TOWER" in txt:
        return "PITCH"
    if "ATB" in txt or "ATMOSPHERIC" in txt:
        return "ATB"
    if "LSSR" in txt or "STRAIGHT RUN" in txt:
        return "LSSR"
    if any(tok in txt for tok in ("CUTTER", "LCO", "MGO", "ULSD", "DIESEL", "VGO")):
        return "CUTTER"
    # Gravity and viscosity alone do not identify a process stream or its chemistry.
    sv = _reading_num(props["norm"], "sulfur", censored_mode)
    if sv is not None:
        return "HSFO" if sv > 0.55 else "LSFO"
    return "HSFO" if "HSFO" in txt else ("LSFO" if "LSFO" in txt or "VLSFO" in txt else "OTHER")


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
    forbid_h2s_scavenger: bool = False,
    delivery_temp_f: float | None = None,
    econ_sliders: dict | None = None,
) -> dict:
    """Compute complete physical, quality, compatibility, Platts scorecard, and economic results for a blend."""
    cfg = clean_model_config(model_config)
    profile = build_effective_profile(spec_profile, custom_limits)
    e_sliders = _clean_econ_sliders(econ_sliders)

    enriched = []
    for idx, comp in enumerate(components or []):
        raw_specs_list = _parse_specs_list(comp.get("specs") if comp.get("specs") is not None else comp.get("specs_snapshot"))
        synthetic = (str(comp.get("source_kind") or "").upper() in ("BLEND", "COUNTERPARTY_AVG")
                     or comp.get("source_evidence") in ("predicted", "historical_average")
                     or comp.get("source_blend_id") or comp.get("predicted"))
        raw_specs_list = component_sediment_specs(raw_specs_list, synthetic=synthetic)
        if synthetic:
            raw_specs_list = synthetic_viscosity_specs(raw_specs_list)
        props = _extract_stream_props(raw_specs_list, cfg["censored_mode"], walther_slope=cfg["walther_slope"])
        vol = resolve_component_bbl(comp, props, target_total_bbl)
        api_clamped = max(API_MIN, min(API_MAX, float(props["api"])))
        mt = vol / bbl_per_mt(api_clamped) if vol > 0 else 0.0
        cost_rate = float(comp["cost_per_bbl"]) if comp.get("cost_per_bbl") not in (None, "") else None
        lbl_str = comp.get("label") or f"Stream {idx + 1}"
        scav_flag = bool(comp.get("h2s_scavenger_treated")) or ("SCAVENGER" in lbl_str.upper())
        family = _infer_feedstock_family(comp, props, cfg["censored_mode"])
        comp_for_role = {**comp, "feedstock_family": family, "label": lbl_str}
        comp_est = estimate_stream_composition(comp_for_role, props, cfg["censored_mode"])
        eff_role, role_src = _resolve_solvency_role(comp_for_role, props, cfg["censored_mode"], comp_est=comp_est)
        stated_role = clean_solvency_role(comp.get("solvency_role"))
        enriched.append({
            "index": idx,
            "id": comp.get("id"),
            "source_kind": comp.get("source_kind") or "TANK",
            "tank_id": comp.get("tank_id"),
            "delivery_unit_id": comp.get("delivery_unit_id"),
            "source_blend_id": comp.get("source_blend_id"),
            "coa_id": comp.get("coa_id"),
            "label": lbl_str,
            "volume_bbl": round(vol, 2),
            "input_qty": comp.get("input_qty") if comp.get("input_qty") is not None else round(vol, 2),
            "input_unit": (comp.get("input_unit") or "BBL").upper(),
            "min_bbl": float(comp["min_bbl"]) if comp.get("min_bbl") not in (None, "") else None,
            "max_bbl": float(comp["max_bbl"]) if comp.get("max_bbl") not in (None, "") else None,
            "is_fixed": bool(comp.get("is_fixed")),
            "h2s_scavenger_treated": scav_flag,
            "feedstock_family": family,
            "solvency_role": stated_role,
            "solvency_role_effective": eff_role,
            "solvency_role_source": role_src,
            "composition_estimate": comp_est,
            "cost_per_bbl": cost_rate,
            "cost_total": round(vol * cost_rate, 2) if cost_rate is not None else None,
            "mass_mt": round(mt, 2),
            "bbl_per_mt": bbl_per_mt(api_clamped),
            "sg": round(props["sg"], 5),
            "api": round(props["api"], 2),
            "dens15": round(props["dens15"], 1),
            "visc50": props["visc50"],
            "visc40": props["visc40_eff"],
            "visc_note": props["visc_note"],
            "viscosity_source": props["viscosity_source"],
            "vbi50": round(_vbi_from_cst(props["visc50"]), 3) if props["visc50"] else None,
            "sulfur": _reading_num(props["norm"], "sulfur", cfg["censored_mode"]),
            "fame": _reading_num(props["norm"], "fame", cfg["censored_mode"]),
            "flash_f": props["flash_f"],
            "pour_f": props["pour_f"],
            "cfpp_f": props["cfpp_f"],
            "aniline_f": props["aniline_f"],
            "alsi": _reading_num(props["norm"], "alsi", cfg["censored_mode"]),
            "sbn": _reading_num(props["norm"], "sbn", cfg["censored_mode"]),
            "in_num": _reading_num(props["norm"], "in_num", cfg["censored_mode"]),
            "p_value": _reading_num(props["norm"], "p_value", cfg["censored_mode"]),
            "s_value": _reading_num(props["norm"], "s_value", cfg["censored_mode"]),
            "spot_test": _reading_num(props["norm"], "spot_test", cfg["censored_mode"]),
            "saturates": _reading_num(props["norm"], "saturates", cfg["censored_mode"]),
            "aromatics": _reading_num(props["norm"], "aromatics", cfg["censored_mode"]),
            "resins": _reading_num(props["norm"], "resins", cfg["censored_mode"]),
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
            "sediment_evidence": {},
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
            "compatibility": _compute_compatibility([], 0.0, 0.0, cfg["censored_mode"]),
            "coverage": {},
            "profile": {
                **{k: profile[k] for k in ("code", "name", "short_name", "symbols", "basis")},
                "envelope": _profile_envelope(profile),
            },
            "model_config": cfg,
        }

    blended_specs: list[dict] = []
    alerts: list[dict] = []
    coverage: dict[str, float] = {
        "api": 100.0,
        "sg": 100.0,
        "density": 100.0,
    }

    # 1. Volumetric SG, API, Shrinkage & Density @ 15°C
    gross_vol = total_vol
    eff_shrink_pct = float(cfg["shrinkage_pct"] or 0.0)
    if cfg["auto_shrinkage"] and len(active) >= 2:
        # API MPMS Ch 12.3 hydrocarbon gravity-difference shrinkage correlation (continuous split around mean API)
        mean_api = sum(c["volume_bbl"] * c["api"] for c in active) / gross_vol
        light_pool = [c for c in active if c["api"] > mean_api + 0.5]
        heavy_pool = [c for c in active if c["api"] <= mean_api + 0.5]
        light_vol = sum(c["volume_bbl"] for c in light_pool)
        heavy_vol = sum(c["volume_bbl"] for c in heavy_pool)
        if 0 < light_vol < gross_vol and heavy_vol > 0:
            c_pct = 100.0 * light_vol / gross_vol
            light_api = sum(c["volume_bbl"] * c["api"] for c in light_pool) / light_vol
            heavy_api = sum(c["volume_bbl"] * c["api"] for c in heavy_pool) / heavy_vol
            d_api = abs(light_api - heavy_api)
            if d_api > 1.0:
                eff_shrink_pct = round(4.86e-8 * c_pct * ((100.0 - c_pct) ** 0.819) * (d_api ** 2.28), 3)

    if abs(eff_shrink_pct) > 1e-6:
        total_vol = max(1e-3, gross_vol * (1.0 - eff_shrink_pct / 100.0))

    b_sg = total_mass / total_vol
    b_api = round(api_from_sg(b_sg) + float(cfg["api_bias"] or 0.0), 2)
    if abs(float(cfg["api_bias"] or 0.0)) > 1e-6:
        b_sg = sg_from_api(b_api)
    b_dens = round(dens15_from_sg60(b_sg), 1) if (abs(eff_shrink_pct) > 1e-6 or abs(float(cfg["api_bias"] or 0.0)) > 1e-6) else round(
        sum(c["volume_bbl"] * c["dens15"] for c in active) / gross_vol, 1
    )
    blended_specs.append({"key": "api", "label": "API gravity", "value": f"{b_api:g}", "unit": "°API"})
    blended_specs.append({"key": "sg", "label": "Specific gravity", "value": f"{round(b_sg, 4):g}", "unit": ""})
    blended_specs.append({"key": "density", "label": "Density @ 15°C", "value": f"{b_dens:g}", "unit": "kg/m³"})

    # 2. Kinematic Viscosity @ 50°C (Refutas +0.8 VBI vs ASTM D7152 +0.7 Mass VBI vs Linear) + 40°C / 100°C
    visc_streams = [c for c in active if c["visc50"] is not None]
    b_visc50 = None
    b_vbi50 = None
    b_visc50_linear = None
    if visc_streams:
        vv_sum = sum(c["volume_bbl"] for c in visc_streams) or 1.0
        b_visc50_linear = round(sum(c["volume_bbl"] * c["visc50"] for c in visc_streams) / vv_sum, 2)
        raw_v50 = blend_viscosity(((c["volume_bbl"], c["sg"], c["visc50"]) for c in visc_streams), cfg["visc_basis"])
        b_vbi50 = (_vbi_from_cst(raw_v50) if cfg["visc_basis"] != "linear" else
                   sum(c["volume_bbl"] * _vbi_from_cst(c["visc50"]) for c in visc_streams) / vv_sum)
        b_visc50 = round(max(0.3, raw_v50 + float(cfg["visc_bias_cst"] or 0.0)), 2)
        vr = viscosity_blend_spec(b_visc50, cfg["visc_basis"],
                                  ((c["label"], c["volume_bbl"], c["viscosity_source"]) for c in active))
        if vr["coverage_volume_pct"] is not None:
            coverage["visc50"] = round(vr["coverage_volume_pct"], 1)
        blended_specs.append(vr)

    b_visc40 = None
    b_visc100 = None
    has_v40_profile_rule = any(r["key"] == "visc40" for r in profile.get("rules", []))
    v40_direct = [c for c in active if c["_props"]["visc40"] is not None]
    v40_resolved = [c for c in active if c["_props"]["visc40_eff"] is not None]
    if v40_direct and len(v40_direct) == len(active):
        b_visc40 = round(blend_viscosity(((c["volume_bbl"], c["sg"], c["_props"]["visc40"]) for c in v40_direct),
                                         cfg["visc_basis"]), 2)
        coverage["visc40"] = 100.0
        blended_specs.append({"key": "visc40", "label": "Viscosity @ 40°C", "value": f"{b_visc40:g}",
                              "unit": "cSt", "evidence": "predicted"})
    elif v40_resolved and (has_v40_profile_rule or len(v40_resolved) == len(active)):
        b_visc40 = round(blend_viscosity(((c["volume_bbl"], c["sg"], c["_props"]["visc40_eff"]) for c in v40_resolved),
                                         cfg["visc_basis"]), 2)
        v40_cov = round(100.0 * sum(c["volume_bbl"] for c in v40_resolved) / gross_vol, 1)
        coverage["visc40"] = v40_cov
        if has_v40_profile_rule:
            vr40 = viscosity_blend_spec(b_visc40, cfg["visc_basis"],
                                        ((c["label"], c["volume_bbl"], c["_props"]["visc40_source"]) for c in active))
            vr40["key"] = "visc40"
            vr40["label"] = "Viscosity @ 40°C"
            blended_specs.append(vr40)

    v100_direct = [c for c in active if c["_props"]["visc100"] is not None]
    if v100_direct and len(v100_direct) == len(active):
        b_visc100 = round(blend_viscosity(((c["volume_bbl"], c["sg"], c["_props"]["visc100"]) for c in v100_direct),
                                          cfg["visc_basis"]), 2)
        coverage["visc100"] = 100.0
        blended_specs.append({"key": "visc100", "label": "Viscosity @ 100°C", "value": f"{b_visc100:g}",
                              "unit": "cSt", "evidence": "predicted"})

    for c in active:
        if c["visc_note"]:
            alerts.append({
                "severity": "info",
                "code": "visc_walther" if c["viscosity_source"]["method"].startswith("walther") else "visc_source",
                "short": f"{c['label']} viscosity",
                "text": f"{c['label']}: {c['visc_note']}",
            })

    # 3. Gravimetric (mass-weighted) properties
    zero_trace_keys = {
        "ash", "alsi", "aluminium", "silicon", "vanadium", "nickel",
        "sodium", "iron", "calcium", "zinc", "phosphorus", "potassium", "copper",
        "organic_chlorides", "chlorides", "h2s", "fame",
    }
    headline_vals: dict[str, float | None] = {
        "api": b_api,
        "sg": round(b_sg, 4),
        "density": b_dens,
        "visc50": b_visc50,
        "visc40": b_visc40,
        "visc100": b_visc100,
        "vbi50": round(b_vbi50, 3) if b_vbi50 is not None else None,
        "visc50_linear": b_visc50_linear,
        "gross_bbl": round(gross_vol, 2),
        "shrinkage_pct": round(eff_shrink_pct, 3),
        "shrinkage_bbl": round(gross_vol - total_vol, 2),
    }
    sed_rows = sediment_baselines((mass, c["_props"]["norm"]) for mass, c in zip(masses, active))
    sediment_evidence = {row["key"]: row for row in sed_rows}
    blended_specs.extend(sed_rows)
    for row in sed_rows:
        key = row["key"]
        coverage[key] = row["coverage_mass_pct"]
        # Scalar-only callers must not silently plot a bound as an exact concentration.
        if row["bound_kind"] == "point":
            headline_vals[key] = float(row["value"])
    for k, lbl, unit, dp in MASS_SPEC_DEFS:
        raw_pts = [
            (c["volume_bbl"], c["volume_bbl"] * c["sg"], _reading_num(c["_props"]["norm"], k, cfg["censored_mode"]))
            for c in active
        ]
        pts = [(v, w, val) for v, w, val in raw_pts if val is not None]
        if pts:
            cov_v = sum(v for v, _, _ in pts)
            is_zero_diluted = cfg["missing_spec_mode"] == "zero_trace" and k in zero_trace_keys and total_mass > 0
            # Bio-marine blending (ISO 8217:2024 DF/RF): when an active bio-component reports FAME > 0.5%,
            # petroleum streams without a FAME line dilute FAME by mass at 0 wt%.
            has_bio_fame = k == "fame" and any(val > 0.5 for _, _, val in pts) and total_mass > 0
            coverage[k] = 100.0 if is_zero_diluted else round(100.0 * cov_v / gross_vol, 1)
            denom = total_mass if (is_zero_diluted or has_bio_fame) else (sum(w for _, w, _ in pts) or 1.0)
            avg_raw = sum(w * val for _, w, val in pts) / denom
            if k == "sulfur" and abs(float(cfg["sulfur_bias_wt"] or 0.0)) > 1e-6:
                avg_raw = max(0.0, avg_raw + float(cfg["sulfur_bias_wt"]))
            avg = round(avg_raw, dp)
            blended_specs.append({"key": k, "label": lbl, "value": f"{avg:g}", "unit": unit})
            headline_vals[k] = avg

    # 4. Volumetric properties (Water, BS&W, Aniline)
    for k, lbl, unit, dp in VOL_SPEC_DEFS:
        pts = [(c["volume_bbl"], _reading_num(c["_props"]["norm"], k, cfg["censored_mode"])) for c in active]
        pts = [(v, val) for v, val in pts if val is not None]
        if pts:
            cov_v = sum(v for v, _ in pts)
            is_zero_diluted = cfg["missing_spec_mode"] == "zero_trace" and k in ("water", "bsw") and gross_vol > 0
            coverage[k] = 100.0 if is_zero_diluted else round(100.0 * cov_v / gross_vol, 1)
            denom_v = gross_vol if is_zero_diluted else (cov_v or 1.0)
            avg = round(sum(v * val for v, val in pts) / denom_v, dp)
            blended_specs.append({"key": k, "label": lbl, "value": f"{avg:g}", "unit": unit})
            headline_vals[k] = avg

    aniline_pts = [(c["volume_bbl"], c["_props"]["aniline_f"]) for c in active if c["_props"]["aniline_f"] is not None]
    if aniline_pts:
        vs = sum(v for v, _ in aniline_pts) or 1.0
        coverage["aniline"] = round(100.0 * vs / gross_vol, 1)
        b_an_f = round(sum(v * val for v, val in aniline_pts) / vs, 1)
        blended_specs.append({"key": "aniline", "label": "Aniline point", "value": f"{b_an_f:g}", "unit": "°F"})
        headline_vals["aniline_f"] = b_an_f

    # 5. Flash Point (OMS Scaled Index vs Conservative Min)
    flash_pts = [(c["volume_bbl"], c["flash_f"]) for c in active if c["flash_f"] is not None]
    if flash_pts:
        vs = sum(v for v, _ in flash_pts) or 1.0
        coverage["flash"] = round(100.0 * vs / gross_vol, 1)
        if cfg["flash_method"] == "min":
            raw_flash_f = min(val for _, val in flash_pts)
        else:
            idx_avg = sum(v * flash_index(val, cfg["flash_method"], cfg["flash_exponent"]) for v, val in flash_pts) / vs
            raw_flash_f = flash_from_index(idx_avg, cfg["flash_method"], cfg["flash_exponent"])
        b_flash_f = round(raw_flash_f + float(cfg["flash_bias_f"] or 0.0), 1)
        blended_specs.append({"key": "flash", "label": "Flash point", "value": f"{b_flash_f:g}", "unit": "°F"})
        headline_vals["flash_f"] = b_flash_f
        headline_vals["flash_c"] = round(_f_to_c(b_flash_f), 1)

    # 6. Pour & Cloud Point (OMS Scaled Index vs Conservative Max)
    pour_pts = [(c["volume_bbl"], c["pour_f"]) for c in active if c["pour_f"] is not None]
    if pour_pts:
        vs = sum(v for v, _ in pour_pts) or 1.0
        coverage["pour"] = round(100.0 * vs / gross_vol, 1)
        if cfg["pour_method"] == "max":
            raw_pour_f = max(val for _, val in pour_pts)
        else:
            idx_avg = sum(v * pour_index(val, cfg["pour_method"], cfg["pour_exponent"]) for v, val in pour_pts) / vs
            raw_pour_f = pour_from_index(idx_avg, cfg["pour_method"], cfg["pour_exponent"])
        b_pour_f = round(raw_pour_f + float(cfg["pour_bias_f"] or 0.0), 1)
        blended_specs.append({"key": "pour", "label": "Pour point", "value": f"{b_pour_f:g}", "unit": "°F"})
        headline_vals["pour_f"] = b_pour_f
        headline_vals["pour_c"] = round(_f_to_c(b_pour_f), 1)

    cloud_pts = [(c["volume_bbl"], c["_props"]["cloud_f"]) for c in active if c["_props"]["cloud_f"] is not None]
    if cloud_pts:
        vs = sum(v for v, _ in cloud_pts) or 1.0
        coverage["cloud"] = round(100.0 * vs / gross_vol, 1)
        idx_avg = sum(v * pour_index(val, "ethyl") for v, val in cloud_pts) / vs
        b_cloud_f = round(pour_from_index(idx_avg, "ethyl"), 1)
        blended_specs.append({"key": "cloud", "label": "Cloud point", "value": f"{b_cloud_f:g}", "unit": "°F"})
        headline_vals["cloud_f"] = b_cloud_f
        headline_vals["cloud_c"] = round(_f_to_c(b_cloud_f), 1)

    cfpp_pts = [(c["volume_bbl"], c["_props"]["cfpp_f"]) for c in active if c["_props"]["cfpp_f"] is not None]
    if cfpp_pts:
        vs = sum(v for v, _ in cfpp_pts) or 1.0
        coverage["cfpp"] = round(100.0 * vs / gross_vol, 1)
        idx_avg = sum(v * pour_index(val, "ethyl") for v, val in cfpp_pts) / vs
        b_cfpp_f = round(pour_from_index(idx_avg, "ethyl"), 1)
        blended_specs.append({"key": "cfpp", "label": "Cold Filter Plugging Point (CFPP)", "value": f"{b_cfpp_f:g}", "unit": "°F"})
        headline_vals["cfpp_f"] = b_cfpp_f
        headline_vals["cfpp_c"] = round(_f_to_c(b_cfpp_f), 1)

    # 7. Derived ISO 8217 CCAI, VGC (Annex K), and Specific Energy (Annex J / Clause 6.18)
    is_distillate_blend = (
        profile.get("fuel_type") == "distillate"
        or has_v40_profile_rule
        or (b_visc50 is None and b_visc40 is not None and b_dens < 910.0)
    )
    if b_visc50 is not None and profile.get("fuel_type") != "distillate":
        b_ccai = calc_ccai(b_dens, b_visc50)
        blended_specs.append({"key": "ccai", "label": "CCAI", "value": f"{round(b_ccai):g}", "unit": ""})
        headline_vals["ccai"] = b_ccai

    b_fame = headline_vals.get("fame")
    vgc_measured = [(c["volume_bbl"], _reading_num(c["_props"]["norm"], "vgc", cfg["censored_mode"])) for c in active]
    vgc_measured = [(v, val) for v, val in vgc_measured if val is not None]
    if vgc_measured and len(vgc_measured) == len(active):
        b_vgc = round(sum(v * val for v, val in vgc_measured) / (gross_vol or 1.0), 3)
        coverage["vgc"] = 100.0
    else:
        b_vgc = calc_vgc(
            b_dens,
            visc100_cst=b_visc100,
            visc50_cst=b_visc50,
            visc40_cst=b_visc40,
            walther_slope=cfg["walther_slope"],
            fame_wt_pct=b_fame,
        )
    if b_vgc is not None:
        blended_specs.append({"key": "vgc", "label": "Viscosity-Gravity Constant (VGC)", "value": f"{b_vgc:.3f}", "unit": ""})
        headline_vals["vgc"] = b_vgc

    spec_energy = calc_specific_energy(
        b_dens,
        sulfur_wt_pct=headline_vals.get("sulfur") or 0.0,
        water_vol_pct=headline_vals.get("water") or headline_vals.get("bsw") or 0.0,
        ash_wt_pct=headline_vals.get("ash") or 0.0,
        distillate=is_distillate_blend,
        fame_wt_pct=b_fame,
    )
    if spec_energy is not None:
        if "net_energy" not in headline_vals:
            headline_vals["net_energy"] = spec_energy["net_mj_kg"]
            blended_specs.append({
                "key": "net_energy",
                "label": "Net Specific Energy (ISO 8217 Annex J)",
                "value": f"{spec_energy['net_mj_kg']:.2f}",
                "unit": "MJ/kg",
            })
        if "gross_energy" not in headline_vals:
            headline_vals["gross_energy"] = spec_energy["gross_mj_kg"]
            blended_specs.append({
                "key": "gross_energy",
                "label": "Gross Specific Energy (ISO 8217 Annex J)",
                "value": f"{spec_energy['gross_mj_kg']:.2f}",
                "unit": "MJ/kg",
            })
    elif b_fame is not None and b_fame > 0.5 and "net_energy" not in headline_vals:
        alerts.append({
            "severity": "info",
            "code": "fame_specific_energy",
            "short": "ASTM D240 energy required",
            "text": (
                f"FAME content is {b_fame:g} wt% (>0.5% de minimis): ISO 8217:2024 Clause 6.18 / Annex J "
                "empirical specific energy equation is not applicable to FAME blends — determine Net/Gross Specific Energy by ASTM D240."
            ),
        })

    # Metals sum
    mb = coa.metals_breakdown(blended_specs)
    headline_vals["metals_total"] = mb["metals_total"]
    if mb["alsi_effective"] is not None and "alsi" not in headline_vals:
        headline_vals["alsi"] = mb["alsi_effective"]

    # 8. Operational & Compatibility Checks
    # 8a. Asphaltene flocculation / TSP stability check (high-API cutter + heavy cracked resid OR ATB/LSSR + Slurry/Pitch)
    paraffinic_vol = sum(
        c["volume_bbl"]
        for c in active
        if (c["_props"]["aniline_f"] is not None and c["_props"]["aniline_f"] >= 175.0)
        or c["api"] >= 24.0
        or c["feedstock_family"] in ("ATB", "LSSR")
    )
    cracked_asph = [
        c for c in active
        if (_reading_num(c["_props"]["norm"], "asphaltenes", cfg["censored_mode"]) or 0.0) >= 5.0
        or c["api"] <= 8.5
        or c["feedstock_family"] in ("SLURRY", "PITCH")
    ]
    paraffinic_named = [c for c in active if c["feedstock_family"] in ("ATB", "LSSR")]
    cracked_named = [c for c in active if c["feedstock_family"] in ("SLURRY", "PITCH")]
    if paraffinic_named and cracked_named:
        alerts.append({
            "severity": "warning",
            "code": "feedstock_compatibility",
            "short": "ATB/LSSR + Slurry/Pitch risk",
            "text": (
                f"Compatibility screen: ATB/LSSR ({', '.join(c['label'] for c in paraffinic_named)}) "
                f"with slurry/pitch ({', '.join(c['label'] for c in cracked_named)}). These source labels "
                "are not measured composition or a numerical TSP prediction. A spot test can screen compatibility; a contractual TSP limit "
                "requires the specified test on a representative blend sample."
            ),
        })
    elif len(active) > 1 and paraffinic_vol / total_vol >= 0.15 and cracked_asph:
        p_pct = round(100.0 * paraffinic_vol / total_vol, 1)
        alerts.append({
            "severity": "warning",
            "code": "asphaltene_stability",
            "short": "TSP stability risk",
            "text": (f"Compatibility screen: {p_pct:g}% of input volume meets the gravity, aniline-point or family "
                     f"screen; {', '.join(c['label'] for c in cracked_asph)} meets the heavy-stock screen. "
                     "These indicators do not measure paraffin content or predict how much sediment will form."),
        })

    # 8a2. Wide API spread / viscosity ratio physics hints (especially Pitch/Slurry + Cutterstock)
    if len(active) >= 2:
        apis_act = [c["api"] for c in active]
        api_span = max(apis_act) - min(apis_act)
        viscs_act = [c["visc50"] for c in active if c["visc50"] is not None and c["visc50"] > 0]
        visc_ratio = (max(viscs_act) / min(viscs_act)) if len(viscs_act) >= 2 else 1.0
        if api_span >= 12.0 or visc_ratio >= 25.0:
            hints: list[str] = []
            if cfg["visc_basis"] != "mass":
                hints.append("switch Viscosity to ASTM D7152 (mass)")
            if not cfg["auto_shrinkage"] and abs(float(cfg["shrinkage_pct"] or 0.0)) < 1e-6:
                hints.append("enable Auto Shrinkage (API MPMS 12.3)")
            if hints:
                alerts.append({
                    "severity": "info",
                    "code": "wide_spread_physics",
                    "short": f"Wide ΔAPI ({api_span:.1f}°)",
                    "text": (
                        f"Wide component spread (ΔAPI {api_span:.1f}°"
                        f"{f', {visc_ratio:.0f}× viscosity ratio' if visc_ratio >= 25.0 else ''}): "
                        f"consider {', and '.join(hints)} in Blend Assumptions for tighter density/viscosity accuracy."
                    ),
                })

    # 8a3. Operational Guard: No H2S Scavenger / Untreated for H2S (Valero & P66 Pajaritos)
    if forbid_h2s_scavenger:
        scav_streams = [c for c in active if c.get("h2s_scavenger_treated")]
        if scav_streams:
            alerts.append({
                "severity": "danger",
                "code": "h2s_scavenger_forbidden",
                "short": "H₂S scavenger forbidden",
                "text": (
                    f"Contract requires untreated / no H₂S scavenger, but active stream(s) are flagged scavenger-treated: "
                    f"{', '.join(c['label'] for c in scav_streams)}."
                ),
            })

    # 8a4. Operational Guard: Max Delivery Temp pumpability & pour margin check (e.g. P66 125°F cap)
    delivery_temp_check = None
    if delivery_temp_f not in (None, "") and float(delivery_temp_f) > 0:
        dt_f = float(delivery_temp_f)
        dt_c = _f_to_c(dt_f)
        visc_at_dt = (
            round(walther_visc_at_temp(b_visc50, 50.0, dt_c, default_slope=cfg["walther_slope"]), 1)
            if b_visc50 is not None
            else None
        )
        p_f_blend = headline_vals.get("pour_f")
        pour_margin_f = round(dt_f - p_f_blend, 1) if p_f_blend is not None else None
        dt_status = "ok"
        dt_notes: list[str] = []
        if pour_margin_f is not None:
            if pour_margin_f < 5.0:
                dt_status = "fail"
                dt_notes.append(f"Pour point ({p_f_blend:g}°F) is only {pour_margin_f:g}°F below {dt_f:g}°F delivery temp — high waxing/gelling risk")
            elif pour_margin_f < 18.0:
                dt_status = "warn"
                dt_notes.append(f"Tight pour margin ({pour_margin_f:g}°F above {p_f_blend:g}°F pour; ISO 8217 Annex F target ≥18°F / 10°C)")
        if visc_at_dt is not None and visc_at_dt > 600.0:
            if dt_status == "ok":
                dt_status = "warn"
            dt_notes.append(f"High pumping viscosity at {dt_f:g}°F ({visc_at_dt:g} cSt > 600 cSt)")
        delivery_temp_check = {
            "temp_f": round(dt_f, 1),
            "temp_c": round(dt_c, 1),
            "visc_at_temp_cst": visc_at_dt,
            "pour_f": p_f_blend,
            "pour_margin_f": pour_margin_f,
            "status": dt_status,
            "note": "; ".join(dt_notes) if dt_notes else f"Pumpable at {dt_f:g}°F ({f'{visc_at_dt:g} cSt' if visc_at_dt is not None else 'visc N/A'}{f', +{pour_margin_f:g}°F above pour' if pour_margin_f is not None else ''})",
        }
        if dt_status in ("warn", "fail"):
            alerts.append({
                "severity": "danger" if dt_status == "fail" else "warning",
                "code": "delivery_temp_pumpability",
                "short": f"{dt_f:g}°F delivery risk",
                "text": f"Max delivery temp {dt_f:g}°F check: {delivery_temp_check['note']}.",
            })

    # 8a5. ISO 8217:2024 Annex G Sodium-to-Vanadium ~1:3 low-melting ash stiction advisory
    v_blend = headline_vals.get("vanadium")
    na_blend = headline_vals.get("sodium")
    if v_blend is not None and na_blend is not None and v_blend > 150.0 and na_blend >= 30.0:
        na_v_ratio = na_blend / v_blend
        if 0.25 <= na_v_ratio <= 0.42:
            alerts.append({
                "severity": "info",
                "code": "iso_annex_g_na_v",
                "short": f"Na:V ~1:{v_blend / na_blend:.1f} (Annex G)",
                "text": (
                    f"ISO 8217:2024 Annex G note: Sodium ({na_blend:g} mg/kg) to Vanadium ({v_blend:g} mg/kg) "
                    f"is near the ~1:3 low-melting ash eutectic zone ({na_v_ratio:.2f}), where exhaust valve / "
                    "turbocharger hot-corrosion stiction can increase."
                ),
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
        crit_heel = float(receiving_tank.get("critical_heel") or 0.0)
        rate_in = float(receiving_tank.get("rate_in") or 0.0)
        # If HEEL is included in components (even stripped to 0 bbl), total_vol IS the final tank volume;
        # otherwise add receiving tank's existing balance.
        has_heel = any(c["source_kind"] == "HEEL" for c in enriched)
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
            "critical_heel": crit_heel,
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

    for idx_c, c in enumerate(active):
        orig_c = next((rc for rc in components if rc.get("tank_id") and rc.get("tank_id") == c.get("tank_id") and str(rc.get("source_kind") or "").upper() == c["source_kind"]), None)
        eff_cap = c["max_bbl"]
        floor_desc = "to critical heel"
        if (
            cfg["drain_floor_mode"] == "min_circ"
            and c["source_kind"] == "TANK"
            and orig_c is not None
            and orig_c.get("_above_min_circ_bbl") is not None
        ):
            eff_cap = float(orig_c["_above_min_circ_bbl"]) if eff_cap is None else min(eff_cap, float(orig_c["_above_min_circ_bbl"]))
            floor_desc = "above min circulation"
        if eff_cap is not None and c["volume_bbl"] > eff_cap + 1e-6 and c["source_kind"] != "HEEL":
            alerts.append({
                "severity": "warning",
                "code": "exceeds_pumpable",
                "short": f"{c['label']} > drainable",
                "text": f"{c['label']} draws {c['volume_bbl']:,.0f} bbl vs drainable stock ({floor_desc}) {eff_cap:,.0f} bbl.",
            })
        elif (
            c["source_kind"] == "TANK"
            and orig_c is not None
            and orig_c.get("_above_min_circ_bbl") is not None
            and c["volume_bbl"] > float(orig_c["_above_min_circ_bbl"]) + 1.0
        ):
            rem_bbl = max(0.0, float(orig_c.get("_projected_bbl") or 0.0) - c["volume_bbl"])
            alerts.append({
                "severity": "info",
                "code": "strip_zone",
                "short": f"{c['label']} strips < min circ",
                "text": (
                    f"{c['label']} strips below min circulation ({float(orig_c.get('_min_circ') or 0.0):,.0f} bbl) "
                    f"down to ~{rem_bbl:,.0f} bbl (above critical heel {float(orig_c.get('_critical_heel') or 0.0):,.0f} bbl)."
                ),
            })

    eval_res = evaluate_profile_specs(blended_specs, profile, sliders=sliders, model_config=cfg)
    eval_res["alerts"] = [*alerts, *eval_res["alerts"]]
    if any(a["severity"] == "danger" for a in eval_res["alerts"]):
        eval_res["status"] = "fail"
    elif eval_res["status"] == "ok" and any(a["severity"] == "warning" for a in eval_res["alerts"]):
        eval_res["status"] = "warn"
    eval_res["fail_count"] = sum(1 for a in eval_res["alerts"] if a["severity"] == "danger")
    eval_res["warn_count"] = sum(1 for a in eval_res["alerts"] if a["severity"] == "warning")

    # 9. Economics (optional stream $/bbl costs + target sell price + economic sliders; net-shrunk barrel accounting)
    costed_vols = [(c["volume_bbl"], c["cost_per_bbl"]) for c in active if c["cost_per_bbl"] is not None]
    slider_adj_bbl = 0.0
    slider_breakdown: list[str] = []
    if e_sliders:
        api_basis = e_sliders.get("api_basis")
        api_rate = e_sliders.get("api_slider_per_deg")
        if api_basis is not None and api_rate is not None and abs(api_rate) > 1e-9:
            diff_api = b_api - api_basis
            if e_sliders.get("api_slider_mode") == "penalty_only":
                adj_a = -abs(api_rate) * max(0.0, api_basis - b_api)
            else:
                adj_a = api_rate * diff_api
            if abs(adj_a) > 1e-6:
                slider_adj_bbl += adj_a
                slider_breakdown.append(f"API vs {api_basis:g}°: {adj_a:+.2f}/bbl")
        fl_basis = e_sliders.get("flash_basis_f")
        fl_disc = e_sliders.get("flash_discount_per_f")
        b_fl_f = headline_vals.get("flash_f")
        if fl_basis is not None and fl_disc is not None and fl_disc > 1e-9 and b_fl_f is not None and b_fl_f < fl_basis:
            adj_f = -abs(fl_disc) * (fl_basis - b_fl_f)
            slider_adj_bbl += adj_f
            slider_breakdown.append(f"Flash <{fl_basis:g}°F: {adj_f:+.2f}/bbl")

    economics = None
    if costed_vols or (sell_price_per_bbl is not None and sell_price_per_bbl != "") or abs(slider_adj_bbl) > 1e-6:
        c_vol_sum = sum(v for v, _ in costed_vols)
        all_costed = gross_vol > 0 and abs(c_vol_sum - gross_vol) < 1.0
        costed_pct = round(100.0 * c_vol_sum / gross_vol, 1) if gross_vol > 0 else 0.0
        total_cost = sum(v * r for v, r in costed_vols) if costed_vols else None
        # When all streams are priced, landed $/bbl is over net saleable barrels (accounting for shrinkage)
        denom_bbl = total_vol if (all_costed and total_vol > 0) else c_vol_sum
        avg_cost_bbl = (total_cost / denom_bbl) if (total_cost is not None and denom_bbl > 0) else None
        avg_cost_mt = (total_cost / total_mt) if (total_cost is not None and total_mt > 0 and all_costed) else None
        sell_p = float(sell_price_per_bbl) if sell_price_per_bbl not in (None, "") else None
        net_sell_p = (sell_p + slider_adj_bbl) if sell_p is not None else None
        margin_bbl = (net_sell_p - avg_cost_bbl) if (net_sell_p is not None and avg_cost_bbl is not None) else None
        margin_total = (margin_bbl * total_vol) if (margin_bbl is not None and all_costed) else None
        economics = {
            "costed_bbl": round(c_vol_sum, 1),
            "costed_pct": costed_pct,
            "all_costed": all_costed,
            "avg_cost_per_bbl": round(avg_cost_bbl, 4) if avg_cost_bbl is not None else None,
            "avg_cost_per_mt": round(avg_cost_mt, 2) if avg_cost_mt is not None else None,
            "total_cost_usd": round(total_cost, 2) if total_cost is not None else None,
            "sell_price_per_bbl": round(sell_p, 4) if sell_p is not None else None,
            "slider_adj_per_bbl": round(slider_adj_bbl, 4) if abs(slider_adj_bbl) > 1e-6 else 0.0,
            "slider_breakdown": slider_breakdown,
            "net_sell_per_bbl": round(net_sell_p, 4) if net_sell_p is not None else None,
            "margin_per_bbl": round(margin_bbl, 4) if margin_bbl is not None else None,
            "margin_total_usd": round(margin_total, 2) if margin_total is not None else None,
        }

    compatibility = _compute_compatibility(active, gross_vol, total_mass, cfg["censored_mode"])
    compatibility["blend_vgc"] = headline_vals.get("vgc")

    for c in enriched:
        c.pop("_props", None)

    return {
        "total_bbl": round(total_vol, 2),
        "total_mt": round(total_mt, 2),
        "components": enriched,
        "predicted_specs": blended_specs,
        "sediment_evidence": sediment_evidence,
        "headline": headline_vals,
        "coverage": coverage,
        "compatibility": compatibility,
        "evaluation": eval_res,
        "economics": economics,
        "hydraulics": hydraulics,
        "delivery_temp_check": delivery_temp_check,
        "profile": {
            **{k: profile[k] for k in ("code", "name", "short_name", "symbols", "basis")},
            "typicals": profile.get("typicals"),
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
    key = target_key.strip().lower()
    if key in SEDIMENT_LABELS:
        raise ValueError("Sediment is a planning baseline only; a ratio cannot verify a sediment target.")

    props = [
        _extract_stream_props(c.get("specs") or c.get("specs_snapshot") or [], cfg["censored_mode"], walther_slope=cfg["walther_slope"])
        for c in components
    ]
    cur_vols = [resolve_component_bbl(c, p, total_bbl) for c, p in zip(components, props)]
    fixed_indices = [i for i in range(n) if i not in (comp_a_idx, comp_b_idx)]
    fixed_vol = sum(cur_vols[i] for i in fixed_indices)

    desired_total = float(total_bbl) if (total_bbl and total_bbl > fixed_vol) else sum(cur_vols)
    if desired_total <= fixed_vol + 1e-6:
        desired_total = fixed_vol + 40000.0
    var_pool_vol = desired_total - fixed_vol

    zero_trace_keys = {
        "ash", "alsi", "aluminium", "silicon", "vanadium", "nickel",
        "sodium", "iron", "calcium", "zinc", "phosphorus", "potassium", "copper",
        "organic_chlorides", "chlorides", "h2s", "fame",
    }
    has_bio_fame = key == "fame" and any(
        (_reading_num(p["norm"], "fame", cfg["censored_mode"]) or 0.0) > 0.5 for p in props
    )

    # Build linear equation in v_a (where v_b = var_pool_vol - v_a):
    # Sum_i coeff_i * v_i = 0  =>  coeff_a * v_a + coeff_b * (var_pool_vol - v_a) + fixed_term = 0
    def stream_coeff(idx: int) -> float | None:
        p = props[idx]
        sg = p["sg"]
        if key in ("visc50", "visc40"):
            v_val = p["visc50"] if key == "visc50" else p["visc40_eff"]
            if v_val is None:
                return None
            bias = float(cfg["visc_bias_cst"] or 0.0) if key == "visc50" else 0.0
            eff_t = max(0.3, float(target_value) - bias)
            if cfg["visc_basis"] == "linear":
                return v_val - eff_t
            if cfg["visc_basis"] == "mass":
                return sg * (_d7152_index(v_val) - _d7152_index(eff_t))
            return _vbi_from_cst(v_val) - _vbi_from_cst(eff_t)
        if key == "api":
            eff_t = float(target_value) - float(cfg["api_bias"] or 0.0)
            t_sg = sg_from_api(eff_t)
            return sg - t_sg
        if key == "density":
            return p["dens15"] - float(target_value)
        if key == "flash":
            if p["flash_f"] is None:
                return None
            eff_t = float(target_value) - float(cfg["flash_bias_f"] or 0.0)
            m = "ethyl" if cfg["flash_method"] == "min" else cfg["flash_method"]
            return flash_index(p["flash_f"], m, cfg["flash_exponent"]) - flash_index(eff_t, m, cfg["flash_exponent"])
        if key in ("pour", "cloud", "cfpp"):
            t_f = p["pour_f"] if key == "pour" else (p["cloud_f"] if key == "cloud" else p["cfpp_f"])
            if t_f is None:
                return None
            eff_t = float(target_value) - (float(cfg["pour_bias_f"] or 0.0) if key == "pour" else 0.0)
            m = ("ethyl" if cfg["pour_method"] == "max" else cfg["pour_method"]) if key == "pour" else "ethyl"
            p_exp = cfg["pour_exponent"] if key == "pour" else None
            return pour_index(t_f, m, p_exp) - pour_index(eff_t, m, p_exp)
        if key in ("water", "bsw", "cetane_index", "cetane_number", "lubricity", "oxidation_stability", "oxidation_stability_h"):
            val = _reading_num(p["norm"], key, cfg["censored_mode"])
            if val is None and cfg["missing_spec_mode"] == "zero_trace" and key in ("water", "bsw"):
                val = 0.0
            return (val - float(target_value)) if val is not None else None
        # Gravimetric concentration targets (sediment excluded above).
        val = _reading_num(p["norm"], key, cfg["censored_mode"])
        if val is None and ((cfg["missing_spec_mode"] == "zero_trace" and key in zero_trace_keys) or has_bio_fame):
            val = 0.0
        eff_t = float(target_value) - (float(cfg["sulfur_bias_wt"] or 0.0) if key == "sulfur" else 0.0)
        return sg * (val - eff_t) if val is not None else None

    ca = stream_coeff(comp_a_idx)
    cb = stream_coeff(comp_b_idx)
    if ca is None or cb is None:
        raise ValueError(f"Both selected streams need '{target_key}' on their COA to solve for that target")

    fixed_term = 0.0
    for fi in fixed_indices:
        cf = stream_coeff(fi)
        if cf is not None:
            fixed_term += cf * cur_vols[fi]
        elif key == "visc50" and cur_vols[fi] > 0:
            raise ValueError("An active fixed stream lacks a temperature-qualified viscosity; "
                             "the requested 50°C ratio is not determined.")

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
    props = [
        _extract_stream_props(c.get("specs") or c.get("specs_snapshot") or [], cfg["censored_mode"], walther_slope=cfg["walther_slope"])
        for c in components
    ]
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


# --------------------------------------------------------------------------- Studio full-recipe sensitivity

_CHART_SPECS = {
    "visc50": "visc50", "sulfur": "sulfur", "api": "api", "flash_f": "flash",
    "pour_f": "pour", "alsi": "alsi", "water": "water", "density": "density",
    "bsw": "bsw", "ash": "ash", "carbon": "carbon", "visc40": "visc40", "visc100": "visc100",
}
_MASS_SPEC_KEYS = {key for key, *_ in MASS_SPEC_DEFS}


def _chart_metrics(limits):
    """Only add a trace-property trend when the active contract actually targets it."""
    specs = dict(_CHART_SPECS)
    meta = {key: {"label": CUSTOM_RULE_CATALOG[spec]["label"], "unit": CUSTOM_RULE_CATALOG[spec].get("unit", "°F")}
            for key, spec in specs.items()}
    meta["alsi"]["label"], meta["carbon"]["label"] = "Al + Si", "Carbon residue"
    meta["ccai"] = {"label": "CCAI", "unit": "index"}
    for key, label in (("cost_per_bbl", "Blend cost"), ("margin_per_bbl", "Margin"),
                       ("net_sell_per_bbl", "Net sale price"), ("slider_adj_per_bbl", "Price adjustment")):
        meta[key] = {"label": label, "unit": "$/bbl"}
    for key, label, unit, _ in MASS_SPEC_DEFS:
        if key not in specs and any(bound is not None for bound in limits.get(key, ())):
            specs[key] = key
            meta[key] = {"label": label, "unit": unit}
    return specs, meta


def _chart_limits(profile):
    """Keep limits even when the evaluator (correctly) has no reading to score."""
    limits = {}
    for r in profile["rules"]:
        key = r["key"]
        if key == "density_api":
            limits[key] = (r.get("min_api"), r.get("max_density"))
        elif r.get("kind") == "temp":
            limits[key] = tuple(round(_c_to_f(r[k]), 1) if r.get(k) is not None else None
                                for k in ("min_c", "max_c"))
        else:
            limits[key] = (r.get("min"), r.get("max"))
    return limits


def _quantity_issues(components, volumes, pred, blend_mode):
    """Only physical limits block copying quantities. Scorecard failures are separate."""
    issues = []
    if not pred["headline"].get("gross_bbl"):
        issues.append("No input barrels remain at the model's 0.01 bbl per-stream precision.")
    tank_draws = {}
    for i, (c, vol) in enumerate(zip(components, volumes)):
        label = c.get("label") or f"Stream {i + 1}"
        lo, hi = c.get("min_bbl"), c.get("max_bbl")
        if lo not in (None, "") and vol < float(lo) - 1e-6:
            issues.append(f"{label}: {vol:,.2f} bbl below minimum {float(lo):,.2f} bbl.")
        if hi not in (None, "") and vol > float(hi) + 1e-6:
            issues.append(f"{label}: {vol:,.2f} bbl exceeds maximum {float(hi):,.2f} bbl.")
        if blend_mode == "what_if":
            continue
        avail = c.get("available_bbl")
        if avail not in (None, "") and vol > float(avail) + 1e-6:
            issues.append(f"{label}: {vol:,.2f} bbl exceeds available stock {float(avail):,.2f} bbl.")
        if str(c.get("source_kind") or "").upper() == "HEEL" and c.get("_projected_bbl") is not None:
            proj = float(c["_projected_bbl"])
            if vol > proj + 1e-6:
                issues.append(f"{label}: {vol:,.2f} bbl exceeds projected tank balance {proj:,.2f} bbl.")
        if str(c.get("source_kind") or "").upper() == "TANK" and c.get("tank_id"):
            min_circ = pred["model_config"]["drain_floor_mode"] == "min_circ"
            cap = c.get("_above_min_circ_bbl" if min_circ else "_pumpable_bbl")
            if cap is not None:
                # Multiple source rows may draw from the same physical tank.
                tid = c["tank_id"]
                used, _ = tank_draws.get(tid, (0.0, cap))
                tank_draws[tid] = (used + vol, cap)
    for tid, (used, cap) in tank_draws.items():
        if used > cap + 1e-6:
            floor = "minimum circulation" if pred["model_config"]["drain_floor_mode"] == "min_circ" else "critical heel"
            issues.append(f"Tank {tid}: {used:,.2f} bbl exceeds {cap:,.2f} bbl available above {floor}.")
    if blend_mode != "what_if":
        issues.extend(a["text"] for a in pred["evaluation"]["alerts"] if a["code"] == "over_safe_fill")
    return issues


def _sensitivity_point(pct, volumes, pred, components, normalized, limits, chart_specs, blend_mode, price_inputs):
    headline, evaluation = pred["headline"], pred["evaluation"]
    rows = evaluation.get("by_key", {})
    gross = sum(volumes)
    active = [(i, v) for i, v in enumerate(volumes) if v > 0]
    values, by_key = {}, {}
    predicted_specs = {r["key"]: r for r in pred["predicted_specs"]}
    assumed_mass_weights = len(active) > 1 and any(
        normalized[i].get("_sg_val") is None or "api" in normalized[i]["_assumed_keys"] for i, _ in active)

    def share(predicate):
        covered = [v for i, v in active if predicate(i)]
        if len(covered) == len(active):
            return 100.0
        return min(math.nextafter(100., 0.), 100 * (sum(covered) / gross))

    for key, spec in chart_specs.items():
        value = headline.get(key)
        lo, hi = limits.get(spec, (None, None))
        status = rows.get(spec, {}).get("status", "modeled")
        if spec in ("api", "density") and "density_api" in limits:
            # A counterparty API cap may coexist with a base profile's density/API floor.
            floor, ceiling = limits["density_api"]
            if spec == "api" and floor is not None:
                lo = floor if lo is None else max(floor, lo)
            elif spec == "density" and ceiling is not None:
                hi = ceiling if hi is None else min(ceiling, hi)
            gravity_status = rows.get("density_api", {}).get("status", "modeled")
            severity = ("modeled", "ok", "slider", "warn", "unverified", "fail")
            status = max((status, gravity_status), key=severity.index)
        if spec == "visc50":
            # Use exact gross input volumes (including sub-centibarrel amounts);
            # the physics/COA model rounds component barrels for its calculations.
            sources = [(v, pred["components"][i]["viscosity_source"]) for i, v in active]
            coverage = [(v, src.get("coverage_volume_pct", 100) if src["value_cst"] is not None else 0)
                        for v, src in sources]
            if any(type(part) not in (int, float) or not 0 <= part <= 100 for _, part in coverage):
                cov = None
            elif all(part == 100 for _, part in coverage):
                cov = 100.0
            else:
                cov = min(math.nextafter(100., 0.), sum((v / gross) * part for v, part in coverage))
            if any(src["evidence"] in ("estimated", "assumption", "assumed") for _, src in sources):
                status = "unverified"
        else:
            # The physical model can use a planning SG fallback or zero-trace
            # dilution. Neither supplies a missing source assay for the chart.
            if spec in ("api", "density"):
                cov = share(lambda i: normalized[i].get("_sg_val") is not None)
            else:
                cov = share(lambda i: spec in normalized[i] and not (spec == "alsi" and normalized[i]["_partial_alsi"]))
                if any(normalized[i].get(spec, {}).get("op") for i, _ in active):
                    status = "unverified"
                if spec in ("visc40", "visc100") and spec in predicted_specs:
                    value = float(predicted_specs[spec]["value"])
            if cov == 0:
                value = None
        if (value is None or cov is None or cov < 100 or
                any(spec in normalized[i]["_assumed_keys"] for i, _ in active)):
            status = "unverified"
        mass_weighted = spec in _MASS_SPEC_KEYS or (
            spec.startswith("visc") and pred["model_config"]["visc_basis"] == "mass")
        if mass_weighted and assumed_mass_weights:
            status = "unverified"
        values[key] = value
        by_key[key] = {"status": status, "lo": lo, "hi": hi, "coverage_pct": cov}

    # CCAI needs both viscosity and gravity. Do not invent a joint input
    # coverage percentage from two independently incomplete assays.
    ccai = headline.get("ccai") if values["api"] is not None and values["visc50"] is not None else None
    lo, hi = limits.get("ccai", (None, None))
    values["ccai"] = ccai
    by_key["ccai"] = {"status": rows.get("ccai", {}).get("status", "modeled")
                      if ccai is not None and all(by_key[k]["status"] != "unverified" for k in ("api", "visc50"))
                      else "unverified", "lo": lo, "hi": hi}

    for key in SEDIMENT_LABELS:
        if key in limits or key in pred["sediment_evidence"]:
            lo, hi = limits.get(key, (None, None))
            values[key] = headline.get(key)  # qualified/bounded baselines are not scalar points
            by_key[key] = {"status": "unverified", "lo": lo, "hi": hi,
                           "coverage_pct": pred["coverage"].get(key, 0), "coverage_basis": "mass"}

    econ = pred.get("economics") or {}

    def priced(i):
        return components[i].get("cost_per_bbl") not in (None, "")

    all_priced = all(priced(i) for i, _ in active)
    price_cov = share(priced)
    for key, source in (("cost_per_bbl", "avg_cost_per_bbl"), ("margin_per_bbl", "margin_per_bbl"),
                        ("net_sell_per_bbl", "net_sell_per_bbl"), ("slider_adj_per_bbl", "slider_adj_per_bbl")):
        needs_cost = key in ("cost_per_bbl", "margin_per_bbl")
        value = econ.get(source) if all_priced or not needs_cost else None
        depends_on_slider = key != "cost_per_bbl"
        if ((key == "slider_adj_per_bbl" and not price_inputs) or
                (depends_on_slider and any(values[k] is None for k in price_inputs))):
            value = None
        values[key] = value
        verified_inputs = not depends_on_slider or all(by_key[k]["status"] != "unverified" for k in price_inputs)
        by_key[key] = {"status": "modeled" if value is not None and verified_inputs else "unverified",
                       "lo": None, "hi": None}
        if needs_cost:
            by_key[key]["coverage_pct"] = price_cov

    status = evaluation["status"]
    unverified_target = any(r["status"] == "unverified" and (r["lo"] is not None or r["hi"] is not None)
                            for r in by_key.values())
    # A contractual rule need not have its own trend card. The ordinary
    # scorecard can omit an absent reading (or score a normalized partial
    # blend); neither case establishes a whole-blend pass or breach.
    def supported(spec):
        return (not (spec in _MASS_SPEC_KEYS and assumed_mass_weights)
                and all(spec in normalized[i] and not normalized[i][spec].get("op")
                        and spec not in normalized[i]["_assumed_keys"] for i, _ in active))

    other_rules = limits.keys() - set(chart_specs.values()) - set(SEDIMENT_LABELS) - {"density_api", "ccai"}
    other_unverified = [spec for spec in other_rules if spec not in rows or not supported(spec)]
    if "ulo" in rows:
        # A partial metals average can trigger the ULO fingerprint. Reuse its
        # actual Ca + (Zn OR P) rule on supported inputs only, so a missing
        # alternative marker neither proves nor conceals a breach.
        markers = [predicted_specs[k] for k in ("calcium", "zinc", "phosphorus") if k in predicted_specs and supported(k)]
        if not evaluate_profile_specs(markers, {"rules": [], "check_ulo": True})["breaches"]:
            other_unverified.append("ulo")
    for xk in ("organic_chlorides", "fame"):
        if xk in rows and xk not in limits and not supported(xk):
            other_unverified.append(xk)
    # A fail computed solely from an incomplete assay is a screen, not proof.
    chart_key = {"density_api": "density", "flash": "flash_f", "pour": "pour_f", "cloud": "cloud_f", "cfpp": "cfpp_f", "aniline": "aniline_f"}
    confirmed_breach = any(r["key"] not in other_unverified and
                           by_key.get(chart_key.get(r["key"], r["key"]), {}).get("status") != "unverified"
                           for r in evaluation["breaches"])
    if (unverified_target or other_unverified) and not confirmed_breach and not evaluation.get("fail_count"):
        status = "unverified"
    return {"pct": pct, "volumes_bbl": volumes, "gross_bbl": gross, "net_bbl": pred["total_bbl"],
            "values": values, "by_key": by_key, "status": status,
            "other_unverified_targets": sorted(other_unverified),
            "issues": _quantity_issues(components, volumes, pred, blend_mode)}


def recipe_sensitivity(components, request, *, current_prediction, whole_railcars=True, **settings):
    """Model a continuous exchange inside the current variable pool, not the target cargo size."""
    mode = request.get("mode", "rest")
    include_heel = bool(request.get("include_heel"))  # True: include tank heels in variable pool (unless pinned/lot)
    base = current_prediction["components"]
    original = [resolve_component_bbl(c, b, settings.get("target_total_bbl")) for c, b in zip(components, base)]
    adjustable = []
    has_heel = False
    for i, c in enumerate(components):
        kind = str(c.get("source_kind") or "").strip().upper()
        rail = kind == "RAIL" or str(c.get("input_unit") or "").strip().upper() == "CARS"
        lo, hi = base[i]["min_bbl"], base[i]["max_bbl"]
        pinned = hi is not None and hi == (lo or 0)
        if kind == "HEEL":
            has_heel = True
            if include_heel and not (pinned or float(c.get("lot_bbl") or 0) > 0):
                adjustable.append(i)
        elif not (c.get("is_fixed") or pinned or (rail and whole_railcars) or float(c.get("lot_bbl") or 0) > 0):
            adjustable.append(i)
    b = request.get("comp_b_idx") if mode == "pair" else None
    a = request.get("comp_a_idx")

    def default_partner(exclude):
        eligible = [i for i in adjustable if i != exclude]
        return next((i for i in eligible if original[i] > 0), next(iter(eligible), None))

    if a is None or (type(a) is int and not 0 <= a < len(components) and type(b) is int and b in adjustable):
        a = default_partner(b)
    if b is None and mode == "pair":
        b = default_partner(a)
    limits = _chart_limits(build_effective_profile(settings.get("spec_profile"), settings.get("custom_limits")))
    chart_specs, metric_meta = _chart_metrics(limits)
    result = {"mode": mode, "comp_a_idx": a, "comp_b_idx": b, "adjustable_indices": adjustable,
              "include_heel": include_heel,
              "current_pct": None, "pool_bbl": 0.0, "total_bbl": sum(original), "current": None, "points": [],
              "x_label": "Stream A share of variable pool (% of gross input barrels)", "metric_meta": metric_meta}
    if mode not in ("rest", "pair"):
        return {**result, "reason": "Choose rest or pair sensitivity mode."}
    if len(adjustable) < 2:
        hint = " Enable 'Include heel' to vary a tank heel." if (has_heel and not include_heel) else ""
        return {**result, "reason": f"Need two adjustable streams; locked streams and whole lots stay unchanged.{hint}"}
    if type(a) is not int or a not in adjustable:
        return {**result, "reason": "Select an adjustable Stream A; locked streams and whole lots cannot vary."}
    if mode == "pair" and (type(b) is not int or b not in adjustable or a == b):
        return {**result, "reason": "Select two different adjustable streams for pair mode."}
    rest = [b] if mode == "pair" else [i for i in adjustable if i != a and original[i] > 0]
    other_vol = sum(original[i] for i in rest)
    pool = original[a] + other_vol
    result["pool_bbl"] = pool
    if pool <= 0 or not current_prediction["headline"].get("gross_bbl"):
        return {**result, "reason": "The variable pool has no modeled barrels. Enter physical quantities first."}
    current_pct = 100 * (original[a] / pool)
    result["current_pct"] = current_pct
    if mode == "rest" and not rest:
        return {**result, "reason": "No active balancing stream. Add volume to another adjustable stream or choose a pair."}

    exact = {current_pct}
    preview = request.get("preview_pct")
    if preview is not None:
        if type(preview) not in (int, float) or not 0 <= preview <= 100:
            return {**result, "reason": "Preview percentage must be a number from 0 to 100."}
        result["preview_pct"] = preview
        exact.add(preview)
    samples = exact | {p for p in range(0, 101, 5) if all(abs(p - e) > 1e-10 for e in exact)}
    normalized = []
    for c in base:
        specs = c["specs"]
        norm = _extract_normalized(specs)
        assumed = {r.get("key") for r in specs if r.get("_override") or r.get("evidence") in ("assumption", "assumed", "estimated")}
        if assumed.intersection(("sg", "density", "api")):
            assumed.update(("api", "density"))
        norm["_assumed_keys"] = assumed
        # A combined result, or both individual elements, represents Al+Si.
        # The model can also produce a planning value from just one metal.
        direct = _extract_normalized([r for r in specs if r.get("key") == "alsi"]).get("alsi")
        norm["_partial_alsi"] = not direct and not all(
            k in norm and not norm[k].get("op") for k in ("aluminium", "silicon"))
        normalized.append(norm)
    pricing = _clean_econ_sliders(settings.get("econ_sliders"))
    price_inputs = []
    if pricing.get("api_basis") is not None and abs(pricing.get("api_slider_per_deg", 0)) > 1e-9:
        price_inputs.append("api")
    if pricing.get("flash_basis_f") is not None and pricing.get("flash_discount_per_f", 0) > 1e-9:
        price_inputs.append("flash_f")
    for pct in sorted(samples):
        volumes = original.copy()
        if pct == current_pct:
            pred = current_prediction
        else:
            volumes[a] = pool * (pct / 100)
            remainder = pool - volumes[a]
            for i in rest:
                volumes[i] = remainder if mode == "pair" else remainder * (original[i] / other_vol)
            trial = [{**c, "input_unit": "BBL", "input_qty": vol, "volume_bbl": vol}
                     for c, vol in zip(components, volumes)]
            pred = predict_blend(trial, **settings)
        point = _sensitivity_point(pct, volumes, pred, components, normalized, limits, chart_specs,
                                   settings.get("blend_mode"), price_inputs)
        result["points"].append(point)
        if pct == current_pct:
            result["current"] = point
    return result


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

    n_ineq = len(a_ub)
    hi_row_for_var: list[int | None] = [None] * n_orig
    for j, h_val in enumerate(hi):
        if h_val is not None:
            if h_val < lo[j] - 1e-7:
                return {"status": "infeasible", "x": None, "fun": None}
            row = [0.0] * n_orig
            row[j] = 1.0
            hi_row_for_var[j] = len(ub_rows)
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
        return {
            "status": "optimal",
            "x": x_sol,
            "fun": sum(ci * xi for ci, xi in zip(c, x_sol)),
            "dual_ub": [],
            "dual_hi": [max(0.0, -cj) if hi[j] is not None else 0.0 for j, cj in enumerate(c_y)],
            "dual_lo": [max(0.0, cj) for cj in c_y],
        }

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
    obj_row = tableau[m]
    dual_ub = [max(0.0, float(obj_row[n_orig + i])) for i in range(n_ineq)]
    dual_hi = [
        max(0.0, float(obj_row[n_orig + hi_row_for_var[j]])) if hi_row_for_var[j] is not None else 0.0
        for j in range(n_orig)
    ]
    dual_lo = [max(0.0, float(obj_row[j])) for j in range(n_orig)]
    return {
        "status": "optimal",
        "x": x_vals,
        "fun": val2 + const_offset,
        "dual_ub": dual_ub,
        "dual_hi": dual_hi,
        "dual_lo": dual_lo,
    }


_ZERO_TRACE_SPEC_KEYS = {
    "ash", "alsi", "aluminium", "silicon", "vanadium", "nickel",
    "sodium", "iron", "calcium", "zinc", "phosphorus", "potassium", "copper",
    "organic_chlorides", "chlorides", "h2s", "fame",
}

_SPEC_TOL_META: dict[str, tuple[float, float, str]] = {
    "sulfur": (0.02, 0.01, "0.01 wt%"),
    "visc50": (5.0, 10.0, "10 cSt"),
    "visc40": (0.2, 0.5, "0.5 cSt"),
    "api": (0.25, 0.5, "0.5 °API"),
    "density": (2.0, 2.0, "2 kg/m³"),
    "density_api": (2.0, 2.0, "2 kg/m³"),
    "flash": (2.0, 2.0, "2 °F"),
    "pour": (2.0, 2.0, "2 °F"),
    "aniline": (2.0, 2.0, "2 °F"),
    "cloud": (2.0, 2.0, "2 °F"),
    "cfpp": (2.0, 2.0, "2 °F"),
    "alsi": (2.0, 2.0, "2 mg/kg"),
    "vanadium": (5.0, 5.0, "5 mg/kg"),
    "sodium": (2.0, 2.0, "2 mg/kg"),
    "nickel": (2.0, 2.0, "2 mg/kg"),
    "calcium": (2.0, 2.0, "2 mg/kg"),
    "zinc": (0.5, 0.5, "0.5 mg/kg"),
    "phosphorus": (0.5, 0.5, "0.5 mg/kg"),
    "organic_chlorides": (0.5, 1.0, "1 mg/kg"),
    "chlorides": (1.0, 1.0, "1 mg/kg"),
    "water": (0.05, 0.05, "0.05 vol%"),
    "bsw": (0.05, 0.05, "0.05 vol%"),
    "carbon": (0.25, 0.25, "0.25 wt%"),
    "ash": (0.01, 0.01, "0.01 wt%"),
    "fame": (0.05, 0.1, "0.1 wt%"),
    "net_energy": (0.1, 0.2, "0.2 MJ/kg"),
    "gross_energy": (0.1, 0.2, "0.2 MJ/kg"),
    "vgc": (0.005, 0.01, "0.01 VGC"),
    "cetane_index": (0.5, 1.0, "1 CI"),
    "cetane_number": (0.5, 1.0, "1 CN"),
    "lubricity": (10.0, 10.0, "10 µm"),
    "oxidation_stability": (1.0, 2.0, "2 g/m³"),
    "oxidation_stability_h": (0.5, 0.5, "0.5 h"),
    "ccai": (3.0, 5.0, "5 CCAI"),
}


def _estimate_shrinkage_pct(props: list[dict], vols: list[float], cfg: dict) -> float:
    eff = float(cfg.get("shrinkage_pct") or 0.0)
    active = [(p, v) for p, v in zip(props, vols) if v > 1e-6]
    gross_vol = sum(v for _, v in active)
    if cfg.get("auto_shrinkage") and len(active) >= 2 and gross_vol > 1e-6:
        mean_api = sum(v * p["api"] for p, v in active) / gross_vol
        light = [(p, v) for p, v in active if p["api"] > mean_api + 0.5]
        heavy = [(p, v) for p, v in active if p["api"] <= mean_api + 0.5]
        lv = sum(v for _, v in light)
        hv = sum(v for _, v in heavy)
        if 0 < lv < gross_vol and hv > 0:
            c_pct = 100.0 * lv / gross_vol
            l_api = sum(v * p["api"] for p, v in light) / lv
            h_api = sum(v * p["api"] for p, v in heavy) / hv
            d_api = abs(l_api - h_api)
            if d_api > 1.0:
                eff = round(4.86e-8 * c_pct * ((100.0 - c_pct) ** 0.819) * (d_api ** 2.28), 3)
    return eff


def _clean_spec_aims(raw: Any) -> dict[str, dict]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict] = {}
    for k, b in raw.items():
        if k not in CUSTOM_RULE_CATALOG or not isinstance(b, dict):
            continue
        entry: dict[str, Any] = {}
        for bk in ("min", "max"):
            v = b.get(bk)
            if v in (None, ""):
                continue
            try:
                entry[bk] = float(v)
            except (TypeError, ValueError):
                continue
        if b.get("scale") in ("C", "F"):
            entry["scale"] = b["scale"]
        if "min" in entry or "max" in entry:
            out[k] = entry
    return out


def compute_headroom_aims(
    profile: dict | str | None = "USGC_MF_05",
    headroom_pct: float | None = 4.0,
    spec_aims: dict | None = None,
    custom_limits: dict | None = None,
) -> dict[str, dict]:
    """Compute physics-aware buffered soft aims from active `profile["rules"]` merged with explicit `spec_aims`.

    - Zero-origin concentration & viscosity specs (`sulfur`, `visc50`, `alsi`, `water`, `bsw`,
      `ash`, `vanadium`, `sodium`, `nickel`, `carbon`, `h2s`, `tan`, `asphaltenes`, etc.):
        * `max` L -> `L * (1 - p/100)`
        * `min` L -> `L * (1 + p/100)`
    - Scale-shifted / non-zero-origin properties:
        * `api`: `min` -> `L + max(0.25, abs(L) * (p/100))`; `max` -> `L - max(0.25, abs(L) * (p/100))`
        * `density` / `density_api`: `max` -> `L - 80 * (p/100)`; `min` -> `L + 80 * (p/100)`
        * `flash`, `pour`, `aniline`, `cloud`: inset by `100 * (p/100)` °F (`= 55.56 * (p/100)` °C)
        * `ccai`: `max` -> `L - 100 * (p/100)`; `min` -> `L + 100 * (p/100)`
    - When both `min` and `max` exist on the same rule, insets are capped at `0.25 * (max - min)` so `min_aim < max_aim`.
    - Explicit user-entered `spec_aims[key][dir]` ALWAYS override the automatic `p%` buffer for that bound.
    """
    prof = profile if isinstance(profile, dict) else build_effective_profile(profile, custom_limits)
    p = _clean_float(headroom_pct, 4.0, 0.0, 25.0)
    explicit = {k: v for k, v in _clean_spec_aims(spec_aims).items() if k not in SEDIMENT_LABELS}
    if p <= 1e-9:
        return copy.deepcopy(explicit)

    auto_aims: dict[str, dict] = {}
    for rule in prof.get("rules", []):
        rk = rule["key"]
        if rk in SEDIMENT_LABELS:
            continue
        if rk == "density_api":
            max_d = rule.get("max_density")
            if max_d is not None and "max" not in explicit.get("density", {}) and "min" not in explicit.get("api", {}):
                ins = 80.0 * (p / 100.0)
                aim_d = round(float(max_d) - ins, 2)
                if aim_d < float(max_d) - 1e-9:
                    auto_aims.setdefault("density", {})["max"] = aim_d
        elif rule.get("kind") == "temp" or rk in ("flash", "pour", "aniline", "cloud", "cfpp"):
            lo_f = _c_to_f(rule["min_c"]) if rule.get("min_c") is not None else None
            hi_f = _c_to_f(rule["max_c"]) if rule.get("max_c") is not None else None
            ins_f = 100.0 * (p / 100.0)
            if lo_f is not None and hi_f is not None:
                ins_f = min(ins_f, 0.25 * max(0.0, hi_f - lo_f))
            entry: dict[str, Any] = {"scale": "F"}
            if lo_f is not None and ins_f > 1e-9:
                entry["min"] = round(lo_f + ins_f, 2)
            if hi_f is not None and ins_f > 1e-9:
                entry["max"] = round(hi_f - ins_f, 2)
            if "min" in entry or "max" in entry:
                auto_aims[rk] = entry
        elif rk == "api":
            lo = float(rule["min"]) if rule.get("min") is not None else None
            hi = float(rule["max"]) if rule.get("max") is not None else None
            cap = 0.25 * max(0.0, hi - lo) if (lo is not None and hi is not None) else None
            entry = {}
            if lo is not None:
                ins_lo = max(0.25, abs(lo) * (p / 100.0))
                if cap is not None:
                    ins_lo = min(ins_lo, cap)
                if ins_lo > 1e-9:
                    entry["min"] = round(lo + ins_lo, 2)
            if hi is not None:
                ins_hi = max(0.25, abs(hi) * (p / 100.0))
                if cap is not None:
                    ins_hi = min(ins_hi, cap)
                if ins_hi > 1e-9:
                    entry["max"] = round(hi - ins_hi, 2)
            if entry:
                auto_aims[rk] = entry
        elif rk in ("density", "ccai"):
            span = 80.0 if rk == "density" else 100.0
            lo = float(rule["min"]) if rule.get("min") is not None else None
            hi = float(rule["max"]) if rule.get("max") is not None else None
            ins = span * (p / 100.0)
            if lo is not None and hi is not None:
                ins = min(ins, 0.25 * max(0.0, hi - lo))
            entry = {}
            if lo is not None and ins > 1e-9:
                entry["min"] = round(lo + ins, 2)
            if hi is not None and ins > 1e-9:
                entry["max"] = round(hi - ins, 2)
            if entry:
                auto_aims[rk] = entry
        elif rk in CUSTOM_RULE_CATALOG:
            lo = float(rule["min"]) if rule.get("min") is not None else None
            hi = float(rule["max"]) if rule.get("max") is not None else None
            cap = 0.25 * max(0.0, hi - lo) if (lo is not None and hi is not None) else None
            entry = {}
            if lo is not None:
                ins_lo = abs(lo) * (p / 100.0)
                if cap is not None:
                    ins_lo = min(ins_lo, cap)
                if ins_lo > 1e-9:
                    entry["min"] = round(lo + ins_lo, 5)
            if hi is not None:
                ins_hi = abs(hi) * (p / 100.0)
                if cap is not None:
                    ins_hi = min(ins_hi, cap)
                if ins_hi > 1e-9:
                    entry["max"] = round(hi - ins_hi, 5)
            if entry:
                auto_aims[rk] = entry

    merged: dict[str, dict] = copy.deepcopy(auto_aims)
    for k, eb in explicit.items():
        is_temp = CUSTOM_RULE_CATALOG.get(k, {}).get("kind") == "temp"
        if k not in merged:
            merged[k] = copy.deepcopy(eb)
            continue
        cur = merged[k]
        if is_temp and eb.get("scale") == "C" and cur.get("scale") == "F":
            if "min" in cur:
                cur["min"] = round(_f_to_c(cur["min"]), 2)
            if "max" in cur:
                cur["max"] = round(_f_to_c(cur["max"]), 2)
            cur["scale"] = "C"
        elif is_temp and eb.get("scale") == "F":
            cur["scale"] = "F"
        for bdir in ("min", "max"):
            if bdir in eb:
                cur[bdir] = eb[bdir]
        if "min" in cur and "max" in cur and cur["min"] >= cur["max"]:
            if "min" in eb and "max" not in eb:
                cur.pop("max", None)
            elif "max" in eb and "min" not in eb:
                cur.pop("min", None)
    return merged


def _format_single_bound(prop_key: str, bdir: str, val: float) -> str:
    op_sym = "≥" if bdir == "min" else "≤"
    if prop_key == "sulfur":
        if abs(val * 100.0 - round(val * 100.0)) < 1e-6:
            return f"{op_sym} {val:.2f}%"
        return f"{op_sym} {val:g}%"
    if prop_key in ("flash", "pour", "aniline", "cloud", "cfpp"):
        return f"{op_sym} {val:g} °F"
    unit = CUSTOM_RULE_CATALOG.get(prop_key, {}).get("unit") or ("kg/m³" if prop_key == "density_api" else "")
    return f"{op_sym} {val:g}{f' {unit}' if unit else ''}"


def _build_linear_spec_constraints(
    props: list[dict],
    profile: dict,
    cfg: dict,
    *,
    ref_vols: list[float] | None = None,
    spec_aims: dict[str, dict] | None = None,
    explicit_aims: dict[str, dict] | None = None,
    soft_specs: set[str] | None = None,
    missing_policy: str | None = None,
) -> list[dict]:
    """Convert every applicable rule (and optional soft aim) into an exact homogeneous constraint `a^T V <= 0`
    matching `predict_blend()`'s active viscosity model, biases, shrinkage, missing-spec mode, and CCAI."""
    n = len(props)
    soft_set = set(soft_specs or ())
    expl_map = _clean_spec_aims(explicit_aims)
    eff_missing = missing_policy if missing_policy in ("normalize", "zero_trace", "assume_limit") else cfg["missing_spec_mode"]
    r_vols = ref_vols if (ref_vols and sum(ref_vols) > 1e-6) else [1.0] * n
    shrink_pct = _estimate_shrinkage_pct(props, r_vols, cfg)
    vol_factor = max(0.5, 1.0 - shrink_pct / 100.0)
    api_bias = float(cfg.get("api_bias") or 0.0)
    visc_bias = float(cfg.get("visc_bias_cst") or 0.0)
    s_bias = float(cfg.get("sulfur_bias_wt") or 0.0)
    fl_bias = float(cfg.get("flash_bias_f") or 0.0)
    pr_bias = float(cfg.get("pour_bias_f") or 0.0)

    constraints: list[dict] = []
    hard_bound_map: dict[tuple[str, str], str] = {}

    def add_row(
        label: str,
        prop_key: str,
        row_id: str,
        bound_dir: str,
        limit_val: float,
        coeffs: list[float | None],
        weights: list[float],
        scale_note: str,
        *,
        prop_label: str = "",
        d_idx_d_unit: float = 1.0,
        is_soft: bool = False,
        is_aim: bool = False,
    ):
        single_str = _format_single_bound(prop_key, bound_dir, limit_val)
        if not is_aim:
            hard_bound_map[(prop_key, bound_dir)] = single_str
            if prop_key == "density_api":
                hard_bound_map[("density", "max")] = single_str
        if not any(c is not None for c in coeffs):
            return
        clean_c = [float(c) if c is not None else 0.0 for c in coeffs]
        tol_u, step_u, step_lbl = _SPEC_TOL_META.get(
            prop_key,
            (max(0.01, abs(limit_val) * 0.05 if limit_val else 0.1), 0.1, "0.1 unit"),
        )
        is_auto_buf = bool(is_aim and bound_dir not in expl_map.get(prop_key, {}))
        constraints.append({
            "label": label,
            "prop_label": prop_label or CUSTOM_RULE_CATALOG.get(prop_key, {}).get("label") or label,
            "key": row_id,
            "prop_key": prop_key,
            "bound_dir": bound_dir,
            "limit_val": limit_val,
            "limit": single_str if is_aim else scale_note,
            "aim_limit_str": single_str,
            "hard_limit_str": hard_bound_map.get((prop_key, bound_dir), ""),
            "coeffs": clean_c,
            "weights": weights,
            "d_idx_d_unit": max(1e-9, float(d_idx_d_unit)),
            "tol_unit": tol_u,
            "step_unit": step_u,
            "step_label": step_lbl,
            "is_soft": bool(is_soft),
            "is_aim": bool(is_aim),
            "is_auto_buffer": is_auto_buf,
        })

    def emit_rule(rule: dict, *, is_aim: bool = False):
        rk = rule["key"]
        if rk in SEDIMENT_LABELS:
            return  # A weighted loading is not a model of finished blend sediment.
        is_soft = is_aim or (rk in soft_set)
        lim_txt = _format_limit(rule)
        tag = " (Aim)" if is_aim else ""

        if rk == "density_api":
            max_d = float(rule["max_density"])
            if abs(shrink_pct) > 1e-6 or abs(api_bias) > 1e-6:
                sg_pre_bias = sg60_from_dens15(max_d)
                eff_api_min = api_from_sg(sg_pre_bias) - api_bias
                sg_ceil = sg_from_api(eff_api_min) * vol_factor
                add_row(
                    f"Density max{tag}", "density_api", f"density_api{'_aim' if is_aim else ''}",
                    "max", max_d, [p["sg"] - sg_ceil for p in props], [1.0] * n, lim_txt,
                    d_idx_d_unit=1.0 / 999.016, is_soft=is_soft, is_aim=is_aim,
                )
            else:
                add_row(
                    f"Density max{tag}", "density_api", f"density_api{'_aim' if is_aim else ''}",
                    "max", max_d, [p["dens15"] - max_d for p in props], [1.0] * n, lim_txt,
                    d_idx_d_unit=1.0, is_soft=is_soft, is_aim=is_aim,
                )
        elif rk == "api":
            if rule.get("min") is not None:
                eff_min = float(rule["min"]) - api_bias
                max_sg = sg_from_api(eff_min) * vol_factor
                d_sg = abs(sg_from_api(eff_min - 0.5) - sg_from_api(eff_min + 0.5))
                add_row(
                    f"API min{tag}", "api", f"api_min{'_aim' if is_aim else ''}",
                    "min", float(rule["min"]), [p["sg"] - max_sg for p in props], [1.0] * n, lim_txt,
                    d_idx_d_unit=d_sg, is_soft=is_soft, is_aim=is_aim,
                )
            if rule.get("max") is not None:
                eff_max = float(rule["max"]) - api_bias
                min_sg = sg_from_api(eff_max) * vol_factor
                d_sg = abs(sg_from_api(eff_max - 0.5) - sg_from_api(eff_max + 0.5))
                add_row(
                    f"API max{tag}", "api", f"api_max{'_aim' if is_aim else ''}",
                    "max", float(rule["max"]), [min_sg - p["sg"] for p in props], [1.0] * n, lim_txt,
                    d_idx_d_unit=d_sg, is_soft=is_soft, is_aim=is_aim,
                )
        elif rk == "density":
            for bdir in ("max", "min"):
                if rule.get(bdir) is None:
                    continue
                lim_d = float(rule[bdir])
                if abs(shrink_pct) > 1e-6 or abs(api_bias) > 1e-6:
                    sg_lim_b = sg60_from_dens15(lim_d)
                    sg_raw = sg_from_api(api_from_sg(sg_lim_b) - api_bias) * vol_factor
                    coeffs = [(p["sg"] - sg_raw) if bdir == "max" else (sg_raw - p["sg"]) for p in props]
                    d_u = 1.0 / 999.016
                else:
                    coeffs = [(p["dens15"] - lim_d) if bdir == "max" else (lim_d - p["dens15"]) for p in props]
                    d_u = 1.0
                add_row(
                    f"Density {bdir}{tag}", "density", f"density_{bdir}{'_aim' if is_aim else ''}",
                    bdir, lim_d, coeffs, [1.0] * n, lim_txt,
                    d_idx_d_unit=d_u, is_soft=is_soft, is_aim=is_aim,
                )
        elif rk in ("visc50", "visc40"):
            p_field = "visc50" if rk == "visc50" else "visc40_eff"
            v_lbl = "Viscosity @ 50°C" if rk == "visc50" else "Viscosity @ 40°C"
            v_b = visc_bias if rk == "visc50" else 0.0
            for bdir in ("max", "min"):
                if rule.get(bdir) is None:
                    continue
                raw_lim = float(rule[bdir])
                eff_lim = max(0.3, raw_lim - v_b)
                if cfg["visc_basis"] == "linear":
                    idx_lim = eff_lim
                    d_u = 1.0
                    coeffs = [
                        ((p[p_field] - idx_lim) if bdir == "max" else (idx_lim - p[p_field]))
                        if p[p_field] is not None else None
                        for p in props
                    ]
                    wts = [1.0 if p[p_field] is not None else 0.0 for p in props]
                elif cfg["visc_basis"] == "mass":
                    idx_lim = _d7152_index(eff_lim)
                    d_u = abs(_d7152_index(eff_lim + 1.0) - _d7152_index(max(0.3, eff_lim - 1.0))) / 2.0
                    coeffs = [
                        (p["sg"] * ((_d7152_index(p[p_field]) - idx_lim) if bdir == "max" else (idx_lim - _d7152_index(p[p_field]))))
                        if p[p_field] is not None else None
                        for p in props
                    ]
                    wts = [p["sg"] if p[p_field] is not None else 0.0 for p in props]
                else:
                    idx_lim = _vbi_from_cst(eff_lim)
                    d_u = abs(_vbi_from_cst(eff_lim + 1.0) - _vbi_from_cst(max(0.3, eff_lim - 1.0))) / 2.0
                    coeffs = [
                        ((_vbi_from_cst(p[p_field]) - idx_lim) if bdir == "max" else (idx_lim - _vbi_from_cst(p[p_field])))
                        if p[p_field] is not None else None
                        for p in props
                    ]
                    wts = [1.0 if p[p_field] is not None else 0.0 for p in props]
                add_row(
                    f"{v_lbl} {bdir}{tag}", rk, f"{rk}_{bdir}{'_aim' if is_aim else ''}",
                    bdir, raw_lim, coeffs, wts, lim_txt,
                    d_idx_d_unit=d_u, is_soft=is_soft, is_aim=is_aim,
                )
        elif rk == "flash":
            for bkey, bdir in (("min_c", "min"), ("max_c", "max")):
                if rule.get(bkey) is None:
                    continue
                lim_f = _c_to_f(rule[bkey])
                eff_f = lim_f - fl_bias
                m = "ethyl" if cfg["flash_method"] == "min" else cfg["flash_method"]
                f_exp = cfg.get("flash_exponent")
                idx_lim = flash_index(eff_f, m, f_exp)
                d_u = abs(flash_index(eff_f - 1.0, m, f_exp) - flash_index(eff_f + 1.0, m, f_exp)) / 2.0
                # Negative exponent: higher flash °F => smaller index
                coeffs = [
                    ((flash_index(p["flash_f"], m, f_exp) - idx_lim) if bdir == "min" else (idx_lim - flash_index(p["flash_f"], m, f_exp)))
                    if p["flash_f"] is not None else None
                    for p in props
                ]
                wts = [1.0 if p["flash_f"] is not None else 0.0 for p in props]
                add_row(
                    f"Flash point {bdir}{tag}", "flash", f"flash_{bdir}{'_aim' if is_aim else ''}",
                    bdir, round(lim_f, 1), coeffs, wts, lim_txt,
                    d_idx_d_unit=d_u, is_soft=is_soft, is_aim=is_aim,
                )
        elif rk == "pour":
            for bkey, bdir in (("max_c", "max"), ("min_c", "min")):
                if rule.get(bkey) is None:
                    continue
                lim_f = _c_to_f(rule[bkey])
                eff_f = lim_f - pr_bias
                m = "ethyl" if cfg["pour_method"] == "max" else cfg["pour_method"]
                p_exp = cfg.get("pour_exponent")
                idx_lim = pour_index(eff_f, m, p_exp)
                d_u = abs(pour_index(eff_f + 1.0, m, p_exp) - pour_index(eff_f - 1.0, m, p_exp)) / 2.0
                coeffs = [
                    ((pour_index(p["pour_f"], m, p_exp) - idx_lim) if bdir == "max" else (idx_lim - pour_index(p["pour_f"], m, p_exp)))
                    if p["pour_f"] is not None else None
                    for p in props
                ]
                wts = [1.0 if p["pour_f"] is not None else 0.0 for p in props]
                add_row(
                    f"Pour point {bdir}{tag}", "pour", f"pour_{bdir}{'_aim' if is_aim else ''}",
                    bdir, round(lim_f, 1), coeffs, wts, lim_txt,
                    d_idx_d_unit=d_u, is_soft=is_soft, is_aim=is_aim,
                )
        elif rk == "aniline":
            for bkey, bdir in (("min_c", "min"), ("max_c", "max")):
                if rule.get(bkey) is None:
                    continue
                lim_f = _c_to_f(rule[bkey])
                coeffs = [
                    ((lim_f - p["aniline_f"]) if bdir == "min" else (p["aniline_f"] - lim_f))
                    if p["aniline_f"] is not None else None
                    for p in props
                ]
                wts = [1.0 if p["aniline_f"] is not None else 0.0 for p in props]
                add_row(
                    f"Aniline point {bdir}{tag}", "aniline", f"aniline_{bdir}{'_aim' if is_aim else ''}",
                    bdir, round(lim_f, 1), coeffs, wts, lim_txt,
                    d_idx_d_unit=1.0, is_soft=is_soft, is_aim=is_aim,
                )
        elif rk in ("cloud", "cfpp"):
            cf_field = "cloud_f" if rk == "cloud" else "cfpp_f"
            cf_lbl = "Cloud point" if rk == "cloud" else "CFPP"
            for bkey, bdir in (("max_c", "max"), ("min_c", "min")):
                if rule.get(bkey) is None:
                    continue
                lim_f = _c_to_f(rule[bkey])
                idx_lim = pour_index(lim_f, "ethyl")
                d_u = abs(pour_index(lim_f + 1.0, "ethyl") - pour_index(lim_f - 1.0, "ethyl")) / 2.0
                coeffs = [
                    ((pour_index(p[cf_field], "ethyl") - idx_lim) if bdir == "max" else (idx_lim - pour_index(p[cf_field], "ethyl")))
                    if p[cf_field] is not None else None
                    for p in props
                ]
                wts = [1.0 if p[cf_field] is not None else 0.0 for p in props]
                add_row(
                    f"{cf_lbl} {bdir}{tag}", rk, f"{rk}_{bdir}{'_aim' if is_aim else ''}",
                    bdir, round(lim_f, 1), coeffs, wts, lim_txt,
                    d_idx_d_unit=d_u, is_soft=is_soft, is_aim=is_aim,
                )
        elif rk == "ccai":
            stream_ccais = [
                calc_ccai(p["dens15"], p["visc50"]) if p["visc50"] is not None else None
                for p in props
            ]
            if not any(v is not None for v in stream_ccais):
                return
            # Defect-correct linear CCAI model around `r_vols` so SLP matches ISO 8217 CCAI exactly
            offset = 0.0
            act_v = [(i, r_vols[i]) for i in range(n) if r_vols[i] > 1e-6 and stream_ccais[i] is not None]
            if act_v:
                v_sum = sum(v for _, v in act_v)
                lin_ccai = sum(v * stream_ccais[i] for i, v in act_v) / v_sum
                tot_m = sum(r_vols[i] * props[i]["sg"] for i in range(n) if r_vols[i] > 1e-6)
                tot_g = sum(r_vols[i] for i in range(n) if r_vols[i] > 1e-6) or 1.0
                b_sg_r = tot_m / max(1e-3, tot_g * vol_factor)
                if abs(api_bias) > 1e-6:
                    b_sg_r = sg_from_api(api_from_sg(b_sg_r) + api_bias)
                b_dens_r = dens15_from_sg60(b_sg_r) if (abs(shrink_pct) > 1e-6 or abs(api_bias) > 1e-6) else (
                    sum(r_vols[i] * props[i]["dens15"] for i in range(n) if r_vols[i] > 1e-6) / tot_g
                )
                b_v50_r = blend_viscosity(((v, props[i]["sg"], props[i]["visc50"]) for i, v in act_v),
                                         cfg["visc_basis"])
                b_v50_r = max(0.3, b_v50_r + visc_bias)
                offset = calc_ccai(b_dens_r, b_v50_r) - lin_ccai
            for bdir in ("max", "min"):
                if rule.get(bdir) is None:
                    continue
                lim_c = float(rule[bdir])
                coeffs = [
                    (((sc + offset) - lim_c) if bdir == "max" else (lim_c - (sc + offset)))
                    if sc is not None else None
                    for sc in stream_ccais
                ]
                wts = [1.0 if sc is not None else 0.0 for sc in stream_ccais]
                add_row(
                    f"CCAI {bdir}{tag}", "ccai", f"ccai_{bdir}{'_aim' if is_aim else ''}",
                    bdir, lim_c, coeffs, wts, lim_txt,
                    d_idx_d_unit=1.0, is_soft=is_soft, is_aim=is_aim,
                )
        elif rk in ("water", "bsw", "cetane_index", "cetane_number", "lubricity", "oxidation_stability", "oxidation_stability_h"):
            for bdir in ("max", "min"):
                if rule.get(bdir) is None:
                    continue
                lim_w = float(rule[bdir])
                coeffs: list[float | None] = []
                wts: list[float] = []
                has_known = any(_reading_num(p["norm"], rk, cfg["censored_mode"]) is not None for p in props)
                if not has_known:
                    continue
                for p in props:
                    rv = _reading_num(p["norm"], rk, cfg["censored_mode"])
                    if rv is None and eff_missing == "zero_trace" and rk in ("water", "bsw"):
                        rv = 0.0
                    if rv is not None:
                        coeffs.append((rv - lim_w) if bdir == "max" else (lim_w - rv))
                        wts.append(1.0)
                    else:
                        coeffs.append(None)
                        wts.append(0.0)
                add_row(
                    f"{rule['label']} {bdir}{tag}", rk, f"{rk}_{bdir}{'_aim' if is_aim else ''}",
                    bdir, lim_w, coeffs, wts, lim_txt,
                    d_idx_d_unit=1.0, is_soft=is_soft, is_aim=is_aim,
                )
        else:
            # Gravimetric concentration targets (sediment excluded above).
            has_known = any(_reading_num(p["norm"], rk, cfg["censored_mode"]) is not None for p in props)
            if not has_known:
                return
            has_bio_fame_lp = rk == "fame" and any(
                (_reading_num(p["norm"], "fame", cfg["censored_mode"]) or 0.0) > 0.5 for p in props
            )
            for bdir in ("max", "min"):
                if rule.get(bdir) is None:
                    continue
                raw_lim = float(rule[bdir])
                eff_lim = raw_lim - (s_bias if rk == "sulfur" else 0.0)
                coeffs = []
                wts = []
                for p in props:
                    rv = _reading_num(p["norm"], rk, cfg["censored_mode"])
                    if rv is None and ((eff_missing == "zero_trace" and rk in _ZERO_TRACE_SPEC_KEYS) or has_bio_fame_lp):
                        rv = 0.0
                    if rv is not None:
                        coeffs.append(p["sg"] * ((rv - eff_lim) if bdir == "max" else (eff_lim - rv)))
                        wts.append(p["sg"])
                    else:
                        coeffs.append(None)
                        wts.append(0.0)
                add_row(
                    f"{rule['label']} {bdir}{tag}", rk, f"{rk}_{bdir}{'_aim' if is_aim else ''}",
                    bdir, raw_lim, coeffs, wts, lim_txt,
                    d_idx_d_unit=1.0, is_soft=is_soft, is_aim=is_aim,
                )

    for rule in profile.get("rules", []):
        emit_rule(rule, is_aim=False)

    # ISO 8217 Clause 5.1/6.9 FAME de minimis & Clause 5.3/6.17 Organic Chlorides constraints when present on streams
    if profile.get("fame_max_pct") is not None and not any(r["key"] == "fame" for r in profile.get("rules", [])):
        if any(_reading_num(p["norm"], "fame", cfg["censored_mode"]) is not None for p in props):
            emit_rule({
                "key": "fame", "label": "FAME Content", "unit": "wt%",
                "max": float(profile["fame_max_pct"]), "short": "FAME",
            }, is_aim=False)
    if profile.get("check_organic_chlorides") and not any(r["key"] == "organic_chlorides" for r in profile.get("rules", [])):
        if any(_reading_num(p["norm"], "organic_chlorides", cfg["censored_mode"]) is not None for p in props):
            emit_rule({
                "key": "organic_chlorides", "label": "Organic Chlorides (EN 14077)", "unit": "mg/kg",
                "max": 50.0, "short": "Org Cl",
            }, is_aim=False)

    aims_clean = _clean_spec_aims(spec_aims)
    if aims_clean:
        aim_prof = build_effective_profile("CUSTOM", aims_clean)
        for a_rule in aim_prof.get("rules", []):
            emit_rule(a_rule, is_aim=True)

    return constraints


def _classify_target_grade(
    profile: dict,
    spec_profile: str | None,
    receiving_tank: dict | None,
    components: list[dict],
    props: list[dict],
    censored_mode: str,
) -> str | None:
    """Classify target blend as 'LSFO' (<= 0.55% S) or 'HSFO' (> 0.55% S) for pricing-aware grade economics."""
    s_rule = next((r for r in profile.get("rules", []) if r.get("key") == "sulfur" and r.get("max") is not None), None)
    if s_rule is not None:
        return "LSFO" if float(s_rule["max"]) <= 0.55 else "HSFO"
    rt_grade = str((receiving_tank or {}).get("grade") or "").upper()
    if "HSFO" in rt_grade:
        return "HSFO"
    if any(tok in rt_grade for tok in ("LSFO", "VLSFO", "ULSFO", "MF05", "MF 0.5")):
        return "LSFO"
    sp = str(spec_profile or "").upper()
    if "HSFO" in sp or (sp.startswith("ISO24_") and sp.endswith("H")):
        return "HSFO"
    if any(tok in sp for tok in ("MF_05", "LSFO", "VLSFO", "ULSFO", "_05", "_01", "ISO24_RF", "ISO24_DM", "ISO24_DF")):
        return "LSFO"
    for c, p in zip(components, props):
        if str(c.get("source_kind") or "").upper() == "HEEL":
            sv = _reading_num(p["norm"], "sulfur", censored_mode)
            if sv is not None:
                return "LSFO" if sv <= 0.55 else "HSFO"
    return None


def _classify_stream_grade(comp: dict, prop: dict, censored_mode: str) -> str | None:
    """Classify a blend stream as 'HSFO' (> 0.55% S) or 'LSFO' (<= 0.55% S) from COA sulfur, else grade/label."""
    sv = _reading_num(prop["norm"], "sulfur", censored_mode)
    if sv is not None:
        return "HSFO" if sv > 0.55 else "LSFO"
    txt = f"{comp.get('grade') or ''} {comp.get('label') or ''}".upper()
    if "HSFO" in txt:
        return "HSFO"
    if any(tok in txt for tok in ("LSFO", "VLSFO", "ULSFO", "MGO", "ULSD")):
        return "LSFO"
    return None


def optimize_blend(
    components: list[dict],
    *,
    objective: str = "min_cost",
    volume_mode: str | None = None,
    target_total_bbl: float | None = None,
    min_total_bbl: float | None = None,
    max_total_bbl: float | None = None,
    whole_railcars: bool = True,
    min_active_bbl: float | None = None,
    max_active_streams: int | None = None,
    prefer_fewer_streams: bool = True,
    min_stream_share: float = 0.03,
    grade_economics: bool = True,
    price_basis: str = "bbl",
    sell_price_per_bbl: float | None = None,
    sell_price_per_mt: float | None = None,
    unpriced_mode: str = "zero",
    conserve_indices: list[int] | None = None,
    burn_indices: list[int] | None = None,
    custom_weights: list[float] | None = None,
    giveaway_spec: str | None = None,
    headroom_pct: float | None = 4.0,
    spec_aims: dict | None = None,
    soft_specs: list[str] | None = None,
    missing_spec_policy: str | None = None,
    model_config: dict | None = None,
    spec_profile: str | None = "USGC_MF_05",
    custom_limits: dict | None = None,
    receiving_tank: dict | None = None,
    blend_mode: str = "in_tank",
    forbid_h2s_scavenger: bool = False,
    delivery_temp_f: float | None = None,
    econ_sliders: dict | None = None,
) -> dict:
    """First-principles fuel oil blend optimizer with exact physics parity, zero arbitrary defaults,
    cardinality & semi-continuous transfer floors, discrete railcar B&B, shadow prices, and normalized slack recovery.

    Supported `objective` values:
      - 'min_change': Closest to current recipe (minimizes sum |V_i - V_cur| to fix off-spec blends cleanly).
      - 'min_cost': Minimize blend cost ($/bbl or $/MT, zero fake proxy prices unless unpriced_mode='proxy').
      - 'max_margin': Maximize net blend profit (Sell - Cost) accounting for shrinkage & density.
      - 'stream_priority': Conserve (`conserve_indices`) and/or burn (`burn_indices`) specific operator-chosen streams.
      - 'max_volume': Maximize total on-spec blend volume within tank safe fill and stream caps.
      - 'min_volume': Minimize total blend volume around pinned/minimum streams (distressed parcel blend-off calculator).
      - 'min_giveaway' / 'min_sulfur_giveaway': Minimize quality giveaway on `giveaway_spec` (default 'sulfur').
      - 'custom_weights': Optimize explicit per-barrel weights (`custom_weights`).
      - Legacy aliases: 'min_cutter', 'max_heavy'.
    """
    n = len(components)
    if n == 0:
        raise ValueError("Add at least one blend stream (or enable Shore Tank Pool) before optimizing")

    cfg = clean_model_config(model_config)
    profile = build_effective_profile(spec_profile, custom_limits)
    props = [
        _extract_stream_props(
            c.get("specs") or c.get("specs_snapshot") or [],
            cfg["censored_mode"],
            walther_slope=cfg["walther_slope"],
        )
        for c in components
    ]
    cur_vols = [
        0.0 if c.get("_is_candidate") else resolve_component_bbl(c, p, target_total_bbl)
        for c, p in zip(components, props)
    ]
    cur_sum = sum(cur_vols)
    obj = (objective or "min_change").strip().lower()
    if obj == "min_sulfur_giveaway":
        obj = "min_giveaway"
        giveaway_spec = giveaway_spec or "sulfur"

    # 1. Resolve Total Volume Mode transparently (no hidden 50,000 bbl or ±20% magic numbers)
    tank_cap = (
        float(receiving_tank["gross_safe_fill"])
        if (receiving_tank and receiving_tank.get("gross_safe_fill") and blend_mode != "what_if")
        else None
    )
    vmode = (volume_mode or "").strip().lower()
    if vmode not in ("exact", "range", "free"):
        if target_total_bbl not in (None, "") and float(target_total_bbl) > 0:
            vmode = "exact"
        elif min_total_bbl not in (None, "") or max_total_bbl not in (None, ""):
            vmode = "range"
        elif obj in ("max_volume", "min_volume", "max_margin"):
            vmode = "free"
        else:
            vmode = "exact"

    t_exact: float | None = None
    lo_tot: float | None = None
    hi_tot: float | None = None
    if vmode == "exact":
        raw_t = float(target_total_bbl) if (target_total_bbl not in (None, "") and float(target_total_bbl) > 0) else cur_sum
        if raw_t <= 0:
            raise ValueError("Set a Target Volume (> 0 bbl) or switch Volume Mode to Range / Free before optimizing.")
        t_exact = min(raw_t, tank_cap) if tank_cap is not None else raw_t
    elif vmode == "range":
        lo_tot = float(min_total_bbl) if min_total_bbl not in (None, "") and float(min_total_bbl) >= 0 else 0.0
        hi_tot = float(max_total_bbl) if max_total_bbl not in (None, "") and float(max_total_bbl) > 0 else tank_cap
        if tank_cap is not None:
            hi_tot = min(hi_tot, tank_cap) if hi_tot is not None else tank_cap
        if hi_tot is not None and hi_tot < lo_tot - 1e-6:
            raise ValueError(f"Minimum total volume ({lo_tot:,.0f} bbl) exceeds maximum cap ({hi_tot:,.0f} bbl).")
    else:  # 'free'
        fixed_floor = sum(cur_vols[i] for i, c in enumerate(components) if c.get("is_fixed") or c.get("source_kind") == "HEEL")
        lo_tot = max(fixed_floor, 1.0)
        hi_tot = tank_cap

    # 2. Per-stream bounds + conservative min-flash / max-pour pruning
    base_bounds: list[tuple[float, float | None]] = []
    for i, c in enumerate(components):
        if c.get("is_fixed"):
            v_fix = max(0.0, cur_vols[i])
            base_bounds.append((v_fix, v_fix))
        else:
            lo_v = float(c["min_bbl"]) if c.get("min_bbl") not in (None, "") else 0.0
            hi_v = float(c["max_bbl"]) if c.get("max_bbl") not in (None, "") else tank_cap
            if hi_v is not None and tank_cap is not None:
                hi_v = min(hi_v, tank_cap)
            base_bounds.append((max(0.0, lo_v), hi_v))

    soft_set = set(soft_specs or ())
    e_sliders = _clean_econ_sliders(econ_sliders)
    if forbid_h2s_scavenger:
        for i, c in enumerate(components):
            scav = bool(c.get("h2s_scavenger_treated")) or ("SCAVENGER" in str(c.get("label") or "").upper())
            if scav and not c.get("is_fixed") and base_bounds[i][0] <= 0.0 and str(c.get("source_kind") or "").upper() != "HEEL":
                base_bounds[i] = (0.0, 0.0)
    p_headroom = _clean_float(headroom_pct, 4.0, 0.0, 25.0)
    explicit_aims = _clean_spec_aims(spec_aims)
    eff_aims = compute_headroom_aims(profile, headroom_pct=p_headroom, spec_aims=explicit_aims)
    if cfg["flash_method"] == "min" and "flash" not in soft_set:
        fl_rule = next((r for r in profile.get("rules", []) if r["key"] == "flash" and r.get("min_c") is not None), None)
        if fl_rule:
            min_f = _c_to_f(fl_rule["min_c"]) - float(cfg.get("flash_bias_f") or 0.0)
            valid_any = any(
                (props[i]["flash_f"] is None or props[i]["flash_f"] >= min_f - 1e-6)
                for i in range(n)
            )
            if valid_any:
                for i, c in enumerate(components):
                    if not c.get("is_fixed") and base_bounds[i][0] <= 0.0 and props[i]["flash_f"] is not None and props[i]["flash_f"] < min_f - 1e-6:
                        base_bounds[i] = (0.0, 0.0)

    if cfg["pour_method"] == "max" and "pour" not in soft_set:
        pr_rule = next((r for r in profile.get("rules", []) if r["key"] == "pour" and r.get("max_c") is not None), None)
        if pr_rule:
            max_f = _c_to_f(pr_rule["max_c"]) - float(cfg.get("pour_bias_f") or 0.0)
            valid_any = any(
                (props[i]["pour_f"] is None or props[i]["pour_f"] <= max_f + 1e-6)
                for i in range(n)
            )
            if valid_any:
                for i, c in enumerate(components):
                    if not c.get("is_fixed") and base_bounds[i][0] <= 0.0 and props[i]["pour_f"] is not None and props[i]["pour_f"] > max_f + 1e-6:
                        base_bounds[i] = (0.0, 0.0)

    # Validate volume feasibility of stream bounds up front for clear error messages
    sum_lo = sum(b[0] for b in base_bounds)
    req_ceil = t_exact if t_exact is not None else hi_tot
    if req_ceil is not None and sum_lo > req_ceil + 1e-3:
        raise ValueError(
            f"Pinned / minimum stream volumes total {sum_lo:,.0f} bbl, exceeding the blend ceiling ({req_ceil:,.0f} bbl). "
            "Unpin a stream or raise Target Volume."
        )
    if all(b[1] is not None for b in base_bounds):
        sum_hi = sum(float(b[1]) for b in base_bounds if b[1] is not None)
        req_floor = t_exact if t_exact is not None else (lo_tot or 0.0)
        if sum_hi < req_floor - 1e-3:
            raise ValueError(
                f"Maximum available stream barrels total {sum_hi:,.0f} bbl, short of the {req_floor:,.0f} bbl target. "
                "Add another tank/parcel, enable Shore Tank Pool, or lower Target Volume."
            )

    # Check cardinality compatibility with pinned non-heel streams
    max_k = int(max_active_streams) if (max_active_streams not in (None, "", 0) and int(max_active_streams) > 0) else None
    pinned_non_heel = [
        i for i, c in enumerate(components)
        if c.get("source_kind") != "HEEL" and base_bounds[i][0] > 1e-3
    ]
    if max_k is not None and len(pinned_non_heel) > max_k:
        raise ValueError(
            f"You have {len(pinned_non_heel)} non-heel streams pinned/floored (> 0 bbl), which exceeds Max Active Streams ({max_k})."
        )

    min_if_used = max(0.0, float(min_active_bbl or 0.0))

    # 3. Build Objective Vector (zero hidden proxy formulas unless legacy `unpriced_mode='proxy'`)
    p_basis = (price_basis or "bbl").strip().lower()
    missing_cost_streams: list[str] = []
    shrink_ref = _estimate_shrinkage_pct(props, cur_vols if cur_sum > 0 else [1.0] * n, cfg)
    vol_factor_ref = max(0.5, 1.0 - shrink_ref / 100.0)

    def stream_cost_per_bbl(idx: int) -> float:
        comp = components[idx]
        p = props[idx]
        raw_c = comp.get("cost_per_bbl")
        if p_basis == "mt" and comp.get("cost_per_mt") not in (None, ""):
            api_cl = max(API_MIN, min(API_MAX, float(p["api"])))
            return float(comp["cost_per_mt"]) / bbl_per_mt(api_cl)
        if raw_c not in (None, ""):
            val = float(raw_c)
            if p_basis == "mt":
                api_cl = max(API_MIN, min(API_MAX, float(p["api"])))
                return val / bbl_per_mt(api_cl)
            return val
        if not comp.get("is_fixed") and comp.get("source_kind") != "HEEL":
            missing_cost_streams.append(comp.get("label") or f"Stream {idx + 1}")
        if unpriced_mode == "proxy":
            s_val = _reading_num(p["norm"], "sulfur", cfg["censored_mode"]) or 1.0
            return 80.0 - 5.0 * s_val + 0.4 * p["api"]
        return 0.0

    c_vec: list[float] = [0.0] * n
    cons_set = set(int(i) for i in (conserve_indices or []) if 0 <= int(i) < n)
    burn_set = set(int(i) for i in (burn_indices or []) if 0 <= int(i) < n)

    if obj == "min_change":
        c_vec = [0.0] * n
    elif obj == "min_cost":
        c_vec = [stream_cost_per_bbl(i) for i in range(n)]
    elif obj == "max_margin":
        for i in range(n):
            c_bbl = stream_cost_per_bbl(i)
            api_cl = max(API_MIN, min(API_MAX, float(props[i]["api"])))
            if p_basis == "mt" and sell_price_per_mt not in (None, ""):
                rev_bbl = float(sell_price_per_mt) / bbl_per_mt(api_cl)
            elif sell_price_per_bbl not in (None, ""):
                rev_bbl = (
                    (float(sell_price_per_bbl) / bbl_per_mt(api_cl))
                    if p_basis == "mt"
                    else float(sell_price_per_bbl) * vol_factor_ref
                )
            else:
                rev_bbl = 0.0
            c_vec[i] = -(rev_bbl - c_bbl)
    elif obj == "stream_priority":
        for i in range(n):
            if i in cons_set:
                c_vec[i] = 1.0
            elif i in burn_set:
                c_vec[i] = -1.0
            else:
                c_vec[i] = 0.0
    elif obj == "custom_weights":
        cw = list(custom_weights or [])
        c_vec = [float(cw[i]) if i < len(cw) and cw[i] not in (None, "") else 0.0 for i in range(n)]
    elif obj == "max_volume":
        c_vec = [-1.0] * n
    elif obj == "min_volume":
        c_vec = [1.0] * n
    elif obj == "min_cutter":
        for i, p in enumerate(props):
            is_cutter = (p["visc50"] is not None and p["visc50"] < 40.0) or p["api"] >= 18.0
            c_vec[i] = 1.0 if is_cutter else 0.01
    elif obj == "max_heavy":
        for i, p in enumerate(props):
            s_val = _reading_num(p["norm"], "sulfur", cfg["censored_mode"]) or 0.5
            is_heavy = (p["visc50"] is not None and p["visc50"] > 150.0) or p["api"] <= 13.0 or s_val > 0.8
            c_vec[i] = -1.0 if is_heavy else 0.05
    elif obj == "min_giveaway":
        g_key = (giveaway_spec or "sulfur").strip().lower()
        if g_key in SEDIMENT_LABELS:
            raise ValueError("Sediment giveaway cannot be optimized from component results; choose another target.")
        init_cons = _build_linear_spec_constraints(
            props,
            profile,
            cfg,
            ref_vols=cur_vols,
            spec_aims=eff_aims,
            explicit_aims=explicit_aims,
            soft_specs=soft_set,
            missing_policy=missing_spec_policy,
        )
        g_row = next((sc for sc in init_cons if sc["prop_key"] == g_key and not sc["is_aim"]), None)
        if g_row is None and g_key == "api":
            g_row = next((sc for sc in init_cons if sc["prop_key"] == "density_api" and not sc["is_aim"]), None)
        if g_row is not None:
            # `coeffs` satisfies `coeffs^T V <= 0` at limit; minimizing `-coeffs^T V` drives blend right up to the buffered aim
            # (Tier-3 soft aim penalty is >= 50x per tol_unit vs <= 1x giveaway reward, while hard limit stays strictly enforced).
            scale_g = max(
                1e-9,
                g_row["tol_unit"] * g_row["d_idx_d_unit"],
                max(abs(x) for x in g_row["coeffs"]),
            )
            c_vec = [-x / scale_g for x in g_row["coeffs"]]
        else:
            # Fallback if spec has no active rule: maximize sulfur/visc/density or minimize API/flash
            available_visc = [p["visc50"] for p in props if p["visc50"] is not None] if g_key == "visc50" else []
            if g_key == "visc50" and not available_visc:
                raise ValueError("Viscosity giveaway needs a temperature-qualified component reading.")
            for i, p in enumerate(props):
                if g_key == "visc50":
                    v = p["visc50"]
                    if cfg["visc_basis"] == "mass":
                        # Without a limit, use the richest available stream as the
                        # reference for mass-index shortfall (not volume Refutas).
                        c_vec[i] = p["sg"] * (_d7152_index(max(available_visc)) -
                                              _d7152_index(v if v is not None else min(available_visc)))
                    elif v is not None:
                        c_vec[i] = -v if cfg["visc_basis"] == "linear" else -_vbi_from_cst(v)
                elif g_key == "api":
                    c_vec[i] = -p["sg"]
                else:
                    sv = _reading_num(p["norm"], g_key, cfg["censored_mode"]) or 0.0
                    c_vec[i] = -p["sg"] * sv

    # 3b. Sulfur Grade Economics (Pricing-Aware: prefer upgrading HSFO -> LSFO, avoid downgrading LSFO -> HSFO)
    target_grade = _classify_target_grade(profile, spec_profile, receiving_tank, components, props, cfg["censored_mode"])
    stream_grades = [_classify_stream_grade(components[i], props[i], cfg["censored_mode"]) for i in range(n)]
    has_real_price = [
        (components[i].get("cost_per_bbl") not in (None, ""))
        or (p_basis == "mt" and components[i].get("cost_per_mt") not in (None, ""))
        for i in range(n)
    ]
    any_real_price = any(has_real_price)
    base_obj_mag = max(1.0, max((abs(v) for v in c_vec), default=1.0))

    if grade_economics and target_grade in ("LSFO", "HSFO"):
        priced_vals = [abs(c_vec[i]) for i in range(n) if has_real_price[i]]
        max_priced = max(priced_vals) if priced_vals else 0.0
        for i in range(n):
            if components[i].get("is_fixed") or str(components[i].get("source_kind") or "").upper() == "HEEL":
                continue
            sg_lbl = stream_grades[i]
            if sg_lbl is None:
                continue

            if target_grade == "HSFO" and sg_lbl == "LSFO":
                # Avoid downgrading expensive LSFO into an HSFO blend unless physically required or explicitly priced/burned
                if obj in ("min_cost", "max_margin"):
                    if not has_real_price[i]:
                        c_vec[i] += max(20.0, max_priced * 1.25)
                    else:
                        c_vec[i] += 1e-3  # tie-breaker only; respect explicit user prices
                elif obj == "min_change":
                    c_vec[i] += 2.5
                elif obj == "max_volume":
                    c_vec[i] += 1.15  # -1.0 + 1.15 = +0.15 -> never pad HSFO volume with LSFO, only use min needed
                elif obj == "min_volume":
                    c_vec[i] += 0.50
                elif obj == "min_giveaway":
                    c_vec[i] += 0.35 * base_obj_mag
                elif obj == "stream_priority":
                    if i not in burn_set:
                        c_vec[i] += 0.25 * base_obj_mag
                else:
                    c_vec[i] += 0.25 * base_obj_mag

            elif target_grade == "LSFO" and sg_lbl == "HSFO":
                # Prefer upgrading cheap HSFO barrels into an LSFO blend within spec & buffer limits
                if obj in ("min_cost", "max_margin"):
                    if not has_real_price[i]:
                        c_vec[i] -= 15.0
                    else:
                        c_vec[i] -= 1e-3  # tie-breaker only; respect explicit user prices
                elif obj == "min_change":
                    c_vec[i] -= 0.35
                elif obj == "max_volume":
                    c_vec[i] -= 0.25
                elif obj == "min_volume":
                    c_vec[i] -= 0.15
                elif obj == "min_giveaway":
                    c_vec[i] -= 0.15 * base_obj_mag
                elif obj == "stream_priority":
                    if i not in cons_set:
                        c_vec[i] -= 0.20 * base_obj_mag
                else:
                    c_vec[i] -= 0.20 * base_obj_mag

    # 3c. Commercial Pricing Sliders (API $/bbl per °API & Flash discount below °F) for min_cost / max_margin
    econ_pen_rows: list[tuple[list[float], float]] = []
    flash_slider_priced = False
    if e_sliders and obj in ("min_cost", "max_margin"):
        api_basis = e_sliders.get("api_basis")
        api_rate = e_sliders.get("api_slider_per_deg")
        if api_basis is not None and api_rate is not None and abs(api_rate) > 1e-9:
            sg_b = sg_from_api(api_basis)
            d_sg = max(1e-6, abs(sg_from_api(api_basis - 0.5) - sg_from_api(api_basis + 0.5)))
            if e_sliders.get("api_slider_mode") == "penalty_only":
                # One-sided penalty below api_basis: u_api >= sum((sg_i - sg_b) * V_i)
                econ_pen_rows.append(([p["sg"] - sg_b for p in props], abs(api_rate) / d_sg))
            else:
                # Two-sided linear API slider directly into objective vector
                for i in range(n):
                    delta_rev = api_rate * (sg_b - props[i]["sg"]) / d_sg
                    c_vec[i] -= delta_rev
        fl_basis = e_sliders.get("flash_basis_f")
        fl_disc = e_sliders.get("flash_discount_per_f")
        if fl_basis is not None and fl_disc is not None and fl_disc > 1e-9:
            eff_fl = fl_basis - float(cfg.get("flash_bias_f") or 0.0)
            m_fl = "ethyl" if cfg["flash_method"] == "min" else cfg["flash_method"]
            idx_lim = flash_index(eff_fl, m_fl, cfg["flash_exponent"])
            d_idx = max(1e-9, abs(flash_index(eff_fl - 1.0, m_fl, cfg["flash_exponent"]) - flash_index(eff_fl + 1.0, m_fl, cfg["flash_exponent"])) / 2.0)
            fl_coeffs = [
                (flash_index(p["flash_f"], m_fl, cfg["flash_exponent"]) - idx_lim) if p["flash_f"] is not None else 0.0
                for p in props
            ]
            if any(abs(x) > 1e-12 for x in fl_coeffs):
                econ_pen_rows.append((fl_coeffs, abs(fl_disc) / d_idx))
                flash_slider_priced = True

    obj_mag = max(1.0, max((abs(v) for v in c_vec), default=1.0))

    # 4. Core Continuous Subproblem Solver (with L1 tie-breaker + Tiered Soft Aims/Slacks)
    def solve_subproblem(
        sub_bounds: list[tuple[float, float | None]],
        ref_v: list[float],
        *,
        allow_hard_relax: bool = False,
    ) -> dict:
        cons = _build_linear_spec_constraints(
            props,
            profile,
            cfg,
            ref_vols=ref_v,
            spec_aims=eff_aims,
            explicit_aims=explicit_aims,
            soft_specs=soft_set,
            missing_policy=missing_spec_policy,
        )
        hard_cons = [sc for sc in cons if not sc["is_soft"]]
        soft_cons = [
            sc for sc in cons
            if sc["is_soft"] and not (flash_slider_priced and sc["prop_key"] == "flash" and "flash" in soft_set)
        ]

        # Variables:
        #   0 .. n-1                  : V_i (stream volumes)
        #   n .. 3n-1                 : d_i^+, d_i^- >= 0 with V_i - d_i^+ + d_i^- = cur_vols[i]
        #   3n .. 3n+m_soft-1         : slacks for soft specs & aims
        #   3n+m_soft .. +m_econ-1    : one-sided economic slider shortfall variables (API / Flash discounts)
        #   (if allow_hard_relax)     : + m_hard slacks for hard specs
        m_soft = len(soft_cons)
        m_econ = len(econ_pen_rows)
        m_hard = len(hard_cons) if allow_hard_relax else 0
        tie_w = 1.0 if obj == "min_change" else (1e-5 * obj_mag)
        d_weights: list[float] = []
        for i in range(n):
            cand_mult = 1.25 if components[i].get("_is_candidate") else 1.0
            d_weights.extend([tie_w * cand_mult, tie_w * cand_mult])

        ref_tot = max(1000.0, t_exact or sum(ref_v) or 10000.0)

        def slack_penalty(sc: dict, tier_mult: float) -> float:
            w_avg = sum(sc["weights"]) / max(1, sum(1 for w in sc["weights"] if w > 0)) if any(w > 0 for w in sc["weights"]) else 1.0
            denom = max(1e-6, sc["tol_unit"] * sc["d_idx_d_unit"] * w_avg * ref_tot)
            return tier_mult * obj_mag * ref_tot / denom

        soft_penalties = [
            slack_penalty(sc, 50.0 if sc["is_aim"] else 1e4)
            for sc in soft_cons
        ]
        econ_penalties = [pen for _, pen in econ_pen_rows]
        hard_penalties = [slack_penalty(sc, 1e7) for sc in hard_cons] if allow_hard_relax else []

        c_ext = [*c_vec, *d_weights, *soft_penalties, *econ_penalties, *hard_penalties]
        n_aux = 2 * n + m_soft + m_econ + m_hard

        a_ub_lp: list[list[float]] = []
        b_ub_lp: list[float] = []

        # Hard spec constraints (first `len(hard_cons)` inequality rows!)
        for h_idx, sc in enumerate(hard_cons):
            aux = [0.0] * n_aux
            if allow_hard_relax:
                aux[2 * n + m_soft + m_econ + h_idx] = -1.0
            a_ub_lp.append([*sc["coeffs"], *aux])
            b_ub_lp.append(0.0)

        # Soft spec & aim constraints
        for s_idx, sc in enumerate(soft_cons):
            aux = [0.0] * n_aux
            aux[2 * n + s_idx] = -1.0
            a_ub_lp.append([*sc["coeffs"], *aux])
            b_ub_lp.append(0.0)

        # One-sided economic slider shortfall constraints: coeffs^T V - u_e <= 0
        for e_idx, (e_coeffs, _) in enumerate(econ_pen_rows):
            aux = [0.0] * n_aux
            aux[2 * n + m_soft + e_idx] = -1.0
            a_ub_lp.append([*e_coeffs, *aux])
            b_ub_lp.append(0.0)

        # Volume inequality constraints (if range / free)
        if t_exact is None:
            if lo_tot is not None and lo_tot > 0:
                a_ub_lp.append([*([-1.0] * n), *([0.0] * n_aux)])
                b_ub_lp.append(-lo_tot)
            if hi_tot is not None:
                a_ub_lp.append([*([1.0] * n), *([0.0] * n_aux)])
                b_ub_lp.append(hi_tot)

        a_eq_lp: list[list[float]] = []
        b_eq_lp: list[float] = []
        if t_exact is not None:
            a_eq_lp.append([*([1.0] * n), *([0.0] * n_aux)])
            b_eq_lp.append(t_exact)

        # L1 deviation equalities: V_i - d_i^+ + d_i^- = cur_vols[i]
        for i in range(n):
            row_eq = [0.0] * (n + n_aux)
            row_eq[i] = 1.0
            row_eq[n + 2 * i] = -1.0
            row_eq[n + 2 * i + 1] = 1.0
            a_eq_lp.append(row_eq)
            b_eq_lp.append(cur_vols[i])

        bounds_lp = [*sub_bounds, *((0.0, None) for _ in range(n_aux))]
        res = solve_linear_program(c_ext, a_ub_lp, b_ub_lp, a_eq_lp, b_eq_lp, bounds_lp)
        if res["status"] != "optimal" or res.get("x") is None:
            return {"status": res["status"], "x": None}

        x_all = res["x"]
        vols = [max(0.0, float(v)) for v in x_all[:n]]
        soft_slacks = x_all[3 * n : 3 * n + m_soft]
        econ_slacks = x_all[3 * n + m_soft : 3 * n + m_soft + m_econ]
        hard_slacks = x_all[3 * n + m_soft + m_econ :] if allow_hard_relax else []
        econ_pen_total = sum(p * s for p, s in zip(econ_penalties, econ_slacks))
        primary_fun = (
            sum(abs(vols[i] - cur_vols[i]) + c_vec[i] * vols[i] for i in range(n))
            if obj == "min_change"
            else sum(c_vec[i] * vols[i] for i in range(n)) + econ_pen_total
        )
        return {
            "status": "relaxed" if (allow_hard_relax and any(hs > 1e-5 for hs in hard_slacks)) else "optimal",
            "x": vols,
            "lp_fun": res["fun"],
            "primary_fun": primary_fun,
            "hard_cons": hard_cons,
            "soft_cons": soft_cons,
            "soft_slacks": soft_slacks,
            "soft_penalties": soft_penalties,
            "hard_slacks": hard_slacks,
            "dual_ub": res.get("dual_ub") or [],
            "dual_hi": (res.get("dual_hi") or [])[:n],
            "dual_lo": (res.get("dual_lo") or [])[:n],
            "bounds_used": sub_bounds,
        }

    def solve_with_slp(sub_bounds: list[tuple[float, float | None]]) -> dict:
        ref_v = list(cur_vols) if cur_sum > 1e-3 else [1000.0] * n
        s1 = solve_subproblem(sub_bounds, ref_v, allow_hard_relax=False)
        if s1.get("x") is None:
            return s1
        # Second SLP pass if non-linear CCAI or auto_shrinkage is present
        has_nl = bool(cfg.get("auto_shrinkage")) or any(r["key"] == "ccai" for r in profile.get("rules", []))
        if has_nl:
            s2 = solve_subproblem(sub_bounds, s1["x"], allow_hard_relax=False)
            if s2.get("x") is not None:
                return s2
        return s1

    # 5. Cardinality (`max_active_streams`) & Semi-Continuous Floor (`min_if_used`) Branch-and-Bound
    opt_candidates = [
        i for i, c in enumerate(components)
        if c.get("source_kind") != "HEEL" and not c.get("is_fixed") and base_bounds[i][0] <= 1e-6
    ]
    needs_combinatorial = (max_k is not None) or (min_if_used > 1e-6) or any(
        (c.get("min_if_used_bbl") or 0) > 1e-6 for c in components
    )

    def stream_floor_if_used(idx: int) -> float:
        c_fl = float(components[idx].get("min_if_used_bbl") or 0.0)
        return max(min_if_used, c_fl)

    best_sol = solve_with_slp(base_bounds)
    if best_sol.get("x") is not None and needs_combinatorial:
        x0 = best_sol["x"]
        active_non_heel = [i for i in range(n) if components[i].get("source_kind") != "HEEL" and x0[i] > 1e-3]
        floor_violations = [
            i for i in opt_candidates
            if 1e-3 < x0[i] < stream_floor_if_used(i) - 1e-3
        ]
        card_violated = max_k is not None and len(active_non_heel) > max_k
        if card_violated or floor_violations:
            # Depth-first / best-bound branch-and-bound over optional non-heel streams
            incumbent: dict | None = None
            nodes_visited = [0]

            def search_bnb(b_cur: list[tuple[float, float | None]], forced_on: set[int]):
                nonlocal incumbent
                if nodes_visited[0] >= 240:
                    return
                nodes_visited[0] += 1
                if max_k is not None and len(forced_on) + len(pinned_non_heel) > max_k:
                    return
                node_sol = solve_with_slp(b_cur)
                if node_sol.get("x") is None:
                    return
                if incumbent is not None and node_sol["lp_fun"] >= incumbent["lp_fun"] - 1e-7:
                    return
                xv = node_sol["x"]
                act_nh = [i for i in range(n) if components[i].get("source_kind") != "HEEL" and xv[i] > 1e-3]
                viol_fl = [
                    i for i in opt_candidates
                    if i not in forced_on and 1e-3 < xv[i] < stream_floor_if_used(i) - 1e-3
                ]
                if (max_k is None or len(act_nh) <= max_k) and not viol_fl:
                    incumbent = node_sol
                    return

                # Pick branching variable: either a floor-violating stream or smallest positive optional stream
                if viol_fl:
                    br_i = min(viol_fl, key=lambda idx: xv[idx])
                else:
                    free_pos = [i for i in opt_candidates if i not in forced_on and xv[i] > 1e-3]
                    if not free_pos:
                        return
                    br_i = min(free_pos, key=lambda idx: xv[idx])

                # Branch 1: turn stream OFF (V = 0) if cardinality exceeded or volume < half of floor; else ON first
                fl_req = max(1e-3, stream_floor_if_used(br_i))
                try_off_first = (max_k is not None and len(act_nh) > max_k) or (xv[br_i] < 0.5 * fl_req)

                def branch_off():
                    b_off = list(b_cur)
                    b_off[br_i] = (0.0, 0.0)
                    search_bnb(b_off, forced_on)

                def branch_on():
                    hi_b = b_cur[br_i][1]
                    if hi_b is not None and hi_b < fl_req - 1e-6:
                        return
                    b_on = list(b_cur)
                    b_on[br_i] = (max(b_cur[br_i][0], fl_req), hi_b)
                    search_bnb(b_on, {*forced_on, br_i})

                if try_off_first:
                    branch_off()
                    branch_on()
                else:
                    branch_on()
                    branch_off()

            search_bnb(base_bounds, set())
            if incumbent is not None:
                best_sol = incumbent
            else:
                best_sol = {"status": "infeasible", "x": None}

    # 5b. Stream-Parsimony & Micro-Sliver Consolidation Pass
    # When feasible without breaking hard specs (or materially degrading objective/aims), prefer fewer
    # non-heel streams and eliminate operational micro-slivers (default < 3% of blend volume).
    streams_consolidated = 0
    sliver_frac = max(0.0, min(0.15, float(min_stream_share or 0.0)))
    if best_sol.get("x") is not None and prefer_fewer_streams and len(opt_candidates) >= 1:
        baseline_sol = best_sol
        cur_sol = best_sol
        cur_bounds = list(best_sol["bounds_used"])
        tot_ref = max(1.0, sum(baseline_sol["x"]))

        hard_lim_map: dict[tuple[str, str], float] = {
            (sc["prop_key"], sc["bound_dir"]): float(sc["limit_val"])
            for sc in (baseline_sol.get("hard_cons") or [])
            if sc.get("limit_val") is not None
        }

        def _active_opt(sol: dict) -> list[int]:
            xv = sol["x"]
            return [i for i in opt_candidates if xv[i] > 1e-2]

        def _sliver_opt(sol: dict) -> list[int]:
            xv = sol["x"]
            tv = max(1.0, sum(xv))
            return [i for i in opt_candidates if 1e-2 < xv[i] and (xv[i] / tv) < sliver_frac]

        def _expl_soft_viol(sol: dict) -> float:
            xv = sol["x"]
            tv = max(1.0, sum(xv))
            total_v = 0.0
            for sc, ss in zip(sol.get("soft_cons") or [], sol.get("soft_slacks") or []):
                if sc.get("is_auto_buffer"):
                    continue
                w_tot = sum(w * v for w, v in zip(sc["weights"], xv)) or tv
                total_v += ss / max(1e-9, w_tot * sc["d_idx_d_unit"] * sc["tol_unit"])
            return total_v

        def _auto_buf_slacks(sol: dict) -> dict[tuple[str, str], tuple[float, float, float]]:
            xv = sol["x"]
            tv = max(1.0, sum(xv))
            out_m: dict[tuple[str, str], tuple[float, float, float]] = {}
            for sc, ss in zip(sol.get("soft_cons") or [], sol.get("soft_slacks") or []):
                if not sc.get("is_auto_buffer"):
                    continue
                w_tot = sum(w * v for w, v in zip(sc["weights"], xv)) or tv
                ss_u = ss / max(1e-9, w_tot * sc["d_idx_d_unit"])
                k_pair = (sc["prop_key"], sc["bound_dir"])
                h_lim = hard_lim_map.get(k_pair)
                a_lim = sc.get("limit_val")
                buf_w = abs(h_lim - float(a_lim)) if (h_lim is not None and a_lim is not None) else sc["tol_unit"]
                out_m[k_pair] = (ss_u, buf_w, sc["tol_unit"])
            return out_m

        def _per_stream_budget(is_sliver: bool) -> float:
            if obj in ("min_cost", "max_margin"):
                return (0.20 if is_sliver else 0.05) * tot_ref
            if obj in ("max_volume", "min_volume"):
                return (0.03 if is_sliver else 0.01) * tot_ref
            if obj == "min_change":
                return (0.06 if is_sliver else 0.02) * tot_ref
            return (0.04 if is_sliver else 0.015) * obj_mag * tot_ref

        base_act_cnt = len(_active_opt(baseline_sol))
        base_expl_soft = _expl_soft_viol(baseline_sol)
        base_auto_buf = _auto_buf_slacks(baseline_sol)
        accum_budget = 0.0

        for _ in range(len(opt_candidates)):
            cur_act = _active_opt(cur_sol)
            cur_sliv = set(_sliver_opt(cur_sol))
            if not cur_act or (len(cur_act) == 1 and not cur_sliv):
                break

            best_cand: dict | None = None
            best_score: tuple | None = None
            best_step_budget = 0.0

            for drop_i in cur_act:
                was_sliver = drop_i in cur_sliv
                b_try = list(cur_bounds)
                b_try[drop_i] = (0.0, 0.0)
                cand = solve_with_slp(b_try)
                if cand.get("x") is None or cand.get("status") != "optimal":
                    continue
                # Respect explicit user cardinality & semi-continuous transfer floors
                if needs_combinatorial:
                    cx = cand["x"]
                    c_act_nh = [i for i in range(n) if components[i].get("source_kind") != "HEEL" and cx[i] > 1e-3]
                    if max_k is not None and len(c_act_nh) > max_k:
                        continue
                    if any(1e-3 < cx[j] < stream_floor_if_used(j) - 1e-3 for j in opt_candidates):
                        continue

                cand_act = _active_opt(cand)
                cand_sliv = _sliver_opt(cand)
                strictly_fewer = len(cand_act) < len(cur_act)
                cleaner_swap = (len(cand_act) == len(cur_act)) and was_sliver and (len(cand_sliv) < len(cur_sliv))
                if not strictly_fewer and not cleaner_swap:
                    continue

                if _expl_soft_viol(cand) > base_expl_soft + 1e-3:
                    continue

                # Preserve full safety buffer for normal stream consolidation; for tiny <3% slivers allow
                # at most half of the auto-buffer width to flex rather than lining up a whole extra tank.
                cand_auto = _auto_buf_slacks(cand)
                buf_ok = True
                for k_pair, (c_ss, buf_w, tol_u) in cand_auto.items():
                    b_ss = base_auto_buf.get(k_pair, (0.0, buf_w, tol_u))[0]
                    max_extra = (0.5 * buf_w) if was_sliver else max(1e-4, 0.02 * tol_u)
                    if c_ss > b_ss + max_extra + 1e-6:
                        buf_ok = False
                        break
                if not buf_ok:
                    continue

                n_dropped = max(0, len(cur_act) - len(cand_act))
                step_budget = _per_stream_budget(was_sliver)
                if n_dropped > 1:
                    step_budget += (n_dropped - 1) * _per_stream_budget(False)

                if cand["primary_fun"] > baseline_sol["primary_fun"] + accum_budget + step_budget + 1e-6:
                    continue

                score = (
                    0 if was_sliver else 1,
                    len(cand_sliv),
                    len(cand_act),
                    cand["primary_fun"],
                )
                if best_score is None or score < best_score:
                    best_score = score
                    best_cand = cand
                    best_step_budget = step_budget

            if best_cand is None:
                break
            cur_sol = best_cand
            cur_bounds = list(best_cand["bounds_used"])
            accum_budget += best_step_budget

        streams_consolidated = max(0, base_act_cnt - len(_active_opt(cur_sol)))
        best_sol = cur_sol

    relaxed = False
    violated_notes: list[str] = []
    infeasibility_details: list[dict] = []

    if best_sol.get("x") is None:
        # Tiered Scale-Normalized Soft Relaxation to find closest physically achievable recipe + exact achievable bounds
        soft_try = solve_subproblem(base_bounds, cur_vols if cur_sum > 1e-3 else [1000.0] * n, allow_hard_relax=True)
        if soft_try.get("x") is None:
            raise ValueError(
                "Volume bounds conflict with the target blend size (check pinned streams, minimum transfer floor, and tank safe fill)."
            )
        relaxed = True
        best_sol = soft_try
        tot_soft_v = sum(best_sol["x"]) or 1.0
        for sc, hs in zip(best_sol["hard_cons"], best_sol["hard_slacks"]):
            if hs > 1e-4:
                # Compute exact physically achievable best value for this spec given stream & volume bounds
                ach_txt = ""
                a_ub_ach: list[list[float]] = []
                b_ub_ach: list[float] = []
                a_eq_ach: list[list[float]] = []
                b_eq_ach: list[float] = []
                if t_exact is not None:
                    a_eq_ach.append([1.0] * n)
                    b_eq_ach.append(t_exact)
                else:
                    ref_t = max(1.0, tot_soft_v)
                    a_eq_ach.append([1.0] * n)
                    b_eq_ach.append(ref_t)
                ach_lp = solve_linear_program(sc["coeffs"], a_ub_ach, b_ub_ach, a_eq_ach, b_eq_ach, base_bounds)
                best_ach_val = None
                if ach_lp.get("x") is not None:
                    tmp_comps = copy.deepcopy(components)
                    for idx_a, va in enumerate(ach_lp["x"]):
                        tmp_comps[idx_a]["volume_bbl"] = max(0.0, va)
                        tmp_comps[idx_a]["input_unit"] = "BBL"
                        tmp_comps[idx_a]["input_qty"] = max(0.0, va)
                    ach_pred = predict_blend(
                        tmp_comps, model_config=cfg, spec_profile=spec_profile, custom_limits=custom_limits, blend_mode=blend_mode
                    )
                    pk = "density" if sc["prop_key"] == "density_api" else (
                        "flash_f" if sc["prop_key"] == "flash" else ("pour_f" if sc["prop_key"] == "pour" else sc["prop_key"])
                    )
                    best_ach_val = ach_pred["headline"].get(pk)
                    if best_ach_val is not None:
                        ach_txt = f" — best achievable with current locks is {best_ach_val:g}"
                note_str = f"{sc['label']} ({sc['limit']}{ach_txt})"
                violated_notes.append(note_str)
                infeasibility_details.append({
                    "key": sc["prop_key"],
                    "label": sc["label"],
                    "limit": sc["limit"],
                    "best_achievable": best_ach_val,
                })

    sol_vols = list(best_sol["x"])

    # 6. Exact Discrete Lot / Railcar Re-Optimization (re-solves continuous tanks around integer lot counts)
    default_car = default_bbl_per_unit("CARS", None)
    lot_streams: list[tuple[int, float]] = []
    for i, c in enumerate(components):
        if c.get("is_fixed") or best_sol["bounds_used"][i][1] == 0.0:
            continue
        custom_lot = float(c["lot_bbl"]) if c.get("lot_bbl") not in (None, "", 0) and float(c["lot_bbl"]) > 0 else None
        is_rail = c.get("source_kind") == "RAIL" or str(c.get("input_unit") or "").upper() == "CARS"
        if custom_lot:
            lot_streams.append((i, custom_lot))
        elif whole_railcars and is_rail:
            car_sz = float(c.get("bbl_per_unit") or default_car)
            lot_streams.append((i, car_sz))

    if lot_streams and not relaxed:
        # Enumerate integer floor/ceil combinations for up to 3 discrete streams and re-solve continuous streams!
        active_lots = lot_streams[:3]
        choices_per_lot: list[list[float]] = []
        for idx_l, lot_sz in active_lots:
            lo_l, hi_l = best_sol["bounds_used"][idx_l]
            raw_n = sol_vols[idx_l] / lot_sz
            cands = sorted({max(0, math.floor(raw_n)), max(0, math.ceil(raw_n))})
            valid_v = [
                k * lot_sz for k in cands
                if k * lot_sz >= lo_l - 1e-6 and (hi_l is None or k * lot_sz <= hi_l + 1e-6)
            ]
            if not valid_v:
                valid_v = [sol_vols[idx_l]]
            choices_per_lot.append(valid_v)

        import itertools
        best_int_sol: dict | None = None
        for combo in itertools.product(*choices_per_lot):
            b_int = list(best_sol["bounds_used"])
            for (idx_l, _), v_fixed in zip(active_lots, combo):
                b_int[idx_l] = (v_fixed, v_fixed)
            cand_sol = solve_with_slp(b_int)
            if cand_sol.get("x") is not None:
                if best_int_sol is None or cand_sol["lp_fun"] < best_int_sol["lp_fun"] - 1e-7:
                    best_int_sol = cand_sol

        if best_int_sol is not None:
            best_sol = best_int_sol
            sol_vols = list(best_int_sol["x"])
        else:
            # Fallback to bounded nearest-car adjustment if strict integer LP had no exact tank slack
            delta_total = 0.0
            for idx_l, lot_sz in lot_streams:
                lo_l, hi_l = best_sol["bounds_used"][idx_l]
                rv = round(sol_vols[idx_l] / lot_sz) * lot_sz
                if hi_l is not None and rv > hi_l:
                    rv = math.floor(hi_l / lot_sz) * lot_sz
                if rv < lo_l:
                    rv = math.ceil(lo_l / lot_sz) * lot_sz
                delta_total += (rv - sol_vols[idx_l])
                sol_vols[idx_l] = rv
            lot_idx_set = {idx_l for idx_l, _ in lot_streams}
            if t_exact is not None and abs(delta_total) > 1e-3:
                flex_idxs = [
                    i for i in range(n)
                    if i not in lot_idx_set and not components[i].get("is_fixed") and components[i].get("source_kind") != "HEEL"
                ]
                if flex_idxs:
                    best_f = max(flex_idxs, key=lambda idx: sol_vols[idx])
                    lo_f, hi_f = best_sol["bounds_used"][best_f]
                    cand = sol_vols[best_f] - delta_total
                    if cand >= lo_f and (hi_f is None or cand <= hi_f):
                        sol_vols[best_f] = cand

    # 7. Format solved components & evaluate via `predict_blend` (Single Source of Truth)
    lot_map = dict(lot_streams)
    updated = copy.deepcopy(components)
    tot_solved = sum(sol_vols)
    for i, v in enumerate(sol_vols):
        unit = str(updated[i].get("input_unit") or "BBL").upper()
        updated[i]["volume_bbl"] = round(v, 2)
        if unit == "CARS":
            c_sz = lot_map.get(i, float(updated[i].get("bbl_per_unit") or default_car))
            updated[i]["input_qty"] = round(v / c_sz, 2)
        elif unit == "KB":
            updated[i]["input_qty"] = round(v / 1000.0, 3)
        elif unit == "MT":
            api_cl = max(API_MIN, min(API_MAX, float(props[i]["api"])))
            updated[i]["input_qty"] = round(v / bbl_per_mt(api_cl), 2)
        elif unit == "PCT" and tot_solved > 0:
            updated[i]["input_qty"] = round(100.0 * v / tot_solved, 2)
        else:
            updated[i]["input_unit"] = "BBL"
            updated[i]["input_qty"] = round(v, 2)

    pred = predict_blend(
        updated,
        model_config=cfg,
        spec_profile=spec_profile,
        custom_limits=custom_limits,
        blend_mode=blend_mode,
        target_total_bbl=t_exact,
        sell_price_per_bbl=sell_price_per_bbl,
        receiving_tank=receiving_tank,
        forbid_h2s_scavenger=forbid_h2s_scavenger,
        delivery_temp_f=delivery_temp_f,
        econ_sliders=e_sliders,
    )

    # 8. Extract Binding Constraints, Bottleneck Caps & Dual Shadow Values
    binding: list[str] = []
    bottlenecks: list[dict] = []
    tot_s = max(1.0, sum(sol_vols))
    hard_cons_used = best_sol.get("hard_cons") or []
    soft_cons_used = best_sol.get("soft_cons") or []
    soft_slacks_used = best_sol.get("soft_slacks") or []
    soft_pens_used = best_sol.get("soft_penalties") or []
    dual_ub_used = best_sol.get("dual_ub") or []
    dual_hi_used = best_sol.get("dual_hi") or []
    is_dollar_obj = obj in ("min_cost", "max_margin") and any_real_price
    bound_keys_seen: set[tuple[str, str]] = set()

    for idx_c, sc in enumerate(hard_cons_used):
        w_tot = sum(w * v for w, v in zip(sc["weights"], sol_vols)) or tot_s
        lhs_norm = sum(ci * vi for ci, vi in zip(sc["coeffs"], sol_vols)) / max(1.0, w_tot * sc["d_idx_d_unit"])
        if abs(lhs_norm) <= max(1e-3, sc["tol_unit"] * 0.05):
            binding.append(sc["label"])
            bound_keys_seen.add((sc["prop_key"], sc["bound_dir"]))
            d_val = dual_ub_used[idx_c] if idx_c < len(dual_ub_used) else 0.0
            # Marginal objective improvement for relaxing limit by `step_unit`
            delta_obj = d_val * w_tot * sc["d_idx_d_unit"] * sc["step_unit"]
            shadow_note = None
            if delta_obj > 1e-3:
                if is_dollar_obj:
                    per_bbl = delta_obj / tot_s
                    if per_bbl >= 0.005:
                        shadow_note = f"${per_bbl:.2f}/bbl per {sc['step_label']}"
                elif obj in ("max_volume", "min_volume", "min_change", "stream_priority"):
                    if delta_obj >= 10.0:
                        shadow_note = f"{delta_obj:,.0f} bbl per {sc['step_label']}"
            bottlenecks.append({
                "kind": "spec",
                "key": sc["prop_key"],
                "label": sc["label"],
                "limit": sc["limit"],
                "shadow": shadow_note,
            })

    for s_idx, sc in enumerate(soft_cons_used):
        ss = soft_slacks_used[s_idx] if s_idx < len(soft_slacks_used) else 0.0
        w_tot = sum(w * v for w, v in zip(sc["weights"], sol_vols)) or tot_s
        ss_units = ss / max(1e-9, w_tot * sc["d_idx_d_unit"])
        if ss_units > max(1e-4, sc["tol_unit"] * 0.01):
            continue
        lhs_norm = sum(ci * vi for ci, vi in zip(sc["coeffs"], sol_vols)) / max(1.0, w_tot * sc["d_idx_d_unit"])
        if abs(lhs_norm) <= max(1e-3, sc["tol_unit"] * 0.05) and (sc["prop_key"], sc["bound_dir"]) not in bound_keys_seen:
            binding.append(sc["label"])
            bound_keys_seen.add((sc["prop_key"], sc["bound_dir"]))
            ub_row_idx = len(hard_cons_used) + s_idx
            d_val = dual_ub_used[ub_row_idx] if ub_row_idx < len(dual_ub_used) else 0.0
            s_pen = soft_pens_used[s_idx] if s_idx < len(soft_pens_used) else float("inf")
            shadow_note = None
            if 0.0 < d_val < s_pen * 0.5:
                delta_obj = d_val * w_tot * sc["d_idx_d_unit"] * sc["step_unit"]
                if delta_obj > 1e-3:
                    if is_dollar_obj:
                        per_bbl = delta_obj / tot_s
                        if per_bbl >= 0.005:
                            shadow_note = f"${per_bbl:.2f}/bbl per {sc['step_label']}"
                    elif obj in ("max_volume", "min_volume", "min_change", "stream_priority"):
                        if delta_obj >= 10.0:
                            shadow_note = f"{delta_obj:,.0f} bbl per {sc['step_label']}"
            bottlenecks.append({
                "kind": "spec",
                "key": sc["prop_key"],
                "label": sc["label"],
                "limit": sc["limit"],
                "shadow": shadow_note,
            })

    for i, c in enumerate(components):
        if c.get("is_fixed") or c.get("_is_candidate") and sol_vols[i] <= 1e-3:
            continue
        lo_i, hi_i = best_sol["bounds_used"][i]
        if hi_i is not None and hi_i > 0 and abs(sol_vols[i] - hi_i) <= 1.0:
            d_hi = dual_hi_used[i] if i < len(dual_hi_used) else 0.0
            s_note = None
            if d_hi > 1e-3 and is_dollar_obj:
                s_note = f"${d_hi:.2f}/bbl marginal value"
            lbl_b = f"{c.get('label') or f'Stream {i + 1}'} cap ({hi_i:,.0f} bbl)"
            bottlenecks.append({
                "kind": "stream_cap",
                "stream_index": i,
                "label": lbl_b,
                "limit": f"≤ {hi_i:,.0f} bbl",
                "shadow": s_note,
            })

    soft_missed: list[str] = []
    buffer_flexed: list[str] = []
    for sc, ss in zip(soft_cons_used, soft_slacks_used):
        w_tot = sum(w * v for w, v in zip(sc["weights"], sol_vols)) or tot_s
        ss_units = ss / max(1e-9, w_tot * sc["d_idx_d_unit"])
        if ss_units > max(1e-4, sc["tol_unit"] * 0.01):
            if sc.get("is_auto_buffer") and sc.get("hard_limit_str"):
                short_lbl = CUSTOM_RULE_CATALOG.get(sc["prop_key"], {}).get("label") or sc["prop_label"]
                bf_item = f"{short_lbl} (aim {sc['aim_limit_str']}, hard {sc['hard_limit_str']})"
                buffer_flexed.append(bf_item)
                soft_missed.append(f"Buffer flexed: {bf_item}")
            else:
                soft_missed.append(f"{sc['label']} ({sc['limit']})")

    active_non_heel_final = sum(
        1 for i, v in enumerate(sol_vols)
        if components[i].get("source_kind") != "HEEL" and v > 1e-2
    )
    hsfo_in_lsfo_bbl = round(
        sum(
            sol_vols[i] for i in range(n)
            if target_grade == "LSFO"
            and stream_grades[i] == "HSFO"
            and str(components[i].get("source_kind") or "").upper() != "HEEL"
            and sol_vols[i] > 1e-2
        ),
        2,
    )
    lsfo_in_hsfo_bbl = round(
        sum(
            sol_vols[i] for i in range(n)
            if target_grade == "HSFO"
            and stream_grades[i] == "LSFO"
            and str(components[i].get("source_kind") or "").upper() != "HEEL"
            and sol_vols[i] > 1e-2
        ),
        2,
    )
    target_keys = {r["key"] for r in profile["rules"]} | set(explicit_aims)
    if obj == "min_giveaway" and (giveaway_spec or "").strip().lower() == "visc50":
        target_keys.add("visc50")
    sediment_targets = sorted(target_keys & SEDIMENT_LABELS.keys())
    vr = next((r for r in pred["predicted_specs"] if r["key"] == "visc50"), {})
    incomplete_visc = "visc50" in target_keys and (vr.get("coverage_volume_pct") or 0.) < 99.999999
    incomplete_visc40 = "visc40" in target_keys and (pred["coverage"].get("visc40") or 0.) < 99.999999
    unverified_specs = sediment_targets + (["visc50"] if incomplete_visc else []) + (["visc40"] if incomplete_visc40 else [])
    if relaxed:
        summary_msg = f"Infeasible to meet {', '.join(violated_notes)} — showing closest achievable recipe."
    elif unverified_specs:
        summary_msg = "Recipe optimized for the modeled targets."
    elif binding:
        summary_msg = f"Optimal recipe found ({', '.join(binding[:3])} at limit)."
    else:
        summary_msg = "Optimal recipe found within all specification limits."
    if sediment_targets:
        summary_msg += (f" Sediment target(s) {', '.join(sediment_targets)} unverified; "
                        "test a representative blend sample.")
    if incomplete_visc or incomplete_visc40:
        summary_msg += " Viscosity target unverified: not all active streams have a temperature-qualified viscosity."

    return {
        "engine_version": 2,
        "status": "relaxed" if relaxed else "unverified" if unverified_specs else "optimal",
        "solver_status": "relaxed" if relaxed else "optimal",
        "unverified_specs": unverified_specs,
        "objective": obj,
        "volume_mode": vmode,
        "headroom_pct": p_headroom,
        "effective_aims": eff_aims,
        "buffer_flexed": buffer_flexed,
        "active_streams": active_non_heel_final,
        "streams_consolidated": streams_consolidated,
        "target_grade": target_grade,
        "hsfo_in_lsfo_bbl": hsfo_in_lsfo_bbl,
        "lsfo_in_hsfo_bbl": lsfo_in_hsfo_bbl,
        "message": summary_msg,
        "violated_specs": violated_notes,
        "infeasibility_details": infeasibility_details,
        "soft_missed": soft_missed,
        "binding_specs": binding,
        "bottlenecks": bottlenecks,
        "missing_cost_streams": missing_cost_streams,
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
        *((key, label, "wt%", 4) for key, label in SEDIMENT_LABELS.items()),
        ("carbon", "MCR", "wt%", 2),
        ("water", "Water", "vol%", 2),
        ("vanadium", "Vanadium", "mg/kg", 1),
        ("ccai", "CCAI", "", 0),
    )
    out = []
    for key, label, unit, dp in compare_defs:
        if key in SEDIMENT_LABELS:
            pr, ar = p_norm.get(key), a_norm.get(key)
            # Only compare same-method point results for the whole blend. A partial
            # loading or a bound is not a calibration error against a cargo lab sample.
            pv = (pr["num"] if pr and pr["evidence"] == "baseline" and not pr["op"]
                  and pr["coverage_mass_pct"] == 100 else None)
            av = ar["num"] if ar and ar["evidence"] == "measured" and ar["coverage_mass_pct"] == 100 else None
        elif key == "visc50":
            pr, ar = p_norm.get(key), a_norm.get(key)
            # A translated/assumed value is not a measured backcast reference.
            pct = pr.get("coverage_volume_pct", 100) if pr else None
            pv = pr["num"] if pr and not pr["op"] and isinstance(pct, (int, float)) and pct >= 99.999999 else None
            av = ar["num"] if ar and not ar["op"] and ar["evidence"] == "measured" else None
        elif key == "api":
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
