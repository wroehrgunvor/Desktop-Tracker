"""Certificates of analysis (COA / COQ): the specs a tank's latest certificate gives, and how current it is.

Reading is best-effort: labs lay their certificates out differently, so whatever is found in the file's
text is only ever a proposal that the user checks before it is saved. Nothing in this module writes.
"""
from __future__ import annotations

import math
import re
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .constants import API_MAX, API_MIN, INSPECTORS, api_from_sg, sg_from_api
from .domain import effective_bbl, parse_date

MAX_SPECS = 60
COA_DOC_TYPES = ("COA", "COQ")


# --------------------------------------------------------------------------- what a certificate reports

def _viscosity_key(line: str) -> str:
    """Viscosity is quoted at a temperature; the temperature decides which spec it is."""
    if re.search(r"\b50\s*(?:°|deg\.?)?\s*C\b|\b122\s*(?:°|deg\.?)?\s*F\b", line, re.I):
        return "visc50"
    if re.search(r"\b40\s*(?:°|deg\.?)?\s*C\b|\b104\s*(?:°|deg\.?)?\s*F\b", line, re.I):
        return "visc40"
    if re.search(r"\b100\s*(?:°|deg\.?)?\s*C\b|\b212\s*(?:°|deg\.?)?\s*F\b", line, re.I):
        return "visc100"
    return "visc"


# key: (label, usual unit, plausible range). The order is the order specs are shown in.
SPECS = {
    "api": ("API gravity", "°API", (-5, 70)),
    "sg": ("Specific gravity", "", (0.6, 1.3)),
    "density": ("Density @ 15°C", "kg/m³", (0.6, 1300)),
    "visc50": ("Viscosity @ 50°C", "cSt", (0.3, 100000)),
    "visc40": ("Viscosity @ 40°C", "cSt", (0.3, 100000)),
    "visc100": ("Viscosity @ 100°C", "cSt", (0.3, 100000)),
    "visc": ("Viscosity", "cSt", (0.3, 100000)),
    "sulfur": ("Sulfur", "wt%", (0, 10)),
    "flash": ("Flash point", "", (-40, 700)),
    "pour": ("Pour point", "", (-80, 200)),
    "cloud": ("Cloud point", "", (-80, 200)),
    "cfpp": ("Cold filter plugging point", "", (-80, 150)),
    "aniline": ("Aniline point", "", (-40, 400)),
    "water": ("Water", "vol%", (0, 100)),
    "bsw": ("BS&W", "vol%", (0, 100)),
    "tsp": ("TSP (potential total sediment)", "wt%", (0, 10)),
    "tsa": ("TSA (accelerated total sediment)", "wt%", (0, 10)),
    "tse": ("TSE (existent total sediment)", "wt%", (0, 10)),
    "sediment": ("Sediment (unspecified)", "wt%", (0, 10)),
    "ash": ("Ash", "wt%", (0, 10)),
    "carbon": ("Carbon residue", "wt%", (0, 40)),
    "asphaltenes": ("Asphaltenes", "wt%", (0, 40)),
    "asphaltenes_c5": ("C5 asphaltenes", "wt%", (0, 100)),
    "asphaltenes_c7": ("C7 asphaltenes", "wt%", (0, 100)),
    "saturates": ("Saturates (SARA)", "wt%", (0, 100)),
    "n_paraffins": ("n-Paraffins", "wt%", (0, 100)),
    "aromatics": ("Aromatics", "wt%", (0, 100)),
    "resins": ("Resins", "wt%", (0, 100)),
    "sbn": ("Solubility Blending Number (SBN)", "", (0, 250)),
    "in_num": ("Insolubility Number (IN)", "", (0, 150)),
    "s_value": ("S-value (ASTM D7157)", "", (0.5, 10)),
    "p_value": ("P-value (Shell stability)", "", (0.5, 10)),
    "spot_test": ("Spot test (ASTM D4740)", "rating", (1, 5)),
    "bmci": ("BMCI (aromaticity index)", "", (0, 200)),
    "vgc": ("VGC (viscosity-gravity constant)", "", (0.70, 1.20)),
    "watson_k": ("Watson K factor", "", (8, 15)),
    "fame": ("FAME content", "wt%", (0, 100)),
    "net_energy": ("Net specific energy", "MJ/kg", (25, 50)),
    "gross_energy": ("Gross specific energy", "MJ/kg", (25, 55)),
    "cetane_index": ("Cetane index", "", (10, 90)),
    "cetane_number": ("Cetane number", "", (10, 100)),
    "lubricity": ("Lubricity (WSD @ 60°C)", "µm", (100, 1000)),
    "oxidation_stability": ("Oxidation stability (ISO 12205)", "g/m³", (0, 500)),
    "oxidation_stability_h": ("Oxidation stability (EN 15751)", "h", (0, 200)),
    "vanadium": ("Vanadium", "mg/kg", (0, 3000)),
    "sodium": ("Sodium", "mg/kg", (0, 3000)),
    "alsi": ("Aluminium + silicon", "mg/kg", (0, 3000)),
    "aluminium": ("Aluminium", "mg/kg", (0, 3000)),
    "silicon": ("Silicon", "mg/kg", (0, 3000)),
    "calcium": ("Calcium", "mg/kg", (0, 3000)),
    "zinc": ("Zinc", "mg/kg", (0, 3000)),
    "phosphorus": ("Phosphorus", "mg/kg", (0, 3000)),
    "nickel": ("Nickel", "mg/kg", (0, 3000)),
    "iron": ("Iron", "mg/kg", (0, 3000)),
    "h2s": ("H2S", "ppm", (0, 5000)),
    "h2s_vapor": ("H2S (vapor)", "ppm", (0, 50000)),
    "tan": ("Acid number", "mg KOH/g", (0, 30)),
    "ccai": ("CCAI", "", (700, 1000)),
    "potassium": ("Potassium", "mg/kg", (0, 3000)),
    "copper": ("Copper", "mg/kg", (0, 3000)),
    "organic_chlorides": ("Organic Chlorides", "mg/kg", (0, 5000)),
    "chlorides": ("Chlorides", "mg/kg", (0, 5000)),
    "nitrogen": ("Nitrogen", "mg/kg", (0, 50000)),
}
CATALOG = [{"key": k, "label": label, "unit": unit} for k, (label, unit, _) in SPECS.items()]
_LABEL_TO_KEY = {label.lower(): k for k, (label, _, _) in SPECS.items()}
_ALIASES = {
    "api": "api",
    "api grav": "api",
    "sg": "sg",
    "sp gr": "sg",
    "sp. gr.": "sg",
    "specific gravity 60/60": "sg",
    "dens": "density",
    "visc 50": "visc50",
    "visc 50c": "visc50",
    "visc 50°c": "visc50",
    "visc @ 50c": "visc50",
    "visc @ 50°c": "visc50",
    "viscosity 50c": "visc50",
    "viscosity 50°c": "visc50",
    "viscosity @ 50c": "visc50",
    "visc 40": "visc40",
    "visc 40c": "visc40",
    "visc 40°c": "visc40",
    "visc @ 40c": "visc40",
    "visc 100": "visc100",
    "visc 100c": "visc100",
    "visc 100°c": "visc100",
    "visc @ 100c": "visc100",
    "visc @ 100°c": "visc100",
    "viscosity 100c": "visc100",
    "viscosity 100°c": "visc100",
    "s": "sulfur",
    "sulphur": "sulfur",
    "flash": "flash",
    "pour": "pour",
    "cloud": "cloud",
    "cfpp": "cfpp",
    "cold filter plugging point": "cfpp",
    "aniline": "aniline",
    "bs&w": "bsw",
    "bsw": "bsw",
    "sed": "sediment",
    "sediment": "sediment",
    "total sediment": "sediment",
    "tsp / sediment": "sediment",  # historical display label, not a reported test
    "mcr": "carbon",
    "ccr": "carbon",
    "micro carbon": "carbon",
    "micro carbon residue": "carbon",
    "conradson carbon": "carbon",
    "conradson carbon residue": "carbon",
    "carbon residue (mcr)": "carbon",
    "asph": "asphaltenes",
    "asphaltene": "asphaltenes",
    "saturates": "saturates",
    "total saturates": "saturates",
    "sbn": "sbn",
    "solubility blending number": "sbn",
    "in": "in_num",
    "in_num": "in_num",
    "insolubility number": "in_num",
    "s-value": "s_value",
    "s value": "s_value",
    "p-value": "p_value",
    "p value": "p_value",
    "peptization value": "p_value",
    "spot": "spot_test",
    "spot test": "spot_test",
    "spot rating": "spot_test",
    "d4740": "spot_test",
    "bmci": "bmci",
    "bureau of mines correlation index": "bmci",
    "vgc": "vgc",
    "viscosity gravity constant": "vgc",
    "viscosity-gravity constant": "vgc",
    "watson k": "watson_k",
    "watson factor": "watson_k",
    "uop k": "watson_k",
    "kw": "watson_k",
    "fame": "fame",
    "fame content": "fame",
    "fatty acid methyl ester": "fame",
    "fatty acid methyl esters": "fame",
    "biodiesel": "fame",
    "net specific energy": "net_energy",
    "net heat of combustion": "net_energy",
    "lhv": "net_energy",
    "lower heating value": "net_energy",
    "gross specific energy": "gross_energy",
    "gross heat of combustion": "gross_energy",
    "hhv": "gross_energy",
    "higher heating value": "gross_energy",
    "cetane index": "cetane_index",
    "ci": "cetane_index",
    "cetane number": "cetane_number",
    "derived cetane number": "cetane_number",
    "dcn": "cetane_number",
    "icn": "cetane_number",
    "lubricity": "lubricity",
    "wsd": "lubricity",
    "wear scar diameter": "lubricity",
    "oxidation stability": "oxidation_stability",
    "oxidation stability (en 15751)": "oxidation_stability_h",
    "en 15751": "oxidation_stability_h",
    "v": "vanadium",
    "na": "sodium",
    "al+si": "alsi",
    "al + si": "alsi",
    "cat fines": "alsi",
    "aluminum + silicon": "alsi",
    "al": "aluminium",
    "aluminum": "aluminium",
    "si": "silicon",
    "ca": "calcium",
    "zn": "zinc",
    "p": "phosphorus",
    "ni": "nickel",
    "fe": "iron",
    "k": "potassium",
    "cu": "copper",
    "cl": "chlorides",
    "organic chlorides": "organic_chlorides",
    "organic chloride": "organic_chlorides",
    "org cl": "organic_chlorides",
    "org chlorides": "organic_chlorides",
    "total chlorides": "chlorides",
    "h2s vapor": "h2s_vapor",
    "h2s (vapor)": "h2s_vapor",
    "tan": "tan",
}

_SED = r"(?:total[\s-]+)?sediment"
_AGING = r"ag(?:e)?ing"
_JOIN = r"[\s,()\-:]+"
_ASSAY_NAMES = [
    (key, rf"\b(?:{adj}[\s-]+{_SED}|{_SED}{_JOIN}{adj}|{key})\b"
          + (rf"|\b{_SED}{_JOIN}(?:(?:after|by){_JOIN})?{aging}{_JOIN}{_AGING}\b" if aging else ""))
    for key, adj, aging in (("tsp", "potential", "thermal"), ("tsa", "accelerated", "chemical"),
                            ("tse", "existent", None))
] + [
    (key, rf"\b(?:{solvent}[\s-]+(?:insolubles?|asphaltenes?)|asphaltenes?{_JOIN}(?:(?:by|in){_JOIN})?{solvent})\b")
    for key, solvent in (("asphaltenes_c5", r"(?:c[\s-]*5|(?:n[\s-]*)?pentane)"),
                         ("asphaltenes_c7", r"(?:c[\s-]*7|(?:n[\s-]*)?heptane)"))
] + [
    ("saturates", r"\b(?:total\s+)?saturat(?:es|ed\s+hydrocarbons?)\b"),
    ("n_paraffins", r"\b(?:n[\s-]*|normal[\s-]+)paraffins?\b"),
    ("aromatics", r"\b(?:total\s+)?aromatics\b"),
    ("resins", r"\bresins\b"),
    ("sbn", r"\bsolubility\s+blending\s+(?:number|no\.?)\b|\bS_?BN\b"),
    ("in_num", r"\binsolubility\s+(?:number|no\.?)\b|\bI_N\b"),
    ("s_value", r"\bS[\s-]+value\b"),
    ("p_value", r"\bP[\s-]+value\b|\bpeptization\s+value\b|\bSMS[\s-]*1600\b"),
    ("spot_test", r"\bspot\s*(?:test|rating|compatibility|number|no\.?)\b|\bASTM\s*D[\s-]*4740\b"),
    ("bmci", r"\bBMCI\b|bureau\s+of\s+mines\s+correlation\s+index"),
    ("vgc", r"\bVGC\b|viscosity[\s-]+gravity\s+constant"),
    ("watson_k", r"\b(?:watson|uop)\s*k(?:\s+factor)?\b|\bK_?W\b"),
    ("sediment", rf"\b{_SED}(?:\s+by\s+extraction)?\b"),
    ("asphaltenes", r"\basphaltenes?\b"),
]
_ASSAY_RES = [(k, re.compile(p, re.I)) for k, p in _ASSAY_NAMES]
_ASSAY_KEYS = {k for k, _ in _ASSAY_NAMES}
_AMBIGUOUS_SED = re.compile(r"\btsp\s*/\s*(?:total\s+)?sediment\b", re.I)

# How each spec is named on a certificate, most specific first (H2S before sulfur, BS&W before water...).
_NAMES = [
    ("h2s_vapor", r"hydrogen\s+sul(?:f|ph)ide[^\n]*\bvapo(?:u)?r\b|\bH2S\b[^\n]*\bvapo(?:u)?r\b"),
    ("h2s", r"hydrogen\s+sul(?:f|ph)ide|\bH2S\b"),
    ("bsw", r"\bBS\s*&\s*W\b|sediment\s*(?:and|&)\s*water|water\s*(?:and|&)\s*sediment"),
    ("alsi", r"alumin(?:i)?um\s*(?:\+|plus|and|&)\s*silicon|\bAl\s*\+\s*Si\b"),
    ("sg", r"\b(?:specific|relative)\s+(?:gravity|density)\b|\bsp\.?\s*gr\b\.?"),
    ("api", r"\bAPI\s*(?:gravity|grav\b\.?|@|at\s+60)|\bgravity\s*,?\s*API\b|°\s*API\b"),
    ("density", r"\bdensity\b"),
    ("vgc", r"\bVGC\b|viscosity[\s-]+gravity\s+constant|\bASTM\s*D[\s-]*2501\b"),
    ("visc", r"\bviscosity\b|\bvisc\b\.?"),
    ("sulfur", r"\bsul(?:f|ph)ur\b"),
    ("flash", r"\bflash\s*point\b|\bflash\b(?=.*\b(?:PMCC|COC|closed|open)\b)"),
    ("pour", r"\bpour\s*point\b"),
    ("cloud", r"\bcloud\s*point\b"),
    ("cfpp", r"\bcold\s+filter\s+plugging\s+point\b|\bCFPP\b"),
    ("aniline", r"\baniline\s*point\b"),
    ("fame", r"\bfatty\s+acid\s+methyl\s+esters?\b|\bFAME\b(?:\s+content)?"),
    ("net_energy", r"\bnet\s+(?:specific\s+energy|heat\s+of\s+combustion|calorific\s+value)\b|\blower\s+heating\s+value\b"),
    ("gross_energy", r"\bgross\s+(?:specific\s+energy|heat\s+of\s+combustion|calorific\s+value)\b|\bhigher\s+heating\s+value\b"),
    ("cetane_index", r"\bcetane\s+index\b"),
    ("cetane_number", r"\b(?:derived\s+|indicated\s+)?cetane\s+number\b|\bDCN\b"),
    ("lubricity", r"\blubricity\b|\bwear\s+scar\s+diameter\b|\bWSD\b"),
    ("oxidation_stability", r"\boxidation\s+stability\b"),
    *_ASSAY_NAMES,
    ("water", r"\bwater\b"),
    ("ash", r"\bash\b"),
    ("carbon", r"carbon\s+residue|\bMCR\b|\bCCR\b|\bconradson\b|\bmicro\s+(?:method\s+)?carbon\b|\bramsbottom\b"),
    ("vanadium", r"\bvanadium\b"),
    ("sodium", r"\bsodium\b"),
    ("aluminium", r"\balumin(?:i)?um\b"),
    ("silicon", r"\bsilicon\b"),
    ("calcium", r"\bcalcium\b"),
    ("zinc", r"\bzinc\b"),
    ("phosphorus", r"\bphosphorus\b"),
    ("nickel", r"\bnickel\b"),
    ("iron", r"\biron\b"),
    ("potassium", r"\bpotassium\b"),
    ("copper", r"\bcopper\b"),
    ("organic_chlorides", r"\b(?:total\s+)?organic\s+(?:halogens?(?:\s+content)?(?:\s+as\s+chlorine)?|ch?lorides?(?:\s+concentration|\s+content)?)\b|\bchlorinated\s+hydrocarbons?\b"),
    ("chlorides", r"\b(?:total\s+)?(?:halogens?\s+as\s+)?ch?lorides?(?:\s+concentration|\s+content)?\b"),
    ("nitrogen", r"\bnitrogen\b"),
    ("tan", r"\bacid\s*(?:number\b|no\.?\b|#)|\bTAN\b"),
    ("ccai", r"\bCCAI\b|calculated\s+carbon\s+aromaticity\s+index"),
]
_NAME_RES = [(key, re.compile(pattern, re.I)) for key, pattern in _NAMES]
# Lines that mention a spec word or start a new sample section rather than a test result row.
_NOT_A_SPEC = re.compile(
    r"free\s+water|water\s*cut|fresh\s*water|sea\s*water|ballast|water\s+measurements|"
    r"low\s+sul(?:f|ph)ur\s+fuel|high\s+sul(?:f|ph)ur\s+fuel|sul(?:f|ph)ur\s+cap|"
    r"sample\s*(?:n[°o]\.?|id\b|#)|^\s*(?:after\s+load\s*$|notes?\s*:)|after\s+load\s+sample|\brunning\s+after\s+load\b",
    re.I,
)

_UNITS = [
    (r"mg\s*KOH\s*/\s*g", "mg KOH/g"),
    (r"\bMJ\s*/\s*kg\b", "MJ/kg"),
    (r"mg\s*/\s*kg", "mg/kg"),
    (r"\b(?:w?ppm|ppmw|ppm\s*(?:wt|vol|v/v)\.?)\b", "ppm"),
    (r"\bcSt\b|mm[2²]\s*/\s*s", "cSt"),
    (r"kg\s*/\s*m[3³]", "kg/m³"),
    (r"(?<![kK])g\s*/\s*m[3³]", "g/m³"),
    (r"kg\s*/\s*l\b|g\s*/\s*ml|g\s*/\s*cm[3³]", "kg/L"),
    (r"(?:µ|μ|\bu)m\b|\bmicrons?\b", "µm"),
    (r"\bhours?\b|\bhrs?\.?\b", "h"),
    (r"%\s*\(?\s*(?:m/m|mass|wt|w/w)|\b(?:wt|weight|mass|m/m|w/w)\.?\s*%", "wt%"),
    (r"%\s*\(?\s*(?:v/v|vol)|\bvol(?:ume)?\.?\s*%", "vol%"),
    (r"\bmol(?:e)?\.?\s*%|%\s*mol(?:e)?\b", "mol%"),
    (r"\barea\s*%|%\s*area\b", "area%"),
    (r"°\s*C\b|\bdeg\.?\s*C\b", "°C"),
    (r"°\s*F\b|\bdeg\.?\s*F\b", "°F"),
]
_UNIT_RES = [(re.compile(pattern, re.I), unit) for pattern, unit in _UNITS]

# The temperature a test was run at ("@ 50 °C", "@122°F/50°C", "60/60 F") is neither the result nor its unit.
_TEST_TEMPS = [
    re.compile(
        r"(?:@|\bat)\s*\d+(?:\.\d+)?\s*(?:°|deg\.?|degrees)?\s*[CF]"
        r"(?:\s*/\s*\d+(?:\.\d+)?\s*(?:°|deg\.?|degrees)?\s*[CF])?\b",
        re.I,
    ),
    re.compile(r"\b\d{1,3}\s*/\s*\d{1,3}\s*(?:°?\s*[CF]\b)?", re.I),
]
_BARE_TEMP_NOISE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:°|deg\.?)\s*[CF]\b", re.I)
_UNIT_TOKEN_PAT = (
    r"(?:°\s*API|°\s*[CF]|\bcSt\b|mm[2²]\s*/\s*s|kg\s*/\s*m[3³]|%\s*\(?\s*(?:m/m|v/v|wt|vol|mass)\)?|"
    r"\b(?:wt|vol|mass)\.?\s*%|mg\s*/\s*kg(?:\s*\(ppm\))?|mg\s*KOH\s*/\s*g|\bppm(?:w|\s*(?:wt|vol)\.?)?)"
)
# Camin LIMS prints a trailing "0" status column after "<result> <unit> 0" (US) or "<unit> <result> 0" (LatAm).
_TRAILING_ZERO_US = re.compile(rf"([<>≤≥]?\s*-?\d[\d,]*\.?\d*\s+{_UNIT_TOKEN_PAT})\s+0\s*$", re.I)
_TRAILING_ZERO_LATAM = re.compile(rf"({_UNIT_TOKEN_PAT}\s+[<>≤≥]?\s*-?\d[\d,]*\.?\d*)\s+0\s*$", re.I)

# Other numbers on a result line that are not the result: test methods, limits, footnote symbols.
# A limit written "0.50 max" is removed before one written "max 0.50", so that the result which follows
# "0.50 max" in the next column is not mistaken for a "max <number>" limit.
_METHOD = re.compile(
    r"\b(?:ASTM|ISO|IP|EN|UOP|IEC|DIN|GOST|API\s+MPMS)\b[\s\-:]*[A-Z]{0,2}\s*-?\s*\d+"
    r"(?:[\-/.:]\d+)*[a-z]?\d*(?:-\d+[a-z0-9]*)?"
    r"|\bD\s?-?\d{2,5}(?:[\-/]\d+)?[a-z]{0,2}\b", re.I)
_PROCEDURE = re.compile(r"\b(?:proc(?:edure)?\.?[\s:#-]+[A-Z0-9]+|(?:thermal|chemical)\s+ag(?:e)?ing)\b", re.I)
_NOISE_PRE = [_METHOD, _PROCEDURE] + _TEST_TEMPS + [
    re.compile(r"[⁽(]\s*\d+(?:\s*,\s*\d+)*\s*[⁾)]"),  # footnote markers like ⁽⁵⁾, ⁽¹¹⁾, ⁽12⁾
    re.compile(r"[<>≤≥]?\s*-?\d[\d,]*\.?\d*\s*(?:max|min)(?:imum)?\b\.?", re.I),
    re.compile(r"\b(?:max|min)(?:imum)?\b\.?\s*:?\s*[<>≤≥]?\s*-?\d[\d,]*\.?\d*", re.I),
]
_NOISE_POST = [
    re.compile(r"\([^()]*[A-Za-z%][^()]{0,20}\)"),     # (T), (Al+Si), (PMCC), (procedure B), (5g), (10% residue)
    re.compile(r"\bH2S\b|mm[2²]\s*/\s*s|kg\s*/\s*m[3³]|(?<![kK])g\s*/\s*m[3³]|g\s*/\s*cm[3³]", re.I),
]
_NUMBER = re.compile(r"(?<![\w.])((?:[<>]=?|[≤≥])?\s*-?(?:\d[\d,]*\.?\d*|\.\d+))(?![\d/]|\.\d)")
_QUALIFIER = re.compile(r"^(?:[<>]=?|[≤≥=])")
_STATE = re.compile(r"\b(?:(?P<pending>pending|awaiting\s+result[s]?)|(?P<nd>not[\s-]+detected|"
                    r"non[\s-]*detect(?:ed)?|below\s+(?:the\s+)?detection\s+limit|N[./]?D\.?(?!\w)))(?!\w)", re.I)
_ND_LIMIT = re.compile(r"\s*\(?\s*(?:[<≤]=?)\s*(?:\d+(?:\.\d+)?|\.\d+)\s*\)?")
_SAMPLE = re.compile(r"\bsample\s*(?:id\b|no\.?|number|#)(?:\s*[:#]\s*|\s+)([A-Z0-9][A-Z0-9_./-]*)", re.I)
_REV_TOKEN = (r"(?:rev(?:ision)?\.?|version)\s*(?:no\.?|#)?\s*[:#-]?\s*"
              r"([RV]?\d+(?:\.\d+)*[A-Z]?|[A-Z]\b)")
_REVISION = re.compile(r"(?:^[ \t]*|\b(?:CO[AQ]|report|certificate)\s+)" + _REV_TOKEN, re.I | re.M)
_TEMP_VALUE_SPECS = {"flash", "pour", "cloud", "cfpp", "aniline"}
_MGKG_SPECS = {
    "vanadium", "sodium", "alsi", "aluminium", "silicon", "calcium",
    "zinc", "phosphorus", "nickel", "iron", "potassium", "copper", "organic_chlorides", "chlorides", "nitrogen",
}


def _strip_noise(text: str, keep_temps: bool = False) -> str:
    for pattern in _NOISE_PRE:
        text = pattern.sub(" ", text)
    text = _TRAILING_ZERO_US.sub(r"\1", text)
    text = _TRAILING_ZERO_LATAM.sub(r"\1", text)
    for pattern in _NOISE_POST:
        text = pattern.sub(" ", text)
    if not keep_temps:
        text = _BARE_TEMP_NOISE.sub(" ", text)
    return text


def _unit_in(text: str) -> str | None:
    for pattern in _TEST_TEMPS:
        text = pattern.sub(" ", text)
    for pattern, unit in _UNIT_RES:
        if pattern.search(text):
            return unit
    return None


def _raw_numbers(text: str, keep_temps: bool = False) -> list[tuple[str, float]]:
    out = []
    for match in _NUMBER.finditer(_strip_noise(text, keep_temps=keep_temps)):
        raw = re.sub(r"\s+", "", match.group(1)).rstrip(",.")
        try:
            number = float(raw.lstrip("<>≤≥=").replace(",", ""))
        except ValueError:
            continue
        norm = raw.replace(",", "") if re.fullmatch(r"(?:[<>]=?|[≤≥])?-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw) else raw
        out.append((norm, number))
    return out


def _numbers(text: str, bounds, keep_temps: bool = False) -> list[str]:
    """Result-like numbers in a piece of text that are plausible for the spec, as written (keeps < and >)."""
    return [raw for raw, num in _raw_numbers(text, keep_temps=keep_temps) if bounds[0] <= num <= bounds[1]]


def _spec_on(line: str):
    """Canonical key and original label span; a method number alone is not a sediment test."""
    if _NOT_A_SPEC.search(line):
        return None
    for key, pattern in _NAME_RES:
        match = pattern.search(line)
        if match:
            if key == "tsp" and (ambiguous := _AMBIGUOUS_SED.search(line)):
                return "sediment", ambiguous.start(), ambiguous.end()
            if key == "visc":
                key = _viscosity_key(line)
            if key == "oxidation_stability" and re.search(r"\bEN[\s-]*15751\b|\bhours?\b|\bhrs?\.?\b|\b\d+(?:\.\d+)?\s*h\b", line, re.I):
                key = "oxidation_stability_h"
            if key == "asphaltenes" and re.search(r"\b(?:D[\s-]*6560|IP[\s-]*143)\b", line, re.I):
                key = "asphaltenes_c7"  # specifically heptane insolubles
            return key, match.start(), match.end()
    return None


_D7845_HEADER_RE = re.compile(r"\bD[\s\-]?7845\b|Marine\s+Fuel\s+Contaminants", re.I)
_D7845_ROW_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9,\-+()/ ]{2,48}?)\s+(mg/kg|ppmw?)\s+([<>≤≥]?\s*\d[\d,]*(?:\.\d+)?)\s*$",
    re.I,
)
_D7845_METHOD_NOISE_RE = re.compile(r"\b(?:ASTM|ISO|IP|EN)\b[\s\-]*\d|\bD[\s\-]?\d{3,5}\b", re.I)


def _read_d7845_positives(lines: list[str], existing_keys: set[str]) -> list[dict]:
    """For ASTM D7845 GC-MS contaminant screens, surface positive compound detections (ignoring <50 non-detects)."""
    positives = []
    seen = set(existing_keys)
    in_d7845 = False
    for line in lines:
        if not in_d7845:
            if _D7845_HEADER_RE.search(line):
                in_d7845 = True
            continue
        if _spec_on(line):
            continue
        m = _D7845_ROW_RE.match(line)
        if not m:
            continue
        compound, unit, raw_val = m.group(1).strip(), m.group(2), re.sub(r"\s+", "", m.group(3))
        if raw_val.startswith(("<", "≤")) or _D7845_METHOD_NOISE_RE.search(compound):
            continue
        key = "x_" + re.sub(r"[^a-z0-9]+", "_", compound.lower()).strip("_")
        if not key or key in seen or len(seen) >= MAX_SPECS:
            continue
        seen.add(key)
        positives.append({
            "key": key,
            "label": compound,
            "value": raw_val.replace(",", ""),
            "unit": "mg/kg" if unit.lower().startswith("mg") else "ppm",
        })
    return positives


_LEVEL_WORDS = {"upper", "middle", "mid", "lower", "suction", "top", "bottom"}
_COMP_WORDS = {"comp", "composite", "average", "avg"}
_RESULT_PRIMARY = {"result", "results", "actual", "observed", "found"}
_RESULT_WORDS = _RESULT_PRIMARY | {"value", "values"}
_SPEC_WORDS = {
    "min", "minimum", "max", "maximum",
    "spec", "specs", "specification", "specifications",
    "limit", "limits", "guarantee", "guaranteed", "target", "typical",
}
_HDR_ANCHOR_WORDS = {
    "test", "tests", "testing", "analysis", "analyses", "property", "properties",
    "parameter", "parameters", "determination", "method", "methods", "unit", "units", "uom",
}
_SUBHDR_ALLOWED = _LEVEL_WORDS | _COMP_WORDS | _RESULT_WORDS | _SPEC_WORDS
_HDR_PROSE_RE = re.compile(
    r"\b(?:the|are|is|was|were|be|been|this|that|these|with|from|into|within|only|not|shall|may|"
    r"must|apply|defined|performed|scope|sample|samples|barge|vessel|tank|after|before)\b|^\s*notes?\s*:",
    re.I,
)


def _update_table_layout(
    line: str, result_first: bool, level_cols: int, level_avg_idx: int | None, saw_result_only_hdr: bool
) -> tuple[bool, int, int | None, bool]:
    """Track whether the active COA table places Result(s) before or after Spec/Min/Max columns."""
    words = re.findall(r"[A-Za-z]+", line.lower())
    if not words or len(line) > 130:
        return result_first, level_cols, level_avg_idx, False
    if not re.search(r"\d", line) and set(words) <= _SUBHDR_ALLOWED:
        if len(words) == 1 and words[0] in _COMP_WORDS:
            return result_first, 0, None, False
        if sum(w in _LEVEL_WORDS for w in words) >= 2:
            lvl_tokens = [w for w in words if w in (_LEVEL_WORDS | _COMP_WORDS)]
            avg_idx = next((idx for idx, w in enumerate(lvl_tokens) if w in _COMP_WORDS), None)
            rf = result_first
            if any(w in _SPEC_WORDS for w in words):
                first_lvl = next(idx for idx, w in enumerate(words) if w in (_LEVEL_WORDS | _COMP_WORDS))
                first_spec = next(idx for idx, w in enumerate(words) if w in _SPEC_WORDS)
                rf = first_lvl < first_spec
            return rf, len(lvl_tokens), avg_idx, False
        if any(w in (_COMP_WORDS | _RESULT_WORDS) for w in words) and any(w in _SPEC_WORDS for w in words):
            first_res = next(idx for idx, w in enumerate(words) if w in (_COMP_WORDS | _RESULT_WORDS))
            first_spec = next(idx for idx, w in enumerate(words) if w in _SPEC_WORDS)
            return first_res < first_spec, 0, None, False
        if all(w in _SPEC_WORDS for w in words):
            return (True if saw_result_only_hdr else result_first), level_cols, level_avg_idx, False
    if (
        not _HDR_PROSE_RE.search(line)
        and not line.endswith(".")
        and any(w in _HDR_ANCHOR_WORDS for w in words)
        and any(w in (_RESULT_WORDS | _COMP_WORDS | _LEVEL_WORDS) for w in words)
    ):
        if sum(w in _LEVEL_WORDS for w in words) >= 2:
            lvl_tokens = [w for w in words if w in (_LEVEL_WORDS | _COMP_WORDS)]
            lc, avg_idx = len(lvl_tokens), next((idx for idx, w in enumerate(lvl_tokens) if w in _COMP_WORDS), None)
        else:
            lc, avg_idx = 0, None
        res_vocab = _RESULT_PRIMARY if any(w in _RESULT_PRIMARY for w in words) else (_RESULT_WORDS | _COMP_WORDS | _LEVEL_WORDS)
        if any(w in _SPEC_WORDS for w in words):
            first_res = next(idx for idx, w in enumerate(words) if w in res_vocab)
            first_spec = next(idx for idx, w in enumerate(words) if w in _SPEC_WORDS)
            return first_res < first_spec, lc, avg_idx, False
        return False, lc, avg_idx, True
    return result_first, level_cols, level_avg_idx, False


def _mean_value(vals: list[str]) -> str:
    if len(set(vals)) == 1 or any(_QUALIFIER.match(v) for v in vals):
        return vals[0]
    nums = [Decimal(v.replace(",", "")) for v in vals]
    dp = max((len(v.split(".")[1]) if "." in v else 0) for v in vals)
    avg = sum(nums) / Decimal(len(nums))
    quant = Decimal(10) ** (-dp) if dp > 0 else Decimal(1)
    return str(avg.quantize(quant, rounding=ROUND_HALF_UP))


def _pick_row_value(
    values: list[str], result_first: bool, level_cols: int, level_avg_idx: int | None
) -> str | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    if level_cols >= 2 and len(values) >= level_cols:
        lvl_vals = values[:level_cols] if (result_first or len(values) == level_cols) else values[-level_cols:]
        if level_avg_idx is not None and level_avg_idx < len(lvl_vals):
            return lvl_vals[level_avg_idx]
        return _mean_value(lvl_vals)
    return values[0] if result_first else values[-1]


def _text_result(cell):
    """Keep the lab's wording, including an explicit ND detection limit; never turn ND into zero."""
    m = _STATE.search(cell)
    if not m:
        return None
    limit = _ND_LIMIT.match(cell, m.end()) if m.group("nd") else None
    return cell[m.start():limit.end() if limit else m.end()].strip()


def _sediment_procedure_key(method, procedure):
    p = (procedure or "").lower()
    if "thermal" in p:
        return "tsp"
    if "chemical" in p:
        return "tsa"
    if re.fullmatch(r"ISO[\s-]*10307-2", method or "", re.I):
        # ISO 10307-2 Procedure A is thermal ageing, B is chemical ageing.
        letter = re.fullmatch(r"proc(?:edure)?\.?[\s:#-]+([ab])", p)
        if letter:
            return "tsp" if letter[1] == "a" else "tsa"
    return None


def _level_cells(text, bounds):
    """Keep row order with interleaved numeric results, bounds, ND and pending cells."""
    states = [(m.start(), _text_result(text[m.start():])) for m in _STATE.finditer(text)]
    if not states:
        return _numbers(text, bounds)
    for start, state in reversed(states):
        text = text[:start] + " __STATE__ " + text[start + len(state):]
    cells = []
    for i, part in enumerate(text.split("__STATE__")):
        if i:
            cells.append(states[i - 1][1])
        cells.extend(_numbers(part, bounds))
    return cells


def _reported_assay_label(line, start, end):
    """Keep the original property wording, not the result, unit or method columns.

    The distinguishing token can appear in the middle or at the end of the label,
    e.g. "Total Sediment after ageing (TSP)" or "Asphaltenes (C7 insolubles)".
    """
    prefix = _METHOD.sub("|", line[:start]).rsplit("|", 1)[-1].lstrip(" \t|:-")
    prefix = prefix if re.match(r"(?:total|sediment|asphaltenes?|existing|normal|potential|accelerated)\b", prefix, re.I) else ""
    tail = line[end:]
    stop = len(tail)
    for pattern in [_METHOD, _PROCEDURE, _STATE, _NUMBER, *(p for p, _ in _UNIT_RES), re.compile(r"[|%\t]")]:
        marker = pattern.search(tail)
        if marker:
            stop = min(stop, marker.start())
    return (prefix + line[start:end] + tail[:stop]).strip().rstrip(" \t:,-|(")[:120]


def _result_fields(value):
    state = _STATE.match(value)
    qualifier = _QUALIFIER.match(value)
    return {
        "status": ("pending" if state.group("pending") else "nondetect") if state else "reported",
        **({"qualifier": qualifier[0]} if qualifier else {}),
    }


def _reading_id(row):
    # Distinct methods for the same property and distinct samples are allowed. Revision is
    # NOT an identity field: it updates a reading, not the sample size.
    return (row["key"], *(re.sub(r"\s+", "", str(row.get(k) or "")).casefold() for k in ("method", "procedure")),
            *(str(row.get(k) or "").strip() for k in ("sample_id", "replicate_id")))


def _revision_order(value):
    """Order explicit numeric versions (5, R6, 6.1, 6A), or letters (A/B), only within a family."""
    m = re.fullmatch(r"[RV]?(\d+(?:\.\d+)*)([A-Z]?)", value.upper())
    if m:
        parts = [int(x) for x in m[1].split(".")]
        while len(parts) > 1 and parts[-1] == 0:
            parts.pop()
        return "number", tuple(parts), m[2]
    return ("letter", (), value.upper()) if re.fullmatch(r"[A-Za-z]", value) else None


def _header_sample_ids(lines):
    ids = {}
    for i, line in enumerate(lines):
        m = _SAMPLE.search(line)
        if m and m[1].lower().rstrip(".") not in {"type", "date", "client", "sample", "test", "method"}:
            ids[i] = m[1]
        elif re.search(r"\bsample\s+(?:id|no\.?|number)\s*[:,]?(?:\s+type.*)?$", line, re.I) and i + 1 < len(lines):
            # AmSpec: "Sample Sample ID, Type & Description" then "124-26-02262-006 HB#2"
            m = re.match(r"(?=[\w/.-]*\d)([\w/.-]+)(?=\s|$)", lines[i + 1])
            if m:
                ids[i] = m[1]
    return ids


def read_specs(text: str, filename: str = "") -> list[dict]:
    """Specs found in a certificate's text. Handles "name ... result" on one line and one cell per line."""
    lines = [line.strip() for line in text.splitlines()]
    found = {}
    samples = _header_sample_ids(lines)
    sample_id = None
    sample_is_level = False
    rev = _REVISION.search(text) or re.search(r"\b" + _REV_TOKEN, filename.replace("_", " "), re.I)
    if not rev:
        rev = re.search(r"(?:^|[\s_.-])v(\d+)(?=[\s_.-]|$)", filename, re.I)
    revision = rev[1] if rev else None
    result_first = False
    level_cols = 0
    level_names = []
    level_avg_idx: int | None = None
    saw_result_only_hdr = False
    for i, line in enumerate(lines):
        if i in samples:
            sample_id = samples[i]
            desc = line if sample_id in line else (lines[i + 1] if i + 1 < len(lines) else "")
            sample_is_level = bool(re.search(r"\b(?:upper|middle|lower|suction|(?:dead )?bottom|top)\b",
                                             desc.split(sample_id, 1)[-1], re.I))
        if not line or len(line) > 220:
            continue
        hit = _spec_on(line)
        if not hit:
            result_first, level_cols, level_avg_idx, saw_result_only_hdr = _update_table_layout(
                line, result_first, level_cols, level_avg_idx, saw_result_only_hdr
            )
            header_levels = [w for w in re.findall(r"[a-z]+", line.lower()) if w in _LEVEL_WORDS | _COMP_WORDS]
            if level_cols and len(header_levels) == level_cols:
                level_names = header_levels
            elif not level_cols:
                level_names = []
            continue
        saw_result_only_hdr = False
        key, name_start, name_end = hit
        reported_label = line[name_start:name_end]
        if key in {"visc", "visc40", "visc50", "visc100"}:
            temp = re.search(r"\b\d+(?:\.\d+)?\s*(?:°|deg(?:rees?)?\.?)?\s*(?:C(?:elsius)?|F(?:ahrenheit)?)\b", line, re.I)
            if temp:
                reported_label += " @ " + temp[0]
        if key in _ASSAY_KEYS:
            alias = re.match(r"\s*\((?:TSP|TSA|TSE|C[57])\)", line[name_end:], re.I)
            if alias:
                name_end += alias.end()
            reported_label = _reported_assay_label(line, name_start, name_end)
        row_text = [line]
        if key == "h2s":
            if not re.search(r"\bIP\s*570\b|\bliquid\b|mg\s*/\s*kg", line, re.I):
                above_ctx = " ".join(lines[max(0, i - 2):i + 1])
                below_ctx = " ".join(lines[i:min(len(lines), i + 4)])
                if re.search(r"\bvapo(?:u)?r\b|\bD\s?-?5705\b", above_ctx, re.I) or re.search(r"\bv/v\b|\bppm\s*vol", below_ctx, re.I):
                    key = "h2s_vapor"
        if key not in _ASSAY_KEYS and key in found:
            continue
        keep_temps = key in _TEMP_VALUE_SPECS
        bounds = SPECS[key][2]
        unit = _unit_in(line)
        if not keep_temps and unit in ("°C", "°F"):
            unit = None
        values = _numbers(line[name_end:], bounds, keep_temps=keep_temps)
        value = _text_result(line[name_end:]) or _pick_row_value(values, result_first, level_cols, level_avg_idx)
        if value is None:
            # One cell per line: the result follows, after any method / unit / "typical" / "**" cells.
            seen = 0
            for nxt in lines[i + 1:i + 12]:
                if not nxt:
                    continue
                seen += 1
                if seen > 7 or _spec_on(nxt) or _NOT_A_SPEC.search(nxt) or _REVISION.search(nxt):
                    break
                row_text.append(nxt)
                nxt_unit = _unit_in(nxt)
                if keep_temps or nxt_unit not in ("°C", "°F"):
                    unit = unit or nxt_unit
                state_result = _text_result(nxt)
                if state_result:
                    value = state_result
                    break
                raw_nums = _raw_numbers(nxt, keep_temps=keep_temps)
                if raw_nums and not re.search(r"[A-Za-z]{4,}", _strip_noise(nxt, keep_temps=keep_temps)):
                    in_bounds = [raw for raw, num in raw_nums if bounds[0] <= num <= bounds[1]]
                    if in_bounds:
                        value = in_bounds[0]
                    # Stop either way: if the cell's result was out of bounds (e.g. Sulfur 3123 mg/kg before 0.312 Mass %),
                    # do not drift past the unit into a trailing '0' status column.
                    break
            if value is not None and unit is None:
                # the unit cell often comes right after the result
                after = [x for x in lines[i + 1:i + 12] if x]
                for nxt in after[:seen + 2]:
                    if _spec_on(nxt) or _NOT_A_SPEC.search(nxt):
                        break
                    nxt_unit = _unit_in(nxt)
                    if keep_temps or nxt_unit not in ("°C", "°F"):
                        unit = unit or nxt_unit
        if value is None:
            continue
        label, default_unit, _ = SPECS[key]
        if key == "density" and unit in (None, "kg/m³", "kg/L") and spec_number(value) is not None:
            unit = "kg/L" if spec_number(value) < 2 else "kg/m³"
        if key in ("api", "sg", "ccai"):
            unit = default_unit
        if key in _MGKG_SPECS and unit == "ppm":
            unit = "mg/kg"
        source = " ".join(row_text)
        method, procedure = _METHOD.search(source), _PROCEDURE.search(source)
        if key == "sediment" and procedure:
            key = _sediment_procedure_key(method[0] if method else None, procedure[0]) or key
            label = SPECS[key][0]
        if key == "asphaltenes" and method and re.search(r"\b(?:D[\s-]*6560|IP[\s-]*143)\b", method[0], re.I):
            key = "asphaltenes_c7"
            label = SPECS[key][0]
        reading = {"key": key, "label": label, "value": value, "unit": unit if unit is not None else default_unit,
                   "reported_label": reported_label, **_result_fields(value)}
        if sample_is_level and key in {"tsp", "tsa", "tse", "sediment"}:
            reading["evidence"] = "level_sample"
        for field, val in (("method", method[0] if method else None), ("procedure", procedure[0] if procedure else None),
                           ("sample_id", sample_id), ("coa_revision", revision)):
            if val:
                reading[field] = val
        if key in {"tsp", "tsa", "tse", "sediment"} and level_cols >= 2:
            # A mean of heights is not a measured composite, even if all levels agree.
            # If layout is ambiguous leave it for manual review; never take the first cell as a tank result.
            cells = _level_cells(line[name_end:], bounds)
            if len(cells) < level_cols or len(level_names) != level_cols:
                continue
            vals = cells[:level_cols] if result_first else cells[-level_cols:]
            comp = next((j for j, k in enumerate(level_names) if k in {"comp", "composite"}), None)
            if comp is None:
                for level, val in zip(level_names, vals):
                    r = {**reading, "value": val, "sample_id": " ".join(filter(None, (sample_id, level))),
                         "evidence": "level_sample", **_result_fields(val)}
                    if not _QUALIFIER.match(val):
                        r.pop("qualifier", None)
                    found.setdefault(_reading_id(r), r)
                continue
            reading = {**reading, "value": vals[comp], **_result_fields(vals[comp])}
            if not _QUALIFIER.match(vals[comp]):
                reading.pop("qualifier", None)
        found.setdefault(_reading_id(reading) if key in _ASSAY_KEYS else key, reading)

    order = {k: i for i, k in enumerate(SPECS)}
    ordered = sorted(found.values(), key=lambda s: order[s["key"]])
    if _D7845_HEADER_RE.search(text):
        ordered.extend(_read_d7845_positives(lines, {s["key"] for s in ordered}))
    return ordered


# --------------------------------------------------------------------------- date, tank, lab

_MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
_DATE_RES = [
    ("ymd", re.compile(r"(?<!\d)(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?!\d)")),
    ("dmy_word", re.compile(r"(?<!\d)(\d{1,2})[\s\-/.]{0,4}([A-Za-z]{3,9})\.?[\s\-/.,]{0,4}(\d{4}|\d{2})(?!\d)")),
    ("mdy_word", re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})(?!\d)")),
    ("mdy", re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})(?!\d)")),
]
_DATE_LABELS = [
    ("sample date", re.compile(
        r"sampl\w*\s*(?:date|on\b|drawn|taken|representing|at\b)|date\s*(?:of\s*)?(?:sampl\w*|drawn|taken)|"
        r"drawn\s*on|date\s*drawn",
        re.I,
    )),
    ("analysis date", re.compile(
        r"(?:analy[sz]\w*|test\w*|completed)\s*date|date\s*(?:of\s*)?(?:analy\w*|test\w*)|"
        r"date\s*(?:completed|tested|analy[sz]ed)",
        re.I,
    )),
    ("report date", re.compile(
        r"(?:report|issue\w*|certificate)\s*(?:date|generated)|date\s*(?:of\s*)?(?:report|issue)|"
        r"\bgenerated\s*:|\bdated?\b",
        re.I,
    )),
]
_REV_DATE_PREFIX = re.compile(r"(?:rev(?:ision)?\.?\s*\d*|form|iso\b)[^\n]{0,18}$", re.I)


def _year(text: str) -> int:
    year = int(text)
    return year + 2000 if year < 100 else year


def _dates_in(text: str, today: date) -> list[tuple[int, date]]:
    """(position, date) for every plausible date written in the text. Numeric dates are read US-style (m/d/y)."""
    out = []
    for kind, pattern in _DATE_RES:
        for m in pattern.finditer(text):
            try:
                if kind == "ymd":
                    found = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                elif kind == "dmy_word":
                    found = date(_year(m.group(3)), _MONTHS[m.group(2)[:3].upper()], int(m.group(1)))
                elif kind == "mdy_word":
                    found = date(int(m.group(3)), _MONTHS[m.group(1)[:3].upper()], int(m.group(2)))
                else:
                    month, day = int(m.group(1)), int(m.group(2))
                    if month > 12:
                        month, day = day, month
                    found = date(_year(m.group(3)), month, day)
            except (KeyError, ValueError):
                continue
            if today - timedelta(days=5 * 366) <= found <= today + timedelta(days=7):
                out.append((m.start(), found))
    return sorted(out)


def find_sample_date(text: str, today: date) -> tuple[date | None, str | None]:
    """The date the certificate speaks for: when sampled if it says, else analysed, else reported."""
    dates = _dates_in(text, today)
    if not dates:
        return None, None
    has_any_label = False
    for source, pattern in _DATE_LABELS:
        for label in pattern.finditer(text):
            has_any_label = True
            near = [d for pos, d in dates if label.end() <= pos <= label.end() + 95]
            if near:
                return near[0], source
            # Camin Cargo prints "29-OCT-2026\nSampled at\n22:30" (date immediately precedes "Sampled at")
            if "sampled" in label.group(0).lower():
                before = [d for pos, d in dates if label.start() - 35 <= pos < label.start()]
                if before:
                    return before[-1], source
    # 2-column form layout fallback (e.g. NMK certificates where all field labels precede all field values)
    if has_any_label:
        page1 = [
            d for pos, d in dates
            if pos < 3500
            and not _REV_DATE_PREFIX.search(text[max(0, pos - 25):pos])
            and today - timedelta(days=366) <= d <= today + timedelta(days=7)
        ]
        if page1:
            return min(page1), "sample date"
    return None, None


def find_tank(filename: str, text: str, tank_ids: list[str]) -> str | None:
    """The one tank the certificate is about; None when it names none, or several equally."""
    def count(where: str, tank_id: str) -> int:
        return len(re.findall(r"(?<![\w.\-/])" + re.escape(tank_id) + r"(?![\w\-/]|\.\d)", where))

    for where in (filename, text):
        counts = {t: count(where, t) for t in tank_ids}
        best = max(counts.values(), default=0)
        if best:
            top = [t for t, n in counts.items() if n == best]
            return top[0] if len(top) == 1 else None
    return None


_LABS = [name for name in INSPECTORS if name != "N/A"] + ["SAYBOLT", "BUREAU VERITAS", "COTECNA", "OILTEST"]
_LAB_DOMAINS = [
    ("NMKRESOURCES", "NMK"),
    ("CAMINCARGO", "CAMIN"),
    ("AMSPECGROUP", "AMSPEC"),
    ("BUREAUVERITAS", "BUREAU VERITAS"),
    ("INTERTEK", "INTERTEK"),
    ("SGS.COM", "SGS"),
]


def find_lab(text: str, sender: str = "") -> str | None:
    """The lab or inspector that issued it: from the sender's address/footer domain first, else the first one named."""
    address = sender.upper()
    for name in _LABS:
        if name.replace(" ", "") in address:
            return name
    upper_all = text[:12000].upper()
    for dom, lab_name in _LAB_DOMAINS:
        if dom in upper_all:
            return lab_name
    head = upper_all[:6000]
    hits = [(m.start(), name) for name in _LABS for m in [re.search(r"\b" + name.replace(" ", r"\s*") + r"\b", head)] if m]
    return min(hits)[1] if hits else None


def propose(filename: str, text: str, tank_ids: list[str], today: date, sent=None, sender: str = "") -> dict:
    """Everything that could be read from a certificate, for the user to check. Nothing is written."""
    sample_date, source = find_sample_date(text, today)
    if sample_date is None and sent is not None:
        sample_date, source = sent.date(), "the email's date"
    return {
        "tank_id": find_tank(filename, text, tank_ids),
        "sample_date": sample_date.isoformat() if sample_date else None,
        "date_source": source,
        "lab": find_lab(text, sender),
        "specs": read_specs(text, filename),
        "text_found": len(text.strip()) > 40,
    }


_BARGE_PREFIXES = (
    "KIRBY", "MMLP", "WEB", "EMS", "BLESSEY", "INGRAM", "HIGMAN", "GENESIS", "ENTERPRISE",
    "SAVAGE", "MORAN", "VANE", "CROWLEY", "BUFFALO", "ACBL", "ARTCO", "FMT", "CBC", "GON",
    "STC", "HTCO", "SCF", "HBL", "MMI", "DX", "CTT", "PTC", "TMI", "GMR",
)
_BARGE_PREFIX_SET = set(_BARGE_PREFIXES)
_BARGE_PREFIX_ALT = "|".join(_BARGE_PREFIXES)

# Matches "Vessel / Object: ...", "Barge: ...", "Railcar: ...", "Truck: ...", "VESSEL\n:\nWEB - 222 & 224",
# but NOT "Vessel/Sample Point: 2026-GONZ-..."
_UNIT_LABEL_RE = re.compile(
    r"\b(?P<kind>vessel\s*/\s*object|vessel\s*/\s*barge|barge\s*/\s*vessel|rail\s*cars?|tank\s*cars?|"
    r"tank\s*trucks?|trucks?|trailers?|tank\s*transfer|transfer|barge|vessel|ship)"
    r"(?!\s*/\s*sample)"
    r"\s*(?:name|id|no\.?|number)?\s*:\s*(?P<name>[^\n\r;|]{2,95}(?:\n\s*\(\d{5,8}\))?)",
    re.I,
)
_RAILCAR_MARK_RE = re.compile(
    r"\b(?P<mark>UTLX|GATX|TILX|NATX|PROX|SHPX|ACFX|CGTX|CBTX|FUNX|TAEX|UNPX)[\s\-]*(?P<num>\d{5,6})\b",
    re.I,
)
_UNIT_STOP_RE = re.compile(
    r"\s{2,}|\b(?:sampl\w*|received\s*date|tested\s*date|report\s*date|movement\b|shore\s*tank|tank\b|"
    r"terminal\b|product\b|grade\b|date\b|job\b|client\b|location\b|drawn\s*by|ref\.?\s*no)\b.*$",
    re.I,
)
_OWNER_PREFIX_RE = re.compile(
    r"^[A-Za-z0-9 .&']+?\b(?:Marine|Transportation|Towing|Shipping|Lines|Services|Corp|LLC|Inc)\.?\s+-\s+",
    re.I,
)
# Barge codes MUST contain digits in their hull number (prevents matching city words like "Gonzales, LA" via GON).
_KNOWN_BARGE_PAIR_RE = re.compile(
    rf"\b(?P<p1>{_BARGE_PREFIX_ALT})[\s\-]*(?P<n1>\d{{2,6}}[A-Z]?)"
    rf"(?:\s*(?:/|&|\+|,|\band\b|_)\s*(?:(?P<p2>{_BARGE_PREFIX_ALT})[\s\-]*)?(?P<n2>\d{{2,6}}[A-Z]?))?\b",
    re.I,
)
_VESSEL_MT_RE = re.compile(r"\b(?P<mt>M/?T|M/?V)\.?\s+(?P<vname>[A-Z][A-Z0-9 \-]{2,26}?)(?=\s+(?:MOVEMENT|LOAD|DISCHARGE|SAMPL|AT\b|\d)|$)", re.I)
_LAB_JOB_ID_RE = re.compile(r"^\d{2,4}-[A-Z0-9]{2,6}-\d{4,}", re.I)
_VOL_BBL_RE = re.compile(
    r"\b(?:parcel|cargo|barge|vessel|net|gov|gsv|tcv|loaded|discharged|quantity|volume)\b[^\n\r\d]{0,30}"
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{4,7}(?:\.\d+)?)\s*(?:bbls?|barrels?)\b",
    re.I,
)


def split_transport_names(transport: str | None) -> list[str]:
    """Distinct carrier names written in a movement's Transport field (e.g. 'KIRBY 28150 / KIRBY 28152' or 'WEB 222 & 224')."""
    if not transport:
        return []
    raw_str = " ".join(str(transport).split())
    parts = re.split(r"\s*(?:/|&|,|;|\+|\band\b)\s*", raw_str, flags=re.I)
    out, seen = [], set()
    last_prefix = None
    for p in parts:
        clean = " ".join(p.split()).strip(" -·")
        if not clean or clean.upper() in ("TBN", "TBD", "N/A", "NONE", "TBA"):
            continue
        # Normalize "WEB - 222" -> "WEB 222"; expand shorthand "224" after "WEB 222" -> "WEB 224"
        m_pref = re.fullmatch(r"([A-Za-z]{2,12})[\s\-]+(\d{2,6}[A-Za-z]?)", clean)
        if m_pref:
            last_prefix = m_pref.group(1).upper()
            clean = f"{last_prefix} {m_pref.group(2).upper()}"
        elif last_prefix and re.fullmatch(r"\d{2,6}[A-Za-z]?", clean):
            clean = f"{last_prefix} {clean.upper()}"
        else:
            last_prefix = None
        key = clean.upper()
        if key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def _clean_labeled_unit(raw: str) -> tuple[list[str], bool]:
    """Clean a 'Vessel / Object:' or 'VESSEL :' value -> (unit_names_list, had_7digit_imo)."""
    joined = " ".join(raw.split())
    had_imo = bool(re.search(r"\(\s*9\d{6}\s*\)", joined))  # 7-digit IMO ship number e.g. (9577070)
    # Remove parenthetical USCG / IMO numbers like (1233326), (1116749), (9577070)
    joined = re.sub(r"\(\s*\d{5,8}\s*\)", "", joined)
    joined = _UNIT_STOP_RE.sub("", joined).strip(" :.-,\t")
    if not joined or _LAB_JOB_ID_RE.match(joined):
        return [], False
    # Split comma/slash/&/+ separated carriers, stripping owner prefixes like "Kirby Inland Marine - "
    chunks = re.split(r"\s*(?:,|/|&|\+|\band\b)\s*", joined, flags=re.I)
    cleaned_chunks = []
    for ch in chunks:
        ch = _OWNER_PREFIX_RE.sub("", ch).strip(" -")
        if ch and ch.upper() not in ("N/A", "NONE", "SHORE TANK", "TBN", "SUBMITTED"):
            cleaned_chunks.append(ch)
    names = split_transport_names(" / ".join(cleaned_chunks))
    return names, had_imo


def _is_barge_name(name: str) -> bool:
    up = name.upper().strip()
    first = re.split(r"[\s\-]+", up)[0]
    return first in _BARGE_PREFIX_SET or "BARGE" in up


def find_unit_info(filename: str, text: str, known_units: list[str] | tuple[str, ...] = ()) -> dict:
    """Best-effort vessel/barge name(s), type ('VESSEL' or 'BARGE'), and parcel volume (bbl) from a COA."""
    head = text[:8000]
    unit_names: list[str] = []
    unit_type: str | None = None
    had_imo = False

    # 1. Explicit "Vessel / Object:", "Barge:", or "VESSEL :" label in the certificate header
    m = _UNIT_LABEL_RE.search(head)
    if m:
        raw_kind = re.sub(r"\s+", " ", m.group("kind").upper())
        # Check if next line has a wrapped 2nd barge name (e.g. AmSpec wraps long "Vessel / Object:" lines)
        end_pos = m.end()
        tail_line = head[end_pos:end_pos + 90].splitlines()
        raw_val = m.group("name")
        if len(tail_line) >= 2:
            nxt = tail_line[1].strip()
            if nxt and not re.match(r"^[A-Za-z ]+\s*:", nxt) and re.search(r"\(\d{5,8}\)|KIRBY|MMLP|WEB|EMS", nxt, re.I):
                raw_val = f"{raw_val} {nxt}"
        unit_names, had_imo = _clean_labeled_unit(raw_val)
        if unit_names:
            if "BARGE" in raw_kind and "VESSEL" not in raw_kind:
                unit_type = "BARGE"
            elif "RAIL" in raw_kind or "TANK CAR" in raw_kind:
                unit_type = "RAIL"
            elif "TRUCK" in raw_kind or "TRAILER" in raw_kind:
                unit_type = "TRUCK"
            elif "TRANSFER" in raw_kind:
                unit_type = "TRANSFER"

    # If header also says "MT <NAME>" matching a bare vessel name (e.g. "REFERENCE NO. : ... MT CECH" + "VESSEL : CECH")
    if len(unit_names) == 1 and not _is_barge_name(unit_names[0]) and not unit_names[0].upper().startswith(("MT ", "M/T ", "MV ", "M/V ")):
        if re.search(r"\bM/?T\.?\s+" + re.escape(unit_names[0]) + r"\b", head, re.I):
            unit_names = [f"MT {unit_names[0].upper()}"]
            unit_type = "VESSEL"

    # 2. Known unit names (from the open movement or Scylla's history) in filename or text
    if not unit_names and known_units:
        for where in (filename, head):
            up = where.upper()
            hits = [
                u for u in known_units
                if u and len(u) >= 3 and re.search(r"(?<![A-Z0-9])" + re.escape(u.upper()) + r"(?![A-Z0-9])", up)
            ]
            if hits:
                unit_names = list(dict.fromkeys(hits))
                break

    # 3. Recognisable barge / multi-barge pair patterns in text composite line or filename (e.g. "MMLP 327 / MMLP 328", "EMS 3031/3032")
    if not unit_names:
        # Prefer a "Composite" line in the header if one names barges, else filename, else header
        comp_lines = "\n".join(ln for ln in head.splitlines() if "composite" in ln.lower())
        for where in (comp_lines, Path_stem(filename), head):
            if not where:
                continue
            bm = _KNOWN_BARGE_PAIR_RE.search(where)
            if bm:
                p1 = bm.group("p1").upper()
                n1 = bm.group("n1").upper()
                unit_names = [f"{p1} {n1}"]
                if bm.group("n2"):
                    p2 = (bm.group("p2") or p1).upper()
                    unit_names.append(f"{p2} {bm.group('n2').upper()}")
                unit_type = "BARGE"
                break
            vm = _VESSEL_MT_RE.search(where)
            if vm:
                unit_names = [f"MT {' '.join(vm.group('vname').split()).upper()}"]
                unit_type = "VESSEL"
                break
            rm = list(_RAILCAR_MARK_RE.finditer(where))
            if rm:
                cars = list(dict.fromkeys(f"{x.group('mark').upper()} {x.group('num')}" for x in rm))
                unit_names = [f"{cars[0]} (+{len(cars) - 1} cars)" if len(cars) > 2 else " / ".join(cars)]
                unit_type = "RAIL"
                break

    # 4. Decide BARGE vs VESSEL vs RAIL/TRUCK/TRANSFER accurately
    if unit_names and all(_RAILCAR_MARK_RE.fullmatch(n) for n in unit_names):
        unit_type = "RAIL"
    elif unit_names and all(_is_barge_name(n) for n in unit_names):
        unit_type = "BARGE"
    elif not unit_type:
        if had_imo or any(n.upper().startswith(("MT ", "M/T ", "MV ", "M/V ")) for n in unit_names):
            unit_type = "VESSEL"
        elif re.search(r"\brail\s*cars?\b|\btank\s*cars?\b", head[:2500], re.I):
            unit_type = "RAIL"
        elif re.search(r"\btank\s*trucks?\b|\btrailer\b", head[:2500], re.I):
            unit_type = "TRUCK"
        elif re.search(r"\bbarge\b|\binland\s+marine\b", head[:2500], re.I):
            unit_type = "BARGE"
        elif unit_names and re.search(r"\bvessel\b|\bship\b", f"{filename} {head[:1500]}", re.I):
            unit_type = "VESSEL"
        else:
            unit_type = "BARGE"

    unit_name = " / ".join(unit_names) if unit_names else None

    vol_bbl = None
    vm = _VOL_BBL_RE.search(head)
    if vm:
        try:
            v = float(vm.group(1).replace(",", ""))
            if 100 <= v <= 2_500_000:
                vol_bbl = round(v, 2)
        except ValueError:
            pass

    return {
        "unit_name": unit_name,
        "unit_names": unit_names,
        "unit_type": unit_type,
        "volume_bbl": vol_bbl,
    }


def Path_stem(filename: str) -> str:
    base = (filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    dot = base.rfind(".")
    return re.sub(r"[_\-]+", " ", base[:dot] if dot > 0 else base)


def propose_unit(filename: str, text: str, tank_ids: list[str], today: date,
                 sent=None, sender: str = "", known_units: list[str] | tuple[str, ...] = ()) -> dict:
    """Everything read from a COA/COQ for a vessel, barge, or tank."""
    base = propose(filename, text, tank_ids, today, sent=sent, sender=sender)
    base.update(find_unit_info(filename, text, known_units=known_units))
    return base


# --------------------------------------------------------------------------- numeric helpers & composites

def spec_number(value) -> float | None:
    """Numeric value of a COA spec string (stripping leading < / > / ≤ / ≥ and commas), or None."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    cleaned = raw.lstrip("<>≤≥= ").replace(",", "")
    try:
        num = float(cleaned)
    except ValueError:
        return None
    return num


def is_censored(value) -> bool:
    return bool(value is not None and re.match(r"^\s*[<>≤≥]", str(value)))


_TEMP_UNIT_C_RE = re.compile(r"^\s*(?:°\s*C|deg\.?\s*C|degrees?\s*C|celsius|C)\s*$", re.I)
_TEMP_UNIT_F_RE = re.compile(r"^\s*(?:°\s*F|deg\.?\s*F|degrees?\s*F|fahrenheit|F)\s*$", re.I)
_INLINE_TEMP_VAL_RE = re.compile(
    r"^\s*(?P<prefix>[<>≤≥])?\s*(?P<num>-?\d[\d,]*\.?\d*)\s*(?:(?P<deg>°|deg\.?|degrees?)\s*(?P<u1>[CF])|(?P<u2>[CF]))\s*$",
    re.I,
)


def normalize_temp_unit(unit: str | None) -> str | None:
    """Normalize any Celsius/Fahrenheit spelling ('C', '°C', 'deg F', 'F'...) to '°C' or '°F', else None."""
    if not unit:
        return None
    if _TEMP_UNIT_C_RE.match(unit):
        return "°C"
    if _TEMP_UNIT_F_RE.match(unit):
        return "°F"
    return None


def c_to_f(c: float) -> float:
    return c * 9.0 / 5.0 + 32.0


def f_to_c(f: float) -> float:
    return (f - 32.0) * 5.0 / 9.0


def format_temp_num(val: float) -> str:
    rounded = round(val, 1)
    if rounded == 0:
        rounded = 0.0
    return f"{int(rounded)}" if rounded.is_integer() else f"{rounded:.1f}"


def temp_pair(value, unit: str | None = None) -> dict | None:
    """For a temperature spec in °C or °F, return both scales (preserving < / > prefixes and raw primary string)."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    norm_u = normalize_temp_unit(unit)
    prefix = ""
    num_txt = raw
    m_inline = _INLINE_TEMP_VAL_RE.match(raw)
    if m_inline:
        prefix = m_inline.group("prefix") or ""
        num_txt = m_inline.group("num")
        inline_scale = (m_inline.group("u1") or m_inline.group("u2") or "").upper()
        if not norm_u and inline_scale in ("C", "F"):
            norm_u = f"°{inline_scale}"
    else:
        m_pre = re.match(r"^\s*([<>≤≥])\s*(.*)$", raw)
        if m_pre:
            prefix, num_txt = m_pre.group(1), m_pre.group(2).strip()
    if norm_u not in ("°C", "°F"):
        return None
    try:
        num = float(num_txt.replace(",", ""))
    except ValueError:
        return None
    if norm_u == "°C":
        c_num, f_num = num, c_to_f(num)
        c_str = f"{prefix}{num_txt}"
        f_str = f"{prefix}{format_temp_num(f_num)}"
        alt_u = "°F"
        primary_text = f"{c_str} °C"
        alt_text = f"{f_str} °F"
    else:
        f_num, c_num = num, f_to_c(num)
        f_str = f"{prefix}{num_txt}"
        c_str = f"{prefix}{format_temp_num(c_num)}"
        alt_u = "°C"
        primary_text = f"{f_str} °F"
        alt_text = f"{c_str} °C"
    return {
        "primary_unit": norm_u,
        "alt_unit": alt_u,
        "primary_text": primary_text,
        "alt_text": alt_text,
        "censored": bool(prefix),
        "prefix": prefix,
        "c": c_str,
        "f": f_str,
        "c_num": round(c_num, 2),
        "f_num": round(f_num, 2),
    }


def api_and_sg(specs: list[dict]) -> tuple[float | None, float | None, str | None]:
    """(api, sg, api_source) worked out from a unit's specs list (using API directly, or deriving from SG)."""
    by_key = {s.get("key"): s.get("value") for s in (specs or []) if isinstance(s, dict)}
    api = spec_number(by_key.get("api"))
    sg = spec_number(by_key.get("sg"))
    source = None
    if api is not None and -5 <= api <= 70:
        source = "API"
        if sg is None or not (0.6 <= sg <= 1.3):
            sg = round(sg_from_api(api), 6) if API_MIN <= api <= API_MAX else round(141.5 / (api + 131.5), 6)
    elif sg is not None and 0.6 < sg < 1.3:
        api = round(api_from_sg(sg), 2)
        source = "SG"
    else:
        api = None
        if sg is not None and not (0.6 <= sg <= 1.3):
            sg = None
    return api, sg, source


def metals_breakdown(specs: list[dict]) -> dict:
    """Individual metals, effective Al+Si (without double-counting Al and Si), and total measured metals (ppm)."""
    by_key = {
        s.get("key"): spec_number(s.get("value"))
        for s in (specs or [])
        if isinstance(s, dict) and not is_censored(s.get("value"))
    }
    alsi = by_key.get("alsi")
    al = by_key.get("aluminium")
    si = by_key.get("silicon")
    eff_alsi = alsi if alsi is not None else ((al or 0.0) + (si or 0.0) if (al is not None or si is not None) else None)
    parts = [
        by_key.get("vanadium"),
        by_key.get("nickel"),
        by_key.get("sodium"),
        by_key.get("iron"),
        by_key.get("calcium"),
        by_key.get("zinc"),
        by_key.get("phosphorus"),
        by_key.get("potassium"),
        by_key.get("copper"),
        eff_alsi,
    ]
    present = [v for v in parts if v is not None]
    return {
        "alsi_effective": round(eff_alsi, 2) if eff_alsi is not None else None,
        "metals_total": round(sum(present), 2) if present else None,
    }


def composite_summary(units: list[dict]) -> dict:
    """Volume-weighted (or equal-weighted when volumes are absent) quality summary across 1+ delivery units."""
    total_bbl = 0.0
    vol_count = 0
    with_specs = 0
    for u in units:
        specs = u.get("specs") or []
        if specs:
            with_specs += 1
        vol = u.get("effective_volume_bbl") if u.get("effective_volume_bbl") is not None else u.get("volume_bbl")
        if vol is not None and vol > 0:
            total_bbl += float(vol)
            vol_count += 1

    # Gather per-unit weights: use volume when ALL units contributing to a spec have positive volume, else equal weight
    def unit_vol(u) -> float | None:
        v = u.get("effective_volume_bbl") if u.get("effective_volume_bbl") is not None else u.get("volume_bbl")
        return float(v) if (v is not None and v > 0) else None

    # SG/API blend by volume via SG
    sg_pairs = []
    for u in units:
        api, sg, _ = api_and_sg(u.get("specs") or [])
        if sg is not None:
            sg_pairs.append((sg, api, unit_vol(u)))

    comp_api = None
    comp_sg = None
    if sg_pairs:
        use_vol = all(w is not None for _, _, w in sg_pairs)
        weights = [w if use_vol else 1.0 for _, _, w in sg_pairs]
        w_sum = sum(weights) or 1.0
        comp_sg = sum(sg * w for (sg, _, _), w in zip(sg_pairs, weights)) / w_sum
        comp_api = round(api_from_sg(comp_sg), 2)
        comp_sg = round(comp_sg, 4)

    # All uncensored numeric specs (temperature specs convert °C <-> °F instead of mixing raw numbers)
    buckets: dict[str, list[tuple[float, float | None, str, str]]] = {}
    temp_buckets_c: dict[str, list[tuple[float, float | None, str]]] = {}
    for u in units:
        w = unit_vol(u)
        for s in (u.get("specs") or []):
            if is_censored(s.get("value")):
                continue
            key = s["key"]
            tp = temp_pair(s.get("value"), s.get("unit"))
            if tp is not None and not tp["censored"]:
                temp_buckets_c.setdefault(key, []).append((tp["c_num"], w, tp["primary_unit"]))
                continue
            num = spec_number(s.get("value"))
            if num is None:
                continue
            buckets.setdefault(key, []).append((num, w, s.get("label") or key, s.get("unit") or ""))

    stats: dict[str, dict] = {}
    order = {k: i for i, k in enumerate(SPECS)}
    for key in sorted(buckets.keys(), key=lambda k: (order.get(k, 999), k)):
        items = buckets[key]
        vals = [v for v, _, _, _ in items]
        use_vol = all(w is not None for _, w, _, _ in items)
        weights = [w if use_vol else 1.0 for _, w, _, _ in items]
        w_sum = sum(weights) or 1.0
        avg = sum(v * w for v, w in zip(vals, weights)) / w_sum
        if key == "api" and comp_api is not None:
            avg = comp_api
        elif key == "sg" and comp_sg is not None:
            avg = comp_sg
        label = SPECS[key][0] if key in SPECS else items[0][2]
        unit = items[0][3] or (SPECS[key][1] if key in SPECS else "")
        dp = 4 if key == "sg" else (3 if key == "sulfur" else (1 if key in ("visc50", "visc40", "visc100", "visc", "density", "vanadium", "nickel", "sodium", "iron", "alsi", "aluminium", "silicon", "calcium", "zinc", "phosphorus", "ccai") else 2))
        stats[key] = {
            "key": key,
            "label": label,
            "unit": unit,
            "avg": round(avg, dp),
            "min": round(min(vals), dp),
            "max": round(max(vals), dp),
            "count": len(vals),
            "weighted": use_vol,
        }

    # Unit-aware temperature stats (both °C and °F, never averaging raw °C with raw °F)
    for key, t_items in temp_buckets_c.items():
        vals_c = [c for c, _, _ in t_items]
        vals_f = [c_to_f(c) for c in vals_c]
        use_vol = all(w is not None for _, w, _ in t_items)
        weights = [w if use_vol else 1.0 for _, w, _ in t_items]
        w_sum = sum(weights) or 1.0
        raw_avg_c = sum(v * w for v, w in zip(vals_c, weights)) / w_sum
        avg_c = round(raw_avg_c, 1)
        avg_f = round(c_to_f(raw_avg_c), 1)
        min_c, max_c = round(min(vals_c), 1), round(max(vals_c), 1)
        min_f, max_f = round(min(vals_f), 1), round(max(vals_f), 1)
        f_count = sum(1 for _, _, u_str in t_items if u_str == "°F")
        pref_unit = "°F" if f_count > len(t_items) / 2 else "°C"
        label = SPECS[key][0] if key in SPECS else key
        stats[key] = {
            "key": key,
            "label": label,
            "unit": pref_unit,
            "avg": avg_f if pref_unit == "°F" else avg_c,
            "min": min_f if pref_unit == "°F" else min_c,
            "max": max_f if pref_unit == "°F" else max_c,
            "avg_c": avg_c,
            "min_c": min_c,
            "max_c": max_c,
            "avg_f": avg_f,
            "min_f": min_f,
            "max_f": max_f,
            "count": len(vals_c),
            "weighted": use_vol,
        }
        stats[f"_{key}_c"] = {"avg": avg_c, "min": min_c, "max": max_c, "count": len(vals_c), "weighted": use_vol}
        stats[f"_{key}_f"] = {"avg": avg_f, "min": min_f, "max": max_f, "count": len(vals_f), "weighted": use_vol}

    # Ensure derived API appears in stats if units only gave SG (or vice versa)
    if comp_api is not None and "api" not in stats:
        apis = [api for _, api, _ in sg_pairs if api is not None]
        stats["api"] = {
            "key": "api", "label": SPECS["api"][0], "unit": "°API",
            "avg": round(comp_api, 2),
            "min": round(min(apis), 2) if apis else round(comp_api, 2),
            "max": round(max(apis), 2) if apis else round(comp_api, 2),
            "count": len(sg_pairs),
            "weighted": all(w is not None for _, _, w in sg_pairs),
        }

    # Metals total stats
    metal_totals = []
    for u in units:
        mb = metals_breakdown(u.get("specs") or [])
        if mb["metals_total"] is not None:
            metal_totals.append((mb["metals_total"], unit_vol(u)))
    metals_stat = None
    if metal_totals:
        vals = [v for v, _ in metal_totals]
        use_vol = all(w is not None for _, w in metal_totals)
        weights = [w if use_vol else 1.0 for _, w in metal_totals]
        w_sum = sum(weights) or 1.0
        metals_stat = {
            "avg": round(sum(v * w for v, w in zip(vals, weights)) / w_sum, 1),
            "min": round(min(vals), 1),
            "max": round(max(vals), 1),
            "count": len(vals),
        }

    return {
        "count": len(units),
        "with_specs": with_specs,
        "total_bbl": round(total_bbl, 2),
        "vol_count": vol_count,
        "api": round(comp_api, 2) if comp_api is not None else None,
        "sg": comp_sg,
        "visc50": stats.get("visc50", {}).get("avg"),
        "sulfur": stats.get("sulfur", {}).get("avg"),
        "carbon": stats.get("carbon", {}).get("avg"),
        "metals_total": metals_stat,
        "stats": stats,
    }


# --------------------------------------------------------------------------- saving, and how current it is

def _assay_label_key(label):
    low = label.lower().strip()
    if _AMBIGUOUS_SED.search(low):
        return "sediment"
    if low in _ASSAY_KEYS:
        return low
    return next((k for k, pattern in _ASSAY_RES if pattern.search(label)), None)


_META_TEXT = {"reported_label": 120, "method": 100, "procedure": 100, "sample_id": 100,
              "coa_revision": 60, "evidence": 60, "replicate_id": 100, "bound_kind": 30}

_VISC_KEYS = {"visc", "visc40", "visc50", "visc100"}
VISC_TRACE_FIELDS = {"visc_basis", "coverage_volume_pct", "visc_note", "viscosity_sources", "visc_trace_for"}


def _trace_number(v, field, *, pct=False):
    if v is None:
        return None  # explicitly unknown is NOT zero or 100% represented
    try:
        n = float(v)
        if isinstance(v, bool) or not math.isfinite(n) or (pct and not 0 <= n <= 100):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"Invalid viscosity {field}") from None
    return n


def _trace_text(v, limit):
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError("Invalid viscosity trace text")
    return v[:limit]


def _viscosity_source(raw):
    """Only store the immediate stream, never recursively copy a whole child forecast."""
    if not isinstance(raw, dict):
        raise ValueError("Invalid viscosity source")
    src = {}
    for k, limit in (("source", 160), ("method", 60), ("evidence", 60), ("note", 2048)):
        if k in raw:
            src[k] = _trace_text(raw[k], limit)
    for k in ("value_cst", "target_temp_c", "walther_slope", "coverage_volume_pct", "coverage_mass_pct"):
        if k in raw:
            src[k] = _trace_number(raw[k], k, pct=k.endswith("_pct"))
    for k in ("source_temps_c", "source_values_cst", "source_evidence"):
        if k in raw:
            if not isinstance(raw[k], list) or len(raw[k]) > 2:
                raise ValueError(f"Invalid viscosity {k}")
            src[k] = [(_trace_text(x, 60) if k == "source_evidence" else _trace_number(x, k)) for x in raw[k]]
    lengths = {len(src[k]) for k in ("source_temps_c", "source_values_cst", "source_evidence") if k in src}
    if len(lengths) > 1:
        raise ValueError("Viscosity source temperatures and readings must correspond")
    return src


def _viscosity_meta(item, key, value, unit, meta):
    if key not in _VISC_KEYS:
        if "visc_trace_for" in item:  # a stored viscosity row was relabelled as another property
            return {"evidence": "assumed", "_override": True,
                    **({"coverage_mass_pct": 0.0} if "coverage_mass_pct" in item else {})}
        return {}
    if not VISC_TRACE_FIELDS.intersection(item) and meta.get("evidence") not in {"estimated", "predicted"}:
        return {}
    # A cached trace applies only to the reading as stored. Old callers that copy a
    # whole row and then edit its value/unit must not attach the old model evidence.
    bound = _QUALIFIER.match(value)
    op = bound[0] if bound else ""
    numeric = spec_number(value)
    # Formatting-only edits (251 vs 251.0, cSt vs CST) are still the same result.
    result = ({"<=": "≤", ">=": "≥", "=": ""}.get(op, op) + repr(numeric)
              if numeric is not None and math.isfinite(numeric) else value)
    sig = [key, result, unit.strip().casefold(), meta.get("reported_label", "").casefold()]
    if (item.get("_override") or meta.get("evidence") in {"assumed", "assumption"}
            or ("visc_trace_for" in item and item["visc_trace_for"] != sig)):
        return {"evidence": "assumed", "_override": True, "coverage_volume_pct": 0.0,
                **({"coverage_mass_pct": 0.0} if "coverage_mass_pct" in item else {})}
    out = {"visc_trace_for": sig}
    if "visc_basis" in item:
        if item["visc_basis"] not in ("vol", "mass", "linear"):
            raise ValueError("Invalid viscosity mixing basis")
        out["visc_basis"] = item["visc_basis"]
    for k in ("coverage_volume_pct", "coverage_mass_pct"):
        if k in item:
            out[k] = _trace_number(item[k], k, pct=True)
    if "visc_note" in item:
        out["visc_note"] = _trace_text(item["visc_note"], 8192)
    if "viscosity_sources" in item:
        if not isinstance(item["viscosity_sources"], list):
            raise ValueError("Viscosity sources must be a list")
        out["viscosity_sources"] = [_viscosity_source(s) for s in item["viscosity_sources"]]
    return out


def _clean_reading(item, value):
    meta = {}
    for k, limit in _META_TEXT.items():
        if item.get(k) is not None:
            s = " ".join(str(item[k]).split())[:limit]
            if s:
                meta[k] = s
    if item.get("source_document_id") is not None:
        doc_id = item["source_document_id"]
        if type(doc_id) is not int or doc_id <= 0:
            raise ValueError("Source document ID must be a positive integer")
        meta["source_document_id"] = doc_id
    for k in ("user_override", "_override"):
        if item.get(k) is True:
            meta[k] = True
    if item.get("coverage_mass_pct") is not None:
        try:
            pct = float(item["coverage_mass_pct"])
            if isinstance(item["coverage_mass_pct"], bool) or not 0 <= pct <= 100:
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ValueError("Mass coverage must be a percentage from 0 to 100") from None
        meta["coverage_mass_pct"] = pct
    status = str(item.get("status") or "").lower().strip()
    if not value and status in {"pending", "nondetect"}:
        value = "Pending" if status == "pending" else "ND"
    fields = _result_fields(value)
    if status in {"pending", "nondetect"} and fields["status"] != status:
        raise ValueError(f"{status} conflicts with the reported value {value}")
    qualifier = str(item.get("qualifier") or "").strip()
    if qualifier and fields["status"] == "reported":
        if not re.fullmatch(r"[<>]=?|[≤≥=]", qualifier):
            raise ValueError("Invalid result qualifier")
        if "qualifier" in fields and fields["qualifier"] != qualifier:
            raise ValueError("The qualifier conflicts with the reported value")
        if "qualifier" not in fields:
            value = qualifier + value
            fields["qualifier"] = qualifier
    return value, {**meta, **fields}


def clean_specs(raw) -> list[dict]:
    """Specs as typed in the review dialog -> what is stored. Raises ValueError with a message for the user."""
    if not isinstance(raw, list):
        raise ValueError("Specs must be a list")
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each spec needs a name and a value")
        label = " ".join(str(item.get("label") or "").split())[:60]
        if not label and item.get("key") in SPECS:
            label = SPECS[item["key"]][0]
        value = " ".join(str(item.get("value") if item.get("value") is not None else "").split())[:40]
        unit = " ".join(str(item.get("unit") or "").split())[:20]
        value, meta = _clean_reading(item, value)
        if not label and not value:
            continue  # an empty row in the dialog
        if not label:
            raise ValueError(f"Name the spec that has the value {value}")
        if not value:
            raise ValueError(f"Enter a value for {label}, or remove the row")
        low = label.lower()
        key = _LABEL_TO_KEY.get(low) or _ALIASES.get(low) or _assay_label_key(label)
        if item.get("key") in _ASSAY_KEYS:
            key = item["key"]
        if key in {"sediment", "asphaltenes"} and not item.get("user_override"):
            # Only explicit lab wording can resolve a historical generic reading. A method
            # alone or our old "TSP / Sediment" display label is not sufficient.
            resolved = _assay_label_key(meta.get("reported_label") or label)
            if key == "sediment" and resolved in (None, "sediment"):
                resolved = _sediment_procedure_key(meta.get("method"), meta.get("procedure"))
            family = {"tsp", "tsa", "tse"} if key == "sediment" else {"asphaltenes_c5", "asphaltenes_c7"}
            if resolved in family:
                key = resolved
        key = key or "x_" + re.sub(r"[^a-z0-9]+", "_", low).strip("_")
        if (key in _ASSAY_KEYS and label != SPECS[key][0] and not meta.get("_override")
                and meta.get("evidence") in (None, "measured", "reported_bound")):
            meta.setdefault("reported_label", label)
        identity = _reading_id({"key": key, **meta})
        if identity in seen:
            raise ValueError(f"{SPECS[key][0] if key in SPECS else label} is listed twice")
        seen.add(identity)
        default_unit = SPECS[key][1] if key in SPECS else ""
        final_unit = unit or default_unit
        # Normalize temperature units ('f' -> '°F', 'c' -> '°C') or inline '208 F' / '>110 °C' on temperature specs
        norm_t = normalize_temp_unit(final_unit)
        if norm_t and (key in _TEMP_VALUE_SPECS or key.startswith("x_") or re.search(r"[°]|deg", final_unit, re.I)):
            final_unit = norm_t
        m_in = _INLINE_TEMP_VAL_RE.match(value)
        if m_in and (key in _TEMP_VALUE_SPECS or not final_unit):
            # Only treat bare single-letter C/F inside value as a unit when it's a known temp spec or has °/deg
            if key in _TEMP_VALUE_SPECS or m_in.group("deg"):
                value = f"{m_in.group('prefix') or ''}{m_in.group('num')}"
                scale = (m_in.group("u1") or m_in.group("u2") or "").upper()
                if not final_unit and scale in ("C", "F"):
                    final_unit = f"°{scale}"
        out.append({
            "key": key,
            "label": SPECS[key][0] if key in SPECS else label,
            "value": value,
            "unit": final_unit,
            **meta,
            **_viscosity_meta(item, key, value, final_unit, meta),
        })
    if len(out) > MAX_SPECS:
        raise ValueError(f"At most {MAX_SPECS} specs per certificate")
    order = {k: i for i, k in enumerate(SPECS)}
    return sorted(out, key=lambda s: order.get(s["key"], len(order)))


def merge_revised_specs(existing, incoming):
    """Merge a re-read/revised certificate for the *same* unit. Not for deliberate full-list edits.

    An absent row is not a deletion. Assay readings with another method, procedure or
    sample remain separate; explicit user overrides survive automated re-reads.
    """
    rows = list(clean_specs(existing or []))
    indices = {_reading_id(row): i for i, row in enumerate(rows)}
    for new in clean_specs(incoming or []):
        ident = _reading_id(new)
        if ident not in indices:
            indices[ident] = len(rows)
            rows.append(new)
        else:
            i = indices[ident]
            old = rows[i]
            before, after = (_revision_order(r.get("coa_revision", "")) for r in (old, new))
            if old.get("user_override") or (before and after and before[0] == after[0] and before > after):
                continue
            rows[i] = new
    return clean_specs(rows)


def received_since(ds, tank_id: str, sample_date: str, today: date) -> dict:
    """Product that has come into the tank after the certificate's date: the reason a COA goes out of date."""
    start = parse_date(sample_date)
    moves, total = [], 0.0
    for m in ds.movements.values():
        day = parse_date(m["move_date"])
        if m["is_potential"] or not (start < day <= today):
            continue  # a "potential" movement has not happened and may never
        bbl = sum(effective_bbl(leg) for leg in ds.legs.get(m["id"], []) if leg["tank_id"] == tank_id)
        if bbl > 0:
            total += bbl
            moves.append({"movement_id": m["id"], "move_code": m["move_code"], "move_date": m["move_date"],
                          "description": (m.get("description") or "").split("\n")[0], "bbl": bbl})
    return {"bbl": total, "count": len(moves), "movements": moves}
