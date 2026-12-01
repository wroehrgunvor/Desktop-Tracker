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

_NIL_RE = re.compile(r"^\s*(?:nil|none|nd|n\.d\.|bdl|neg|negative|trace)\s*$", re.I)
_PREFIX_NUM_RE = re.compile(r"^\s*([<>≤≥])?\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*(°?\s*[CF])?\s*$", re.I)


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
            {"key": "sediment", "label": "TSP / Sediment", "unit": "wt%", "max": 0.10, "guard_max": 0.08, "short": "TSP"},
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
            {"key": "sediment", "label": "Total Sediment", "unit": "wt%", "max": 0.10, "guard_max": 0.08, "short": "TSP"},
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

CORE_KEYS = ("sulfur", "visc50", "density_api", "api", "flash", "alsi", "water", "sediment")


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


def _extract_normalized(specs: list[dict]) -> dict:
    """Extract normalized readings from a COA specs list for evaluation and display."""
    parsed_list = _parse_specs_list(specs)
    overridden_keys = {s.get("key") for s in parsed_list if s.get("key") and s.get("_override")}
    by_key = {s.get("key"): s for s in parsed_list if s.get("key")}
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

    out: dict[str, dict] = {}

    for key, row in by_key.items():
        parsed = _parse_reading(row.get("value"), row.get("unit"))
        if not parsed:
            continue
        op, num, scale = parsed
        unit = (row.get("unit") or "").strip()
        out[key] = {"op": op, "num": num, "scale": scale, "unit": unit, "raw": str(row.get("value")).strip()}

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

    # Temperature normalization for flash & pour
    for tkey in ("flash", "pour"):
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


def evaluate_specs(specs: list[dict], profile_code: str, sliders: dict | None = None) -> dict:
    """Evaluate a COA `specs` list against `PLATTS_PROFILES[profile_code]`."""
    profile = PLATTS_PROFILES.get(profile_code, PLATTS_PROFILES["USGC_MF_05"])
    sliders = sliders or {}
    norm = _extract_normalized(specs)
    spec_count = sum(1 for k in norm if not k.startswith("_"))

    rows: list[dict] = []
    extra_alerts: list[dict] = []

    for rule in profile["rules"]:
        rkey = rule["key"]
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
                    if rkey == "visc50" and any(k in norm for k in ("visc40", "visc100", "visc")):
                        alt_k = next(k for k in ("visc100", "visc40", "visc") if k in norm)
                        alt_lbl = {"visc100": "100°C", "visc40": "40°C", "visc": "unstated temp"}[alt_k]
                        extra_alerts.append({
                            "severity": "warning",
                            "code": "visc_temp",
                            "short": "Visc temp",
                            "text": f"COA reports viscosity at {alt_lbl} ({norm[alt_k]['raw']} cSt) instead of 50°C required by Platts",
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

        rows.append({
            "key": rkey,
            "label": rule["label"],
            "short": rule["short"],
            "reading": disp,
            "limit": limit_str,
            "status": st,  # 'ok' | 'warn' | 'slider' | 'fail'
            "note": note,
        })

    # ISO 8217 Used Lubricating Oil (ULO) rule: Ca > 30 with Zn > 15 or P > 15 mg/kg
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
                "limit": "No ULO (Ca≤30 or Zn,P≤15)",
                "status": "fail",
                "note": "Exceeds ISO 8217 Used Lubricating Oil fingerprint limits",
            })

    # Mandatory TSP test on Platts USGC 0.5%S Marine Fuel (ISO PAS 23263:2019)
    if profile.get("require_tsp") and spec_count >= 3 and "sediment" not in norm:
        extra_alerts.append({
            "severity": "info",
            "code": "missing_tsp",
            "short": "no TSP",
            "text": "Missing Total Sediment (TSP) on COA — Platts 0.5%S Marine Fuel expects a complete TSP test (ISO PAS 23263)",
        })

    breaches = [r for r in rows if r["status"] == "fail"]
    warns = [r for r in rows if r["status"] == "warn"]
    slider_rows = [r for r in rows if r["status"] == "slider"]
    warn_alerts = [a for a in extra_alerts if a["severity"] in ("danger", "warning")]
    overall = "fail" if breaches else ("warn" if (warns or warn_alerts) else ("ok" if rows else "pending"))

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


# --------------------------------------------------------------------------- multi-tank shore blend prediction

def _vbi_from_cst(v: float) -> float:
    """Refutas Viscosity Blending Index for kinematic viscosity in cSt (valid for v > 0.2 cSt)."""
    return 14.534 * math.log(math.log(max(v, 0.25) + 0.8)) + 10.975


def _cst_from_vbi(vbi: float) -> float:
    return math.exp(math.exp((vbi - 10.975) / 14.534)) - 0.8


def blend_tank_specs(components: list[tuple[str, float, list[dict]]]) -> list[dict]:
    """Predict blended COA specs from `[(tank_id, drawn_bbl, specs_list), ...]` using petroleum blending rules."""
    valid = [(tid, float(vol), _extract_normalized(sp)) for tid, vol, sp in components if vol > 0 and sp]
    if not valid:
        return []
    if len(valid) == 1:
        return _parse_specs_list(components[0][2])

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

    # 3. Viscosity @ 50°C via Refutas VBI (mass-weighted)
    visc_items = [(m_w, norm["visc50"]["num"]) for (_, _, norm), m_w in zip(valid, masses)
                  if "visc50" in norm and not norm["visc50"]["op"] and norm["visc50"]["num"] > 0.25]
    if visc_items:
        m_sum = sum(w for w, _ in visc_items) or 1.0
        b_vbi = sum(w * _vbi_from_cst(v) for w, v in visc_items) / m_sum
        b_visc = round(_cst_from_vbi(b_vbi), 1)
        blended.append({"key": "visc50", "label": "Viscosity @ 50°C", "value": f"{b_visc:g}", "unit": "cSt"})

    # 4. Mass-weighted specs
    mass_keys = (
        ("sulfur", "Sulfur", "wt%", 3),
        ("sediment", "Sediment", "wt%", 2),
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
    )
    for k, lbl, unit, dp in mass_keys:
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

    return blended


# --------------------------------------------------------------------------- movement-level Platts evaluation

def _composite_specs_from_units(units: list[dict]) -> list[dict]:
    """Build a synthetic composite `specs` list across 2+ delivery units for spec evaluation."""
    comps = []
    for u in units:
        sp = _parse_specs_list(u.get("specs"))
        if not sp:
            continue
        vol = u.get("volume_bbl")
        w = float(vol) if (vol is not None and float(vol) > 0) else 1.0
        comps.append((u.get("name") or f"Unit {u.get('id')}", w, sp))
    if not comps:
        return []
    # When all units with specs lack positive volume, equal weights (1.0) are already set;
    # if some have volume and some don't, fall back to equal weight so a blank volume doesn't zero out a barge.
    raw_vols = [u.get("volume_bbl") for u in units if _parse_specs_list(u.get("specs"))]
    if not all(v is not None and float(v) > 0 for v in raw_vols):
        comps = [(nm, 1.0, sp) for nm, _, sp in comps]
    return blend_tank_specs(comps)


def _tank_receipts_between(ds, tank_id: str, sample_date: str, move_date: str, current_mid: int, today: date) -> dict:
    """Inbound oil entering `tank_id` after `sample_date` up through `move_date` (excluding `current_mid` and potentials)."""
    received_bbl = 0.0
    scheduled_bbl = 0.0
    moves = []
    for m in ds.movements.values():
        if m["id"] == current_mid or m["is_potential"]:
            continue
        d_str = m["move_date"]
        if not (sample_date < d_str <= move_date):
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
                    bbl += eff
        if bbl > 0:
            if d_str <= today.isoformat():
                received_bbl += bbl
            else:
                scheduled_bbl += bbl
            moves.append({"move_code": m["move_code"], "move_date": d_str, "bbl": round(bbl, 1)})
    return {
        "total_bbl": round(received_bbl + scheduled_bbl, 1),
        "received_bbl": round(received_bbl, 1),
        "scheduled_bbl": round(scheduled_bbl, 1),
        "moves": moves,
    }


def evaluate_movement(ds, m: dict, today: date) -> dict | None:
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

    units = ds.units.get(mid, [])
    units_with_specs = [u for u in units if _parse_specs_list(u.get("specs"))]
    # Once a movement is Gauged ("In Progress"), the oil has already started lifting from the shore tank;
    # only evaluate if actual vessel/barge COAs were entered on the movement itself.
    if stage == "Gauged" and not units_with_specs:
        return None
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
            coa_row = ds.tank_coas.get(tid)
            if not coa_row or not coa_row.get("specs_list"):
                missing_coa_tanks.append(tid)
                source_tanks.append({"tank_id": tid, "drawn_bbl": round(drawn_bbl, 1), "has_coa": False})
                continue
            sp_list = coa_row["specs_list"]
            fresh = _tank_receipts_between(ds, tid, coa_row["sample_date"], m["move_date"], mid, today)
            is_stale = fresh["total_bbl"] > 0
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
                "sample_date": coa_row["sample_date"],
                "lab": coa_row.get("lab"),
                "stale_bbl": fresh["total_bbl"],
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
            sdate0 = ds.tank_coas[tid0]["sample_date"]
            shore_label = f"Tank {tid0} COA ({sdate0})"
            shore_eval = evaluate_specs(blend_inputs[0][2], profile_code, sliders)
        elif len(blend_inputs) >= 1:
            blended_sp = blend_tank_specs(blend_inputs)
            t_parts = [f"{tid} ({vol / 1000.0:g} kb)" for tid, vol, _ in blend_inputs]
            shore_label = (f"Predicted blend: {' + '.join(t_parts)}" if len(blend_inputs) >= 2
                           else f"Tank {blend_inputs[0][0]} COA (partial; {', '.join(missing_coa_tanks)} no COA)")
            shore_eval = evaluate_specs(blended_sp, profile_code, sliders)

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

        if len(units_with_specs) == 1:
            u0 = units_with_specs[0]
            loaded_label = f"{u0['name']} COA" + (f" ({u0['sample_date']})" if u0.get("sample_date") else "")
            loaded_eval = evaluate_specs(_parse_specs_list(u0.get("specs")), profile_code, sliders)
        elif len(units_with_specs) >= 2:
            comp_sp = _composite_specs_from_units(units_with_specs)
            loaded_label = f"Composite ({len(units_with_specs)} barges/units)"
            loaded_eval = evaluate_specs(comp_sp, profile_code, sliders)
            # Also check each individual barge so a single off-spec barge isn't hidden by a passing average!
            comp_breach_keys = {r["key"] for r in loaded_eval["breaches"]}
            for u in units_with_specs:
                u_ev = evaluate_specs(_parse_specs_list(u.get("specs")), profile_code, sliders)
                for br in u_ev["breaches"]:
                    if br["key"] not in comp_breach_keys:
                        unit_breach_alerts.append({
                            "severity": "danger",
                            "code": "unit_offspec",
                            "short": f"{u['name']} {br['short']}",
                            "text": f"{u['name']} is off-spec on {br['label']}: {br['reading']} ({br['limit']}), even though the multi-barge composite passes",
                        })

        # Primary evaluation: loaded units supersede pre-load shore prediction once barge COAs are in
        primary = loaded_eval if loaded_eval is not None else shore_eval
        primary_source = loaded_label if loaded_eval is not None else shore_label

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
        row_keys_order = [r["key"] for r in profile["rules"]] + ["ulo"]
        shore_map = shore_eval["by_key"] if shore_eval else {}
        loaded_map = loaded_eval["by_key"] if loaded_eval else {}
        merged_rows = []
        for rk in row_keys_order:
            sr = shore_map.get(rk)
            lr = loaded_map.get(rk)
            if not sr and not lr:
                continue
            active_r = lr if loaded_eval is not None else sr
            # Keep every non-ok row plus the headline fuel-oil specs so the scorecard stays compact & scannable
            if (active_r and active_r["status"] != "ok") or (sr and sr["status"] != "ok") or rk in CORE_KEYS:
                ref = active_r or lr or sr
                st = active_r["status"] if active_r else "ok"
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
