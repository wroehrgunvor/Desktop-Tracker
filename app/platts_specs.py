"""Platts Americas Fuel Oil & Feedstock specification checks for outbound Platts deliveries.

 Evaluates both:
  1. Pre-load outbound shore tanks (`tank_legs` with `effective_bbl < 0` + latest `coas` per tank),
     including Refutas viscosity / linear-SG / mass-weighted multi-tank blend prediction,
     Platts's May 2022 USGC Marine Fuel 0.5%S MOC hand-blend prohibition, and shore-tank COA
     freshness (whether product entered the source tank after its COA `sample_date`).
  2. Post-load vessels & barges (`delivery_units` individual COAs and multi-barge composite),
     catching single-barge breaches even when a multi-barge composite average passes.

Source: S&P Global Platts Americas Refined Oil Products Specifications Guide (October 2026, pp. 38, 51-56)
and ISO 8217:2010 Fuels (Class F) RMG 380.
"""
from __future__ import annotations

import json
import math
import re
from datetime import date

from .constants import API_MAX, API_MIN, api_from_sg, grade_family, sg_from_api
from . import quality_evidence
from .blend_math import (DEFAULT_WALTHER_SLOPE, PLANNING_SG_FALLBACK, SEDIMENT_LABELS, VISC_TEMP_KEYS,
                         _cst_from_vbi, _vbi_from_cst, blend_viscosity, qualified_viscosity_key,
                         sediment_baselines, sediment_coverage, synthetic_sediment, synthetic_viscosity_specs,
                         viscosity_at_40, viscosity_at_50, viscosity_blend_spec)

_NIL_RE = re.compile(r"^\s*(?:nil|none|nd|n\.d\.|bdl|neg|negative|trace)\s*$", re.I)
_PREFIX_NUM_RE = re.compile(r"^\s*([<>≤≥])?\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*(°?\s*[CF])?\s*$", re.I)
_SEDIMENT_NUM_RE = re.compile(r"^\s*(<=|>=|[<>≤≥=])?\s*(\+?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$")
_SEDIMENT_ND_RE = re.compile(r"^(?:n[./]?d\.?|not[\s-]+detected|non[\s-]*detect(?:ed)?|"
                             r"below (?:the )?detection limit)\s*\(?\s*(<[^()]+|≤[^()]+)\s*\)?$", re.I)


# --------------------------------------------------------------------------- Platts USGC specification profiles

PLATTS_PROFILES: dict[str, dict] = {
    "USGC_MF_05": {
        "code": "USGC_MF_05",
        "name": "USGC Marine Fuel 0.5%",
        "short_name": "USGC 0.5% MF",
        "symbols": "AUGMA00 / AUGMB00",
        "basis": "ISO 8217:2010 RMG 380 · max 0.50% S · min 30 cSt @ 50°C",
        "forbid_hand_blend": True,
        "require_tsp": True,
        "check_ulo": True,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 0.50, "guard_max": 0.47, "short": "S"},
            {"key": "visc50", "label": "Viscosity @ 50°C", "unit": "cSt", "min": 30.0, "max": 380.0,
             "guard_min": 33.0, "guard_max": 360.0, "slider": "visc_slider", "short": "Visc"},
            {"key": "density_api", "label": "Density / API", "max_density": 991.0, "guard_density": 989.0,
             "min_api": 11.2, "guard_api": 11.7, "slider": "api_slider", "short": "API/Dens"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.8,
             "slider": "flash_slider", "short": "Flash"},
            {"key": "pour", "label": "Pour point", "kind": "temp", "max_c": 30.0, "guard_max_c": 26.7, "short": "Pour"},
            {"key": "water", "label": "Water", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "Water"},
            {"key": "tsp", "label": "Total sediment potential (TSP)", "unit": "wt%", "max": 0.10, "guard_max": 0.08, "short": "TSP"},
            {"key": "alsi", "label": "Al + Si (cat fines)", "unit": "mg/kg", "max": 60.0, "guard_max": 52.0, "short": "Al+Si"},
            {"key": "carbon", "label": "Carbon residue (MCR)", "unit": "wt%", "max": 18.0, "guard_max": 16.5, "short": "MCR"},
            {"key": "ash", "label": "Ash", "unit": "wt%", "max": 0.10, "guard_max": 0.085, "short": "Ash"},
            {"key": "vanadium", "label": "Vanadium", "unit": "mg/kg", "max": 350.0, "guard_max": 315.0, "short": "V"},
            {"key": "sodium", "label": "Sodium", "unit": "mg/kg", "max": 100.0, "guard_max": 85.0, "short": "Na"},
            {"key": "h2s", "label": "H2S (liquid)", "unit": "mg/kg", "max": 2.0, "guard_max": 1.6, "short": "H2S"},
            {"key": "tan", "label": "Acid number", "unit": "mg KOH/g", "max": 2.5, "guard_max": 2.1, "short": "TAN"},
            {"key": "ccai", "label": "CCAI", "unit": "", "max": 870.0, "guard_max": 860.0, "short": "CCAI"},
        ],
    },
    "USGC_HSFO": {
        "code": "USGC_HSFO",
        "name": "USGC / USAC HSFO · RMG 380",
        "short_name": "USGC/USAC HSFO",
        "symbols": "PUAFZ00 / PUBDM00 / PUAAX00",
        "basis": "ISO 8217:2010 RMG 380 · max 3.50% S · min 11.2 °API (max 991 kg/m³)",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": True,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 3.50, "guard_max": 3.35, "short": "S"},
            {"key": "visc50", "label": "Viscosity @ 50°C", "unit": "cSt", "max": 380.0,
             "guard_max": 360.0, "slider": "visc_slider", "short": "Visc"},
            {"key": "density_api", "label": "Density / API", "max_density": 991.0, "guard_density": 989.0,
             "min_api": 11.2, "guard_api": 11.7, "slider": "api_slider", "short": "API/Dens"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.8,
             "slider": "flash_slider", "short": "Flash"},
            {"key": "pour", "label": "Pour point", "kind": "temp", "max_c": 30.0, "guard_max_c": 26.7, "short": "Pour"},
            {"key": "water", "label": "Water", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "Water"},
            {"key": "sediment", "label": "Total Sediment", "unit": "wt%", "max": 0.10, "guard_max": 0.08, "short": "Sed"},
            {"key": "alsi", "label": "Al + Si (cat fines)", "unit": "mg/kg", "max": 60.0, "guard_max": 52.0, "short": "Al+Si"},
            {"key": "carbon", "label": "Carbon residue (MCR)", "unit": "wt%", "max": 18.0, "guard_max": 16.5, "short": "MCR"},
            {"key": "ash", "label": "Ash", "unit": "wt%", "max": 0.10, "guard_max": 0.085, "short": "Ash"},
            {"key": "vanadium", "label": "Vanadium", "unit": "mg/kg", "max": 350.0, "guard_max": 315.0, "short": "V"},
            {"key": "sodium", "label": "Sodium", "unit": "mg/kg", "max": 100.0, "guard_max": 85.0, "short": "Na"},
            {"key": "h2s", "label": "H2S (liquid)", "unit": "mg/kg", "max": 2.0, "guard_max": 1.6, "short": "H2S"},
            {"key": "tan", "label": "Acid number", "unit": "mg KOH/g", "max": 2.5, "guard_max": 2.1, "short": "TAN"},
            {"key": "ccai", "label": "CCAI", "unit": "", "max": 870.0, "guard_max": 860.0, "short": "CCAI"},
        ],
    },
    "ISO_RMK_500": {
        "code": "ISO_RMK_500",
        "name": "ISO 8217:2010 RMK 500 · 3.5%S HSFO",
        "short_name": "RMK 500 3.5%S",
        "symbols": "ISO RMK 500",
        "basis": "ISO 8217:2010 RMK 500 · max 3.50% S · max 500 cSt · min 8.5 °API (1010 kg/m³)",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": True,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 3.50, "guard_max": 3.35, "short": "S"},
            {"key": "visc50", "label": "Viscosity @ 50°C", "unit": "cSt", "max": 500.0,
             "guard_max": 475.0, "slider": "visc_slider", "short": "Visc"},
            {"key": "density_api", "label": "Density / API", "max_density": 1010.0, "guard_density": 1007.0,
             "min_api": 8.5, "guard_api": 9.0, "slider": "api_slider", "short": "API/Dens"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.8,
             "slider": "flash_slider", "short": "Flash"},
            {"key": "pour", "label": "Pour point", "kind": "temp", "max_c": 30.0, "guard_max_c": 26.7, "short": "Pour"},
            {"key": "water", "label": "Water", "unit": "vol%", "max": 0.50, "guard_max": 0.40, "short": "Water"},
            {"key": "sediment", "label": "Total Sediment", "unit": "wt%", "max": 0.10, "guard_max": 0.08, "short": "Sed"},
            {"key": "alsi", "label": "Al + Si (cat fines)", "unit": "mg/kg", "max": 60.0, "guard_max": 52.0, "short": "Al+Si"},
            {"key": "carbon", "label": "Carbon residue (MCR)", "unit": "wt%", "max": 20.0, "guard_max": 18.5, "short": "MCR"},
            {"key": "ash", "label": "Ash", "unit": "wt%", "max": 0.15, "guard_max": 0.13, "short": "Ash"},
            {"key": "vanadium", "label": "Vanadium", "unit": "mg/kg", "max": 450.0, "guard_max": 410.0, "short": "V"},
            {"key": "sodium", "label": "Sodium", "unit": "mg/kg", "max": 100.0, "guard_max": 85.0, "short": "Na"},
            {"key": "h2s", "label": "H2S (liquid)", "unit": "mg/kg", "max": 2.0, "guard_max": 1.6, "short": "H2S"},
            {"key": "tan", "label": "Acid number", "unit": "mg KOH/g", "max": 2.5, "guard_max": 2.1, "short": "TAN"},
            {"key": "ccai", "label": "CCAI", "unit": "", "max": 870.0, "guard_max": 860.0, "short": "CCAI"},
        ],
    },
    "USGC_NO6_10": {
        "code": "USGC_NO6_10",
        "name": "FO No. 6 1.0%S USGC",
        "short_name": "No. 6 1.0%S",
        "symbols": "PUAAI00",
        "basis": "USGC Utility No. 6 · max 1.00% S · min 6.0 °API · max 80 ppm Al+Si",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 1.00, "guard_max": 0.95, "short": "S"},
            {"key": "api", "label": "API gravity", "unit": "°API", "min": 6.0, "guard_min": 6.5,
             "slider": "api_slider", "short": "API"},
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
            {"key": "h2s", "label": "H2S", "unit": "mg/kg", "max": 50.0, "guard_max": 42.0, "short": "H2S"},
        ],
    },
    "USGC_SLURRY": {
        "code": "USGC_SLURRY",
        "name": "FO No. 6 Slurry Oil USGC",
        "short_name": "USGC Slurry",
        "symbols": "PPAPW00",
        "basis": "FOB Houston Slurry · max 1.00% S · min 1.0 °API · max 225 SSF",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 1.00, "guard_max": 0.95, "short": "S"},
            {"key": "api", "label": "API gravity", "unit": "°API", "min": 1.0, "guard_min": 1.5,
             "slider": "api_slider", "short": "API"},
            {"key": "visc50", "label": "Viscosity @ 50°C", "unit": "cSt", "max": 475.0, "guard_max": 440.0,
             "slider": "visc_slider", "short": "Visc"},
            {"key": "flash", "label": "Flash point", "kind": "temp", "min_c": 60.0, "guard_min_c": 62.8,
             "slider": "flash_slider", "short": "Flash"},
            {"key": "ash", "label": "Ash", "unit": "wt%", "max": 0.15, "guard_max": 0.13, "short": "Ash"},
            {"key": "bsw", "label": "BS&W", "unit": "vol%", "max": 1.00, "guard_max": 0.85, "short": "BS&W"},
        ],
    },
    "USGC_LCO": {
        "code": "USGC_LCO",
        "name": "USGC Light Cycle Oil",
        "short_name": "USGC LCO",
        "symbols": "LCOEA00",
        "basis": "FOB Houston LCO · max 0.20% S (2,000 ppm) · 18-25 °API",
        "forbid_hand_blend": False,
        "require_tsp": False,
        "check_ulo": False,
        "rules": [
            {"key": "sulfur", "label": "Sulfur", "unit": "wt%", "max": 0.20, "guard_max": 0.18, "short": "S"},
            {"key": "api", "label": "API gravity", "unit": "°API", "min": 18.0, "max": 25.0,
             "guard_min": 18.3, "guard_max": 24.7, "slider": "api_slider", "short": "API"},
        ],
    },
}

PLATTS_SPEC_CODES = tuple(PLATTS_PROFILES.keys())

PLATTS_PROFILE_META = [
    {
        "code": p["code"],
        "name": p["name"],
        "short_name": p["short_name"],
        "symbols": p["symbols"],
        "basis": p["basis"],
    }
    for p in PLATTS_PROFILES.values()
]

CORE_KEYS = ("sulfur", "visc50", "density_api", "api", "flash", "alsi", "water", *SEDIMENT_LABELS)


def auto_profile_code(grade: str | None, fallback_tank_grade: str | None = None) -> str:
    """Default Platts USGC assessment profile from a deal leg's commercial grade (or tank grade fallback)."""
    g = (grade or "").strip().upper()
    if g == "HSFO":
        return "USGC_HSFO"
    if g == "CUTTERSTOCK":
        return "USGC_LCO"
    if g in ("LSFO", "VLSFO"):
        return "USGC_MF_05"
    if (fallback_tank_grade or "").strip().upper() == "HSFO":
        return "USGC_HSFO"
    return "USGC_MF_05"


def resolve_profile(deal: dict, fallback_tank_grade: str | None = None) -> tuple[str, dict, bool]:
    """Return (profile_code, profile_dict, is_override) for a Platts deal leg."""
    explicit = (deal.get("platts_spec") or "").strip().upper()
    if explicit in PLATTS_PROFILES:
        return explicit, PLATTS_PROFILES[explicit], True
    code = auto_profile_code(deal.get("grade"), fallback_tank_grade)
    return code, PLATTS_PROFILES[code], False


# --------------------------------------------------------------------------- value parsing & normalization

def _c_to_f(c: float) -> float:
    return c * 9.0 / 5.0 + 32.0


def _f_to_c(f: float) -> float:
    return (f - 32.0) * 5.0 / 9.0


def dens15_from_sg60(sg: float) -> float:
    """Convert Specific Gravity 60/60°F (15.56°C) to Density @ 15.0°C in vacuum (kg/m³, ASTM D1250)."""
    return float(sg) * 999.016 + 0.378


def sg60_from_dens15(dens_kgm3: float) -> float:
    """Convert Density @ 15.0°C in vacuum (kg/m³) to Specific Gravity 60/60°F (ASTM D1250)."""
    return (float(dens_kgm3) - 0.378) / 999.016


def _parse_specs_list(raw) -> list[dict]:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return [x for x in parsed if isinstance(x, dict)] if isinstance(parsed, list) else []
        except (TypeError, ValueError):
            return []
    return []


def _parse_reading(value, unit: str | None = None) -> tuple[str, float, str] | None:
    """Parse a raw COA spec value into (op, num, inline_temp_scale) where op is '', '<', or '>'."""
    if value is None:
        return None
    txt = str(value).strip()
    if not txt:
        return None
    if _NIL_RE.match(txt):
        return ("<", 0.0, "")
    m = _PREFIX_NUM_RE.match(txt)
    if not m:
        return None
    raw_op = m.group(1) or ""
    op = "<" if raw_op in ("<", "≤") else (">" if raw_op in (">", "≥") else "")
    try:
        num = float(m.group(2).replace(",", ""))
    except ValueError:
        return None
    scale = ""
    if m.group(3):
        scale = m.group(3).replace("°", "").strip().upper()
    elif unit:
        u_clean = unit.strip().upper().replace("DEG", "").replace("°", "").strip()
        if u_clean in ("C", "F"):
            scale = u_clean
    return (op, num, scale)


def _sediment_assumption(row):
    # A study edit replaces, rather than revises, the source measurement.
    # user_override on a reviewed COA is a classification correction, not a study edit.
    return row.get("_override") or row.get("evidence") in ("assumption", "assumed")


def component_sediment_specs(specs, *, synthetic=False):
    """Keep unchanged assay provenance, but never inherit tested mass for a study edit."""
    derived = synthetic_sediment(specs) if synthetic else specs
    return [{**original, "evidence": "assumption", "coverage_mass_pct": 0.0}
            if original.get("key") in SEDIMENT_LABELS and _sediment_assumption(original) else prepared
            for original, prepared in zip(specs, derived)]


def _sediment_reading(key, row):
    raw = str(row.get("value", "")).strip()
    nd = _SEDIMENT_ND_RE.fullmatch(raw)
    if row.get("status") == "pending" or (row.get("status") == "nondetect" and not nd and not raw.startswith(("<", "≤"))):
        return None
    numeric = nd[1] if nd else raw
    match = _SEDIMENT_NUM_RE.fullmatch(numeric)
    unit = str(row.get("unit") or "").lower().replace(" ", "")
    if not match or unit not in ("", "%", "wt%", "%wt", "%m/m", "%(m/m)", "mass%", "%mass"):
        return None  # ND/trace without a numeric reporting limit is not zero.
    qual, value = match.groups()
    qualifier = row.get("qualifier")
    if qualifier:
        if qualifier not in ("<", "≤", "<=", ">", "≥", ">=", "=") or qual and qual != qualifier:
            return None
        if not qual:
            raw = qualifier + raw
        qual = qualifier
    num = float(value)
    if not math.isfinite(num) or not 0 <= num <= 100:
        return None
    op = "<" if qual in ("<", "≤", "<=") else ">" if qual in (">", "≥", ">=") else ""
    evidence = "assumption" if _sediment_assumption(row) else row.get("evidence") or "measured"
    if op and evidence == "measured":
        evidence = "reported_bound"
    return {"op": op, "strict": qual in ("<", ">"), "num": num, "scale": "", "unit": "wt%", "raw": raw,
            "evidence": evidence, "method": key if key != "sediment" else "unspecified",
            "reported_method": row.get("method"), "procedure": row.get("procedure"),
            "coverage_mass_pct": sediment_coverage({**row, "evidence": evidence})}


def _extract_normalized(specs: list[dict]) -> dict:
    """Extract normalized readings from a COA specs list for evaluation and display."""
    parsed_list = _parse_specs_list(specs)
    by_key = {}
    visc_issues = []
    for row in parsed_list:
        key = row.get("key")
        if not key:
            continue
        if key == "visc" or key in VISC_TEMP_KEYS.values() or re.fullmatch(r"visc\d+", str(key)):
            resolved_key, reason = qualified_viscosity_key(row)
            if not resolved_key:
                visc_issues.append(reason)
                continue
            if key != resolved_key and resolved_key in by_key:
                continue  # explicit temperature key takes precedence over a generic alias
            key = resolved_key
        by_key[key] = row
    overridden_keys = {key for key, row in by_key.items() if row.get("_override")}
    if "api" in overridden_keys:
        for dep in ("sg", "density"):
            if dep not in overridden_keys:
                by_key.pop(dep, None)
    elif "sg" in overridden_keys:
        for dep in ("api", "density"):
            if dep not in overridden_keys:
                by_key.pop(dep, None)
    elif "density" in overridden_keys:
        for dep in ("api", "sg"):
            if dep not in overridden_keys:
                by_key.pop(dep, None)
    if "alsi" in overridden_keys:
        for dep in ("aluminium", "silicon"):
            if dep not in overridden_keys:
                by_key.pop(dep, None)
    if "visc50" in overridden_keys:
        for dep in ("visc40", "visc100", "visc"):
            if dep not in overridden_keys:
                by_key.pop(dep, None)

    out: dict[str, dict] = {"_viscosity_issues": visc_issues}
    sediment_groups = {}
    for row in parsed_list:
        key = row.get("key")
        if key in SEDIMENT_LABELS:
            sediment_groups.setdefault(key, []).append(_sediment_reading(key, row))
    out["_sediment_groups"] = sediment_groups

    for key, row in by_key.items():
        if key in SEDIMENT_LABELS:
            group = sediment_groups[key]
            # Do not silently select the last result from distinct samples/procedures.
            if len(group) == 1 and group[0]:
                out[key] = group[0]
            continue
        parsed = _parse_reading(row.get("value"), row.get("unit"))
        if not parsed:
            continue
        op, num, scale = parsed
        if key in VISC_TEMP_KEYS.values() and (scale or not math.isfinite(num) or num <= 0):
            visc_issues.append(f"Invalid kinematic viscosity at {key[4:]}°C")
            continue
        unit = (row.get("unit") or "").strip()
        out[key] = {"op": op, "num": num, "scale": scale, "unit": unit, "raw": str(row.get("value")).strip()}
        if key in VISC_TEMP_KEYS.values():
            evidence = "assumption" if row.get("_override") else row.get("evidence") or "measured"
            out[key]["evidence"] = "reported_bound" if op and evidence == "measured" else evidence
            out[key]["visc_note"] = row.get("visc_note")
            out[key]["viscosity_sources"] = row.get("viscosity_sources")
            if "coverage_volume_pct" in row:
                out[key]["coverage_volume_pct"] = row["coverage_volume_pct"]

    # Derive API / SG / Density@15C when only one is given (ASTM D1250 60°F <-> 15.0°C)
    api_r = out.get("api")
    sg_r = out.get("sg")
    dens_r = out.get("density")
    api_val = api_r["num"] if api_r and not api_r["op"] and -5 <= api_r["num"] <= 70 else None
    sg_val = sg_r["num"] if sg_r and not sg_r["op"] and 0.6 < sg_r["num"] < 1.3 else None
    dens_kgm3 = None
    if dens_r and not dens_r["op"]:
        d = dens_r["num"]
        if 0.6 < d < 1.3:
            dens_kgm3 = round(d * 1000.0, 1)
        elif 600 < d < 1300:
            dens_kgm3 = round(d, 1)

    if api_val is None and sg_val is not None:
        api_val = round(api_from_sg(sg_val), 2)
    elif api_val is None and dens_kgm3 is not None:
        api_val = round(api_from_sg(sg60_from_dens15(dens_kgm3)), 2)
    if sg_val is None and api_val is not None and API_MIN <= api_val <= API_MAX:
        sg_val = round(sg_from_api(api_val), 5)
    elif sg_val is None and dens_kgm3 is not None:
        sg_val = round(sg60_from_dens15(dens_kgm3), 5)
    if dens_kgm3 is None and sg_val is not None:
        dens_kgm3 = round(dens15_from_sg60(sg_val), 1)

    out["_api_val"] = api_val
    out["_sg_val"] = sg_val
    out["_dens_kgm3"] = dens_kgm3

    # Effective Al+Si (either explicit alsi or aluminium + silicon)
    if "alsi" not in out:
        al_r = out.get("aluminium")
        si_r = out.get("silicon")
        if (al_r and not al_r["op"]) or (si_r and not si_r["op"]):
            al_v = al_r["num"] if (al_r and not al_r["op"]) else 0.0
            si_v = si_r["num"] if (si_r and not si_r["op"]) else 0.0
            tot = round(al_v + si_v, 1)
            out["alsi"] = {"op": "", "num": tot, "scale": "", "unit": "mg/kg", "raw": f"{tot:g} (Al+Si)"}

    # Temperature normalization for flash, pour, cloud, cfpp
    for tkey in ("flash", "pour", "cloud", "cfpp"):
        tr = out.get(tkey)
        if not tr:
            continue
        sc = tr["scale"]
        if sc not in ("C", "F"):
            # Heuristic fallback if unit omitted: fuel oil flash > 95 is °F (since >95°C would be >203°F, still safe,
            # whereas 60-95 without unit on US COA is °C; if ambiguous, default °F for >= 105 on flash else °C)
            if tkey == "flash":
                sc = "F" if tr["num"] >= 105 else "C"
            else:
                sc = "F" if tr["num"] > 40 else "C"
        c_val = tr["num"] if sc == "C" else _f_to_c(tr["num"])
        f_val = tr["num"] if sc == "F" else _c_to_f(tr["num"])
        tr["c_num"] = round(c_val, 1)
        tr["f_num"] = round(f_val, 1)
        tr["pref_scale"] = sc
        if sc == "F":
            tr["display"] = f"{tr['op']}{tr['f_num']:g} °F ({tr['op']}{tr['c_num']:g} °C)"
        else:
            tr["display"] = f"{tr['op']}{tr['c_num']:g} °C ({tr['op']}{tr['f_num']:g} °F)"

    return out


def _format_limit(rule: dict) -> str:
    if rule["key"] == "density_api":
        return f"≤ {rule['max_density']:g} kg/m³ (≥ {rule['min_api']:g} °API)"
    if rule.get("kind") == "temp":
        if "min_c" in rule and "max_c" in rule:
            return f"{_c_to_f(rule['min_c']):g}–{_c_to_f(rule['max_c']):g} °F ({rule['min_c']:g}–{rule['max_c']:g} °C)"
        if "min_c" in rule:
            return f"≥ {_c_to_f(rule['min_c']):g} °F ({rule['min_c']:g} °C)"
        if "max_c" in rule:
            return f"≤ {_c_to_f(rule['max_c']):g} °F ({rule['max_c']:g} °C)"
    lo, hi, u = rule.get("min"), rule.get("max"), rule.get("unit") or ""
    u_sfx = f" {u}" if u else ""
    if lo is not None and hi is not None:
        return f"{lo:g}–{hi:g}{u_sfx}"
    if lo is not None:
        return f"≥ {lo:g}{u_sfx}"
    if hi is not None:
        return f"≤ {hi:g}{u_sfx}"
    return "—"


def _check_bounds(
    val: float,
    op: str,
    *,
    lo: float | None = None,
    hi: float | None = None,
    guard_lo: float | None = None,
    guard_hi: float | None = None,
) -> tuple[str, str | None]:
    """Return ('ok' | 'warn' | 'fail', direction) respecting '<' / '>' censored lab prefixes."""
    if lo is not None:
        if op == "<" and val <= lo:
            return "fail", "low"
        if op != ">" and val < lo - 1e-9:
            return "fail", "low"
    if hi is not None:
        if op == ">" and val >= hi:
            return "fail", "high"
        if op != "<" and val > hi + 1e-9:
            return "fail", "high"
    # Guard-band checks (skip when a censored pass like '>140 °F' or '<0.05' proves it passed a screen test)
    if guard_lo is not None and op == "" and val < guard_lo - 1e-9:
        return "warn", "low"
    if guard_hi is not None and op == "" and val > guard_hi + 1e-9:
        return "warn", "high"
    return "ok", None


def _sediment_rule_row(rule, norm):
    """Only direct results of the requested method may verify a contractual sediment target.

    For ISO 8217:2024 Table 4 (>0.50% S HSFO) and ISO 8217:2010 Table 2 residual rules with
    `accept_methods=("tsp", "tsa")`, Clause 6.8.2 / Clause 7.5 permits either TSP or TSA to
    verify compliance, with TSP as the reference method in case of dispute.
    """
    key = rule["key"]
    accept_methods = rule.get("accept_methods")
    if accept_methods:
        cand_rows = []
        for mkey in accept_methods:
            if norm.get("_sediment_groups", {}).get(mkey) or mkey in norm:
                sub = _sediment_rule_row({**rule, "key": mkey, "accept_methods": None}, norm)
                cand_rows.append((mkey, sub))
        if cand_rows:
            # Never mask an explicit breach on either aged sediment method.
            breach = next(((mk, sr) for mk, sr in cand_rows if sr["status"] == "fail"), None)
            chosen_mk, chosen = breach if breach else next(
                ((mk, sr) for mk, sr in cand_rows if sr["status"] in ("ok", "warn")),
                cand_rows[0],
            )
            tag = chosen_mk.upper() if chosen_mk != "sediment" else "Sediment"
            rd = chosen["reading"]
            if rd != "Not reported" and f"({tag})" not in rd:
                rd = f"{rd} ({tag})"
            return {
                **chosen,
                "key": key,
                "method": chosen_mk if chosen_mk != "sediment" else "unspecified",
                "label": rule["label"],
                "short": rule["short"],
                "reading": rd,
            }
        limit = _format_limit(rule)
        m_names = " or ".join(m.upper() for m in accept_methods)
        return {
            "key": key, "method": "aged_tsp_or_tsa",
            "reported_method": None, "procedure": None,
            "label": rule["label"], "short": rule["short"], "limit": limit,
            "status": "unverified",
            "note": f"No {m_names} result; obtain a representative blend sample.",
            "reading": "Not reported", "num": None,
            "evidence": "missing", "coverage_mass_pct": 0.0,
            "lo": rule.get("min"), "hi": rule.get("max"),
            "guard_lo": rule.get("guard_min"), "guard_hi": rule.get("guard_max"),
        }

    group = norm.get("_sediment_groups", {}).get(key, [])
    if len(group) > 1:
        results = [_sediment_rule_row(rule, {key: r}) for r in group if r]
        breach = next((r for r in results if r["status"] == "fail"), None)
        if breach:
            return {**breach, "note": f"At least one reported sample exceeds the {key} limit."}
        return {**_sediment_rule_row(rule, {}), "evidence": "ambiguous",
                "note": "Multiple samples/procedures; select a representative result."}
    r = norm.get(key)
    limit = _format_limit(rule)
    st, note = "unverified", None
    coverage = r["coverage_mass_pct"] if r else 0.0
    method = key.upper() if key != "sediment" else "sediment (method unspecified)"
    if not r:
        if key == "tsp" and rule.get("iso_tsp_only") and ("tsa" in norm or norm.get("_sediment_groups", {}).get("tsa")):
            note = ("ISO 8217:2024 Clause 6.8.2 requires TSP (ISO 10307-2 Proc A) for Table 2/3 fuels; "
                    "TSA alone cannot verify aged sediment compliance.")
        else:
            note = f"No {method} result; obtain a representative blend sample."
    elif r["evidence"] == "level_sample":
        note = f"{method} measured on a tank level, not a representative blend sample."
    elif r["evidence"] not in ("measured", "reported_bound") or coverage < 100:
        note = (f"{method}: planning evidence only ({coverage:g}% mass coverage); "
                "test a representative blend sample to verify the limit.")
    elif r["op"]:
        # A reported range is not a point value. In particular "<0.2" does not
        # establish compliance at 0.1. Preserve strict vs inclusive equality on breaches.
        n = r["num"]
        if ((r["op"] == ">" and rule.get("max") is not None and
             (n > rule["max"] or n == rule["max"] and r["strict"]))
            or (r["op"] == "<" and rule.get("min") is not None and
                (n < rule["min"] or n == rule["min"] and r["strict"]))):
            st, note = "fail", f"Reported {method} bound outside limit ({limit})."
        else:
            note = f"{method} reported as a bound, not a point measurement."
    else:
        st, _ = _check_bounds(r["num"], "", lo=rule.get("min"), hi=rule.get("max"),
                              guard_lo=rule.get("guard_min"), guard_hi=rule.get("guard_max"))
        if st != "ok":
            note = f"{'Outside' if st == 'fail' else 'Near'} {method} limit ({limit})."
    return {
        "key": key, "method": key if key != "sediment" else "unspecified",
        "reported_method": r.get("reported_method") if r else None, "procedure": r.get("procedure") if r else None,
        "label": rule["label"], "short": rule["short"], "limit": limit, "status": st, "note": note,
        "reading": f"{r['raw']} wt%" if r else "Not reported", "num": r["num"] if r else None,
        "evidence": r["evidence"] if r else "missing", "coverage_mass_pct": coverage,
        "lo": rule.get("min"), "hi": rule.get("max"), "guard_lo": rule.get("guard_min"),
        "guard_hi": rule.get("guard_max"),
    }


def _unverified_sediment_alert(row):
    return {"severity": "warning", "code": f"unverified_{row['key']}", "short": f"{row['short']} unverified",
            "text": row["note"]}


def _viscosity_scorecard(norm, cfg, *, target_temp_c: int = 50):
    """Make a temperature estimate visible without synthesizing a measured determination."""
    t_key = "visc40" if target_temp_c == 40 else "visc50"
    fn = viscosity_at_40 if target_temp_c == 40 else viscosity_at_50
    if t_key not in norm:
        cfg = cfg or {}
        src = fn(norm, cfg.get("walther_slope"), cfg.get("censored_mode", "at_limit"))
        if src["value_cst"] is not None:
            norm[t_key] = {"num": src["value_cst"], "raw": str(src["value_cst"]), "unit": "cSt",
                           "op": "", "scale": "", "evidence": "estimated", "visc_note": src["note"],
                           "viscosity_sources": [src]}
        elif src["note"]:
            norm["_viscosity_issues"] = [src["note"]]


def _viscosity_row(row, norm):
    rkey = row["key"]
    if rkey in ("visc50", "visc40") and (tr := norm.get(rkey)):
        t_c = 40 if rkey == "visc40" else 50
        ev = tr["evidence"]
        # A direct lab bound and an estimated point can both exist. In a direct
        # comparison the evidence must describe the reading actually displayed.
        direct = {"target_temp_c": t_c, "source_temps_c": [t_c], "source_values_cst": [tr["num"]],
                  "method": "reported_bound" if tr["op"] else f"at_{t_c}c", "qualifier": tr["op"], "evidence": ev}
        row.update(evidence=ev, viscosity_sources=tr.get("viscosity_sources") or [direct],
                   coverage_volume_pct=tr.get("coverage_volume_pct"))
        if ev in ("estimated", "predicted", "assumption", "assumed"):
            row["reading"] += f" ({ev})"
        coverage = tr.get("coverage_volume_pct")
        incomplete = ("coverage_volume_pct" in tr and
                      (not isinstance(coverage, (float, int)) or not 99.999999 <= coverage <= 100.000001))
        if ev in ("estimated", "assumption", "assumed") or incomplete:
            # A partial calculation or missing lab measurement can screen risk,
            # but neither verifies a passing result nor proves a violation.
            screen = f"Model screen: {row['note']}" if row["note"] else None
            why = "Incomplete blend viscosity coverage" if incomplete else f"No direct {t_c}°C measurement"
            row.update(status="unverified", note="; ".join(s for s in (why, screen) if s))
        if tr.get("visc_note"):
            row["note"] = "; ".join(s for s in (row["note"], tr["visc_note"]) if s)
    return row


def evaluate_specs(specs: list[dict], profile_code: str, sliders: dict | None = None, *, synthetic=False,
                   model_config: dict | None = None) -> dict:
    """Evaluate a COA `specs` list against `PLATTS_PROFILES[profile_code]` (or `blending.BLEND_PROFILES`)."""
    profile = PLATTS_PROFILES.get(profile_code)
    if profile is None:
        from . import blending
        profile = blending.BLEND_PROFILES.get(profile_code, PLATTS_PROFILES["USGC_MF_05"])
    sliders = sliders or {}
    if synthetic:
        specs = synthetic_viscosity_specs(component_sediment_specs(_parse_specs_list(specs), synthetic=True))
    norm = _extract_normalized(specs)
    spec_count = sum(1 for k in norm if not k.startswith("_"))
    has_v40_rule = any(r["key"] == "visc40" for r in profile["rules"])
    has_v50_rule = any(r["key"] == "visc50" for r in profile["rules"])
    if has_v50_rule or not has_v40_rule:
        _viscosity_scorecard(norm, model_config, target_temp_c=50)
    if has_v40_rule:
        _viscosity_scorecard(norm, model_config, target_temp_c=40)

    rows: list[dict] = []
    extra_alerts: list[dict] = []

    for rule in profile["rules"]:
        rkey = rule["key"]
        if rkey in SEDIMENT_LABELS:
            if synthetic or norm["_sediment_groups"] or (spec_count and profile.get("require_tsp")):
                rows.append(_sediment_rule_row(rule, norm))
            continue
        slider_field = rule.get("slider")
        has_slider = bool(slider_field and sliders.get(slider_field))
        limit_str = _format_limit(rule)

        if rkey == "density_api":
            dens = norm.get("_dens_kgm3")
            api_val = norm.get("_api_val")
            if dens is not None:
                st, direction = _check_bounds(dens, "", hi=rule["max_density"], guard_hi=rule.get("guard_density"))
                disp = f"{dens:g} kg/m³" + (f" ({api_val:g} °API)" if api_val is not None else "")
            elif api_val is not None:
                st, direction = _check_bounds(api_val, "", lo=rule["min_api"], guard_lo=rule.get("guard_api"))
                disp = f"{api_val:g} °API"
            else:
                continue
        elif rule.get("kind") == "temp":
            tr = norm.get(rkey)
            if not tr or "c_num" not in tr:
                continue
            st, direction = _check_bounds(
                tr["c_num"],
                tr["op"],
                lo=rule.get("min_c"),
                hi=rule.get("max_c"),
                guard_lo=rule.get("guard_min_c"),
                guard_hi=rule.get("guard_max_c"),
            )
            disp = tr["display"]
        else:
            if rkey == "api":
                api_v = norm.get("_api_val")
                if api_v is None:
                    continue
                op = (norm.get("api") or {}).get("op", "")
                num = api_v
                disp = f"{op}{num:g} °API"
            elif rkey == "water" and "water" not in norm and "bsw" in norm:
                # Only fall back to BS&W when profile has no separate bsw rule
                if any(x["key"] == "bsw" for x in profile["rules"]):
                    continue
                tr = norm["bsw"]
                op, num = tr["op"], tr["num"]
                disp = f"{op}{num:g} vol% (BS&W)"
            else:
                tr = norm.get(rkey)
                if not tr:
                    # Check if viscosity was reported at 40°C / 100°C instead of 50°C
                    if rkey == "visc50" and (norm["_viscosity_issues"] or "visc40" in norm or "visc100" in norm):
                        extra_alerts.append({
                            "severity": "warning",
                            "code": "visc_temp",
                            "short": "Visc temp",
                            "text": "; ".join(norm["_viscosity_issues"]) or "No usable 50°C viscosity determination",
                        })
                    continue
                op, num = tr["op"], tr["num"]
                u = rule.get("unit") or tr["unit"]
                disp = f"{op}{num:g}" + (f" {u}" if u else "")

            st, direction = _check_bounds(
                num,
                op,
                lo=rule.get("min"),
                hi=rule.get("max"),
                guard_lo=rule.get("guard_min"),
                guard_hi=rule.get("guard_max"),
            )

        note = None
        if st == "fail" and has_slider:
            st = "slider"
            slider_lbl = {"api_slider": "API", "visc_slider": "Viscosity", "flash_slider": "Flash"}[slider_field]
            note = f"Outside Platts benchmark ({limit_str}), covered by {slider_lbl} slider"
        elif st == "fail":
            note = f"{'Below' if direction == 'low' else 'Above'} Platts limit ({limit_str})"
        elif st == "warn":
            note = f"Near Platts limit ({limit_str})"

        rows.append(_viscosity_row({
            "key": rkey,
            "label": rule["label"],
            "short": rule["short"],
            "reading": disp,
            "limit": limit_str,
            "status": st,  # 'ok' | 'warn' | 'slider' | 'fail'
            "note": note,
        }, norm))

    # ISO 8217 Used Lubricating Oil (ULO) / Unrefined ULO (2024 Clause 6.16): Ca > 30 with Zn > 15 or P > 15 mg/kg
    if profile.get("check_ulo"):
        ca = norm.get("calcium")
        zn = norm.get("zinc")
        p = norm.get("phosphorus")
        ca_v = ca["num"] if (ca and not ca["op"]) else None
        zn_v = zn["num"] if (zn and not zn["op"]) else None
        p_v = p["num"] if (p and not p["op"]) else None
        if ca_v is not None and ca_v > 30.0 and ((zn_v is not None and zn_v > 15.0) or (p_v is not None and p_v > 15.0)):
            parts = [f"Ca {ca_v:g}"] + ([f"Zn {zn_v:g}"] if zn_v is not None else []) + ([f"P {p_v:g}"] if p_v is not None else [])
            is_2024 = profile.get("iso_edition") == "2024"
            rows.append({
                "key": "ulo",
                "label": "Unrefined used lube oil (Ca/Zn/P)" if is_2024 else "Used lube oil (Ca/Zn/P)",
                "short": "ULO",
                "reading": ", ".join(parts) + " mg/kg",
                "limit": "No unrefined ULO (Ca≤30 or Zn,P≤15)" if is_2024 else "No ULO (Ca≤30 or Zn,P≤15)",
                "status": "fail",
                "note": ("Exceeds ISO 8217:2024 Clause 6.16 Unrefined ULO fingerprint limits"
                         if is_2024 else "Exceeds ISO 8217 Used Lubricating Oil fingerprint limits"),
            })

    # ISO 8217:2024 Clause 5.3 & 6.17 Organic Chlorides (EN 14077 <= 50 mg/kg) when reported on COA
    if profile.get("check_organic_chlorides") and "organic_chlorides" in norm and not any(r["key"] == "organic_chlorides" for r in profile["rules"]):
        ocr = norm["organic_chlorides"]
        oc_st, _ = _check_bounds(ocr["num"], ocr["op"], hi=50.0, guard_hi=40.0)
        rows.append({
            "key": "organic_chlorides",
            "label": "Organic chlorides (EN 14077)",
            "short": "Org Cl",
            "reading": f"{ocr['op']}{ocr['num']:g} mg/kg",
            "limit": "≤ 50 mg/kg",
            "status": oc_st,
            "note": ("Exceeds ISO 8217:2024 Clause 6.17 organic chlorides limit (≤ 50 mg/kg EN 14077)"
                     if oc_st == "fail" else ("Near ISO 8217:2024 organic chlorides limit (≤ 50 mg/kg)" if oc_st == "warn" else None)),
        })

    # ISO 8217 Clause 5.1 & 6.9 FAME de minimis (0.5% in 2024 RM/DMA/DMZ/DMB, free on DMX, 0.1% in 2010; Report on DF/RF)
    if "fame" in norm and not any(r["key"] == "fame" for r in profile["rules"]):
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
                "label": "FAME content",
                "short": "FAME",
                "reading": f"{fr['op']}{fr['num']:g} wt%",
                "limit": lim_f_str,
                "status": f_st,
                "note": f_note,
            })
        elif profile.get("allow_fame"):
            f_st, _ = _check_bounds(fr["num"], fr["op"], lo=0.0, hi=100.0)
            rows.append({
                "key": "fame",
                "label": "FAME content",
                "short": "FAME",
                "reading": f"{fr['op']}{fr['num']:g} wt%",
                "limit": "Report (up to 100%)",
                "status": f_st,
                "note": None,
            })

    # Mandatory TSP test on Platts USGC 0.5%S Marine Fuel (ISO PAS 23263:2019)
    if profile.get("require_tsp") and (spec_count or norm["_sediment_groups"]) and "tsp" not in norm["_sediment_groups"]:
        extra_alerts.append({
            "severity": "warning",
            "code": "missing_tsp",
            "short": "no TSP",
            "text": "Missing Total Sediment (TSP) on COA — Platts 0.5%S Marine Fuel expects a complete TSP test (ISO PAS 23263)",
        })

    breaches = [r for r in rows if r["status"] == "fail"]
    warns = [r for r in rows if r["status"] == "warn"]
    slider_rows = [r for r in rows if r["status"] == "slider"]
    unverified = [r for r in rows if r["status"] == "unverified"]
    extra_alerts.extend(_unverified_sediment_alert(r) for r in unverified if r["key"] in SEDIMENT_LABELS
                        and not (r["key"] == "tsp" and any(a["code"] == "missing_tsp" for a in extra_alerts)))
    extra_alerts.extend({"severity": "warning", "code": "visc_temp", "short": "Visc temp", "text": r["note"]}
                        for r in unverified if r["key"] in ("visc50", "visc40"))
    warn_alerts = [a for a in extra_alerts if a["severity"] in ("danger", "warning")]
    overall = "fail" if breaches else ("warn" if (warns or warn_alerts or unverified) else ("ok" if rows else "pending"))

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


# --------------------------------------------------------------------------- multi-tank shore blend prediction

def blend_tank_specs(components: list[tuple[str, float, list[dict]]], visc_basis: str = "vol", *,
                     walther_slope=DEFAULT_WALTHER_SLOPE, model_config: dict | None = None) -> list[dict]:
    """Predict blended COA specs from `[(tank_id, drawn_bbl, specs_list), ...]` using petroleum blending rules."""
    active = [(tid, float(vol), sp) for tid, vol, sp in components if vol > 0]
    mass_norms = [(vol, _extract_normalized(sp)) for _, vol, sp in active]
    sed = sediment_baselines((vol * (norm["_sg_val"] or PLANNING_SG_FALLBACK), norm) for vol, norm in mass_norms)
    # Keep historical treatment of other specs, including density, when a whole COA is missing.
    valid = [(tid, vol, norm) for (tid, vol, sp), (_, norm) in zip(active, mass_norms) if sp]
    if not valid:
        return []
    cfg = model_config or {}
    basis = cfg.get("visc_basis") if cfg.get("visc_basis") in ("vol", "mass", "linear") else visc_basis
    slope = cfg.get("walther_slope", walther_slope)
    try:
        bias = float(cfg.get("visc_bias_cst") or 0)
    except (ValueError, TypeError):
        bias = 0.
    bias = max(-200., min(200., bias)) if math.isfinite(bias) else 0.
    sources = [(tid, vol, viscosity_at_50(norm, slope, cfg.get("censored_mode", "at_limit")))
               for (tid, vol, _), (_, norm) in zip(active, mass_norms)]
    visc_items = [(vol, norm["_sg_val"] or PLANNING_SG_FALLBACK, src["value_cst"])
                  for (_, vol, src), (_, norm) in zip(sources, mass_norms) if src["value_cst"] is not None]
    visc = []
    if visc_items:
        value = round(max(.3, blend_viscosity(visc_items, basis) + bias), 2)
        visc.append(viscosity_blend_spec(value, basis, sources))
    if len(valid) == 1:
        single_specs = next(sp for _, _, sp in active if sp)
        return [s for s in _parse_specs_list(single_specs) if s.get("key") not in SEDIMENT_LABELS
                and s.get("key") != "visc50" and not (s.get("key") == "visc" and
                    qualified_viscosity_key(s)[0] == "visc50")] + visc + sed

    total_vol = sum(vol for _, vol, _ in valid) or 1.0
    # Specific gravity per tank (default 0.96 if missing so mass weighting stays stable)
    sgs = [norm.get("_sg_val") or 0.96 for _, _, norm in valid]
    masses = [vol * sg for (_, vol, _), sg in zip(valid, sgs)]
    total_mass = sum(masses) or 1.0

    blended: list[dict] = []

    # 1. API / SG (volume-weighted SG)
    if any(norm.get("_sg_val") is not None for _, _, norm in valid):
        known_sg = [(vol, norm["_sg_val"]) for _, vol, norm in valid if norm.get("_sg_val") is not None]
        v_sum = sum(v for v, _ in known_sg) or 1.0
        b_sg = sum(v * sg for v, sg in known_sg) / v_sum
        b_api = round(api_from_sg(b_sg), 2)
        blended.append({"key": "api", "label": "API gravity", "value": f"{b_api:g}", "unit": "°API"})
        blended.append({"key": "sg", "label": "Specific gravity", "value": f"{round(b_sg, 4):g}", "unit": ""})

    # 2. Density @ 15°C if all components report density
    if all(norm.get("_dens_kgm3") is not None for _, _, norm in valid):
        b_dens = round(sum(vol * norm["_dens_kgm3"] for _, vol, norm in valid) / total_vol, 1)
        blended.append({"key": "density", "label": "Density @ 15°C", "value": f"{b_dens:g}", "unit": "kg/m³"})

    blended.extend(visc)

    # 4. Mass-weighted specs
    mass_keys = (
        ("sulfur", "Sulfur", "wt%", 3),
        ("carbon", "Carbon residue", "wt%", 2),
        ("ash", "Ash", "wt%", 3),
        ("alsi", "Aluminium + silicon", "mg/kg", 1),
        ("vanadium", "Vanadium", "mg/kg", 1),
        ("sodium", "Sodium", "mg/kg", 1),
        ("h2s", "H2S", "ppm", 2),
        ("tan", "Acid number", "mg KOH/g", 2),
        ("asphaltenes", "Asphaltenes", "wt%", 2),
        ("calcium", "Calcium", "mg/kg", 1),
        ("zinc", "Zinc", "mg/kg", 1),
        ("phosphorus", "Phosphorus", "mg/kg", 1),
        ("organic_chlorides", "Organic Chlorides", "mg/kg", 1),
        ("fame", "FAME content", "wt%", 2),
    )
    has_bio_fame = any(
        "fame" in norm and not norm["fame"]["op"] and norm["fame"]["num"] > 0.5
        for _, _, norm in valid
    )
    for k, lbl, unit, dp in mass_keys:
        if k == "fame" and has_bio_fame:
            pts = [(m_w, norm["fame"]["num"] if "fame" in norm else 0.0) for (_, _, norm), m_w in zip(valid, masses)]
        else:
            pts = [(m_w, norm[k]["num"]) for (_, _, norm), m_w in zip(valid, masses) if k in norm]
        if pts:
            m_sum = sum(w for w, _ in pts) or 1.0
            avg = round(sum(w * v for w, v in pts) / m_sum, dp)
            blended.append({"key": k, "label": lbl, "value": f"{avg:g}", "unit": unit})

    # 5. Volume-weighted specs (water, bsw, ccai)
    for k, lbl, unit, dp in (("water", "Water", "vol%", 2), ("bsw", "BS&W", "vol%", 2), ("ccai", "CCAI", "", 0)):
        pts = [(vol, norm[k]["num"]) for _, vol, norm in valid if k in norm]
        if pts:
            v_sum = sum(v for v, _ in pts) or 1.0
            avg = round(sum(v * val for v, val in pts) / v_sum, dp)
            blended.append({"key": k, "label": lbl, "value": f"{avg:g}", "unit": unit})

    # 6. Flash point (conservative minimum across components — light ends govern closed-cup flash)
    flash_pts = [norm["flash"] for _, _, norm in valid if "flash" in norm and "c_num" in norm["flash"]]
    if flash_pts:
        worst = min(flash_pts, key=lambda x: x["c_num"])
        scale = worst["pref_scale"]
        val = worst["f_num"] if scale == "F" else worst["c_num"]
        blended.append({"key": "flash", "label": "Flash point", "value": f"{val:g}", "unit": f"°{scale}"})

    # 7. Pour point (conservative maximum across components)
    pour_pts = [norm["pour"] for _, _, norm in valid if "pour" in norm and "c_num" in norm["pour"]]
    if pour_pts:
        worst_p = max(pour_pts, key=lambda x: x["c_num"])
        scale = worst_p["pref_scale"]
        val = worst_p["f_num"] if scale == "F" else worst_p["c_num"]
        blended.append({"key": "pour", "label": "Pour point", "value": f"{val:g}", "unit": f"°{scale}"})

    return blended + sed


# --------------------------------------------------------------------------- movement-level Platts evaluation

def _composite_specs_from_units(units: list[dict], visc_basis: str = "vol", *,
                               walther_slope=DEFAULT_WALTHER_SLOPE, model_config: dict | None = None) -> list[dict]:
    """Build a synthetic composite across delivery units, including those without a COA."""
    comps = []
    kwargs = {"visc_basis": visc_basis, "walther_slope": walther_slope, "model_config": model_config}
    for u in units:
        sp = _parse_specs_list(u.get("specs"))
        if quality_evidence.predicted(u) or u.get("predicted"):
            sp = synthetic_viscosity_specs(component_sediment_specs(sp, synthetic=True))
        vol = u.get("volume_bbl")
        comps.append((u.get("name") or f"Unit {u.get('id')}", float(vol) if vol is not None else None, sp))
    if all(v is not None and v > 0 for _, v, _ in comps):
        return blend_tank_specs(comps, **kwargs)

    # Preserve the historical fallback for non-sediment properties (including density).
    known = [(nm, v, sp) for nm, v, sp in comps if sp]
    use_vol = all(v is not None and v > 0 for _, v, _ in known)
    estimated = blend_tank_specs([(nm, v if use_vol else 1., sp) for nm, v, sp in known], **kwargs)
    other = [r for r in estimated if r["key"] not in SEDIMENT_LABELS and r["key"] != "visc50"]
    active = [(nm, v, sp) for nm, v, sp in comps if v is None or v > 0]
    if len(active) > 1 and any(v is None for _, v, _ in active):
        # Preserve a provisional estimate even when quantities are missing, but
        # never weight an inactive parcel or report a made-up coverage percentage.
        known_active = [(nm, v, sp) for nm, v, sp in active if sp]
        use_vol = all(v is not None for _, v, _ in known_active)
        provisional = blend_tank_specs([(nm, v if use_vol else 1., sp) for nm, v, sp in known_active], **kwargs)
        for r in provisional:
            if r["key"] == "visc50":
                other.append({**r, "coverage_volume_pct": None,
                              "visc_note": "; ".join(s for s in (r["visc_note"], "Parcel volume unknown; "
                                  "actual blend proportions and volume coverage unverified") if s)})
        return other  # Cannot infer relative mass coverage from unit counts.
    physical = blend_tank_specs([(nm, v or 1., sp) for nm, v, sp in active], **kwargs)
    return other + [r for r in physical if r["key"] in SEDIMENT_LABELS or r["key"] == "visc50"]


def _tank_receipts_between(ds, tank_id: str, sample_date: str, move_date: str, current_mid: int, today: date) -> dict:
    """Inbound oil entering `tank_id` after `sample_date` up through `move_date` (excluding `current_mid` and potentials)."""
    received_bbl = 0.0
    scheduled_bbl = 0.0
    same_sample_day_bbl = 0.0
    moves = []
    for m in ds.movements.values():
        if m["id"] == current_mid or m["is_potential"]:
            continue
        d_str = m["move_date"]
        if not (sample_date <= d_str <= move_date):
            continue
        # If on the same day as our delivery, only count movements listed BEFORE our delivery in sort_order
        if d_str == move_date:
            cur_m = ds.movements[current_mid]
            if (m.get("sort_order") or 0, m["id"]) > (cur_m.get("sort_order") or 0, current_mid):
                continue
        bbl = 0.0
        for leg in ds.legs.get(m["id"], []):
            if leg["tank_id"] == tank_id:
                eff = float(leg["actual_bbl"]) if leg.get("actual_bbl") is not None else float(leg.get("planned_bbl") or 0.0)
                if eff > 0:
                    if d_str == sample_date:
                        same_sample_day_bbl += eff
                        continue
                    bbl += eff
                    if leg.get("actual_bbl") is not None:
                        received_bbl += eff
                    else:
                        scheduled_bbl += eff
        if bbl > 0:
            moves.append({"move_code": m["move_code"], "move_date": d_str, "bbl": round(bbl, 1)})
    return {
        "total_bbl": round(received_bbl + scheduled_bbl, 1),
        "received_bbl": round(received_bbl, 1),
        "scheduled_bbl": round(scheduled_bbl, 1),
        "same_sample_day_bbl": round(same_sample_day_bbl, 1),
        "moves": moves,
    }


def evaluate_movement(ds, m: dict, today: date, *, model_config: dict | None = None) -> dict | None:
    """Evaluate outbound Platts `SELL` legs on upcoming pre-move movements (`move_date >= today`).
    Past deals (`move_date < today`) and completed/lifted deals are never evaluated against current shore-tank COAs.
    """
    if m.get("movement_type") == "BOOKOUT":
        return None
    move_day = date.fromisoformat(str(m["move_date"])[:10])
    stage = m.get("stage")
    if move_day < today or stage == "Actualized":
        return None
    mid = m["id"]
    deals = ds.deals.get(mid, [])
    sell_platts = [d for d in deals if d.get("side") == "SELL" and d.get("is_platts_window")]
    if not sell_platts:
        return None

    all_tlegs = ds.legs.get(mid, [])
    out_tlegs_all = []
    for leg in all_tlegs:
        eff = float(leg["actual_bbl"]) if leg.get("actual_bbl") is not None else float(leg.get("planned_bbl") or 0.0)
        if eff < 0:
            out_tlegs_all.append((leg, abs(eff)))

    forecasts = [u for u in ds.units.get(mid, []) if quality_evidence.predicted(u) or u.get("predicted")]
    units = [u for u in ds.units.get(mid, []) if not (quality_evidence.predicted(u) or u.get("predicted"))]
    load_inputs = [u if (u.get("sample_date") or "") <= m["move_date"] else {**u, "specs": []} for u in units]
    units_with_specs = [u for u in load_inputs if _parse_specs_list(u.get("specs"))]
    # Once a movement is Gauged ("In Progress"), the oil has already started lifting from the shore tank;
    # only evaluate if actual vessel/barge COAs were entered on the movement itself.
    if stage == "Gauged" and not units_with_specs:
        if not forecasts:
            return None
        out_tlegs_all = []  # never grade an already-lifting cargo from a current shore sample
    actualized = False

    leg_checks: list[dict] = []
    for d in sell_platts:
        fam = grade_family(d["grade"]) if d.get("grade") else None
        matched_tlegs = [
            (leg, vol) for leg, vol in out_tlegs_all
            if not fam or ds.tank_by_id.get(leg["tank_id"], {}).get("grade") == fam
        ] or out_tlegs_all

        fallback_tank_grade = (
            ds.tank_by_id.get(matched_tlegs[0][0]["tank_id"], {}).get("grade") if matched_tlegs else None
        )
        profile_code, profile, is_override = resolve_profile(d, fallback_tank_grade)
        sliders = {
            "api_slider": bool(d.get("api_slider")),
            "visc_slider": bool(d.get("visc_slider")),
            "flash_slider": bool(d.get("flash_slider")),
        }

        # --- 1. Pre-load Shore Tank / Blend evaluation ---
        tank_totals: dict[str, float] = {}
        for leg, vol in matched_tlegs:
            tank_totals[leg["tank_id"]] = tank_totals.get(leg["tank_id"], 0.0) + vol

        source_tanks = []
        blend_inputs = []
        missing_coa_tanks = []
        stale_alerts = []

        for tid, drawn_bbl in tank_totals.items():
            coa_row = quality_evidence.tank_sample(ds, tid, m["move_date"])
            if not coa_row or not coa_row.get("specs_list"):
                missing_coa_tanks.append(tid)
                source_tanks.append({"tank_id": tid, "drawn_bbl": round(drawn_bbl, 1), "has_coa": bool(coa_row),
                                     "document_id": coa_row.get("document_id") if coa_row else None,
                                     "sample_date": coa_row.get("sample_date") if coa_row else None,
                                     "missing": "enter COA readings" if coa_row else "no COA by movement date"})
                continue
            sp_list = coa_row["specs_list"]
            fresh = _tank_receipts_between(ds, tid, coa_row["sample_date"], m["move_date"], mid, today)
            is_stale = fresh["total_bbl"] > 0
            if is_stale or fresh["same_sample_day_bbl"] > 0 or quality_evidence.predicted(coa_row):
                sp_list = [{**s, "evidence": "inherited", "coverage_mass_pct": 0.0}
                           if s.get("key") in SEDIMENT_LABELS else s for s in sp_list]
            if is_stale and not actualized and not units_with_specs:
                if fresh["received_bbl"] > 0 and fresh["scheduled_bbl"] > 0:
                    msg = (f"Tank {tid} received +{fresh['received_bbl']:,.0f} bbl since its {coa_row['sample_date']} COA "
                           f"(plus +{fresh['scheduled_bbl']:,.0f} bbl scheduled before load) — re-sample before COA deadline")
                elif fresh["received_bbl"] > 0:
                    msg = f"Tank {tid} received +{fresh['received_bbl']:,.0f} bbl since its {coa_row['sample_date']} COA — re-sample before COA deadline"
                else:
                    msg = f"Tank {tid} is scheduled to receive +{fresh['scheduled_bbl']:,.0f} bbl before loading (after {coa_row['sample_date']} COA)"
                stale_alerts.append({
                    "severity": "warning",
                    "code": "stale_tank_coa",
                    "short": f"{tid} stale COA",
                    "text": msg,
                })
            source_tanks.append({
                "tank_id": tid,
                "drawn_bbl": round(drawn_bbl, 1),
                "has_coa": True,
                "document_id": coa_row.get("document_id"),
                "sample_date": coa_row["sample_date"],
                "lab": coa_row.get("lab"),
                "stale_bbl": fresh["total_bbl"],
                "freshness": fresh,
            })
            blend_inputs.append((tid, drawn_bbl, sp_list))

        shore_eval = None
        shore_label = None
        op_alerts: list[dict] = []

        if len(tank_totals) >= 2 and profile.get("forbid_hand_blend") and not actualized and not units_with_specs:
            t_list = " + ".join(tank_totals.keys())
            op_alerts.append({
                "severity": "warning",
                "code": "hand_blend",
                "short": "hand-blend",
                "text": f"Drawing from {len(tank_totals)} shore tanks ({t_list}): Platts USGC 0.5%S MOC prohibits hand blends without a certified blended tank COA",
            })

        if len(blend_inputs) == 1 and not missing_coa_tanks:
            tid0 = blend_inputs[0][0]
            sdate0 = source_tanks[0]["sample_date"]
            shore_label = f"Tank {tid0} COA ({sdate0})"
            shore_eval = evaluate_specs(blend_inputs[0][2], profile_code, sliders, model_config=model_config)
        elif len(blend_inputs) >= 1:
            blended_sp = blend_tank_specs(blend_inputs + [(tid, tank_totals[tid], []) for tid in missing_coa_tanks],
                                          model_config=model_config)
            t_parts = [f"{tid} ({vol / 1000.0:g} kb)" for tid, vol, _ in blend_inputs]
            shore_label = (f"Predicted blend: {' + '.join(t_parts)}" if len(blend_inputs) >= 2
                           else f"Tank {blend_inputs[0][0]} COA (partial; {', '.join(missing_coa_tanks)} no COA)")
            shore_eval = evaluate_specs(blended_sp, profile_code, sliders, synthetic=True, model_config=model_config)

        op_alerts.extend(stale_alerts)
        if missing_coa_tanks and not units_with_specs and not actualized:
            op_alerts.append({
                "severity": "info",
                "code": "missing_tank_coa",
                "short": "no tank COA",
                "text": f"No shore tank COA on file yet for {', '.join(missing_coa_tanks)}",
            })

        # --- 2. Post-load Vessel / Barge & Composite evaluation ---
        loaded_eval = None
        loaded_label = None
        unit_breach_alerts: list[dict] = []

        if len(units_with_specs) == 1 and len(load_inputs) == 1:
            u0 = units_with_specs[0]
            loaded_label = f"{u0['name']} " + ("COA" if u0.get("document_id") else "entered specs") + (f" ({u0['sample_date']})" if u0.get("sample_date") else "")
            loaded_eval = evaluate_specs(_parse_specs_list(u0.get("specs")), profile_code, sliders, model_config=model_config)
        elif units_with_specs:
            comp_sp = _composite_specs_from_units(load_inputs, model_config=model_config)
            loaded_label = f"Composite ({len(units_with_specs)}/{len(load_inputs)} barges/units with specs)"
            loaded_eval = evaluate_specs(comp_sp, profile_code, sliders, synthetic=True, model_config=model_config)
            # Also check each individual barge so a single off-spec barge isn't hidden by a passing average!
            comp_breach_keys = {r["key"] for r in loaded_eval["breaches"]}
            for u in units_with_specs:
                u_ev = evaluate_specs(_parse_specs_list(u.get("specs")), profile_code, sliders, model_config=model_config)
                for br in u_ev["breaches"]:
                    if br["key"] not in comp_breach_keys:
                        unit_breach_alerts.append({
                            "severity": "danger",
                            "code": "unit_offspec",
                            "short": f"{u['name']} {br['short']}",
                            "text": f"{u['name']} is off-spec on {br['label']}: {br['reading']} ({br['limit']}) on the individual unit COA",
                        })

        # Primary evaluation: loaded units supersede pre-load shore prediction once barge COAs are in
        primary = loaded_eval if loaded_eval is not None else shore_eval
        primary_source = loaded_label if loaded_eval is not None else shore_label

        # A saved outbound forecast is a comparison, not another loaded parcel or a
        # lab certificate. It must not hide a real shore breach, or borrow a shore pass.
        forecast_rows = {}
        if forecasts and not loaded_eval and profile.get("require_tsp"):
            predicted_specs = _parse_specs_list(forecasts[0].get("specs")) if len(forecasts) == 1 else []
            predicted_eval = evaluate_specs(predicted_specs, profile_code, synthetic=True)
            forecast_rows["tsp"] = predicted_eval["by_key"]["tsp"]
            loaded_label = "Cargo forecast only — no representative cargo COA"
            primary_source = primary_source or loaded_label
            op_alerts.append(_unverified_sediment_alert(forecast_rows["tsp"]))

        all_alerts = [
            *unit_breach_alerts,
            *(primary["alerts"] if primary else []),
            *op_alerts,
        ]
        warn_or_danger_alerts = [a for a in all_alerts if a["severity"] in ("danger", "warning")]
        danger_alerts = [a for a in all_alerts if a["severity"] == "danger"]

        if (primary and primary["status"] == "fail") or danger_alerts:
            leg_status = "fail"
        elif (primary and primary["status"] == "warn") or warn_or_danger_alerts:
            leg_status = "warn"
        elif primary and primary["status"] == "ok":
            leg_status = "ok"
        else:
            leg_status = "pending"

        # Build merged side-by-side scorecard rows for the Movement Drawer
        row_keys_order = [r["key"] for r in profile["rules"]] + ["ulo", "organic_chlorides", "fame"]
        shore_map = shore_eval["by_key"] if shore_eval else {}
        loaded_map = loaded_eval["by_key"] if loaded_eval else forecast_rows
        merged_rows = []
        for rk in row_keys_order:
            sr = shore_map.get(rk)
            lr = loaded_map.get(rk)
            if not sr and not lr:
                continue
            active_r = lr if loaded_eval is not None or rk in forecast_rows else sr
            # Keep every non-ok row plus the headline fuel-oil specs so the scorecard stays compact & scannable
            if (active_r and active_r["status"] != "ok") or (sr and sr["status"] != "ok") or rk in CORE_KEYS:
                ref = active_r or lr or sr
                st = active_r["status"] if active_r else "missing"
                merged_rows.append({
                    "key": rk,
                    "label": ref["label"],
                    "short": ref["short"],
                    "limit": ref["limit"],
                    "shore_reading": sr["reading"] if sr else None,
                    "shore_status": sr["status"] if sr else None,
                    "loaded_reading": lr["reading"] if lr else None,
                    "loaded_status": lr["status"] if lr else None,
                    "status": st,
                    "note": active_r["note"] if active_r else None,
                    **({k: active_r[k] for k in ("method", "coverage_mass_pct", "evidence")} if
                       active_r and rk in SEDIMENT_LABELS else {}),
                    **({k: active_r[k] for k in ("evidence", "viscosity_sources", "coverage_volume_pct")}
                       if active_r and rk == "visc50" else {}),
                    **({f"{side}_{k}": row[k] for side, row in (("shore", sr), ("loaded", lr)) if row
                        for k in ("evidence", "viscosity_sources", "note")} if rk == "visc50" else {}),
                    **({f"{side}_{k}": row[k] for side, row in (("shore", sr), ("loaded", lr)) if row
                        for k in ("evidence", "coverage_mass_pct", "note")} if rk in SEDIMENT_LABELS else {}),
                })

        leg_checks.append({
            "deal_id": d["id"],
            "counterparty": d.get("counterparty"),
            "grade": d.get("grade"),
            "profile_code": profile_code,
            "profile_name": profile["name"],
            "profile_short": profile["short_name"],
            "profile_symbols": profile["symbols"],
            "profile_basis": profile["basis"],
            "is_override": is_override,
            "status": leg_status,
            "primary_source": primary_source,
            "shore_label": shore_label,
            "loaded_label": loaded_label,
            "source_tanks": source_tanks,
            "rows": merged_rows,
            "breaches": primary["breaches"] if primary else [],
            "warnings": primary["warnings"] if primary else [],
            "slider_rows": primary["slider_rows"] if primary else [],
            "alerts": all_alerts,
        })

    # Aggregate across all Platts SELL legs on the movement
    rank = {"fail": 0, "warn": 1, "ok": 2, "pending": 3}
    worst_leg = min(leg_checks, key=lambda lc: rank[lc["status"]])
    overall_status = worst_leg["status"]

    # Build board warning (for domain.analyze / Flags column / To Do tab) strictly when an upcoming
    # Platts outbound deal's assigned tank, blend, or barge COA is off-spec (status == "fail").
    board_warning = None
    if overall_status == "fail":
        fail_shorts: list[str] = []
        fail_details: list[str] = []

        for lc in leg_checks:
            src_tag = f" ({lc['primary_source']})" if lc.get("primary_source") else ""
            for br in lc["breaches"]:
                if br["short"] not in fail_shorts:
                    fail_shorts.append(br["short"])
                fail_details.append(f"{br['label']} {br['reading']} vs {br['limit']}{src_tag}")
            for al in lc["alerts"]:
                if al["severity"] == "danger":
                    if al["short"] not in fail_shorts:
                        fail_shorts.append(al["short"])
                    fail_details.append(al["text"])

        short_chip = f"Platts: {', '.join(fail_shorts[:2])}" + ("…" if len(fail_shorts) > 2 else "")
        title = f"Platts off-spec ({worst_leg['profile_short']}): {', '.join(fail_shorts)}"
        detail = "; ".join(dict.fromkeys(fail_details))
        board_warning = {
            "code": "platts_spec",
            "severity": "danger",
            "title": title,
            "detail": detail,
            "short": short_chip,
        }

    # Concise multi-line tooltip for the Platts pill in the schedule's Movement column
    tip_lines = []
    for lc in leg_checks:
        who = f" → {lc['counterparty']}" if lc.get("counterparty") else ""
        head = f"{lc['profile_name']}{who}"
        if lc["primary_source"]:
            head += f" · {lc['primary_source']}"
        tip_lines.append(head)
        for br in lc["breaches"]:
            tip_lines.append(f"  ✗ OFF-SPEC {br['label']}: {br['reading']} (Platts {br['limit']})")
        for al in lc["alerts"]:
            prefix = "✗" if al["severity"] == "danger" else ("⚠" if al["severity"] == "warning" else "ℹ")
            tip_lines.append(f"  {prefix} {al['text']}")
        for wr in lc["warnings"]:
            tip_lines.append(f"  ⚠ Near limit {wr['label']}: {wr['reading']} (Platts {wr['limit']})")
        for sl in lc["slider_rows"]:
            tip_lines.append(f"  ⇄ {sl['label']}: {sl['reading']} ({sl['note']})")
        if lc["status"] == "ok" and not lc["slider_rows"]:
            tip_lines.append("  ✓ All checked specs within Platts limits")
        elif lc["status"] == "pending" and not lc["alerts"]:
            tip_lines.append("  ℹ Assign outbound shore tank or file COA to check specs")

    return {
        "status": overall_status,
        "profile_code": worst_leg["profile_code"],
        "profile_name": worst_leg["profile_name"],
        "profile_short": worst_leg["profile_short"],
        "primary_source": worst_leg["primary_source"],
        "tooltip": "\n".join(tip_lines),
        "board_warning": board_warning,
        "legs": leg_checks,
    }
