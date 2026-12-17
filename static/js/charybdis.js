// Charybdis — Dual-Surface Scylla Blending Architecture:
//   Surface 1 (!isCharybdisPopout): At-a-Glance Info & Spec Tracker Hub inside Scylla's Charybdis tab.
//   Surface 2 (isCharybdisPopout):  Detached Visual & GUI Blending Studio (?popout=charybdis).

import { api, get, post, put, del, CLIENT } from './api.js';
import { state, on, refreshBoard } from './state.js';
import { h, setChildren, fmtNum, fmtDate, options, toast, debounce, parseNumber } from './util.js';
import { confirmDialog } from './modals.js';
import { wireDrop } from './drawer.js';
import { postBus, onBus, hasOpenPeer } from './bus.js';
import { sensitivitySheet } from './charybdis_sensitivity.js';
import { createPairExplorer, available } from './charybdis_pair.js';
import { createStagedPlanController } from './charybdis_staged.js';
import {
  SEDIMENT_ASSAYS, isSedimentAssay, syntheticSource, sedimentInputDisplay, sedimentReadout, sedimentTargets, savedSedimentSummary, blendVerdict, viscosityMethodLabel,
  streamColor,
  summarizeEnvelopeLimits,
  renderRecipeStack,
  renderBulletGauge,
  renderKeyBulletStrip,
  renderTankRow,
  renderQualityMapSvg,
  renderBlendFlowSvg,
  renderSensitivitySweepPanel,
} from './charybdis_visuals.js';
import {
  savedBlendToStreamComponent,
  openCarrierPickerModal,
  openSpotStreamModal,
  openEditStreamSpecsModal,
  openCustomLimitsDialog,
  openPushToScheduleModal,
  openDuplicateScaleDialog,
  openCompareModal,
  openBackcastModal,
} from './charybdis_modals.js';

const root = () => document.getElementById('view-charybdis');
export const isCharybdisPopout = () => new URLSearchParams(location.search).get('popout') === 'charybdis';

let els = null;
let subMode = 'workbench'; // 'workbench' | 'staged' | 'library' (Pop-Out Studio)
let stagedCtrl = null;
let ctx = null;
let evalRes = null;
let blendsList = [];
let evalSeq = 0;
let pendingHandoffDetail = null;

const explorer = createPairExplorer();
const hubState = {
  lensProfile: 'USGC_MF_05',
  snapshotDate: '',
  map: false,
};

const chartState = { compA: 0, compB: 1 }; // pair used by Hit Target
const sensitivitySelections = new WeakMap(); // scenario exploration is per open draft, not part of a saved recipe
let evaluatedRecipe = null, evaluatedSeq = -1;
const libFilter = { status: '', q: '', selected: new Set(), expanded: new Set() };
const studioUi = {
  lockTotalToTarget: true,
  slackIdx: null,
  assumpTab: 'physics', // 'physics' | 'biases' | 'streams' | 'all'
  flowCollapsed: true,
  limitsOpen: false,
};
const references = new WeakMap();
const qualityFilters = new WeakMap();

const optUi = {
  objective: 'min_change', // 'min_change' | 'min_cost' | 'max_margin' | 'stream_priority' | 'max_volume' | 'min_volume' | 'min_giveaway' | 'custom_weights'
  volumeMode: 'exact',     // 'exact' | 'range' | 'free'
  minTotalBbl: null,
  maxTotalBbl: null,
  priceBasis: 'bbl',       // 'bbl' | 'mt'
  sellPricePerMt: null,
  conserveIndices: [],
  burnIndices: [],
  customWeights: [],
  giveawaySpec: 'sulfur',
  headroomPct: 4,          // Operational transfer & lab tolerance buffer % (default 4% inside 3–5% band; 0% = zero buffer)
  _headroomDraftStr: null,
  rulesOpen: false,
  allowCandidateTanks: false,
  excludedTankIds: [],
  maxActiveStreams: null,   // null | 2 | 3 | 4
  minActiveBbl: 0,
  preferFewerStreams: true, // Prefer fewer tanks & avoid <3% operational slivers when feasible
  gradeEconomics: true,     // Pricing-aware: prefer HSFO -> LSFO upgrade, avoid LSFO -> HSFO downgrade
  forbidH2sScavenger: false,// Exclude H2S scavenger-treated streams (Valero / P66 Pajaritos)
  deliveryTempF: null,      // Optional max delivery temp check in °F (e.g. 125°F for P66)
  econSliders: { api_basis: null, api_slider_per_deg: null, api_slider_mode: 'two_sided', flash_basis_f: null, flash_discount_per_f: null },
  activeTypicals: null,     // Optional preset typicals (e.g. PMI 11.5° API / 300 cSt / 4.0% S) loadable as soft aims
  wholeRailcars: true,
  missingSpecPolicy: 'inherit', // 'inherit' | 'normalize' | 'zero_trace' | 'assume_limit'
  specAims: {},
  softSpecs: [],
  busy: false,
  undoStack: [],
  lastResult: null,
};

const ZERO_TRACE_KEYS = new Set([
  'ash', 'alsi', 'aluminium', 'silicon', 'vanadium', 'nickel',
  'sodium', 'iron', 'calcium', 'zinc', 'phosphorus', 'potassium', 'copper',
  'organic_chlorides', 'chlorides', 'h2s', 'fame', 'water', 'bsw',
]);

function jsBblPerMt(api = 15) {
  const clApi = Math.max(-14.9, Math.min(90, Number.isFinite(Number(api)) ? Number(api) : 15));
  const sg = 141.5 / (131.5 + clApi);
  return Math.round((2204.62125 / (sg * 8.32828 * 42)) * 10000) / 10000;
}

function jsDens15FromSg(sg) {
  return Math.round((Number(sg) * 999.016 + 0.378) * 10) / 10;
}

function normalizeTempReadingF(entry) {
  if (!entry || entry.value == null || String(entry.value).trim() === '') return null;
  const raw = String(entry.value).trim();
  const m = raw.match(/^[<≤>≥]?\s*(-?\d+(?:\.\d+)?)\s*(?:°?\s*([CFcf]))?/);
  if (!m) return null;
  const num = Number(m[1]);
  if (!Number.isFinite(num)) return null;
  let sc = (m[2] || '').toUpperCase();
  if (!sc && entry.unit) {
    const u = String(entry.unit).toUpperCase().replace(/DEG|°|\s+/g, '');
    if (u === 'C' || u === 'F') sc = u;
  }
  if (!sc) sc = entry.key === 'flash' ? (num >= 105 ? 'F' : 'C') : (num > 40 ? 'F' : 'C');
  const fVal = sc === 'C' ? (num * 9) / 5 + 32 : num;
  return Math.round(fVal * 10) / 10;
}

// Mirror blend_math's input qualification before either mixing or solving.
// Temperature is a property of the sample, not the selected blending index.
const viscosityTemp = /([-+]?\d+(?:\.\d+)?)\s*(?:°|deg(?:rees?)?\.?)?\s*(C(?:elsius)?|F(?:ahrenheit)?)\b/gi;
const viscosityNumber = /^\s*([<>≤≥])?\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*$/;
const d7152 = v => Math.log10(Math.log10(Math.max(v, .300001) + .7));
const vbi = v => 14.534 * Math.log(Math.log(Math.max(v, .25) + .8)) + 10.975;
const invD7152 = i => Math.max(.25, 10 ** (10 ** i) - .7);
const viscosityBias = cfg => Math.max(-200, Math.min(200, Number(cfg.visc_bias_cst) || 0));
function viscosityTemperature(s, issues) {
  const temps = new Set();
  for (const field of [s.reported_label, s.label, s.unit]) {
    for (const [, n, scale] of String(field || '').matchAll(viscosityTemp)) {
      temps.add(Number((/^f/i.test(scale) ? (Number(n) - 32) * 5 / 9 : Number(n)).toFixed(4)));
    }
  }
  if (s.key !== 'visc') temps.add(Number(s.key.slice(4)));
  const [t] = temps;
  if (temps.size !== 1 || ![40, 50, 100].includes(t)) {
    issues.push(`Viscosity at ${[...temps].sort((a,b) => a-b).map(n => `${n}°C`).join('/') || 'unstated temperature'} not used for 50°C prediction`);
    return null;
  }
  const unit = String(s.unit || '').replace(viscosityTemp, '').toLowerCase().replace(/\bat\b|[\s@()^]/g, '').replaceAll('²', '2');
  if (!['', 'cst', 'centistoke', 'centistokes', 'mm2/s', 'mm2/sec'].includes(unit)) {
    issues.push(`Viscosity unit ${s.unit} is not kinematic cSt or mm²/s`);
    return null;
  }
  return t;
}

export function viscositySource(c, cfg = {}) {
  const issues = [], rows = new Map(), points = new Map();
  for (const s of c.specs || []) {
    if (!/^visc(?:\d+)?$/.test(s?.key)) continue;
    const t = viscosityTemperature(s, issues);
    if (t != null && (!rows.has(t) || s.key === `visc${t}`)) rows.set(t, s);
  }
  for (const [t, s] of rows) {
    if (t !== 50 && rows.get(50)?._override && !s._override) continue;
    const m = String(s.value ?? '').match(viscosityNumber), n = Number(m?.[2]?.replaceAll(',', ''));
    if (!m || !Number.isFinite(n) || n <= 0) { issues.push(`Invalid kinematic viscosity at ${t}°C`); continue; }
    const evidence = s._override ? 'assumption' : syntheticSource(c) && (!s.evidence || s.evidence === 'measured') ? 'predicted' : s.evidence || 'measured';
    points.set(t, { t, n, s, op: m[1], evidence });
  }
  const result = (value_cst, evidence, method, samples, note = null, walther_slope = null) => ({
    value_cst, evidence, method, source_temps_c: samples.map(v => v.t), source_values_cst: samples.map(v => v.n),
    target_temp_c: 50, walther_slope, note,
  });
  const direct = points.get(50);
  if (direct && !direct.op && direct.n > .2) {
    const src = result(direct.n, direct.evidence, 'at_50c', [direct], direct.s.visc_note);
    if (direct.evidence === 'predicted' || 'coverage_volume_pct' in direct.s) src.coverage_volume_pct = direct.s.coverage_volume_pct ?? null;
    return src;
  }
  const samples = [points.get(40), points.get(100)].filter(v => v && !v.op && v.n > .3);
  if (samples.length) {
    const [a, b] = samples;
    const setting = String(cfg.walther_slope ?? '').trim() ? Number(cfg.walther_slope) : NaN;
    const slope = b ? (d7152(a.n) - d7152(b.n)) / Math.log10((b.t + 273.15) / (a.t + 273.15))
      : Number.isFinite(setting) ? Math.min(8, Math.max(1, setting)) : 3.5;
    const value = invD7152(d7152(a.n) - slope * Math.log10(323.15 / (a.t + 273.15)));
    if (Number.isFinite(value)) return { ...result(Number(value.toFixed(2)), 'estimated', b ? 'walther_two_point' : 'walther_one_point', samples,
      `Walther estimate from ${samples.map(v => `${v.n} cSt @ ${v.t}°C`).join(' and ')} (${b ? 'fitted' : 'assumed'} B=${Number(slope.toPrecision(5))})`, slope),
      source_evidence: samples.map(v => v.evidence) };
  }
  if (direct?.op) {
    const factor = /[<≤]/.test(direct.op) ? ({ half_limit: .5, zero: 0 }[cfg.censored_mode] ?? 1) : 1;
    if (factor * direct.n > .2) return result(factor * direct.n, 'assumption', 'reported_bound', [direct],
      `50°C reporting bound ${direct.s.value} cSt used as a planning assumption`);
  }
  for (const t of [40, 100]) if (points.get(t)?.op) issues.push(`Censored ${t}°C viscosity not used for Walther translation`);
  return result(null, 'missing', 'unavailable', [], issues.join('; ') || 'No qualified viscosity reading');
}

function viscositySourceLabel(src) {
  if (!src || src.value_cst == null) return src?.note || 'No qualified viscosity reading';
  const samples = (src.source_temps_c || []).map((t, i) => `${src.source_values_cst?.[i] ?? '—'} cSt @ ${t}°C`).join(' and ');
  return `${src.evidence} · ${src.note || samples}${src.source_evidence?.some(e => e !== 'measured') ? ` (inputs: ${src.source_evidence.join(', ')})` : ''}`;
}

// Match the backend mass weights for viscosity only; leave other planning
// assumptions untouched. Density-only inputs derive rounded API before SG.
function viscositySg(c) {
  const rows = new Map((c.specs || []).filter(s => s?.key).map(s => [s.key, s]));
  const override = ['api', 'sg', 'density'].some(k => rows.get(k)?._override);
  const read = key => {
    const row = rows.get(key);
    if (override && !row?._override) return NaN;
    const m = String(row?.value ?? '').match(viscosityNumber);
    return m && !m[1] ? Number(m[2].replaceAll(',', '')) : NaN;
  };
  const sg = read('sg'), density = read('density');
  let api = read('api');
  if (sg > .6 && sg < 1.3) return sg;
  if (api >= -5 && api <= 70) return Number((141.5 / (131.5 + api)).toFixed(5));
  if ((density > 600 && density < 1300) || (density > .6 && density < 1.3)) {
    const kg = Number((density < 2 ? density * 1000 : density).toFixed(1)), s = (kg - .378) / 999.016;
    api = Number((141.5 / s - 131.5).toFixed(2));
    return Number((api >= -14.9 && api <= 90 ? 141.5 / (131.5 + api) : s).toFixed(5));
  }
  return .955;
}

function viscosityAtVolumes(comps, sources, cfg, volumeAt) {
  let total = 0, volume = 0, weights = 0, indices = 0, linear = 0, covered = 0;
  let unknown = false;
  for (const [i, c] of comps.entries()) {
    const q = Number(volumeAt(c, i));
    if (!(q > 0)) continue;
    total += q;
    const src = sources[i], v = src.value_cst;
    if (!Number.isFinite(v)) continue;
    const w = cfg.visc_basis === 'mass' ? q * Number(viscositySg(c).toFixed(5)) : q;
    indices += w * (cfg.visc_basis === 'mass' ? d7152(v) : cfg.visc_basis === 'linear' ? v : vbi(v));
    weights += w; volume += q; linear += q * v;
    const pct = 'coverage_volume_pct' in src ? src.coverage_volume_pct : 100;
    if (Number.isFinite(pct) && pct >= 0 && pct <= 100) covered += q * pct;
    else unknown = true;
  }
  const mean = indices / weights;
  const raw = cfg.visc_basis === 'mass' ? invD7152(mean) : cfg.visc_basis === 'linear' ? mean : Math.exp(Math.exp((mean - 10.975) / 14.534)) - .8;
  return { visc50: weights ? Number(Math.max(.3, raw + viscosityBias(cfg)).toFixed(2)) : null,
    visc50_linear: volume ? Number((linear / volume).toFixed(2)) : null, coverage_volume_pct: unknown ? null : total ? Math.min(100, covered / total) : 0 };
}

function extractQuickSpecMap(specs) {
  const byK = Object.fromEntries((specs || []).filter((s) => s?.key).map((s) => [s.key, s]));
  const out = {};
  for (const k of ['api', 'sulfur', 'alsi', 'sbn', 'in_num', 'p_value', 'spot_test']) {
    if (byK[k]?.value != null && String(byK[k].value).trim() !== '') {
      out[k] = String(byK[k].value).trim();
    }
  }
  const anilF = normalizeTempReadingF(byK.aniline);
  if (anilF != null) out.aniline = String(anilF);
  const source = viscositySource({ specs });
  if (source.method === 'at_50c' || source.method === 'reported_bound') {
    out.visc50 = source.method === 'at_50c' ? String(source.value_cst)
      : String((specs || []).findLast(s => /^visc(?:\d+)?$/.test(s.key) && viscosityTemperature(s, []) === 50)?.value ?? '');
  }
  for (const tk of ['flash', 'pour']) {
    const fNum = normalizeTempReadingF(byK[tk]);
    if (fNum != null) out[tk] = String(fNum);
  }
  return out;
}

function ensureBaseSpecs(comp) {
  if (!comp || typeof comp !== 'object') return;
  if (!comp._baseSpecs) {
    comp._baseSpecs = extractQuickSpecMap(comp.specs || []);
  }
}

function isStreamCellEdited(comp, key, curStr) {
  ensureBaseSpecs(comp);
  const baseStr = comp._baseSpecs?.[key] ?? '';
  const curClean = String(curStr ?? '').trim();
  if (baseStr === '' && curClean === '') return false;
  const nBase = parseNumber(baseStr);
  const nCur = parseNumber(curClean);
  if (Number.isFinite(nBase) && Number.isFinite(nCur)) {
    return Math.abs(nBase - nCur) > 1e-4;
  }
  return baseStr !== curClean;
}

function refreshStreamEditedFlag(comp) {
  ensureBaseSpecs(comp);
  const curMap = extractQuickSpecMap(comp.specs || []);
  const edited = (comp.specs || []).some((s) => isSedimentAssay(s.key) && (s._override || ['assumption', 'assumed'].includes(s.evidence))) ||
    ['api', 'visc50', 'sulfur', 'flash', 'pour', 'alsi'].some((k) =>
    isStreamCellEdited(comp, k, curMap[k] ?? ''));
  comp._customSpecsEdited = edited;
  return edited;
}

function normalizeTargetLim(key, lim) {
  if (!lim || (lim.min == null && lim.max == null)) return null;
  if ((key === 'flash' || key === 'pour') && lim.scale === 'C') {
    return {
      ...lim,
      min: lim.min != null ? Math.round((Number(lim.min) * 9 / 5 + 32) * 10) / 10 : null,
      max: lim.max != null ? Math.round((Number(lim.max) * 9 / 5 + 32) * 10) / 10 : null,
      scale: 'F',
      _origScale: 'C',
      _origMin: lim.min,
      _origMax: lim.max,
    };
  }
  return lim;
}

function clampHeadroomPct(val) {
  if (val == null || val === '') return 4;
  const n = Number(val);
  if (!Number.isFinite(n)) return 4;
  return Math.max(0, Math.min(25, Math.round(n * 100) / 100));
}

function fmtCleanAimNum(v) {
  return Math.round(Number(v) * 1e5) / 1e5;
}

function computeBufferedSpecBoundsJs(key, lim, headroomPct = 4) {
  if (isSedimentAssay(key)) return {};
  const p = clampHeadroomPct(headroomPct);
  if (!lim || typeof lim !== 'object' || p <= 1e-9) return {};
  const lo = lim.min != null && lim.min !== '' && Number.isFinite(Number(lim.min)) ? Number(lim.min) : null;
  const hi = lim.max != null && lim.max !== '' && Number.isFinite(Number(lim.max)) ? Number(lim.max) : null;
  if (lo == null && hi == null) return {};

  if (['flash', 'pour', 'aniline', 'cloud', 'cfpp'].includes(key)) {
    const sc = lim.scale === 'C' ? 'C' : 'F';
    let ins = sc === 'C' ? (100 * (p / 100)) * (5 / 9) : 100 * (p / 100);
    if (lo != null && hi != null) ins = Math.min(ins, 0.25 * Math.max(0, hi - lo));
    const out = { scale: sc };
    if (lo != null && ins > 1e-9) out.min = Math.round((lo + ins) * 100) / 100;
    if (hi != null && ins > 1e-9) out.max = Math.round((hi - ins) * 100) / 100;
    return out.min != null || out.max != null ? out : {};
  }
  if (key === 'api') {
    const cap = lo != null && hi != null ? 0.25 * Math.max(0, hi - lo) : null;
    const out = {};
    if (lo != null) {
      let ins = Math.max(0.25, Math.abs(lo) * (p / 100));
      if (cap != null) ins = Math.min(ins, cap);
      if (ins > 1e-9) out.min = Math.round((lo + ins) * 100) / 100;
    }
    if (hi != null) {
      let ins = Math.max(0.25, Math.abs(hi) * (p / 100));
      if (cap != null) ins = Math.min(ins, cap);
      if (ins > 1e-9) out.max = Math.round((hi - ins) * 100) / 100;
    }
    return out;
  }
  if (key === 'density' || key === 'ccai') {
    const span = key === 'density' ? 80 : 100;
    let ins = span * (p / 100);
    if (lo != null && hi != null) ins = Math.min(ins, 0.25 * Math.max(0, hi - lo));
    const out = {};
    if (lo != null && ins > 1e-9) out.min = Math.round((lo + ins) * 100) / 100;
    if (hi != null && ins > 1e-9) out.max = Math.round((hi - ins) * 100) / 100;
    return out;
  }
  const cap = lo != null && hi != null ? 0.25 * Math.max(0, hi - lo) : null;
  const out = {};
  if (lo != null) {
    let ins = Math.abs(lo) * (p / 100);
    if (cap != null) ins = Math.min(ins, cap);
    if (ins > 1e-9) out.min = fmtCleanAimNum(lo + ins);
  }
  if (hi != null) {
    let ins = Math.abs(hi) * (p / 100);
    if (cap != null) ins = Math.min(ins, cap);
    if (ins > 1e-9) out.max = fmtCleanAimNum(hi - ins);
  }
  return out;
}

function resolveEffectiveClientLimits(specProfile, customLimits) {
  const cl = cloneObj(customLimits || {});
  if (specProfile && specProfile !== 'CUSTOM') {
    const prof = (ctx?.profiles || []).find((pr) => pr.code === specProfile);
    const env = prof?.envelope;
    if (env) {
      Object.assign(cl, sedimentTargets(cl, prof));
      if (!cl.sulfur && env.sulfur_max != null) cl.sulfur = { max: env.sulfur_max };
      if (!cl.visc50 && (env.visc50_min != null || env.visc50_max != null)) {
        cl.visc50 = {};
        if (env.visc50_min != null) cl.visc50.min = env.visc50_min;
        if (env.visc50_max != null) cl.visc50.max = env.visc50_max;
      }
      if (!cl.visc40 && (env.visc40_min != null || env.visc40_max != null)) {
        cl.visc40 = {};
        if (env.visc40_min != null) cl.visc40.min = env.visc40_min;
        if (env.visc40_max != null) cl.visc40.max = env.visc40_max;
      }
      if (!cl.density && !cl.api && env.density_max != null) cl.density = { max: env.density_max };
      else if (!cl.api && (env.api_min != null || env.api_max != null)) {
        cl.api = {};
        if (env.api_min != null) cl.api.min = env.api_min;
        if (env.api_max != null) cl.api.max = env.api_max;
      }
      if (!cl.ccai && env.ccai_max != null) cl.ccai = { max: env.ccai_max };
      if (!cl.flash && env.flash_min_f != null) cl.flash = { min: env.flash_min_f, scale: 'F' };
      if (!cl.pour && env.pour_max_f != null) cl.pour = { max: env.pour_max_f, scale: 'F' };
      if (!cl.alsi && env.alsi_max != null) cl.alsi = { max: env.alsi_max };
      if (!cl.carbon && env.carbon_max != null) cl.carbon = { max: env.carbon_max };
      if (!cl.water && env.water_max != null) cl.water = { max: env.water_max };
      if (!cl.ash && env.ash_max != null) cl.ash = { max: env.ash_max };
      if (!cl.vanadium && env.vanadium_max != null) cl.vanadium = { max: env.vanadium_max };
      if (!cl.sodium && env.sodium_max != null) cl.sodium = { max: env.sodium_max };
      if (!cl.h2s && env.h2s_max != null) cl.h2s = { max: env.h2s_max };
      if (!cl.tan && env.tan_max != null) cl.tan = { max: env.tan_max };
      if (!cl.fame && env.fame_max != null) cl.fame = { max: env.fame_max };
      if (!cl.organic_chlorides && env.organic_chlorides_max != null) cl.organic_chlorides = { max: env.organic_chlorides_max };
    }
  }
  return cl;
}

function computeHeadroomAimsJs(limitsObj, headroomPct = 4, specAims = {}) {
  const p = clampHeadroomPct(headroomPct);
  const auto = {};
  if (p > 1e-9) {
    for (const [k, lim] of Object.entries(limitsObj || {})) {
      if (!lim || typeof lim !== 'object') continue;
      if (k === 'density' && specAims?.api?.min != null) continue;
      const buf = computeBufferedSpecBoundsJs(k, lim, p);
      if (buf.min != null || buf.max != null) auto[k] = buf;
    }
  }
  const merged = cloneObj(auto);
  for (const [k, eb] of Object.entries(specAims || {})) {
    if (isSedimentAssay(k)) continue;
    if (!eb || typeof eb !== 'object') continue;
    const lo = eb.min != null && eb.min !== '' && Number.isFinite(Number(eb.min)) ? Number(eb.min) : null;
    const hi = eb.max != null && eb.max !== '' && Number.isFinite(Number(eb.max)) ? Number(eb.max) : null;
    if (lo == null && hi == null) continue;
    const isTemp = ['flash', 'pour', 'aniline', 'cloud'].includes(k);
    if (!merged[k]) {
      merged[k] = {};
      if (isTemp && eb.scale) merged[k].scale = eb.scale;
    } else if (isTemp && eb.scale && merged[k].scale && eb.scale !== merged[k].scale) {
      const toC = eb.scale === 'C';
      if (merged[k].min != null) merged[k].min = Math.round((toC ? ((merged[k].min - 32) * 5) / 9 : (merged[k].min * 9) / 5 + 32) * 100) / 100;
      if (merged[k].max != null) merged[k].max = Math.round((toC ? ((merged[k].max - 32) * 5) / 9 : (merged[k].max * 9) / 5 + 32) * 100) / 100;
      merged[k].scale = eb.scale;
    }
    if (lo != null) merged[k].min = lo;
    if (hi != null) merged[k].max = hi;
    if (merged[k].min != null && merged[k].max != null && merged[k].min >= merged[k].max) {
      if (lo != null && hi == null) delete merged[k].max;
      else if (hi != null && lo == null) delete merged[k].min;
    }
  }
  return merged;
}

function summarizeCustomTargets(b) {
  const cl = b?.custom_limits || {};
  const parts = [];
  if (b?.target_total_bbl && b.status !== 'template') {
    parts.push(`Tgt ${fmtNum(b.target_total_bbl / 1000, 1)}kb`);
  }
  if (cl.sulfur?.max != null) parts.push(`S ≤${cl.sulfur.max}%`);
  if (cl.visc50?.max != null) parts.push(`V50 ≤${cl.visc50.max}`);
  else if (cl.visc50?.min != null) parts.push(`V50 ≥${cl.visc50.min}`);
  if (cl.api?.min != null) parts.push(`API ≥${cl.api.min}`);
  else if (cl.api?.max != null) parts.push(`API ≤${cl.api.max}`);
  if (cl.flash?.min != null) parts.push(`FP ≥${cl.flash.min}°${cl.flash.scale || 'F'}`);
  if (cl.pour?.max != null) parts.push(`PP ≤${cl.pour.max}°${cl.pour.scale || 'F'}`);
  if (cl.alsi?.max != null) parts.push(`Al+Si ≤${cl.alsi.max}`);
  return parts.length ? parts.slice(0, 4).join(' · ') : (b?.profile?.short_name || b?.spec_profile || 'Target Specs');
}

const DEFAULT_ASSUMPTIONS = {
  visc_basis: 'vol',            // 'vol' | 'mass' | 'linear'
  walther_slope: 3.5,           // ASTM D341 slope B
  flash_method: 'ethyl',        // 'ethyl' | 'texaco' | 'min' | 'custom'
  flash_exponent: -0.06,
  pour_method: 'ethyl',         // 'ethyl' | 'generic' | 'max' | 'custom'
  pour_exponent: 0.08,
  censored_mode: 'at_limit',    // 'at_limit' | 'half_limit' | 'zero'
  missing_spec_mode: 'normalize', // 'normalize' | 'zero_trace'
  shrinkage_pct: 0,
  auto_shrinkage: false,
  drain_floor_mode: 'critical_heel', // 'critical_heel' | 'min_circ'
  visc_bias_cst: 0,
  sulfur_bias_wt: 0,
  api_bias: 0,
  flash_bias_f: 0,
  pour_bias_f: 0,
};

const TARGET_SPEC_PRESETS = {
  LSFO_05: {
    label: 'LSFO / 0.5% Marine',
    grade: 'LSFO',
    limits: {
      sulfur: { max: 0.50 },
      visc50: { min: 30, max: 380 },
      api: { min: 11.2 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 86, scale: 'F' },
      alsi: { max: 60 },
      water: { max: 0.50 },
      tsp: { max: 0.10 },
      ash: { max: 0.10 },
      vanadium: { max: 350 },
    },
  },
  HSFO_35: {
    label: 'HSFO 3.5% (RMG 380)',
    grade: 'HSFO',
    limits: {
      sulfur: { max: 3.50 },
      visc50: { max: 380 },
      api: { min: 11.2 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 86, scale: 'F' },
      alsi: { max: 60 },
      water: { max: 0.50 },
      ash: { max: 0.10 },
      vanadium: { max: 350 },
      sediment: { max: 0.10 },
    },
  },
  RMK_500: {
    label: 'HSFO RMK 500 (Maersk)',
    grade: 'HSFO',
    limits: {
      sulfur: { max: 3.50 },
      visc50: { max: 500 },
      api: { min: 8.5 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 86, scale: 'F' },
      alsi: { max: 60 },
      water: { max: 0.50 },
      carbon: { max: 20.0 },
      ash: { max: 0.15 },
      vanadium: { max: 450 },
      sediment: { max: 0.10 },
    },
  },
  PMI_TERM: {
    label: 'PMI Gulf/EC Term',
    grade: 'HSFO',
    typicals: { api: { min: 11.5 }, visc50: { max: 300 }, sulfur: { max: 4.0 } },
    limits: {
      sulfur: { max: 4.50 },
      api: { min: 10.0, max: 13.0 },
      visc50: { min: 10, max: 800 },
      flash: { min: 140, scale: 'F' },
      alsi: { max: 60 },
      vanadium: { max: 350 },
      water: { max: 0.50 },
    },
  },
  NO6_10: {
    label: 'No. 6 1.0%S Utility',
    grade: 'LSFO',
    limits: {
      sulfur: { max: 1.00 },
      visc50: { min: 65, max: 425 },
      api: { min: 10.0, max: 19.0 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 60, scale: 'F' },
      alsi: { max: 80 },
      water: { max: 0.50 },
      sediment: { max: 0.10 },
    },
  },
  SLURRY: {
    label: 'USGC FCC Slurry',
    grade: 'HSFO',
    limits: {
      sulfur: { max: 3.50 },
      api: { max: 3.0 },
      flash: { min: 150, scale: 'F' },
      alsi: { max: 250 },
      bsw: { max: 0.50 },
    },
  },
  VGO_05: {
    label: 'Low-Sulfur VGO 0.5%',
    grade: 'VLSFO',
    limits: {
      sulfur: { max: 0.50 },
      api: { min: 21.0, max: 30.0 },
      flash: { min: 150, scale: 'F' },
      carbon: { max: 0.70 },
      bsw: { max: 0.50 },
    },
  },
  LATAM_16: {
    label: 'LatAm FO 1.6%S',
    grade: 'HSFO',
    limits: {
      sulfur: { max: 1.60 },
      visc50: { max: 380 },
      api: { min: 11.2 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 86, scale: 'F' },
      alsi: { max: 60 },
      water: { max: 0.50 },
    },
  },
  ISO24_RMG380_05: {
    label: 'ISO24 RMG 380-0,5',
    profile: 'ISO24_RMG380_05',
    grade: 'VLSFO',
    limits: {
      sulfur: { max: 0.50 },
      visc50: { min: 120, max: 380 },
      density: { max: 991.0 },
      ccai: { max: 870 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 86, scale: 'F' },
      alsi: { max: 60 },
      water: { max: 0.50 },
      tsp: { max: 0.10 },
      carbon: { max: 18.0 },
      ash: { max: 0.100 },
      vanadium: { max: 350 },
      sodium: { max: 100 },
    },
  },
  ISO24_RME180_05: {
    label: 'ISO24 RME 180-0,5',
    profile: 'ISO24_RME180_05',
    grade: 'VLSFO',
    limits: {
      sulfur: { max: 0.50 },
      visc50: { min: 20, max: 180 },
      density: { max: 991.0 },
      ccai: { max: 870 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 86, scale: 'F' },
      alsi: { max: 60 },
      water: { max: 0.50 },
      tsp: { max: 0.10 },
      carbon: { max: 15.0 },
      ash: { max: 0.100 },
      vanadium: { max: 350 },
      sodium: { max: 100 },
    },
  },
  ISO24_RMA20_05: {
    label: 'ISO24 RMA 20-0,5',
    profile: 'ISO24_RMA20_05',
    grade: 'VLSFO',
    limits: {
      sulfur: { max: 0.50 },
      visc50: { min: 2, max: 20 },
      density: { max: 955.0 },
      ccai: { max: 860 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 42.8, scale: 'F' },
      alsi: { max: 40 },
      water: { max: 0.30 },
      tsp: { max: 0.10 },
      carbon: { max: 10.0 },
      ash: { max: 0.070 },
      vanadium: { max: 150 },
      sodium: { max: 50 },
    },
  },
  ISO24_RF380: {
    label: 'ISO24 RF 380 (Bio)',
    profile: 'ISO24_RF380',
    grade: 'VLSFO',
    limits: {
      sulfur: { max: 0.50 },
      visc50: { min: 120, max: 380 },
      density: { max: 991.0 },
      ccai: { max: 870 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 86, scale: 'F' },
      alsi: { max: 60 },
      water: { max: 0.50 },
      tsp: { max: 0.10 },
      carbon: { max: 18.0 },
      ash: { max: 0.100 },
      vanadium: { max: 350 },
      sodium: { max: 100 },
    },
  },
  ISO24_RMG380H: {
    label: 'ISO24 RMG 380H',
    profile: 'ISO24_RMG380H',
    grade: 'HSFO',
    limits: {
      sulfur: { max: 3.50 },
      visc50: { min: 120, max: 380 },
      density: { max: 991.0 },
      ccai: { max: 870 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 86, scale: 'F' },
      alsi: { max: 60 },
      water: { max: 0.50 },
      sediment: { max: 0.10 },
      carbon: { max: 18.0 },
      ash: { max: 0.100 },
      vanadium: { max: 350 },
      sodium: { max: 100 },
    },
  },
  ISO24_DMA: {
    label: 'ISO24 DMA (MGO)',
    profile: 'ISO24_DMA',
    grade: 'LSFO',
    limits: {
      sulfur: { max: 0.10 },
      visc40: { min: 2.0, max: 6.0 },
      density: { max: 890.0 },
      cetane_index: { min: 40.0 },
      flash: { min: 140, scale: 'F' },
      pour: { max: 21.2, scale: 'F' },
      carbon: { max: 0.30 },
      ash: { max: 0.010 },
      lubricity: { max: 520 },
    },
  },
};

const COUNTERPARTY_OVERLAYS_FALLBACK = [
  {
    code: 'SUNOCO_API_CAP',
    label: 'Sunoco API ≤ 13°',
    deal_ref: '191126CESU1',
    limits_patch: { api: { max: 13.0 } },
    econ_sliders: { api_basis: 12.0 },
    note: 'Sunoco RMG 380 overlay: adds 13.0° API max cap (12.0° API is pricing basis, not a quality floor).',
  },
  {
    code: 'MAERSK_RMK500_SLIDER',
    label: 'Maersk RMK 500 (10.5°)',
    deal_ref: '301126CEMA1',
    base_preset: 'RMK_500',
    econ_sliders: { api_basis: 10.5 },
    note: 'Maersk RMK 500 (500 cSt, 8.5° API / 1010 kg/m³) with 10.5° API fixed pricing basis (not a hard floor).',
  },
  {
    code: 'VALERO_PAJARITOS_ULO',
    label: 'Valero Pajaritos ULO',
    deal_ref: 'BGC 2511088 / 2511092',
    limits_patch: { phosphorus: { max: 5 }, zinc: { max: 2 }, calcium: { max: 20 }, organic_chlorides: { max: 5 } },
    forbid_h2s_scavenger: true,
    note: 'Valero Pajaritos ULO overlay: P ≤ 5, Zn ≤ 2, Ca ≤ 20 (D5708A), Org Cl ≤ 5 (D7536), no H₂S scavenger (confirm units on original).',
  },
  {
    code: 'P66_PAJARITOS',
    label: 'P66 Pajaritos (125°F / No Scav)',
    deal_ref: 'ZS261033100893',
    forbid_h2s_scavenger: true,
    delivery_temp_f: 125,
    soft_specs: ['flash'],
    econ_sliders: { flash_basis_f: 140 },
    note: 'P66 Pajaritos overlay: untreated for H₂S, max delivery temp 125°F, flash < 140°F priced as discount (not hard min).',
  },
  {
    code: 'MONJASA_HFO6_30',
    label: 'Monjasa HFO #6 (3.0%S)',
    deal_ref: 'ZS260932785228',
    limits_patch: { sulfur: { max: 3.00 } },
    note: 'Monjasa HFO #6 table: 3.0% S max (confirm vs 3.5% headline before reuse).',
  },
];

function cloneObj(o) {
  return JSON.parse(JSON.stringify(o || {}));
}

const SOURCE_FIELDS = {
  source_lot: 'Source lot', feedstock_origin: 'Feedstock origin', feedstock_family: 'Stated feedstock family',
  source_ref: 'Source reference', source_evidence: 'Source evidence', source_forecast_id: 'Source forecast ID',
  solvency_role: 'Solvency role',
};
const sourceFields = (row) => Object.fromEntries(Object.keys(SOURCE_FIELDS).filter((k) =>
  row && Object.hasOwn(row, k)).map((k) => [k, row[k]]));
function coaSourceFields(coa) {
  const fields = sourceFields(coa);
  if (coa?.predicted || String(coa?.lab || '').toUpperCase() === 'CHARYBDIS PREDICTED' ||
      /^(Predicted blend quality from Charybdis|Predicted post-blend specs for )/.test(coa?.notes || '')) fields.source_evidence = 'predicted';
  return fields;
}

// Keep raw recipe identity when the backend returns its enriched calculation rows.
// In particular, its inferred feedstock_family is not a stated family. Existing
// streams stay in request order; candidates come last. Labels need not be unique.
export function restoreRecipeSources(calculated, original) {
  const identity = (c, i) => JSON.stringify([c.source_kind || 'TANK', c.tank_id || null,
    c.delivery_unit_id || null, c.source_blend_id || null, c.coa_id || null, c.label || `Stream ${i + 1}`]);
  return calculated.map((c, i) => {
    const raw = original[c.index ?? i];
    const same = raw && identity(raw, i) === identity(c, i) && (raw.id == null || c.id == null || raw.id === c.id);
    const { feedstock_family: inferred, ...values } = c;
    return { ...(same ? raw : {}), ...values, modeled_feedstock_family: c.modeled_feedstock_family ?? inferred,
      ...(same ? sourceFields(raw) : {}), specs: c.specs ?? (same ? raw.specs : null) ?? [] };
  });
}

export function componentPayload(c) {
  if (!syntheticSource(c)) return { ...c };
  // Keep the type of derived source (a historical average is not a forecast).
  // Historical synthetic readings without a tagged baseline carry no mass.
  return { ...c, ...(c.source_evidence === 'historical_average' && c.predicted ? { predicted: false } : {}), specs: (c.specs || []).map((s) => {
    if (!isSedimentAssay(s.key)) return s;
    if (s._override || ['assumption', 'assumed'].includes(s.evidence)) return { ...s, _override: true, evidence: 'assumed', coverage_mass_pct: 0 };
    return s.evidence !== 'baseline' ? { ...s, evidence: 'baseline', coverage_mass_pct: 0 } : s;
  }) };
}
const draftPayload = () => ({ ...draft, components: draft.components.map(componentPayload) });

// Entry is a recipe preference, not the unit of a source fact. Merely switching
// views must never round-trip the displayed (rounded) number into the recipe.
const entryOptions = [['BBL', 'bbl'], ['KB', 'kb'], ['MT', 'mt'], ['PCT', '%']];
function preferredEntryUnit(recipe) {
  if (entryOptions.some(([u]) => u === recipe.quantity_entry_unit)) return recipe.quantity_entry_unit;
  const units = new Set((recipe.raw_components || recipe.components || []).map(c => c.input_unit || 'BBL'));
  if (units.has('PCT')) return 'PCT';
  return entryOptions.find(([u]) => units.size === 1 && units.has(u))?.[0] || 'BBL';
}
const percentBasis = () => Number(draft.target_total_bbl) > 0 ? Number(draft.target_total_bbl) : 50000;
const railLot = c => c.source_kind === 'RAIL' || c.input_unit === 'CARS' || c.bbl_per_unit > 0;
const quantityStateKey = () => JSON.stringify([draft.target_total_bbl, draft.quantity_entry_unit,
  draft.components.map((c, i) => [recipeStreamKey(c, i), c.input_unit, c.input_qty, c.volume_bbl, c.bbl_per_unit])]);
const evaluatedMassFactors = new WeakMap();
function quantityFactor(c, unit) {
  if (unit === 'PCT') return percentBasis() / 100;
  if (unit === 'KB') return 1000;
  if (unit === 'CARS') return Number(c.bbl_per_unit) || 550;
  if (unit === 'MT') {
    const cached = evaluatedMassFactors.get(c);
    if (cached && cached.specs === JSON.stringify(c.specs)) return cached.factor;
    const row = (c.specs || []).findLast(s => s.key === 'api');
    const overridden = (c.specs || []).some(s => ['density', 'sg'].includes(s.key) && s._override);
    const api = row && String(row.value ?? '').trim() && (!overridden || row._override) ? Number(row.value) : NaN;
    return jsBblPerMt(Number.isFinite(api) && api >= -5 && api <= 70 ? api : Number((141.5 / viscositySg(c) - 131.5).toFixed(2)));
  }
  return 1;
}
function physicalBbl(c) {
  return Math.max(0, c.input_qty == null ? Number(c.volume_bbl || 0) : c.input_qty * quantityFactor(c, c.input_unit));
}
function quantityText(c, unit) {
  const qty = c.input_unit === unit && c.input_qty != null ? c.input_qty : physicalBbl(c) / quantityFactor(c, unit);
  return String(Number(Number(qty).toFixed(8)));
}
function setQuantity(c, qty, unit) {
  if (c.input_unit === 'CARS' && unit !== 'CARS') c.bbl_per_unit ||= 550;
  c.input_qty = qty;
  c.input_unit = unit;
  c.volume_bbl = qty * quantityFactor(c, unit);
}
function parseEntry(text) {
  const s = String(text).trim();
  if (!/^(?:(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?|\.\d+)$/.test(s)) return null;
  const value = Number(s.replaceAll(',', ''));
  return Number.isFinite(value) ? value : null;
}

function freshDraft(todayIso = '') {
  optUi.lastResult = null;
  optUi.undoStack = [];
  return emptyStudy(todayIso);
}

function emptyStudy(todayIso) {
  return {
    id: null,
    blend_code: null,
    name: 'BOSTCO Blend Study',
    status: 'potential',
    blend_mode: 'inline_out',
    target_date: todayIso || state.meta?.today || '',
    location: 'BOSTCO',
    target_grade: 'LSFO',
    spec_profile: 'CUSTOM',
    custom_limits: cloneObj(TARGET_SPEC_PRESETS.LSFO_05.limits),
    model_config: { ...DEFAULT_ASSUMPTIONS },
    receiving_tank_id: '',
    include_heel: true,
    target_total_bbl: 45000,
    _target_unit: 'BBL',
    _target_qty: 45000,
    sell_price_per_bbl: null,
    movement_id: null,
    move_code: null,
    notes: '',
    components: [],
  };
}

let draft = freshDraft();

export function savedBlendToDraft(b) {
  return {
    id: b.id,
    blend_code: b.blend_code,
    name: b.name,
    status: b.status,
    blend_mode: b.blend_mode,
    target_date: b.target_date,
    location: b.location,
    target_grade: b.target_grade,
    spec_profile: b.spec_profile || 'CUSTOM',
    custom_limits: cloneObj(b.custom_limits || {}),
    model_config: { ...DEFAULT_ASSUMPTIONS, ...(b.model_config || {}) },
    receiving_tank_id: b.receiving_tank_id || '',
    include_heel: !!b.include_heel,
    quantity_entry_unit: preferredEntryUnit(b),
    target_total_bbl: b.target_total_bbl === undefined ? 45000 : b.target_total_bbl,
    _target_unit: 'BBL',
    _target_qty: b.target_total_bbl === undefined ? 45000 : b.target_total_bbl,
    sell_price_per_bbl: b.sell_price_per_bbl,
    movement_id: b.movement_id,
    move_code: b.move_code,
    notes: b.notes || '',
    components: (b.raw_components || b.components || []).map((c, i) => {
      const provenance = sourceFields(c);
      if (!b.raw_components && c.index != null && !Object.hasOwn(c, 'modeled_feedstock_family')) delete provenance.feedstock_family;
      const comp = {
        id: c.id,
        ...provenance,
        ...(c.predicted ? { predicted: true } : {}),
        source_kind: c.source_kind,
        tank_id: c.tank_id,
        delivery_unit_id: c.delivery_unit_id,
        source_blend_id: c.source_blend_id ?? null,
        coa_id: c.coa_id,
        label: c.label,
        volume_bbl: c.volume_bbl,
        input_qty: c.input_qty ?? (c.input_unit && c.input_unit !== 'BBL' ? null : c.volume_bbl),
        input_unit: c.input_unit || 'BBL',
        bbl_per_unit: c.bbl_per_unit ?? null,
        min_bbl: c.min_bbl,
        max_bbl: c.max_bbl,
        is_fixed: !!c.is_fixed,
        cost_per_bbl: c.cost_per_bbl,
        specs: cloneObj(c.specs || []),
        ...(c.source_kind === 'HEEL' ? { _heelBasis: 'custom' } : {}),
      };
      const factor = b.components?.[i]?.bbl_per_mt;
      if (factor > 0) evaluatedMassFactors.set(comp, { specs: JSON.stringify(comp.specs), factor });
      ensureBaseSpecs(comp);
      return comp;
    }),
  };
}

function newDraftWithSavedBlend(b) {
  const next = freshDraft(b?.target_date || state.meta?.today || '');
  const comp = savedBlendToStreamComponent(b);
  ensureBaseSpecs(comp);
  next.name = `New Blend (from ${b.blend_code || b.name})`.slice(0, 100);
  if (b.target_grade) next.target_grade = b.target_grade;
  const baseVol = Math.max(25000, Math.round(comp.volume_bbl || 25000));
  next.target_total_bbl = Math.max(45000, baseVol);
  next._target_qty = next.target_total_bbl;
  next._target_unit = 'BBL';
  next.components = [comp];
  return next;
}

function specsFingerprintDiffers(specsA, specsB) {
  const fp = (arr) => {
    const m = {};
    for (const s of (arr || [])) {
      if (!s || typeof s !== 'object') continue;
      const k = String(s.key || s.name || '').trim().toLowerCase();
      if (!k) continue;
      const n = Number(s.value);
      const v = s.value != null && s.value !== '' && Number.isFinite(n) ? n.toFixed(4) : String(s.value ?? '').trim();
      if (isSedimentAssay(k)) {
        (m[k] ??= []).push(JSON.stringify([v, s.unit, s.qualifier, s.status, s.evidence, s.coverage_mass_pct,
          s.method, s.procedure, s.sample_id, s.coa_revision, s.source_document_id, s.replicate_id]));
      } else {
        m[k] = `${v}|${String(s.qualifier || '').trim()}`;
      }
    }
    for (const k of Object.keys(m).filter(isSedimentAssay)) m[k] = JSON.stringify(m[k].sort());
    return m;
  };
  const a = fp(specsA);
  const b = fp(specsB);
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
  for (const k of keys) {
    if (a[k] !== b[k]) return true;
  }
  return false;
}

// ---------------------------------------------------------------- Initialization & Cross-Window Sync

export function initCharybdis() {
  const popout = isCharybdisPopout();
  const filePicker = h('input', {
    type: 'file',
    class: 'hidden',
    accept: '.pdf,.msg,.eml,.xlsx,.xls,.csv,.txt',
    onchange: (e) => {
      const f = e.target.files?.[0];
      e.target.value = '';
      if (f) handleSpotCoaFile(f);
    },
  });

  if (popout) {
    els = {
      filePicker,
      modeBar: h('div', { class: 'chy-mode-bar' }),
      wbWrap: h('div', { class: 'coa-view-stack' }),
      configPanel: h('div', { class: 'panel chy-config-panel' }),
      flowPanel: h('div', { class: 'panel chy-flow-panel' }),
      wbGrid: h('div', { class: 'chy-workbench-grid' }),
      leftCol: h('div', { class: 'chy-col' }),
      rightCol: h('div', { class: 'chy-col' }),
      streamsPanel: h('div', { class: 'panel chy-mixer' }),
      compatSlot: h('div', { class: 'chy-slot' }),
      qualitySlot: h('div', { class: 'chy-slot' }),
      assumptionsPanel: h('div', { class: 'panel chy-assump-panel' }),
      sensitivityRow: h('div', { class: 'chy-sensitivity-row' }),
      stagedWrap: h('div', { class: 'coa-view-stack hidden' }),
      libWrap: h('div', { class: 'coa-view-stack hidden' }),
    };
    els.leftCol.append(els.streamsPanel, els.assumptionsPanel);
    els.rightCol.append(els.qualitySlot, els.compatSlot);
    els.wbGrid.append(els.leftCol, els.rightCol);
    els.wbWrap.append(els.configPanel, els.flowPanel, els.wbGrid, els.sensitivityRow);
    root().append(filePicker, els.modeBar, els.wbWrap, els.stagedWrap, els.libWrap);
    stagedCtrl = createStagedPlanController({
      getCtx: () => ctx,
      getBlends: () => blendsList,
      onRefreshContext: (d) => loadStudioContext(d, null),
      onPickFile: () => filePicker.click(),
      onMaterialized: async (res) => {
        await refreshBoard();
        await loadBlendsLibrary();
        if (res?.parcel_blends?.length || res?.parcel_blend) {
          subMode = 'library';
          renderStudioAll();
        }
      },
    });

    try {
      const rawDraft = localStorage.getItem('charybdis_handoff');
      if (rawDraft) {
        localStorage.removeItem('charybdis_handoff');
        const parsed = JSON.parse(rawDraft);
        if (parsed && typeof parsed === 'object') draft = { ...freshDraft(), ...parsed };
      }
      const rawDetail = localStorage.getItem('charybdis_handoff_detail');
      if (rawDetail) {
        localStorage.removeItem('charybdis_handoff_detail');
        pendingHandoffDetail = JSON.parse(rawDetail);
      }
    } catch { /* ignore storage errors */ }
  } else {
    els = {
      filePicker,
      hubWrap: h('div', { class: 'chy-scylla-wrap', onpointerover: highlightSource,
        onpointerout: highlightSource, onfocusin: highlightSource, onfocusout: highlightSource }),
    };
    root().append(filePicker, els.hubWrap);
  }

  wireDrop(root(), (files) => {
    if (files?.length) handleSpotCoaFile(files[0]);
  });

  on('board', () => {
    if (state.view === 'charybdis') refreshContextQuietly();
  });
  on('blend-change', () => {
    if (state.view === 'charybdis') loadBlendsLibrary().catch(() => {});
  });

  for (const ev of ['hello', 'here', 'bye']) {
    onBus(ev, () => {
      if (!popout && state.view === 'charybdis' && ctx) renderScyllaHub();
    });
  }
  onBus('mutated', ({ path }) => {
    if (state.view === 'charybdis' && (path?.startsWith('/blends') || path?.startsWith('/charybdis'))) {
      refreshContextQuietly();
    }
  });

  onBus('load-draft', async (incoming) => {
    if (incoming && isCharybdisPopout()) {
      draft = { ...freshDraft(ctx?.today || state.meta?.today), ...incoming };
      try {
        await fetchContext(draft.target_date, draft.movement_id);
      } catch { /* fallback to last ctx */ }
      syncHeelComponent({ keepSpecsIfSaved: !!draft.id });
      fixStreamPairIndices();
      subMode = 'workbench';
      window.focus();
      renderStudioAll();
      runEvaluate();
      toast(`Loaded "${draft.name}" (${fmtDate(draft.target_date, true)}) in Charybdis Studio`);
    }
  });

  onBus('focus-request', (detail) => {
    if (isCharybdisPopout()) {
      window.focus();
      applyFocusDetail(detail, false);
    }
  });
}

function normalizeTankCoaToLastLab(tk) {
  const c = tk?.coa;
  if (!c) return;
  if (c.is_projected && Array.isArray(c.lab_specs) && c.lab_specs.length) {
    const labSpecs = cloneObj(c.lab_specs);
    const byK = Object.fromEntries(labSpecs.filter((s) => s?.key).map((s) => [s.key, s]));
    const numOf = (k) => {
      const raw = byK[k]?.value;
      if (raw == null || String(raw).trim() === '') return null;
      const n = parseNumber(String(raw).replace(/^[<≤>≥]\s*/, ''));
      return Number.isFinite(n) ? n : null;
    };
    const apiV = numOf('api');
    const sgRaw = numOf('sg');
    const densRaw = numOf('density');
    const sgV = sgRaw ?? (apiV != null ? 141.5 / (131.5 + apiV) : (densRaw != null ? (densRaw - 0.378) / 999.016 : null));
    const effApi = apiV ?? (sgV != null ? 141.5 / sgV - 131.5 : null);
    const effDens = densRaw != null ? (densRaw < 2 ? densRaw * 1000 : densRaw) : (sgV != null ? jsDens15FromSg(sgV) : null);
    let alsiV = numOf('alsi');
    if (alsiV == null) {
      const al = numOf('aluminium');
      const si = numOf('silicon');
      if (al != null || si != null) alsiV = Math.round(((al || 0) + (si || 0)) * 10) / 10;
    }
    c.specs = labSpecs;
    c.is_projected = false;
    c.coa_basis = 'lab_coa';
    c.lab = String(c.lab || 'Lab COA').split(' + ')[0].trim();
    c.api = effApi != null ? Math.round(effApi * 100) / 100 : null;
    c.sg = sgV != null ? Math.round(sgV * 10000) / 10000 : null;
    c.dens15 = effDens != null ? Math.round(effDens * 10) / 10 : null;
    c.viscosity_source = viscositySource(c, draft.model_config);
    c.visc50 = c.viscosity_source.value_cst;
    c.sulfur = numOf('sulfur');
    c.flash_f = normalizeTempReadingF(byK.flash);
    c.pour_f = normalizeTempReadingF(byK.pour);
    c.alsi = alsiV;
  }
}

let contextSeq = 0;
async function fetchContext(dateIso, excludeMoveId = null) {
  const request = ++contextSeq;
  const next = await loadStudioContext(dateIso, excludeMoveId);
  if (request === contextSeq) ctx = next;
  return ctx;
}

// Staged campaigns can use a different projection date from the workbench draft.
async function loadStudioContext(dateIso, excludeMoveId) {
  const q = new URLSearchParams();
  if (dateIso) q.set('on', dateIso);
  if (excludeMoveId != null && excludeMoveId !== '') q.set('exclude_movement_id', String(excludeMoveId));
  const qs = q.toString();
  const snapshot = await get(`/charybdis/context${qs ? `?${qs}` : ''}`);
  for (const prof of (snapshot?.profiles || [])) {
    if (prof.envelope?.api_min === 11.3) prof.envelope.api_min = 11.2;
  }
  for (const tk of (snapshot?.tanks || [])) {
    normalizeTankCoaToLastLab(tk);
    if (tk.critical_heel == null) {
      const g = Number(tk.gross_safe_fill || 0);
      const defCrit = g < 50000 ? 1000 : (g < 150000 ? 2000 : 3000);
      tk.critical_heel = tk.min_circ != null ? Math.min(defCrit, Number(tk.min_circ)) : defCrit;
      const bal = Math.max(0, Number(tk.projected_bbl || 0));
      tk.above_min_circ_bbl = Math.round(Math.max(0, bal - Number(tk.min_circ || 0)) * 10) / 10;
      tk.pumpable_bbl = Math.round(Math.max(0, bal - tk.critical_heel) * 10) / 10;
      tk.strip_zone_bbl = Math.round(Math.max(0, tk.pumpable_bbl - tk.above_min_circ_bbl) * 10) / 10;
      tk.unpumpable_heel_bbl = Math.round(Math.min(bal, tk.critical_heel) * 10) / 10;
    }
  }
  return snapshot;
}

export async function showCharybdis() {
  const popout = isCharybdisPopout();
  const dateRef = popout
    ? (draft.target_date || state.meta?.today || '')
    : (hubState.snapshotDate || state.meta?.today || '');
  const exclRef = popout ? draft.movement_id : null;
  try {
    const [, libRes] = await Promise.all([
      fetchContext(dateRef, exclRef),
      get('/blends'),
    ]);
    blendsList = libRes.blends || [];
    if (!hubState.snapshotDate) hubState.snapshotDate = ctx.target_date;
    if (!draft.target_date) draft.target_date = ctx.target_date;

    if (!popout) {
      renderScyllaHub();
      return;
    }

    if (pendingHandoffDetail) {
      const det = pendingHandoffDetail;
      pendingHandoffDetail = null;
      await applyFocusDetail(det, true);
      return;
    }

    if (!draft.components.length && !draft.id && ctx.tanks?.length >= 2) {
      seedStarterStreams();
    } else {
      syncTankComponentsForDate({ keepSpecsIfSaved: !!draft.id });
      fixStreamPairIndices();
    }
    renderStudioAll();
    await runEvaluate();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

const editingQuantity = () => document.activeElement?.matches?.('.chy-qty-inp, .chy-car-count');
let quietRefreshPending = false;
function resumeQuietRefresh() {
  if (quietRefreshPending) setTimeout(() => {
    if (quietRefreshPending && !editingQuantity()) {
      quietRefreshPending = false;
      refreshContextQuietly();
    }
  }, 0);
}
async function refreshContextQuietly() {
  const popout = isCharybdisPopout();
  const dateRef = popout ? (draft.target_date || '') : (hubState.snapshotDate || '');
  const exclRef = popout ? draft.movement_id : null;
  try {
    const [, libRes] = await Promise.all([
      fetchContext(dateRef, exclRef),
      get('/blends'),
    ]);
    blendsList = libRes.blends || [];
    if (!popout) {
      renderScyllaHub();
    } else if (editingQuantity()) {
      quietRefreshPending = true;
    } else {
      syncTankComponentsForDate({ keepSpecsIfSaved: !!draft.id });
      renderStudioTopBar();
      if (subMode === 'library') renderStudioLibrary();
      else {
        renderStudioSetup();
        renderStudioStreams();
        renderFlowPanel();
        runEvaluate();
      }
    }
  } catch { /* quiet */ }
}

async function loadBlendsLibrary() {
  const libRes = await get('/blends');
  blendsList = libRes.blends || [];
  if (!isCharybdisPopout()) {
    renderScyllaHub();
  } else {
    renderStudioTopBar();
    if (subMode === 'library') renderStudioLibrary();
  }
}

export function openOrRouteCharybdis(detail, switchTabFn) {
  if (isCharybdisPopout()) {
    applyFocusDetail(detail, false);
    return;
  }
  if (!popoutCharybdis({ handoffDetail: detail })) switchTabFn?.('charybdis');
}

function popoutCharybdis({ handoffDraft = null, handoffDetail = null } = {}) {
  if (hasOpenPeer('charybdis')) {
    if (handoffDraft) {
      postBus('load-draft', handoffDraft, CLIENT);
      toast(`Sent "${handoffDraft.name}" to open Charybdis Studio ↗`);
    } else if (handoffDetail) {
      postBus('focus-request', handoffDetail, CLIENT);
      toast('Routed to open Charybdis Blending Studio ↗');
    } else {
      postBus('focus-request', { kind: 'focus' }, CLIENT);
      toast('Charybdis Blending Studio is active — focused window');
    }
    return true;
  }
  try {
    if (handoffDraft) {
      localStorage.removeItem('charybdis_handoff_detail');
      localStorage.setItem('charybdis_handoff', JSON.stringify(handoffDraft));
    } else if (handoffDetail) {
      localStorage.removeItem('charybdis_handoff');
      localStorage.setItem('charybdis_handoff_detail', JSON.stringify(handoffDetail));
    }
  } catch { /* ignore */ }
  const win = window.open('/?popout=charybdis#charybdis', 'scylla-charybdis', 'popup,width=1540,height=950');
  if (!win) {
    toast('Pop-up blocked by browser — allow pop-ups for localhost to launch Charybdis Studio', { kind: 'warn' });
    return false;
  }
  return true;
}

async function applyFocusDetail(detail = {}, isInitialLaunch = false) {
  if (!ctx) {
    await fetchContext(draft.target_date || state.meta?.today || '', draft.movement_id);
  }
  if (detail.kind === 'library') {
    subMode = 'library';
    renderStudioAll();
    return;
  }
  subMode = 'workbench';
  if (detail.kind === 'tank' && detail.tankId) {
    if ((isInitialLaunch || !draft.components.length) && detail.onDate && detail.onDate !== draft.target_date) {
      draft.target_date = detail.onDate;
      draft.movement_id = null;
      draft.move_code = null;
      await fetchContext(draft.target_date, null);
    } else if (ctx?.target_date !== draft.target_date || ctx?.excluded_movement_id !== (draft.movement_id || null)) {
      await fetchContext(draft.target_date, draft.movement_id);
    }
    const tk = ctx?.tanks?.find((t) => t.id === detail.tankId);
    if (tk) {
      if (isInitialLaunch || !draft.components.length) {
        draft = { ...freshDraft(draft.target_date), target_date: draft.target_date };
        seedStarterStreams(tk);
        toast(`Opened Shore Tank ${tk.id} as of ${fmtDate(draft.target_date, true)}`);
      } else if (draft.components.some((c) => c.source_kind === 'TANK' && c.tank_id === tk.id)) {
        toast(`Tank ${tk.id} is already in your active blend`);
      } else {
        addTankStream(tk);
        toast(`Added Shore Tank ${tk.id} (${fmtDate(draft.target_date, true)}) to blend`);
        return;
      }
    }
  } else if (detail.kind === 'movement' && detail.movementId) {
    try {
      const mDraft = await get(`/charybdis/from-movement/${detail.movementId}`);
      draft = { ...freshDraft(ctx?.today || state.meta?.today), ...mDraft };
      await fetchContext(draft.target_date, draft.movement_id);
      syncTankComponentsForDate();
      fixStreamPairIndices();
      toast(`Loaded ${mDraft.move_code} (${fmtDate(draft.target_date, true)}) into Charybdis Studio`);
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  }
  renderStudioAll();
  await runEvaluate();
}

function openAllocation(movementId) {
  if (!movementId) return;
  document.dispatchEvent(new CustomEvent('open-movement', { detail: { movementId, target: { key: 'tank' } } }));
}

function routeToMainAdjust(payload) {
  document.dispatchEvent(new CustomEvent('open-adjust', { detail: payload }));
}

// ================================================================
// SURFACE 1: Scylla AT-A-GLANCE INFO & SPEC TRACKER HUB (!isCharybdisPopout)
// ================================================================

// Pair the current inventory or recipe row with its position on the quality plot.
function highlightSource(event) {
  const from = event.target.closest?.('[data-source]');
  const to = event.relatedTarget?.closest?.('[data-source]');
  if (from === to) return;
  const source = (event.type.endsWith('out') ? to : from)?.dataset.source;
  for (const node of event.currentTarget.querySelectorAll('[data-source]')) {
    node.classList.toggle('chy-highlight', node.dataset.source === source);
  }
}

function pairDraft(tanks, volumes, floor, profile, onDate) {
  const total = Math.round(volumes[0] + volumes[1]);
  const sulfur = profile.envelope?.sulfur_max;
  return {
    ...emptyStudy(onDate),
    name: `${tanks.map(t => t.id).join(' + ')} · ${profile.short_name}`,
    spec_profile: profile.code,
    // Send the real standard. Overriding every bound with its display value
    // would remove guard bands and replace combined density/API rules.
    custom_limits: {},
    target_grade: sulfur != null && sulfur > 0.55 ? 'HSFO' : 'LSFO',
    model_config: { ...DEFAULT_ASSUMPTIONS, drain_floor_mode: floor },
    target_total_bbl: total, _target_qty: total,
    components: tanks.map((t, i) => ({ ...makeTankComponent(t, volumes[i]), max_bbl: available(t, floor) })),
  };
}

function renderScyllaHub() {
  if (!els?.hubWrap) return;
  const tanks = ctx?.tanks || [];
  const profiles = (ctx?.profiles || []).filter(p => p.code !== 'CUSTOM');
  const lensObj = profiles.find((p) => p.code === hubState.lensProfile) || profiles[0] || null;
  const env = lensObj?.envelope || {};
  const peerOpen = hasOpenPeer('charybdis');

  const lensSel = h('select', {
    'aria-label': 'Target profile',
    onchange: (e) => { hubState.lensProfile = e.target.value; renderScyllaHub(); },
  }, options(profiles.map((p) => [p.code, p.short_name || p.name]), lensObj?.code));

  const todayIso = ctx?.today || state.meta?.today || '';
  const setDate = async date => {
    hubState.snapshotDate = date || todayIso;
    els.hubWrap.inert = true;
    try {
      await fetchContext(hubState.snapshotDate, null);
    } catch (err) {
      hubState.snapshotDate = ctx.target_date;
      toast(err.message, { kind: 'error' });
    } finally {
      els.hubWrap.inert = false;
      renderScyllaHub();
    }
  };
  const dateInp = h('input', {
    type: 'date',
    value: hubState.snapshotDate || ctx?.target_date || '',
    onchange: e => setDate(e.target.value),
  });
  const hubTodayBtn = todayIso && hubState.snapshotDate && hubState.snapshotDate !== todayIso
    ? h('button', {
        class: 'btn xs',
        title: `Reset shore tank balances & specs snapshot to Today (${fmtDate(todayIso, true)})`,
        onclick: () => setDate(todayIso),
      }, 'Today')
    : null;

  const header = h('div', { class: 'chy-scylla-header' },
    h('h2', {}, 'Blend planner'),
    h('label', {}, 'As of ', dateInp), hubTodayBtn,
    h('label', {}, 'Target ', lensSel),
    h('span', { class: 'chy-header-limits', title: summarizeEnvelopeLimits(env) },
      summarizeEnvelopeLimits(env).split(' · ').slice(0, 3).join('   /   ')),
    h('div', { class: 'spacer' }),
    h('button', { class: 'btn', onclick: () => popoutCharybdis() },
      peerOpen ? 'Return to Studio ↗' : 'Open Blending Studio ↗'));

  const activeBlends = blendsList.filter(b => b.status !== 'archived');

  const totPump = tanks.reduce((s, t) => s + Math.max(0, t.pumpable_bbl || 0), 0);
  const totAboveCirc = tanks.reduce((s, t) => s + Math.max(0, t.above_min_circ_bbl ?? Math.max(0, (t.projected_bbl || 0) - (t.min_circ || 0))), 0);
  const totStripZone = Math.max(0, totPump - totAboveCirc);
  const totCritHeel = tanks.reduce((s, t) => s + Math.max(0, t.unpumpable_heel_bbl ?? Math.min(Math.max(0, t.projected_bbl || 0), t.critical_heel || 0)), 0);
  const totUllage = tanks.reduce((s, t) => s + Math.max(0, t.ullage_bbl || 0), 0);
  const coaTanks = tanks.filter((t) => !!t.coa);
  const staleTanks = coaTanks.filter((t) => (t.coa?.freshness?.total_bbl ?? 0) > 0).length;

  const screen = activeBlends.map(b => blendVerdict(b, lensObj));
  const counts = [
    ['within limits', 'ok'], ['near limit', 'warn'], ['slider', 'slider'],
    ['off spec', 'fail'], ['unverified', 'unverified'], ['pending', 'pending'],
  ].map(([label, key]) => {
    const n = screen.filter(status => status === key).length;
    return n ? h('span', { class: `chy-verdict ${key}` }, `${n} ${label}`) : null;
  });

  const bcBlends = blendsList.filter((b) => b.backcast?.deltas?.length);
  const meanAbsDelta = (key, dp) => {
    const vals = bcBlends
      .map((b) => b.backcast.deltas.find((d) => d.key === key)?.delta)
      .filter((v) => v != null && Number.isFinite(Number(v)))
      .map((v) => Math.abs(Number(v)));
    return vals.length ? (vals.reduce((a, b) => a + b, 0) / vals.length).toFixed(dp) : null;
  };
  const avgS = meanAbsDelta('sulfur', 3);
  const avgV = meanAbsDelta('visc50', 1);
  const avgApi = meanAbsDelta('api', 2);

  const openTank = tk => popoutCharybdis({
    handoffDetail: { kind: 'tank', tankId: tk.id, onDate: hubState.snapshotDate },
  });
  const rows = tanks.map(t => renderTankRow(t, openTank, index => {
    explorer.select(t.id, index);
    showMap(false);
    drawPair();
  }));
  const pairSlot = h('div', { class: 'pair-slot' });
  const floorLabel = h('small', {}, 'To heel');
  const poolTotal = h('span', { class: 'chy-pool-total' }, `${fmtNum(totPump)} bbl drainable`);
  function drawPair() {
    const preview = explorer.mount({
      tanks, profile: lensObj,
      makeDraft: (pair, volumes, floor) => pairDraft(pair, volumes, floor, lensObj, ctx.target_date),
      open: async handoffDraft => {
        if (hasOpenPeer('charybdis') && !await confirmDialog(
          'Replace the study in the open Studio? Unsaved changes there will be lost.', { okLabel: 'Replace study' })) return;
        popoutCharybdis({ handoffDraft });
      },
      onDraw: draws => {
        const { ids, floor } = explorer.state;
        const caps = tanks.map(t => available(t, floor));
        floorLabel.textContent = floor === 'min_circ' ? 'Above circ' : 'To heel';
        poolTotal.textContent = `${fmtNum(caps.reduce((sum, cap) => sum + cap, 0))} bbl available`;
        tanks.forEach((t, i) => rows[i].update(ids.indexOf(t.id), draws.find(d => d.id === t.id), caps[i]));
      },
    });
    setChildren(pairSlot, preview);
  }
  const inventory = h('section', { class: 'panel chy-pool' },
    h('h3', {}, 'Shore inventory',
      h('span', { class: 'small muted' }, 'Choose A and B to test a split'),
      poolTotal),
    h('div', { class: 'chy-scroll' },
      h('table', { class: 'chy-inventory', 'aria-label': 'Shore tank availability and latest COA' },
        h('thead', {}, h('tr', {}, [
          ['Tank', 'Grade'], ['Fill', 'Book bbl'], ['Available', floorLabel], ['Ullage', 'bbl'],
          ['Sulfur', 'wt%'], ['V50', 'cSt'], ['API', '°API'], ['Flash', '°F'],
          ['Al + Si', 'ppm'], ['COA', 'Sample'], ['Source', 'A / B'],
        ].map(([key, unit]) => h('th', { scope: 'col' }, key, typeof unit === 'string' ? h('small', {}, unit) : unit)))),
        h('tbody', {}, rows.map(item => item.row)))),
    h('div', { class: 'chy-pool-notes' },
      h('span', {}, `Above min circ ${fmtNum(totAboveCirc)} bbl`),
      h('span', {}, `Strip zone ${fmtNum(totStripZone)} bbl`),
      h('span', {}, `Heel ${fmtNum(totCritHeel)} bbl`),
      h('span', {}, `Ullage ${fmtNum(totUllage)} bbl`),
      h('span', {}, `${coaTanks.length}/${tanks.length} COAs`),
      staleTanks ? h('strong', { class: 'chy-caution' }, `${staleTanks} with receipts since sampling`) : null));

  const chartPlot = renderQualityMapSvg({ tanks, blends: blendsList, profile: lensObj,
    onSelectTank: openTank,
    onSelectBlend: b => popoutCharybdis({ handoffDraft: savedBlendToDraft(b) }),
  });
  const plotWrap = h('div', { class: 'chy-qmap-wrap' },
      chartPlot,
      chartPlot.classList.contains('chy-qmap-svg') && h('div', { class: 'chy-qmap-legend' },
        h('span', {}, '● Tank size = drainable bbl'), h('span', {}, '◆ Saved blend'),
        h('span', {}, 'Shaded area = target range')),
      h('div', { class: 'chy-screen-limits' }, summarizeEnvelopeLimits(env)),
      screen.length ? h('div', { class: 'chy-screen-counts' }, 'Against this profile:', counts) : null);
  const tabs = ['Test a split', 'Quality map'].map((text, i) => h('button', {
    onclick: () => showMap(!!i),
  }, text));
  function showMap(map) {
    hubState.map = map;
    tabs.forEach((tab, i) => tab.setAttribute('aria-pressed', String(map === !!i)));
    pairSlot.classList.toggle('hidden', map);
    plotWrap.classList.toggle('hidden', !map);
  }
  const chart = h('section', { class: 'panel chy-screen' },
    h('div', { class: 'chy-test-tabs' }, tabs, h('span', {}, lensObj?.short_name)), pairSlot, plotWrap);
  showMap(hubState.map);
  drawPair();

  const labSummary = bcBlends.length ? h('div', { class: 'chy-lab-summary' },
    h('strong', {}, `Mean absolute error · ${bcBlends.length} lab backcasts`),
    `Sulfur ${avgS ?? '—'} wt% · Viscosity ${avgV ?? '—'} cSt · API ${avgApi ?? '—'}°`) : null;
  setChildren(els.hubWrap, header, h('div', { class: 'chy-scylla-visual-grid' }, inventory, chart),
    renderBlendCardsBoard({ profile: lensObj }), labSummary);
}

// ================================================================
// SHARED VISUAL BLEND CARDS BOARD (Used in Scylla Hub & Studio Library)
// ================================================================

function renderBlendCardsBoard({ inStudio = false, profile = null } = {}) {
  const available = blendsList.filter(b => inStudio || b.status !== 'archived');
  const filterTabs = [['', 'All'], ['potential', 'Potential'], ['scheduled', 'Scheduled'],
    ['template', 'Templates'], ['executed', 'Executed']];
  if (inStudio) filterTabs.push(['archived', 'Archived']);
  const rerenderBoard = () => inStudio ? renderStudioLibrary() : renderScyllaHub();
  const availableIds = new Set(available.map(b => b.id));
  for (const id of libFilter.selected) if (!availableIds.has(id)) libFilter.selected.delete(id);
  const selCount = libFilter.selected.size;
  const verdictLabel = { ok: 'Within limits', warn: 'Near limit', slider: 'Slider', fail: 'Off target',
    pending: 'Pending', unverified: 'Unverified' };
  const count = h('span', { class: 'small muted', 'aria-live': 'polite' });
  const results = h('div', { class: 'chy-track-list' });
  const search = h('input', { type: 'search', 'aria-label': 'Search saved blends',
    placeholder: 'Blend, tank or movement', value: libFilter.q,
    oninput: e => { libFilter.q = e.target.value; renderResults(); },
  });
  const toolbar = h('div', { class: 'chy-lib-toolbar', style: { borderBottom: '1px solid var(--line-soft)' } },
    h('strong', {}, 'Saved blends'),
    h('div', { class: 'group seg' },
      filterTabs.map(([st, lbl]) => h('button', {
        class: `toggle-pill ${libFilter.status === st ? 'on' : ''}`,
        onclick: () => { libFilter.status = st; rerenderBoard(); },
      }, `${lbl} ${st ? available.filter(b => b.status === st).length : available.length}`))),
    search,
    h('button', {
      class: `btn ${selCount >= 2 ? 'primary' : ''}`,
      disabled: selCount < 2,
      title: 'Tick 2 to 4 blend cards below to compare recipes, specs & economics side-by-side',
      onclick: () => openCompareModal([...libFilter.selected], blendsList),
    }, selCount >= 2 ? `Compare Selected (${Math.min(4, selCount)})` : 'Compare Selected (2–4)'),
    selCount ? h('button', { class: 'linkbtn small', onclick: () => {
      libFilter.selected.clear(); rerenderBoard();
    } }, 'Clear selection') : null,
    count);

  function renderResults() {
    const q = libFilter.q.trim().toLowerCase();
    const filtered = available.filter(b => {
      if (libFilter.status && b.status !== libFilter.status) return false;
      return !q || [b.blend_code, b.name, b.target_grade, b.receiving_tank_id, b.move_code,
        ...(b.components || []).flatMap(c => [c.label, c.tank_id])].join(' ').toLowerCase().includes(q);
    });

    count.textContent = `${filtered.length} result${filtered.length === 1 ? '' : 's'}`;
    setChildren(results, filtered.length ? filtered.map(renderRow)
      : h('div', { class: 'empty' }, available.length ? 'No matches. ' : 'No saved blends yet. ',
          available.length ? h('button', { class: 'linkbtn', onclick: () => {
            libFilter.status = ''; libFilter.q = ''; rerenderBoard();
          } }, 'Clear filters') : 'Use Save Potential in Blending Studio to keep a recipe here.'));
  }

  function renderRow(b) {
    const st = blendVerdict(b);
    const checked = libFilter.selected.has(b.id);
    const econ = b.economics;

    const details = h('div', { class: 'chy-track-details', id: `chy-recipe-${b.id}` });
    const toggle = h('button', { class: 'btn xs', 'aria-controls': details.id,
      onclick: () => {
        if (libFilter.expanded.has(b.id)) libFilter.expanded.delete(b.id);
        else libFilter.expanded.add(b.id);
        showDetails();
      },
    });
    function showDetails() {
      const open = libFilter.expanded.has(b.id);
      toggle.textContent = open ? 'Hide details' : 'Recipe & actions';
      toggle.setAttribute('aria-expanded', String(open));
      details.hidden = !open;
      if (!open || details.childElementCount) return;
      setChildren(details,
        renderRecipeStack(b.components, b.total_bbl, { isTemplate: b.status === 'template' }),
        renderKeyBulletStrip(b),
        h('div', { class: 'chy-track-actions' },
          h('button', {
            class: 'btn xs',
            title: 'Start a brand-new blend using this saved blend as an input stream',
            onclick: async () => {
              const seeded = newDraftWithSavedBlend(b);
              if (inStudio) {
                draft = seeded;
                await fetchContext(draft.target_date, draft.movement_id).catch(() => {});
                fixStreamPairIndices();
                subMode = 'workbench';
                renderStudioAll();
                runEvaluate();
                toast(`Started new blend using ${b.blend_code || b.name} as an input stream`);
              } else {
                popoutCharybdis({ handoffDraft: seeded });
              }
            },
          }, '+ Use in New Blend'),
          h('button', {
            class: 'btn xs',
            onclick: () => openDuplicateScaleDialog(b, {
              primaryLabel: inStudio ? 'Create & Open in Studio' : 'Create & Open in Charybdis ↗',
              onDuplicated: async (copy) => {
                await refreshBoard();
                await loadBlendsLibrary();
                if (inStudio) {
                  draft = savedBlendToDraft(copy);
                  await fetchContext(draft.target_date, draft.movement_id).catch(() => {});
                  fixStreamPairIndices();
                  subMode = 'workbench';
                  renderStudioAll();
                  runEvaluate();
                } else {
                  popoutCharybdis({ handoffDraft: savedBlendToDraft(copy) });
                }
              },
            }),
          }, 'Clone / Scale'),
          h('button', {
            class: 'btn xs',
            onclick: () => openBackcastModal(b, {
              ctx,
              onUpdated: async () => { await refreshBoard(); await loadBlendsLibrary(); },
            }),
          }, 'Backcast'),
          h('button', {
            class: 'btn xs danger',
            onclick: async () => {
              if (await confirmDialog(`Delete saved blend ${b.blend_code} (${b.name})?`, { okLabel: 'Delete', danger: true })) {
                await del(`/blends/${b.id}`);
                libFilter.selected.delete(b.id);
                if (draft.id === b.id) { draft.id = null; draft.blend_code = null; }
                await refreshBoard();
                await loadBlendsLibrary();
              }
            },
          }, 'Delete')));

    }
    showDetails();
    const screened = profile && blendVerdict(b, profile);
    const hl = b.headline || {};
    return h('article', { class: 'chy-track-card', dataset: { source: `blend-${b.id}` } },
      h('div', { class: 'chy-track-head' },
        h('input', {
          type: 'checkbox',
          checked,
          'aria-label': `Compare ${b.name}`,
          title: 'Select to compare side-by-side (2–4 blends)',
          onchange: (e) => {
            if (e.target.checked) {
              if (libFilter.selected.size >= 4) {
                e.target.checked = false;
                toast('Select up to 4 blends at a time to compare', { kind: 'warn' });
                return;
              }
              libFilter.selected.add(b.id);
            } else {
              libFilter.selected.delete(b.id);
            }
            rerenderBoard();
          },
        }),
        h('button', {
          class: `chy-pin-btn ${b.pinned ? 'pinned' : ''}`,
          title: b.pinned ? 'Unpin blend' : 'Pin blend to top',
          onclick: async () => {
            await put(`/blends/${b.id}`, { pinned: !b.pinned });
            await loadBlendsLibrary();
          },
        }, '★'),
        h('span', { class: 'chy-code-pill' }, b.blend_code),
        h('span', { class: 'chy-track-name' }, b.name),
        h('span', { class: 'chy-track-date' }, `${b.target_grade ? b.target_grade + ' · ' : ''}${b.status}`,
          h('small', {}, fmtDate(b.target_date, true))),
        h('span', { class: 'chy-track-volume' }, b.status === 'template' ? '100% basis' : `${fmtNum(b.total_bbl)} bbl`,
          h('small', {}, [b.receiving_tank_id ? `Tank ${b.receiving_tank_id}` : '',
            econ?.avg_cost_per_bbl != null ? `$${econ.avg_cost_per_bbl.toFixed(2)}/bbl` : ''].filter(Boolean).join(' · '))),
        h('span', { class: 'chy-track-spec' },
          hl.sulfur == null ? 'S —' : `S ${hl.sulfur.toFixed(3)}%`,
          h('small', { title: viscosityMethodLabel(b.model_config?.visc_basis) },
            hl.visc50 == null ? 'V50 —' : `V50 ${fmtNum(hl.visc50, 1)} cSt`)),
        h('span', { class: 'chy-track-target' },
          'Recipe: ', h('strong', { class: `chy-verdict ${st}` }, verdictLabel[st] || st),
          h('small', {}, b.spec_profile === 'CUSTOM' ? summarizeCustomTargets(b) : (b.profile?.short_name || b.spec_profile))),
        screened ? h('span', { class: 'chy-track-profile' },
          'Screen: ', h('strong', { class: `chy-verdict ${screened}` }, verdictLabel[screened] || screened),
          h('small', {}, profile.short_name)) : null,
        b.move_code ? h('button', {
          class: 'linkbtn small',
          onclick: () => openAllocation(b.movement_id),
        }, `${b.move_code} →`) : null,
        toggle,
          h('button', {
            class: 'btn xs primary',
            onclick: async () => {
              if (inStudio) {
                draft = savedBlendToDraft(b);
                await fetchContext(draft.target_date, draft.movement_id).catch(() => {});
                fixStreamPairIndices();
                subMode = 'workbench';
                renderStudioAll();
                runEvaluate();
              } else {
                popoutCharybdis({ handoffDraft: savedBlendToDraft(b) });
              }
            },
          }, 'Open in Studio')),
      savedSedimentSummary(b).map((text) => h('div', { class: 'small muted' }, text)),

      b.has_drift
        ? h('div', { style: { display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' } },
            h('span', { class: 'chy-drift-pill', title: b.drift_items.map((d) => d.reason).join('\n') },
              `Source changed: ${b.drift_items[0].reason}`),
            h('button', {
              class: 'btn xs',
              onclick: async () => {
                await post(`/blends/${b.id}/refresh-live`);
                await loadBlendsLibrary();
                toast(`Synced ${b.blend_code} with latest source COAs & saved blends`);
              },
            }, 'Sync Live Sources'))
        : null,

      b.backcast?.deltas?.length
        ? h('div', { class: 'chy-backcast-chips' },
            h('span', { class: 'small muted', style: { marginRight: '4px' } },
              `Lab Backcast (Tank ${b.backcast.tank_id} · ${fmtDate(b.backcast.sample_date)}):`),
            b.backcast.deltas.slice(0, 5).map((d) =>
              d.delta != null
                ? h('span', { class: 'chy-bc-chip' },
                    `${d.label.split(' ')[0]} ${d.actual} (${d.delta >= 0 ? '+' : ''}${d.delta})`)
                : null))
        : null,
      details);
  }

  renderResults();
  return h('section', { class: 'panel chy-library' }, toolbar, results);
}

// ================================================================
// SURFACE 2: POP-OUT VISUAL & GUI BLENDING STUDIO (isCharybdisPopout)
// ================================================================

function tankDrainCap(tk) {
  if (!tk) return 0;
  if (draft.blend_mode === 'what_if') return Math.max(0, Math.round(tk.gross_safe_fill || 0));
  return available(tk, draft.model_config?.drain_floor_mode);
}

function seedStarterStreams(preferredTank = null) {
  const tanksWithCoa = (ctx?.tanks || []).filter((t) => t.coa?.specs?.length && tankDrainCap(t) > 1000);
  const sortedPool = [...(tanksWithCoa.length >= 2 ? tanksWithCoa : (ctx?.tanks || []))]
    .sort((a, b) => tankDrainCap(b) - tankDrainCap(a));
  let chosen = [];
  if (preferredTank) {
    const partner = sortedPool.find((t) => t.id !== preferredTank.id && t.grade !== preferredTank.grade)
      || sortedPool.find((t) => t.id !== preferredTank.id);
    chosen = [preferredTank, ...(partner ? [partner] : [])];
  } else {
    chosen = sortedPool.slice(0, 2);
  }
  draft.receiving_tank_id = '';
  draft.blend_mode = 'inline_out';
  const tgt = draft.target_total_bbl && draft.target_total_bbl > 0 ? draft.target_total_bbl : 45000;
  let rem = tgt;
  draft.components = chosen.map((tk, idx) => {
    const cap = tankDrainCap(tk);
    const share = idx === chosen.length - 1 ? rem : Math.round((tgt * 0.5) / 500) * 500;
    const defVol = Math.max(0, Math.min(cap, share));
    rem = Math.max(0, rem - defVol);
    return makeTankComponent(tk, defVol);
  });
  fixStreamPairIndices();
}

function makeTankComponent(tk, vol) {
  const comp = {
    ...coaSourceFields(tk.coa),
    source_kind: 'TANK',
    tank_id: tk.id,
    coa_id: tk.coa?.id || null,
    label: `Tank ${tk.id} (${tk.grade})`,
    volume_bbl: vol,
    input_qty: vol,
    input_unit: 'BBL',
    min_bbl: 0,
    max_bbl: tankDrainCap(tk),
    is_fixed: false,
    cost_per_bbl: null,
    specs: tk.coa?.specs ? cloneObj(tk.coa.specs) : [],
  };
  ensureBaseSpecs(comp);
  return comp;
}

function syncHeelComponent({ preserveCustom = true, keepSpecsIfSaved = false } = {}) {
  const recvId = draft.receiving_tank_id;
  const existingIdx = draft.components.findIndex((c) => c.source_kind === 'HEEL');
  if (draft.blend_mode !== 'in_tank' || !recvId || !draft.include_heel) {
    if (existingIdx >= 0) draft.components.splice(existingIdx, 1);
    return;
  }
  const tk = ctx?.tanks?.find((t) => t.id === recvId);
  if (!tk) return;
  const prev = existingIdx >= 0 ? draft.components[existingIdx] : null;
  const sameTank = prev && prev.tank_id === tk.id;
  const basis = sameTank ? (prev._heelBasis || 'projected') : 'projected';
  const projBbl = Math.max(0, Math.round(tk.projected_bbl || 0));
  const critBbl = Math.max(0, Math.round(tk.critical_heel || 0));
  const circBbl = Math.max(0, Math.round(tk.min_circ || 0));

  let heelVol = projBbl;
  if (sameTank && preserveCustom) {
    if (basis === 'crit_heel') heelVol = critBbl;
    else if (basis === 'min_circ') heelVol = circBbl;
    else if (basis === 'custom') heelVol = physicalBbl(prev);
  }

  const keepSp = sameTank && (keepSpecsIfSaved || prev._customSpecsEdited);
  const baseSourceSpecs = cloneObj(tk.coa?.specs || []);
  const heelObj = {
    source_kind: 'HEEL',
    tank_id: tk.id,
    ...(sameTank ? { id: prev.id } : {}),
    ...(sameTank && (keepSp || (tk.coa?.id ?? null) === (prev.coa_id ?? null)) ? sourceFields(prev) : coaSourceFields(tk.coa)),
    coa_id: keepSp ? prev.coa_id : (tk.coa?.id || null),
    label: sameTank && prev.label ? prev.label : `Tank ${tk.id} Heel`,
    volume_bbl: heelVol,
    input_qty: sameTank && prev.input_unit && basis === 'custom' ? prev.input_qty : heelVol,
    input_unit: sameTank && prev.input_unit && basis === 'custom' ? prev.input_unit : 'BBL',
    min_bbl: sameTank && prev.min_bbl != null ? prev.min_bbl : critBbl,
    max_bbl: Math.max(heelVol, projBbl, Math.round(tk.gross_safe_fill || 0)),
    is_fixed: sameTank ? !!prev.is_fixed : true,
    cost_per_bbl: sameTank ? prev.cost_per_bbl : null,
    specs: keepSp ? prev.specs || [] : baseSourceSpecs,
    _baseSpecs: keepSp && prev._baseSpecs ? prev._baseSpecs : extractQuickSpecMap(keepSp ? prev.specs : baseSourceSpecs),
    _heelBasis: sameTank && preserveCustom ? basis : 'projected',
    _customSpecsEdited: sameTank ? !!prev._customSpecsEdited : false,
  };
  if (existingIdx >= 0) draft.components[existingIdx] = heelObj;
  else draft.components.unshift(heelObj);
}

function syncTankComponentsForDate({ keepSpecsIfSaved = false } = {}) {
  syncHeelComponent({ preserveCustom: true, keepSpecsIfSaved });
  const tanksMap = new Map((ctx?.tanks || []).map((t) => [t.id, t]));
  for (const c of draft.components) {
    if (c.source_kind !== 'TANK' || !c.tank_id) continue;
    const tk = tanksMap.get(c.tank_id);
    if (!tk) continue;
    c.max_bbl = tankDrainCap(tk);
    if (!keepSpecsIfSaved && !c._customSpecsEdited && (tk.coa || c.coa_id != null)) {
      replaceTankCoa(c, tk.coa);
      c._baseSpecs = extractQuickSpecMap(c.specs);
    } else {
      ensureBaseSpecs(c);
    }
  }
}

function replaceTankCoa(comp, coa, previousId = comp.coa_id) {
  if ((previousId ?? null) !== (coa?.id ?? null)) {
    for (const k of Object.keys(SOURCE_FIELDS)) delete comp[k];
    delete comp.predicted;
    Object.assign(comp, coaSourceFields(coa));
  }
  comp.coa_id = coa?.id ?? null;
  comp.specs = cloneObj(coa?.specs || []);
}

function editStreamSpecs(c) {
  const previousId = c.coa_id;
  openEditStreamSpecsModal(c, { ctx, onSpecsUpdated: () => {
    const tk = ctx?.tanks?.find((t) => t.id === c.tank_id);
    if (previousId !== c.coa_id && tk?.coa?.id === c.coa_id) {
      replaceTankCoa(c, tk.coa, previousId);
      c._baseSpecs = extractQuickSpecMap(c.specs);
    }
    renderStudioStreams();
    renderStudioAssumptions();
    runEvaluate();
  } });
}

function addTankStream(tk) {
  const cap = tankDrainCap(tk);
  const curTot = draft.components.reduce((s, c) => s + (Number(c.volume_bbl) || 0), 0);
  const remToTgt = draft.target_total_bbl && draft.target_total_bbl > curTot
    ? Math.round(draft.target_total_bbl - curTot)
    : 15000;
  const vol = cap > 0 ? Math.min(cap, Math.max(0, remToTgt)) : 0;
  appendStream(makeTankComponent(tk, vol));
}

function appendStream(comp) {
  ensureBaseSpecs(comp);
  draft.components.push(comp);
  if (draft.components.length > 1) rebalanceStreamsForTarget(draft.components.length - 1);
  fixStreamPairIndices();
  renderStudioSetup();
  renderStudioStreams();
  renderStudioAssumptions();
  renderFlowPanel();
  runEvaluate();
}

function getEffectiveSlackIdx(excludeIdx = -1) {
  const flexIndices = draft.components
    .map((c, i) => [c, i])
    .filter(([c, i]) => i !== excludeIdx && c.source_kind !== 'HEEL' && !c.is_fixed)
    .map(([, i]) => i);
  if (!flexIndices.length) return -1;
  if (studioUi.slackIdx != null && flexIndices.includes(studioUi.slackIdx)) {
    return studioUi.slackIdx;
  }
  return flexIndices[flexIndices.length - 1];
}

function refreshQuantityControls(i) {
  const c = draft.components[i];
  const card = els?.streamsPanel?.querySelector(`.chy-stream-card[data-idx="${i}"]`);
  if (!card || !c) return;
  for (const [selector, unit] of [['.chy-qty-inp', draft.quantity_entry_unit], ['.chy-car-count', 'CARS']]) {
    const field = card.querySelector(selector);
    if (field && field !== document.activeElement) field.value = quantityText(c, unit);
  }
  const slider = card.querySelector('.chy-vol-slider');
  if (slider) slider.value = String(physicalBbl(c));
}

function rebalanceStreamsForTarget(changedIdx, original = null) {
  const tgt = Number(draft.target_total_bbl);
  if (!studioUi.lockTotalToTarget || !Number.isFinite(tgt) || tgt <= 0 || draft.components.length < 2) return;

  const flex = draft.components
    .map((c, i) => ({ c, i }))
    .filter(({ c, i }) => i !== changedIdx && c.source_kind !== 'HEEL' && !c.is_fixed);
  if (!flex.length) return;

  const primarySlack = getEffectiveSlackIdx(changedIdx);
  const ordered = [
    ...flex.filter((x) => x.i === primarySlack),
    ...flex.filter((x) => x.i !== primarySlack),
  ];

  // Recompute partners from the start of this edit, so transient keystrokes
  // (e.g. "1" on the way to "12.75") cannot permanently displace another row.
  if (original) for (const { c } of ordered) {
    const start = original.get(c);
    if (start) Object.assign(c, start);
  }
  let delta = tgt - draft.components.reduce((s, c) => s + physicalBbl(c), 0);

  for (const { c, i } of ordered) {
    if (Math.abs(delta) > 1e-8) {
      const curV = physicalBbl(c);
      const cap = c.max_bbl != null && draft.blend_mode !== 'what_if' ? Math.max(0, c.max_bbl) : Infinity;
      const floor = Math.min(cap, Math.max(0, c.min_bbl || 0));
      const v = Math.max(floor, Math.min(cap, curV + delta));
      if (v !== curV) setQuantity(c, v, 'BBL');
      delta -= v - curV;
    }
    refreshQuantityControls(i);
  }
}

function viscositySolveBbl(c) {
  if (c.input_qty != null && (c.input_unit || 'BBL').toUpperCase() !== 'BBL') {
    throw new Error('This viscosity solve needs server unit conversion; no local ratio applied.');
  }
  return Math.max(0, Number(c.input_qty ?? c.volume_bbl) || 0);
}

export function solveTwoClientExact(idxA, idxB, key, targetVal, recipe = draft) {
  if (isSedimentAssay(key)) throw new Error('Sediment cannot be solved from a planning baseline.');
  const cfg = { ...DEFAULT_ASSUMPTIONS, ...(recipe.model_config || {}) };
  const comps = recipe.components;
  const curVols = comps.map(c => key === 'visc50' ? viscositySolveBbl(c) : Math.max(0, Number(c.volume_bbl) || 0));
  const fixedIndices = comps.map((_, i) => i).filter((i) => i !== idxA && i !== idxB);
  const fixedVol = fixedIndices.reduce((s, i) => s + curVols[i], 0);
  const tgtTot = recipe.target_total_bbl > fixedVol ? Number(recipe.target_total_bbl) : curVols.reduce((a,b) => a+b, 0);
  const pool = key === 'visc50' ? (tgtTot > fixedVol + 1e-6 ? tgtTot - fixedVol : 40000) : Math.max(1, (tgtTot || 45000) - fixedVol);
  const flashIdx = (f, m, cx) => {
    const x = m === 'custom' && cx ? cx : (m === 'texaco' ? -0.07 : -0.06);
    return Math.pow(Math.max(f + 460, 480) / 600, 1 / x);
  };
  const pourIdx = (p, m, cx) => {
    const x = m === 'custom' && cx ? cx : (m === 'generic' ? 1 / 12.8852 : 0.08);
    return Math.pow(Math.max(p + 460, 360) / 500, 1 / x);
  };

  const getStreamVal = (idx) => {
    const ec = evalRes?.components?.[idx] || {};
    const c = comps[idx];
    const byK = Object.fromEntries((c.specs || []).map((s) => [s.key, s]));
    const api = parseNumber(byK.api?.value) ?? ec.api ?? 15;
    const sg = ec.sg || (141.5 / (131.5 + api));
    const dens = ec.dens15 || jsDens15FromSg(sg);
    if (key === 'visc50') {
      const source = viscositySource(c, cfg), v = source.value_cst;
      if (!Number.isFinite(v) || ('coverage_volume_pct' in source && !(source.coverage_volume_pct >= 99.999999))) return null;
      const effT = Math.max(0.3, targetVal - viscosityBias(cfg));
      if (cfg.visc_basis === 'linear') return v - effT;
      if (cfg.visc_basis === 'mass') return viscositySg(c) * (d7152(v) - d7152(effT));
      return vbi(v) - vbi(effT);
    }
    if (key === 'api') {
      const effT = targetVal - Number(cfg.api_bias || 0);
      return sg - 141.5 / (131.5 + effT);
    }
    if (key === 'density') return dens - targetVal;
    if (key === 'flash') {
      const f = normalizeTempReadingF(byK.flash) ?? ec.flash_f;
      if (f == null) return null;
      const effT = targetVal - Number(cfg.flash_bias_f || 0);
      const m = cfg.flash_method === 'min' ? 'ethyl' : cfg.flash_method;
      return flashIdx(f, m, cfg.flash_exponent) - flashIdx(effT, m, cfg.flash_exponent);
    }
    if (key === 'pour') {
      const p = normalizeTempReadingF(byK.pour) ?? ec.pour_f;
      if (p == null) return null;
      const effT = targetVal - Number(cfg.pour_bias_f || 0);
      const m = cfg.pour_method === 'max' ? 'ethyl' : cfg.pour_method;
      return pourIdx(p, m, cfg.pour_exponent) - pourIdx(effT, m, cfg.pour_exponent);
    }
    let rawV = parseNumber(byK[key]?.value);
    if (!Number.isFinite(rawV)) rawV = ec[key];
    if (!Number.isFinite(rawV) && cfg.missing_spec_mode === 'zero_trace' && ZERO_TRACE_KEYS.has(key)) rawV = 0;
    if (!Number.isFinite(rawV)) return null;
    if (key === 'water' || key === 'bsw') return rawV - targetVal;
    const effT = targetVal - (key === 'sulfur' ? Number(cfg.sulfur_bias_wt || 0) : 0);
    return sg * (rawV - effT);
  };

  const ca = getStreamVal(idxA);
  const cb = getStreamVal(idxB);
  if (ca == null || cb == null) throw new Error(`Both selected streams need ${key} on their COA to solve`);
  if (Math.abs(ca - cb) < 1e-12) throw new Error('Both streams have identical values on this property');
  let fixedTerm = 0;
  for (const fi of fixedIndices) {
    const cf = getStreamVal(fi);
    if (key === 'visc50' && cf == null && curVols[fi] > 0) throw new Error('Active fixed stream lacks a fully represented temperature-qualified viscosity.');
    if (cf != null) fixedTerm += cf * curVols[fi];
  }
  const vaExact = (-fixedTerm - cb * pool) / (ca - cb);
  const clamped = vaExact < 0 || vaExact > pool;
  const va = Math.max(0, Math.min(pool, vaExact));
  const vb = pool - va;
  return {
    clamped,
    vol_a_bbl: Math.round(va),
    vol_b_bbl: Math.round(vb),
    pct_a: Math.round((100 * va) / pool * 10) / 10,
  };
}

async function solveForTargetSpec(key, targetVal, labelStr) {
  if (isSedimentAssay(key)) {
    toast('Sediment requires a matching lab assay of the blend.', { kind: 'warn' });
    return;
  }
  if (draft.components.length < 2) {
    toast('Add at least 2 streams to solve for a target spec', { kind: 'warn' });
    return;
  }
  const flexNonHeel = draft.components
    .map((c, i) => [c, i])
    .filter(([c]) => c.source_kind !== 'HEEL' && !c.is_fixed)
    .map(([, i]) => i);
  let idxA = chartState.compA;
  let idxB = chartState.compB;
  if (!flexNonHeel.includes(idxA) || !flexNonHeel.includes(idxB) || idxA === idxB) {
    if (flexNonHeel.length >= 2) {
      [idxA, idxB] = flexNonHeel;
    } else {
      idxA = 0;
      idxB = 1;
    }
  }

  try {
    let sol = null;
    const recipe = draft, quantities = quantityStateKey();
    try {
      const apiSol = await post('/charybdis/calc/solve-ratio', {
        components: draft.components.map(componentPayload),
        comp_a_idx: idxA,
        comp_b_idx: idxB,
        target_key: key,
        target_value: targetVal,
        target_total_bbl: draft.target_total_bbl,
        model_config: draft.model_config,
      });
      const viscReady = key !== 'visc50' || (apiSol?.evaluation_result?.components?.every(c => c.viscosity_source) &&
        apiSol.evaluation_result.predicted_specs?.some(s => s.key === 'visc50' && s.coverage_volume_pct >= 99.999999));
      if (viscReady && (apiSol?.solved || apiSol?.clamped) && Number.isFinite(apiSol.vol_a_bbl) && Number.isFinite(apiSol.vol_b_bbl)) {
        sol = {
          clamped: apiSol.clamped,
          vol_a_bbl: Math.round(apiSol.vol_a_bbl),
          vol_b_bbl: Math.round(apiSol.vol_b_bbl),
          pct_a: Math.round((apiSol.fraction_a || 0) * 1000) / 10,
        };
      }
    } catch (e) { if (key === 'visc50' && e.status === 422) throw e; }

    if (recipe !== draft || quantities !== quantityStateKey() || editingQuantity()) return;
    if (!sol) {
      sol = solveTwoClientExact(idxA, idxB, key, targetVal);
    }

    setQuantity(draft.components[idxA], sol.vol_a_bbl, 'BBL');
    setQuantity(draft.components[idxB], sol.vol_b_bbl, 'BBL');

    renderStudioSetup();
    renderStudioStreams();
    await runEvaluate();
    const sA = draft.components[idxA]?.label || 'Stream A';
    const sB = draft.components[idxB]?.label || 'Stream B';
    if (sol.clamped) {
      toast(`${labelStr} target (${targetVal}) is beyond achievable range between ${sA} and ${sB} — clamped to closest limit`, { kind: 'warn' });
    } else {
      toast(`Solved ${labelStr} = ${targetVal}: ${sol.pct_a}% ${sA} (${fmtNum(sol.vol_a_bbl)} bbl) + ${(100 - sol.pct_a).toFixed(1)}% ${sB} (${fmtNum(sol.vol_b_bbl)} bbl)`);
    }
  } catch (err) {
    toast(err.message || 'Unable to solve stream split', { kind: 'warn' });
  }
}

function scaleStreamsToTarget() {
  const tgt = Number(draft.target_total_bbl);
  if (!Number.isFinite(tgt) || tgt <= 0 || !draft.components.length) return;
  const fixedVol = draft.components
    .filter((c) => c.source_kind === 'HEEL' || c.is_fixed)
    .reduce((s, c) => s + physicalBbl(c), 0);
  const need = Math.max(0, tgt - fixedVol);
  const flex = draft.components.filter((c) => c.source_kind !== 'HEEL' && !c.is_fixed);
  if (!flex.length) {
    toast('Unlock at least one non-heel stream to scale to Target Volume', { kind: 'warn' });
    return;
  }
  const curFlex = flex.reduce((s, c) => s + (Number(c.volume_bbl) || 0), 0);
  let assigned = 0;
  flex.forEach((c, idx) => {
    const rawShare = curFlex > 0 ? (need * (Number(c.volume_bbl) || 0)) / curFlex : need / flex.length;
    const desired = idx === flex.length - 1 ? Math.max(0, need - assigned) : rawShare;
    const capped = c.max_bbl != null && draft.blend_mode !== 'what_if' ? Math.min(c.max_bbl, desired) : desired;
    if (Math.abs(physicalBbl(c) - capped) > 1e-8) setQuantity(c, Math.max(0, capped), 'BBL');
    assigned += physicalBbl(c);
  });
  renderStudioSetup();
  renderStudioStreams();
  runEvaluate();
}

// --------------------------------------------------------------------------- First-Principles Blend Optimizer (API + Live Client Simplex)

function simplexPhaseJs(tableau, basis, nVars, maxIter = 500) {
  const m = basis.length;
  const eps = 1e-9;
  for (let it = 0; it < maxIter; it++) {
    const objRow = tableau[m];
    let entering = -1;
    let bestRc = -eps;
    for (let j = 0; j < nVars; j++) {
      if (objRow[j] < bestRc) {
        bestRc = objRow[j];
        entering = j;
      }
    }
    if (entering < 0) return ['optimal', -objRow[objRow.length - 1]];
    let leaving = -1;
    let bestRatio = Infinity;
    for (let i = 0; i < m; i++) {
      const aij = tableau[i][entering];
      if (aij > eps) {
        const ratio = tableau[i][tableau[i].length - 1] / aij;
        if (ratio < bestRatio - 1e-12 || (Math.abs(ratio - bestRatio) <= 1e-12 && basis[i] < basis[leaving])) {
          bestRatio = ratio;
          leaving = i;
        }
      }
    }
    if (leaving < 0) return ['unbounded', -Infinity];
    const piv = tableau[leaving][entering];
    const invPiv = 1 / piv;
    for (let k = 0; k < tableau[leaving].length; k++) tableau[leaving][k] *= invPiv;
    for (let i = 0; i <= m; i++) {
      if (i === leaving) continue;
      const fac = tableau[i][entering];
      if (Math.abs(fac) > 1e-15) {
        const rowL = tableau[leaving];
        for (let k = 0; k < rowL.length; k++) tableau[i][k] -= fac * rowL[k];
      }
    }
    basis[leaving] = entering;
  }
  return ['iter_limit', -tableau[m][tableau[m].length - 1]];
}

function solveJsLinearProgram(c, aUb, bUb, aEq, bEq, bounds) {
  const nOrig = c.length;
  const lo = bounds.map((b) => Number(b[0] || 0));
  const hi = bounds.map((b) => (b[1] != null ? Number(b[1]) : null));
  const cY = [...c];
  const constOffset = c.reduce((s, ci, i) => s + ci * lo[i], 0);
  const ubRows = [];
  const ubRhs = [];
  for (let i = 0; i < aUb.length; i++) {
    const shifted = bUb[i] - aUb[i].reduce((s, aij, j) => s + aij * lo[j], 0);
    ubRows.push([...aUb[i]]);
    ubRhs.push(shifted);
  }
  const nIneq = aUb.length;
  const hiRowForVar = new Array(nOrig).fill(null);
  for (let j = 0; j < nOrig; j++) {
    if (hi[j] != null) {
      if (hi[j] < lo[j] - 1e-7) return { status: 'infeasible', x: null };
      const row = new Array(nOrig).fill(0);
      row[j] = 1;
      hiRowForVar[j] = ubRows.length;
      ubRows.push(row);
      ubRhs.push(Math.max(0, hi[j] - lo[j]));
    }
  }
  const eqRows = [];
  const eqRhs = [];
  for (let i = 0; i < aEq.length; i++) {
    const shifted = bEq[i] - aEq[i].reduce((s, aij, j) => s + aij * lo[j], 0);
    eqRows.push([...aEq[i]]);
    eqRhs.push(shifted);
  }
  const nSlacks = ubRows.length;
  const stdRows = [];
  const stdRhs = [];
  const needArt = [];
  for (let sIdx = 0; sIdx < ubRows.length; sIdx++) {
    const sVec = new Array(nSlacks).fill(0);
    const rhs = ubRhs[sIdx];
    if (rhs >= -1e-11) {
      sVec[sIdx] = 1;
      stdRows.push([...ubRows[sIdx], ...sVec]);
      stdRhs.push(Math.max(0, rhs));
      needArt.push(false);
    } else {
      sVec[sIdx] = -1;
      stdRows.push([...ubRows[sIdx].map((v) => -v), ...sVec]);
      stdRhs.push(-rhs);
      needArt.push(true);
    }
  }
  for (let i = 0; i < eqRows.length; i++) {
    const sVec = new Array(nSlacks).fill(0);
    const rhs = eqRhs[i];
    if (rhs >= 0) {
      stdRows.push([...eqRows[i], ...sVec]);
      stdRhs.push(rhs);
    } else {
      stdRows.push([...eqRows[i].map((v) => -v), ...sVec]);
      stdRhs.push(-rhs);
    }
    needArt.push(true);
  }
  const m = stdRows.length;
  if (m === 0) {
    const ySol = cY.map((cj, j) => (cj >= 0 ? 0 : (hi[j] != null ? hi[j] - lo[j] : 0)));
    const xSol = lo.map((lj, j) => lj + ySol[j]);
    return {
      status: 'optimal',
      x: xSol,
      fun: c.reduce((s, ci, i) => s + ci * xSol[i], 0),
      dual_ub: [],
      dual_hi: cY.map((cj, j) => (hi[j] != null ? Math.max(0, -cj) : 0)),
      dual_lo: cY.map((cj) => Math.max(0, cj)),
    };
  }
  const nReal = nOrig + nSlacks;
  const artForRow = [];
  let nArt = 0;
  for (const flag of needArt) {
    if (flag) artForRow.push(nReal + nArt++);
    else artForRow.push(null);
  }
  const totalCols = nReal + nArt;
  let tableau = [];
  const basis = [];
  let slackCursor = 0;
  for (let i = 0; i < m; i++) {
    const artCol = artForRow[i];
    const artVec = new Array(nArt).fill(0);
    if (artCol != null) {
      artVec[artCol - nReal] = 1;
      basis.push(artCol);
    } else {
      basis.push(nOrig + slackCursor);
    }
    if (i < nSlacks) slackCursor++;
    tableau.push([...stdRows[i], ...artVec, stdRhs[i]]);
  }
  if (nArt > 0) {
    const p1Obj = [...new Array(nReal).fill(0), ...new Array(nArt).fill(1), 0];
    for (let i = 0; i < m; i++) {
      if (artForRow[i] != null) {
        for (let k = 0; k < p1Obj.length; k++) p1Obj[k] -= tableau[i][k];
      }
    }
    tableau.push(p1Obj);
    const [st1, val1] = simplexPhaseJs(tableau, basis, totalCols);
    if (st1 !== 'optimal' || val1 > 1e-5) return { status: 'infeasible', x: null };
    for (let i = 0; i < m; i++) {
      if (basis[i] >= nReal) {
        let pivJ = -1;
        for (let j = 0; j < nReal; j++) {
          if (Math.abs(tableau[i][j]) > 1e-8) { pivJ = j; break; }
        }
        if (pivJ >= 0) {
          const piv = tableau[i][pivJ];
          for (let k = 0; k < tableau[i].length; k++) tableau[i][k] /= piv;
          for (let rI = 0; rI <= m; rI++) {
            if (rI !== i && Math.abs(tableau[rI][pivJ]) > 1e-15) {
              const fac = tableau[rI][pivJ];
              for (let k = 0; k < tableau[i].length; k++) tableau[rI][k] -= fac * tableau[i][k];
            }
          }
          basis[i] = pivJ;
        }
      }
    }
    tableau = tableau.slice(0, m).map((row) => [...row.slice(0, nReal), row[row.length - 1]]);
  }
  const p2Obj = [...cY, ...new Array(nSlacks).fill(0), 0];
  for (let i = 0; i < m; i++) {
    const bCol = basis[i];
    if (bCol < nReal && Math.abs(p2Obj[bCol]) > 1e-15) {
      const fac = p2Obj[bCol];
      for (let k = 0; k < p2Obj.length; k++) p2Obj[k] -= fac * tableau[i][k];
    }
  }
  tableau.push(p2Obj);
  const [st2, val2] = simplexPhaseJs(tableau, basis, nReal);
  if (st2 !== 'optimal') return { status: st2, x: null };
  const yVals = new Array(nOrig).fill(0);
  for (let i = 0; i < m; i++) {
    if (basis[i] < nOrig) yVals[basis[i]] = Math.max(0, tableau[i][tableau[i].length - 1]);
  }
  const xVals = lo.map((lj, j) => lj + yVals[j]);
  const objRow = tableau[m];
  return {
    status: 'optimal',
    x: xVals,
    fun: val2 + constOffset,
    dual_ub: Array.from({ length: nIneq }, (_, i) => Math.max(0, objRow[nOrig + i] || 0)),
    dual_hi: hiRowForVar.map((rIdx) => (rIdx != null ? Math.max(0, objRow[nOrig + rIdx] || 0) : 0)),
    dual_lo: Array.from({ length: nOrig }, (_, j) => Math.max(0, objRow[j] || 0)),
  };
}

function extractClientPropsForOpt(comp, cfg) {
  const source = viscositySource(comp, cfg);
  const specs = comp.specs || [];
  const byK = {};
  for (const s of specs) {
    if (s?.key && (byK[s.key] == null || s._override)) byK[s.key] = s;
  }
  const readNum = (k) => {
    if (k === 'visc50') return source.value_cst;
    const ent = byK[k];
    if (!ent || ent.value == null || String(ent.value).trim() === '') return null;
    const raw = String(ent.value).trim();
    const isLt = /^[<≤]/.test(raw);
    const n = parseNumber(raw.replace(/^[<≤>≥]\s*/, ''));
    if (!Number.isFinite(n)) return null;
    if (isLt) {
      if (cfg.censored_mode === 'half_limit') return n * 0.5;
      if (cfg.censored_mode === 'zero') return 0;
    }
    return n;
  };
  let api = readNum('api');
  let sg = readNum('sg');
  let dens = readNum('density');
  if (dens != null && dens < 2) dens *= 1000;
  if (sg == null && api != null) sg = 141.5 / (131.5 + api);
  if (sg == null && dens != null) sg = (dens - 0.378) / 999.016;
  if (sg == null) sg = 141.5 / (131.5 + 15);
  if (api == null) api = 141.5 / sg - 131.5;
  if (dens == null) dens = jsDens15FromSg(sg);
  let alsi = readNum('alsi');
  if (alsi == null) {
    const al = readNum('aluminium');
    const si = readNum('silicon');
    if (al != null || si != null) alsi = (al || 0) + (si || 0);
  }
  return {
    api,
    sg,
    dens15: dens,
    visc50: readNum('visc50'),
    viscosity_source: source,
    viscSg: viscositySg(comp),
    flash_f: normalizeTempReadingF(byK.flash),
    pour_f: normalizeTempReadingF(byK.pour),
    alsi,
    readNum: (k) => (k === 'alsi' ? alsi : readNum(k)),
  };
}

function buildClientConstraintsForOpt(props, limitsObj, cfg, { specAims = {}, explicitAims = {}, softSpecs = [], missingPolicy = 'inherit' } = {}) {
  const n = props.length;
  const softSet = new Set(softSpecs || []);
  const effMissing = ['normalize', 'zero_trace', 'assume_limit'].includes(missingPolicy) ? missingPolicy : cfg.missing_spec_mode;
  const flashIdx = (f, m, cx) => {
    const x = m === 'custom' && cx ? cx : (m === 'texaco' ? -0.07 : -0.06);
    return Math.pow(Math.max(f + 460, 480) / 600, 1 / x);
  };
  const pourIdx = (p, m, cx) => {
    const x = m === 'custom' && cx ? cx : (m === 'generic' ? 1 / 12.8852 : 0.08);
    return Math.pow(Math.max(p + 460, 360) / 500, 1 / x);
  };
  const tolMeta = {
    sulfur: [0.02, 0.01, '0.01 wt%'],
    visc50: [5, 10, '10 cSt'],
    visc40: [0.2, 0.5, '0.5 cSt'],
    api: [0.25, 0.5, '0.5 °API'],
    density: [2, 2, '2 kg/m³'],
    flash: [2, 2, '2 °F'],
    pour: [2, 2, '2 °F'],
    cfpp: [2, 2, '2 °F'],
    alsi: [2, 2, '2 mg/kg'],
    calcium: [2, 2, '2 mg/kg'],
    zinc: [0.5, 0.5, '0.5 mg/kg'],
    phosphorus: [0.5, 0.5, '0.5 mg/kg'],
    organic_chlorides: [0.5, 1, '1 mg/kg'],
    chlorides: [1, 1, '1 mg/kg'],
    fame: [0.05, 0.1, '0.1 wt%'],
    net_energy: [0.1, 0.2, '0.2 MJ/kg'],
    vgc: [0.005, 0.01, '0.01 VGC'],
    ccai: [3, 5, '5 CCAI'],
  };
  const propNames = {
    sulfur: 'Sulfur',
    visc50: 'Viscosity @ 50°C',
    visc40: 'Viscosity @ 40°C',
    api: 'API gravity',
    density: 'Density @ 15°C',
    flash: 'Flash point',
    pour: 'Pour point',
    cfpp: 'CFPP',
    alsi: 'Al + Si (cat fines)',
    water: 'Water',
    bsw: 'BS&W',
    carbon: 'Carbon residue (MCR)',
    ash: 'Ash',
    vanadium: 'Vanadium',
    sodium: 'Sodium',
    calcium: 'Calcium',
    zinc: 'Zinc',
    phosphorus: 'Phosphorus',
    organic_chlorides: 'Organic Chlorides',
    chlorides: 'Chlorides',
    fame: 'FAME Content',
    net_energy: 'Net Specific Energy',
    gross_energy: 'Gross Specific Energy',
    vgc: 'VGC',
    cetane_index: 'Cetane Index',
    cetane_number: 'Cetane Number',
    lubricity: 'Lubricity (WSD)',
    ccai: 'CCAI',
  };
  const fmtBound = (k, bdir, val, scScale) => {
    const op = bdir === 'min' ? '≥' : '≤';
    if (k === 'sulfur') {
      const txt = Math.abs(val * 100 - Math.round(val * 100)) < 1e-6 ? val.toFixed(2) : String(val);
      return `${op} ${txt}%`;
    }
    if (scScale) return `${op} ${val} °${scScale}`;
    const u = ctx?.custom_catalog?.[k]?.unit || '';
    return `${op} ${val}${u ? ` ${u}` : ''}`;
  };
  const hardBoundMap = {};
  const rows = [];
  const emitMap = (limMap, isAim) => {
    for (const [k, b] of Object.entries(limMap || {})) {
      if (isSedimentAssay(k)) continue;
      if (!b || typeof b !== 'object') continue;
      for (const bdir of ['min', 'max']) {
        if (b[bdir] == null || b[bdir] === '') continue;
        const rawLim = Number(b[bdir]);
        if (!Number.isFinite(rawLim)) continue;
        const isSoft = isAim || softSet.has(k);
        const tag = isAim ? ' (Aim)' : '';
        const scScale = (k === 'flash' || k === 'pour') ? (b.scale || 'F') : '';
        const limF = (k === 'flash' || k === 'pour') && scScale === 'C' ? (rawLim * 9) / 5 + 32 : rawLim;
        const singleStr = fmtBound(k, bdir, rawLim, scScale);
        if (!isAim) hardBoundMap[`${k}:${bdir}`] = singleStr;
        const [tolU, stepU, stepLbl] = tolMeta[k] || [Math.max(0.01, Math.abs(rawLim) * 0.05 || 0.1), 0.1, '0.1 unit'];
        let coeffs = null;
        let wts = new Array(n).fill(1);
        let dIdx = 1;
        if (k === 'api') {
          const eff = rawLim - Number(cfg.api_bias || 0);
          const sgLim = (141.5 / (131.5 + eff)) * Math.max(0.5, 1 - Number(cfg.shrinkage_pct || 0) / 100);
          dIdx = Math.abs(141.5 / (131.5 + eff - 0.5) - 141.5 / (131.5 + eff + 0.5));
          coeffs = props.map((p) => (bdir === 'min' ? p.sg - sgLim : sgLim - p.sg));
        } else if (k === 'density') {
          coeffs = props.map((p) => (bdir === 'max' ? p.dens15 - rawLim : rawLim - p.dens15));
        } else if (k === 'visc50') {
          const eff = Math.max(0.3, rawLim - viscosityBias(cfg));
          if (cfg.visc_basis === 'linear') {
            coeffs = props.map((p) => (p.visc50 != null ? (bdir === 'max' ? p.visc50 - eff : eff - p.visc50) : null));
            wts = props.map((p) => (p.visc50 != null ? 1 : 0));
          } else if (cfg.visc_basis === 'mass') {
            const iL = d7152(eff);
            dIdx = Math.abs(d7152(eff + 1) - d7152(Math.max(0.3, eff - 1))) / 2;
            coeffs = props.map((p) => (p.visc50 != null ? p.viscSg * (bdir === 'max' ? d7152(p.visc50) - iL : iL - d7152(p.visc50)) : null));
            wts = props.map((p) => (p.visc50 != null ? p.viscSg : 0));
          } else {
            const iL = vbi(eff);
            dIdx = Math.abs(vbi(eff + 1) - vbi(Math.max(0.3, eff - 1))) / 2;
            coeffs = props.map((p) => (p.visc50 != null ? (bdir === 'max' ? vbi(p.visc50) - iL : iL - vbi(p.visc50)) : null));
            wts = props.map((p) => (p.visc50 != null ? 1 : 0));
          }
        } else if (k === 'flash') {
          const eff = limF - Number(cfg.flash_bias_f || 0);
          const m = cfg.flash_method === 'min' ? 'ethyl' : cfg.flash_method;
          const iL = flashIdx(eff, m, cfg.flash_exponent);
          dIdx = Math.abs(flashIdx(eff - 1, m, cfg.flash_exponent) - flashIdx(eff + 1, m, cfg.flash_exponent)) / 2;
          coeffs = props.map((p) => (p.flash_f != null ? (bdir === 'min' ? flashIdx(p.flash_f, m, cfg.flash_exponent) - iL : iL - flashIdx(p.flash_f, m, cfg.flash_exponent)) : null));
          wts = props.map((p) => (p.flash_f != null ? 1 : 0));
        } else if (k === 'pour') {
          const eff = limF - Number(cfg.pour_bias_f || 0);
          const m = cfg.pour_method === 'max' ? 'ethyl' : cfg.pour_method;
          const iL = pourIdx(eff, m, cfg.pour_exponent);
          dIdx = Math.abs(pourIdx(eff + 1, m, cfg.pour_exponent) - pourIdx(eff - 1, m, cfg.pour_exponent)) / 2;
          coeffs = props.map((p) => (p.pour_f != null ? (bdir === 'max' ? pourIdx(p.pour_f, m, cfg.pour_exponent) - iL : iL - pourIdx(p.pour_f, m, cfg.pour_exponent)) : null));
          wts = props.map((p) => (p.pour_f != null ? 1 : 0));
        } else if (k === 'ccai') {
          const sCcai = props.map((p) => (p.visc50 != null ? p.dens15 - 140.7 * Math.log10(Math.log10(Math.max(p.visc50, 0.3) + 0.85)) - 80.6 : null));
          coeffs = sCcai.map((sc) => (sc != null ? (bdir === 'max' ? sc - rawLim : rawLim - sc) : null));
          wts = sCcai.map((sc) => (sc != null ? 1 : 0));
        } else if (k === 'water' || k === 'bsw') {
          if (!props.some((p) => p.readNum(k) != null)) continue;
          coeffs = props.map((p) => {
            let v = p.readNum(k);
            if (v == null && effMissing === 'zero_trace') v = 0;
            return v != null ? (bdir === 'max' ? v - rawLim : rawLim - v) : null;
          });
          wts = coeffs.map((c) => (c != null ? 1 : 0));
        } else {
          if (!props.some((p) => p.readNum(k) != null)) continue;
          const eff = rawLim - (k === 'sulfur' ? Number(cfg.sulfur_bias_wt || 0) : 0);
          coeffs = props.map((p) => {
            let v = p.readNum(k);
            if (v == null && effMissing === 'zero_trace' && ZERO_TRACE_KEYS.has(k)) v = 0;
            return v != null ? p.sg * (bdir === 'max' ? v - eff : eff - v) : null;
          });
          wts = props.map((p, i) => (coeffs[i] != null ? p.sg : 0));
        }
        if (!coeffs || !coeffs.some((c) => c != null)) continue;
        const hasExpl = explicitAims?.[k]?.[bdir] != null && explicitAims?.[k]?.[bdir] !== '';
        rows.push({
          label: `${k.toUpperCase()} ${bdir}${tag}`,
          prop_label: propNames[k] || ctx?.custom_catalog?.[k]?.label || k.toUpperCase(),
          prop_key: k,
          bound_dir: bdir,
          limit_val: (k === 'flash' || k === 'pour' || k === 'cloud') ? limF : rawLim,
          limit: singleStr,
          aim_limit_str: singleStr,
          hard_limit_str: hardBoundMap[`${k}:${bdir}`] || '',
          coeffs: coeffs.map((c) => (c != null ? c : 0)),
          weights: wts,
          d_idx_d_unit: Math.max(1e-9, dIdx),
          tol_unit: tolU,
          step_unit: stepU,
          step_label: stepLbl,
          is_soft: isSoft,
          is_aim: isAim,
          is_auto_buffer: isAim && !hasExpl,
        });
      }
    }
  };
  emitMap(limitsObj, false);
  emitMap(specAims, true);
  return rows;
}

export function solveClientOptimize(payload) {
  const cfg = { ...DEFAULT_ASSUMPTIONS, ...(payload.model_config || {}) };
  const tanksMap = new Map((ctx?.tanks || []).map((t) => [t.id, t]));
  const recvTank = payload.receiving_tank_id ? tanksMap.get(payload.receiving_tank_id) : null;
  const rawComps = cloneObj(payload.components || []);

  if (payload.blend_mode !== 'what_if') {
    for (const c of rawComps) {
      if (c.source_kind === 'TANK' && tanksMap.has(c.tank_id)) {
        const cap = tankDrainCap(tanksMap.get(c.tank_id));
        if (c.max_bbl == null || c.max_bbl > cap) c.max_bbl = cap;
      }
    }
  }
  const existingTanks = new Set(rawComps.filter((c) => (c.source_kind === 'TANK' || c.source_kind === 'HEEL') && c.tank_id).map((c) => c.tank_id));
  const exclSet = new Set(payload.excluded_tank_ids || []);
  if (payload.allow_candidate_tanks) {
    for (const [tid, tk] of tanksMap.entries()) {
      if (existingTanks.has(tid) || exclSet.has(tid)) continue;
      if (payload.blend_mode === 'in_tank' && payload.receiving_tank_id === tid) continue;
      if (!tk.coa?.specs?.length) continue;
      const cap = payload.blend_mode === 'what_if' ? null : tankDrainCap(tk);
      if (cap != null && cap <= 1) continue;
      rawComps.push({
        ...coaSourceFields(tk.coa),
        source_kind: 'TANK',
        tank_id: tid,
        coa_id: tk.coa.id || null,
        label: `Tank ${tid} (${tk.grade})`,
        volume_bbl: 0,
        input_qty: 0,
        input_unit: 'BBL',
        grade: tk.grade,
        max_bbl: cap,
        is_fixed: false,
        specs: cloneObj(tk.coa.specs),
        _is_candidate: true,
      });
    }
  }

  const runSingle = (objName, overrides = {}) => {
    const p = { ...payload, objective: objName, ...overrides };
    const n = rawComps.length;
    if (!n) throw new Error('Add at least one stream (or enable Shore Tank Pool) before optimizing');
    const props = rawComps.map((c) => extractClientPropsForOpt(c, cfg));
    const effLimits = resolveEffectiveClientLimits(p.spec_profile, p.custom_limits);
    const viscTarget = effLimits.visc50 || p.spec_aims?.visc50 || (objName === 'min_giveaway' && p.giveaway_spec === 'visc50');
    const curVols = rawComps.map((c) => (c._is_candidate ? 0 : viscTarget ? viscositySolveBbl(c) : Math.max(0, Number(c.volume_bbl) || 0)));
    const curSum = curVols.reduce((a, b) => a + b, 0);
    const tankCap = recvTank?.gross_safe_fill && p.blend_mode !== 'what_if' ? Number(recvTank.gross_safe_fill) : null;
    const vmode = p.volume_mode || (p.target_total_bbl > 0 ? 'exact' : 'free');
    let tExact = null;
    let loTot = null;
    let hiTot = null;
    if (vmode === 'exact') {
      const rawT = p.target_total_bbl > 0 ? Number(p.target_total_bbl) : curSum;
      if (rawT <= 0) throw new Error('Set a Target Volume (> 0 bbl) or switch Size rule to Range / Free');
      tExact = tankCap != null ? Math.min(rawT, tankCap) : rawT;
    } else if (vmode === 'range') {
      loTot = Number(p.min_total_bbl || 0);
      hiTot = p.max_total_bbl > 0 ? Number(p.max_total_bbl) : tankCap;
      if (tankCap != null) hiTot = hiTot != null ? Math.min(hiTot, tankCap) : tankCap;
    } else {
      loTot = Math.max(1, curVols.reduce((s, v, i) => (rawComps[i].is_fixed || rawComps[i].source_kind === 'HEEL' ? s + v : s), 0));
      hiTot = tankCap;
    }
    const baseBounds = rawComps.map((c, i) => {
      if (c.is_fixed) return [curVols[i], curVols[i]];
      const loV = c.min_bbl != null && c.min_bbl !== '' ? Math.max(0, Number(c.min_bbl)) : 0;
      let hiV = c.max_bbl != null && c.max_bbl !== '' ? Number(c.max_bbl) : tankCap;
      if (hiV != null && tankCap != null) hiV = Math.min(hiV, tankCap);
      const isScav = Boolean(c.h2s_scavenger_treated) || /SCAVENGER/i.test(String(c.label || ''));
      if (p.forbid_h2s_scavenger && isScav && loV <= 0 && String(c.source_kind || '').toUpperCase() !== 'HEEL') {
        return [0, 0];
      }
      return [loV, hiV];
    });
    const pHeadroom = clampHeadroomPct(p.headroom_pct);
    const effAims = computeHeadroomAimsJs(effLimits, pHeadroom, p.spec_aims);
    const cons = buildClientConstraintsForOpt(props, effLimits, cfg, {
      specAims: effAims,
      explicitAims: p.spec_aims,
      softSpecs: p.soft_specs,
      missingPolicy: p.missing_spec_policy,
    });
    const missingCostStreams = [];
    const cVec = new Array(n).fill(0);
    const pBasis = p.price_basis || 'bbl';
    const costOf = (i) => {
      const rc = rawComps[i].cost_per_bbl;
      if (rc != null && rc !== '') {
        return pBasis === 'mt' ? Number(rc) / jsBblPerMt(props[i].api) : Number(rc);
      }
      if (!rawComps[i].is_fixed && rawComps[i].source_kind !== 'HEEL' && !rawComps[i]._is_candidate) {
        missingCostStreams.push(rawComps[i].label || `Stream ${i + 1}`);
      }
      return 0;
    };
    if (objName === 'min_cost') {
      for (let i = 0; i < n; i++) cVec[i] = costOf(i);
    } else if (objName === 'max_margin') {
      for (let i = 0; i < n; i++) {
        const cb = costOf(i);
        const rev = pBasis === 'mt' && p.sell_price_per_mt != null
          ? Number(p.sell_price_per_mt) / jsBblPerMt(props[i].api)
          : Number(p.sell_price_per_bbl || 0);
        cVec[i] = -(rev - cb);
      }
    } else if (objName === 'stream_priority') {
      const cSet = new Set(p.conserve_indices || []);
      const bSet = new Set(p.burn_indices || []);
      for (let i = 0; i < n; i++) cVec[i] = cSet.has(i) ? 1 : (bSet.has(i) ? -1 : 0);
    } else if (objName === 'custom_weights') {
      const cw = p.custom_weights || [];
      for (let i = 0; i < n; i++) cVec[i] = Number(cw[i] || 0);
    } else if (objName === 'max_volume') {
      cVec.fill(-1);
    } else if (objName === 'min_volume') {
      cVec.fill(1);
    } else if (objName === 'min_giveaway') {
      const gk = p.giveaway_spec || 'sulfur';
      if (isSedimentAssay(gk)) throw new Error('Sediment giveaway cannot be optimized from component results.');
      const gr = cons.find((sc) => sc.prop_key === gk && !sc.is_aim) || (gk === 'api' ? cons.find((sc) => sc.prop_key === 'density' && !sc.is_aim) : null);
      if (gr) {
        const mx = Math.max(1e-9, gr.tol_unit * gr.d_idx_d_unit, ...gr.coeffs.map(Math.abs));
        for (let i = 0; i < n; i++) cVec[i] = -gr.coeffs[i] / mx;
      } else if (gk === 'visc50') {
        const vs = props.map(p => p.visc50).filter(Number.isFinite);
        if (!vs.length) throw new Error('Viscosity giveaway needs a temperature-qualified component reading.');
        props.forEach((s, i) => {
          if (cfg.visc_basis === 'mass') cVec[i] = s.viscSg * (d7152(Math.max(...vs)) - d7152(s.visc50 ?? Math.min(...vs)));
          else if (s.visc50 != null) cVec[i] = cfg.visc_basis === 'linear' ? -s.visc50 : -vbi(s.visc50);
        });
      }
    }

    // Pricing-aware Sulfur Grade Economics (prefer HSFO -> LSFO upgrade, avoid LSFO -> HSFO downgrade)
    const classifyTargetGradeJs = () => {
      const sMax = effLimits?.sulfur?.max;
      if (sMax != null && sMax !== '') return Number(sMax) <= 0.55 ? 'LSFO' : 'HSFO';
      const rg = String(recvTank?.grade || '').toUpperCase();
      if (rg.includes('HSFO')) return 'HSFO';
      if (/LSFO|VLSFO|ULSFO|MF05|MF 0\.5/.test(rg)) return 'LSFO';
      const sp = String(p.spec_profile || '').toUpperCase();
      if (sp.includes('HSFO')) return 'HSFO';
      if (/MF_05|LSFO|VLSFO|ULSFO/.test(sp)) return 'LSFO';
      for (let i = 0; i < n; i++) {
        if (String(rawComps[i].source_kind || '').toUpperCase() === 'HEEL' && props[i].vals?.sulfur != null) {
          return props[i].vals.sulfur <= 0.55 ? 'LSFO' : 'HSFO';
        }
      }
      return null;
    };
    const classifyStreamGradeJs = (i) => {
      const sv = props[i].vals?.sulfur;
      if (sv != null && Number.isFinite(sv)) return sv > 0.55 ? 'HSFO' : 'LSFO';
      const txt = `${rawComps[i].grade || ''} ${rawComps[i].label || ''}`.toUpperCase();
      if (txt.includes('HSFO')) return 'HSFO';
      if (/LSFO|VLSFO|ULSFO|MGO|ULSD/.test(txt)) return 'LSFO';
      return null;
    };
    const targetGrade = classifyTargetGradeJs();
    const streamGrades = rawComps.map((_, i) => classifyStreamGradeJs(i));
    const hasRealPrice = rawComps.map((c) => (c.cost_per_bbl != null && c.cost_per_bbl !== '') || (pBasis === 'mt' && c.cost_per_mt != null && c.cost_per_mt !== ''));
    const anyRealPrice = hasRealPrice.some(Boolean);
    const baseObjMag = Math.max(1, ...cVec.map(Math.abs));
    const consSetG = new Set(p.conserve_indices || []);
    const burnSetG = new Set(p.burn_indices || []);
    if (p.grade_economics !== false && (targetGrade === 'LSFO' || targetGrade === 'HSFO')) {
      const maxPriced = cVec.reduce((m, v, i) => (hasRealPrice[i] ? Math.max(m, Math.abs(v)) : m), 0);
      for (let i = 0; i < n; i++) {
        if (rawComps[i].is_fixed || String(rawComps[i].source_kind || '').toUpperCase() === 'HEEL') continue;
        const sgL = streamGrades[i];
        if (!sgL) continue;
        if (targetGrade === 'HSFO' && sgL === 'LSFO') {
          if (objName === 'min_cost' || objName === 'max_margin') cVec[i] += hasRealPrice[i] ? 1e-3 : Math.max(20, maxPriced * 1.25);
          else if (objName === 'min_change') cVec[i] += 2.5;
          else if (objName === 'max_volume') cVec[i] += 1.15;
          else if (objName === 'min_volume') cVec[i] += 0.50;
          else if (objName === 'min_giveaway') cVec[i] += 0.35 * baseObjMag;
          else if (objName === 'stream_priority') { if (!burnSetG.has(i)) cVec[i] += 0.25 * baseObjMag; }
          else cVec[i] += 0.25 * baseObjMag;
        } else if (targetGrade === 'LSFO' && sgL === 'HSFO') {
          if (objName === 'min_cost' || objName === 'max_margin') cVec[i] -= hasRealPrice[i] ? 1e-3 : 15;
          else if (objName === 'min_change') cVec[i] -= 0.35;
          else if (objName === 'max_volume') cVec[i] -= 0.25;
          else if (objName === 'min_volume') cVec[i] -= 0.15;
          else if (objName === 'min_giveaway') cVec[i] -= 0.15 * baseObjMag;
          else if (objName === 'stream_priority') { if (!consSetG.has(i)) cVec[i] -= 0.20 * baseObjMag; }
          else cVec[i] -= 0.20 * baseObjMag;
        }
      }
    }
    const objMag = Math.max(1, ...cVec.map(Math.abs));
    const solveSub = (subB, allowHardRelax) => {
      const hardC = cons.filter((sc) => !sc.is_soft);
      const softC = cons.filter((sc) => sc.is_soft);
      const mS = softC.length;
      const mH = allowHardRelax ? hardC.length : 0;
      const nAux = 2 * n + mS + mH;
      const tieW = objName === 'min_change' ? 1 : 1e-5 * objMag;
      const dW = [];
      for (let i = 0; i < n; i++) {
        const cm = rawComps[i]._is_candidate ? 1.25 : 1;
        dW.push(tieW * cm, tieW * cm);
      }
      const pen = (sc, mult) => {
        const posW = sc.weights.filter((w) => w > 0);
        const wAvg = posW.length ? posW.reduce((a, b) => a + b, 0) / posW.length : 1;
        return (mult * objMag) / Math.max(1e-6, sc.tol_unit * sc.d_idx_d_unit * wAvg);
      };
      const softPens = softC.map((sc) => pen(sc, sc.is_aim ? 50 : 1e4));
      const cExt = [...cVec, ...dW, ...softPens, ...(allowHardRelax ? hardC.map((sc) => pen(sc, 1e7)) : [])];
      const aUb = [];
      const bUb = [];
      hardC.forEach((sc, hIdx) => {
        const aux = new Array(nAux).fill(0);
        if (allowHardRelax) aux[2 * n + mS + hIdx] = -1;
        aUb.push([...sc.coeffs, ...aux]);
        bUb.push(0);
      });
      softC.forEach((sc, sIdx) => {
        const aux = new Array(nAux).fill(0);
        aux[2 * n + sIdx] = -1;
        aUb.push([...sc.coeffs, ...aux]);
        bUb.push(0);
      });
      if (tExact == null) {
        if (loTot != null && loTot > 0) { aUb.push([...new Array(n).fill(-1), ...new Array(nAux).fill(0)]); bUb.push(-loTot); }
        if (hiTot != null) { aUb.push([...new Array(n).fill(1), ...new Array(nAux).fill(0)]); bUb.push(hiTot); }
      }
      const aEq = [];
      const bEq = [];
      if (tExact != null) { aEq.push([...new Array(n).fill(1), ...new Array(nAux).fill(0)]); bEq.push(tExact); }
      for (let i = 0; i < n; i++) {
        const r = new Array(n + nAux).fill(0);
        r[i] = 1; r[n + 2 * i] = -1; r[n + 2 * i + 1] = 1;
        aEq.push(r); bEq.push(curVols[i]);
      }
      const bLp = [...subB, ...Array.from({ length: nAux }, () => [0, null])];
      const res = solveJsLinearProgram(cExt, aUb, bUb, aEq, bEq, bLp);
      if (res.status !== 'optimal' || !res.x) return { status: res.status, x: null };
      const vols = res.x.slice(0, n).map((v) => Math.max(0, v));
      const hSlacks = allowHardRelax ? res.x.slice(3 * n + mS) : [];
      const primaryFun = objName === 'min_change'
        ? vols.reduce((s, v, i) => s + Math.abs(v - curVols[i]) + cVec[i] * v, 0)
        : vols.reduce((s, v, i) => s + cVec[i] * v, 0);
      return {
        status: allowHardRelax && hSlacks.some((s) => s > 1e-5) ? 'relaxed' : 'optimal',
        x: vols,
        lp_fun: res.fun,
        primary_fun: primaryFun,
        hard_cons: hardC,
        hard_slacks: hSlacks,
        soft_cons: softC,
        soft_slacks: res.x.slice(3 * n, 3 * n + mS),
        soft_pens: softPens,
        dual_ub: res.dual_ub || [],
        dual_hi: (res.dual_hi || []).slice(0, n),
        bounds_used: subB,
      };
    };

    const maxK = p.max_active_streams > 0 ? Number(p.max_active_streams) : null;
    const minIfUsed = Math.max(0, Number(p.min_active_bbl || 0));
    const optCands = rawComps.map((c, i) => [c, i]).filter(([c, i]) => c.source_kind !== 'HEEL' && !c.is_fixed && baseBounds[i][0] <= 1e-6).map(([, i]) => i);
    let bestSol = solveSub(baseBounds, false);
    if (bestSol.x && (maxK != null || minIfUsed > 1e-6)) {
      let incumbent = null;
      let nodes = 0;
      const bnb = (bCur, forcedOn) => {
        if (nodes++ > 180) return;
        const sol = solveSub(bCur, false);
        if (!sol.x) return;
        if (incumbent && sol.lp_fun >= incumbent.lp_fun - 1e-7) return;
        const actNh = sol.x.map((v, i) => [v, i]).filter(([v, i]) => rawComps[i].source_kind !== 'HEEL' && v > 1e-3).map(([, i]) => i);
        const violFl = optCands.filter((i) => !forcedOn.has(i) && sol.x[i] > 1e-3 && sol.x[i] < minIfUsed - 1e-3);
        if ((maxK == null || actNh.length <= maxK) && !violFl.length) { incumbent = sol; return; }
        const brI = violFl.length ? violFl[0] : optCands.find((i) => !forcedOn.has(i) && sol.x[i] > 1e-3);
        if (brI == null) return;
        const bOff = bCur.map((b, i) => (i === brI ? [0, 0] : b));
        bnb(bOff, forcedOn);
        if (bCur[brI][1] == null || bCur[brI][1] >= minIfUsed - 1e-6) {
          const bOn = bCur.map((b, i) => (i === brI ? [Math.max(b[0], Math.max(1, minIfUsed)), b[1]] : b));
          bnb(bOn, new Set([...forcedOn, brI]));
        }
      };
      bnb(baseBounds, new Set());
      bestSol = incumbent || { status: 'infeasible', x: null };
    }

    // Stream-parsimony & micro-sliver (<3%) consolidation pass (parity with Python engine)
    let streamsConsolidated = 0;
    const preferFewer = p.prefer_fewer_streams !== false;
    const sliverFrac = 0.03;
    if (bestSol.x && preferFewer && optCands.length >= 1) {
      const baseSol = bestSol;
      let curSol = bestSol;
      let curBounds = bestSol.bounds_used.map((b) => [...b]);
      const totRef = Math.max(1, baseSol.x.reduce((a, b) => a + b, 0));
      const hardLimMap = {};
      (baseSol.hard_cons || []).forEach((sc) => {
        if (sc.limit_val != null) hardLimMap[`${sc.prop_key}:${sc.bound_dir}`] = Number(sc.limit_val);
      });
      const activeOpt = (sol) => optCands.filter((i) => sol.x[i] > 1e-2);
      const sliverOpt = (sol) => {
        const tv = Math.max(1, sol.x.reduce((a, b) => a + b, 0));
        return optCands.filter((i) => sol.x[i] > 1e-2 && sol.x[i] / tv < sliverFrac);
      };
      const explSoftViol = (sol) => {
        const tv = Math.max(1, sol.x.reduce((a, b) => a + b, 0));
        let sumV = 0;
        (sol.soft_cons || []).forEach((sc, idx) => {
          if (sc.is_auto_buffer) return;
          const wTot = sc.weights.reduce((s, w, i) => s + w * sol.x[i], 0) || tv;
          sumV += (sol.soft_slacks[idx] || 0) / Math.max(1e-9, wTot * sc.d_idx_d_unit * sc.tol_unit);
        });
        return sumV;
      };
      const autoBufSlacks = (sol) => {
        const tv = Math.max(1, sol.x.reduce((a, b) => a + b, 0));
        const m = {};
        (sol.soft_cons || []).forEach((sc, idx) => {
          if (!sc.is_auto_buffer) return;
          const wTot = sc.weights.reduce((s, w, i) => s + w * sol.x[i], 0) || tv;
          const ssU = (sol.soft_slacks[idx] || 0) / Math.max(1e-9, wTot * sc.d_idx_d_unit);
          const kp = `${sc.prop_key}:${sc.bound_dir}`;
          const hLim = hardLimMap[kp];
          const bufW = (hLim != null && sc.limit_val != null) ? Math.abs(hLim - Number(sc.limit_val)) : sc.tol_unit;
          m[kp] = [ssU, bufW, sc.tol_unit];
        });
        return m;
      };
      const perBudget = (isSliv) => {
        if (objName === 'min_cost' || objName === 'max_margin') return (isSliv ? 0.20 : 0.05) * totRef;
        if (objName === 'max_volume' || objName === 'min_volume') return (isSliv ? 0.03 : 0.01) * totRef;
        if (objName === 'min_change') return (isSliv ? 0.06 : 0.02) * totRef;
        return (isSliv ? 0.04 : 0.015) * objMag * totRef;
      };
      const baseActCnt = activeOpt(baseSol).length;
      const baseExplSoft = explSoftViol(baseSol);
      const baseAutoBuf = autoBufSlacks(baseSol);
      let accumBudget = 0;

      for (let round = 0; round < optCands.length; round++) {
        const curAct = activeOpt(curSol);
        const curSliv = new Set(sliverOpt(curSol));
        if (!curAct.length || (curAct.length === 1 && !curSliv.size)) break;
        let bestCand = null;
        let bestTuple = null;
        let bestStepB = 0;
        for (const dropI of curAct) {
          const wasSliv = curSliv.has(dropI);
          const bTry = curBounds.map((b, i) => (i === dropI ? [0, 0] : b));
          const cand = solveSub(bTry, false);
          if (!cand.x || cand.status !== 'optimal') continue;
          if (maxK != null || minIfUsed > 1e-6) {
            const cActNh = cand.x.filter((v, i) => rawComps[i].source_kind !== 'HEEL' && v > 1e-3).length;
            if (maxK != null && cActNh > maxK) continue;
            if (optCands.some((j) => cand.x[j] > 1e-3 && cand.x[j] < minIfUsed - 1e-3)) continue;
          }
          const cAct = activeOpt(cand);
          const cSliv = sliverOpt(cand);
          const strictlyFewer = cAct.length < curAct.length;
          const cleanerSwap = cAct.length === curAct.length && wasSliv && cSliv.length < curSliv.size;
          if (!strictlyFewer && !cleanerSwap) continue;
          if (explSoftViol(cand) > baseExplSoft + 1e-3) continue;
          const cAuto = autoBufSlacks(cand);
          let bufOk = true;
          for (const [kp, [cSs, bufW, tolU]] of Object.entries(cAuto)) {
            const bSs = (baseAutoBuf[kp] && baseAutoBuf[kp][0]) || 0;
            const maxEx = wasSliv ? 0.5 * bufW : Math.max(1e-4, 0.02 * tolU);
            if (cSs > bSs + maxEx + 1e-6) { bufOk = false; break; }
          }
          if (!bufOk) continue;
          const nDrop = Math.max(0, curAct.length - cAct.length);
          let stepB = perBudget(wasSliv);
          if (nDrop > 1) stepB += (nDrop - 1) * perBudget(false);
          if (cand.primary_fun > baseSol.primary_fun + accumBudget + stepB + 1e-6) continue;
          const tup = [wasSliv ? 0 : 1, cSliv.length, cAct.length, cand.primary_fun];
          const isBetter = !bestTuple || tup.some((v, idx) => {
            if (idx > 0 && tup.slice(0, idx).some((pv, pi) => pv !== bestTuple[pi])) return false;
            return v < bestTuple[idx];
          });
          if (isBetter) { bestTuple = tup; bestCand = cand; bestStepB = stepB; }
        }
        if (!bestCand) break;
        curSol = bestCand;
        curBounds = bestCand.bounds_used.map((b) => [...b]);
        accumBudget += bestStepB;
      }
      streamsConsolidated = Math.max(0, baseActCnt - activeOpt(curSol).length);
      bestSol = curSol;
    }

    let relaxed = false;
    const violated = [];
    if (!bestSol.x) {
      bestSol = solveSub(baseBounds, true);
      if (!bestSol.x) throw new Error('Volume bounds conflict with target blend size (check pinned streams & tank safe fill)');
      relaxed = true;
      bestSol.hard_cons.forEach((sc, i) => {
        if (bestSol.hard_slacks[i] > 1e-4) violated.push(`${sc.label} (${sc.limit})`);
      });
    }

    const solVols = [...bestSol.x];
    if (p.whole_railcars !== false && !relaxed) {
      rawComps.forEach((c, i) => {
        if (!c.is_fixed && (c.source_kind === 'RAIL' || String(c.input_unit || '').toUpperCase() === 'CARS') && solVols[i] > 0) {
          const lot = Number(c.bbl_per_unit || 550);
          solVols[i] = Math.round(solVols[i] / lot) * lot;
        }
      });
    }

    const outComps = [];
    const addedTanks = [];
    const totS = solVols.reduce((a, b) => a + b, 0) || 1;
    rawComps.forEach((orig, i) => {
      const v = Math.round(solVols[i] * 100) / 100;
      if (orig._is_candidate && v <= 1e-2) return;
      const mc = cloneObj(orig);
      delete mc._is_candidate;
      mc.volume_bbl = v;
      const u = String(mc.input_unit || 'BBL').toUpperCase();
      if (u === 'CARS') mc.input_qty = Math.round((v / Number(mc.bbl_per_unit || 550)) * 100) / 100;
      else if (u === 'KB') mc.input_qty = Math.round((v / 1000) * 1000) / 1000;
      else if (u === 'MT') mc.input_qty = Math.round((v / jsBblPerMt(props[i].api)) * 100) / 100;
      else if (u === 'PCT') mc.input_qty = Math.round(((100 * v) / totS) * 100) / 100;
      else { mc.input_unit = 'BBL'; mc.input_qty = v; }
      if (orig._is_candidate && orig.tank_id) addedTanks.push(orig.tank_id);
      outComps.push(mc);
    });

    const bottlenecks = [];
    const binding = [];
    const boundSeen = new Set();
    bestSol.hard_cons.forEach((sc, idxC) => {
      const wTot = sc.weights.reduce((s, w, i) => s + w * solVols[i], 0) || totS;
      const lhsN = sc.coeffs.reduce((s, ci, i) => s + ci * solVols[i], 0) / Math.max(1, wTot * sc.d_idx_d_unit);
      if (Math.abs(lhsN) <= Math.max(1e-3, sc.tol_unit * 0.05)) {
        binding.push(sc.label);
        boundSeen.add(`${sc.prop_key}:${sc.bound_dir}`);
        const dVal = bestSol.dual_ub[idxC] || 0;
        const deltaObj = dVal * wTot * sc.d_idx_d_unit * sc.step_unit;
        const shadow = anyRealPrice && (objName === 'min_cost' || objName === 'max_margin') && deltaObj / totS >= 0.005
          ? `$${(deltaObj / totS).toFixed(2)}/bbl per ${sc.step_label}`
          : null;
        bottlenecks.push({ kind: 'spec', label: sc.label, limit: sc.limit, shadow });
      }
    });
    const softMissed = [];
    const bufferFlexed = [];
    bestSol.soft_cons.forEach((sc, sIdx) => {
      const ss = bestSol.soft_slacks[sIdx] || 0;
      const wTot = sc.weights.reduce((s, w, i) => s + w * solVols[i], 0) || totS;
      const ssUnits = ss / Math.max(1e-9, wTot * sc.d_idx_d_unit);
      if (ssUnits > Math.max(1e-4, sc.tol_unit * 0.01)) {
        if (sc.is_auto_buffer && sc.hard_limit_str) {
          const bf = `${sc.prop_label} (aim ${sc.aim_limit_str}, hard ${sc.hard_limit_str})`;
          bufferFlexed.push(bf);
          softMissed.push(`Buffer flexed: ${bf}`);
        } else {
          softMissed.push(`${sc.label} (${sc.limit})`);
        }
        return;
      }
      const lhsN = sc.coeffs.reduce((s, ci, i) => s + ci * solVols[i], 0) / Math.max(1, wTot * sc.d_idx_d_unit);
      if (Math.abs(lhsN) <= Math.max(1e-3, sc.tol_unit * 0.05) && !boundSeen.has(`${sc.prop_key}:${sc.bound_dir}`)) {
        binding.push(sc.label);
        boundSeen.add(`${sc.prop_key}:${sc.bound_dir}`);
        const ubRow = bestSol.hard_cons.length + sIdx;
        const dVal = bestSol.dual_ub[ubRow] || 0;
        const sPen = (bestSol.soft_pens && bestSol.soft_pens[sIdx]) || Infinity;
        const deltaObj = dVal < sPen * 0.5 ? dVal * wTot * sc.d_idx_d_unit * sc.step_unit : 0;
        const shadow = anyRealPrice && (objName === 'min_cost' || objName === 'max_margin') && deltaObj / totS >= 0.005
          ? `$${(deltaObj / totS).toFixed(2)}/bbl per ${sc.step_label}`
          : null;
        bottlenecks.push({ kind: 'spec', label: sc.label, limit: sc.limit, shadow });
      }
    });
    const activeNonHeelFinal = solVols.filter((v, i) => rawComps[i].source_kind !== 'HEEL' && v > 1e-2).length;
    const hsfoInLsfoBbl = Math.round(solVols.reduce((s, v, i) => (targetGrade === 'LSFO' && streamGrades[i] === 'HSFO' && rawComps[i].source_kind !== 'HEEL' && v > 1e-2 ? s + v : s), 0));
    const lsfoInHsfoBbl = Math.round(solVols.reduce((s, v, i) => (targetGrade === 'HSFO' && streamGrades[i] === 'LSFO' && rawComps[i].source_kind !== 'HEEL' && v > 1e-2 ? s + v : s), 0));
    const labTargets = Object.keys({ ...sedimentTargets(effLimits), ...sedimentTargets(p.spec_aims) });
    if (viscTarget && !(viscosityAtVolumes(rawComps, props.map(x => x.viscosity_source), cfg, (_, i) => solVols[i]).coverage_volume_pct >= 99.999999)) labTargets.push('visc50');
    return {
      status: relaxed ? 'relaxed' : labTargets.length ? 'unverified' : 'optimal',
      solver_status: relaxed ? 'relaxed' : 'optimal',
      unverified_specs: labTargets,
      objective: objName,
      volume_mode: vmode,
      headroom_pct: pHeadroom,
      effective_aims: effAims,
      buffer_flexed: bufferFlexed,
      active_streams: activeNonHeelFinal,
      streams_consolidated: streamsConsolidated,
      target_grade: targetGrade,
      hsfo_in_lsfo_bbl: hsfoInLsfoBbl,
      lsfo_in_hsfo_bbl: lsfoInHsfoBbl,
      violated_specs: violated,
      soft_missed: softMissed,
      binding_specs: binding,
      bottlenecks,
      missing_cost_streams: missingCostStreams,
      added_tanks: addedTanks,
      components: outComps,
      total_bbl: Math.round(totS),
    };
  };

  const main = runSingle(payload.objective || 'min_change');
  const alternatives = [];
  const sigOf = (list) => Object.fromEntries(list.flatMap((c, i) => c.volume_bbl > 1 ? [[recipeStreamKey(c, i), c.volume_bbl]] : []));
  const seen = [sigOf(main.components)];
  const sisters = [
    ['Closest to Current', 'min_change', {}],
    ['Lowest Cost', 'min_cost', {}],
    ['Max Sulfur (Min Giveaway)', 'min_giveaway', { giveaway_spec: 'sulfur' }],
    ['Max Modeled Volume', 'max_volume', { volume_mode: 'free', target_total_bbl: null }],
  ];
  for (const [lbl, sObj, ov] of sisters) {
    if (sObj === main.objective || alternatives.length >= 3) continue;
    try {
      const alt = runSingle(sObj, ov);
      if (alt.solver_status !== 'optimal') continue;
      const aSig = sigOf(alt.components);
      const keys = new Set([...Object.keys(aSig), ...seen.flatMap(Object.keys)]);
      const distinct = seen.every((ps) => [...keys].some((k) => Math.abs((aSig[k] || 0) - (ps[k] || 0)) >= 150));
      if (!distinct) continue;
      seen.push(aSig);
      alternatives.push({ label: lbl, status: alt.status, unverified_specs: alt.unverified_specs, objective: sObj, volume_mode: alt.volume_mode, total_bbl: alt.total_bbl, components: alt.components, added_tanks: alt.added_tanks, binding_specs: alt.binding_specs, bottlenecks: alt.bottlenecks });
    } catch { /* ignore infeasible sister */ }
  }
  return { ...main, alternatives };
}

function cleanEconSlidersJs(raw = optUi.econSliders) {
  if (!raw || typeof raw !== 'object') return {};
  const out = {};
  for (const k of ['api_basis', 'api_slider_per_deg', 'flash_basis_f', 'flash_discount_per_f']) {
    if (raw[k] != null && raw[k] !== '' && Number.isFinite(Number(raw[k]))) out[k] = Number(raw[k]);
  }
  if (raw.api_slider_mode === 'penalty_only' || raw.api_slider_mode === 'two_sided') out.api_slider_mode = raw.api_slider_mode;
  return out;
}

function countActiveOptRules() {
  let n = 0;
  if (optUi.allowCandidateTanks) n++;
  if (optUi.maxActiveStreams > 0) n++;
  if (Number(optUi.minActiveBbl || 0) > 0) n++;
  if (optUi.forbidH2sScavenger) n++;
  if (optUi.deliveryTempF != null && Number(optUi.deliveryTempF) > 0) n++;
  const es = cleanEconSlidersJs();
  if ((es.api_basis != null && es.api_slider_per_deg) || (es.flash_basis_f != null && es.flash_discount_per_f)) n++;
  if (optUi.missingSpecPolicy !== 'inherit') n++;
  if ((optUi.softSpecs || []).length > 0) n++;
  const aimsN = Object.values(optUi.specAims || {}).filter((b) => b && (b.min != null || b.max != null)).length;
  n += aimsN;
  return n;
}

function recipeStreamKey(c, index) {
  return JSON.stringify([c.source_kind, c.id ?? null, c.tank_id ?? null, c.delivery_unit_id ?? null, c.source_blend_id ?? null,
    c.source_lot ?? null, c.source_ref ?? null, c.source_forecast_id ?? null, c.coa_id ?? null, c.id || c.tank_id ? null : index]);
}

function computeRecipeDeltas(beforeComps, afterComps) {
  const beforeMap = new Map();
  beforeComps.forEach((c, idx) => {
    const k = recipeStreamKey(c, idx);
    beforeMap.set(k, { label: c.label || c.tank_id || `Stream ${idx + 1}`, bbl: Number(c.volume_bbl || 0) });
  });
  const deltas = [];
  const seenKeys = new Set();
  afterComps.forEach((c, idx) => {
    const k = recipeStreamKey(c, idx);
    seenKeys.add(k);
    const prev = beforeMap.get(k);
    const afterBbl = Math.round(Number(c.volume_bbl || 0));
    const prevBbl = prev ? Math.round(prev.bbl) : 0;
    const diff = afterBbl - prevBbl;
    if (Math.abs(diff) >= 1) {
      deltas.push({ label: c.label || c.tank_id || `Stream ${idx + 1}`, before: prevBbl, after: afterBbl, diff, isNew: !prev });
    }
  });
  for (const [k, prev] of beforeMap.entries()) {
    if (!seenKeys.has(k) && Math.round(prev.bbl) >= 1) {
      deltas.push({ label: prev.label, before: Math.round(prev.bbl), after: 0, diff: -Math.round(prev.bbl), isRemoved: true });
    }
  }
  return deltas;
}

async function applySolvedComponentsToDraft(solvedComps, { snapshotLabel = 'Optimize', newVolumeMode = optUi.volumeMode } = {}) {
  const beforeSnap = rememberRecipe(snapshotLabel);

  draft.components = cloneObj(solvedComps).map((c) => {
    if (c.source_kind === 'HEEL' && !c.is_fixed) c._heelBasis = 'custom';
    ensureBaseSpecs(c);
    return c;
  });
  const solvedTot = draft.components.reduce((s, c) => s + (Number(c.volume_bbl) || 0), 0);
  if (newVolumeMode !== 'exact' && draft.target_total_bbl && solvedTot > 0) {
    draft.target_total_bbl = solvedTot;
    draft._target_unit = 'BBL';
    draft._target_qty = solvedTot;
  }
  draft.components.forEach((c, i) => {
    const old = beforeSnap[i];
    if (old && recipeStreamKey(old, i) === recipeStreamKey(c, i) && Math.abs(physicalBbl(old) - c.volume_bbl) < .005) {
      c.input_unit = old.input_unit;
      c.input_qty = old.input_qty;
    }
  });
  fixStreamPairIndices();
  renderStudioSetup();
  renderStudioStreams();
  renderStudioAssumptions();
  await runEvaluate();
  return computeRecipeDeltas(beforeSnap, draft.components);
}

function rememberRecipe(label) {
  const components = cloneObj(draft.components);
  optUi.undoStack.push({ label, components, target_total_bbl: draft.target_total_bbl,
    target_qty: draft._target_qty, target_unit: draft._target_unit });
  if (optUi.undoStack.length > 12) optUi.undoStack.shift();
  return components;
}

async function undoLastOptimize() {
  const snap = optUi.undoStack.pop();
  if (!snap) return;
  draft.components = snap.components;
  draft.target_total_bbl = snap.target_total_bbl;
  draft._target_qty = snap.target_qty;
  draft._target_unit = snap.target_unit;
  if (!optUi.undoStack.length) optUi.lastResult = null;
  fixStreamPairIndices();
  renderStudioSetup();
  renderStudioStreams();
  renderStudioAssumptions();
  await runEvaluate();
  toast('Reverted to previous blend recipe');
}

async function runOptimize() {
  if (!draft.components.length && !optUi.allowCandidateTanks) {
    toast('Add streams or enable "Shop Candidate Shore Tanks" in Rules first', { kind: 'warn' });
    return;
  }
  const limits = resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits);
  const labTargets = Object.keys({ ...sedimentTargets(limits, evalRes?.profile, evalRes?.evaluation), ...sedimentTargets(optUi.specAims) });
  const hasTargets = Object.entries(limits).some(([k, b]) => !isSedimentAssay(k) && b && (b.min != null || b.max != null)) || (draft.spec_profile && draft.spec_profile !== 'CUSTOM');
  if (!hasTargets && !['min_cost', 'max_margin', 'max_volume', 'min_volume', 'stream_priority', 'custom_weights'].includes(optUi.objective)) {
    toast('Enter a modeled target or choose an economic / volume objective. Sediment limits require a lab test.', { kind: 'warn' });
    return;
  }

  optUi.busy = true;
  renderStudioStreams();
  const recipe = draft, quantities = quantityStateKey();

  const payload = {
    blend_mode: draft.blend_mode,
    target_date: draft.target_date,
    receiving_tank_id: draft.receiving_tank_id || null,
    movement_id: draft.movement_id || null,
    spec_profile: draft.spec_profile || 'CUSTOM',
    custom_limits: draft.custom_limits || {},
    model_config: draft.model_config || DEFAULT_ASSUMPTIONS,
    // The LP's target can be free/ranged (and different for each alternative).
    // Resolve on the *recipe's* basis before branching into solves.
    components: draft.components.map(c => {
      const bbl = physicalBbl(c);
      const unit = railLot(c) && c.source_kind !== 'RAIL' ? 'CARS' : 'BBL';
      return { ...componentPayload(c), volume_bbl: bbl, input_unit: unit, input_qty: bbl / quantityFactor(c, unit) };
    }),
    objective: optUi.objective,
    volume_mode: optUi.volumeMode,
    target_total_bbl: optUi.volumeMode === 'exact' ? draft.target_total_bbl : null,
    min_total_bbl: optUi.volumeMode === 'range' ? optUi.minTotalBbl : null,
    max_total_bbl: optUi.volumeMode === 'range' ? optUi.maxTotalBbl : null,
    price_basis: optUi.priceBasis,
    sell_price_per_bbl: draft.sell_price_per_bbl,
    sell_price_per_mt: optUi.sellPricePerMt,
    unpriced_mode: 'zero',
    conserve_indices: optUi.conserveIndices,
    burn_indices: optUi.burnIndices,
    custom_weights: optUi.customWeights,
    giveaway_spec: optUi.giveawaySpec,
    headroom_pct: clampHeadroomPct(optUi.headroomPct),
    allow_candidate_tanks: optUi.allowCandidateTanks,
    excluded_tank_ids: optUi.excludedTankIds,
    max_active_streams: optUi.maxActiveStreams,
    min_active_bbl: optUi.minActiveBbl,
    prefer_fewer_streams: optUi.preferFewerStreams,
    grade_economics: optUi.gradeEconomics,
    forbid_h2s_scavenger: optUi.forbidH2sScavenger,
    delivery_temp_f: optUi.deliveryTempF,
    econ_sliders: cleanEconSlidersJs(optUi.econSliders),
    whole_railcars: optUi.wholeRailcars,
    missing_spec_policy: optUi.missingSpecPolicy,
    spec_aims: optUi.specAims,
    soft_specs: optUi.softSpecs,
    include_alternatives: true,
  };

  try {
    let apiRes = null;
    try {
      const r = await post('/charybdis/calc/optimize', payload);
      if (r?.engine_version === 2 && (!labTargets.length || r.evaluation_result?.sediment_evidence)) apiRes = r;
    } catch (apiErr) {
      // If server returned a 422 validation error from v2 engine, surface it directly
      if (apiErr?.message && /Pinned|short of|exceeds|Target Volume|sediment/i.test(apiErr.message)) {
        throw apiErr;
      }
    }

    if (recipe !== draft || quantities !== quantityStateKey() || editingQuantity()) {
      optUi.busy = false;
      if (editingQuantity()) quietRefreshPending = true;
      else renderStudioStreams();
      toast('Recipe changed while optimizing; the new entries were kept.', { kind: 'info' });
      return;
    }
    let solvedComps;
    let resMeta;
    if (apiRes) {
      solvedComps = apiRes.evaluation_result?.components
        ? restoreRecipeSources(apiRes.evaluation_result.components, payload.components) : payload.components;
      resMeta = apiRes;
    } else {
      const localRes = solveClientOptimize(payload);
      solvedComps = localRes.components;
      resMeta = localRes;
    }

    optUi.busy = false;
    const deltas = await applySolvedComponentsToDraft(solvedComps, {
      snapshotLabel: optUi.objective,
      newVolumeMode: resMeta.volume_mode || optUi.volumeMode,
    });

    // Check targeted spec coverage warnings on solved evaluation
    const covWarns = [];
    const covObj = evalRes?.coverage || {};
    for (const [k, b] of Object.entries(limits)) {
      if (!isSedimentAssay(k) && b && (b.min != null || b.max != null) && covObj[k] != null && covObj[k] < 99.5) {
        covWarns.push(`${k.toUpperCase()} (${Math.round(covObj[k])}% vol reported)`);
      }
    }

    optUi.lastResult = {
      status: resMeta.status,
      objective: resMeta.objective,
      headroom_pct: resMeta.headroom_pct ?? clampHeadroomPct(optUi.headroomPct),
      effective_aims: resMeta.effective_aims || {},
      buffer_flexed: resMeta.buffer_flexed || [],
      active_streams: resMeta.active_streams,
      streams_consolidated: resMeta.streams_consolidated || 0,
      target_grade: resMeta.target_grade || null,
      hsfo_in_lsfo_bbl: Number(resMeta.hsfo_in_lsfo_bbl || 0),
      lsfo_in_hsfo_bbl: Number(resMeta.lsfo_in_hsfo_bbl || 0),
      message: resMeta.message,
      deltas,
      bottlenecks: resMeta.bottlenecks || [],
      violated_specs: resMeta.violated_specs || [],
      soft_missed: resMeta.soft_missed || [],
      missing_cost_streams: resMeta.missing_cost_streams || [],
      added_tanks: resMeta.added_tanks || [],
      coverage_warnings: covWarns,
      labTargets: [...new Set([...labTargets, ...(resMeta.unverified_specs || [])])],
      alternatives: resMeta.alternatives || [],
    };
    if (editingQuantity()) quietRefreshPending = true;
    else renderStudioStreams();

    if (resMeta.status === 'relaxed') {
      toast('Target specs conflict with current stream locks/caps — applied closest achievable recipe', { kind: 'warn' });
    } else {
      toast(`Optimized modeled targets (${fmtNum(evalRes?.total_bbl || 0)} bbl)${optimizerVerification(optUi.lastResult).qualifier}`);
    }
  } catch (err) {
    optUi.busy = false;
    if (editingQuantity()) quietRefreshPending = true;
    else renderStudioStreams();
    toast(err.message || 'Optimization failed', { kind: 'warn' });
  }
}

export function optimizerVerification(res, fallback = []) {
  const keys = [...new Set([...(res?.unverified_specs || []), ...(res?.labTargets || []), ...fallback])].filter(isSedimentAssay);
  const unverified = res?.status === 'unverified' || keys.length > 0;
  return { keys, unverified, qualifier: unverified ? ' · sediment unverified' : '' };
}

function renderOptimizerBlock() {
  const tanks = ctx?.tanks || [];
  const tgtVol = draft.target_total_bbl && draft.target_total_bbl > 0 ? Number(draft.target_total_bbl) : null;
  const curSum = Math.round(draft.components.reduce((s, c) => s + (Number(c.volume_bbl) || 0), 0));
  const rulesCnt = countActiveOptRules();

  const objChoices = [
    ['min_change', 'Closest to Current (Fix Specs)'],
    ['min_cost', 'Minimize Cost ($)'],
    ['max_margin', 'Maximize Profit ($)'],
    ['stream_priority', 'Conserve / Burn Stream…'],
    ['max_volume', 'Max Modeled Volume'],
    ['min_volume', 'Min Blend-Off Volume'],
    ['min_giveaway', 'Minimize Spec Giveaway…'],
    ['custom_weights', 'Custom Stream Weights…'],
  ];

  const volChoices = [
    ['exact', tgtVol ? `Exact Target (${fmtNum(tgtVol)} bbl)` : `Hold Current Total (${fmtNum(curSum)} bbl)`],
    ['range', 'Window (Min–Max bbl)'],
    ['free', 'Free / Uncapped'],
  ];

  // Context-specific inline sub-controls so only relevant knobs appear
  let subBar = null;
  if (optUi.objective === 'min_cost' || optUi.objective === 'max_margin') {
    const unpricedN = draft.components.filter((c) => !c.is_fixed && c.source_kind !== 'HEEL' && (c.cost_per_bbl == null || c.cost_per_bbl === '')).length;
    subBar = h('div', { class: 'chy-opt-subrow' },
      h('span', { class: 'small muted' }, 'Price basis:'),
      h('div', { class: 'chy-unit-seg' },
        [['bbl', '$/bbl'], ['mt', '$/MT']].map(([id, lbl]) =>
          h('button', {
            type: 'button',
            class: `chy-useg-btn ${optUi.priceBasis === id ? 'active' : ''}`,
            onclick: () => { optUi.priceBasis = id; renderStudioStreams(); },
          }, lbl))),
      optUi.objective === 'max_margin' && optUi.priceBasis === 'mt'
        ? h('label', { class: 'chy-inline-pair' }, 'Sell $/MT',
            h('input', {
              type: 'text',
              class: 'num chy-cost-inp',
              value: optUi.sellPricePerMt ?? '',
              placeholder: '$/MT',
              oninput: (e) => {
                const n = parseNumber(e.target.value);
                optUi.sellPricePerMt = Number.isFinite(n) ? n : null;
              },
            }))
        : null,
      unpricedN > 0
        ? h('span', { class: 'chy-cov-badge', title: 'Enter $/bbl on stream cards below for true cost optimization (unpriced streams default to $0, never hidden proxy prices)' },
            `⚠ ${unpricedN} unpriced stream${unpricedN > 1 ? 's' : ''} ($0)`)
        : h('span', { class: 'small muted' }, 'All variable streams priced'));
  } else if (optUi.objective === 'stream_priority') {
    const nonHeel = draft.components.map((c, i) => [c, i]).filter(([c]) => c.source_kind !== 'HEEL');
    subBar = h('div', { class: 'chy-opt-subrow' },
      h('span', { class: 'small muted' }, 'Click stream to cycle (Neutral → ▼ Conserve → ▲ Burn):'),
      nonHeel.length
        ? nonHeel.map(([c, idx]) => {
            const isCons = optUi.conserveIndices.includes(idx);
            const isBurn = optUi.burnIndices.includes(idx);
            const stCls = isCons ? 'conserve' : (isBurn ? 'burn' : '');
            const prefix = isCons ? '▼ Conserve: ' : (isBurn ? '▲ Burn: ' : '');
            return h('button', {
              type: 'button',
              class: `chy-prio-chip ${stCls}`,
              onclick: () => {
                optUi.conserveIndices = optUi.conserveIndices.filter((x) => x !== idx);
                optUi.burnIndices = optUi.burnIndices.filter((x) => x !== idx);
                if (!isCons && !isBurn) optUi.conserveIndices.push(idx);
                else if (isCons) optUi.burnIndices.push(idx);
                renderStudioStreams();
              },
            }, `${prefix}${c.label || `Stream ${idx + 1}`}`);
          })
        : h('span', { class: 'small muted' }, 'Add streams below first'));
  } else if (optUi.objective === 'min_giveaway') {
    const specOpts = [
      ['sulfur', 'Sulfur'],
      ['visc50', 'Viscosity @ 50°C'],
      ['api', 'API Gravity'],
      ['density', 'Density @ 15°C'],
      ['pour', 'Pour Point'],
      ['flash', 'Flash Point'],
      ['alsi', 'Al + Si'],
    ];
    const gKey = optUi.giveawaySpec || 'sulfur';
    const limits = resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits);
    const gHard = limits[gKey];
    const gEffAims = computeHeadroomAimsJs(limits, optUi.headroomPct, optUi.specAims);
    const gAim = gEffAims?.[gKey];
    const curBufP = clampHeadroomPct(optUi.headroomPct);
    let gTargetHint = null;
    if (gHard && (gHard.max != null || gHard.min != null)) {
      const bdir = gHard.max != null ? 'max' : 'min';
      const op = bdir === 'max' ? '≤' : '≥';
      const hardV = gHard[bdir];
      const aimV = gAim?.[bdir];
      gTargetHint = aimV != null && Math.abs(Number(aimV) - Number(hardV)) > 1e-9
        ? h('span', { class: 'chy-buf-badge active' }, `→ aims for ${op} ${aimV} (hard ${op} ${hardV})`)
        : h('span', { class: 'small muted' }, `→ rides hard limit ${op} ${hardV}`);
    }
    subBar = h('div', { class: 'chy-opt-subrow' },
      h('span', { class: 'small muted' },
        curBufP > 0
          ? `Push spec up to ${curBufP}% buffered target (minimize giveaway on):`
          : 'Push spec up to hard limit (minimize giveaway on):'),
      h('select', {
        class: 'chy-opt-sel-sm',
        onchange: (e) => { optUi.giveawaySpec = e.target.value; renderStudioStreams(); },
      }, options(specOpts, optUi.giveawaySpec)),
      gTargetHint);
  } else if (optUi.objective === 'custom_weights') {
    subBar = h('div', { class: 'chy-opt-subrow' },
      h('span', { class: 'small muted', title: 'Positive weight penalizes usage (conserve); negative weight rewards usage (burn)' }, 'Per-bbl weights (+min / −max):'),
      draft.components.map((c, idx) =>
        h('label', { class: 'chy-inline-pair' },
          (c.label || `S${idx + 1}`).slice(0, 14),
          h('input', {
            type: 'text',
            class: 'num chy-cost-inp',
            value: optUi.customWeights[idx] ?? 0,
            oninput: (e) => {
              const n = parseNumber(e.target.value);
              optUi.customWeights[idx] = Number.isFinite(n) ? n : 0;
            },
          }))),
      h('button', {
        type: 'button',
        class: 'btn xs',
        onclick: () => {
          optUi.customWeights = draft.components.map((c) => Number(c.cost_per_bbl || 0));
          renderStudioStreams();
        },
      }, 'Copy $/bbl'));
  }

  // Range inputs when Volume Mode === 'range'
  const rangeRow = optUi.volumeMode === 'range'
    ? h('div', { class: 'chy-opt-subrow' },
        h('span', { class: 'small muted' }, 'Total blend window:'),
        h('label', { class: 'chy-inline-pair' }, 'Min bbl',
          h('input', {
            type: 'text',
            class: 'num chy-bound-inp',
            value: optUi.minTotalBbl ?? '',
            placeholder: '0',
            oninput: (e) => {
              const n = parseNumber(e.target.value);
              optUi.minTotalBbl = Number.isFinite(n) && n >= 0 ? n : null;
            },
          })),
        h('label', { class: 'chy-inline-pair' }, 'Max bbl',
          h('input', {
            type: 'text',
            class: 'num chy-bound-inp',
            value: optUi.maxTotalBbl ?? '',
            placeholder: 'safe fill',
            oninput: (e) => {
              const n = parseNumber(e.target.value);
              optUi.maxTotalBbl = Number.isFinite(n) && n > 0 ? n : null;
            },
          })),
        (tgtVol || curSum > 0)
          ? [5, 10].map((pct) =>
              h('button', {
                type: 'button',
                class: 'chy-preset-btn',
                title: `Set ±${pct}% cargo operational tolerance around ${fmtNum(tgtVol || curSum)} bbl`,
                onclick: () => {
                  const base = tgtVol || curSum;
                  optUi.minTotalBbl = Math.round(base * (1 - pct / 100));
                  optUi.maxTotalBbl = Math.round(base * (1 + pct / 100));
                  renderStudioStreams();
                },
              }, `±${pct}%`))
          : null)
    : null;

  // Expandable Rules & Cushions Drawer
  const currentLimits = resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits);
  const targetedKeys = Object.entries(currentLimits).filter(([, b]) => b && (b.min != null || b.max != null));
  const rulesDrawer = optUi.rulesOpen
    ? h('div', { class: 'chy-opt-rules' },
        h('div', { class: 'chy-opt-rules-col' },
          h('div', { class: 'chy-opt-rules-hdr' }, 'Pool & Transfer Logistics'),
          h('label', { class: 'chy-opt-chk' },
            h('input', {
              type: 'checkbox',
              checked: !!optUi.allowCandidateTanks,
              onchange: (e) => { optUi.allowCandidateTanks = e.target.checked; renderStudioStreams(); },
            }),
            'Shop Candidate Shore Tanks (auto-select best tanks)'),
          optUi.allowCandidateTanks
            ? h('div', { class: 'chy-opt-pool-chips' },
                tanks.filter((t) => !!t.coa).map((t) => {
                  const isRecv = draft.blend_mode === 'in_tank' && draft.receiving_tank_id === t.id;
                  const excl = optUi.excludedTankIds.includes(t.id);
                  return h('button', {
                    type: 'button',
                    class: `chy-prio-chip ${isRecv ? 'muted' : (!excl ? 'conserve' : '')}`,
                    disabled: isRecv,
                    title: isRecv
                      ? `Tank ${t.id} is the active Receiving Tank (represented by Heel)`
                      : (excl ? `Excluded from solver pool — click to include Tank ${t.id}` : `Eligible candidate (${fmtNum(tankDrainCap(t))} bbl drainable) — click to exclude`),
                    onclick: () => {
                      if (excl) optUi.excludedTankIds = optUi.excludedTankIds.filter((x) => x !== t.id);
                      else optUi.excludedTankIds = [...optUi.excludedTankIds, t.id];
                      renderStudioStreams();
                    },
                  }, `${isRecv ? 'Recv ' : (!excl ? '✓ ' : '✕ ')}${t.id}`);
                }))
            : null,
          h('div', { class: 'chy-opt-kv-row' },
            h('span', { class: 'small' }, 'Max active streams:'),
            h('div', { class: 'chy-unit-seg' },
              [[null, 'Any'], [2, '≤ 2'], [3, '≤ 3'], [4, '≤ 4']].map(([val, lbl]) =>
                h('button', {
                  type: 'button',
                  class: `chy-useg-btn ${optUi.maxActiveStreams === val ? 'active' : ''}`,
                  onclick: () => { optUi.maxActiveStreams = val; renderStudioStreams(); },
                }, lbl)))),
          h('div', { class: 'chy-opt-kv-row' },
            h('span', { class: 'small', title: 'Semi-continuous operational floor: every unlocked stream is either 0 bbl OR at least this volume' }, 'Min transfer if used:'),
            h('input', {
              type: 'text',
              class: 'num chy-bound-inp',
              value: optUi.minActiveBbl || '',
              placeholder: '0 bbl',
              oninput: (e) => {
                const n = parseNumber(e.target.value);
                optUi.minActiveBbl = Number.isFinite(n) && n >= 0 ? n : 0;
              },
            }),
            [0, 1000, 2000, 5000].map((v) =>
              h('button', {
                type: 'button',
                class: 'chy-preset-btn',
                onclick: () => { optUi.minActiveBbl = v; renderStudioStreams(); },
              }, v === 0 ? '0' : `${v / 1000}k`))),
          h('label', { class: 'chy-opt-chk' },
            h('input', {
              type: 'checkbox',
              checked: !!optUi.preferFewerStreams,
              onchange: (e) => { optUi.preferFewerStreams = e.target.checked; renderStudioStreams(); },
            }),
            'Prefer fewer streams (consolidate redundant tanks & <3% slivers)'),
          h('label', { class: 'chy-opt-chk' },
            h('input', {
              type: 'checkbox',
              checked: !!optUi.gradeEconomics,
              onchange: (e) => { optUi.gradeEconomics = e.target.checked; renderStudioStreams(); },
            }),
            'Prefer HSFO → LSFO upgrade & avoid LSFO → HSFO downgrade'),
          h('label', { class: 'chy-opt-chk' },
            h('input', {
              type: 'checkbox',
              checked: !!optUi.wholeRailcars,
              onchange: (e) => { optUi.wholeRailcars = e.target.checked; scheduleEvaluate(); },
            }),
            'Discrete whole railcars (re-solves continuous tanks around integer cars)'),
          h('div', { class: 'chy-opt-rules-hdr', style: { marginTop: '8px' } }, 'Operational Guards & Economic Sliders'),
          h('label', { class: 'chy-opt-chk' },
            h('input', {
              type: 'checkbox',
              checked: !!optUi.forbidH2sScavenger,
              onchange: (e) => { optUi.forbidH2sScavenger = e.target.checked; renderStudioStreams(); runEvaluate(); },
            }),
            'Forbid H₂S scavenger-treated streams (Valero / P66 Pajaritos)'),
          h('div', { class: 'chy-opt-kv-row' },
            h('span', { class: 'small', title: 'Check ASTM D341 viscosity & pour-point margin at maximum cargo delivery temperature' }, 'Max delivery temp (°F):'),
            h('input', {
              type: 'text',
              class: 'num chy-cost-inp',
              value: optUi.deliveryTempF ?? '',
              placeholder: 'e.g. 125',
              oninput: (e) => {
                const n = parseNumber(e.target.value);
                optUi.deliveryTempF = Number.isFinite(n) && n > 0 ? n : null;
                scheduleEvaluate();
              },
            }),
            h('button', {
              type: 'button',
              class: `chy-preset-btn ${optUi.deliveryTempF === 125 ? 'active' : ''}`,
              title: 'Phillips 66 Pajaritos 125°F max delivery temperature check',
              onclick: () => { optUi.deliveryTempF = optUi.deliveryTempF === 125 ? null : 125; renderStudioStreams(); runEvaluate(); },
            }, '125°F (P66)')),
          h('div', { class: 'chy-opt-kv-row', style: { flexWrap: 'wrap', gap: '4px' } },
            h('span', { class: 'small', title: 'Linear API pricing slider (e.g. Maersk 10.5° or Sunoco 12.0° basis) priced directly in Max Margin / Min Cost' }, 'API slider:'),
            h('input', {
              type: 'text',
              class: 'num chy-cost-inp',
              style: { width: '52px' },
              value: optUi.econSliders?.api_basis ?? '',
              placeholder: 'basis°',
              title: 'API pricing basis (e.g. 10.5 or 12.0)',
              oninput: (e) => {
                const n = parseNumber(e.target.value);
                optUi.econSliders.api_basis = Number.isFinite(n) ? n : null;
                scheduleEvaluate();
              },
            }),
            h('input', {
              type: 'text',
              class: 'num chy-cost-inp',
              style: { width: '58px' },
              value: optUi.econSliders?.api_slider_per_deg ?? '',
              placeholder: '$/bbl/°',
              title: '$/bbl adjustment per °API away from basis (positive = higher API earns more)',
              oninput: (e) => {
                const n = parseNumber(e.target.value);
                optUi.econSliders.api_slider_per_deg = Number.isFinite(n) ? n : null;
                scheduleEvaluate();
              },
            }),
            h('select', {
              class: 'chy-opt-sel-sm',
              onchange: (e) => { optUi.econSliders.api_slider_mode = e.target.value; scheduleEvaluate(); },
            }, options([['two_sided', '2-sided'], ['penalty_only', 'Penalty < basis']], optUi.econSliders?.api_slider_mode || 'two_sided'))),
          h('div', { class: 'chy-opt-kv-row', style: { flexWrap: 'wrap', gap: '4px' } },
            h('span', { class: 'small', title: 'One-sided price discount below flash threshold (e.g. P66 <140°F flash discount instead of hard reject)' }, 'Flash disc:'),
            h('input', {
              type: 'text',
              class: 'num chy-cost-inp',
              style: { width: '56px' },
              value: optUi.econSliders?.flash_basis_f ?? '',
              placeholder: '140°F',
              title: 'Flash discount threshold (°F)',
              oninput: (e) => {
                const n = parseNumber(e.target.value);
                optUi.econSliders.flash_basis_f = Number.isFinite(n) ? n : null;
                scheduleEvaluate();
              },
            }),
            h('input', {
              type: 'text',
              class: 'num chy-cost-inp',
              style: { width: '64px' },
              value: optUi.econSliders?.flash_discount_per_f ?? '',
              placeholder: '$/bbl/°F',
              title: 'Discount ($/bbl per °F below flash threshold, e.g. 0.05 = $0.50/bbl per 10°F)',
              oninput: (e) => {
                const n = parseNumber(e.target.value);
                optUi.econSliders.flash_discount_per_f = Number.isFinite(n) && n >= 0 ? n : null;
                scheduleEvaluate();
              },
            }))),

        h('div', { class: 'chy-opt-rules-col' },
          h('div', { class: 'chy-opt-rules-hdr', style: { display: 'flex', alignItems: 'center', gap: '6px' } },
            h('span', {}, `Hard vs. Soft Specs & Safety Cushions (${clampHeadroomPct(optUi.headroomPct) > 0 ? `${clampHeadroomPct(optUi.headroomPct)}% Buffer Active` : '0% Buffer'})`),
            optUi.activeTypicals
              ? h('button', {
                  type: 'button',
                  class: 'chy-preset-btn',
                  style: { marginLeft: 'auto' },
                  title: 'Load contract typicals (e.g. PMI 11.5° API / 300 cSt / 4.0% S) as soft aim targets while keeping hard contract limits intact',
                  onclick: () => {
                    optUi.specAims = { ...optUi.specAims, ...cloneObj(optUi.activeTypicals) };
                    renderStudioStreams();
                    renderStudioRight();
                    toast('Loaded contract typicals as soft aims');
                  },
                }, 'Load Typicals as Aims')
              : null),
          targetedKeys.length
            ? h('div', { class: 'chy-opt-aims-list' },
                targetedKeys.map(([k, lim]) => {
                  if (isSedimentAssay(k)) {
                    return h('div', { class: 'chy-opt-aim-row' },
                      h('b', {}, SEDIMENT_ASSAYS[k]), ` ${formatTargetBound(k, lim, 'wt%')} · lab verification only (not optimized)`);
                  }
                  const isSoft = optUi.softSpecs.includes(k);
                  const aim = optUi.specAims[k] || {};
                  const autoBuf = computeBufferedSpecBoundsJs(k, lim, optUi.headroomPct);
                  const curBufPct = clampHeadroomPct(optUi.headroomPct);
                  const limStr = `${lim.min != null ? `≥${lim.min}` : ''}${lim.min != null && lim.max != null ? ' ' : ''}${lim.max != null ? `≤${lim.max}` : ''}`;
                  return h('div', { class: 'chy-opt-aim-row' },
                    h('button', {
                      type: 'button',
                      class: `chy-hs-pill ${isSoft ? 'soft' : 'hard'}`,
                      title: isSoft ? 'Soft spec: yields before Hard specs if targets conflict' : 'Hard spec: strictly enforced before Soft specs & Aims',
                      onclick: () => {
                        if (isSoft) optUi.softSpecs = optUi.softSpecs.filter((x) => x !== k);
                        else optUi.softSpecs = [...optUi.softSpecs, k];
                        renderStudioStreams();
                      },
                    }, isSoft ? 'Soft' : 'Hard'),
                    h('b', { style: { minWidth: '58px', fontSize: '11px' } }, k.toUpperCase()),
                    h('span', { class: 'small muted', style: { minWidth: '56px' } }, limStr),
                    lim.min != null
                      ? h('input', {
                          type: 'text',
                          class: 'num chy-cost-inp',
                          dataset: { aimKey: k, aimDir: 'min' },
                          value: aim.min ?? '',
                          placeholder: autoBuf.min != null ? `buf ≥ ${autoBuf.min}` : 'aim ≥',
                          title: autoBuf.min != null
                            ? `Auto ${curBufPct}% buffer aims for ≥ ${autoBuf.min} (hard ≥ ${lim.min}). Enter a custom value to override.`
                            : `Optional soft minimum cushion above ${lim.min}`,
                          oninput: (e) => {
                            const n = parseNumber(e.target.value);
                            optUi.specAims[k] = { ...(optUi.specAims[k] || {}), scale: lim.scale, min: Number.isFinite(n) ? n : null };
                            if (optUi.specAims[k].min == null) delete optUi.specAims[k].min;
                            renderStudioRight();
                          },
                        })
                      : null,
                    lim.max != null
                      ? h('input', {
                          type: 'text',
                          class: 'num chy-cost-inp',
                          dataset: { aimKey: k, aimDir: 'max' },
                          value: aim.max ?? '',
                          placeholder: autoBuf.max != null ? `buf ≤ ${autoBuf.max}` : 'aim ≤',
                          title: autoBuf.max != null
                            ? `Auto ${curBufPct}% buffer aims for ≤ ${autoBuf.max} (hard ≤ ${lim.max}). Enter a custom value to override.`
                            : `Optional soft maximum cushion below ${lim.max} (e.g. 0.48 on 0.50% S)`,
                          oninput: (e) => {
                            const n = parseNumber(e.target.value);
                            optUi.specAims[k] = { ...(optUi.specAims[k] || {}), scale: lim.scale, max: Number.isFinite(n) ? n : null };
                            if (optUi.specAims[k].max == null) delete optUi.specAims[k].max;
                            renderStudioRight();
                          },
                        })
                      : null);
                }))
            : h('div', { class: 'small muted' }, 'Set Target Blend Specs in Section 1 to configure Soft priorities or Aim cushions.'),
          h('div', { class: 'chy-opt-kv-row', style: { marginTop: '6px' } },
            h('span', { class: 'small' }, 'Unreported COA specs:'),
            h('select', {
              class: 'chy-opt-sel-sm',
              onchange: (e) => { optUi.missingSpecPolicy = e.target.value; renderStudioStreams(); },
            }, options([
              ['inherit', `Match Blend Assumptions (${draft.model_config?.missing_spec_mode === 'zero_trace' ? 'Zero trace' : 'Renormalize'})`],
              ['normalize', 'Renormalize over reporting streams'],
              ['zero_trace', 'Zero trace on clean cutter (0 metals/ash)'],
              ['assume_limit', 'Assume unreported = on-spec at limit'],
            ], optUi.missingSpecPolicy)),
            rulesCnt > 0
              ? h('button', {
                  type: 'button',
                  class: 'btn xs',
                  onclick: () => {
                    optUi.allowCandidateTanks = false;
                    optUi.excludedTankIds = [];
                    optUi.maxActiveStreams = null;
                    optUi.minActiveBbl = 0;
                    optUi.preferFewerStreams = true;
                    optUi.gradeEconomics = true;
                    optUi.forbidH2sScavenger = false;
                    optUi.deliveryTempF = null;
                    optUi.econSliders = { api_basis: null, api_slider_per_deg: null, api_slider_mode: 'two_sided', flash_basis_f: null, flash_discount_per_f: null };
                    optUi.missingSpecPolicy = 'inherit';
                    optUi.specAims = {};
                    optUi.softSpecs = [];
                    renderStudioStreams();
                    renderStudioRight();
                    runEvaluate();
                  },
                }, 'Reset Rules')
              : null)))
    : null;

  // Result, Bottlenecks, Undo & Sister Strategy Alternatives Banner
  const lr = optUi.lastResult;
  const verification = optimizerVerification(lr);
  const lrExplicitMissed = (lr?.soft_missed || []).filter((sm) => !String(sm).startsWith('Buffer flexed:'));
  const lrBufFlexed = lr?.buffer_flexed?.length
    ? lr.buffer_flexed
    : (lr?.soft_missed || []).filter((sm) => String(sm).startsWith('Buffer flexed:')).map((sm) => String(sm).replace(/^Buffer flexed:\s*/, ''));
  const resultBanner = lr
    ? h('div', { class: `chy-opt-banner ${lr.status === 'relaxed' || verification.unverified ? 'is-warn' : 'is-ok'}` },
        h('div', { class: 'chy-opt-ban-top' },
          h('span', { class: `pill ${lr.status === 'relaxed' || verification.unverified ? 'warn' : 'ok'}` },
            lr.status === 'relaxed' ? 'Closest Achievable' : (verification.unverified ? 'Modeled targets optimized · sediment unverified' : '✓ Optimal Recipe')),
          verification.unverified ? h('span', { class: 'chy-cov-badge' },
            `Not optimized · ${verification.keys.map((k) => SEDIMENT_ASSAYS[k]).join(', ') || 'Sediment'} requires a matching blend lab test`) : null,
          lr.headroom_pct != null
            ? h('span', {
                class: `chy-buf-badge ${lr.headroom_pct > 0 ? 'active' : 'zero'}`,
                title: lr.headroom_pct > 0
                  ? `Solved with ${lr.headroom_pct}% buffer on modeled limits only`
                  : 'Solved with 0% tolerance buffer on modeled limits only',
              }, lr.headroom_pct > 0 ? `${lr.headroom_pct}% buffer active` : '0% buffer')
            : null,
          lr.streams_consolidated > 0
            ? h('span', {
                class: 'chy-buf-badge active',
                title: `Consolidated ${lr.streams_consolidated} redundant/sliver stream${lr.streams_consolidated === 1 ? '' : 's'} to minimize physical tank lineups`,
              }, `Simplified to ${lr.active_streams} stream${lr.active_streams === 1 ? '' : 's'}`)
            : null,
          lr.hsfo_in_lsfo_bbl > 10
            ? h('span', {
                class: 'chy-buf-badge active',
                title: `Used ${fmtNum(Math.round(lr.hsfo_in_lsfo_bbl))} bbl of HSFO in this LSFO recipe`,
              }, `HSFO→LSFO: ${fmtNum(Math.round(lr.hsfo_in_lsfo_bbl))} bbl`)
            : null,
          lr.lsfo_in_hsfo_bbl > 10
            ? h('span', {
                class: 'chy-cov-badge',
                title: `Used ${fmtNum(Math.round(lr.lsfo_in_hsfo_bbl))} bbl of LSFO in an HSFO blend (required by spec/volume constraints or locks)`,
              }, `⚠ LSFO in HSFO: ${fmtNum(Math.round(lr.lsfo_in_hsfo_bbl))} bbl`)
            : null,
          h('span', { class: 'chy-opt-ban-msg' },
            lr.status === 'relaxed'
              ? lr.message
              : (lr.deltas?.length
                  ? lr.deltas.map((d) => `${d.isNew ? '+ ' : ''}${d.label}: ${d.diff >= 0 ? '+' : ''}${fmtNum(d.diff)} bbl`).join(' · ')
                  : 'Current recipe is already optimal for the modeled targets & bounds.')),
          h('div', { class: 'spacer' }),
          optUi.undoStack.length
            ? h('button', {
                type: 'button',
                class: 'btn xs',
                title: 'Revert stream volumes & list to state prior to optimization',
                onclick: undoLastOptimize,
              }, `↩ Undo${optUi.undoStack.length > 1 ? ` (${optUi.undoStack.length})` : ''}`)
            : null,
          h('button', {
            type: 'button',
            class: 'btn xs',
            title: 'Dismiss summary',
            onclick: () => { optUi.lastResult = null; renderStudioStreams(); },
          }, '✕')),

        (lr.bottlenecks?.length || lrBufFlexed.length || lrExplicitMissed.length || lr.missing_cost_streams?.length || lr.coverage_warnings?.length)
          ? h('div', { class: 'chy-opt-bneck-row' },
              ...(lr.bottlenecks || []).slice(0, 5).map((b) =>
                h('span', { class: 'chy-opt-bneck', title: 'Active binding limit shaping this optimal recipe' },
                  `Binding: ${b.label}${b.shadow ? ` (${b.shadow})` : ''}`)),
              ...lrBufFlexed.map((bf) =>
                h('span', {
                  class: 'chy-cov-badge',
                  title: 'Buffered tolerance target flexed smoothly inside the hard specification limit',
                }, `Buffer flexed: ${bf}`)),
              ...lrExplicitMissed.map((sm) =>
                h('span', { class: 'chy-cov-badge' }, `Aim flexed: ${sm}`)),
              lr.missing_cost_streams?.length
                ? h('span', { class: 'chy-cov-badge' }, `Unpriced ($0): ${lr.missing_cost_streams.join(', ')}`)
                : null,
              lr.coverage_warnings?.length
                ? h('span', { class: 'chy-cov-badge' }, `Partial COA: ${lr.coverage_warnings.join(', ')}`)
                : null)
          : null,

        lr.alternatives?.length
          ? h('div', { class: 'chy-opt-alts-row' },
              h('span', { class: 'small muted' }, 'Compare strategies:'),
              ...lr.alternatives.filter((alt) => !/\b(tsp|tsa|tse|sediment)\b/i.test(alt.label)).map((alt) => {
                const label = alt.objective === 'max_volume' ? 'Max Modeled Volume' : alt.label;
                const altCheck = optimizerVerification({ ...alt, status: alt.status ?? lr.status }, verification.keys);
                const qualifier = altCheck.qualifier;
                const assayInfo = altCheck.keys.map((key) => {
                  const { value, basis } = sedimentReadout(alt, key);
                  return `${SEDIMENT_ASSAYS[key]}: ${value == null ? 'no reported baseline' : `${value} wt% baseline`} · ${basis}`;
                }).join('\n');
                const hlS = alt.headline?.sulfur != null ? ` · ${Number(alt.headline.sulfur).toFixed(2)}%S` : '';
                const costS = alt.cost_per_bbl != null ? ` · $${Number(alt.cost_per_bbl).toFixed(2)}/bbl` : '';
                return h('button', {
                  type: 'button',
                  class: 'chy-opt-alt-chip',
                  title: `Switch to "${label}" recipe (${fmtNum(alt.total_bbl)} bbl${costS}${hlS})${qualifier}${assayInfo ? `\n${assayInfo}` : ''}`,
                  onclick: async () => {
                    const deltas = await applySolvedComponentsToDraft(alt.components, {
                      snapshotLabel: label,
                      newVolumeMode: alt.volume_mode || optUi.volumeMode,
                    });
                    optUi.lastResult = {
                      ...lr,
                      status: alt.status || (altCheck.unverified ? 'unverified' : 'optimal'),
                      labTargets: altCheck.keys,
                      objective: alt.objective,
                      coverage_warnings: Object.entries(evalRes?.coverage || {}).filter(([k, v]) =>
                        !isSedimentAssay(k) && currentLimits[k] && v < 99.5).map(([k, v]) => `${k.toUpperCase()} (${v}% vol reported)`),
                      deltas,
                      bottlenecks: alt.bottlenecks || [],
                      added_tanks: alt.added_tanks || [],
                      alternatives: lr.alternatives.filter((a) => a !== alt),
                    };
                    renderStudioStreams();
                    toast(`Applied "${label}" strategy${qualifier}`);
                  },
                }, `⇄ ${label} (${fmtNum(Math.round((alt.total_bbl || 0) / 100) / 10, 1)}kb${costS || hlS})${qualifier}`);
              }))
          : null)
    : null;

  return h('div', { class: 'chy-opt-box' },
    h('div', { class: 'chy-opt-row' },
      h('span', { class: 'chy-opt-lbl' }, 'Optimizer'),
      h('label', { class: 'chy-inline-pair' }, 'Goal',
        h('select', {
          class: 'chy-opt-sel',
          onchange: (e) => {
            optUi.objective = e.target.value;
            if (optUi.objective === 'max_volume' || optUi.objective === 'min_volume') {
              optUi.volumeMode = 'free';
            } else if (optUi.volumeMode === 'free' && tgtVol) {
              optUi.volumeMode = 'exact';
            }
            renderStudioStreams();
          },
        }, options(objChoices, optUi.objective))),
      h('label', { class: 'chy-inline-pair' }, 'Size',
        h('select', {
          class: 'chy-opt-sel',
          onchange: (e) => {
            optUi.volumeMode = e.target.value;
            if (optUi.volumeMode === 'range' && optUi.minTotalBbl == null && (tgtVol || curSum > 0)) {
              const base = tgtVol || curSum;
              optUi.minTotalBbl = Math.round(base * 0.95);
              optUi.maxTotalBbl = Math.round(base * 1.05);
            }
            renderStudioStreams();
          },
        }, options(volChoices, optUi.volumeMode))),
      h('div', {
        class: 'chy-inline-pair chy-buf-ctrl',
        title: 'Operational transfer & lab tolerance buffer inside hard spec limits (default 4% — e.g. aims for ≤ 0.480% on 0.50% S, ≤ 365 cSt on 380 cSt, ≥ 11.65 °API on 11.2 °API). Set 0% for zero buffer, or override individual specs in Rules.',
      },
        'Buffer',
        h('div', { class: 'chy-unit-seg' },
          [0, 3, 4, 5].map((pct) =>
            h('button', {
              type: 'button',
              class: `chy-useg-btn ${Math.abs(clampHeadroomPct(optUi.headroomPct) - pct) < 1e-6 ? 'active' : ''}`,
              dataset: { bufPreset: String(pct) },
              onclick: () => {
                optUi.headroomPct = pct;
                optUi._headroomDraftStr = null;
                renderStudioStreams();
                renderStudioRight();
              },
            }, `${pct}%`))),
        h('span', { class: 'chy-buf-inp-wrap' },
          h('input', {
            type: 'text',
            class: 'num chy-buf-inp',
            'aria-label': 'Custom headroom buffer percent',
            value: optUi._headroomDraftStr ?? String(clampHeadroomPct(optUi.headroomPct)),
            oninput: (e) => {
              const raw = e.target.value;
              optUi._headroomDraftStr = raw;
              const n = parseNumber(raw);
              const nextPct = raw.trim() === ''
                ? 0
                : (Number.isFinite(n) ? Math.max(0, Math.min(25, Math.round(n * 100) / 100)) : optUi.headroomPct);
              optUi.headroomPct = nextPct;
              const ctrl = e.target.closest('.chy-buf-ctrl');
              if (ctrl) {
                ctrl.querySelectorAll('[data-buf-preset]').forEach((btn) => {
                  btn.classList.toggle('active', Math.abs(Number(btn.dataset.bufPreset) - nextPct) < 1e-6);
                });
              }
              if (els?.streamsPanel) {
                els.streamsPanel.querySelectorAll('input[data-aim-key]').forEach((inp) => {
                  const ak = inp.dataset.aimKey;
                  const ad = inp.dataset.aimDir;
                  const kl = currentLimits[ak];
                  const ab = kl ? computeBufferedSpecBoundsJs(ak, kl, nextPct) : {};
                  inp.placeholder = ab[ad] != null ? `buf ${ad === 'min' ? '≥' : '≤'} ${ab[ad]}` : `aim ${ad === 'min' ? '≥' : '≤'}`;
                });
              }
              renderStudioRight();
            },
            onchange: () => {
              optUi._headroomDraftStr = null;
              renderStudioStreams();
              renderStudioRight();
            },
          }),
          h('span', { class: 'chy-buf-sfx' }, '%'))),
      h('button', {
        type: 'button',
        class: `btn sm ${optUi.rulesOpen || rulesCnt > 0 ? 'chy-rules-active' : ''}`,
        onclick: () => { optUi.rulesOpen = !optUi.rulesOpen; renderStudioStreams(); },
      }, `Rules${rulesCnt > 0 ? ` (${rulesCnt})` : ''}`),
      h('button', {
        type: 'button',
        class: 'btn sm primary chy-opt-go-btn',
        disabled: optUi.busy,
        onclick: runOptimize,
      }, optUi.busy ? 'Solving…' : 'Optimize'),
      optUi.undoStack.length && !lr
        ? h('button', {
            type: 'button',
            class: 'btn xs',
            onclick: undoLastOptimize,
          }, '↩ Undo')
        : null),
    subBar,
    rangeRow,
    rulesDrawer,
    resultBanner);
}

function fixStreamPairIndices() {
  const n = draft.components.length;
  if (n < 2) {
    chartState.compA = 0;
    chartState.compB = 0;
    return;
  }
  const nonHeel = draft.components.map((c, i) => [c, i]).filter(([c]) => c.source_kind !== 'HEEL').map(([, i]) => i);
  if (chartState.compA >= n) chartState.compA = nonHeel[0] ?? 0;
  if (chartState.compB >= n || chartState.compB === chartState.compA) {
    chartState.compB = nonHeel[1] ?? (chartState.compA === 0 ? 1 : 0);
  }
}

async function handleSpotCoaFile(file) {
  try {
    const staged = subMode === 'staged' ? stagedCtrl?.getPlan() : null;
    const form = new FormData();
    form.append('file', file, file.name);
    const parsed = await api('/charybdis/calc/parse-coa', { method: 'POST', form });
    const vol = parsed.volume_bbl || 25000;
    const spotComp = {
      source_kind: 'ADHOC',
      label: parsed.label || file.name,
      volume_bbl: vol,
      input_qty: vol,
      input_unit: 'BBL',
      is_fixed: false,
      specs: parsed.specs || [],
    };
    ensureBaseSpecs(spotComp);
    if (staged) {
      if (stagedCtrl.getPlan() !== staged || subMode !== 'staged') {
        toast('Plan changed while reading the assay. Add it again to the intended plan.', { kind: 'warn' });
        return;
      }
      stagedCtrl.addFeed({ ...spotComp, volume_bbl: parsed.volume_bbl ?? 0 });
      return;
    }
    if (!isCharybdisPopout()) {
      const nextDraft = { ...freshDraft(ctx?.today), components: [...draft.components, spotComp] };
      popoutCharybdis({ handoffDraft: nextDraft });
      return;
    }
    subMode = 'workbench';
    appendStream(spotComp);
    renderStudioAll();
    toast(`Added "${parsed.label}" (${(parsed.specs || []).length} specs read from ${file.name})`);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function applyClientAssumptionsFallback(res) {
  // Support older local API versions without upgrading unqualified sediment data into evidence.
  if (!res || !res.headline || res.coverage !== undefined) return res;
  const cfg = { ...DEFAULT_ASSUMPTIONS, ...(draft.model_config || {}) };
  const hl = res.headline;
  const activeComps = (res.components || []).filter((c) => (c.volume_bbl || 0) > 1e-6);
  const grossVol = activeComps.reduce((s, c) => s + (c.volume_bbl || 0), 0);
  const totMass = activeComps.reduce((s, c) => s + (c.volume_bbl || 0) * (c.sg || 0.955), 0);
  hl.gross_bbl = Math.round(grossVol * 100) / 100;

  const comps = (res.components || []).map((c, i) => ({ ...draft.components[i], ...c,
    specs: c.specs || draft.components[i]?.specs || [] }));
  const sources = comps.map(c => viscositySource(c, cfg));
  const viscosityAt = volumeAt => viscosityAtVolumes(comps, sources, cfg, volumeAt);
  const { coverage_volume_pct: viscCov, ...viscosity } = viscosityAt(c => c.volume_bbl);
  Object.assign(hl, viscosity);
  for (const p of res.sweep?.points || []) {
    Object.assign(p, viscosityAt((c, i) => i === res.sweep.comp_a_idx ? p.vol_a_bbl
      : i === res.sweep.comp_b_idx ? p.vol_b_bbl : c.volume_bbl));
  }
  res.model_config = cfg;

  // Zero-trace clean cutter dilution + coverage map
  const cov = { api: 100, sg: 100, density: 100 };
  if (grossVol > 0) {
    cov.visc50 = viscCov;
    const flashCov = activeComps.filter((c) => c.flash_f != null).reduce((s, c) => s + c.volume_bbl, 0);
    if (flashCov > 0) cov.flash = Math.round((100 * flashCov / grossVol) * 10) / 10;
    const pourCov = activeComps.filter((c) => c.pour_f != null).reduce((s, c) => s + c.volume_bbl, 0);
    if (pourCov > 0) cov.pour = Math.round((100 * pourCov / grossVol) * 10) / 10;
    const sCov = activeComps.filter((c) => c.sulfur != null).reduce((s, c) => s + c.volume_bbl, 0);
    if (sCov > 0) cov.sulfur = Math.round((100 * sCov / grossVol) * 10) / 10;

    for (const k of ['alsi', 'ash', 'vanadium', 'sodium', 'water']) {
      let repVol = 0;
      let repMassSum = 0;
      let weightedSum = 0;
      const isVol = k === 'water';
      for (const c of activeComps) {
        const sp = (c.specs || []).find((s) => s.key === k);
        const num = sp ? parseNumber(String(sp.value || '').replace(/^[<≤>≥]\s*/, '')) : null;
        if (Number.isFinite(num)) {
          const effNum = String(sp.value || '').trim().startsWith('<')
            ? (cfg.censored_mode === 'zero' ? 0 : (cfg.censored_mode === 'half_limit' ? num * 0.5 : num))
            : num;
          repVol += c.volume_bbl;
          const w = isVol ? c.volume_bbl : c.volume_bbl * (c.sg || 0.955);
          repMassSum += w;
          weightedSum += w * effNum;
        }
      }
      if (repVol > 0) {
        const dilute = cfg.missing_spec_mode === 'zero_trace';
        cov[k] = dilute ? 100 : Math.round((100 * repVol / grossVol) * 10) / 10;
        const denom = dilute ? (isVol ? grossVol : totMass) : repMassSum;
        if (denom > 0) hl[k] = Math.round((weightedSum / denom) * 100) / 100;
      }
    }
  }
  res.coverage = cov;

  // Shrinkage (Auto API MPMS Ch 12.3 or manual %)
  let sh = Number(cfg.shrinkage_pct || 0);
  if (cfg.auto_shrinkage && activeComps.length >= 2 && grossVol > 0) {
    const meanApi = activeComps.reduce((s, c) => s + c.volume_bbl * (c.api || 15), 0) / grossVol;
    const light = activeComps.filter((c) => (c.api || 15) > meanApi + 0.5);
    const heavy = activeComps.filter((c) => (c.api || 15) <= meanApi + 0.5);
    const lVol = light.reduce((s, c) => s + c.volume_bbl, 0);
    const hVol = heavy.reduce((s, c) => s + c.volume_bbl, 0);
    if (lVol > 0 && hVol > 0) {
      const cPct = (100 * lVol) / grossVol;
      const lApi = light.reduce((s, c) => s + c.volume_bbl * c.api, 0) / lVol;
      const hApi = heavy.reduce((s, c) => s + c.volume_bbl * c.api, 0) / hVol;
      const dApi = Math.abs(lApi - hApi);
      if (dApi > 1) {
        sh = Math.round(4.86e-8 * cPct * Math.pow(100 - cPct, 0.819) * Math.pow(dApi, 2.28) * 1000) / 1000;
      }
    }
  }
  if (sh && grossVol > 0) {
    res.total_bbl = Math.round(grossVol * (1 - sh / 100) * 100) / 100;
    hl.shrinkage_pct = sh;
    hl.shrinkage_bbl = Math.round((grossVol - res.total_bbl) * 100) / 100;
    const newSg = totMass / res.total_bbl;
    hl.sg = Math.round(newSg * 10000) / 10000;
    hl.api = Math.round((141.5 / newSg - 131.5) * 100) / 100;
    hl.density = jsDens15FromSg(newSg);
  }

  // Calibration Biases
  if (cfg.sulfur_bias_wt && hl.sulfur != null) {
    hl.sulfur = Math.round(Math.max(0, hl.sulfur + Number(cfg.sulfur_bias_wt)) * 1000) / 1000;
  }
  if (cfg.api_bias && hl.api != null) {
    hl.api = Math.round((hl.api + Number(cfg.api_bias)) * 100) / 100;
    hl.sg = Math.round((141.5 / (hl.api + 131.5)) * 10000) / 10000;
    hl.density = jsDens15FromSg(hl.sg);
  }
  if (cfg.flash_bias_f && hl.flash_f != null) {
    hl.flash_f = Math.round((hl.flash_f + Number(cfg.flash_bias_f)) * 10) / 10;
    hl.flash_c = Math.round(((hl.flash_f - 32) * 5 / 9) * 10) / 10;
  }
  if (cfg.pour_bias_f && hl.pour_f != null) {
    hl.pour_f = Math.round((hl.pour_f + Number(cfg.pour_bias_f)) * 10) / 10;
    hl.pour_c = Math.round(((hl.pour_f - 32) * 5 / 9) * 10) / 10;
  }

  // Net-shrunk & partial-cost economics guard
  if (res.economics && grossVol > 0) {
    const ec = res.economics;
    ec.costed_pct = Math.round((100 * (ec.costed_bbl || 0) / grossVol) * 10) / 10;
    ec.all_costed = Math.abs((ec.costed_bbl || 0) - grossVol) < 1;
    if (!ec.all_costed) {
      ec.margin_total_usd = null;
      ec.avg_cost_per_mt = null;
    } else if (ec.total_cost_usd != null && res.total_bbl > 0) {
      ec.avg_cost_per_bbl = Math.round((ec.total_cost_usd / res.total_bbl) * 10000) / 10000;
      if (ec.sell_price_per_bbl != null) {
        ec.margin_per_bbl = Math.round((ec.sell_price_per_bbl - ec.avg_cost_per_bbl) * 10000) / 10000;
        ec.margin_total_usd = Math.round(ec.margin_per_bbl * res.total_bbl * 100) / 100;
      }
    }
  }

  const patchSpec = (k, val) => {
    const sp = (res.predicted_specs || []).find((s) => s.key === k);
    if (sp && val != null) sp.value = String(val);
  };
  patchSpec('visc50', hl.visc50 != null ? Math.round(hl.visc50 * 10) / 10 : null);
  patchSpec('sulfur', hl.sulfur);
  patchSpec('api', hl.api);
  patchSpec('sg', hl.sg);
  patchSpec('density', hl.density);
  patchSpec('flash', hl.flash_f);
  patchSpec('pour', hl.pour_f);
  patchSpec('alsi', hl.alsi);
  return res;
}

const evaluatedInputs = new WeakMap();
const sedimentInputKey = (c) => JSON.stringify([c.source_kind, c.source_evidence, c.predicted, c.source_blend_id,
  c.source_forecast_id, c.delivery_unit_id, c.coa_id, (c.specs || []).filter((s) => isSedimentAssay(s.key))]);
function inputAssayChips(c) {
  const cached = evaluatedInputs.get(c);
  const input = cached?.key === sedimentInputKey(c) ? { ...c, specs: cached.specs } : c;
  return (input.specs || []).filter((s) => isSedimentAssay(s.key)).map((s) => {
    const { value, derived, evidence, coverage } = sedimentInputDisplay(input, s);
    const details = [s.reported_label, s.method, s.procedure, s.sample_id, s.coa_revision].filter(Boolean).join(' · ');
    return h('span', { class: 'chy-mini-spec', title: details || SEDIMENT_ASSAYS[s.key] },
      `${SEDIMENT_ASSAYS[s.key]}: ${value || 'Not reported'} ${s.unit || ''} · ${evidence}${derived ? ` · ${fmtNum(coverage, 3)}% input mass covered` : ''}`);
  });
}

let pendingMassTarget = false;
function sensitivitySelection() {
  if (!sensitivitySelections.has(draft)) {
    sensitivitySelections.set(draft, { mode: 'rest', a: null, b: null, pct: null, includeHeel: true });
  }
  const sel = sensitivitySelections.get(draft);
  if (sel.includeHeel == null) sel.includeHeel = true;
  // Follow the selected material across insertions/removals, not its old row number.
  for (const k of ['a', 'b']) {
    const c = sel[k];
    const isHeel = c?.source_kind === 'HEEL';
    const heelBlocked = isHeel ? !sel.includeHeel : !!c?.is_fixed;
    if (c && (!draft.components.includes(c) || heelBlocked ||
        (!isHeel && optUi.wholeRailcars && (c.source_kind === 'RAIL' || c.input_unit === 'CARS')) ||
        Number(c.lot_bbl) > 0 || (c.max_bbl != null && c.max_bbl !== '' && Number(c.max_bbl) === Number(c.min_bbl || 0)))) {
      sel[k] = null;
      sel.pct = null;
    }
  }
  return sel;
}

function evaluationPayload() {
  const sel = sensitivitySelection();
  return {
    ...draftPayload(),
    include_similar: true,
    exclude_blend_id: draft.id || null,
    forbid_h2s_scavenger: optUi.forbidH2sScavenger,
    delivery_temp_f: optUi.deliveryTempF,
    econ_sliders: cleanEconSlidersJs(optUi.econSliders),
    whole_railcars: optUi.wholeRailcars,
    sensitivity: { mode: sel.mode, comp_a_idx: sel.a ? draft.components.indexOf(sel.a) : null,
      comp_b_idx: sel.mode === 'pair' && sel.b ? draft.components.indexOf(sel.b) : null,
      preview_pct: sel.pct, include_heel: !!sel.includeHeel },
  };
}

async function runEvaluate({ syncMassTarget = true } = {}) {
  if (!isCharybdisPopout()) return;
  const seq = ++evalSeq;
  const recipe = draft;
  const sources = draft.components.map((c) => [c, sedimentInputKey(c)]);
  try {
    const res = await post('/charybdis/calc/evaluate', evaluationPayload());
    if (seq !== evalSeq || recipe !== draft) return;
    evalRes = applyClientAssumptionsFallback(res);
    evaluatedRecipe = recipe;
    evaluatedSeq = seq;
    // The server can invalidate edited/inflated forecast coverage. Display its
    // checked readings, but never overwrite the editable recipe or a later edit.
    evalRes.components?.forEach((c, i) => {
      if (sources[i] && Array.isArray(c.specs)) evaluatedInputs.set(sources[i][0], { key: sources[i][1], specs: c.specs });
      if (sources[i] && c.bbl_per_mt > 0) {
        const row = sources[i][0];
        evaluatedMassFactors.set(row, { specs: JSON.stringify(row.specs), factor: c.bbl_per_mt });
        row.volume_bbl = physicalBbl(row);
        refreshQuantityControls(i);
      }
    });
    // Keep MT-denominated target volume dynamically synced with live blended API
    if (syncMassTarget && draft._target_unit === 'MT' && draft._target_qty > 0 && evalRes.headline?.api != null) {
      const nextTgt = Math.round(draft._target_qty * jsBblPerMt(evalRes.headline.api));
      if (Math.abs(nextTgt - (draft.target_total_bbl || 0)) > 5 && editingQuantity()) {
        pendingMassTarget = true;
      } else if (Math.abs(nextTgt - (draft.target_total_bbl || 0)) > 5) {
        draft.target_total_bbl = nextTgt;
        const eqEl = els?.configPanel?.querySelector('[data-role="mt-equiv"]');
        if (eqEl) eqEl.textContent = `≈ ${fmtNum(nextTgt)} bbl @ ${evalRes.headline.api.toFixed(1)}°`;
        rebalanceStreamsForTarget(-1);
        renderStudioStreams();
        return runEvaluate({ syncMassTarget: false });
      }
    }
    updateInlineStreamShares(evalRes);
    updateLiveAllocBadge(evalRes.total_bbl);
    renderFlowPanel();
    renderStudioRight();
    return evalRes;
  } catch (err) {
    if (seq === evalSeq && recipe === draft) {
      evalRes = null;
      renderFlowPanel();
      if (els?.qualitySlot) setChildren(els.qualitySlot, h('div', { class: 'panel empty' }, 'Current recipe could not be evaluated.'));
      if (els?.compatSlot) setChildren(els.compatSlot);
      if (els?.sensitivityRow) setChildren(els.sensitivityRow);
      toast(err.message, { kind: 'error' });
    }
  }
}

const debouncedEvaluate = debounce(() => runEvaluate(), 90);
function scheduleEvaluate() {
  ++evalSeq; // An older request may return before the debounce timer fires.
  debouncedEvaluate();
}

function formatAllocSummary(totBbl) {
  const cur = Math.round(totBbl || 0);
  const hl = evalRes?.headline || {};
  const hasShrink = Math.abs(Number(hl.shrinkage_bbl || 0)) >= 1;
  const gross = hasShrink ? Math.round(hl.gross_bbl || cur) : cur;
  const shrinkNote = hasShrink ? ` (Gross ${fmtNum(gross)} → Net ${fmtNum(cur)}, −${fmtNum(Math.round(hl.shrinkage_bbl))} shrink)` : '';
  const tgt = draft.target_total_bbl && draft.target_total_bbl > 0 ? Math.round(draft.target_total_bbl) : null;
  if (tgt == null) return { cls: '', text: `Allocated: ${fmtNum(cur)} bbl${shrinkNote}` };
  const rem = tgt - cur;
  if (Math.abs(rem) <= 25) {
    return {
      cls: 'matched',
      text: hasShrink
        ? `✓ Net ${fmtNum(cur)} / ${fmtNum(tgt)} bbl (Gross ${fmtNum(gross)} − ${fmtNum(Math.round(hl.shrinkage_bbl))} shrink)`
        : `✓ ${fmtNum(cur)} / ${fmtNum(tgt)} bbl (Target Matched)`,
    };
  }
  if (rem > 0) return { cls: 'under', text: `${fmtNum(cur)} / ${fmtNum(tgt)} bbl · ${fmtNum(rem)} bbl remaining${shrinkNote}` };
  return { cls: 'over', text: `${fmtNum(cur)} / ${fmtNum(tgt)} bbl · +${fmtNum(Math.abs(rem))} bbl over${shrinkNote}` };
}

function updateLiveAllocBadge(totBbl) {
  if (!els?.configPanel) return;
  const badge = els.configPanel.querySelector('[data-role="alloc-badge"]');
  if (badge) {
    const info = formatAllocSummary(totBbl);
    badge.className = `chy-alloc-badge ${info.cls}`;
    badge.textContent = info.text;
  }
  const scaleBtn = els.configPanel.querySelector('[data-role="scale-btn"]');
  if (scaleBtn) {
    const tgt = draft.target_total_bbl && draft.target_total_bbl > 0 ? Number(draft.target_total_bbl) : null;
    scaleBtn.classList.toggle('hidden', !(tgt && totBbl > 0 && Math.abs(tgt - totBbl) > 25));
  }
}

function updateInlineStreamShares(res) {
  if (!res?.components || !els?.streamsPanel) return;
  const reference = references.get(draft);
  res.components.forEach((c, idx) => {
    const card = els.streamsPanel.querySelector(`.chy-stream-card[data-idx="${idx}"]`);
    if (!card) return;
    const bblEl = card.querySelector('[data-role="bbl"]');
    const pctEl = card.querySelector('[data-role="pct"]');
    const inputsEl = card.querySelector('[data-role="sediment-inputs"]');
    if (inputsEl && draft.components[idx]) setChildren(inputsEl, inputAssayChips(draft.components[idx]));
    if (bblEl) bblEl.textContent = `${fmtNum(c.volume_bbl)} bbl`;
    if (pctEl) pctEl.textContent = `${c.vol_pct.toFixed(1)}% vol · ${c.mass_pct.toFixed(1)}% wt`;
    const delta = card.querySelector('[data-role="reference-delta"]');
    const previous = reference?.sources[idx];
    if (delta) delta.textContent = previous && previous.key === recipeStreamKey(draft.components[idx], idx)
      ? deltaText(c.volume_bbl, previous.bbl, 2, ' bbl') : '';
    const note = card.querySelector('[data-role="draw-note"]');
    const tank = ctx?.tanks?.find(t => t.id === draft.components[idx]?.tank_id);
    if (note && tank) describeDraw(note, tank);
  });
  const foot = els.streamsPanel.querySelector('[data-role="recipe-footer"]');
  if (foot) {
    setChildren(foot, renderRecipeStack(res.components, res.total_bbl, { showMassBar: true }));
  }
}

async function saveCurrentBlend(targetStatus = null) {
  if (!draft.components.length) {
    toast('Add at least one stream before saving', { kind: 'warn' });
    return;
  }
  const payload = draftPayload();
  const recipe = draft, quantities = quantityStateKey();
  if (targetStatus === 'template') {
    payload.status = 'template';
    const tot = draft.components.reduce((s, c) => s + physicalBbl(c), 0) || 1;
    payload.components = payload.components.map(c => ({ ...c, input_qty: 100 * physicalBbl(c) / tot, input_unit: 'PCT' }));
  } else if (targetStatus) {
    payload.status = targetStatus;
  }

  try {
    const saved = draft.id && targetStatus !== 'template'
      ? await put(`/blends/${draft.id}`, payload)
      : await post('/blends', payload);
    if (recipe !== draft || quantities !== quantityStateKey() || editingQuantity()) {
      if (recipe === draft && targetStatus !== 'template') {
        draft.id = saved.id;
        draft.blend_code = saved.blend_code;
      }
      await loadBlendsLibrary();
      toast(`Saved ${saved.blend_code}; subsequent edits were kept in Studio.`);
      return;
    }
    draft = savedBlendToDraft(saved);
    ++evalSeq;
    fixStreamPairIndices();
    renderStudioAll(); // Wire inputs to the saved draft before yielding to background refresh.
    await runEvaluate();
    await refreshBoard();
    await loadBlendsLibrary();
    toast(`Saved ${saved.blend_code} (${saved.status === 'template' ? '% Template' : saved.name})`);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

// ---------------------------------------------------------------- Studio Rendering

function renderStudioAll() {
  if (!els?.wbWrap) return;
  els.wbWrap.classList.toggle('hidden', subMode !== 'workbench');
  els.stagedWrap?.classList.toggle('hidden', subMode !== 'staged');
  els.libWrap.classList.toggle('hidden', subMode !== 'library');
  renderStudioTopBar();
  if (subMode === 'workbench') {
    renderStudioSetup();
    renderFlowPanel();
    renderStudioStreams();
    renderStudioAssumptions();
    renderStudioRight();
  } else if (subMode === 'staged') {
    stagedCtrl?.mount(els.stagedWrap);
  } else {
    renderStudioLibrary();
  }
}

function renderStudioLibrary() {
  setChildren(els.libWrap, renderBlendCardsBoard({ inStudio: true }));
}

function renderStudioTopBar() {
  const savedCount = blendsList.filter((b) => b.status !== 'archived').length;
  const hl = evalRes?.headline || {};
  const exportBtn = document.getElementById('btn-export');
  if (exportBtn && isCharybdisPopout()) {
    const label = subMode === 'staged' ? 'Export Plan .xlsx' : 'Export Blend .xlsx';
    exportBtn.querySelector('span').textContent = label;
    exportBtn.setAttribute('aria-label', label);
    exportBtn.title = subMode === 'staged' ? 'Download the visible plan, transfers, tank balances and quality checks' : 'Download an Excel Blend Sheet';
  }

  setChildren(els.modeBar,
    h('div', { class: 'coa-seg' },
      h('button', {
        class: `coa-seg-btn ${subMode === 'workbench' ? 'active' : ''}`,
        onclick: () => { subMode = 'workbench'; renderStudioAll(); },
      }, 'Blending Studio'),
      h('button', {
        class: `coa-seg-btn ${subMode === 'staged' ? 'active' : ''}`,
        title: 'Route supplies through shore tanks to multiple outgoing parcels',
        onclick: () => { subMode = 'staged'; renderStudioAll(); },
      }, 'Staged Plan'),
      h('button', {
        class: `coa-seg-btn ${subMode === 'library' ? 'active' : ''}`,
        onclick: () => { subMode = 'library'; loadBlendsLibrary().then(() => renderStudioAll()); },
      }, 'Saved Blends & Templates', savedCount ? h('span', { class: 'seg-count' }, String(savedCount)) : null)),

    subMode === 'workbench' ? [
    h('div', { class: 'chy-active-tag' },
      draft.blend_code
        ? h('span', { class: 'chy-code-pill' }, draft.blend_code)
        : h('span', { class: 'pill' }, 'Unsaved study'),
      draft.move_code
        ? h('button', {
            class: 'linkbtn small',
            title: 'Open tank allocation on the linked movement',
            onclick: () => openAllocation(draft.movement_id),
          }, `Linked: ${draft.move_code} →`)
        : null),

    h('div', { class: 'spacer' }),
    h('button', {
      class: 'btn',
      onclick: async () => {
        const todayIso = ctx?.today || state.meta?.today || '';
        draft = freshDraft(todayIso);
        if (ctx?.target_date !== draft.target_date || ctx?.excluded_movement_id != null) {
          await fetchContext(draft.target_date, null).catch(() => {});
        }
        seedStarterStreams();
        subMode = 'workbench';
        renderStudioAll();
        runEvaluate();
      },
    }, '+ New Study'),
    h('button', {
      class: 'btn',
      title: 'Save or update this study as a tracked Potential Blend in Scylla',
      onclick: () => saveCurrentBlend('potential'),
    }, 'Save Potential'),
    h('button', {
      class: 'btn',
      title: 'Save stream shares as a reusable 100%-basis recipe template',
      onclick: () => saveCurrentBlend('template'),
    }, 'Save % Template'),
    h('button', {
      class: 'btn',
      title: 'Send blended API, SG, Viscosity & volume to Scylla Adjustments calculator',
      onclick: () => routeToMainAdjust({
        api: hl.api,
        sg: hl.sg,
        visc: hl.visc50,
        qtyBbl: evalRes?.total_bbl || 0,
        label: `${draft.name} (${draft.blend_code || 'Charybdis'})`,
      }),
    }, 'Adjustments →'),
    h('button', {
      class: 'btn primary',
      title: 'Push as a Tank Transfer, Outbound Cargo/Parcel, or Shore Tank Allocation on Scylla',
      onclick: () => openPushToScheduleModal({
        ctx,
        draft: draftPayload(),
        onPushed: async (res) => {
          draft = savedBlendToDraft(res.blend);
          await fetchContext(draft.target_date, draft.movement_id).catch(() => {});
          fixStreamPairIndices();
          await refreshBoard();
          await loadBlendsLibrary();
          renderStudioAll();
        },
        onViewMove: openAllocation,
      }),
    }, 'Push to Scylla Schedule…'),
    ] : null);
}

const CORE_TARGET_SPEC_FIELDS = [
  { key: 'sulfur', label: 'Sulfur', unit: 'wt%', mode: 'max', phMax: '0.50' },
  { key: 'visc50', label: 'Visc @ 50°C', unit: 'cSt', mode: 'minmax', phMin: 'min', phMax: '380' },
  { key: 'api', label: 'API Gravity', unit: '°API', mode: 'minmax', phMin: '11.2', phMax: 'max' },
  { key: 'flash', label: 'Flash Point', unit: '°F', mode: 'min', scale: 'F', phMin: '140' },
  { key: 'pour', label: 'Pour Point', unit: '°F', mode: 'max', scale: 'F', phMax: '86' },
  { key: 'alsi', label: 'Al + Si', unit: 'ppm', mode: 'max', phMax: '60' },
  { key: 'water', label: 'Water', unit: 'vol%', mode: 'max', phMax: '0.50' },
  { key: 'tsp', label: SEDIMENT_ASSAYS.tsp, unit: 'wt%', mode: 'max', phMax: '0.10' },
];

function setTargetSpecBound(key, bound, rawStr, tempScale = null) {
  if (draft.spec_profile !== 'CUSTOM' || !draft.custom_limits)
    draft.custom_limits = resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits);
  draft.spec_profile = 'CUSTOM';
  const standard = els.configPanel.querySelector('[aria-label="Specification standard"]');
  if (standard) standard.value = 'CUSTOM';
  const cur = { ...(draft.custom_limits[key] || {}) };
  if (tempScale) cur.scale = tempScale;
  const n = parseNumber(rawStr);
  if (rawStr === '' || rawStr == null || !Number.isFinite(n)) {
    delete cur[bound];
  } else {
    cur[bound] = n;
  }
  if (cur.min == null && cur.max == null) {
    delete draft.custom_limits[key];
  } else {
    draft.custom_limits[key] = cur;
  }
  if (optUi.rulesOpen || optUi.objective === 'min_giveaway') renderStudioStreams();
  scheduleEvaluate();
}

function renderStudioSetup() {
  const tanks = ctx?.tanks || [];
  const grades = state.meta?.grades || ['LSFO', 'HSFO', 'VLSFO', 'CUTTERSTOCK'];
  const locations = state.meta?.locations || ['BOSTCO', 'HOFTI', 'MT AIRY'];
  const recvTk = tanks.find((t) => t.id === draft.receiving_tank_id) || null;
  const totBbl = evalRes?.total_bbl ?? draft.components.reduce((s, c) => s + (Number(c.volume_bbl) || 0), 0);
  const liveApi = evalRes?.headline?.api ?? 15.0;

  if (!draft._target_unit) draft._target_unit = 'BBL';
  if (draft._target_qty == null && draft.target_total_bbl != null) {
    draft._target_qty = draft._target_unit === 'KB'
      ? Math.round((draft.target_total_bbl / 1000) * 100) / 100
      : (draft._target_unit === 'MT'
          ? Math.round(draft.target_total_bbl / jsBblPerMt(liveApi))
          : draft.target_total_bbl);
  }

  // Target volume and allocation
  const fillVol = recvTk
    ? Math.round(draft.include_heel && draft.blend_mode === 'in_tank'
        ? (recvTk.net_safe_fill || recvTk.gross_safe_fill)
        : Math.max(0, (recvTk.net_safe_fill || recvTk.gross_safe_fill) - (recvTk.projected_bbl || 0)))
    : null;

  const targetUnit = draft._target_unit || 'BBL';
  const computeTargetBblFromQty = (qty, unit) => {
    if (!Number.isFinite(qty) || qty <= 0) return null;
    if (unit === 'KB') return Math.round(qty * 1000);
    if (unit === 'MT') return Math.round(qty * jsBblPerMt(evalRes?.headline?.api ?? 15.0));
    return Math.round(qty);
  };

  const targetVolInp = h('input', {
    type: 'text',
    class: 'num chy-target-vol-inp',
    'aria-label': 'Target volume',
    value: draft._target_qty ?? (draft.target_total_bbl ?? ''),
    placeholder: targetUnit === 'MT' ? 'e.g. 7,000' : (targetUnit === 'KB' ? 'e.g. 45' : 'e.g. 45,000'),
    oninput: (e) => {
      const n = parseNumber(e.target.value);
      draft._target_qty = Number.isFinite(n) && n > 0 ? n : null;
      draft.target_total_bbl = computeTargetBblFromQty(n, draft._target_unit || 'BBL');
      const eqEl = els?.configPanel?.querySelector('[data-role="mt-equiv"]');
      if (eqEl && draft._target_unit === 'MT') {
        eqEl.textContent = draft.target_total_bbl
          ? `≈ ${fmtNum(draft.target_total_bbl)} bbl @ ${(evalRes?.headline?.api ?? 15).toFixed(1)}°`
          : '';
      }
      updateLiveAllocBadge(evalRes?.total_bbl ?? totBbl);
      scheduleEvaluate();
    },
    onchange: () => {
      rebalanceStreamsForTarget(-1);
      renderStudioStreams();
      runEvaluate();
    },
  });

  const targetUnitSel = h('select', {
    class: 'chy-target-unit-sel',
    'aria-label': 'Target volume unit',
    title: 'Set Target Volume in Barrels (bbl), Thousand Barrels (kb), or Metric Tons (mt, dynamically converted at blended API)',
    onchange: (e) => {
      const nextU = e.target.value;
      const curBbl = draft.target_total_bbl;
      draft._target_unit = nextU;
      if (curBbl && curBbl > 0) {
        if (nextU === 'KB') draft._target_qty = Math.round((curBbl / 1000) * 100) / 100;
        else if (nextU === 'MT') draft._target_qty = Math.round(curBbl / jsBblPerMt(evalRes?.headline?.api ?? 15.0));
        else draft._target_qty = Math.round(curBbl);
      }
      renderStudioSetup();
      runEvaluate();
    },
  }, options([['BBL', 'bbl'], ['KB', 'kb'], ['MT', 'mt']], targetUnit));

  const applyTargetPreset = (qty, unit = targetUnit) => {
    draft._target_unit = unit;
    draft._target_qty = qty;
    draft.target_total_bbl = computeTargetBblFromQty(qty, unit);
    if (studioUi.lockTotalToTarget && draft.components.length >= 2) {
      scaleStreamsToTarget();
      return;
    }
    renderStudioSetup();
    renderStudioStreams();
    runEvaluate();
  };

  const volPresets = targetUnit === 'MT'
    ? [[2000, '2 kt', 'MT'], [5000, '5 kt', 'MT'], [7000, '7 kt', 'MT'], [15000, '15 kt', 'MT'], [30000, '30 kt', 'MT']]
    : (targetUnit === 'KB'
        ? [[15, '15 kb', 'KB'], [25, '25 kb', 'KB'], [45, '45 kb', 'KB'], [50, '50 kb', 'KB'], [150, '150 kb', 'KB']]
        : [[15000, '15 kb', 'BBL'], [25000, '25 kb', 'BBL'], [45000, '45 kb', 'BBL'], [50000, '50 kb', 'BBL'], [150000, '150 kb', 'BBL']]);

  const allocInfo = formatAllocSummary(totBbl);
  const canScale = draft.target_total_bbl && totBbl > 0 && Math.abs(draft.target_total_bbl - totBbl) > 25;

  const targetRow = h('div', { class: 'chy-target-row' },
    h('div', { class: 'chy-target-vol-box' },
      h('label', {}, 'Target volume'),
      targetVolInp,
      targetUnitSel),
    targetUnit === 'MT' && draft.target_total_bbl
      ? h('span', { class: 'chy-mt-equiv', dataset: { role: 'mt-equiv' } },
          `≈ ${fmtNum(draft.target_total_bbl)} bbl @ ${liveApi.toFixed(1)}°`)
      : null,
    h('select', { 'aria-label': 'Quick volume', onchange: e => {
      if (e.target.value === '') return;
      const [qty, , unit] = volPresets[Number(e.target.value)];
      applyTargetPreset(qty, unit);
    } }, options(volPresets.map(([, label], i) => [i, label]), '', { blank: true, blankLabel: 'Quick volume…' })),
    fillVol != null ? h('button', { class: 'btn xs',
      title: `Fill receiving tank to safe fill (${fmtNum(fillVol)} bbl)`,
      onclick: () => applyTargetPreset(fillVol, 'BBL'),
    }, `Fill ${recvTk.id}`) : null,
    h('span', {
      class: `chy-alloc-badge ${allocInfo.cls}`,
      dataset: { role: 'alloc-badge' },
    }, allocInfo.text),
    h('button', {
      type: 'button',
      class: `btn xs primary ${canScale ? '' : 'hidden'}`,
      dataset: { role: 'scale-btn' },
      title: 'Scale unlocked non-heel stream volumes proportionally to match Target Volume',
      onclick: () => scaleStreamsToTarget(),
    }, 'Scale to target'),
    h('div', { class: 'spacer' }),
    h('div', { class: 'chy-f' },
      h('label', {}, 'Blend Date'),
      h('div', { style: { display: 'inline-flex', gap: '4px', alignItems: 'center' } },
        h('input', {
          type: 'date',
          value: draft.target_date,
          title: 'Shore tank balances, drainable caps, heels, and specs update automatically to this blend date',
          onchange: async (e) => {
            draft.target_date = e.target.value;
            try {
              await fetchContext(draft.target_date, draft.movement_id);
              syncTankComponentsForDate();
              renderStudioSetup();
              renderStudioStreams();
              renderStudioAssumptions();
              runEvaluate();
            } catch (err) {
              toast(err.message, { kind: 'error' });
            }
          },
        }),
        (ctx?.today || state.meta?.today) && draft.target_date !== (ctx?.today || state.meta?.today)
          ? h('button', {
              type: 'button',
              class: 'btn xs',
              title: `Reset blend date to Today (${fmtDate(ctx?.today || state.meta?.today, true)})`,
              onclick: async () => {
                draft.target_date = ctx?.today || state.meta?.today;
                await fetchContext(draft.target_date, draft.movement_id);
                syncTankComponentsForDate();
                renderStudioSetup();
                renderStudioStreams();
                renderStudioAssumptions();
                runEvaluate();
              },
            }, 'Today')
          : null)));

  // Blend setup
  const modes = [
    ['in_tank', 'In-Tank', 'Shore tanks + heel into receiving tank'],
    ['inline_out', 'Inline Out', 'Multi-tank manifold onto cargo / parcel'],
    ['floating', 'Floating', 'Parcel-to-parcel or floating blend'],
    ['what_if', 'What-If', 'Unconstrained recipe & COA lab study'],
  ];
  const modeSeg = h('div', { class: 'chy-f' },
    h('label', {}, 'Blend Mode'),
    h('div', { class: 'chy-mode-seg' },
      modes.map(([code, shortLbl, desc]) => h('button', {
        type: 'button',
        class: `chy-mode-seg-btn ${draft.blend_mode === code ? 'active' : ''}`,
        'aria-pressed': String(draft.blend_mode === code),
        title: desc,
        onclick: () => {
          draft.blend_mode = code;
          if (code === 'in_tank' && !draft.receiving_tank_id && tanks.length) {
            const cand = tanks.find((t) => !draft.components.some((c) => c.tank_id === t.id)) || tanks[0];
            draft.receiving_tank_id = cand.id;
          }
          syncTankComponentsForDate({ keepSpecsIfSaved: true });
          fixStreamPairIndices();
          renderStudioSetup();
          renderStudioStreams();
          renderStudioAssumptions();
          runEvaluate();
        },
      }, shortLbl))));

  const recvChoices = tanks.map((t) => [
    t.id,
    `${t.id} (${t.grade} · bal ${fmtNum(t.projected_bbl)} · crit heel ${fmtNum(t.critical_heel)} · ullage ${fmtNum(t.ullage_bbl)} bbl)`,
  ]);
  const recvSel = h('select', {
    onchange: (e) => {
      draft.receiving_tank_id = e.target.value;
      syncHeelComponent({ preserveCustom: false });
      fixStreamPairIndices();
      renderStudioSetup();
      renderStudioStreams();
      renderStudioAssumptions();
      runEvaluate();
    },
  }, options(recvChoices, draft.receiving_tank_id, { blank: true, blankLabel: '— None / Outbound —' }));

  const heelChk = draft.receiving_tank_id && draft.blend_mode === 'in_tank'
    ? h('label', { class: 'chy-heel-toggle', title: 'Include receiving tank heel in blend calculation' },
        h('input', {
          type: 'checkbox',
          checked: !!draft.include_heel,
          onchange: (e) => {
            draft.include_heel = e.target.checked;
            syncHeelComponent();
            fixStreamPairIndices();
            renderStudioStreams();
            renderStudioAssumptions();
            runEvaluate();
          },
        }),
        'Include heel')
    : null;

  const metaRow = h('div', { class: 'chy-config-row' },
    modeSeg,
    h('div', { class: 'chy-f grow' },
      h('label', {}, 'Study Name'),
      h('input', {
        type: 'text',
        value: draft.name,
        maxlength: 100,
        oninput: (e) => { draft.name = e.target.value; },
      })),
    h('div', { class: 'chy-f' }, h('label', {}, 'Receiving Tank'), recvSel),
    heelChk,
    h('div', { class: 'chy-f' },
      h('label', {}, 'Grade'),
      h('select', {
        onchange: (e) => { draft.target_grade = e.target.value; renderFlowPanel(); },
      }, options(grades, draft.target_grade))),
    h('div', { class: 'chy-f' },
      h('label', {}, 'Location'),
      h('select', {
        onchange: (e) => { draft.location = e.target.value; renderFlowPanel(); },
      }, options(locations, draft.location))),
    h('div', { class: 'chy-f' },
      h('label', {}, 'Sell $/bbl'),
      h('input', {
        type: 'text',
        class: 'num',
        style: { width: '74px' },
        value: draft.sell_price_per_bbl ?? '',
        placeholder: 'opt.',
        oninput: (e) => {
          const n = parseNumber(e.target.value);
          draft.sell_price_per_bbl = Number.isFinite(n) ? n : null;
          scheduleEvaluate();
        },
      })));

  // Inline Editable Target Specs Bar
  const displayLimits = resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits);
  const coreKeys = new Set(CORE_TARGET_SPEC_FIELDS.map((f) => f.key));
  const extraKeys = Object.keys(displayLimits).filter((k) => !coreKeys.has(k));
  const catalog = ctx?.custom_catalog || {};
  const allSpecFields = [
    ...CORE_TARGET_SPEC_FIELDS,
    ...extraKeys.map((k) => {
      const meta = catalog[k] || { label: k, unit: '' };
      const curScale = displayLimits[k]?.scale || (meta.kind === 'temp' ? 'F' : null);
      return {
        key: k,
        label: SEDIMENT_ASSAYS[k] || meta.label || k,
        unit: meta.kind === 'temp' ? `°${curScale}` : (meta.unit || ''),
        mode: 'minmax',
        scale: curScale,
        phMin: 'min',
        phMax: 'max',
      };
    }),
  ];

  const specCells = allSpecFields.map((f) => {
    const lim = displayLimits[f.key] || {};
    const dispScale = (f.key === 'flash' || f.key === 'pour') && lim.scale ? `°${lim.scale}` : f.unit;
    const effScale = (f.key === 'flash' || f.key === 'pour') ? (lim.scale || f.scale || 'F') : f.scale;
    const hasVal = lim.min != null || lim.max != null;
    return h('div', { class: `chy-tspec-cell ${hasVal ? 'has-val' : ''}` },
      h('div', { class: 'lbl' },
        h('span', {}, f.label),
        h('span', { class: 'u' }, dispScale)),
      h('div', { class: 'chy-tspec-inputs' },
        (f.mode === 'min' || f.mode === 'minmax')
          ? h('input', {
              type: 'text',
              value: lim.min ?? '',
              placeholder: f.mode === 'min' ? `≥ ${f.phMin || 'min'}` : (f.phMin || 'min'),
              title: `${f.label} minimum (${dispScale})`,
              oninput: (e) => {
                setTargetSpecBound(f.key, 'min', e.target.value, effScale);
                e.target.closest('.chy-tspec-cell')?.classList.toggle('has-val', !!(draft.custom_limits?.[f.key]));
              },
            })
          : null,
        f.mode === 'minmax' ? h('span', { class: 'muted small' }, '–') : null,
        (f.mode === 'max' || f.mode === 'minmax')
          ? h('input', {
              type: 'text',
              value: lim.max ?? '',
              placeholder: f.mode === 'max' ? `≤ ${f.phMax || 'max'}` : (f.phMax || 'max'),
              title: `${f.label} maximum (${dispScale})`,
              oninput: (e) => {
                setTargetSpecBound(f.key, 'max', e.target.value, effScale);
                e.target.closest('.chy-tspec-cell')?.classList.toggle('has-val', !!(draft.custom_limits?.[f.key]));
              },
            })
          : null));
  });

  const overlaysList = ctx?.counterparty_overlays?.length ? ctx.counterparty_overlays : COUNTERPARTY_OVERLAYS_FALLBACK;
  const applyOverlay = (ov) => {
    draft.custom_limits = resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits);
    draft.spec_profile = 'CUSTOM';
    if (ov.base_preset && TARGET_SPEC_PRESETS[ov.base_preset]) {
      const bp = TARGET_SPEC_PRESETS[ov.base_preset];
      draft.custom_limits = cloneObj(bp.limits);
      if (bp.grade) draft.target_grade = bp.grade;
      optUi.activeTypicals = bp.typicals ? cloneObj(bp.typicals) : null;
    }
    if (ov.limits_patch) {
      draft.custom_limits = draft.custom_limits || {};
      for (const [k, patch] of Object.entries(ov.limits_patch)) {
        draft.custom_limits[k] = { ...(draft.custom_limits[k] || {}), ...cloneObj(patch) };
      }
    }
    if (ov.forbid_h2s_scavenger) optUi.forbidH2sScavenger = true;
    if (ov.delivery_temp_f != null) optUi.deliveryTempF = Number(ov.delivery_temp_f);
    if (ov.soft_specs?.length) {
      optUi.softSpecs = Array.from(new Set([...(optUi.softSpecs || []), ...ov.soft_specs]));
    }
    if (ov.econ_sliders) {
      optUi.econSliders = { ...(optUi.econSliders || {}), ...ov.econ_sliders };
    }
    renderStudioSetup();
    renderStudioStreams();
    runEvaluate();
    toast(ov.note || `Applied ${ov.label} overlay`, { kind: 'info' });
  };

  const targetSpecsBar = h('div', { class: 'chy-tspec-bar' },
    h('div', { class: 'chy-tspec-head' },
      h('span', { class: 'chy-tspec-title' }, 'Targets'),
      h('select', { 'aria-label': 'Load target preset', onchange: e => {
        const pr = TARGET_SPEC_PRESETS[e.target.value];
        if (!pr) return;
        draft.spec_profile = pr.profile || 'CUSTOM';
        draft.custom_limits = cloneObj(pr.limits);
        if (pr.grade) draft.target_grade = pr.grade;
        optUi.activeTypicals = pr.typicals ? cloneObj(pr.typicals) : null;
        renderStudioSetup();
        if (optUi.rulesOpen || optUi.objective === 'min_giveaway') renderStudioStreams();
        runEvaluate();
      } }, options(Object.entries(TARGET_SPEC_PRESETS).map(([code, pr]) => [code, pr.label]), '',
        { blank: true, blankLabel: 'Load preset…' })),
      h('select', { 'aria-label': 'Apply counterparty overlay', onchange: e => {
        if (e.target.value !== '') applyOverlay(overlaysList[Number(e.target.value)]);
      } }, h('option', { value: '' }, 'Apply counterparty…'),
        overlaysList.map((ov, i) => h('option', { value: i, title: ov.note || '' },
          ov.deal_ref ? `${ov.label} · ${ov.deal_ref}` : ov.label))),
      (ctx?.profiles || []).some((p) => p.iso_edition)
        ? h('select', {
            class: 'small',
            title: 'Select full ISO 8217:2024 (7th Ed), ISO 8217:2010 (4th Ed), or Platts specification standard',
            value: draft.spec_profile || 'CUSTOM',
            'aria-label': 'Specification standard',
            onchange: (e) => {
              const selCode = e.target.value || 'CUSTOM';
              draft.custom_limits = selCode === 'CUSTOM'
                ? resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits) : {};
              draft.spec_profile = selCode;
              renderStudioSetup();
              if (optUi.rulesOpen || optUi.objective === 'min_giveaway') renderStudioStreams();
              runEvaluate();
            },
          }, [
            h('option', { value: 'CUSTOM' }, 'Standard: Custom / Inline'),
            ...(ctx?.profiles || []).filter((p) => p.code !== 'CUSTOM').map((p) =>
              h('option', { value: p.code }, p.short_name || p.name)),
          ])
        : null,
      h('button', {
        type: 'button',
        class: 'btn xs',
        onclick: () => {
          const edit = { custom_limits: resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits) };
          openCustomLimitsDialog({ ctx, draft: edit,
            onLimitsUpdated: () => {
              draft.custom_limits = edit.custom_limits;
              draft.spec_profile = 'CUSTOM';
              renderStudioSetup();
              if (optUi.rulesOpen || optUi.objective === 'min_giveaway') renderStudioStreams();
              runEvaluate();
            },
          });
        },
      }, 'Add specification…'),
      studioUi.limitsOpen && Object.keys(displayLimits).length
        ? h('button', {
            type: 'button',
            class: 'linkbtn small',
            onclick: () => {
              draft.spec_profile = 'CUSTOM';
              draft.custom_limits = {};
              optUi.activeTypicals = null;
              renderStudioSetup();
              if (optUi.rulesOpen || optUi.objective === 'min_giveaway') renderStudioStreams();
              runEvaluate();
            },
          }, 'Clear targets')
        : null,
      h('div', { class: 'spacer' }),
      h('button', { class: 'btn xs', 'aria-expanded': String(studioUi.limitsOpen),
        onclick: () => { studioUi.limitsOpen = !studioUi.limitsOpen; renderStudioSetup(); },
      }, studioUi.limitsOpen ? 'Hide limits' : `Edit limits (${Object.keys(displayLimits).length})`)),
    studioUi.limitsOpen ? h('div', { class: 'chy-tspec-grid' }, specCells) : null);

  setChildren(els.configPanel, targetRow, metaRow, targetSpecsBar);
}

function describeDraw(note, tank) {
  const amount = draft.components.reduce((sum, c) =>
    sum + (c.source_kind === 'TANK' && c.tank_id === tank.id ? physicalBbl(c) : 0), 0);
  const remaining = tank.projected_bbl - amount;
  const over = amount - tankDrainCap(tank);
  const strip = amount > 0 && remaining < tank.min_circ;
  note.className = over > 0 ? 'neg' : strip ? 'chy-caution' : '';
  note.textContent = over > 0 ? `${fmtNum(over, 3)} bbl over drainable`
    : `${fmtNum(remaining, 3)} bbl left${strip ? ' · below min circ' : ''}`;
}

function deltaText(now, old, digits, suffix = '') {
  if (!Number.isFinite(now) || !Number.isFinite(old)) return '';
  const delta = Number((now - old).toFixed(digits));
  return delta ? `${delta > 0 ? '+' : '−'}${Math.abs(delta)}${suffix}` : '';
}

// References belong to one study. Restore quantities only, never old prices,
// assays or constraints, and only while the same physical sources are editable.
function referenceContext() {
  return JSON.stringify([draft.target_date, draft.blend_mode, draft.receiving_tank_id, draft.model_config,
    draft.target_total_bbl, draft.components.map((c, i) => [
      recipeStreamKey(c, i), c.min_bbl, c.max_bbl, c.is_fixed, c.bbl_per_unit, c.specs,
      c.is_fixed ? physicalBbl(c) : null,
    ])]);
}

function renderFlowPanel() {
  if (!els?.flowPanel) return;
  els.flowPanel.classList.toggle('is-collapsed', !!studioUi.flowCollapsed);
  const current = () => evaluatedRecipe === draft && evalRes && evaluatedSeq === evalSeq;
  const result = current() ? evalRes : null;
  const hl = result?.headline || {};
  const ref = references.get(draft);
  const econ = result?.economics;
  const readings = [
    ['Volume', result?.total_bbl, ' bbl', 0], ['Sulfur', hl.sulfur, '%', 3],
    ['Visc 50°C', hl.visc50, ' cSt', 1], ['API', hl.api, '°', 2],
    ['Cost / bbl', econ?.all_costed ? econ.avg_cost_per_bbl : null, '', 2],
    ['Margin / bbl', econ?.all_costed ? econ.margin_per_bbl : null, '', 2],
  ];
  function refreshReference() {
    renderFlowPanel();
    if (current()) updateInlineStreamShares(evalRes);
  }
  const referenceControls = ref ? [
    h('button', { class: 'btn sm', disabled: !result || ref.context !== referenceContext(),
      title: 'Restore quantities only. Requires the same sources, stock limits, locks and volume basis.',
      onclick: () => {
        if (!current() || ref.context !== referenceContext()) return;
        rememberRecipe('Restore reference draws');
        optUi.lastResult = null;
        draft.components.forEach((c, i) => Object.assign(c, ref.sources[i].entry));
        renderStudioStreams();
        runEvaluate();
      },
    }, 'Restore draws'),
    h('button', { class: 'btn sm', onclick: () => { references.delete(draft); refreshReference(); } }, 'Clear reference'),
  ] : h('button', { class: 'btn sm', disabled: !result || !draft.components.length,
    title: 'Capture draws, quality and economics for comparison during this study',
    onclick: () => {
      if (!current()) return;
      references.set(draft, { context: referenceContext(), readings: readings.map(r => r[1]),
        sources: draft.components.map((c, i) => ({
          key: recipeStreamKey(c, i), bbl: physicalBbl(c),
          entry: { input_qty: c.input_qty, input_unit: c.input_unit, volume_bbl: c.volume_bbl, _heelBasis: c._heelBasis },
        })) });
      refreshReference();
    },
  }, 'Set reference');
  const headBar = h('div', { class: 'chy-flow-head' },
    h('div', { class: 'chy-readout' }, readings.map(([label, n, unit, dp], i) => {
      const display = val => val == null ? '—' : `${i >= 4 ? '$' : ''}${fmtNum(val, dp)}${unit}`;
      return h('div', { class: 'chy-reading' }, h('span', {}, label), h('b', {}, display(n)),
        ref ? h('small', {}, `Ref ${display(ref.readings[i])} `,
          h('strong', {}, deltaText(n, ref.readings[i], dp))) : null);
    })),
    h('div', { class: 'chy-reference' }, referenceControls),
    h('div', { class: 'chy-jumps' },
    h('button', { class: 'linkbtn small', 'aria-expanded': String(!studioUi.flowCollapsed),
      onclick: () => { studioUi.flowCollapsed = !studioUi.flowCollapsed; renderFlowPanel(); },
    }, studioUi.flowCollapsed ? 'Show flow diagram' : 'Hide flow diagram'),
      [['Setup', els.modeBar], ['Streams', els.streamsPanel], ['Quality', els.qualitySlot], ['Assumptions', els.assumptionsPanel],
       ['Compatibility', els.compatSlot], ['Sensitivity', els.sensitivityRow]].map(([name, panel]) =>
        h('button', { class: 'linkbtn small', onclick: () => panel.scrollIntoView({ block: 'start' }) }, name))));

  setChildren(
    els.flowPanel,
    headBar,
    studioUi.flowCollapsed
      ? null
      : renderBlendFlowSvg({
          draft,
          evalRes,
          onClickStream: (idx) => {
            const c = draft.components[idx];
            if (c) editStreamSpecs(c);
          },
        }),
  );
}

function renderStudioStreams() {
  const tanks = ctx?.tanks || [];
  const entryUnit = draft.quantity_entry_unit = preferredEntryUnit(draft);
  const unitLabel = entryOptions.find(([u]) => u === entryUnit)[1];
  for (const c of draft.components) c.volume_bbl = physicalBbl(c);
  const inBlendTanks = new Set(draft.components.filter((c) => c.source_kind === 'TANK').map((c) => c.tank_id));
  const tgtVol = draft.target_total_bbl && draft.target_total_bbl > 0 ? Number(draft.target_total_bbl) : null;
  const flexNonHeelCount = draft.components.filter((c) => c.source_kind !== 'HEEL' && !c.is_fixed).length;
  const activeSlackIdx = getEffectiveSlackIdx(-1);

  const palette = h('div', { class: 'chy-tank-palette' },
    h('div', { class: 'chy-tank-choices' },
    tanks.map((t) => {
      const active = inBlendTanks.has(t.id);
      const cap = tankDrainCap(t);
      const kb = Math.round(cap / 1000);
      const sTxt = t.coa?.sulfur != null ? `${t.coa.sulfur.toFixed(2)}%S` : t.coa ? 'S —' : 'no COA';
      const basisNote = t.coa?.sample_date ? ` · Last COA ${fmtDate(t.coa.sample_date)}` : '';
      return h('button', {
        type: 'button',
        class: `chy-tank-chip ${active ? 'in-blend' : ''}`,
        title: `Tank ${t.id} (${t.grade}) as of ${fmtDate(draft.target_date, true)}${basisNote}\nBook: ${fmtNum(t.projected_bbl)} bbl · Drainable: ${fmtNum(cap)} bbl\nCrit Heel: ${fmtNum(t.critical_heel)} bbl · Min Circ: ${fmtNum(t.min_circ)} bbl\nAPI ${t.coa?.api ?? '—'} · Visc ${t.coa?.visc50 ?? '—'} cSt · S ${t.coa?.sulfur ?? '—'}%`,
        onclick: () => {
          if (active) {
            const idx = draft.components.findIndex((c) => c.source_kind === 'TANK' && c.tank_id === t.id);
            const inp = els.streamsPanel.querySelector(`.chy-stream-card[data-idx="${idx}"] .chy-qty-inp`);
            inp?.focus();
            toast(`Tank ${t.id} is already in blend — adjust its slider below`);
          } else {
            addTankStream(t);
          }
        },
      }, h('b', {}, `${active ? '✓' : '+'} ${t.id} `, h('small', {}, t.grade)),
        h('span', {}, `${kb} kb · ${sTxt}`));
    })),
    h('button', {
      class: 'btn xs',
      title: 'Pull a saved blend from your Library as an input stream into this blend',
      onclick: () => openCarrierPickerModal({
        ctx,
        blends: blendsList,
        excludeBlendId: draft.id,
        initialTab: 'blends',
        onAddStream: appendStream,
      }),
    }, '+ Saved Blend…'),
    h('button', {
      class: 'btn xs',
      onclick: () => openCarrierPickerModal({
        ctx,
        blends: blendsList,
        excludeBlendId: draft.id,
        initialTab: 'units',
        onAddStream: appendStream,
      }),
    }, '+ Cargo / Parcel COA…'),
    h('button', {
      class: 'btn xs',
      onclick: () => openSpotStreamModal({ onPickFile: () => els.filePicker.click(), onAddStream: appendStream }),
    }, '+ Spot / Broker COA…'));

  const cards = draft.components.map((c, idx) => {
    const evalComp = evalRes?.components?.[idx] || null;
    const isHeel = c.source_kind === 'HEEL';
    const locked = !!c.is_fixed;
    const isSlack = !isHeel && !locked && studioUi.lockTotalToTarget && tgtVol && flexNonHeelCount >= 3 && idx === activeSlackIdx;
    const color = streamColor(c, idx);
    const curBbl = c.volume_bbl;
    const tkOnDate = (c.source_kind === 'TANK' || isHeel) && c.tank_id ? tanks.find((t) => t.id === c.tank_id) : null;
    const activeFloorCap = tkOnDate ? tankDrainCap(tkOnDate) : null;
    const drawNote = h('span', { dataset: { role: 'draw-note' } });
    if (tkOnDate && !isHeel && draft.blend_mode !== 'what_if') describeDraw(drawNote, tkOnDate);
    const capRef = isHeel
      ? Math.max(curBbl, Math.round(tkOnDate?.projected_bbl || 0), Math.round(tkOnDate?.min_circ || 0), 5000)
      : (c.max_bbl != null
          ? Math.max(0, c.max_bbl)
          : Math.max(tgtVol || 60000, Math.ceil(Math.max(curBbl * 1.6, 40000) / 5000) * 5000));
    const sliderMax = Math.max(capRef || 1000, tgtVol ? Math.min(tgtVol, capRef || tgtVol) : 0, curBbl, 1000);
    const sliderStep = sliderMax <= 15000 ? 100 : (sliderMax <= 60000 ? 250 : 500);

    const entryField = (unit, cls) => {
      let original;
      return h('input', {
        type: 'text', inputmode: 'decimal', class: `num ${cls}`,
        'aria-label': `${c.label} quantity (${unit === 'PCT' ? '%' : unit.toLowerCase()})`,
        value: quantityText(c, unit),
        onfocus: () => { original = new Map(draft.components.map(row => [row, {
          volume_bbl: row.volume_bbl, input_qty: row.input_qty, input_unit: row.input_unit, bbl_per_unit: row.bbl_per_unit,
        }])); },
        oninput: (e) => {
          const n = parseEntry(e.target.value);
          if (n == null) return; // A blank, "." etc. is not zero.
          if (isHeel) c._heelBasis = 'custom';
          setQuantity(c, n, unit);
          rebalanceStreamsForTarget(idx, original);
          refreshQuantityControls(idx);
          scheduleEvaluate();
        },
        onblur: (e) => {
          original = null;
          e.target.value = quantityText(c, unit);
          resumeQuietRefresh();
          if (pendingMassTarget) { pendingMassTarget = false; scheduleEvaluate(); }
        },
        onkeydown: (e) => { if (e.key === 'Enter') e.target.blur(); },
      });
    };
    const qtyInp = entryField(entryUnit, 'chy-qty-inp');

    const applyBarrels = (bblVal, immediate = false, heelBasis = 'custom', skipRebalance = false) => {
      const v = Math.max(0, Math.round(bblVal));
      if (isHeel) c._heelBasis = heelBasis;
      setQuantity(c, v, 'BBL');
      refreshQuantityControls(idx);
      if (!skipRebalance || isHeel) rebalanceStreamsForTarget(idx);
      if (immediate) runEvaluate();
      else scheduleEvaluate();
    };

    const sliderInp = h('input', {
      type: 'range',
      class: 'chy-vol-slider',
      'aria-label': `${c.label || 'Stream'} draw in barrels`,
      min: 0,
      max: sliderMax,
      step: sliderStep,
      value: Math.min(sliderMax, curBbl),
      disabled: !isHeel && locked,
      oninput: (e) => applyBarrels(Number(e.target.value), false, 'custom', false),
    });

    const fillRemVal = () => {
      const others = draft.components.reduce((s, oc, oi) => (oi === idx ? s : s + (Number(oc.volume_bbl) || 0)), 0);
      const rem = tgtVol ? Math.max(0, tgtVol - others) : capRef;
      return c.max_bbl != null && draft.blend_mode !== 'what_if' ? Math.min(c.max_bbl, rem) : rem;
    };

    const presetDefs = isHeel
      ? [
          [`Crit Heel (${fmtNum((tkOnDate?.critical_heel || 0) / 1000, 1)}k)`, () => tkOnDate?.critical_heel || 0, 'crit_heel', 'Strip receiving tank down to its unpumpable critical heel before blending', true],
          [`Min Circ (${fmtNum((tkOnDate?.min_circ || 0) / 1000, 1)}k)`, () => tkOnDate?.min_circ || 0, 'min_circ', 'Set heel to minimum circulation floor', true],
          [`Projected (${fmtNum((tkOnDate?.projected_bbl || 0) / 1000, 1)}k)`, () => tkOnDate?.projected_bbl || 0, 'projected', `Use projected tank balance on ${fmtDate(draft.target_date, true)}`, true],
          ['0', () => 0, 'custom', 'Empty tank (0 bbl heel)', true],
        ]
      : [
          ['0', () => 0, 'custom', '0 bbl', false],
          ...(tgtVol
            ? [
                ['25% Tgt', () => Math.min(capRef, tgtVol * 0.25), 'custom', `25% of ${fmtNum(tgtVol)} bbl target`, false],
                ['50% Tgt', () => Math.min(capRef, tgtVol * 0.5), 'custom', `50% of ${fmtNum(tgtVol)} bbl target`, false],
                ['Fill Rem', fillRemVal, 'custom', `Fill remaining barrels needed to reach ${fmtNum(tgtVol)} bbl Target Volume`, true],
              ]
            : [
                ['25%', () => capRef * 0.25, 'custom', '25%', false],
                ['50%', () => capRef * 0.5, 'custom', '50%', false],
              ]),
          ...(tkOnDate && tkOnDate.above_min_circ_bbl > 0 && tkOnDate.above_min_circ_bbl < capRef - 10
            ? [['Above Circ', () => tkOnDate.above_min_circ_bbl, 'custom', `Draw down to Min Circulation (${fmtNum(tkOnDate.min_circ)} bbl)`, false]]
            : []),
          [tkOnDate ? 'Max (To Heel)' : 'Max', () => capRef, 'custom', tkOnDate ? `Full drain down to ${fmtNum(tkOnDate.critical_heel)} bbl critical heel` : 'Max', false],
        ];

    const presetBtns = h('div', { class: 'chy-preset-btns' },
      presetDefs.map(([lbl, getVal, basisTag, tip, skipRebal]) =>
        h('button', {
          type: 'button',
          class: 'chy-preset-btn',
          title: tip || '',
          disabled: !isHeel && locked,
          onclick: () => applyBarrels(getVal(), true, basisTag, !!skipRebal),
        }, lbl)));

    const qMap = extractQuickSpecMap(c.specs || []);
    const viscSrc = viscositySource(c, draft.model_config || {});
    const chip = (lbl, val, cls = '', title = '') => (val != null && val !== '' ? h('span', { class: `chy-mini-spec ${cls}`, title }, `${lbl} `, h('b', {}, String(val))) : null);
    const srcBadge = c.source_kind === 'COUNTERPARTY_AVG' ? 'AVG' : (c.source_kind === 'ADHOC' ? 'SPOT' : c.source_kind);
    const srcBlend = c.source_kind === 'BLEND' && c.source_blend_id
      ? blendsList.find((b) => b.id === c.source_blend_id)
      : null;
    const srcBlendDrifted = !!(srcBlend && Array.isArray(srcBlend.predicted_specs) && srcBlend.predicted_specs.length
      && specsFingerprintDiffers(srcBlend.predicted_specs, c.specs));
    const previous = references.get(draft)?.sources[idx];

    return h('div', {
      class: `chy-stream-card ${isHeel ? 'is-heel' : ''}`,
      style: { borderLeftColor: color },
      dataset: { idx },
    },
      h('div', { class: 'chy-sc-top' },
        h('span', {
          class: `chy-src-badge chy-src-${c.source_kind}`,
          title: [srcBlend ? `Saved blend ${srcBlend.blend_code} (${srcBlend.name})` : '',
            ...Object.keys(SOURCE_FIELDS).filter((k) => c[k] != null && c[k] !== '').map((k) => `${SOURCE_FIELDS[k]}: ${c[k]}`)].filter(Boolean).join('\n'),
        }, srcBadge),
        h('input', {
          type: 'text',
          class: 'chy-stream-name',
          value: c.label || '',
          oninput: (e) => { c.label = e.target.value; renderFlowPanel(); renderStudioAssumptions(); },
        }),
        srcBlendDrifted
          ? h('button', {
              type: 'button',
              class: 'btn xs',
              title: `Saved blend ${srcBlend.blend_code} (${srcBlend.name}) has updated predicted specs — click to sync this input stream`,
              onclick: () => {
                c.specs = JSON.parse(JSON.stringify(srcBlend.predicted_specs));
                c.source_forecast_id = srcBlend.latest_forecast_id ?? null;
                c.source_evidence = 'predicted';
                if (c.cost_per_bbl == null && srcBlend.economics?.avg_cost_per_bbl != null) {
                  c.cost_per_bbl = Number(Number(srcBlend.economics.avg_cost_per_bbl).toFixed(2));
                }
                c._baseSpecs = null;
                ensureBaseSpecs(c);
                renderStudioStreams();
                renderStudioAssumptions();
                runEvaluate();
                toast(`Synced ${srcBlend.blend_code} specs into ${c.label}`);
              },
            }, '↻ Sync Blend')
          : null,
        !isHeel && !locked && studioUi.lockTotalToTarget && tgtVol && flexNonHeelCount >= 3
          ? h('button', {
              type: 'button',
              class: `chy-slack-btn ${isSlack ? 'is-slack' : ''}`,
              title: isSlack
                ? 'Active Balance Stream: absorbs volume changes when dragging other sliders to hold Target Volume constant'
                : 'Click to designate this stream as the Balance / Slack stream when Lock Total to Target is enabled',
              onclick: () => {
                studioUi.slackIdx = idx;
                rebalanceStreamsForTarget(-1);
                renderStudioStreams();
                runEvaluate();
              },
            }, isSlack ? 'Balancing' : 'Set Balance')
          : null,
        h('div', { class: 'spacer' }),
        !isHeel && railLot(c) ? h('label', { class: 'chy-inline-pair', title: 'Rail lot count; component entry units above apply to the entire recipe.' },
          'cars', entryField('CARS', 'chy-car-count chy-cost-inp')) : null,
        !isHeel && railLot(c)
          ? h('label', { class: 'chy-inline-pair', title: 'Barrels per railcar / discrete lot (default 550 bbl/car)' },
              'bbl/car',
              h('input', {
                type: 'text',
                class: 'num chy-cost-inp',
                value: c.bbl_per_unit ?? 550,
                onchange: (e) => {
                  const n = parseEntry(e.target.value);
                  if (!(n > 0)) { e.target.value = String(c.bbl_per_unit || 550); return; }
                  c.bbl_per_unit = n;
                  if (String(c.input_unit || '').toUpperCase() === 'CARS' && c.input_qty != null) {
                    c.volume_bbl = physicalBbl(c);
                    rebalanceStreamsForTarget(idx);
                  }
                  refreshQuantityControls(idx);
                  scheduleEvaluate();
                },
              }))
          : null,
        h('details', { class: 'chy-constraints' },
          h('summary', {}, 'Limits'),
          h('div', { class: 'chy-limits-row' },
        !isHeel
          ? h('label', { class: 'chy-inline-pair', title: 'Minimum barrels required from this stream (default 0)' },
              'Min',
              h('input', {
                type: 'text',
                class: 'num chy-bound-inp',
                value: c.min_bbl ?? '',
                placeholder: '0',
                oninput: (e) => {
                  const n = parseNumber(e.target.value);
                  c.min_bbl = Number.isFinite(n) && n >= 0 ? n : null;
                  scheduleEvaluate();
                },
              }))
          : null,
        h('label', { class: 'chy-inline-pair', title: 'Maximum drainable / parcel barrels available' },
          'Max bbl',
          h('input', {
            type: 'text',
            class: 'num chy-bound-inp',
            value: c.max_bbl ?? '',
            placeholder: 'no cap',
            oninput: (e) => {
              const n = parseNumber(e.target.value);
              c.max_bbl = Number.isFinite(n) && n >= 0 ? n : null;
              scheduleEvaluate();
            },
          })))),
        h('label', { class: 'chy-inline-pair', title: 'Optional $/bbl stream cost for blend economics' },
          '$/bbl',
          h('input', {
            type: 'text',
            class: 'num chy-cost-inp',
            value: c.cost_per_bbl ?? '',
            placeholder: 'cost',
            oninput: (e) => {
              const n = parseNumber(e.target.value);
              c.cost_per_bbl = Number.isFinite(n) ? n : null;
              scheduleEvaluate();
            },
          })),
        !isHeel
          ? h('button', {
              type: 'button',
              class: `chy-prio-chip ${c.h2s_scavenger_treated ? 'conserve' : ''}`,
              style: c.h2s_scavenger_treated ? { borderColor: '#d97706', background: '#fef3c7', color: '#92400e', fontWeight: '700' } : { opacity: '0.68' },
              title: c.h2s_scavenger_treated
                ? 'Flagged H₂S scavenger-treated (excluded when "Forbid H₂S scavenger" guard is enabled — click to clear)'
                : 'Mark stream as H₂S scavenger-treated (for Valero / P66 Pajaritos untreated-H₂S guard)',
              onclick: () => {
                c.h2s_scavenger_treated = !c.h2s_scavenger_treated;
                renderStudioStreams();
                runEvaluate();
              },
            }, c.h2s_scavenger_treated ? 'H₂S treated' : 'H₂S treatment')
          : null,
        h('button', {
          type: 'button',
          class: `chy-lock-btn ${locked ? 'locked' : ''}`,
          'aria-pressed': String(locked),
          title: locked ? 'Pinned (held fixed during auto-balance & Scale to Target — click to unpin)' : 'Pin volume to hold this stream fixed',
          onclick: () => { c.is_fixed = !c.is_fixed; renderStudioStreams(); scheduleEvaluate(); },
        }, locked ? 'Pinned' : 'Pin'),
        !isHeel
          ? h('button', {
              type: 'button',
              class: 'btn xs danger',
              title: 'Remove stream',
              onclick: () => {
                draft.components.splice(idx, 1);
                if (studioUi.slackIdx === idx) studioUi.slackIdx = null;
                else if (studioUi.slackIdx > idx) studioUi.slackIdx--;
                rebalanceStreamsForTarget(-1);
                fixStreamPairIndices();
                renderStudioSetup();
                renderStudioStreams();
                renderStudioAssumptions();
                runEvaluate();
              },
            }, '✕')
          : null),

      h('div', { class: 'chy-sc-controls' },
        h('div', { class: 'chy-slider-wrap' },
          sliderInp,
          h('div', { class: 'chy-slider-ticks' },
            presetBtns,
            isHeel
              ? h('span', {}, tkOnDate ? `Crit Heel ${fmtNum(tkOnDate.critical_heel)} · Circ ${fmtNum(tkOnDate.min_circ)} · Book ${fmtNum(tkOnDate.projected_bbl)} bbl` : `${fmtNum(curBbl)} bbl`)
              : (tkOnDate && draft.blend_mode !== 'what_if'
                ? h('span', {}, `${fmtNum(activeFloorCap)} available · `, drawNote)
                : h('span', {}, `0–${fmtNum(c.max_bbl ?? sliderMax)} bbl`)))),
        h('label', { class: 'chy-qty-group' }, qtyInp, unitLabel),
        h('div', { class: 'chy-share-readout' },
          h('b', { dataset: { role: 'bbl' } }, `${fmtNum(curBbl)} bbl`),
          h('span', { dataset: { role: 'pct' } },
            `${(evalComp?.vol_pct ?? 0).toFixed(1)}% vol · ${(evalComp?.mass_pct ?? 0).toFixed(1)}% wt`),
          h('small', { dataset: { role: 'reference-delta' } },
            previous?.key === recipeStreamKey(c, idx) ? deltaText(curBbl, previous.bbl, 2, ' bbl') : ''))),

      h('div', { class: 'chy-sc-foot' },
        h('button', {
          type: 'button', class: 'chy-stream-specs',
          title: 'Click to view or edit full COA specs on this stream',
          onclick: () => editStreamSpecs(c),
        },
          (c.specs || []).length
            ? [
                chip('API', qMap.api || evalComp?.api),
                chip(viscSrc.evidence === 'estimated' ? 'V50 est.' : 'V50', qMap.visc50 || viscSrc.value_cst,
                  viscSrc.evidence === 'estimated' ? 'warn' : '', viscositySourceLabel(viscSrc)),
                chip('S', qMap.sulfur ? `${qMap.sulfur}%` : null),
                chip('FP', qMap.flash ? `${qMap.flash}°F` : null),
                chip('PP', qMap.pour ? `${qMap.pour}°F` : null),
                chip('Al+Si', qMap.alsi),
                chip('SBN', qMap.sbn ?? evalComp?.sbn),
                chip('IN', qMap.in_num ?? evalComp?.in_num),
                chip('P-val', qMap.p_value ?? evalComp?.p_value, Number(qMap.p_value ?? evalComp?.p_value) <= 1.25 ? 'warn' : ''),
                chip('Spot', (qMap.spot_test ?? evalComp?.spot_test) != null ? `#${String(qMap.spot_test ?? evalComp?.spot_test).replace(/^#/, '')}` : null,
                  Number(String(qMap.spot_test ?? evalComp?.spot_test ?? '').replace(/^#/, '')) >= 3 ? 'warn' : ''),
                chip('Anil', (qMap.aniline ?? evalComp?.aniline_f) != null ? `${qMap.aniline ?? evalComp?.aniline_f}°F` : null),
                h('span', { dataset: { role: 'sediment-inputs' }, style: { display: 'contents' } }, inputAssayChips(c)),
                c._customSpecsEdited ? h('span', { class: 'chy-mini-spec warn' }, '● COA overridden') : null,
                h('span', { class: 'chy-mini-spec edit' }, 'Edit COA'),
              ]
            : h('span', { class: 'chy-mini-spec warn' }, '+ Enter COA specs…')),
        h('label', {
          class: 'chy-role-wrap',
          title: 'Desk solvency role for compatibility screening (auto-inferred from COA/name when left on Auto)',
          onclick: (e) => e.stopPropagation(),
        },
          h('select', {
            class: `chy-role-sel role-${c.solvency_role || evalComp?.solvency_role_effective || 'none'}`,
            'aria-label': `Solvency role for ${c.label || `Stream ${idx + 1}`}`,
            onchange: (e) => {
              c.solvency_role = e.target.value;
              renderStudioStreams();
              runEvaluate({ syncMassTarget: false });
            },
          }, options([
            ['', evalComp?.solvency_role_source === 'inferred' && evalComp?.solvency_role_effective
              ? `Auto (${evalComp.solvency_role_effective})`
              : 'Role: Auto'],
            ['stabilizer', 'Stabilizer'],
            ['asphaltenic', 'Asphaltenic'],
            ['neutral', 'Neutral'],
            ['paraffinic', 'Paraffinic'],
          ], c.solvency_role || '')))));
  });

  setChildren(els.streamsPanel,
    h('h3', {},
      `Streams (${draft.components.length})`,
      tgtVol
        ? h('button', {
            type: 'button',
            class: `chy-lock-tot-pill ${studioUi.lockTotalToTarget ? 'on' : ''}`,
            'aria-pressed': String(studioUi.lockTotalToTarget),
            title: studioUi.lockTotalToTarget
              ? `Auto-balancing ON: moving any stream slider automatically counter-adjusts the partner/balance stream to hold ${fmtNum(tgtVol)} bbl Target Volume`
              : 'Click to lock total barrels to Target Volume while dragging sliders',
            onclick: () => {
              studioUi.lockTotalToTarget = !studioUi.lockTotalToTarget;
              if (studioUi.lockTotalToTarget) scaleStreamsToTarget();
              else renderStudioStreams();
            },
          }, studioUi.lockTotalToTarget ? 'Auto-balance on' : 'Auto-balance off')
        : h('span', { class: 'small muted' }, 'set Target Volume above to enable auto-balancing sliders'),
      h('label', { class: 'chy-inline-pair' }, 'Units',
        h('select', { class: 'chy-unit-sel', value: entryUnit, 'aria-label': 'Entry units (all streams)',
          onchange: e => {
            draft.quantity_entry_unit = e.target.value;
            renderStudioStreams();
          },
        }, options(entryOptions, entryUnit))),
      entryUnit === 'PCT' ? h('span', { class: 'small muted' },
        tgtVol ? `% of ${fmtNum(tgtVol)} bbl target` : '% of 50,000 bbl (no target)') : null),
    palette,
    draft.components.length
      ? h('div', { class: 'chy-stream-list' }, cards)
      : h('div', { class: 'empty' }, 'Choose a tank above, add a saved blend or import a COA.'),
    renderOptimizerBlock(),
    h('div', { class: 'chy-recipe-footer', dataset: { role: 'recipe-footer' } },
      renderRecipeStack(evalRes?.components || draft.components, evalRes?.total_bbl || 0, { showMassBar: true })));
}

const PHYSICS_ASSUMP_KEYS = [
  'visc_basis', 'walther_slope', 'flash_method', 'flash_exponent',
  'pour_method', 'pour_exponent', 'censored_mode', 'missing_spec_mode',
  'shrinkage_pct', 'auto_shrinkage', 'drain_floor_mode',
];
const BIAS_ASSUMP_KEYS = [
  'visc_bias_cst', 'sulfur_bias_wt', 'api_bias', 'flash_bias_f', 'pour_bias_f',
];

function countAssumptionsSubset(cfg, keys) {
  let n = 0;
  for (const k of keys) {
    const defVal = DEFAULT_ASSUMPTIONS[k];
    const v = cfg[k];
    if (typeof defVal === 'number') {
      if (v != null && Math.abs(Number(v) - defVal) > 1e-4) n += 1;
    } else if (typeof defVal === 'boolean') {
      if (!!v !== defVal) n += 1;
    } else if (v !== undefined && v !== defVal) {
      n += 1;
    }
  }
  return n;
}

function upsertStreamQuickSpec(comp, key, rawVal, unit = '') {
  ensureBaseSpecs(comp);
  if (!Array.isArray(comp.specs)) comp.specs = [];
  const trimmed = String(rawVal ?? '').trim();
  const idx = comp.specs.findIndex((s) => s.key === key);
  if (!trimmed) {
    if (idx >= 0) comp.specs.splice(idx, 1);
  } else {
    const labelMap = {
      api: 'API gravity',
      visc50: 'Viscosity @ 50°C',
      sulfur: 'Sulfur',
      flash: 'Flash point',
      pour: 'Pour point',
      alsi: 'Aluminium + silicon',
    };
    const nextEntry = {
      ...(idx >= 0 ? comp.specs[idx] : { key, label: labelMap[key] || key, unit }),
      value: trimmed,
      unit: unit || (idx >= 0 ? comp.specs[idx].unit : ''),
      _override: true,
    };
    if (idx >= 0) comp.specs[idx] = nextEntry;
    else comp.specs.push(nextEntry);

    // Clear stale coupled COA rows so SG/Density/Al+Si/Visc recompute cleanly from the override
    if (key === 'api') {
      comp.specs = comp.specs.filter((s) => s.key !== 'sg' && s.key !== 'density');
    } else if (key === 'alsi') {
      comp.specs = comp.specs.filter((s) => s.key !== 'aluminium' && s.key !== 'silicon');
    } else if (key === 'visc50') {
      comp.specs = comp.specs.filter((s) => s.key !== 'visc40' && s.key !== 'visc100' && s.key !== 'visc');
    }
  }
  refreshStreamEditedFlag(comp);
}

function resetSingleStreamSpecsToBaseline(comp, tanksMap) {
  if ((comp.source_kind === 'TANK' || comp.source_kind === 'HEEL') && comp.tank_id) {
    const tk = tanksMap.get(comp.tank_id);
    if (tk?.coa?.specs) {
      replaceTankCoa(comp, tk.coa);
      comp._baseSpecs = extractQuickSpecMap(comp.specs);
      comp._customSpecsEdited = false;
      return;
    }
  }
  if (comp._baseSpecs) {
    for (const [k, baseVal] of Object.entries(comp._baseSpecs)) {
      const unitMap = { api: '°API', visc50: 'cSt', sulfur: 'wt%', flash: '°F', pour: '°F', alsi: 'mg/kg' };
      upsertStreamQuickSpec(comp, k, baseVal, unitMap[k] || '');
    }
  }
  comp._customSpecsEdited = false;
}

function renderStudioAssumptions() {
  if (!els?.assumptionsPanel) return;
  draft.model_config = { ...DEFAULT_ASSUMPTIONS, ...(draft.model_config || {}) };
  const cfg = draft.model_config;
  const physN = countAssumptionsSubset(cfg, PHYSICS_ASSUMP_KEYS);
  const biasN = countAssumptionsSubset(cfg, BIAS_ASSUMP_KEYS);
  const editedStreams = draft.components.filter((c) => refreshStreamEditedFlag(c)).length;
  const totalOverrides = physN + biasN + editedStreams;
  const curTab = studioUi.assumpTab || 'physics';

  const tabBar = h('div', { class: 'chy-assump-tabs' },
    [
      ['physics', 'Physics & Floor', physN],
      ['streams', 'Stream COA Matrix', editedStreams],
      ['biases', 'Calibration Offsets', biasN],
      ['all', 'Show All', 0],
    ].map(([id, lbl, cnt]) =>
      h('button', {
        type: 'button',
        class: `chy-assump-tab ${curTab === id ? 'active' : ''}`,
        onclick: () => {
          studioUi.assumpTab = id;
          renderStudioAssumptions();
        },
      },
        lbl,
        cnt > 0 ? h('span', { class: 'cnt' }, String(cnt)) : null)));

  // 1. Physics, Dilution & Operational Floor Controls
  const physicsSec = h('div', { class: 'chy-assump-sec' },
    h('div', { class: 'chy-assump-sec-title' },
      h('span', {}, 'Mixing Physics, Dilution & Tank Floor'),
      h('span', { class: 'small muted' }, 'live-applied to blend & solver')),
    h('div', { class: 'chy-assump-grid' },
      h('div', { class: 'chy-f' },
        h('label', {}, 'Viscosity Blending Model'),
        h('select', {
          onchange: (e) => { cfg.visc_basis = e.target.value; renderStudioAssumptions(); runEvaluate(); },
        }, options([
          ...['vol', 'mass', 'linear'].map((basis) => [basis, viscosityMethodLabel(basis)]),
        ], cfg.visc_basis))),

      h('div', { class: 'chy-f' },
        h('label', { title: 'ASTM D341 Walther slope B used when extrapolating 40°C / 100°C COAs to 50°C' }, 'Walther Temp Slope (B)'),
        h('input', {
          type: 'text',
          class: 'num',
          value: cfg.walther_slope ?? 3.5,
          oninput: (e) => {
            const n = parseNumber(e.target.value);
            if (Number.isFinite(n) && n >= 1 && n <= 8) {
              cfg.walther_slope = n;
              scheduleEvaluate();
            }
          },
        })),

      h('div', { class: 'chy-f' },
        h('label', {}, 'Flash Point Correlation'),
        h('div', { style: { display: 'flex', gap: '4px' } },
          h('select', {
            style: { flex: '1 1 auto' },
            onchange: (e) => { cfg.flash_method = e.target.value; renderStudioAssumptions(); runEvaluate(); },
          }, options([
            ['ethyl', 'OMS Ethyl (x = −0.06)'],
            ['texaco', 'OMS Texaco (x = −0.07)'],
            ['min', 'Conservative Min'],
            ['custom', 'Custom Exponent x'],
          ], cfg.flash_method)),
          cfg.flash_method === 'custom'
            ? h('input', {
                type: 'text',
                class: 'num',
                style: { width: '58px' },
                value: cfg.flash_exponent ?? -0.06,
                title: 'Custom Rankine flash exponent (−0.50 to −0.01)',
                oninput: (e) => {
                  const n = parseNumber(e.target.value);
                  if (Number.isFinite(n) && n < 0) { cfg.flash_exponent = n; scheduleEvaluate(); }
                },
              })
            : null)),

      h('div', { class: 'chy-f' },
        h('label', {}, 'Pour Point Correlation'),
        h('div', { style: { display: 'flex', gap: '4px' } },
          h('select', {
            style: { flex: '1 1 auto' },
            onchange: (e) => { cfg.pour_method = e.target.value; renderStudioAssumptions(); runEvaluate(); },
          }, options([
            ['ethyl', 'OMS Ethyl (x = +0.08)'],
            ['generic', 'ASTM D5949 Generic'],
            ['max', 'Worst-Case Max'],
            ['custom', 'Custom Exponent x'],
          ], cfg.pour_method)),
          cfg.pour_method === 'custom'
            ? h('input', {
                type: 'text',
                class: 'num',
                style: { width: '58px' },
                value: cfg.pour_exponent ?? 0.08,
                title: 'Custom Rankine pour exponent (0.01 to 0.50)',
                oninput: (e) => {
                  const n = parseNumber(e.target.value);
                  if (Number.isFinite(n) && n > 0) { cfg.pour_exponent = n; scheduleEvaluate(); }
                },
              })
            : null)),

      h('div', { class: 'chy-f' },
        h('label', { title: 'How to treat missing metals, ash and water. Missing sediment assays never count as zero.' }, 'Unreported Trace Specs'),
        h('select', {
          onchange: (e) => { cfg.missing_spec_mode = e.target.value; renderStudioAssumptions(); runEvaluate(); },
        }, options([
          ['normalize', 'Average reported streams only'],
          ['zero_trace', 'Dilute missing as 0 (clean cutter)'],
        ], cfg.missing_spec_mode))),

      h('div', { class: 'chy-f' },
        h('label', {}, 'Non-Detect (< X) COA Values'),
        h('select', {
          onchange: (e) => { cfg.censored_mode = e.target.value; renderStudioAssumptions(); runEvaluate(); },
        }, options([
          ['at_limit', 'At detection limit (<10 → 10)'],
          ['half_limit', 'Half limit (<10 → 5)'],
          ['zero', 'Zero (<10 → 0)'],
        ], cfg.censored_mode))),

      h('div', { class: 'chy-f' },
        h('label', { title: 'Volumetric shrinkage when mixing light cutter into heavy resid (API MPMS Ch 12.3)' }, 'Volume Shrinkage (%)'),
        h('div', { style: { display: 'flex', gap: '6px', alignItems: 'center' } },
          h('input', {
            type: 'text',
            class: 'num',
            style: { width: '64px' },
            disabled: !!cfg.auto_shrinkage,
            value: cfg.auto_shrinkage ? (evalRes?.headline?.shrinkage_pct ?? 0) : (cfg.shrinkage_pct ?? 0),
            oninput: (e) => {
              const n = parseNumber(e.target.value);
              cfg.shrinkage_pct = Number.isFinite(n) ? n : 0;
              scheduleEvaluate();
            },
          }),
          h('label', { class: 'small', style: { display: 'inline-flex', alignItems: 'center', gap: '3px', cursor: 'pointer' } },
            h('input', {
              type: 'checkbox',
              checked: !!cfg.auto_shrinkage,
              onchange: (e) => { cfg.auto_shrinkage = e.target.checked; renderStudioAssumptions(); runEvaluate(); },
            }),
            'Auto API'))),

      h('div', { class: 'chy-f' },
        h('label', { title: 'Default shore tank suction floor used to compute drainable max_bbl caps' }, 'Shore Tank Drain Floor'),
        h('select', {
          onchange: (e) => {
            cfg.drain_floor_mode = e.target.value;
            syncTankComponentsForDate({ keepSpecsIfSaved: true });
            renderStudioSetup();
            renderStudioStreams();
            renderStudioAssumptions();
            runEvaluate();
          },
        }, options([
          ['critical_heel', 'Critical Zone Heel (1–3 kb)'],
          ['min_circ', 'Min Circulation Floor'],
        ], cfg.drain_floor_mode)))));

  // 2. Field / Manifold Lab Bias Offsets
  const biasDefs = [
    ['visc_bias_cst', 'Visc ± cSt', '0'],
    ['sulfur_bias_wt', 'Sulfur ± wt%', '0.00'],
    ['api_bias', 'API ± °API', '0.0'],
    ['flash_bias_f', 'Flash ± °F', '0'],
    ['pour_bias_f', 'Pour ± °F', '0'],
  ];
  const biasSec = h('div', { class: 'chy-assump-sec' },
    h('div', { class: 'chy-assump-sec-title' },
      h('span', {}, 'Lab / Manifold Calibration Offsets'),
      h('span', { class: 'small muted' }, 'optional +/- trim applied to predicted blend & Hit solver')),
    h('div', { class: 'chy-bias-grid' },
      biasDefs.map(([key, lbl, ph]) => h('div', { class: 'chy-bias-cell' },
        h('label', {}, lbl),
        h('input', {
          type: 'text',
          value: cfg[key] ? String(cfg[key]) : '',
          placeholder: ph,
          oninput: (e) => {
            const n = parseNumber(e.target.value);
            cfg[key] = e.target.value.trim() === '' || !Number.isFinite(n) ? 0 : n;
            scheduleEvaluate();
          },
          onchange: () => renderStudioAssumptions(),
        })))));

  // 3. Inline Assumed Stream Qualities Matrix (per-cell override tracking + °F normalization)
  const tanksMap = new Map((ctx?.tanks || []).map((t) => [t.id, t]));
  const streamMatrixSec = draft.components.length
    ? h('div', { class: 'chy-assump-sec' },
        h('div', { class: 'chy-assump-sec-title' },
          h('span', {}, 'Assumed Input Stream Qualities (Per-Cell COA Override)'),
          editedStreams
            ? h('button', {
                type: 'button',
                class: 'linkbtn small',
                onclick: () => {
                  draft.components.forEach((c) => resetSingleStreamSpecsToBaseline(c, tanksMap));
                  renderStudioStreams();
                  renderStudioAssumptions();
                  runEvaluate();
                },
              }, `Reset ${editedStreams} stream${editedStreams > 1 ? 's' : ''} to COA`)
            : h('span', { class: 'small muted' }, 'only overridden cells highlight amber; hover to see COA baseline')),
        h('table', { class: 'chy-smatrix' },
          h('thead', {},
            h('tr', {},
              h('th', {}, 'Stream'),
              h('th', {}, 'API'),
              h('th', {}, 'Visc 50'),
              h('th', {}, 'Sulfur %'),
              h('th', {}, 'Flash °F'),
              h('th', {}, 'Pour °F'),
              h('th', {}, 'Al+Si'),
              h('th', {}, ''))),
          h('tbody', {},
            draft.components.map((c, idx) => {
              ensureBaseSpecs(c);
              const qMap = extractQuickSpecMap(c.specs || []);
              const ec = evalRes?.components?.[idx] || {};
              const cellInp = (k, unit, fallbackVal) => {
                const curVal = qMap[k] ?? (fallbackVal != null ? String(fallbackVal) : '');
                const cellEdited = isStreamCellEdited(c, k, curVal);
                const baseVal = c._baseSpecs?.[k];
                const tip = cellEdited
                  ? `Overridden (COA baseline: ${baseVal != null && baseVal !== '' ? `${baseVal} ${unit}` : 'unreported'})`
                  : (baseVal != null && baseVal !== '' ? `COA baseline: ${baseVal} ${unit}` : `No ${k} on COA — type to assume a value`);
                return h('td', {},
                  h('input', {
                    type: 'text',
                    class: cellEdited ? 'edited' : '',
                    value: curVal,
                    placeholder: '—',
                    title: tip,
                    oninput: (e) => {
                      upsertStreamQuickSpec(c, k, e.target.value, unit);
                      e.target.classList.toggle('edited', isStreamCellEdited(c, k, e.target.value));
                      scheduleEvaluate();
                    },
                    onchange: () => {
                      renderStudioStreams();
                      renderStudioAssumptions();
                    },
                  }));
              };
              return h('tr', {},
                h('td', { title: c.label || c.source_kind }, c.label || c.source_kind),
                cellInp('api', '°API', ec.api),
                cellInp('visc50', 'cSt', ec.visc50),
                cellInp('sulfur', 'wt%', ec.sulfur),
                cellInp('flash', '°F', ec.flash_f),
                cellInp('pour', '°F', ec.pour_f),
                cellInp('alsi', 'mg/kg', ec.alsi),
                h('td', {},
                  c._customSpecsEdited
                    ? h('button', {
                        type: 'button',
                        class: 'linkbtn small',
                        title: 'Restore this stream back to its COA baseline',
                        onclick: () => {
                          resetSingleStreamSpecsToBaseline(c, tanksMap);
                          renderStudioStreams();
                          renderStudioAssumptions();
                          runEvaluate();
                        },
                      }, '↺')
                    : null));
            }))))
    : h('div', { class: 'chy-assump-sec small muted' }, 'Add streams above to view or override stream COA qualities.');

  const visibleSections = curTab === 'all'
    ? [physicsSec, streamMatrixSec, biasSec]
    : (curTab === 'streams' ? [streamMatrixSec] : (curTab === 'biases' ? [biasSec] : [physicsSec]));

  setChildren(els.assumptionsPanel,
    h('h3', {},
      'Assumptions',
      totalOverrides > 0
        ? h('span', { class: 'pill warn', style: { marginLeft: '6px' } }, `${totalOverrides} adjusted`)
        : h('span', { class: 'pill', style: { marginLeft: '6px' } }, 'Standard defaults'),
      totalOverrides > 0
        ? h('button', {
            type: 'button',
            class: 'btn xs',
            style: { marginLeft: 'auto' },
            onclick: () => {
              draft.model_config = { ...DEFAULT_ASSUMPTIONS };
              draft.components.forEach((c) => resetSingleStreamSpecsToBaseline(c, tanksMap));
              syncTankComponentsForDate({ keepSpecsIfSaved: false });
              renderStudioSetup();
              renderStudioStreams();
              renderStudioAssumptions();
              runEvaluate();
            },
          }, 'Reset All')
        : null),
    tabBar,
    h('div', { class: 'chy-assump-body' }, visibleSections));
}

function formatTargetBound(key, rawLim, unit = '') {
  const lim = normalizeTargetLim(key, rawLim);
  if (!lim || (lim.min == null && lim.max == null)) return '—';
  if (lim._origScale === 'C') {
    if (lim._origMin != null && lim._origMax != null) return `${lim._origMin}–${lim._origMax} °C (${lim.min}–${lim.max} °F)`;
    if (lim._origMin != null) return `≥ ${lim._origMin} °C (${lim.min} °F)`;
    return `≤ ${lim._origMax} °C (${lim.max} °F)`;
  }
  const u = unit ? ` ${unit}` : '';
  if (lim.min != null && lim.max != null) return `${lim.min} – ${lim.max}${u}`;
  if (lim.min != null) return `≥ ${lim.min}${u}`;
  return `≤ ${lim.max}${u}`;
}

export function computeTargetVariance(key, numVal, rawLim, dp = 2, unit = '') {
  if (isSedimentAssay(key)) return { text: 'Unverified · blend lab needed', cls: 'muted', over: false, solveGoal: null };
  const lim = normalizeTargetLim(key, rawLim);
  if (numVal == null || !Number.isFinite(Number(numVal)) || !lim || (lim.min == null && lim.max == null)) {
    return { text: '—', cls: 'muted', over: false, solveGoal: null };
  }
  const v = Number(numVal);
  const u = unit ? ` ${unit}` : '';
  let text = '—';
  let cls = 'delta-ok';
  let over = false;
  let boundDir = 'max';
  let hardBound = null;

  if (lim.max != null && v > Number(lim.max) + 1e-9) {
    text = `+${(v - Number(lim.max)).toFixed(dp)}${u} over`;
    cls = 'delta-over';
    over = true;
    boundDir = 'max';
    hardBound = Number(lim.max);
  } else if (lim.min != null && v < Number(lim.min) - 1e-9) {
    text = `−${(Number(lim.min) - v).toFixed(dp)}${u} under`;
    cls = 'delta-over';
    over = true;
    boundDir = 'min';
    hardBound = Number(lim.min);
  } else if (lim.min != null && lim.max != null) {
    const loDist = v - Number(lim.min);
    const hiDist = Number(lim.max) - v;
    const margin = Math.min(loDist, hiDist);
    text = `${margin.toFixed(dp)}${u} headroom`;
    boundDir = hiDist <= loDist ? 'max' : 'min';
    hardBound = boundDir === 'max' ? Number(lim.max) : Number(lim.min);
  } else if (lim.max != null) {
    text = `${(Number(lim.max) - v).toFixed(dp)}${u} headroom`;
    boundDir = 'max';
    hardBound = Number(lim.max);
  } else {
    text = `+${(v - Number(lim.min)).toFixed(dp)}${u} above min`;
    boundDir = 'min';
    hardBound = Number(lim.min);
  }

  let solveGoal = hardBound;
  let isBuffered = false;
  let isExplicitAim = false;
  const staysInsideWindow = (cand) => {
    if (!Number.isFinite(cand)) return false;
    if (lim.min != null && lim.max != null) {
      return cand > Number(lim.min) + 1e-9 && cand < Number(lim.max) - 1e-9;
    }
    if (boundDir === 'max') return cand < hardBound - 1e-9;
    return cand > hardBound + 1e-9;
  };

  const explRaw = optUi.specAims?.[key]?.[boundDir];
  if (explRaw != null && explRaw !== '' && Number.isFinite(Number(explRaw))) {
    const explNorm = normalizeTargetLim(key, optUi.specAims[key]);
    const explVal = Number(explNorm?.[boundDir] ?? explRaw);
    if (staysInsideWindow(explVal)) {
      solveGoal = fmtCleanAimNum(explVal);
      isExplicitAim = true;
    }
  } else {
    const bufPct = clampHeadroomPct(optUi.headroomPct);
    if (bufPct > 1e-9) {
      const bufBounds = computeBufferedSpecBoundsJs(key, lim, bufPct);
      const cand = Number(bufBounds[boundDir]);
      if (staysInsideWindow(cand)) {
        solveGoal = fmtCleanAimNum(cand);
        isBuffered = true;
      }
    }
  }

  return { text, cls, over, solveGoal, boundDir, hardBound, isBuffered, isExplicitAim };
}

function buildEffectiveChartProfile() {
  const cl = resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits);
  const flashLim = normalizeTargetLim('flash', cl.flash);
  const pourLim = normalizeTargetLim('pour', cl.pour);
  return {
    code: 'CUSTOM',
    name: 'Target Specs',
    short_name: 'Target',
    envelope: {
      sulfur_max: cl.sulfur?.max ?? null,
      visc50_min: cl.visc50?.min ?? null,
      visc50_max: cl.visc50?.max ?? null,
      api_min: cl.api?.min ?? null,
      api_max: cl.api?.max ?? null,
      flash_min_f: flashLim?.min ?? null,
      pour_max_f: pourLim?.max ?? null,
      alsi_max: cl.alsi?.max ?? null,
    },
  };
}

function renderStudioRight() {
  if (!els?.qualitySlot) return;
  if (!evalRes) {
    setChildren(els.qualitySlot, h('div', { class: 'panel empty' }, 'Calculating blend properties…'));
    if (els.compatSlot) setChildren(els.compatSlot);
    if (els.sensitivityRow) setChildren(els.sensitivityRow);
    return;
  }

  const hl = evalRes.headline || {};
  const cov = evalRes.coverage || {};
  const econ = evalRes.economics;
  const hyd = evalRes.hydraulics;
  const cfg = { ...DEFAULT_ASSUMPTIONS, ...(evalRes.model_config || draft.model_config || {}) };
  const cl = { ...resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits),
    ...sedimentTargets(draft.custom_limits, evalRes.profile, evalRes.evaluation) };
  const tgtBbl = draft.target_total_bbl && draft.target_total_bbl > 0 ? Number(draft.target_total_bbl) : null;
  const canHitSolve = draft.components.filter((c) => c.source_kind !== 'HEEL' && !c.is_fixed).length >= 2 || draft.components.length >= 2;
  const blendBblPerMt = hl.api != null ? jsBblPerMt(hl.api) : null;

  // Optional Receiving Tank Fill Bar (only when In-Tank / Receiving Tank is selected)
  const tankBar = hyd
    ? h('div', { class: 'chy-tank-bar-box' },
        h('div', { class: 'chy-tank-bar-head' },
          h('span', {}, h('b', {}, `Tank ${hyd.receiving_tank_id}`), ` after blend: ${fmtNum(hyd.final_tank_bbl)} / ${fmtNum(hyd.gross_safe_fill)} bbl gross`),
          h('span', { class: hyd.over_gross_bbl > 0 ? 'neg' : 'muted' },
            hyd.over_gross_bbl > 0
              ? `OVER SAFE FILL +${fmtNum(hyd.over_gross_bbl)} bbl`
              : `Ullage left: ${fmtNum(hyd.ullage_remaining_bbl)} bbl${hyd.est_fill_hours ? ` · ~${hyd.est_fill_hours}h pump` : ''}`)),
        h('div', { class: 'meter', title: `Crit Heel ${fmtNum(hyd.critical_heel || 0)} bbl · Min Circ ${fmtNum(hyd.min_circ)} bbl · Gross Safe Fill ${fmtNum(hyd.gross_safe_fill)} bbl` },
          h('div', {
            class: `fill ${hyd.over_gross_bbl > 0 ? 'danger' : (hyd.final_tank_bbl < hyd.min_circ ? 'warn' : '')}`,
            style: { width: `${Math.min(100, Math.max(0, hyd.fill_pct || 0))}%` },
          }),
          hyd.gross_safe_fill > 0 && (hyd.critical_heel || 0) > 0
            ? h('div', { class: 'crit', style: { left: `${(hyd.critical_heel / hyd.gross_safe_fill) * 100}%` } })
            : null,
          hyd.gross_safe_fill > 0
            ? h('div', { class: 'circ', style: { left: `${(hyd.min_circ / hyd.gross_safe_fill) * 100}%` } })
            : null))
    : null;

  const predMap = Object.fromEntries((evalRes.predicted_specs || []).map((s) => [s.key, s]));
  const viscMethodLbl = viscosityMethodLabel(cfg.visc_basis);
  const flashMethodLbl = cfg.flash_method === 'min'
    ? 'Conservative min'
    : (cfg.flash_method === 'texaco' ? 'OMS Texaco (−0.07)' : (cfg.flash_method === 'custom' ? `OMS x=${cfg.flash_exponent}` : 'OMS Ethyl (−0.06)'));
  const pourMethodLbl = cfg.pour_method === 'max'
    ? 'Worst-case max'
    : (cfg.pour_method === 'generic' ? 'ASTM D5949' : (cfg.pour_method === 'custom' ? `OMS x=${cfg.pour_exponent}` : 'OMS Ethyl (+0.08)'));
  const traceBasisLbl = cfg.missing_spec_mode === 'zero_trace' ? 'Mass-wt (0 cutter)' : 'Mass-wt';

  const rowDefs = [
    { key: 'sulfur', label: 'Sulfur', num: hl.sulfur, disp: hl.sulfur != null ? `${hl.sulfur.toFixed(3)} wt%` : '—', unit: 'wt%', dp: 3, basis: 'Mass-wt', solvable: true },
    { key: 'visc50', label: 'Viscosity @ 50°C', num: hl.visc50, disp: hl.visc50 != null ? `${fmtNum(hl.visc50, 1)} cSt` : '—', unit: 'cSt', dp: 1, basis: viscMethodLbl, solvable: true },
    { key: 'visc40', label: 'Viscosity @ 40°C', num: hl.visc40, disp: hl.visc40 != null ? `${fmtNum(hl.visc40, 2)} cSt` : '—', unit: 'cSt', dp: 2, basis: viscMethodLbl, solvable: true },
    { key: 'api', label: 'API Gravity', num: hl.api, disp: hl.api != null ? `${hl.api.toFixed(2)} °API` : '—', unit: '°API', dp: 2, basis: cfg.shrinkage_pct || cfg.auto_shrinkage ? 'Vol + shrink' : 'Volumetric SG', solvable: true },
    { key: 'density', label: 'Density @ 15°C / SG', num: hl.density, disp: hl.density != null ? `${hl.density} kg/m³ (${hl.sg != null ? hl.sg.toFixed(4) : '—'})` : '—', unit: 'kg/m³', dp: 1, basis: 'ASTM D1250', solvable: true },
    { key: 'flash', label: 'Flash Point', num: hl.flash_f, disp: hl.flash_f != null ? `${hl.flash_f.toFixed(1)} °F (${hl.flash_c?.toFixed(1) ?? '—'} °C)` : '—', unit: '°F', dp: 1, basis: flashMethodLbl, solvable: true },
    { key: 'pour', label: 'Pour Point', num: hl.pour_f, disp: hl.pour_f != null ? `${hl.pour_f.toFixed(1)} °F (${hl.pour_c?.toFixed(1) ?? '—'} °C)` : '—', unit: '°F', dp: 1, basis: pourMethodLbl, solvable: true },
    { key: 'alsi', label: 'Al + Si (Cat Fines)', num: hl.alsi, disp: hl.alsi != null ? `${fmtNum(hl.alsi, 1)} mg/kg` : '—', unit: 'mg/kg', dp: 1, basis: traceBasisLbl, solvable: true },
    { key: 'water', label: 'Water', num: hl.water, disp: hl.water != null ? `${hl.water} vol%` : '—', unit: 'vol%', dp: 2, basis: cfg.missing_spec_mode === 'zero_trace' ? 'Vol-wt (0 cutter)' : 'Vol-wt', solvable: true },
    ...Object.entries(SEDIMENT_ASSAYS).map(([key, label]) => {
      const { value, basis } = sedimentReadout(evalRes, key);
      return { key, label, num: value, disp: value == null ? 'No baseline' : `${value} wt% baseline`, unit: 'wt%', basis, solvable: false };
    }),
    { key: 'carbon', label: 'Carbon Residue (MCR)', num: hl.carbon, disp: hl.carbon != null ? `${hl.carbon} wt%` : '—', unit: 'wt%', dp: 2, basis: 'Mass-wt', solvable: true },
    { key: 'ash', label: 'Ash', num: hl.ash, disp: hl.ash != null ? `${hl.ash} wt%` : '—', unit: 'wt%', dp: 3, basis: traceBasisLbl, solvable: true },
    { key: 'vanadium', label: 'Vanadium', num: hl.vanadium, disp: hl.vanadium != null ? `${fmtNum(hl.vanadium, 1)} mg/kg` : '—', unit: 'mg/kg', dp: 1, basis: traceBasisLbl, solvable: true },
    { key: 'sodium', label: 'Sodium', num: hl.sodium, disp: hl.sodium != null ? `${fmtNum(hl.sodium, 1)} mg/kg` : '—', unit: 'mg/kg', dp: 1, basis: traceBasisLbl, solvable: true },
    { key: 'fame', label: 'FAME Content', num: hl.fame, disp: hl.fame != null ? `${hl.fame} wt%` : '—', unit: 'wt%', dp: 2, basis: 'Mass-wt (bio)', solvable: true },
    { key: 'organic_chlorides', label: 'Organic Chlorides (EN 14077)', num: hl.organic_chlorides, disp: hl.organic_chlorides != null ? `${fmtNum(hl.organic_chlorides, 1)} mg/kg` : '—', unit: 'mg/kg', dp: 1, basis: traceBasisLbl, solvable: true },
    { key: 'ccai', label: 'CCAI', num: hl.ccai, disp: hl.ccai != null ? `${Math.round(hl.ccai)}` : '—', unit: '', dp: 0, basis: 'ISO 8217', solvable: false },
    { key: 'vgc', label: 'VGC (Viscosity-Gravity Constant)', num: hl.vgc, disp: hl.vgc != null ? `${hl.vgc.toFixed(3)}` : '—', unit: '', dp: 3, basis: 'ISO 8217 Annex K', solvable: false },
    { key: 'net_energy', label: 'Net Specific Energy', num: hl.net_energy, disp: hl.net_energy != null ? `${hl.net_energy.toFixed(2)} MJ/kg` : '—', unit: 'MJ/kg', dp: 2, basis: cov.net_energy ? 'ASTM D240 Mass-wt' : 'ISO 8217 Annex J', solvable: false },
  ].filter((r) => r.num != null || cl[r.key] != null ||
    (isSedimentAssay(r.key) && (predMap[r.key] || evalRes.components?.some((c) => c.volume_bbl > 0 && c.specs?.some((s) => s.key === r.key)))) ||
    ['sulfur', 'visc50', 'api', 'density', 'flash', 'pour', 'alsi'].includes(r.key));

  // Include any extra custom target keys not in rowDefs
  const shownKeys = new Set([...rowDefs.map((r) => r.key), 'sg']);
  for (const [k] of Object.entries(cl)) {
    if (shownKeys.has(k)) continue;
    const sp = predMap[k];
    const num = sp ? parseNumber(sp.value) : null;
    rowDefs.push({
      key: k,
      label: ctx?.custom_catalog?.[k]?.label || sp?.label || k,
      num: Number.isFinite(num) ? num : null,
      disp: sp ? `${sp.value}${sp.unit ? ` ${sp.unit}` : ''}` : '—',
      unit: sp?.unit || ctx?.custom_catalog?.[k]?.unit || '',
      dp: 2,
      basis: 'Calculated',
      solvable: true,
    });
    shownKeys.add(k);
  }

  // Pin active Targeted Specs at the top, followed by untargeted Monitored Readouts
  const hasTarget = (r) => {
    const l = cl[r.key];
    return !!(l && (l.min != null || l.max != null));
  };
  const targetedRows = rowDefs.filter(hasTarget);
  const monitoredRows = rowDefs.filter((r) => !hasTarget(r));

  const currentPoint = evalRes.sensitivity?.current;
  const checks = new Map(rowDefs.map(r => {
    const variance = computeTargetVariance(r.key, r.num, cl[r.key], r.dp, r.unit);
    const chartKey = { flash: 'flash_f', pour: 'pour_f' }[r.key] || r.key;
    const model = currentPoint?.by_key?.[chartKey];
    const status = model?.status || evalRes.evaluation?.by_key?.[r.key]?.status;
    const unknown = r.num == null || isSedimentAssay(r.key) || status === 'unverified' ||
      currentPoint?.other_unverified_targets?.includes(r.key) ||
      (model?.coverage_pct ?? cov[r.key] ?? 100) < 100;
    const near = ['warn', 'slider'].includes(status) ||
      (variance.solveGoal != null && !variance.over &&
        (variance.boundDir === 'min' ? r.num < variance.solveGoal : r.num > variance.solveGoal));
    const flag = !hasTarget(r) ? 'monitor' : unknown ? 'check' : variance.over ? 'outside' : near ? 'near' : 'inside';
    return [r.key, { variance, flag }];
  }));
  const filters = [
    ['all', 'All', rowDefs],
    ['outside', 'Outside', targetedRows.filter(r => checks.get(r.key).flag === 'outside')],
    ['near', 'Near aim', targetedRows.filter(r => checks.get(r.key).flag === 'near')],
    ['check', 'Verify', targetedRows.filter(r => checks.get(r.key).flag === 'check')],
  ];
  const active = filters.find(([id, , rows]) => id === qualityFilters.get(draft) && rows.length) || filters[0];
  qualityFilters.set(draft, active[0]);
  const reviewBar = h('div', { class: 'chy-review-bar' },
    filters.map(([id, label, rows]) => h('button', {
      class: `chy-review ${id}`, 'aria-pressed': String(active[0] === id), disabled: !rows.length,
      onclick: () => { qualityFilters.set(draft, id); renderStudioRight(); },
    }, label, h('b', {}, String(rows.length)))),
    h('button', { class: 'linkbtn small', onclick: () => {
      studioUi.limitsOpen = true;
      renderStudioSetup();
      els.configPanel.scrollIntoView({ block: 'start' });
    } }, 'Adjust targets'));

  const buildRowEl = (r) => {
    const lim = cl[r.key] || null;
    const { variance: vInfo, flag } = checks.get(r.key);
    const bounds = normalizeTargetLim(r.key, lim);
    const gauge = bounds && ['near', 'inside', 'outside'].includes(flag) ? renderBulletGauge({
      key: r.key, label: r.label, reading: r.disp, limit: formatTargetBound(r.key, lim, r.unit),
      num: r.num, lo: bounds.min, hi: bounds.max,
      guard_lo: vInfo.boundDir === 'min' ? vInfo.solveGoal : null,
      guard_hi: vInfo.boundDir === 'max' ? vInfo.solveGoal : null,
      status: flag === 'outside' ? 'fail' : flag === 'near' ? 'warn' : 'ok',
    }) : null;
    const covPct = isSedimentAssay(r.key) ? null : cov[r.key];
    const partialCov = covPct != null && covPct < 99.5;

    const hardDisp = r.key === 'sulfur' && vInfo.hardBound != null && Math.abs(vInfo.hardBound * 100 - Math.round(vInfo.hardBound * 100)) < 1e-6
      ? vInfo.hardBound.toFixed(2)
      : vInfo.hardBound;
    const boundSym = vInfo.boundDir === 'max' ? '≤' : '≥';
    const hitTitle = vInfo.isBuffered
      ? `Hits ${vInfo.solveGoal}${r.unit ? ` ${r.unit}` : ''} (${clampHeadroomPct(optUi.headroomPct)}% transfer buffer inside ${boundSym} ${hardDisp} limit)${tgtBbl ? ` at ${fmtNum(tgtBbl)} bbl` : ''}`
      : (vInfo.isExplicitAim
          ? `Hits custom aim ${vInfo.solveGoal}${r.unit ? ` ${r.unit}` : ''} (inside ${boundSym} ${hardDisp} limit)${tgtBbl ? ` at ${fmtNum(tgtBbl)} bbl` : ''}`
          : `Solve 2-stream split to hit ${r.label} = ${vInfo.solveGoal}${r.unit ? ` ${r.unit}` : ''}${tgtBbl ? ` at ${fmtNum(tgtBbl)} bbl` : ''}`);

    const hitBtn = canHitSolve && r.solvable && flag !== 'check' && vInfo.solveGoal != null
      ? h('button', {
          type: 'button',
          class: `chy-hit-btn ${vInfo.over ? 'urgent' : ''}`,
          title: hitTitle,
          onclick: () => solveForTargetSpec(r.key, vInfo.solveGoal, r.label),
        }, `Hit ${vInfo.solveGoal}`)
      : null;

    return h('tr', { class: `quality-${flag}${flag === 'outside' ? ' is-over' : ''}` },
      h('td', { style: { fontWeight: '700' } }, r.label),
      h('td', { class: 'num mono', style: { fontWeight: '700' } }, r.disp),
      h('td', { class: 'num mono muted' },
        formatTargetBound(r.key, lim, r.unit),
        hitBtn),
      h('td', { class: `num ${flag === 'check' || flag === 'near' ? 'chy-caution' : vInfo.cls}` },
        flag === 'check' && !isSedimentAssay(r.key)
          ? (r.num == null ? 'No reading' : vInfo.over ? 'Verify · modeled outside' : 'Verify inputs') : vInfo.text,
        gauge),
      h('td', { class: 'basis-col' },
        r.basis,
        partialCov
          ? h('span', {
              class: 'chy-cov-badge',
              title: `Only ${covPct}% of active blend volume reported ${r.label} on its COA; remaining barrels had no lab reading`,
            }, `⚠ ${Math.round(covPct)}% vol`)
          : null));
  };

  const tbodyRows = active[0] !== 'all' ? active[2].map(buildRowEl) : [
    ...targetedRows.map(buildRowEl),
    ...(targetedRows.length && monitoredRows.length
      ? [h('tr', { class: 'q-divider' }, h('td', { colspan: 5 }, 'Monitored Readouts (No Target Set)'))]
      : []),
    ...monitoredRows.map(buildRowEl),
  ];

  const secondarySpecs = (evalRes.predicted_specs || []).filter((s) => !shownKeys.has(s.key) && !isSedimentAssay(s.key));
  const physAlerts = (evalRes.evaluation?.alerts || []).filter((a) => a.code !== 'hand_blend');

  const qualityTablePanel = h('div', { class: 'panel chy-quality' },
    h('h3', {},
      'Quality review',
      h('span', { class: 'small muted', style: { marginLeft: 'auto' } },
        `${tgtBbl != null ? `${fmtNum(evalRes.total_bbl)} / ${fmtNum(tgtBbl)} bbl` : `${fmtNum(evalRes.total_bbl)} bbl`} · ${fmtNum(evalRes.total_mt, 1)} mt${blendBblPerMt ? ` (${blendBblPerMt.toFixed(3)} bbl/mt)` : ''}`)),
    econ?.avg_cost_per_bbl != null || hl.shrinkage_pct || evalRes.delivery_temp_check || (econ?.slider_adj_per_bbl && Math.abs(econ.slider_adj_per_bbl) > 1e-4)
      ? h('div', { class: 'chy-qsummary-strip' },
          econ?.avg_cost_per_bbl != null
            ? h('span', {},
                econ.all_costed ? 'Net Blend Cost: ' : `Partial Cost (${econ.costed_pct ?? Math.round((100 * (econ.costed_bbl || 0)) / Math.max(1, evalRes.total_bbl))}% vol priced): `,
                h('b', {}, `$${econ.avg_cost_per_bbl.toFixed(2)}/bbl`),
                econ.avg_cost_per_mt != null ? ` ($${fmtNum(econ.avg_cost_per_mt, 2)}/mt)` : '',
                econ.slider_adj_per_bbl && Math.abs(econ.slider_adj_per_bbl) > 1e-4
                  ? h('span', {
                      class: econ.slider_adj_per_bbl >= 0 ? 'pos' : 'neg',
                      style: { marginLeft: '6px', fontWeight: '600' },
                      title: (econ.slider_breakdown || []).join(' · '),
                    }, `Slider ${econ.slider_adj_per_bbl >= 0 ? '+' : '−'}$${Math.abs(econ.slider_adj_per_bbl).toFixed(2)}/bbl`)
                  : null,
                econ.all_costed && econ.margin_per_bbl != null
                  ? h('span', { class: econ.margin_per_bbl >= 0 ? 'pos' : 'neg', style: { marginLeft: '8px', fontWeight: '700' } },
                      `Margin ${econ.margin_per_bbl >= 0 ? '+' : '−'}$${Math.abs(econ.margin_per_bbl).toFixed(2)}/bbl ($${fmtNum(econ.margin_total_usd)})`)
                  : (!econ.all_costed && econ.sell_price_per_bbl != null
                      ? h('span', { class: 'small muted', style: { marginLeft: '6px' } }, '(price all streams for parcel $ margin)')
                      : null))
            : null,
          evalRes.delivery_temp_check
            ? h('span', {
                class: evalRes.delivery_temp_check.status === 'fail' ? 'neg' : (evalRes.delivery_temp_check.status === 'warn' ? 'warn' : 'small muted'),
                style: { fontWeight: evalRes.delivery_temp_check.status === 'ok' ? '500' : '700' },
                title: `${evalRes.delivery_temp_check.note || ''} · ${viscMethodLbl}; ASTM D341 temperature shift`,
              }, `Delivery @ ${evalRes.delivery_temp_check.temp_f}°F: ${evalRes.delivery_temp_check.visc_at_temp_cst != null ? `${evalRes.delivery_temp_check.visc_at_temp_cst} cSt` : '—'}${evalRes.delivery_temp_check.pour_margin_f != null ? ` (${evalRes.delivery_temp_check.pour_margin_f >= 0 ? '+' : ''}${evalRes.delivery_temp_check.pour_margin_f}°F vs pour)` : ''}`)
            : null,
          hl.shrinkage_pct
            ? h('span', { class: 'small muted' },
                `Shrinkage: ${hl.shrinkage_pct}% (${hl.shrinkage_bbl >= 0 ? '−' : '+'}${fmtNum(Math.abs(hl.shrinkage_bbl), 1)} bbl vs gross ${fmtNum(hl.gross_bbl)} bbl)`)
            : null)
      : null,
    tankBar,
    physAlerts.length
      ? h('div', { class: 'platts-alerts', style: { padding: '6px 10px 0' } },
          physAlerts.map((a) => h('div', { class: `platts-alert ${a.severity}` }, a.text)))
      : null,
    reviewBar,
    h('table', { class: 'chy-qtable' },
      h('thead', {},
        h('tr', {},
          h('th', {}, 'Property'),
          h('th', { class: 'num' }, 'Blended'),
          h('th', { class: 'num' }, 'Target'),
          h('th', { class: 'num' }, 'Margin / Δ'),
          h('th', {}, 'Basis'))),
      h('tbody', {}, tbodyRows)),
    secondarySpecs.length
      ? h('details', { style: { padding: '6px 10px 8px', borderTop: '1px solid var(--line-soft)' } },
          h('summary', { class: 'small muted', style: { cursor: 'pointer', fontWeight: '600' } },
            `Other COA properties (${secondarySpecs.length})`),
          h('div', { class: 'coa-spec-pills', style: { marginTop: '6px' } },
            secondarySpecs.map((s) => h('span', { class: 'spec-chip' },
              h('span', { class: 'k' }, s.label), ' ', h('b', {}, s.value), s.unit ? ` ${s.unit}` : '',
              /^visc(40|50|100)$/.test(s.key) ? ` · ${viscMethodLbl}` : ''))))
      : null);

  const result = evalRes, recipe = draft, seq = evaluatedSeq;
  const sel = sensitivitySelection();
  const sensitivity = result.sensitivity;
  const fresh = () => evalRes === result && evaluatedRecipe === recipe && draft === recipe && seq === evalSeq;
  const sweepPanel = renderSensitivitySweepPanel({
    sensitivity: sensitivity || { reason: 'Restart Scylla to load full-recipe sensitivity.' },
    viscBasis: cfg.visc_basis,
    pendingSediment: Object.keys(cl).some(isSedimentAssay),
    components: draft.components,
    profile: result.profile || buildEffectiveChartProfile(),
    previewPct: sel.pct,
    includeHeel: !!sel.includeHeel,
    optionsHelper: options,
    onChangeSettings: sensitivity && ((mode, a, b) => {
      if (draft !== recipe) return;
      Object.assign(sel, { mode, a: draft.components[a] ?? null, b: draft.components[b] ?? null, pct: null });
      if (mode === 'pair' && a != null && b != null) Object.assign(chartState, { compA: a, compB: b });
      runEvaluate({ syncMassTarget: false });
    }),
    onToggleHeel: sensitivity && ((checked) => {
      if (draft !== recipe) return;
      sel.includeHeel = !!checked;
      sel.pct = null;
      runEvaluate({ syncMassTarget: false });
    }),
    onKeepPct: pct => { if (fresh()) sel.pct = pct; },
    onRequestPct: pct => {
      if (draft !== recipe || !Number.isFinite(pct) || pct < 0 || pct > 100) return;
      sel.pct = pct;
      runEvaluate({ syncMassTarget: false });
    },
    onApplyPoint: (p) => {
      if (!fresh()) {
        toast('The recipe changed. Review the updated preview before applying.', { kind: 'warn' });
        return;
      }
      if (!sensitivity?.points.includes(p) || p.issues?.length !== 0 ||
          p.volumes_bbl?.length !== recipe.components.length || !p.volumes_bbl.every(v => Number.isFinite(v) && v >= 0)) return;
      const current = sensitivity.current?.volumes_bbl;
      if (!current || p.volumes_bbl.every((v, i) => v === current[i])) return;
      rememberRecipe('Apply sensitivity preview');
      optUi.lastResult = null;
      p.volumes_bbl.forEach((v, i) => {
        // Untouched sources (including fixed heels, rail lots and MT entries) keep their original input facts.
        if (v !== current[i]) {
          setQuantity(recipe.components[i], v, 'BBL');
          if (recipe.components[i].source_kind === 'HEEL') recipe.components[i]._heelBasis = 'custom';
        }
      });
      sel.pct = null;
      renderStudioSetup();
      renderStudioStreams();
      runEvaluate({ syncMassTarget: false });
    },
  });

  const compatPanel = renderCompatibilityPanel(result);
  setChildren(els.qualitySlot, qualityTablePanel);
  if (els.compatSlot) setChildren(els.compatSlot, compatPanel);
  if (els.sensitivityRow) setChildren(els.sensitivityRow, sweepPanel);
}

function renderCompatibilityPanel(result) {
  const compat = result?.compatibility;
  const similar = result?.similar_blends || [];
  if (!compat) return null;

  const level = compat.level || 'unknown';
  const roles = compat.roles || {};
  const sbnIn = compat.sbn_in;
  const sara = compat.sara;
  const pVal = compat.p_value;
  const sVal = compat.s_value;
  const spot = compat.spot_test;
  const anil = compat.aniline;

  const roleSegments = [
    ['stabilizer', 'Stabilizer', roles.stabilizer_vol_pct || 0],
    ['neutral', 'Neutral', roles.neutral_vol_pct || 0],
    ['asphaltenic', 'Asphaltenic', roles.asphaltenic_vol_pct || 0],
    ['paraffinic', 'Paraffinic', roles.paraffinic_vol_pct || 0],
    ['unspecified', 'Unspecified', roles.unspecified_vol_pct || 0],
  ].filter(([, , pct]) => pct > 0);

  const badge = (text, cls = '') => h('span', { class: `chy-compat-pill ${cls}` }, text);

  const cards = [];

  // 1. ASTM D7157 SBN / IN card
  if (sbnIn) {
    const stCls = sbnIn.status === 'incompatible' ? 'is-high'
      : (sbnIn.status === 'borderline' || sbnIn.status === 'partial' ? 'is-watch' : 'is-low');
    const stLbl = sbnIn.status === 'incompatible' ? 'Incompatible (<1.0)'
      : (sbnIn.status === 'borderline' ? 'Borderline (1.0–1.3)'
        : (sbnIn.status === 'partial' ? 'Partial coverage' : 'Compatible (≥1.3)'));
    cards.push(h('div', { class: 'chy-compat-card' },
      h('div', { class: 'chy-compat-card-head' },
        h('span', {}, 'ASTM D7157 · SBN / IN'),
        badge(stLbl, stCls)),
      h('div', { class: 'chy-compat-big' },
        sbnIn.ratio != null ? `${sbnIn.ratio.toFixed(2)}×` : '—',
        sbnIn.margin != null ? h('span', { class: 'chy-compat-sub' }, ` (${sbnIn.margin >= 0 ? '+' : ''}${sbnIn.margin} margin)`) : null),
      h('div', { class: 'chy-compat-meta' },
        `SBN mix ${sbnIn.sbn_mix ?? '—'} (${sbnIn.sbn_coverage_vol_pct ?? 0}% vol) vs Max IN ${sbnIn.max_in ?? '—'}` +
        (sbnIn.max_in_stream ? ` (${sbnIn.max_in_stream})` : '') +
        ` · IN cov ${sbnIn.in_coverage_vol_pct ?? 0}%`)));
  }

  // 2. SARA / CII card
  if (sara) {
    const stCls = sara.status === 'unstable' ? 'is-high'
      : (sara.status === 'borderline' || sara.status === 'incomplete' || sara.status === 'partial' ? 'is-watch' : 'is-low');
    const stLbl = sara.status === 'unstable' ? 'Unstable (>0.90)'
      : (sara.status === 'borderline' ? 'Borderline (0.70–0.90)'
        : (sara.status === 'stable' ? 'Stable (<0.70)' : 'Partial SARA'));
    cards.push(h('div', { class: 'chy-compat-card' },
      h('div', { class: 'chy-compat-card-head' },
        h('span', {}, `SARA · CII${sara.asphaltene_basis ? ` (${sara.asphaltene_basis})` : ''}`),
        badge(stLbl, stCls)),
      h('div', { class: 'chy-compat-big' },
        sara.cii != null ? sara.cii.toFixed(2) : '—',
        sara.resin_asphaltene_ratio != null ? h('span', { class: 'chy-compat-sub' }, ` · R/A ${sara.resin_asphaltene_ratio.toFixed(2)}`) : null),
      h('div', { class: 'chy-compat-meta' },
        `Sat ${sara.saturates_wt ?? '—'} · Arom ${sara.aromatics_wt ?? '—'} · Res ${sara.resins_wt ?? '—'} · Asph ${sara.asphaltenes_wt ?? '—'} wt%` +
        (sara.cii != null ? ` (${sara.coverage_mass_pct}% mass cov)` : ''))));
  }

  // 3. P-value / S-value / Spot / Aniline card (when any of these are entered)
  if (pVal || sVal || spot || anil) {
    const rows = [];
    if (pVal) {
      rows.push(h('div', { class: 'chy-compat-kv' },
        h('span', {}, 'Min P-value (not averaged)'),
        h('b', { class: pVal.status === 'unstable' ? 'neg' : (pVal.status === 'borderline' ? 'warn' : '') },
          `${pVal.min_value} (${pVal.min_stream})`)));
    }
    if (sVal) {
      rows.push(h('div', { class: 'chy-compat-kv' },
        h('span', {}, 'Min S-value (D7157)'),
        h('b', { class: sVal.status === 'unstable' ? 'neg' : (sVal.status === 'borderline' ? 'warn' : '') },
          `${sVal.min_value} (${sVal.min_stream})`)));
    }
    if (spot) {
      rows.push(h('div', { class: 'chy-compat-kv' },
        h('span', {}, 'Worst Input Spot (D4740)'),
        h('b', { class: spot.status === 'fail' ? 'neg' : (spot.status === 'watch' ? 'warn' : '') },
          `#${spot.max_rating} (${spot.worst_stream})`)));
    }
    if (anil) {
      rows.push(h('div', { class: 'chy-compat-kv' },
        h('span', {}, `Aniline blend (${anil.coverage_vol_pct}% vol)`),
        h('b', { class: anil.spread_f >= 50 ? 'warn' : '' },
          `${anil.blend_f}°F${anil.spread_f > 0 ? ` (Δ${anil.spread_f}°F)` : ''}`)));
    }
    cards.push(h('div', { class: 'chy-compat-card' },
      h('div', { class: 'chy-compat-card-head' }, h('span', {}, 'Stability & Solvency Signals')),
      h('div', { class: 'chy-compat-kv-list' }, rows)));
  }

  const fmtLabTag = (k, obj) => {
    if (!obj) return null;
    const lbl = { tsp: 'TSP', tsa: 'TSA', tse: 'TSE', sediment: 'Sed', spot_test: 'Spot', p_value: 'P-val', s_value: 'S-val' }[k] || k;
    const valStr = k === 'spot_test' ? `#${obj.value}` : `${obj.qualifier || ''}${obj.value}${obj.unit ? ` ${obj.unit}` : ''}`;
    const isHot = (k === 'spot_test' && Number(obj.value) >= 3) || ((k === 'tsp' || k === 'tsa' || k === 'sediment') && Number(obj.value) > 0.10) || (k === 'p_value' && Number(obj.value) <= 1.1);
    return h('span', { class: `chy-compat-pill ${isHot ? 'is-high' : ''}` }, `${lbl} ${valStr}`);
  };

  const similarBlock = h('div', { class: 'chy-similar-box' },
    h('div', { class: 'chy-similar-head' },
      h('span', {}, 'Similar Past Lab Blends'),
      h('span', { class: 'small muted' }, similar.length ? `Top ${similar.length} matched by lot, tank, family & share` : 'No matching backcast lab results yet')),
    similar.length
      ? h('div', { class: 'chy-similar-list' },
          similar.map((m) => h('div', { class: 'chy-similar-row' },
            h('div', { class: 'chy-similar-top' },
              h('b', {}, `${m.blend_code || 'Blend'} · ${m.name}`),
              h('span', { class: 'chy-compat-pill' }, `${m.match_score}% match`),
              h('span', { class: 'small muted' }, [m.sample_type?.replace('_', ' '), m.sample_date].filter(Boolean).join(' · '))),
            h('div', { class: 'chy-similar-recipe small muted' },
              m.recipe_summary,
              m.match_reasons?.length ? ` · (${m.match_reasons.join(', ')})` : ''),
            h('div', { class: 'chy-similar-labs' },
              Object.entries(m.lab_results || {}).map(([k, v]) => fmtLabTag(k, v)),
              m.tsp_spike != null
                ? h('span', { class: `chy-compat-pill ${m.tsp_spike >= 0.05 ? 'is-high' : (m.tsp_spike >= 0.02 ? 'is-watch' : 'is-low')}` },
                    `TSP ${m.tsp_spike >= 0 ? '+' : ''}${m.tsp_spike.toFixed(3)} vs baseline`)
                : null))))
      : h('div', { class: 'small muted' },
          'Record hand-blend Spot Tests (ASTM D4740) or lab TSP/TSA COAs in Lab Backcast on saved blends to build your desk compatibility playbook.'));

  const basisNames = {
    lab: 'Lab chemistry',
    mixed: 'Lab + RMG COA',
    rmg_coa: 'RMG COA est.',
    name_hint: 'Name hint',
    insufficient: 'Insufficient COA',
  };
  const archPillCls = (arch) => {
    if (arch === 'combo_asphaltenic_paraffinic') return 'is-high';
    if (arch === 'combo_paraffinic_aromatic' || arch === 'asphaltenic') return 'is-watch';
    if (arch === 'aromatic_stabilizer') return 'is-low';
    if (arch === 'paraffinic') return 'is-para';
    return '';
  };
  const streamCompRows = (roles.streams || []).filter((st) => st.composition);
  const compBreakdownBlock = streamCompRows.length
    ? h('div', { class: 'chy-comp-est-box' },
        h('div', { class: 'chy-similar-head' },
          h('span', {}, 'Estimated Stream Composition (COA Fingerprint)'),
          h('span', { class: 'small muted' }, 'From RMG slate (CCAI, Pour, MCR, V/Ni, Al+Si) & extended lab tests')),
        h('div', { class: 'chy-comp-est-list' },
          streamCompRows.map((st) => {
            const ce = st.composition;
            const roleNote = st.role ? `${st.role}${st.source === 'stated' ? ' (stated)' : ' (auto)'}` : 'unspecified';
            return h('div', { class: 'chy-comp-est-row' },
              h('div', { class: 'chy-comp-est-top' },
                h('b', {}, `${st.label}`),
                h('span', { class: 'small muted' }, `${st.vol_pct}% vol`),
                h('span', { class: `chy-compat-pill ${archPillCls(ce.archetype)}` }, ce.label || 'Unknown'),
                h('span', { class: 'chy-compat-pill' }, `${basisNames[ce.basis] || ce.basis} · ${ce.confidence || 'low'}`),
                ce.ccai != null ? h('span', { class: 'small muted' }, `CCAI ${Math.round(ce.ccai)}`) : null,
                ce.vgc != null ? h('span', { class: 'small muted', title: 'ISO 8217:2024 Annex K Viscosity-Gravity Constant' }, `VGC ${Number(ce.vgc).toFixed(2)}`) : null,
                h('span', { class: 'small muted', style: { marginLeft: 'auto' } }, `Role: ${roleNote}`)),
              ce.clues?.length || ce.est_c7_asphaltenes_range
                ? h('div', { class: 'chy-comp-est-clues small muted' },
                    [
                      ...(ce.clues || []),
                      ce.est_c7_asphaltenes_range ? `MCR-implied C7 asph ~${ce.est_c7_asphaltenes_range[0]}–${ce.est_c7_asphaltenes_range[1]} wt%` : null,
                    ].filter(Boolean).join(' · '))
                : null,
              (ce.warnings || []).map((w) => h('div', { class: 'chy-comp-est-warn' }, `⚠ ${w}`)));
          })))
    : null;

  return h('div', { class: 'panel chy-compat-panel' },
    h('div', { class: 'chy-compat-head' },
      h('h3', {}, 'Compatibility & Sediment Stability Screen'),
      h('span', { class: 'chy-compat-screen-tag' }, 'Screening only · lab TSP still required')),
    h('div', { class: `chy-compat-banner is-${level}` },
      h('div', { class: 'chy-compat-banner-top' },
        h('b', {}, compat.label || 'Unscreened'),
        h('span', {}, compat.summary || '')),
      compat.recommendation ? h('div', { class: 'chy-compat-rec' }, compat.recommendation) : null),
    roleSegments.length
      ? h('div', { class: 'chy-role-mix' },
          h('div', { class: 'chy-role-bar', title: roleSegments.map(([, l, p]) => `${l}: ${p}%`).join(' · ') },
            roleSegments.map(([k, l, p]) => h('div', {
              class: `chy-role-seg role-${k}`,
              style: { width: `${p}%` },
              title: `${l}: ${p}% vol`,
            }))),
          h('div', { class: 'chy-role-legend' },
            roleSegments.map(([k, l, p]) => h('span', { class: 'chy-role-leg-item' },
              h('i', { class: `chy-role-dot role-${k}` }), `${l} ${p}%`))))
      : null,
    cards.length
      ? h('div', { class: 'chy-compat-grid' }, cards)
      : h('div', { class: 'small muted', style: { marginTop: '6px' } },
          'No D7157 (SBN/IN), SARA, P-value, or Spot Test readings on current streams — enter them on a stream’s Full COA or review the RMG COA fingerprints below.'),
    compBreakdownBlock,
    (compat.drivers || []).length > 1
      ? h('ul', { class: 'chy-compat-drivers' }, compat.drivers.map((d) => h('li', {}, d)))
      : null,
    similarBlock,
    h('div', { class: 'chy-compat-disclaimer' }, compat.disclaimer));
}

// ================================================================
// CHARYBDIS EXCEL (.XLSX) BLEND SHEET EXPORT (+ Pure-JS OOXML Fallback)
// ================================================================

function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

function xmlEsc(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function colRef(colIdx1, rowIdx1) {
  let c = colIdx1;
  let letters = '';
  while (c > 0) {
    const rem = (c - 1) % 26;
    letters = String.fromCharCode(65 + rem) + letters;
    c = Math.floor((c - 1) / 26);
  }
  return `${letters}${rowIdx1}`;
}

function crc32Bytes(u8) {
  let crc = 0xffffffff;
  for (let i = 0; i < u8.length; i++) {
    crc ^= u8[i];
    for (let b = 0; b < 8; b++) {
      crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
    }
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function buildStoredZipBytes(files) {
  const enc = new TextEncoder();
  const entries = files.map(([name, content]) => {
    const nameU8 = enc.encode(name);
    const dataU8 = typeof content === 'string' ? enc.encode(content) : content;
    return { nameU8, dataU8, crc: crc32Bytes(dataU8), offset: 0 };
  });

  let localSize = 0;
  for (const e of entries) localSize += 30 + e.nameU8.length + e.dataU8.length;
  let cdSize = 0;
  for (const e of entries) cdSize += 46 + e.nameU8.length;

  const out = new Uint8Array(localSize + cdSize + 22);
  const dv = new DataView(out.buffer);
  let pos = 0;

  for (const e of entries) {
    e.offset = pos;
    dv.setUint32(pos, 0x04034b50, true);
    dv.setUint16(pos + 4, 20, true);
    dv.setUint16(pos + 6, 0x0800, true); // UTF-8 flag
    dv.setUint16(pos + 8, 0, true);      // store (uncompressed)
    dv.setUint16(pos + 10, 0, true);
    dv.setUint16(pos + 12, 0x5979, true);
    dv.setUint32(pos + 14, e.crc, true);
    dv.setUint32(pos + 18, e.dataU8.length, true);
    dv.setUint32(pos + 22, e.dataU8.length, true);
    dv.setUint16(pos + 26, e.nameU8.length, true);
    dv.setUint16(pos + 28, 0, true);
    out.set(e.nameU8, pos + 30);
    out.set(e.dataU8, pos + 30 + e.nameU8.length);
    pos += 30 + e.nameU8.length + e.dataU8.length;
  }

  const cdOffset = pos;
  for (const e of entries) {
    dv.setUint32(pos, 0x02014b50, true);
    dv.setUint16(pos + 4, 20, true);
    dv.setUint16(pos + 6, 20, true);
    dv.setUint16(pos + 8, 0x0800, true);
    dv.setUint16(pos + 10, 0, true);
    dv.setUint16(pos + 12, 0, true);
    dv.setUint16(pos + 14, 0x5979, true);
    dv.setUint32(pos + 16, e.crc, true);
    dv.setUint32(pos + 20, e.dataU8.length, true);
    dv.setUint32(pos + 24, e.dataU8.length, true);
    dv.setUint16(pos + 28, e.nameU8.length, true);
    dv.setUint16(pos + 30, 0, true);
    dv.setUint16(pos + 32, 0, true);
    dv.setUint16(pos + 34, 0, true);
    dv.setUint16(pos + 36, 0, true);
    dv.setUint32(pos + 38, 0, true);
    dv.setUint32(pos + 42, e.offset, true);
    out.set(e.nameU8, pos + 46);
    pos += 46 + e.nameU8.length;
  }

  dv.setUint32(pos, 0x06054b50, true);
  dv.setUint16(pos + 4, 0, true);
  dv.setUint16(pos + 6, 0, true);
  dv.setUint16(pos + 8, entries.length, true);
  dv.setUint16(pos + 10, entries.length, true);
  dv.setUint32(pos + 12, cdSize, true);
  dv.setUint32(pos + 16, cdOffset, true);
  dv.setUint16(pos + 20, 0, true);
  return out;
}

function buildSheetXml(rows, widths = []) {
  const colsXml = widths.length
    ? `<cols>${widths.map((w, i) => `<col min="${i + 1}" max="${i + 1}" width="${w}" customWidth="1"/>`).join('')}</cols>`
    : '';
  const rowsXml = rows.map((r, rIdx) => {
    const rNum = rIdx + 1;
    const cells = (r.cells || []).map((cell, cIdx) => {
      if (cell == null || cell === '') return '';
      const ref = colRef(cIdx + 1, rNum);
      const st = cell && typeof cell === 'object' && cell.s != null ? ` s="${cell.s}"` : (r.s != null ? ` s="${r.s}"` : '');
      const raw = cell && typeof cell === 'object' && 'v' in cell ? cell.v : cell;
      const formula = cell && typeof cell === 'object' ? cell.f : null;
      if (formula) {
        return `<c r="${ref}"${st}><f>${xmlEsc(formula)}</f>${typeof raw === 'number' && Number.isFinite(raw) ? `<v>${raw}</v>` : ''}</c>`;
      }
      if (typeof raw === 'number' && Number.isFinite(raw)) {
        return `<c r="${ref}"${st}><v>${raw}</v></c>`;
      }
      return `<c r="${ref}" t="inlineStr"${st}><is><t>${xmlEsc(raw)}</t></is></c>`;
    }).join('');
    return `<row r="${rNum}">${cells}</row>`;
  }).join('');
  return `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
    + `<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">${colsXml}<sheetData>${rowsXml}</sheetData></worksheet>`;
}

export function buildFallbackBlendXlsxBytes(options = {}) {
  return buildStudioWorkbook({ draft, evalRes, blendsList, ctx, ...options });
}

function buildStudioWorkbook({ draft, evalRes, blendsList, ctx, hubOnly = false }) {
  const sheets = [];
  const cfg = { ...DEFAULT_ASSUMPTIONS, ...(evalRes?.model_config || draft.model_config || {}) };
  const viscLabel = viscosityMethodLabel(cfg.visc_basis);
  const hl = evalRes?.headline || {};
  const econ = evalRes?.economics || {};
  const cl = { ...resolveEffectiveClientLimits(draft.spec_profile, draft.custom_limits),
    ...sedimentTargets(draft.custom_limits, evalRes?.profile, evalRes?.evaluation) };
  const tgtBbl = draft.target_total_bbl && draft.target_total_bbl > 0 ? Number(draft.target_total_bbl) : null;
  const totBbl = Number(evalRes?.total_bbl || 0);
  const totMt = Number(evalRes?.total_mt || 0);

  if (!hubOnly) {
    const rows = [
      { s: 1, cells: [`CHARYBDIS BLEND SHEET — ${draft.name || 'Blend Study'}`] },
      { cells: [] },
      { cells: [{ v: 'Blend Code', s: 2 }, draft.blend_code || 'Unsaved Study', '', { v: 'Target Volume (bbl)', s: 2 }, tgtBbl ?? '—'] },
      { cells: [{ v: 'Blend Date', s: 2 }, draft.target_date || '', '', { v: 'Allocated Volume (bbl)', s: 2 }, Math.round(totBbl * 10) / 10] },
      { cells: [{ v: 'Mode / Location', s: 2 }, `${draft.blend_mode} · ${draft.location}`, '', { v: 'Remaining to Target (bbl)', s: 2 }, tgtBbl != null ? Math.round((tgtBbl - totBbl) * 10) / 10 : '—'] },
      { cells: [{ v: 'Target Grade', s: 2 }, draft.target_grade || 'LSFO', '', { v: 'Total Mass (mt)', s: 2 }, Math.round(totMt * 100) / 100] },
      { cells: [] },
      { s: 2, cells: ['1. COMPONENT STREAMS & ASSUMED INPUT QUALITIES'] },
      {
        s: 3,
        cells: [
          '#', 'Source', 'Stream / Tank', 'Volume (bbl)', '% of Target', 'Vol %', 'Mass (mt)', 'Wt %',
          'Max Drainable (bbl)', 'Cost ($/bbl)', 'API (°API)', 'SG', 'Visc @ 50°C (cSt)', 'Sulfur (wt%)', 'Flash (°F)', 'Pour (°F)', 'Al+Si (mg/kg)',
          ...Object.values(SOURCE_FIELDS), 'Viscosity input evidence / source temperature',
        ],
      },
    ];
    const comps = evalRes?.components ? restoreRecipeSources(evalRes.components, draft.components || []) : draft.components || [];
    const firstRow = rows.length + 1;
    const totRow = firstRow + Math.max(comps.length, 1);
    if (!comps.length) {
      rows.push({ cells: ['', '', 'No active streams'] });
    } else {
      comps.forEach((c, idx) => {
        const rNum = rows.length + 1;
        rows.push({
          cells: [
            idx + 1,
            c.source_kind || 'TANK',
            c.label || `Stream ${idx + 1}`,
            Number(c.volume_bbl || 0),
            tgtBbl ? { f: `D${rNum}/${tgtBbl}`, v: Number(c.volume_bbl || 0) / tgtBbl, s: 4 } : '',
            { f: `IF($D$${totRow}>0,D${rNum}/$D$${totRow},0)`, v: Number(c.vol_pct || 0) / 100, s: 4 },
            Number(c.mass_mt || 0),
            { f: `IF($G$${totRow}>0,G${rNum}/$G$${totRow},0)`, v: Number(c.mass_pct || 0) / 100, s: 4 },
            c.max_bbl != null ? Number(c.max_bbl) : '',
            c.cost_per_bbl != null ? Number(c.cost_per_bbl) : '',
            c.api != null ? Number(c.api) : '',
            c.sg != null ? Number(c.sg) : '',
            c.visc50 != null ? Number(c.visc50) : '',
            c.sulfur != null ? Number(c.sulfur) : '',
            c.flash_f != null ? Number(c.flash_f) : '',
            c.pour_f != null ? Number(c.pour_f) : '',
            c.alsi != null ? Number(c.alsi) : '',
            ...Object.keys(SOURCE_FIELDS).map((k) => c[k]),
            viscositySourceLabel(c.viscosity_source || viscositySource(c, cfg)),
          ],
        });
      });
    }
    const lastCompRow = totRow - 1;
    rows.push({
      s: 3,
      cells: [
        '', '', 'TOTAL / BLENDED COMPOSITE',
        comps.length ? { f: `SUM(D${firstRow}:D${lastCompRow})`, v: totBbl } : 0,
        tgtBbl ? { v: totBbl / tgtBbl, s: 4 } : '',
        { v: 1, s: 4 },
        comps.length ? { f: `SUM(G${firstRow}:G${lastCompRow})`, v: totMt } : 0,
        { v: 1, s: 4 },
        '',
        econ.avg_cost_per_bbl != null ? Number(econ.avg_cost_per_bbl) : '',
        hl.api ?? '',
        hl.sg ?? '',
        hl.visc50 ?? '',
        hl.sulfur ?? '',
        hl.flash_f ?? '',
        hl.pour_f ?? '',
        hl.alsi ?? '',
      ],
    });

    rows.push({ cells: [] }, { s: 2, cells: ['2. BLENDED QUALITY VS. TARGET SPECS'] });
    rows.push({ s: 3, cells: ['Property', 'Blended Value', 'Unit', 'Target Min', 'Target Max', 'Margin / Verification', 'Basis', 'Measured input mass (%)', 'Input mass without matching assay (%)'] });
    const qDefs = [
      ['sulfur', 'Sulfur', hl.sulfur, 'wt%', 3, 'Mass-wt'],
      ['visc50', 'Viscosity @ 50°C', hl.visc50, 'cSt', 1, viscLabel],
      ['api', 'API Gravity', hl.api, '°API', 2, 'Volumetric SG'],
      ['density', 'Density @ 15°C', hl.density, 'kg/m³', 1, 'ASTM D1250'],
      ['flash', 'Flash Point', hl.flash_f, '°F', 1, `OMS (${cfg.flash_method})`],
      ['pour', 'Pour Point', hl.pour_f, '°F', 1, `OMS (${cfg.pour_method})`],
      ['alsi', 'Al + Si (Cat Fines)', hl.alsi, 'mg/kg', 1, cfg.missing_spec_mode === 'zero_trace' ? 'Mass-wt (0 cutter)' : 'Mass-wt'],
      ['water', 'Water', hl.water, 'vol%', 2, 'Vol-wt'],
      ...Object.entries(SEDIMENT_ASSAYS).map(([k, label]) => {
        const { value } = sedimentReadout(evalRes, k);
        return [k, label, value, 'wt%', 4, value == null ? 'No matching input baseline' : 'Planning baseline on represented input mass only'];
      }),
      ['carbon', 'Carbon Residue (MCR)', hl.carbon, 'wt%', 2, 'Mass-wt'],
      ['fame', 'FAME Content', hl.fame, 'wt%', 2, 'Mass-wt (bio)'],
      ['ccai', 'CCAI', hl.ccai, '', 0, 'ISO 8217'],
      ['vgc', 'VGC', hl.vgc, '', 3, 'ISO 8217 Annex K'],
      ['net_energy', 'Net Specific Energy', hl.net_energy, 'MJ/kg', 2, 'ISO 8217 Annex J / D240'],
    ];
    for (const [k, lbl, val, unit, dp, basis] of qDefs) {
      const rawLim = cl[k] || {};
      const lim = normalizeTargetLim(k, rawLim) || {};
      const observedInput = isSedimentAssay(k) && comps.some((c) => c.volume_bbl > 0 && c.specs?.some((s) => s.key === k));
      if (val == null && lim.min == null && lim.max == null && !observedInput && !['sulfur', 'visc50', 'api', 'flash', 'pour', 'alsi'].includes(k)) continue;
      const vInfo = computeTargetVariance(k, val, rawLim, dp, unit);
      const { coverage } = isSedimentAssay(k) ? sedimentReadout(evalRes, k) : {};
      rows.push({ cells: [lbl, val ?? '—', unit, lim.min ?? '', lim.max ?? '', vInfo.text === '—' ? '' : vInfo.text, basis,
        ...(isSedimentAssay(k) ? [coverage ?? 'Unavailable', coverage != null ? 100 - coverage : 'Unavailable'] : [])] });
    }

    rows.push({ cells: [] }, { s: 2, cells: ['3. BLEND ASSUMPTIONS'] });
    rows.push({ cells: [{ v: 'Viscosity Model', s: 2 }, viscLabel, '', { v: 'Walther Slope B', s: 2 }, cfg.walther_slope] });
    rows.push({ cells: [{ v: 'Flash Correlation', s: 2 }, cfg.flash_method, '', { v: 'Pour Correlation', s: 2 }, cfg.pour_method] });
    rows.push({ cells: [{ v: 'Unreported Trace Specs (excludes sediment)', s: 2 }, cfg.missing_spec_mode, '', { v: 'Non-Detect (<X)', s: 2 }, cfg.censored_mode] });
    rows.push({ cells: [{ v: 'Volume Shrinkage (%)', s: 2 }, hl.shrinkage_pct ?? cfg.shrinkage_pct ?? 0, '', { v: 'Shore Tank Drain Floor', s: 2 }, cfg.drain_floor_mode] });
    rows.push({
      cells: [
        { v: 'Lab Calibration Offsets', s: 2 },
        `Visc ${cfg.visc_bias_cst || 0} cSt · S ${cfg.sulfur_bias_wt || 0}% · API ${cfg.api_bias || 0}° · Flash ${cfg.flash_bias_f || 0}°F · Pour ${cfg.pour_bias_f || 0}°F`,
      ],
    });

    sheets.push(['Blend Sheet', buildSheetXml(rows, [33, 18, 26, 15, 13, 32, 52, 23, 36, 12, 11, 10, 16, 13, 11, 11, 13, 21, 24, 28, 26, 24, 22])]);
    const inputRows = comps.flatMap((c) => (c.specs || []).filter((s) => isSedimentAssay(s.key)).map((s) => {
      const { value, evidence, coverage } = sedimentInputDisplay(c, s);
      return { cells: [c.label, c.source_kind, SEDIMENT_ASSAYS[s.key], s.reported_label || s.label, value, s.unit, evidence,
        coverage, s.method, s.procedure, s.sample_id, s.coa_revision, s.replicate_id, c.coa_id, s.source_document_id] };
    }));
    if (inputRows.length) sheets.push(['Sediment Inputs', buildSheetXml([{ s: 3, cells: [
      'Stream', 'Source', 'Assay', 'Reported name', 'Reading', 'Unit', 'Evidence', 'Represented mass of this input (%)',
      'Method', 'Procedure', 'Sample ID', 'COA revision', 'Replicate', 'COA ID', 'Source document ID',
    ] }, ...inputRows], [30, 20, 32, 32, 18, 12, 44, 23, 24, 21, 24, 18, 16, 14, 20])]);

    if (evalRes?.sensitivity) {
      const { rows, widths } = sensitivitySheet(evalRes.sensitivity, comps, viscLabel);
      sheets.push(['Blend Sensitivity', buildSheetXml(rows, widths)]);
    } else if (evalRes?.sweep?.points?.length) {
      const swRows = [
        { s: 3, cells: ['Stream A %', 'Stream A (bbl)', 'Stream B (bbl)', `Visc @ 50°C (cSt) · ${viscLabel}`, 'Visc @ 50°C (cSt) · Linear volume average (unadjusted)', 'Sulfur (wt%)', 'API (°API)', 'Flash (°F)', 'Pour (°F)', 'Cost ($/bbl)'] },
        ...evalRes.sweep.points.map((p) => ({
          cells: [
            { v: (p.pct_a || 0) / 100, s: 4 },
            p.vol_a_bbl ?? '', p.vol_b_bbl ?? '', p.visc50 ?? '', p.visc50_linear ?? '',
            p.sulfur ?? '', p.api ?? '', p.flash_f ?? '', p.pour_f ?? '', p.cost_per_bbl ?? '',
          ],
        })),
      ];
      sheets.push(['Mixing Curve', buildSheetXml(swRows, [13, 15, 15, 58, 52, 13, 12, 12, 12, 13])]);
    }
  }

  if (blendsList?.length && (hubOnly || blendsList.some((b) => b.status !== 'archived'))) {
    const bRows = [
      { s: 3, cells: ['Blend Code', 'Name', 'Status', 'Mode', 'Blend Date', 'Grade', 'Receiving Tank', 'Total (bbl)', 'Total (mt)', 'API', 'Visc @ 50°C (cSt)', 'Sulfur %', 'Flash °F', 'Pour °F', 'Al+Si', 'Viscosity method / basis', 'Sediment planning baselines (unverified)'] },
      ...blendsList.filter((b) => b.status !== 'archived').map((b) => ({
        cells: [
          b.blend_code, b.name, b.status, b.blend_mode, b.target_date, b.target_grade || '',
          b.receiving_tank_id || '', b.total_bbl ?? '', b.total_mt ?? '',
          b.headline?.api ?? '', b.headline?.visc50 ?? '', b.headline?.sulfur ?? '',
          b.headline?.flash_f ?? '', b.headline?.pour_f ?? '', b.headline?.alsi ?? '',
          viscosityMethodLabel(b.model_config?.visc_basis),
          savedSedimentSummary(b).join('; '),
        ],
      })),
    ];
    sheets.push(['Saved Blends', buildSheetXml(bRows, [14, 28, 12, 12, 12, 9, 14, 13, 11, 10, 19, 12, 11, 11, 11, 44, 80])]);
  }

  if (ctx?.tanks?.length) {
    const snapDate = (hubOnly ? hubState.snapshotDate : draft.target_date) || ctx.target_date || 'Today';
    const tRows = [
      { s: 3, cells: ['Tank', 'Grade', 'Book Balance (bbl)', 'Drainable to Crit Heel (bbl)', 'Above Min Circ (bbl)', 'Critical Heel (bbl)', 'Min Circ (bbl)', 'Safe Fill (bbl)', 'Ullage (bbl)', 'COA Date', 'API', 'Visc 50', 'Sulfur %', 'Flash °F', 'Pour °F', 'Al+Si'] },
      ...ctx.tanks.map((t) => ({
        cells: [
          t.id, t.grade, t.projected_bbl ?? '', t.pumpable_bbl ?? '', t.above_min_circ_bbl ?? '',
          t.critical_heel ?? '', t.min_circ ?? '', t.gross_safe_fill ?? '', t.ullage_bbl ?? '',
          t.coa?.sample_date || '', t.coa?.api ?? '', t.coa?.visc50 ?? '', t.coa?.sulfur ?? '',
          t.coa?.flash_f ?? '', t.coa?.pour_f ?? '', t.coa?.alsi ?? '',
        ],
      })),
    ];
    sheets.push([`Shore Tanks (${snapDate.slice(0, 10)})`, buildSheetXml(tRows, [9, 9, 17, 22, 18, 16, 14, 16, 14, 13, 10, 12, 12, 11, 11, 11])]);
  }
  return workbookBytes(sheets);
}

function workbookBytes(sheets) {
  const stylesXml = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
    + `<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">`
    + `<numFmts count="1"><numFmt numFmtId="164" formatCode="0.0%"/></numFmts>`
    + `<fonts count="3">`
    + `<font><sz val="11"/><name val="Calibri"/></font>`
    + `<font><b/><sz val="12"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>`
    + `<font><b/><sz val="11"/><color rgb="FF0F172A"/><name val="Calibri"/></font>`
    + `</fonts>`
    + `<fills count="4">`
    + `<fill><patternFill patternType="none"/></fill>`
    + `<fill><patternFill patternType="gray125"/></fill>`
    + `<fill><patternFill patternType="solid"><fgColor rgb="FF0F172A"/></patternFill></fill>`
    + `<fill><patternFill patternType="solid"><fgColor rgb="FFE2E8F0"/></patternFill></fill>`
    + `</fills>`
    + `<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>`
    + `<border><bottom style="thin"><color rgb="FF94A3B8"/></bottom></border></borders>`
    + `<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>`
    + `<cellXfs count="5">`
    + `<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>`
    + `<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>`
    + `<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>`
    + `<xf numFmtId="0" fontId="2" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>`
    + `<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>`
    + `</cellXfs></styleSheet>`;

  const wbSheetsXml = sheets.map(([title], i) =>
    `<sheet name="${xmlEsc(title.slice(0, 31))}" sheetId="${i + 1}" r:id="rId${i + 1}"/>`).join('');
  const wbRelsXml = sheets.map((_, i) =>
    `<Relationship Id="rId${i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet${i + 1}.xml"/>`).join('')
    + `<Relationship Id="rId${sheets.length + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>`;
  const ctOverrides = sheets.map((_, i) =>
    `<Override PartName="/xl/worksheets/sheet${i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>`).join('');

  const zipFiles = [
    ['[Content_Types].xml',
      `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">`
      + `<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>`
      + `<Default Extension="xml" ContentType="application/xml"/>`
      + `<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>`
      + `<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>`
      + `${ctOverrides}</Types>`],
    ['_rels/.rels',
      `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">`
      + `<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>`
      + `</Relationships>`],
    ['xl/workbook.xml',
      `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">`
      + `<sheets>${wbSheetsXml}</sheets></workbook>`],
    ['xl/_rels/workbook.xml.rels',
      `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>`
      + `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">${wbRelsXml}</Relationships>`],
    ['xl/styles.xml', stylesXml],
    ...sheets.map(([, xml], i) => [`xl/worksheets/sheet${i + 1}.xml`, xml]),
  ];

  return buildStoredZipBytes(zipFiles);
}

export async function exportCharybdisXlsx() {
  const inPopout = isCharybdisPopout();
  if (inPopout && subMode === 'staged') {
    const { title, tabs, date, preview } = stagedCtrl.exportSheet();
    const sheets = tabs.map(([name, headers, data]) => {
      const rows = [{ s: 1, cells: title }, { s: 3, cells: headers }, ...data.map(cells => ({ cells }))];
      const widths = headers.map((_, i) => Math.min(65, rows.reduce((w, r) => Math.max(w, String(r.cells[i] ?? '').length + 4), 15)));
      return [name, buildSheetXml(rows, widths)];
    });
    const filename = `Charybdis_${preview ? 'Proposal' : 'Plan'}_${date}.xlsx`;
    triggerBlobDownload(new Blob([workbookBytes(sheets)], {
      type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    }), filename);
    toast(`Exported ${filename}`);
    return filename;
  }
  const hubOnly = !inPopout || subMode === 'library';
  const dateRef = hubOnly ? (hubState.snapshotDate || ctx?.target_date || state.meta?.today || '') : (draft.target_date || state.meta?.today || '');
  const slugRaw = hubOnly ? 'Hub_Blends' : (draft.blend_code || draft.name || 'Blend_Study');
  const slug = String(slugRaw).replace(/[^A-Za-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 36) || 'Blend';
  const fallbackName = `Charybdis_${slug}_${dateRef || 'export'}.xlsx`;

  const payload = hubOnly
    ? { hub_only: true, target_date: dateRef }
    : evaluationPayload();

  // An older, still-running API can return HTTP 200 for a sheet that calls
  // generic sediment "TSP" and awards headroom. Never forward that legacy sheet.
  const legacy = !hubOnly && evalRes != null && !Object.hasOwn(evalRes, 'sediment_evidence');
  const res = legacy ? null : await fetch('/api/charybdis/calc/export.xlsx', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-FOT-Client': CLIENT },
    body: JSON.stringify(payload),
  });

  if (res?.ok) {
    const named = /filename\*?=(?:utf-8'')?"?([^";]+)"?/i.exec(res.headers.get('Content-Disposition') || '');
    const fname = named ? decodeURIComponent(named[1]) : fallbackName;
    triggerBlobDownload(await res.blob(), fname);
    toast(`Exported Charybdis blend sheet: ${fname}`);
    return fname;
  }

  if (legacy || res.status === 404) {
    // Seamless client-side .xlsx generation if run_tracker.pyw has not been restarted yet
    if (!hubOnly && !(await runEvaluate())) throw new Error('Current recipe could not be evaluated for export.');
    const bytes = buildFallbackBlendXlsxBytes({ hubOnly });
    const blob = new Blob([bytes], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' });
    triggerBlobDownload(blob, fallbackName);
    toast(`Exported Charybdis blend sheet: ${fallbackName}`);
    return fallbackName;
  }

  let msg = res.statusText || 'Export failed';
  try { msg = (await res.json()).detail || msg; } catch { /* ignore */ }
  throw new Error(msg);
}
