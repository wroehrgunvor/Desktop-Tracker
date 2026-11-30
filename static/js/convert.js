// API gravity conversions and the two price adjustments worked out on the Adjustments tab.
// Arithmetic only: nothing here is saved or sent anywhere.

// The desk's API conversion table (-14.9 to 90 API in steps of 0.1) is these formulas, so any API gives the
// table's figure. app/constants.py has the same ones for deal legs in metric tons.
export const WATER_LB_PER_GAL = 8.32828; // a US gallon of water at 60 F, weighed in air
export const LB_PER_MT = 2204.62125;
export const GAL_PER_BBL = 42;
export const API_MIN = -14.9;
export const API_MAX = 90;

export const sgFromApi = (api) => 141.5 / (131.5 + api);
export const apiFromSg = (sg) => 141.5 / sg - 131.5;

// ASTM D1250-04 / API MPMS Ch 11.1 (Table 6B / 54B — Generalized Products) thermal expansion & density @ T.
export const WATER_DENS_60F = 999.016; // kg/m³ of pure water at 60 °F (ITS-90)
export const cToF = (c) => (c * 9) / 5 + 32;
export const fToC = (f) => ((f - 32) * 5) / 9;

/** Thermal expansion coefficient alpha_60 (per °F) at rho60 (kg/m³) per ASTM D1250-04 Table 6B/54B. */
export function alpha60Generalized(rho60) {
  const r = Math.max(500, Math.min(1300, Number(rho60)));
  if (r >= 838.3127) return 103.8720 / (r * r) + 0.2701 / r;           // Fuel oils
  if (r >= 787.5195) return 330.3010 / (r * r);                        // Jet / kerosene / gasoil
  if (r >= 770.3520) return -0.00336312 + 2680.3206 / (r * r);         // Transition zone
  return 192.4571 / (r * r) + 0.2438 / r;                              // Gasolines
}

/** Volume Correction Factor (CTL, base 60 °F -> tempF) per API MPMS Ch 11.1. */
export function vcfFromSg(sg60, tempF = 60) {
  const rho60 = sg60 * WATER_DENS_60F;
  const a60 = alpha60Generalized(rho60);
  const dt = tempF - 60;
  return Math.exp(-a60 * dt * (1 + 0.8 * a60 * dt));
}

/** Density (kg/m³) at temperature `tempF` (°F) from Specific Gravity 60/60 °F. */
export function densAtTempFromSg(sg60, tempF = 59) {
  return sg60 * WATER_DENS_60F * vcfFromSg(sg60, tempF);
}

/** Solve Specific Gravity 60/60 °F from observed density `densKgm3` (kg/m³) at `tempF` (°F). */
export function sgFromDensAtTemp(densKgm3, tempF = 59) {
  let sg = densKgm3 / WATER_DENS_60F;
  for (let i = 0; i < 8; i++) {
    const vcf = vcfFromSg(sg, tempF);
    const nextSg = densKgm3 / (WATER_DENS_60F * vcf);
    if (Math.abs(nextSg - sg) < 1e-11) { sg = nextSg; break; }
    sg = nextSg;
  }
  return sg;
}

// Standard 15 °C (59 °F) convenience wrappers (matches app/platts_specs.py: 11.20 °API <-> 991.0 kg/m³).
export const dens15FromSg = (sg) => densAtTempFromSg(sg, 59);
export const sgFromDens15 = (densKgm3) => sgFromDensAtTemp(densKgm3, 59);
export const dens15FromApi = (api) => dens15FromSg(sgFromApi(api));
export const apiFromDens15 = (densKgm3) => apiFromSg(sgFromDens15(densKgm3));
export const lbPerGal = (sg) => sg * WATER_LB_PER_GAL;
export const bblPerMt = (sg) => LB_PER_MT / (lbPerGal(sg) * GAL_PER_BBL);

/** A quantity in BBL, KB or MT as barrels and metric tons at a specific gravity. */
export function convertQty(qty, unit, sg) {
  const perMt = bblPerMt(sg);
  const bbl = unit === 'MT' ? qty * perMt : unit === 'KB' ? qty * 1000 : qty;
  return { bbl, mt: bbl / perMt };
}

/** API (gravity) adjustment: the price moves with the actual SG over the contract SG. */
export function apiAdjustment({ price, qty, contractSg, actualSg }) {
  const multiple = actualSg / contractSg;
  const adjusted = price * multiple;
  return { before: qty * price, multiple, adjusted, difference: price - adjusted, total: qty * adjusted };
}

/** The slider the viscosity calculator starts from: $/bbl per cSt, added below the base and deducted above it.
 *  Each band runs from the one before it to its `to`; the last one has no end. */
export const startingSlider = () => ({
  base: 60,
  below: [{ to: 45, rate: 0.045 }, { to: 30, rate: 0.07 }, { to: 20, rate: 0.12 }, { to: null, rate: 0.18 }],
  above: [{ to: 75, rate: 0.03 }, { to: 100, rate: 0.02 }, { to: null, rate: 0.01 }],
});

/** What is wrong with a slider, or null. A band with no `to` runs on without end; bands after it are not used.
 *  With an actual viscosity only the side it falls on is looked at: the other side plays no part in the result. */
export function sliderProblem({ base, below, above }, actual = null) {
  if (!(base > 0)) return 'Enter the contract viscosity';
  const sides = [[below, true], [above, false]].filter(([, down]) => actual == null || (down ? actual < base : actual > base));
  for (const [bands, down] of sides) {
    let from = base;
    for (const band of bands) {
      if (!(band.rate >= 0)) return 'Every band needs a rate';
      if (band.to == null) break;
      if (down ? !(band.to < from) : !(band.to > from)) {
        return `The bands ${down ? 'below' : 'above'} the base must step ${down ? 'down' : 'up'} from it: ${band.to} does not`;
      }
      from = band.to;
    }
  }
  return null;
}

/** $/bbl for an actual viscosity, at the exact reading: each band's rate times the cSt that fall inside it.
 *  Returns the total (positive below the base, negative above) and the bands that made it up. */
export function viscPerBbl(actual, { base, below, above }) {
  const down = actual < base;
  const parts = [];
  let from = base;
  let total = 0;
  for (const band of down ? below : above) {
    const open = band.to == null;
    const end = open ? actual : down ? Math.max(band.to, actual) : Math.min(band.to, actual);
    const cst = Math.abs(from - end);
    if (cst > 0) parts.push({ from, to: end, cst, rate: band.rate, amount: (down ? 1 : -1) * cst * band.rate });
    total += cst * band.rate;
    from = end;
    if (open || end === actual) break;
  }
  // past the last band and it has an end: the slider does not say
  return { perBbl: from === actual ? (down ? total : -total) : NaN, parts };
}

/** Viscosity adjustment: the slider's $/bbl on top of average + premium. */
export function viscAdjustment({ price, qty, actual, slider }) {
  const { perBbl, parts } = viscPerBbl(actual, slider);
  const adjusted = price + perBbl;
  return { before: qty * price, difference: slider.base - actual, perBbl, parts, adjusted, total: qty * adjusted };
}
