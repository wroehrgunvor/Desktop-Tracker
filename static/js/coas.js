// Certificates of analysis & Cargo / Parcel Quality Tracker:
//   1. Shore Tanks — latest certificate per shore tank, freshness (receipts since sample), and tank COA history.
//   2. Cargo & Parcel Quality — per-delivery cargo / parcel objects (vessel, barge, rail, truck & transfer) & COA specs (API, Visc, Sulfur, MCR, Metals…),
//      filterable by counterparty (e.g. Marathon turnaround), grade, side, type & dates, with 1-click .xlsx export.
import { get, post, put, del, upload, download } from './api.js';
import { state, on, refreshBoard } from './state.js';
import { h, fmtNum, fmtDate, options, toast, parseNumber, inspectorList } from './util.js';
import { openModal, confirmDialog } from './modals.js';
import { openDoc, copyDoc, wireDrop } from './drawer.js';
import { apiFromSg, sgFromApi } from './convert.js';
import { readingRow, readingIdentity, fileReadings, mergeReadings, readingNotes, earlierTankReadings } from './coa_readings.js';
import { isSedimentAssay, sedimentInputDisplay } from './charybdis_visuals.js';

const root = () => document.getElementById('view-coas');
let els = null;
let data = null;
let activeMode = 'tanks'; // 'tanks' | 'units'

const filters = {
  q: '',
  counterparty: '',
  grade: '',
  side: '',
  unitType: '',
  dateFrom: '',
  dateTo: '',
  sortDir: 'desc', // 'desc' | 'asc'
};

const CORE_SPECS = new Set([
  'api', 'sg', 'density', 'visc50', 'visc100', 'visc_50', 'sulfur', 'carbon',
  'vanadium', 'nickel', 'sodium', 'iron', 'alsi', 'al_si', 'flash', 'pour', 'water', 'h2s', 'ccai',
]);

export const SPEC_PRIORITY = [
  'api', 'sg', 'visc50', 'visc100', 'visc40', 'visc', 'sulfur', 'carbon',
  'vanadium', 'nickel', 'sodium', 'iron', 'alsi', 'calcium', 'zinc', 'potassium', 'copper',
  'organic_chlorides', 'chlorides', 'nitrogen', 'fame', 'flash', 'pour', 'cloud', 'cfpp', 'aniline', 'water', 'bsw', 'tsp', 'tsa', 'tse', 'sediment',
  'spot_test', 'sbn', 'in_num', 's_value', 'p_value', 'bmci', 'vgc', 'watson_k',
  'ash', 'asphaltenes', 'asphaltenes_c5', 'asphaltenes_c7', 'saturates', 'n_paraffins', 'aromatics', 'resins',
  'density', 'h2s', 'h2s_vapor', 'tan', 'ccai', 'net_energy', 'gross_energy', 'cetane_index', 'cetane_number', 'lubricity', 'oxidation_stability', 'oxidation_stability_h',
  // legacy aliases
  'visc_50', 'al_si', 'mcr',
];

const SPEC_SHORT = {
  sulfur: 'S', api: 'API', sg: 'SG', density: 'Dens',
  visc50: 'Visc 50°C', visc_50: 'Visc 50°C', visc100: 'Visc 100°C', visc_100: 'Visc 100°C', visc40: 'Visc 40°C', visc: 'Visc',
  carbon: 'MCR', mcr: 'MCR',
  vanadium: 'V', nickel: 'Ni', sodium: 'Na', iron: 'Fe',
  alsi: 'Al+Si', al_si: 'Al+Si', aluminium: 'Al', silicon: 'Si',
  calcium: 'Ca', zinc: 'Zn', phosphorus: 'P', potassium: 'K', copper: 'Cu',
  organic_chlorides: 'Org Cl', chlorides: 'Cl', nitrogen: 'N', fame: 'FAME',
  flash: 'Flash', pour: 'Pour', cloud: 'Cloud', cfpp: 'CFPP', aniline: 'Aniline',
  water: 'Water', bsw: 'BS&W', tsp: 'TSP', tsa: 'TSA', tse: 'TSE', sediment: 'Sed (unspec.)',
  spot_test: 'Spot', sbn: 'SBN', in_num: 'IN', s_value: 'S-val', p_value: 'P-val', bmci: 'BMCI', vgc: 'VGC', watson_k: 'Watson K',
  asphaltenes_c5: 'C5 Asph', asphaltenes_c7: 'C7 Asph', saturates: 'Saturates', n_paraffins: 'n-Paraffins',
  aromatics: 'Aromatics', resins: 'Resins',
  ash: 'Ash', asphaltenes: 'Asph', h2s: 'H2S', h2s_vapor: 'H2S vap', tan: 'TAN', ccai: 'CCAI',
  net_energy: 'Net Energy', gross_energy: 'Gross Energy', cetane_index: 'CI', cetane_number: 'CN',
  lubricity: 'Lubricity', oxidation_stability: 'Ox Stab', oxidation_stability_h: 'Ox Stab (h)',
};

const TEMP_SPEC_NAMES = new Set([
  'flash', 'flash point', 'pour', 'pour point', 'cloud', 'cloud point', 'cfpp', 'cold filter plugging point', 'aniline', 'aniline point',
]);

export function isTempSpecLabel(labelOrKey) {
  return TEMP_SPEC_NAMES.has(String(labelOrKey || '').trim().toLowerCase());
}

function normalizeTempUnit(unit) {
  const s = String(unit || '').trim();
  if (!s) return null;
  if (/^(?:°\s*C|deg\.?\s*C|degrees?\s*C|celsius|C)$/i.test(s)) return '°C';
  if (/^(?:°\s*F|deg\.?\s*F|degrees?\s*F|fahrenheit|F)$/i.test(s)) return '°F';
  return null;
}

function fmtTempNumber(val) {
  const r = Math.round(val * 10) / 10;
  const clean = Object.is(r, -0) ? 0 : r;
  return Number.isInteger(clean) ? String(clean) : clean.toFixed(1);
}

/** Parse a temperature spec in °C or °F and return both the primary reading and the converted F/C companion. */
export function parseTempSpec(value, unit = '') {
  if (value == null) return null;
  const raw = String(value).trim();
  if (!raw) return null;

  let normUnit = normalizeTempUnit(unit);
  let prefix = '';
  let numTxt = raw;

  const inlineMatch = raw.match(/^([<>≤≥])?\s*(-?\d[\d,]*\.?\d*)\s*(?:(°|deg\.?|degrees?)\s*([CF])|([CF]))$/i);
  if (inlineMatch) {
    prefix = inlineMatch[1] || '';
    numTxt = inlineMatch[2];
    const inlineScale = (inlineMatch[4] || inlineMatch[5] || '').toUpperCase();
    if (!normUnit && inlineScale) normUnit = `°${inlineScale}`;
  } else {
    const preMatch = raw.match(/^([<>≤≥])\s*(.+)$/);
    if (preMatch) {
      prefix = preMatch[1];
      numTxt = preMatch[2].trim();
    }
  }

  if (normUnit !== '°C' && normUnit !== '°F') return null;
  const num = Number(numTxt.replace(/,/g, ''));
  if (!Number.isFinite(num)) return null;

  const converted = normUnit === '°C' ? (num * 9 / 5 + 32) : ((num - 32) * 5 / 9);
  const altUnit = normUnit === '°C' ? '°F' : '°C';
  const altValue = `${prefix}${fmtTempNumber(converted)}`;
  const primaryValue = `${prefix}${numTxt}`;
  const altText = `${altValue} ${altUnit}`;
  return {
    primaryValue,
    primaryUnit: normUnit,
    altValue,
    altUnit,
    altText,
    summaryText: `${primaryValue} ${normUnit} (${altText})`,
  };
}

const USUAL_TANK = ['API gravity', 'Viscosity @ 50°C', 'Sulfur', 'Flash point', 'Pour point', 'Water'];
const USUAL_UNIT = [
  'API gravity', 'Specific gravity', 'Viscosity @ 50°C', 'Sulfur', 'Carbon residue',
  'Vanadium', 'Nickel', 'Sodium', 'Iron', 'Aluminium + silicon',
];

export function initCoas() {
  const picker = h('input', {
    type: 'file', multiple: true, class: 'hidden',
    onchange: (e) => { const files = [...e.target.files]; e.target.value = ''; if (files.length) dropped(files); },
  });
  els = {
    picker,
    modeBar: h('div', { class: 'coa-mode-bar' }),
    tankWrap: h('div', { class: 'coa-view-stack' }),
    unitWrap: h('div', { class: 'coa-view-stack hidden' }),
    zone: h('div', { class: 'dropzone coa-drop', onclick: () => picker.click() },
      h('span', { class: 'coa-drop-text' },
        h('b', {}, 'Drop a shore tank COA anywhere on this tab'),
        h('span', { class: 'muted' }, ' — PDF, saved email (.msg / .eml) or spreadsheet · you verify tank, date & specs before saving')),
      h('button', { class: 'btn xs primary', type: 'button' }, '+ Upload Tank COA…')),
    tanks: h('div', { class: 'panel' }),
    waiting: h('div', { class: 'panel hidden' }),
    list: h('div', { class: 'panel' }),
    unitTop: h('div', { class: 'dropzone coa-drop coa-unit-drop' }),
    unitFilters: h('div', { class: 'panel coa-filter-panel' }),
    unitSummary: h('div', { class: 'coa-summary-strip' }),
    unitTable: h('div', { class: 'panel' }),
  };
  els.tankWrap.append(els.zone, els.tanks, els.waiting, els.list);
  els.unitWrap.append(els.unitTop, els.unitFilters, els.unitSummary, els.unitTable);
  root().append(els.modeBar, picker, els.tankWrap, els.unitWrap);

  wireDrop(root(), dropped);
  on('board', () => { if (state.view === 'coas') showCoas(); });
}

function setMode(mode) {
  activeMode = mode;
  if (!els) return;
  els.tankWrap.classList.toggle('hidden', mode !== 'tanks');
  els.unitWrap.classList.toggle('hidden', mode !== 'units');
  renderModeBar();
  if (data) {
    if (mode === 'units') renderUnitsView();
    else { renderTanks(); renderWaiting(); renderList(); }
  }
}

export async function focusCoaTracker(detail = {}) {
  filters.dateFrom = '';
  filters.dateTo = '';
  filters.q = detail.q || '';
  filters.counterparty = detail.counterparty || '';
  filters.grade = detail.grade || '';
  filters.side = detail.side || '';
  filters.unitType = detail.unitType || '';
  activeMode = 'units';
  await showCoas();
}

export const coaContext = () => ({ mode: activeMode, filters: { ...filters } });
export async function restoreCoas(ctx) {
  Object.assign(filters, ctx.filters);
  activeMode = ctx.mode;
  await showCoas();
}

export async function showCoas() {
  try {
    data = await get('/coas');
    // Auto-select Cargo & Parcel Quality on very first visit if shore tanks are empty and delivery units exist
    if (activeMode === 'tanks' && !data.coas.length && (data.delivery_units || []).length) {
      activeMode = 'units';
    }
    els.tankWrap.classList.toggle('hidden', activeMode !== 'tanks');
    els.unitWrap.classList.toggle('hidden', activeMode !== 'units');
    renderModeBar();
    renderTanks();
    renderWaiting();
    renderList();
    renderUnitsView();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function renderModeBar() {
  if (!els || !data) return;
  const tankCount = data.coas?.length || 0;
  const unitCount = data.delivery_units?.length || 0;
  const waitCount = data.waiting?.length || 0;
  els.modeBar.replaceChildren(
    h('div', { class: 'coa-seg' },
      h('button', {
        class: `coa-seg-btn ${activeMode === 'units' ? 'active' : ''}`,
        onclick: () => setMode('units'),
      }, 'Cargo & Parcel Quality', h('span', { class: 'seg-count' }, String(unitCount))),
      h('button', {
        class: `coa-seg-btn ${activeMode === 'tanks' ? 'active' : ''}`,
        onclick: () => setMode('tanks'),
      }, 'Shore Tanks', h('span', { class: 'seg-count' }, String(tankCount)))),
    waitCount
      ? h('button', {
          class: 'pill warn coa-wait-pill',
          title: 'COA / COQ files in Scylla not yet filed against a shore tank or cargo / parcel',
          onclick: () => setMode('tanks'),
        }, `${waitCount} unfiled COA${waitCount > 1 ? 's' : ''}`)
      : null,
    h('span', { class: 'spacer' }),
    activeMode === 'units'
      ? h('span', { class: 'small muted' }, 'Track API · Viscosity · Sulfur · MCR · Metals across cargo & parcel COAs & export for analysts')
      : h('span', { class: 'small muted' }, 'Latest certificate per shore tank & receipts since sample date'));
}

const openMovement = (movementId, unitId) => document.dispatchEvent(new CustomEvent('open-movement', {
  detail: { movementId, target: unitId ? { key: 'coa', unitId } : { key: 'documents' } },
}));

export function ago(days) {
  if (days <= 0) return days === 0 ? 'sampled today' : 'dated ahead of today';
  return days === 1 ? '1 day ago' : `${days} days ago`;
}

/** Has product gone into the tank after the sample? That, more than age, is what makes a COA out of date. */
export function freshness(c) {
  const s = c.since;
  if (!s.count) {
    return h('span', {
      class: 'pill ok',
      title: 'No product has gone into this tank after the sample date, so the certificate still describes what is in it.',
    }, '✓ No receipts since');
  }
  const lines = s.movements.map((m) => `${fmtDate(m.move_date)}  +${fmtNum(m.bbl)} bbl  ${m.description || m.move_code}`);
  return h('span', {
    class: 'pill warn',
    title: [`Into the tank after the sample date (${s.count} movement${s.count > 1 ? 's' : ''}) — the tank is no longer just what was tested:`, ...lines].join('\n'),
  }, `+${fmtNum(s.bbl)} bbl since`);
}

// ---------------------------------------------------------------- Shore Tanks view

function renderTanks() {
  const order = new Map(data.catalog.map((c, i) => [c.key, i]));
  const labels = new Map();
  for (const t of data.tanks) for (const s of t.latest?.specs || []) if (!labels.has(s.key)) labels.set(s.key, s.label);
  const keys = [...labels.keys()].sort((a, b) => (order.get(a) ?? 999) - (order.get(b) ?? 999));

  const head = data.tanks.map((t) => {
    const c = t.latest;
    return h('th', { class: `coa-tank coa-grade-${t.grade} ${c ? '' : 'none'}` },
      h('div', { class: 'coa-tank-top' },
        h('span', { class: 'coa-tank-name' }, t.id, h('span', { class: `grade-tag grade-${t.grade}` }, t.grade)),
        c ? h('span', { class: 'coa-actions' },
          h('button', { class: 'btn xs primary', title: c.filename, onclick: () => openDoc(c.document_id) }, 'Open'),
          h('button', { class: 'btn xs', title: `Copy ${c.filename} to clipboard — press Ctrl+V in Outlook to attach`, onclick: () => copyDoc(c.document_id, c.filename) }, 'Copy'),
          h('button', { class: 'btn xs', onclick: () => coaDialog(c.document_id) }, 'Edit')) : null),
      c
        ? [
          h('div', { class: 'coa-meta' },
            h('span', { class: 'coa-date', title: 'Date the sample was taken' }, fmtDate(c.sample_date, true)),
            h('span', { class: 'coa-age' }, ` · ${ago(c.age_days)}${c.lab ? ` · ${c.lab}` : ''}`)),
          h('div', { class: 'coa-fresh-row' }, freshness(c)),
        ]
        : h('div', { class: 'coa-none' }, 'No COA yet'));
  });
  const body = keys.map((key) => h('tr', {},
    h('th', { class: `coa-spec ${CORE_SPECS.has(key) ? 'core' : ''}` }, labels.get(key)),
    data.tanks.map((t) => {
      const readings = t.latest?.specs.filter((x) => x.key === key) || [];
      const s = readings[0];
      if (!t.latest) return h('td', { class: 'num none' });
      if (!s) return h('td', { class: 'num muted empty-spec', title: 'Not on this tank\'s certificate' }, '—');
      const tp = parseTempSpec(s.value, s.unit);
      if (tp && readings.length === 1) {
        return h('td', { class: 'num val-cell nowrap', title: `${s.label}: ${tp.summaryText}` },
          h('span', { class: 'val' }, tp.primaryValue),
          ' ',
          h('span', { class: 'unit' }, tp.primaryUnit),
          h('span', { class: 'temp-alt' }, tp.altText));
      }
      return h('td', { class: 'num val-cell' }, readings.map(r => h('div', { title: readingNotes(r) },
        h('span', { class: 'val' }, r.value), r.unit ? [' ', h('span', { class: 'unit' }, r.unit)] : null,
        readings.length > 1 ? h('small', { class: 'unit' }, ` · ${[r.method, r.procedure, r.sample_id].filter(Boolean).join(' / ')}`) : null)));
    })));
  els.tanks.replaceChildren(
    h('h3', {}, 'Tank specs', h('span', { class: 'small muted' }, 'latest certificate per tank, by sample date')),
    h('div', { class: 'scroll' },
      h('table', { class: 'coa-matrix' },
        h('thead', {}, h('tr', {}, h('th', { class: 'coa-spec corner' }, 'Property'), head)),
        h('tbody', {}, body)),
      keys.length ? null : h('div', { class: 'empty' }, 'No tank certificates filed yet. Drop the first one above.')));
}

/** COA / COQ files that are in Scylla (often on a movement) but whose specs have not been filed yet. */
function renderWaiting() {
  const docs = data.waiting;
  els.waiting.classList.toggle('hidden', !docs.length);
  if (!docs.length) return;
  const moveOpts = (data.movements || []).map((m) => [String(m.id), movementOptionLabel(m)]);
  els.waiting.replaceChildren(
    h('h3', {}, `Not yet filed (${docs.length})`, h('span', { class: 'small muted' }, 'COA / COQ files in Scylla whose specs have not been filed against a shore tank or cargo / parcel')),
    h('div', { class: 'coa-waiting' }, docs.map((d) => {
      const moveSel = h('select', {
        class: 'wait-move-sel',
        title: 'Choose or change which movement this certificate file is linked to',
        onchange: async (e) => {
          const nextMid = e.target.value ? Number(e.target.value) : null;
          try {
            await put(`/documents/${d.id}`, { movement_id: nextMid });
            const chosen = (data.movements || []).find((m) => m.id === nextMid);
            toast(chosen ? `Linked ${d.filename} to ${chosen.move_code}` : `Unlinked ${d.filename} from movement`);
            await refreshBoard();
          } catch (err) {
            toast(err.message, { kind: 'error' });
            e.target.value = d.movement_id ? String(d.movement_id) : '';
          }
        },
      }, options(moveOpts, d.movement_id ? String(d.movement_id) : '', { blank: true, blankLabel: '— Not on a movement —' }));

      return h('div', { class: 'doc-row' },
        h('span', { class: 'chip' }, d.doc_type),
        h('span', { class: 'fname', title: d.filename }, d.filename),
        h('span', { class: 'wait-move-wrap' },
          moveSel,
          d.movement_id
            ? h('button', { class: 'linkbtn small', title: 'Open this movement on the Operations Board', onclick: () => openMovement(d.movement_id) }, '↗')
            : null),
        h('span', { class: 'small muted' }, `added ${fmtDate(d.added_at.slice(0, 10))}`),
        h('button', { class: 'btn xs primary', onclick: () => coaDialog(d.id) }, 'File to Tank'),
        h('button', { class: 'btn xs', onclick: () => unitCoaDialog({ documentId: d.id, movementId: d.movement_id }) }, 'File to Cargo / Parcel'),
        h('button', { class: 'btn xs', onclick: () => openDoc(d.id) }, 'Open'),
        h('button', { class: 'btn xs', title: `Copy ${d.filename} to clipboard — press Ctrl+V in Outlook to attach`, onclick: () => copyDoc(d.id, d.filename) }, 'Copy'),
        d.movement_id ? null : h('button', { class: 'btn xs danger', title: 'Delete this file from the document vault', onclick: () => discard(d) }, '×'));
    })));
}

async function discard(d) {
  if (!(await confirmDialog(`Delete ${d.filename} from the document vault?`, { okLabel: 'Delete', danger: true }))) return;
  try {
    await del(`/documents/${d.id}`);
    await refreshBoard();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function sedimentChipText(s, source) {
  const { value, derived, coverage, evidence } = sedimentInputDisplay({ ...source, predicted: predictedUnit(source) }, s);
  const qualifier = derived || ['assumption', 'assumed', 'inherited'].includes(s.evidence) || s._override
    ? ` · ${evidence} · unverified` : '';
  return `${value || 'Not reported'}${s.unit ? ' ' + s.unit : ''}${qualifier}${derived ? ` · ${fmtNum(coverage, 3)}% input mass covered` : ''}`;
}

export function specChips(specs, limit = 6, source = {}) {
  const stream = { ...source, specs };
  const rank = (s) => {
    const idx = SPEC_PRIORITY.indexOf(s.key);
    return idx >= 0 ? idx : 100;
  };
  const sorted = [...(specs || [])].sort((a, b) => rank(a) - rank(b));
  const shown = sorted.slice(0, limit).map((s) => {
    const lbl = SPEC_SHORT[s.key] || s.label;
    if (isSedimentAssay(s.key)) return h('span', { class: 'spec-chip', title: readingNotes(s) || s.label },
      h('span', { class: 'k' }, lbl), ' ', sedimentChipText(s, stream));
    const tp = parseTempSpec(s.value, s.unit);
    if (tp) {
      return h('span', { class: 'spec-chip', title: `${s.label}: ${tp.summaryText}` },
        h('span', { class: 'k' }, lbl), ' ',
        h('b', {}, tp.primaryValue), ` ${tp.primaryUnit}`,
        h('span', { class: 'temp-alt' }, tp.altText));
    }
    return h('span', { class: 'spec-chip', title: [`${s.label}: ${s.value}${s.unit ? ' ' + s.unit : ''}`, readingNotes(s)].filter(Boolean).join('\n') },
      h('span', { class: 'k' }, lbl), ' ', h('b', {}, s.value), s.unit && s.unit !== '°API' ? ` ${s.unit}` : '');
  });
  if (sorted.length > limit) {
    const rest = sorted.slice(limit).map((s) => {
      if (isSedimentAssay(s.key)) return `${s.label || SPEC_SHORT[s.key]}: ${sedimentChipText(s, stream)}`;
      const tp = parseTempSpec(s.value, s.unit);
      return tp ? `${s.label}: ${tp.summaryText}` : `${s.label}: ${s.value}${s.unit ? ' ' + s.unit : ''}`;
    }).join('\n');
    shown.push(h('span', { class: 'spec-chip more', title: rest }, `+${sorted.length - limit}`));
  }
  return shown;
}

function renderList() {
  const coas = data.coas;
  const stop = (fn) => (e) => { e.stopPropagation(); fn(); };
  els.list.replaceChildren(
    h('h3', {}, `All shore tank certificates (${coas.length})`, h('span', { class: 'small muted' }, 'newest sample first · click a row to edit')),
    coas.length
      ? h('table', { class: 'grid coa-list' },
          h('thead', {}, h('tr', {}, ['Sampled', 'Tank', 'Lab', 'Key specs', 'File', 'Filed', ''].map((x) => h('th', {}, x)))),
          h('tbody', {}, coas.map((c) => h('tr', { title: 'Check or change this certificate', onclick: () => coaDialog(c.document_id) },
            h('td', { class: 'nowrap' }, h('b', {}, fmtDate(c.sample_date, true)), h('span', { class: 'small muted' }, ` · ${ago(c.age_days)}`)),
            h('td', { class: 'nowrap' }, c.tank_id ? h('b', {}, c.tank_id) : h('span', { class: 'muted' }, 'no tank'), ' ',
              c.latest ? h('span', { class: 'pill ok coa-current', title: 'The most recent certificate for this tank — the one shown above' }, 'current') : null),
            h('td', { class: 'nowrap' }, c.lab || ''),
            h('td', { class: 'coa-spec-pills' }, c.specs.length ? specChips(c.specs, 6, c) : h('span', { class: 'muted small' }, 'no specs entered')),
            h('td', { class: 'coa-file' }, h('div', { class: 'fname', title: c.filename }, c.filename),
              c.movement_id ? h('button', { class: 'linkbtn small', title: 'Open the movement this file is on', onclick: stop(() => openMovement(c.movement_id)) }, `on ${c.move_code}`) : null),
            h('td', { class: 'small nowrap' }, fmtDate(c.created_at.slice(0, 10)), c.updated_by ? h('span', { class: 'muted' }, ` · ${c.updated_by}`) : null),
            h('td', { class: 'nowrap' },
              h('button', { class: 'btn xs primary', onclick: stop(() => openDoc(c.document_id)) }, 'Open'), ' ',
              h('button', { class: 'btn xs', title: `Copy ${c.filename} to clipboard — press Ctrl+V in Outlook to attach`, onclick: stop(() => copyDoc(c.document_id, c.filename)) }, 'Copy'), ' ',
              h('button', { class: 'btn xs danger', title: 'Remove this certificate', onclick: stop(() => removeTankCoa(c)) }, '×'))))))
      : h('div', { class: 'empty' }, 'Nothing here yet.'));
}

async function removeTankCoa(c) {
  const what = `${c.tank_id ? `the ${c.tank_id} certificate` : 'the certificate'} sampled ${fmtDate(c.sample_date, true)}`;
  const ok = await confirmDialog(c.movement_id
    ? `Remove ${what} from the COAs tab? The file itself stays on movement ${c.move_code}.`
    : `Remove ${what}? The file (${c.filename}) is deleted from the document vault too.`, { okLabel: 'Remove', danger: true });
  if (!ok) return;
  try {
    await del(`/coas/${c.id}`);
    await refreshBoard();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

// ---------------------------------------------------------------- Cargo & Parcel Quality Tracker view

function specNum(val) {
  if (val == null) return null;
  const s = String(val).trim().replace(/^[<>≤≥\s]+/, '').replace(/,/g, '');
  if (!s) return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

function filteredUnits() {
  const all = data?.delivery_units || [];
  const q = filters.q.trim().toLowerCase();
  const cp = filters.counterparty.trim().toLowerCase();
  const gr = filters.grade.trim().toUpperCase();
  const sd = filters.side.trim().toUpperCase();
  const ut = filters.unitType.trim().toUpperCase();
  const dFrom = filters.dateFrom;
  const dTo = filters.dateTo;

  const out = all.filter((r) => {
    if (cp && !(r.counterparties || []).some((c) => c.toLowerCase() === cp || c.toLowerCase().includes(cp))
        && !(r.description || '').toLowerCase().includes(cp)) return false;
    if (gr && !(r.grades || []).map((x) => x.toUpperCase()).includes(gr)) return false;
    if (sd && !(r.sides || []).map((x) => x.toUpperCase()).includes(sd)) return false;
    if (ut && (r.unit_type || '').toUpperCase() !== ut) return false;
    const eff = r.effective_date || r.move_date || '';
    if (dFrom && eff < dFrom) return false;
    if (dTo && eff > dTo) return false;
    if (q) {
      const hay = [
        r.name, r.counterparty, r.move_code, r.trade_number,
        ...(r.term_stems || []), r.grade, r.location, r.description, r.lab, r.notes,
      ].filter(Boolean).join(' ').toLowerCase();
      if (!q.split(/\s+/).every((tok) => hay.includes(tok))) return false;
    }
    return true;
  });

  out.sort((a, b) => {
    const ka = `${a.effective_date || ''}|${a.move_date || ''}|${String(a.id).padStart(8, '0')}`;
    const kb = `${b.effective_date || ''}|${b.move_date || ''}|${String(b.id).padStart(8, '0')}`;
    return filters.sortDir === 'asc' ? ka.localeCompare(kb) : kb.localeCompare(ka);
  });
  return out;
}

const predictedUnit = (r) => r.predicted || String(r.lab || '').toUpperCase() === 'CHARYBDIS PREDICTED' ||
  /^(Predicted blend quality from Charybdis|Predicted post-blend specs for )/.test(r.notes || '');

function computeClientSummary(sourceRows) {
  const rows = sourceRows.filter((r) => !predictedUnit(r));
  let totalBbl = 0;
  let withSpecs = 0;
  const unitVol = (r) => {
    const v = r.volume_bbl ?? r.effective_volume_bbl;
    return typeof v === 'number' && v > 0 ? v : null;
  };
  for (const r of rows) {
    if ((r.specs || []).length) withSpecs += 1;
    const v = unitVol(r);
    if (v) totalBbl += v;
  }

  const statOf = (getter) => {
    const pairs = [];
    for (const r of rows) {
      const val = getter(r);
      if (typeof val === 'number' && Number.isFinite(val)) {
        pairs.push([val, unitVol(r)]);
      }
    }
    if (!pairs.length) return null;
    const useVol = pairs.every(([, w]) => w != null);
    const wSum = pairs.reduce((s, [, w]) => s + (useVol ? w : 1), 0) || 1;
    const avg = pairs.reduce((s, [v, w]) => s + v * (useVol ? w : 1), 0) / wSum;
    const vals = pairs.map(([v]) => v);
    return { avg, min: Math.min(...vals), max: Math.max(...vals), count: pairs.length };
  };

  // Blend API via SG
  const sgStat = statOf((r) => r.sg ?? (r.api != null ? sgFromApi(r.api) : null));
  const apiRaw = statOf((r) => r.api);
  const apiStat = sgStat && apiRaw
    ? { avg: apiFromSg(sgStat.avg), min: apiRaw.min, max: apiRaw.max, count: apiRaw.count }
    : apiRaw;

  const keyVal = (key) => (r) => specNum(r.spec_map?.[key]);
  return {
    count: rows.length,
    withSpecs,
    totalBbl,
    api: apiStat,
    sg: sgStat,
    visc50: statOf(keyVal('visc50')),
    visc100: statOf(keyVal('visc100')),
    sulfur: statOf(keyVal('sulfur')),
    carbon: statOf(keyVal('carbon')),
    metalsTotal: statOf((r) => r.metals_total),
    vanadium: statOf(keyVal('vanadium')),
    nickel: statOf(keyVal('nickel')),
    sodium: statOf(keyVal('sodium')),
    iron: statOf(keyVal('iron')),
    alsi: statOf((r) => r.alsi_effective),
  };
}

async function exportQualitySheet() {
  const params = new URLSearchParams();
  if (filters.q.trim()) params.set('q', filters.q.trim());
  if (filters.counterparty) params.set('counterparty', filters.counterparty);
  if (filters.grade) params.set('grade', filters.grade);
  if (filters.side) params.set('side', filters.side);
  if (filters.unitType) params.set('unit_type', filters.unitType);
  if (filters.dateFrom) params.set('date_from', filters.dateFrom);
  if (filters.dateTo) params.set('date_to', filters.dateTo);
  const qs = params.toString();
  try {
    const name = await download(`/delivery-units/export${qs ? `?${qs}` : ''}`, 'Quality_Tracking.xlsx');
    toast(`Exported ${name}`);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function renderUnitsView() {
  if (!els || !data) return;

  // 1. Top action / drop bar
  els.unitTop.replaceChildren(
    h('span', { class: 'coa-drop-text', onclick: () => els.picker.click() },
      h('b', {}, 'Drop a Cargo / Parcel COA anywhere on this tab'),
      h('span', { class: 'muted' }, ' — PDF, email (.msg / .eml) or spreadsheet · or enter figures manually without a file')),
    h('div', { class: 'coa-unit-actions' },
      h('button', { class: 'btn xs', type: 'button', onclick: () => els.picker.click() }, '+ Upload COA…'),
      h('button', {
        class: 'btn xs primary', type: 'button',
        title: 'Add a cargo / parcel unit (vessel, barge, rail, truck, or tank transfer) on a delivery and enter its quality specs manually (or from a file)',
        onclick: () => unitCoaDialog({}),
      }, '+ Manual Specs…'),
      h('button', {
        class: 'btn xs export-xlsx-btn', type: 'button',
        title: 'Download an unlocked, analyst-ready Excel Cargo & Parcel Quality Tracking Sheet for the current filter (chronological, with weighted averages & min/max)',
        onclick: exportQualitySheet,
      }, '⬇ Export Quality Sheet (.xlsx)')));

  // 2. Filter bar (preserving focus if typing in search box)
  const all = data.delivery_units || [];
  const cpSet = new Set();
  const gradeSet = new Set();
  for (const r of all) {
    for (const c of r.counterparties || []) if (c) cpSet.add(c);
    for (const g of r.grades || []) if (g) gradeSet.add(g);
  }
  const cpChoices = [...cpSet].sort((a, b) => a.localeCompare(b)).map((c) => [c, c]);
  const gradeChoices = [...new Set([...(state.meta?.grades || []), ...gradeSet])].map((g) => [g, g]);

  const hasActiveFilter = Boolean(
    filters.q || filters.counterparty || filters.grade || filters.side || filters.unitType || filters.dateFrom || filters.dateTo,
  );

  const searchInput = h('input', {
    type: 'search',
    class: 'coa-search',
    placeholder: 'Search counterparty (e.g. Marathon), cargo / parcel, move code, trade #…',
    value: filters.q,
    oninput: (e) => { filters.q = e.target.value; renderUnitsResults(); },
  });
  const cpSel = h('select', {
    onchange: (e) => { filters.counterparty = e.target.value; renderUnitsView(); },
  }, options(cpChoices, filters.counterparty, { blank: true, blankLabel: 'All counterparties' }));
  const gradeSel = h('select', {
    onchange: (e) => { filters.grade = e.target.value; renderUnitsView(); },
  }, options(gradeChoices, filters.grade, { blank: true, blankLabel: 'All grades' }));
  const sideSel = h('select', {
    onchange: (e) => { filters.side = e.target.value; renderUnitsView(); },
  }, options([['BUY', 'Buy'], ['SELL', 'Sell']], filters.side, { blank: true, blankLabel: 'All sides' }));
  const typeSel = h('select', {
    onchange: (e) => { filters.unitType = e.target.value; renderUnitsView(); },
  }, options([
    ['BARGE', 'Barges'],
    ['VESSEL', 'Vessels'],
    ['RAIL', 'Rail'],
    ['TRUCK', 'Trucks'],
    ['TRANSFER', 'Transfers'],
  ], filters.unitType, { blank: true, blankLabel: 'All types' }));
  const fromInp = h('input', {
    type: 'date', value: filters.dateFrom, title: 'Sample / delivery date from',
    onchange: (e) => { filters.dateFrom = e.target.value; renderUnitsView(); },
  });
  const toInp = h('input', {
    type: 'date', value: filters.dateTo, title: 'Sample / delivery date to',
    onchange: (e) => { filters.dateTo = e.target.value; renderUnitsView(); },
  });
  const sortSel = h('select', {
    title: 'Sort order of deliveries',
    onchange: (e) => { filters.sortDir = e.target.value; renderUnitsResults(); },
  }, options([['desc', 'Newest first'], ['asc', 'Chronological (oldest → newest)']], filters.sortDir));

  els.unitFilters.replaceChildren(
    h('div', { class: 'coa-filter-row' },
      searchInput,
      cpSel,
      gradeSel,
      sideSel,
      typeSel,
      h('span', { class: 'coa-date-range' }, fromInp, h('span', { class: 'muted' }, '–'), toInp),
      sortSel,
      hasActiveFilter
        ? h('button', {
            class: 'btn xs',
            onclick: () => {
              Object.assign(filters, { q: '', counterparty: '', grade: '', side: '', unitType: '', dateFrom: '', dateTo: '' });
              renderUnitsView();
            },
          }, 'Clear')
        : null));

  renderUnitsResults();
}

function renderUnitsResults() {
  const rows = filteredUnits();
  const sum = computeClientSummary(rows);

  const statCard = (title, st, dp = 2, unit = '', extra = null) => h('div', { class: 'coa-stat-card' },
    h('div', { class: 'st-lbl' }, title),
    st
      ? [
          h('div', { class: 'st-val' }, fmtNum(st.avg, dp), unit ? h('span', { class: 'st-unit' }, ` ${unit}`) : null),
          h('div', { class: 'st-sub' },
            st.count > 1 ? `range ${fmtNum(st.min, dp)} – ${fmtNum(st.max, dp)}` : '1 reading',
            extra ? ` · ${extra}` : ''),
        ]
      : h('div', { class: 'st-empty muted' }, '—'));

  const viscStat = sum.visc50 || sum.visc100;
  const viscTitle = sum.visc50 ? 'Visc @ 50°C' : (sum.visc100 ? 'Visc @ 100°C' : 'Viscosity');
  const metalSub = [
    sum.vanadium ? `V ${fmtNum(sum.vanadium.avg, 0)}` : null,
    sum.nickel ? `Ni ${fmtNum(sum.nickel.avg, 0)}` : null,
    sum.sodium ? `Na ${fmtNum(sum.sodium.avg, 0)}` : null,
    sum.iron ? `Fe ${fmtNum(sum.iron.avg, 0)}` : null,
    sum.alsi ? `Al+Si ${fmtNum(sum.alsi.avg, 0)}` : null,
  ].filter(Boolean).join(' · ');

  els.unitSummary.replaceChildren(
    h('div', { class: 'coa-stat-card primary' },
      h('div', { class: 'st-lbl' }, filters.counterparty ? `${filters.counterparty} Parcels` : 'Cargoes / Parcels'),
      h('div', { class: 'st-val' }, `${sum.count}`, h('span', { class: 'st-unit' }, sum.count === 1 ? ' parcel' : ' parcels')),
      h('div', { class: 'st-sub' },
        sum.totalBbl ? `${fmtNum(sum.totalBbl, 0)} bbl` : 'volume optional',
        ` · ${sum.withSpecs} with specs${rows.length > sum.count ? ` · ${rows.length - sum.count} predictions excluded` : ''}`)),
    statCard('API Gravity', sum.api, 2, '°API', sum.sg ? `SG ${sum.sg.avg.toFixed(4)}` : null),
    statCard(viscTitle, viscStat, 1, 'cSt'),
    statCard('Sulfur', sum.sulfur, 3, 'wt%'),
    statCard('MCR (Carbon Res.)', sum.carbon, 2, 'wt%'),
    h('div', { class: 'coa-stat-card metals' },
      h('div', { class: 'st-lbl' }, 'Metals (Σ & Avg)'),
      sum.metalsTotal
        ? [
            h('div', { class: 'st-val' }, fmtNum(sum.metalsTotal.avg, 1), h('span', { class: 'st-unit' }, ' ppm')),
            h('div', { class: 'st-sub', title: metalSub }, metalSub || `range ${fmtNum(sum.metalsTotal.min, 1)} – ${fmtNum(sum.metalsTotal.max, 1)}`),
          ]
        : h('div', { class: 'st-empty muted' }, '—')));

  const stop = (fn) => (e) => { e.stopPropagation(); fn(); };
  const cellVal = (txt, cls = '') => (txt != null && txt !== ''
    ? h('td', { class: `num ${cls}` }, String(txt))
    : h('td', { class: 'num muted empty-spec' }, '—'));

  const tempCell = (r, key) => {
    const sObj = (r.specs || []).find((x) => x.key === key);
    if (!sObj || sObj.value == null || sObj.value === '') {
      return h('td', { class: 'num muted empty-spec' }, '—');
    }
    const tp = parseTempSpec(sObj.value, sObj.unit);
    if (tp) {
      return h('td', { class: 'num nowrap', title: `${sObj.label}: ${tp.summaryText}` },
        h('span', { class: 'bold-val' }, tp.primaryValue), ' ',
        h('span', { class: 'temp-unit' }, tp.primaryUnit),
        h('span', { class: 'temp-alt' }, tp.altText));
    }
    return cellVal(`${sObj.value}${sObj.unit ? ' ' + sObj.unit : ''}`);
  };

  const otherSummary = (r) => {
    const shownKeys = new Set([
      'api', 'sg', 'visc50', 'visc100', 'sulfur', 'carbon',
      'vanadium', 'nickel', 'sodium', 'iron', 'alsi', 'aluminium', 'silicon',
      'flash', 'pour',
    ]);
    const rest = (r.specs || []).filter((s) => !shownKeys.has(s.key));
    if (!rest.length) return h('span', { class: 'muted' }, '—');
    const tip = rest.map((s) => {
      if (isSedimentAssay(s.key)) return `${s.label || SPEC_SHORT[s.key]}: ${sedimentChipText(s, r)}`;
      const tp = parseTempSpec(s.value, s.unit);
      return tp ? `${s.label}: ${tp.summaryText}` : `${s.label}: ${s.value}${s.unit ? ' ' + s.unit : ''}`;
    }).join('\n');
    return h('span', { class: 'coa-other-pills', title: tip },
      rest.slice(0, 2).map((s) => {
        const lbl = SPEC_SHORT[s.key] || s.label;
        if (isSedimentAssay(s.key)) return h('span', { class: 'spec-chip' }, `${lbl} ${sedimentChipText(s, r)}`);
        const tp = parseTempSpec(s.value, s.unit);
        if (tp) {
          return h('span', { class: 'spec-chip' },
            h('span', { class: 'k' }, lbl), ' ',
            h('b', {}, tp.primaryValue), ` ${tp.primaryUnit}`,
            h('span', { class: 'temp-alt' }, tp.altText));
        }
        return h('span', { class: 'spec-chip' },
          h('span', { class: 'k' }, lbl), ' ', h('b', {}, s.value));
      }),
      rest.length > 2 ? h('span', { class: 'spec-chip more' }, `+${rest.length - 2}`) : null);
  };

  els.unitTable.replaceChildren(
    h('div', { class: 'coa-table-head' },
      h('h3', {},
        `Cargo & Parcel COAs (${rows.length})`,
        h('span', { class: 'small muted' }, 'click any row to view or edit specs · chronological Excel export includes all columns')),
      rows.length
        ? h('button', { class: 'btn xs', title: 'Download an Excel Cargo & Parcel Quality Tracking Sheet for the current filter', onclick: exportQualitySheet }, '⬇ Export filtered (.xlsx)')
        : null),
    rows.length
      ? h('div', { class: 'scroll' },
          h('table', { class: 'grid coa-quality-table' },
            h('thead', {}, h('tr', {},
              h('th', {}, 'Date'),
              h('th', {}, 'Counterparty / Deal'),
              h('th', {}, 'Cargo / Parcel'),
              h('th', { class: 'num' }, 'Vol (bbl)'),
              h('th', { class: 'num grp-grav', title: 'API Gravity (°API)' }, 'API'),
              h('th', { class: 'num grp-grav', title: 'Specific Gravity 60/60°F' }, 'SG'),
              h('th', { class: 'num grp-visc', title: 'Kinematic Viscosity @ 50°C (or 100°C when marked), cSt' }, 'Visc (cSt)'),
              h('th', { class: 'num grp-sulf', title: 'Sulfur, wt%' }, 'Sulfur %'),
              h('th', { class: 'num grp-mcr', title: 'Micro / Conradson Carbon Residue, wt%' }, 'MCR %'),
              h('th', { class: 'num grp-met', title: 'Total measured metals (ppm)' }, 'Metals Σ'),
              h('th', { class: 'num grp-met', title: 'Vanadium, mg/kg (ppm)' }, 'V'),
              h('th', { class: 'num grp-met', title: 'Nickel, mg/kg (ppm)' }, 'Ni'),
              h('th', { class: 'num grp-met', title: 'Sodium, mg/kg (ppm)' }, 'Na'),
              h('th', { class: 'num grp-met', title: 'Iron, mg/kg (ppm)' }, 'Fe'),
              h('th', { class: 'num grp-met', title: 'Aluminium + Silicon (cat fines), mg/kg (ppm)' }, 'Al+Si'),
              h('th', { class: 'num grp-temp', title: 'Flash Point — shown in both °F and °C' }, 'Flash'),
              h('th', { class: 'num grp-temp', title: 'Pour Point — shown in both °F and °C' }, 'Pour'),
              h('th', {}, 'Other specs'),
              h('th', {}, 'Lab / File'),
              h('th', {}))),
            h('tbody', {}, rows.map((r) => {
              const sm = r.spec_map || {};
              const vol = r.volume_bbl ?? r.effective_volume_bbl;
              const viscTxt = sm.visc50
                ? sm.visc50
                : sm.visc100 ? `${sm.visc100} (100°)` : (sm.visc40 ? `${sm.visc40} (40°)` : sm.visc || null);
              const alsiTxt = sm.alsi ?? (r.alsi_effective != null ? fmtNum(r.alsi_effective, 1) : null);
              const apiTxt = sm.api ?? (r.api != null ? r.api.toFixed(2) : null);
              const sgTxt = sm.sg ?? (r.sg != null ? r.sg.toFixed(4) : null);
              const viscNum = specNum(sm.visc50) ?? specNum(sm.visc100) ?? specNum(sm.visc40) ?? specNum(sm.visc);

              return h('tr', {
                title: 'Click to view or edit full COA specs for this cargo / parcel',
                onclick: () => unitCoaDialog({ movementId: r.movement_id, unit: r }),
              },
                h('td', { class: 'nowrap' },
                  h('b', {}, fmtDate(r.effective_date, true)),
                  h('div', {},
                    h('button', {
                      class: 'linkbtn small',
                      title: 'Open this parcel on its movement',
                      onclick: stop(() => openMovement(r.movement_id, r.id)),
                    }, r.move_code))),
                h('td', { class: 'coa-cp-cell' },
                  h('div', { class: 'coa-cp-line' },
                    r.side ? h('span', { class: `side side-${r.side.split('/')[0]}` }, r.side) : null,
                    r.counterparty
                      ? h('button', {
                          class: 'linkbtn coa-cp-btn',
                          title: `Filter tracker to ${r.counterparty}`,
                          onclick: stop(() => { filters.counterparty = r.counterparties?.[0] || r.counterparty; renderUnitsView(); }),
                        }, r.counterparty)
                      : h('span', { class: 'muted' }, r.description || '—')),
                  h('div', { class: 'small muted' },
                    [r.grade, r.location, r.trade_number].filter(Boolean).join(' · '))),
                h('td', { class: 'nowrap' },
                  h('span', { class: `unit-badge unit-${(r.unit_type || 'BARGE').toLowerCase()}` }, r.unit_type),
                  ' ',
                  h('b', {}, r.name)),
                cellVal(vol != null ? fmtNum(vol, 0) : null),
                cellVal(apiTxt, 'bold-val'),
                cellVal(sgTxt),
                cellVal(viscTxt, 'bold-val'),
                cellVal(sm.sulfur, 'bold-val'),
                cellVal(sm.carbon, 'bold-val'),
                cellVal(r.metals_total != null ? fmtNum(r.metals_total, 1) : null, 'metals-col'),
                cellVal(sm.vanadium),
                cellVal(sm.nickel),
                cellVal(sm.sodium),
                cellVal(sm.iron),
                cellVal(alsiTxt),
                tempCell(r, 'flash'),
                tempCell(r, 'pour'),
                h('td', {}, otherSummary(r)),
                h('td', { class: 'coa-file nowrap' },
                  r.lab ? h('div', { class: 'small' }, h('b', {}, r.lab)) : null,
                  r.document_id
                    ? h('div', { class: 'coa-file-links' },
                        h('button', {
                          class: 'linkbtn small',
                          title: r.filename || 'Open COA file',
                          onclick: stop(() => openDoc(r.document_id)),
                        }, 'Open'),
                        h('span', { class: 'small muted' }, ' · '),
                        h('button', {
                          class: 'linkbtn small',
                          title: `Copy ${r.filename || 'COA file'} to clipboard — press Ctrl+V in Outlook to attach`,
                          onclick: stop(() => copyDoc(r.document_id, r.filename)),
                        }, 'Copy'))
                    : h('span', { class: 'small muted' }, predictedUnit(r) ? 'Prediction · no lab sample' : 'manual · no file')),
                h('td', { class: 'nowrap' },
                  !predictedUnit(r) && (r.api != null || viscNum != null)
                    ? h('button', {
                        class: 'btn xs',
                        title: 'Send API / SG / Viscosity and volume to Adjustments',
                        onclick: stop(() => document.dispatchEvent(new CustomEvent('open-adjust', {
                          detail: {
                            api: r.api,
                            sg: r.sg,
                            visc: viscNum,
                            qtyBbl: vol,
                            label: `${r.move_code} · ${r.name}`,
                          },
                        }))),
                      }, 'Adjust →')
                    : null,
                  ' ',
                  h('button', {
                    class: 'btn xs danger',
                    title: `Remove ${r.name} from ${r.move_code}`,
                    onclick: stop(() => removeUnitFromTab(r)),
                  }, '×')));
            }))))
      : h('div', { class: 'empty' },
          (data.delivery_units || []).length
            ? 'No cargo / parcel COAs match the current filters.'
            : 'No cargo / parcel COAs entered yet. Click "+ Manual Specs…", drop a COA above, or add cargo / parcel units inside any movement on the Operations Board.'));
}

async function removeUnitFromTab(r) {
  const ok = await confirmDialog(
    `Remove ${r.unit_type.toLowerCase()} ${r.name} from movement ${r.move_code}?${r.document_id ? ' Any attached COA PDF stays on the movement.' : ''}`,
    { okLabel: 'Remove', danger: true },
  );
  if (!ok) return;
  try {
    await del(`/delivery-units/${r.id}`);
    await refreshBoard();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

// ---------------------------------------------------------------- Dropping files on COAs tab

async function dropped(files) {
  if (document.querySelector('.modal-backdrop')) return;
  const results = [];
  for (const f of files) {
    try {
      const r = await upload([f], { docType: /\bcoq\b|quality/i.test(f.name) ? 'COQ' : 'COA' });
      results.push(...r.results);
    } catch (err) {
      toast(`${f.name}: ${err.message}`, { kind: 'error', timeout: 9000 });
    }
  }
  if (!results.length) return;
  await refreshBoard().catch(() => {});
  for (const x of results) {
    if (x.status === 'duplicate') {
      toast(`${x.filename} is already in Scylla${x.linked_to ? ` (on ${x.linked_to})` : ''} — showing it`, { kind: 'warn', timeout: 7000 });
    }
    if (activeMode === 'units') {
      const saved = await unitCoaDialog({ documentId: x.document_id });
      if (!saved && x.status === 'added') {
        toast(`${x.filename} was kept under "Not yet filed" — file it later against a cargo / parcel or shore tank`, { timeout: 9000 });
      }
    } else {
      const saved = await coaDialog(x.document_id);
      if (!saved && x.status === 'added') {
        toast(`${x.filename} was kept under "Not yet filed" — add its specs later, or delete it there`, { timeout: 9000 });
      }
    }
  }
}

// ---------------------------------------------------------------- Shore tank COA review dialog

/** Opens the shore-tank review dialog for a document (with 1-click option to file to a Cargo / Parcel instead). */
export async function coaDialog(documentId) {
  let r;
  let history = [];
  try {
    r = await get(`/coas/read/${documentId}`);
    if (!r.existing && r.specs.some(s => s.sample_id)) {
      history = (await get('/coas')).coas;
    }
  } catch (err) {
    toast(err.message, { kind: 'error' });
    return false;
  }
  let switchToUnit = false;
  let chosenSwitchMid = r.document?.movement_id ?? null;
  const saved = await new Promise((resolve) => {
    let okSaved = false;
    const was = r.existing;
    const start = was || r;
    const byLabel = new Map(r.catalog.map((c) => [c.label.toLowerCase(), c]));
    const movePicker = makeMovementPicker(r.movements || data?.movements || [], r.document?.movement_id ?? null, {
      blankLabel: '— Not linked to a movement (shore tank certificate only) —',
      onChange: (mid) => { chosenSwitchMid = mid; },
    });

    const tank = h('select', {}, options(state.meta.tanks.map((t) => [t.id, `${t.id} · ${t.grade}`]), start.tank_id || '', { blank: true, blankLabel: 'choose tank…' }));
    const sampled = h('input', { type: 'date', value: start.sample_date || '' });
    const lab = h('input', { type: 'text', value: start.lab || '', maxlength: 60, list: 'coa-labs', placeholder: 'e.g. AMSPEC' });
    const notes = h('textarea', { rows: 2, maxlength: 2000, value: start.notes || '', placeholder: 'Optional — e.g. running sample after the Valero barge' });

    let rows = [];
    const tbody = h('tbody');
    const addRow = (s = {}) => {
      const row = readingRow(s, byLabel, isTempSpecLabel, parseTempSpec, x => {
        x.tr.remove(); rows = rows.filter(r => r !== x);
      }, openDoc);
      rows.push(row);
      tbody.append(row.tr);
      return row.name;
    };
    const fill = (specs) => {
      rows = [];
      tbody.replaceChildren();
      if (specs.length) specs.forEach(addRow);
      else USUAL_TANK.forEach((label) => addRow({ label, unit: byLabel.get(label.toLowerCase())?.unit }));
    };
    const fromFile = fileReadings(start.specs, documentId);
    fill(fromFile);
    const revisionNote = h('div', { class: 'small muted' });
    if (history.length) {
      const relinkRevision = () => {
        // Keep edits to this document. Discard carried rows when the selected tank or lab
        // changes; a previous sample's results must never leak across the selection.
        const displayed = rows.map(x => x.read());
        const current = displayed.filter(s => s.value !== ''
          && (!s.source_document_id || s.source_document_id === documentId));
        const scope = history.filter(c => c.tank_id === tank.value && c.sample_date === sampled.value
          && lab.value.trim() && c.lab?.trim().toLowerCase() === lab.value.trim().toLowerCase());
        // Partial reports can also share a revision or omit the version entirely. Include
        // their readings in the review, since a complete save will not merge them later.
        const supplements = scope.slice().reverse().flatMap(c => fileReadings(c.specs, c.document_id))
          .filter(s => s.sample_id && fromFile.some(n => n.sample_id === s.sample_id &&
            (!n.coa_revision || !s.coa_revision || n.coa_revision === s.coa_revision)));
        const prior = mergeReadings(earlierTankReadings(scope, tank.value, lab.value, fromFile), supplements);
        const merged = mergeReadings(prior, current);
        // An older override may have temporarily displaced this document's parsed result.
        const previousIds = new Set(displayed.filter(s => s.source_document_id && s.source_document_id !== documentId)
          .map(readingIdentity));
        const displaced = fromFile.filter(s => previousIds.has(readingIdentity(s)));
        const restored = mergeReadings(merged, displaced);
        fill(restored);
        const carried = restored.filter(s => s.source_document_id && s.source_document_id !== documentId).length;
        revisionNote.textContent = carried ? `${carried} reading(s) retained from earlier revisions of this lab sample. Open Reading details for each source.` : '';
      };
      relinkRevision();
      tank.addEventListener('change', relinkRevision);
      lab.addEventListener('change', relinkRevision);
      sampled.addEventListener('change', relinkRevision);
    }

    let lead;
    if (was) {
      lead = h('div', { class: 'note' }, `Filed ${fmtDate(was.created_at.slice(0, 10), true)}${was.updated_by ? ` · last saved by ${was.updated_by}` : ''}. Change anything below and save. `,
        r.specs.length ? h('button', {
          class: 'linkbtn', title: 'Update matching readings; keep other methods, samples and user overrides',
          onclick: () => {
            fill(mergeReadings(rows.map(x => x.read()).filter(s => s.value !== ''), fileReadings(r.specs, documentId)));
            toast(`${r.specs.length} specs read from the file — check them before saving`);
          },
        }, 'Read the specs from the file again') : null);
    } else if (r.problem) {
      lead = h('div', { class: 'note warn' }, `${r.problem} Type the figures in below.`);
    } else if (!r.text_found) {
      lead = h('div', { class: 'note warn' }, 'No text could be read from this file — it is probably a scan or a picture. Open it and type the figures in below.');
    } else if (!r.specs.length) {
      lead = h('div', { class: 'note warn' }, 'The file has text, but no spec table was recognised in it. Open it and type the figures in below.');
    } else {
      lead = h('div', { class: 'note' }, h('b', {}, `${r.specs.length} specs were read from the file. `),
        'Check them against the certificate before saving: the reader takes the last number on each line, so on some layouts it picks up a limit or a typical value instead of the result.');
    }
    const hint = (text) => h('div', { class: 'small muted' }, text);
    const dateHint = was ? null
      : r.sample_date ? hint(r.date_source.startsWith('the ') ? `from ${r.date_source}` : `from the certificate's ${r.date_source}`)
        : hint('not found in the file — enter it');
    const tankHint = was ? null : hint(r.tank_id ? 'named in the file' : 'not found in the file — choose it');

    let closeModal = null;
    const body = h('div', { class: 'coa-dialog' },
      h('div', { class: 'coa-file-line' },
        h('span', { class: 'fname', title: r.document.filename }, r.document.filename),
        h('button', { class: 'btn xs primary', title: 'Open the certificate to compare', onclick: () => openDoc(r.document.id) }, 'Open'),
        h('button', { class: 'btn xs', title: `Copy ${r.document.filename} to clipboard — press Ctrl+V in Outlook to attach`, onclick: () => copyDoc(r.document.id, r.document.filename) }, 'Copy'),
        !was ? h('button', {
          class: 'btn xs',
          style: { marginLeft: 'auto' },
          title: 'File this certificate against a delivery\'s Cargo / Parcel unit instead of a shore tank',
          onclick: () => { switchToUnit = true; closeModal?.(); },
        }, 'File to Cargo / Parcel instead →') : null),
      lead, revisionNote,
      h('div', { class: 'form-grid' },
        h('div', { class: 'f' }, h('label', {}, 'Tank'), tank, tankHint),
        h('div', { class: 'f' }, h('label', {}, 'Sample date'), sampled, dateHint),
        h('div', { class: 'f span2' }, h('label', {}, 'Lab / inspector'), lab),
        h('div', { class: 'f span4' }, h('label', {}, 'Linked delivery / movement (optional)'), movePicker.el),
        h('div', { class: 'f span4' }, h('label', {}, 'Notes'), notes)),
      h('table', { class: 'sub coa-specs' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Spec'), h('th', { class: 'num' }, 'Result'), h('th', {}, 'Unit'), h('th', {}))),
        tbody),
      h('div', { class: 'coa-add' },
        h('button', { class: 'btn xs', onclick: () => addRow().focus() }, '+ Add spec'),
        h('span', { class: 'small muted' }, 'Enter the reported result, including Pending, ND or <0.50. Omit blank rows.')),
      h('datalist', { id: 'coa-spec-names' }, r.catalog.map((c) => h('option', { value: c.label }))),
      h('datalist', { id: 'coa-labs' }, state.meta.inspectors.filter((x) => x !== 'N/A').map((x) => h('option', { value: x }))));

    const save = async () => {
      if (!sampled.value) {
        toast('Enter the date the sample was taken', { kind: 'warn' });
        sampled.focus();
        return true;
      }
      if (!tank.value && !(await confirmDialog('No tank is chosen, so this certificate will be listed but will not show under any tank. Save it anyway?', { okLabel: 'Save without a tank' }))) return true;
      await post('/coas', {
        document_id: r.document.id,
        tank_id: tank.value || null,
        movement_id: movePicker.getValue(),
        sample_date: sampled.value,
        lab: lab.value,
        notes: notes.value,
        specs_mode: 'replace',
        specs: rows.map((x) => x.read()).filter((s) => s.value !== ''),
      });
      okSaved = true;
      toast(tank.value ? `Certificate saved for ${tank.value}` : 'Certificate saved');
      try {
        await refreshBoard();
      } catch {
        toast('Saved, but the screen could not be refreshed just now — it catches up within a minute', { kind: 'warn', timeout: 9000 });
      }
      return false;
    };
    closeModal = openModal({
      title: was ? 'Certificate of analysis' : 'New shore tank certificate',
      body, wide: true,
      actions: [{ label: 'Cancel' }, { label: was ? 'Save changes' : 'Save certificate', primary: true, run: save }],
      onClose: () => resolve(okSaved),
    });
  });

  if (switchToUnit) {
    const res = await unitCoaDialog({ documentId, movementId: chosenSwitchMid });
    return Boolean(res);
  }
  return saved;
}

// ---------------------------------------------------------------- Cargo / Parcel COA dialog (manual OR file-backed)

function movementOptionLabel(m) {
  const cp = m.counterparty || (m.deals || []).map((d) => d.counterparty).filter(Boolean).join(' / ');
  const gr = m.grade || (m.deals || []).map((d) => d.grade).filter(Boolean).join('/');
  const sd = m.side || (m.deals || []).map((d) => d.side).filter((s) => s && s !== 'INTERNAL').join('/');
  const tr = m.transport && m.transport.toUpperCase() !== 'TBN' ? m.transport : '';
  return [
    m.move_code,
    fmtDate(m.move_date, true),
    m.movement_type,
    [sd, gr, cp].filter(Boolean).join(' '),
    tr ? `(${tr})` : '',
  ].filter(Boolean).join(' · ');
}

function makeMovementPicker(movementsList, initialMid, { blankLabel = '— Choose delivery / movement —', onChange = null } = {}) {
  let list = movementsList || [];
  let currentVal = initialMid ? String(initialMid) : '';

  const select = h('select', {
    onchange: () => {
      currentVal = select.value;
      syncOpenBtn();
      onChange?.(currentVal ? Number(currentVal) : null);
    },
  });
  const filterInp = h('input', {
    type: 'search',
    class: 'coa-move-filter',
    placeholder: 'Filter deliveries (code, cp, cargo / parcel)…',
    oninput: () => rebuildOptions(),
  });
  const openBtn = h('button', {
    class: 'btn xs',
    type: 'button',
    title: 'Open the selected movement on the Operations Board',
    onclick: () => { if (currentVal) openMovement(Number(currentVal)); },
  }, 'Open ↗');

  const syncOpenBtn = () => {
    openBtn.classList.toggle('hidden', !currentVal);
  };

  const rebuildOptions = () => {
    const q = filterInp.value.trim().toLowerCase();
    const tokens = q ? q.split(/\s+/) : [];
    const items = list.filter((m) => {
      if (String(m.id) === currentVal) return true;
      if (!tokens.length) return true;
      const hay = [
        m.move_code, m.move_date, fmtDate(m.move_date, true), m.movement_type,
        m.side, m.grade, m.counterparty, m.transport, m.location, m.description,
        ...((m.units || []).map((u) => u.name)),
      ].filter(Boolean).join(' ').toLowerCase();
      return tokens.every((tok) => hay.includes(tok));
    });
    select.replaceChildren(...options(items.map((m) => [String(m.id), movementOptionLabel(m)]), currentVal, {
      blank: true,
      blankLabel,
    }));
    select.value = currentVal;
    syncOpenBtn();
  };

  rebuildOptions();
  const el = h('div', { class: 'coa-move-picker' },
    select,
    list.length > 5 ? filterInp : null,
    openBtn);

  return {
    el,
    select,
    getValue: () => (select.value ? Number(select.value) : null),
    setList: (nextList) => { list = nextList || []; filterInp.classList.toggle('hidden', list.length <= 5); rebuildOptions(); },
    focus: () => select.focus(),
  };
}

/** Create or edit a delivery's Cargo / Parcel object and its COA specs (manual entry OR read from a file).
 *  Resolves to the updated movement detail object when saved, or null when cancelled. */
export async function unitCoaDialog({
  movement = null,
  movementId = null,
  unit = null,
  documentId = null,
  defaultType = null,
} = {}) {
  // Only lock the movement banner by default when opened from inside a specific Movement Drawer (`movement` object passed);
  // anywhere on the COAs tab (`movement` is null), the linked movement is immediately editable via the movement picker.
  let lockedBanner = Boolean(movement);
  let catalog = data?.catalog || null;
  let movementsList = data?.movements || null;
  let readInfo = null;
  const startDocId = documentId ?? unit?.document_id ?? null;
  let chosenMoveId = movement?.id ?? movementId ?? unit?.movement_id ?? null;

  try {
    if (startDocId) {
      const qs = chosenMoveId ? `?movement_id=${chosenMoveId}` : '';
      readInfo = await get(`/delivery-units/read/${startDocId}${qs}`);
      catalog = readInfo.catalog;
      if (!chosenMoveId && readInfo.movement_id) chosenMoveId = readInfo.movement_id;
    }
    if (!catalog || (!lockedBanner && !movementsList)) {
      const coasResp = await get('/coas');
      data = coasResp;
      catalog = coasResp.catalog;
      movementsList = coasResp.movements;
    }
    if (!movement && chosenMoveId) {
      movement = await get(`/movements/${chosenMoveId}`);
    }
  } catch (err) {
    toast(err.message, { kind: 'error' });
    return null;
  }

  return new Promise((resolve) => {
    let savedMovement = null;
    let activeDocId = startDocId;
    let activeFilename = readInfo?.document?.filename || unit?.filename || null;
    // Keep a model outcome available for comparison. A laboratory reading belongs on a separate row.
    const prediction = unit && predictedUnit(unit) ? unit : null;
    const initialUnit = unit && !prediction ? { ...unit } : null;
    let editingUnit = initialUnit ? { ...initialUnit } : null;

    // If a file was dropped on a movement that already has a matching unit name, pre-select that unit for update!
    if (!editingUnit && movement && readInfo) {
      const measured = (movement.delivery_units || []).filter(u => !predictedUnit(u));
      const linked = measured.filter(u => u.document_id === activeDocId);
      const named = measured.filter(u => u.name.trim().toLowerCase() === readInfo.unit_name?.trim().toLowerCase());
      const sampleIds = specs => (specs || []).map(s => s.sample_id).filter(Boolean);
      const ids = sampleIds(readInfo.specs);
      const matching = named.filter(u => (!readInfo.lab || !u.lab || readInfo.lab.toLowerCase() === u.lab.toLowerCase())
        && sampleIds(u.specs).some(id => ids.includes(id)));
      const matches = linked.length ? linked : matching.length ? matching
        : named.filter(u => (!ids.length || !sampleIds(u.specs).length) &&
          (!readInfo.lab || !u.lab || readInfo.lab.toLowerCase() === u.lab.toLowerCase()));
      if (matches.length === 1) editingUnit = { ...matches[0] };
    }

    const byLabel = new Map(catalog.map((c) => [c.label.toLowerCase(), c]));
    const moveDefaultCarrier = (mt) => {
      const up = (mt || '').toUpperCase();
      if (up === 'VESSEL') return 'VESSEL';
      if (up === 'RAIL') return 'RAIL';
      if (up === 'TRUCK') return 'TRUCK';
      if (up === 'TANK TRANSFER') return 'TRANSFER';
      return 'BARGE';
    };
    const initCarrier = editingUnit?.unit_type
      || readInfo?.unit_type
      || defaultType
      || moveDefaultCarrier(movement?.movement_type);
    const singleCand = !editingUnit && movement && (movement.transport_unit_candidates || []).length === 1
      ? movement.transport_unit_candidates[0]
      : '';
    const initName = editingUnit?.name || readInfo?.unit_name || (prediction ? `${prediction.name} · lab` : singleCand) || '';
    const initVol = editingUnit?.volume_bbl != null
      ? String(editingUnit.volume_bbl)
      : (readInfo?.volume_bbl != null ? String(readInfo.volume_bbl) : '');
    const initSample = editingUnit?.sample_date || readInfo?.sample_date || movement?.move_date || '';
    const firstInsp = inspectorList(movement?.inspector).find((x) => x !== 'N/A') || '';
    const initLab = editingUnit?.lab || readInfo?.lab || firstInsp || '';
    const initNotes = editingUnit?.notes || '';

    const relinkNoteEl = h('div', { class: 'coa-relink-note hidden' });
    const updateRelinkNote = () => {
      if (initialUnit && chosenMoveId && chosenMoveId !== initialUnit.movement_id) {
        const targetObj = (movementsList || []).find((m) => m.id === chosenMoveId) || (movement?.id === chosenMoveId ? movement : null);
        const targetCode = targetObj?.move_code || `#${chosenMoveId}`;
        relinkNoteEl.textContent = `Will move ${nameInp.value.trim() || initialUnit.name}${activeDocId ? ' (and its linked COA file)' : ''} from ${initialUnit.move_code || `#${initialUnit.movement_id}`} → ${targetCode} when saved.`;
        relinkNoteEl.classList.remove('hidden');
      } else {
        relinkNoteEl.classList.add('hidden');
        relinkNoteEl.textContent = '';
      }
    };

    const movePicker = makeMovementPicker(movementsList || (movement ? [movement] : []), chosenMoveId, {
      blankLabel: '— Choose delivery / movement —',
      onChange: (mid) => {
        chosenMoveId = mid;
        if (!initialUnit) editingUnit = null;
        updateRelinkNote();
        refreshExistingUnits(chosenMoveId);
      },
    });

    const carrierSel = h('select', {}, options([
      ['BARGE', 'Barge'],
      ['VESSEL', 'Vessel'],
      ['RAIL', 'Rail'],
      ['TRUCK', 'Truck'],
      ['TRANSFER', 'Tank Transfer'],
    ], initCarrier));
    const nameInp = h('input', {
      type: 'text', value: initName, maxlength: 80, list: 'unit-coa-names',
      placeholder: 'e.g. KIRBY 28150, MT NORD, UTLX 640211, or Blend → 100-16',
      oninput: () => updateRelinkNote(),
    });
    const volInp = h('input', {
      type: 'text', class: 'num', value: initVol, placeholder: 'optional, e.g. 45,000',
    });
    const sampleInp = h('input', { type: 'date', value: initSample });
    const labInp = h('input', {
      type: 'text', value: initLab, maxlength: 60, list: 'coa-labs', placeholder: 'e.g. AMSPEC',
    });
    const notesInp = h('textarea', {
      rows: 2, maxlength: 2000, value: initNotes,
      placeholder: 'Optional — e.g. composite pre-discharge sample, Marathon turnaround',
    });

    // Spec table
    let rows = [];
    const tbody = h('tbody');
    const addRow = (s = {}) => {
      const row = readingRow(s, byLabel, isTempSpecLabel, parseTempSpec, x => {
        x.tr.remove(); rows = rows.filter(r => r !== x);
      }, openDoc);
      rows.push(row);
      tbody.append(row.tr);
      return row.name;
    };

    const fillSpecs = (specs) => {
      rows = [];
      tbody.replaceChildren();
      if (specs && specs.length) {
        specs.forEach(addRow);
      } else {
        USUAL_UNIT.forEach((label) => addRow({ label, unit: byLabel.get(label.toLowerCase())?.unit || '' }));
      }
    };

    const stored = u => fileReadings(u?.specs, u?.document_id);
    const parsed = () => fileReadings(readInfo?.specs, activeDocId);
    const reread = () => fillSpecs(mergeReadings(rows.map(x => x.read()).filter(s => s.value !== ''), parsed()));
    const starting = stored(editingUnit);
    fillSpecs(documentId && documentId !== editingUnit?.document_id ? mergeReadings(starting, parsed())
      : editingUnit ? starting : parsed());

    // Multi-barge composite helper (e.g. "KIRBY 27771 / KIRBY 29701B", "MMLP 327 / MMLP 328")
    const multiUnitSlot = h('div', { class: 'f span4 hidden' });
    let splitMultiChk = null;
    const renderMultiSlot = () => {
      const names = readInfo?.unit_names || [];
      if (names.length > 1 && !editingUnit) {
        splitMultiChk = h('input', { type: 'checkbox', checked: true, style: { width: 'auto', marginRight: '6px' } });
        multiUnitSlot.classList.remove('hidden');
        multiUnitSlot.replaceChildren(
          h('label', { style: { display: 'flex', alignItems: 'center', gap: '4px', cursor: 'pointer', color: 'var(--fg)', textTransform: 'none', fontSize: '12px' } },
            splitMultiChk,
            h('span', {},
              h('b', {}, `${names.length}-unit composite COA detected: `),
              `create / update separate ${carrierSel.value.toLowerCase()} objects (${names.join(', ')}) sharing this certificate `,
              h('span', { class: 'muted' }, '(uncheck to keep as one combined unit)'))));
      } else {
        splitMultiChk = null;
        multiUnitSlot.classList.add('hidden');
        multiUnitSlot.replaceChildren();
      }
    };

    // File bar inside modal (allows attaching/reading a PDF at any time OR keeping manual entry with no file)
    const fileStatusEl = h('div', { class: 'coa-file-line' });
    const leadEl = h('div', {});
    const inlinePicker = h('input', {
      type: 'file', class: 'hidden', accept: '.pdf,.msg,.eml,.xlsx,.xls,.csv,.txt',
      onchange: async (e) => {
        const f = e.target.files?.[0];
        e.target.value = '';
        if (!f) return;
        const targetMid = chosenMoveId || movement?.id || null;
        try {
          const up = await upload([f], {
            movementId: targetMid,
            docType: /\bcoq\b|quality/i.test(f.name) ? 'COQ' : 'COA',
          });
          const res = up.results?.[0];
          if (!res) return;
          const qs = targetMid ? `?movement_id=${targetMid}` : '';
          readInfo = await get(`/delivery-units/read/${res.document_id}${qs}`);
          activeDocId = res.document_id;
          activeFilename = readInfo.document.filename;
          if (!editingUnit && readInfo.unit_type) carrierSel.value = readInfo.unit_type;
          if (!nameInp.value.trim() && readInfo.unit_name) nameInp.value = readInfo.unit_name;
          if (!volInp.value.trim() && readInfo.volume_bbl != null) volInp.value = String(readInfo.volume_bbl);
          if (readInfo.sample_date) sampleInp.value = readInfo.sample_date;
          if (!labInp.value.trim() && readInfo.lab) labInp.value = readInfo.lab;
          if (readInfo.specs?.length) reread();
          renderFileStatus();
          toast(readInfo.specs?.length ? `${readInfo.specs.length} specs read from ${activeFilename}` : `Attached ${activeFilename}`);
        } catch (err) {
          toast(err.message, { kind: 'error' });
        }
      },
    });

    const renderFileStatus = () => {
      renderMultiSlot();
      if (activeDocId) {
        fileStatusEl.replaceChildren(
          h('span', { class: 'chip' }, 'COA File'),
          h('span', { class: 'fname', title: activeFilename || '' }, activeFilename || `Document #${activeDocId}`),
          h('button', { class: 'btn xs primary', type: 'button', onclick: () => openDoc(activeDocId) }, 'Open'),
          h('button', { class: 'btn xs', type: 'button', title: 'Copy file to clipboard — press Ctrl+V in Outlook to attach', onclick: () => copyDoc(activeDocId, activeFilename) }, 'Copy'),
          readInfo?.specs?.length
            ? h('button', {
                class: 'btn xs', type: 'button',
                title: 'Update matching readings; keep other methods, samples and user overrides',
                onclick: () => { reread(); toast(`${readInfo.specs.length} specs re-read from file`); },
              }, 'Re-read specs')
            : null,
          h('button', {
            class: 'btn xs', type: 'button',
            onclick: () => inlinePicker.click(),
          }, 'Replace file…'),
          h('button', {
            class: 'linkbtn small', type: 'button',
            title: 'Keep the specs typed below without linking a file',
            onclick: () => { activeDocId = null; activeFilename = null; readInfo = null; renderFileStatus(); },
          }, 'Unlink file'));
      } else {
        // Offer picking a document already on the movement OR browsing for a new PDF/email
        const moveDocs = (movement?.documents || []).filter((d) => ['COA', 'COQ', 'Final inspection report', 'Inspector update'].includes(d.doc_type) || /\.pdf$/i.test(d.filename));
        const pickExisting = moveDocs.length
          ? h('select', {
              style: { maxWidth: '240px' },
              onchange: async (e) => {
                const did = Number(e.target.value);
                if (!did) return;
                try {
                  const qs = movement?.id ? `?movement_id=${movement.id}` : '';
                  readInfo = await get(`/delivery-units/read/${did}${qs}`);
                  activeDocId = did;
                  activeFilename = readInfo.document.filename;
                  if (!editingUnit && readInfo.unit_type) carrierSel.value = readInfo.unit_type;
                  if (!nameInp.value.trim() && readInfo.unit_name) nameInp.value = readInfo.unit_name;
                  if (readInfo.sample_date && !editingUnit?.sample_date) sampleInp.value = readInfo.sample_date;
                  if (!labInp.value.trim() && readInfo.lab) labInp.value = readInfo.lab;
                  if (readInfo.specs?.length) reread();
                  renderFileStatus();
                } catch (err) {
                  toast(err.message, { kind: 'error' });
                }
              },
            }, options(moveDocs.map((d) => [String(d.id), d.filename]), '', { blank: true, blankLabel: 'Read file on movement…' }))
          : null;

        fileStatusEl.replaceChildren(
          h('span', { class: 'small muted' }, 'Manual entry (no COA file required) — or attach a COA / report to auto-read specs:'),
          h('span', { class: 'spacer' }),
          pickExisting,
          h('button', { class: 'btn xs', type: 'button', onclick: () => inlinePicker.click() }, '+ Read PDF / Email…'));
      }

      if (readInfo) {
        if (readInfo.problem) {
          leadEl.replaceChildren(h('div', { class: 'note warn' }, `${readInfo.problem} Type the figures in below.`));
        } else if (!readInfo.text_found) {
          leadEl.replaceChildren(h('div', { class: 'note warn' }, 'Scanned image PDF (no selectable text) — open the file above and type the specs below.'));
        } else if (readInfo.specs?.length) {
          leadEl.replaceChildren(h('div', { class: 'note' },
            h('b', {}, `${readInfo.specs.length} specs read from file. `),
            'Verify values against the certificate before saving.'));
        } else {
          leadEl.replaceChildren();
        }
      } else {
        leadEl.replaceChildren();
      }
    };
    renderFileStatus();

    // Existing units helper when choosing a movement on the COAs tab (only when creating/filing, not moving an already-saved unit)
    const existingUnitSlot = h('div', { class: 'f span4 hidden' });
    const refreshExistingUnits = async (mid) => {
      if (!mid) {
        existingUnitSlot.classList.add('hidden');
        if (!initialUnit) movement = null;
        if (!activeDocId) renderFileStatus();
        return;
      }
      try {
        const mv = movement?.id === mid ? movement : await get(`/movements/${mid}`);
        movement = mv;
        if (!activeDocId) renderFileStatus();
        if (initialUnit) { existingUnitSlot.classList.add('hidden'); return; }
        if (!sampleInp.value) sampleInp.value = mv.move_date || '';
        const uList = (mv.delivery_units || []).filter((u) => !predictedUnit(u));
        if (uList.length) {
          const sel = h('select', {
            onchange: (e) => {
              const uid = Number(e.target.value);
              const found = uList.find((x) => x.id === uid) || null;
              const edits = rows.map(x => x.read()).filter(s => s.value !== '' && s.user_override
                && (!s.source_document_id || s.source_document_id === activeDocId));
              editingUnit = found ? { ...found } : null;
              renderMultiSlot();
              if (found) {
                carrierSel.value = found.unit_type;
                nameInp.value = found.name;
                volInp.value = found.volume_bbl != null ? String(found.volume_bbl) : '';
                if (found.sample_date) sampleInp.value = found.sample_date;
                if (found.lab) labInp.value = found.lab;
                notesInp.value = found.notes || '';
                const proposed = activeDocId && activeDocId !== found.document_id
                  ? mergeReadings(stored(found), parsed()) : stored(found);
                fillSpecs(mergeReadings(edits, proposed));
              } else {
                fillSpecs(mergeReadings(edits, parsed()));
              }
            },
          }, options(
            uList.map((u) => [String(u.id), `Update existing ${u.unit_type.toLowerCase()}: ${u.name}`]),
            editingUnit ? String(editingUnit.id) : '',
            { blank: true, blankLabel: '+ Add as a new cargo / parcel unit on this delivery' },
          ));
          existingUnitSlot.classList.remove('hidden');
          existingUnitSlot.replaceChildren(h('label', {}, 'Target unit on this delivery'), sel);
        } else {
          existingUnitSlot.classList.add('hidden');
          if (!nameInp.value.trim() && (mv.transport_unit_candidates || []).length === 1) {
            nameInp.value = mv.transport_unit_candidates[0];
          }
        }
      } catch {
        existingUnitSlot.classList.add('hidden');
      }
    };

    if (!initialUnit && chosenMoveId) {
      refreshExistingUnits(chosenMoveId);
    }

    const moveSlotEl = h('div', { class: 'f span4' });
    const renderMoveSlot = () => {
      if (lockedBanner && movement) {
        moveSlotEl.replaceChildren(
          h('label', {}, 'Linked delivery / movement'),
          h('div', { class: 'unit-move-banner' },
            h('span', {}, movementOptionLabel(movement)),
            h('button', {
              class: 'btn xs',
              type: 'button',
              onclick: async () => {
                if (!movementsList) {
                  try {
                    const coasResp = await get('/coas');
                    data = coasResp;
                    movementsList = coasResp.movements;
                    movePicker.setList(movementsList);
                  } catch (err) {
                    toast(err.message, { kind: 'error' });
                    return;
                  }
                }
                lockedBanner = false;
                renderMoveSlot();
                movePicker.focus();
              },
            }, 'Change movement…')));
      } else {
        moveSlotEl.replaceChildren(
          h('label', {}, 'Linked delivery / movement'),
          movePicker.el,
          relinkNoteEl);
      }
    };
    renderMoveSlot();

    const knownNames = new Set([
      ...(state.board?.unit_names || []),
      ...(movement?.transport_unit_candidates || []),
      ...((movement?.delivery_units || []).map((u) => u.name)),
    ]);

    const body = h('div', { class: 'coa-dialog unit-coa-dialog' },
      inlinePicker,
      fileStatusEl,
      leadEl,
      h('div', { class: 'form-grid' },
        moveSlotEl,
        existingUnitSlot,
        multiUnitSlot,
        h('div', { class: 'f' }, h('label', {}, 'Unit / carrier type'), carrierSel),
        h('div', { class: 'f span2' }, h('label', {}, 'Cargo / parcel name'), nameInp),
        h('div', { class: 'f' }, h('label', {}, 'Parcel volume (bbl)'), volInp),
        h('div', { class: 'f' }, h('label', {}, 'Sample date'), sampleInp),
        h('div', { class: 'f' }, h('label', {}, 'Lab / inspector'), labInp),
        h('div', { class: 'f span2' }, h('label', {}, 'Notes'), notesInp)),
      h('table', { class: 'sub coa-specs' },
        h('thead', {}, h('tr', {},
          h('th', {}, 'Property / Spec'),
          h('th', { class: 'num' }, 'Result'),
          h('th', {}, 'Unit'),
          h('th', {}))),
        tbody),
      h('div', { class: 'coa-add' },
        h('button', { class: 'btn xs', type: 'button', onclick: () => addRow().focus() }, '+ Add spec'),
        h('span', { class: 'small muted' }, 'Enter the reported result, including Pending, ND or <0.50. Blank rows are ignored.')),
      h('datalist', { id: 'coa-spec-names' }, catalog.map((c) => h('option', { value: c.label }))),
      h('datalist', { id: 'coa-labs' }, (state.meta?.inspectors || []).filter((x) => x !== 'N/A').map((x) => h('option', { value: x }))),
      h('datalist', { id: 'unit-coa-names' }, [...knownNames].filter(Boolean).map((n) => h('option', { value: n }))));

    const save = async () => {
      const mid = lockedBanner ? (movement?.id || null) : movePicker.getValue();
      if (!mid) {
        toast('Choose the delivery / movement this cargo / parcel belongs to', { kind: 'warn' });
        movePicker.focus();
        return true;
      }
      const nm = nameInp.value.trim();
      if (!nm) {
        toast('Enter the cargo / parcel name (e.g. KIRBY 28150, MT NORD, or Blend → 100-16)', { kind: 'warn' });
        nameInp.focus();
        return true;
      }
      const volRaw = volInp.value.trim();
      const volParsed = volRaw ? parseNumber(volRaw) : null;
      if (volRaw && Number.isNaN(volParsed)) {
        toast(`Parcel volume is not a number: ${volRaw}`, { kind: 'error' });
        volInp.focus();
        return true;
      }
      const payload = {
        movement_id: mid,
        unit_type: carrierSel.value,
        name: nm,
        volume_bbl: volParsed,
        sample_date: sampleInp.value || null,
        lab: labInp.value.trim() || null,
        document_id: activeDocId,
        notes: notesInp.value.trim() || null,
        specs_mode: 'replace',
        specs: rows.map((x) => x.read()).filter((s) => s.value !== ''),
      };
      if (editingUnit) {
        const movedFromOld = editingUnit.movement_id && editingUnit.movement_id !== mid;
        savedMovement = await put(`/delivery-units/${editingUnit.id}`, payload);
        toast(movedFromOld
          ? `Moved ${nm} to ${savedMovement.move_code}`
          : `Updated ${nm} on ${savedMovement.move_code}`);
      } else {
        delete payload.movement_id;
        if (splitMultiChk?.checked && readInfo?.unit_names?.length > 1) {
          payload.names = readInfo.unit_names;
          delete payload.specs_mode; // only the shared report was reviewed, not each hull's full list
        }
        savedMovement = await post(`/movements/${mid}/units`, payload);
        toast(payload.names
          ? `Saved ${payload.names.join(', ')} on ${savedMovement.move_code}`
          : `Added ${nm} on ${savedMovement.move_code}`);
      }
      try {
        await refreshBoard();
      } catch { /* catches up automatically */ }
      return false;
    };

    openModal({
      title: editingUnit ? `Edit ${editingUnit.unit_type.toLowerCase()} ${editingUnit.name}` :
        prediction ? 'Add measured COA · prediction stays unchanged' : 'Cargo / Parcel COA Specs',
      body,
      wide: true,
      actions: [
        { label: 'Cancel' },
        { label: editingUnit ? 'Save changes' : 'Save cargo / parcel', primary: true, run: save },
      ],
      onClose: () => resolve(savedMovement),
    });
  });
}
