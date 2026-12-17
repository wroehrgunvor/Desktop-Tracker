export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  let value;
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'value') value = v;
    else if (k === 'checked' || k === 'disabled' || k === 'selected') el[k] = !!v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : String(c));
  }
  if (value !== undefined) el.value = value;
  return el;
}

/** replaceChildren that accepts nested arrays and skips null / false, like h(). */
export function setChildren(el, ...children) {
  el.replaceChildren(...children.flat(Infinity).filter((c) => c != null && c !== false));
  return el;
}

export function svg(tag, attrs = {}, ...children) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) el.setAttribute(k, v);
  for (const c of children.flat(Infinity)) if (c != null) el.append(c instanceof Node ? c : String(c));
  return el;
}

const nf0 = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 });
const nf2 = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const nfUpTo = new Map(); // other precisions: up to that many decimals, none padded on

/** dp 0: whole number; dp 2: always two decimals; any other dp: up to that many (an SG, an API, bbl per metric ton). */
export function fmtNum(v, dp = 0) {
  if (v == null || v === '' || Number.isNaN(Number(v))) return '';
  if (dp === 0 || dp === 2) return (dp === 2 ? nf2 : nf0).format(Number(v));
  if (!nfUpTo.has(dp)) nfUpTo.set(dp, new Intl.NumberFormat('en-US', { maximumFractionDigits: dp }));
  return nfUpTo.get(dp).format(Number(v));
}

export function fmtSigned(v, dp = 0) {
  if (v == null || v === '') return '';
  const n = Number(v);
  return (n > 0 ? '+' : n < 0 ? '−' : '') + fmtNum(Math.abs(n), dp);
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const DOW = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

export function parseISO(s) {
  if (!s) return null;
  const [y, m, d] = s.slice(0, 10).split('-').map(Number);
  return new Date(y, m - 1, d);
}

export function iso(d) {
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

export function addDays(s, n) {
  const d = parseISO(s);
  d.setDate(d.getDate() + n);
  return iso(d);
}

export function fmtDate(s, withYear = false) {
  const d = parseISO(s);
  if (!d) return '';
  return `${String(d.getDate()).padStart(2, '0')}-${MONTHS[d.getMonth()]}${withYear ? '-' + String(d.getFullYear()).slice(2) : ''}`;
}

export function dow(s) {
  const d = parseISO(s);
  return d ? DOW[d.getDay()] : '';
}

/** "Mon 16 Nov" — the day heading used to group the schedule. */
export function fmtDay(s) {
  const d = parseISO(s);
  return d ? `${DOW[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}` : '';
}

/** "Today" / "Tomorrow" / "Yesterday", or null. */
export function relDay(s, today) {
  if (s === today) return 'Today';
  if (s === addDays(today, 1)) return 'Tomorrow';
  if (s === addDays(today, -1)) return 'Yesterday';
  return null;
}

const UNIT_LABELS = { BBL: 'bbl', KB: 'kb', MT: 'mt', CARS: 'cars' };

/** "20 kb", "7,000 mt", "5 cars" — contract quantity the way it is said on the desk. */
export function fmtQty(qty, unit) {
  if (qty == null || qty === '') return '';
  const q = Number(qty);
  const n = Number.isInteger(q) ? nf0.format(q) : String(Number(q.toFixed(2)));
  return `${n} ${UNIT_LABELS[unit] || (unit || '').toLowerCase()}`.trim();
}

const T4_RE = /KM[EI]-[A-Z]+-[A-Z ]+-\d{3}-[A-Z]{3}/g;
const T4_RUN_RE = /^(?:KM[EI]-[A-Z]+-[A-Z ]+-\d{3}-[A-Z]{3}\s+)+KM[EI]-[A-Z]+-[A-Z ]+-\d{3}-[A-Z]{3}$/;

/** The T4 nomination numbers in a movement's T4 text ("KME-…-111-PTO / KME-…-112-PTO"), in order, each once.
 *  They may be typed one per line or with / , ; between them; full T4 numbers with only spaces between them
 *  are split as well. app/constants.py has the same rule. */
export function t4List(text) {
  const out = [];
  for (const part of String(text || '').toUpperCase().split(/[/,;\n]+/)) {
    const p = part.trim();
    const items = T4_RUN_RE.test(p) ? (p.match(T4_RE) || []).map((x) => x.replace(/\s+/g, ' ').trim()) : [p];
    for (const one of items) {
      if (one && !out.includes(one)) out.push(one);
    }
  }
  return out;
}

/** "KME-GUN-FUELOIL-111-PTO" -> "…111-PTO": the part of a T4 number that differs between nominations. */
export function shortT4(s, lead = '…') {
  return t4List(s).map((x) => {
    const parts = x.split('-');
    return parts.length > 3 ? `${lead}${parts.slice(-2).join('-')}` : x;
  }).join(' / ');
}

/** The part of a trade number the desk goes by, with ZS/ZP and the year-month dropped:
 *  "ZS261133177410" -> "33177410", "ZS260619454.006" -> "19454.006". Any other shape is left as it is. */
export function shortTrade(s) {
  const t = String(s || '').trim().toUpperCase();
  return /^Z[PS]\d{4}(\d[\d.]*)$/.exec(t)?.[1] || t;
}

/** The linkage numbers in a movement's linkage text ("048845FUO / 048846FUO"), in order, each once. They may be
 *  typed one per line or with / , ; between them; numbers with only spaces between them are split as well.
 *  app/constants.py has the same rule. */
export function linkageList(text) {
  const out = [];
  for (const part of String(text || '').toUpperCase().split(/[/,;\n]+/)) {
    const p = part.trim();
    for (const one of /^(\d{6}FUO\s+)+\d{6}FUO$/.test(p) ? p.split(/\s+/) : [p]) {
      if (one && !out.includes(one)) out.push(one);
    }
  }
  return out;
}

const NA_TOKEN = '\u0000NA\u0000';

function splitMultiList(text) {
  if (Array.isArray(text)) {
    const out = [];
    for (const item of text) {
      const v = String(item || '').trim().toUpperCase().replace(/\s+/g, ' ');
      if (v && !out.includes(v)) out.push(v);
    }
    return out;
  }
  const s = String(text || '').trim().toUpperCase().replace(/\bN\/A\b/g, NA_TOKEN);
  if (!s) return [];
  const out = [];
  for (const part of s.split(/[/,;\n]+/)) {
    const v = part.replaceAll(NA_TOKEN, 'N/A').trim().replace(/\s+/g, ' ');
    if (v && !out.includes(v)) out.push(v);
  }
  return out;
}

/** Locations on a movement ("BOSTCO / HOFTI"), in order, each once. app/constants.py has the same rule. */
export function locationList(text) {
  return splitMultiList(text);
}

/** Inspection companies on a movement ("AMSPEC / NMK"), in order, each once ("N/A" stays intact).
 *  app/constants.py has the same rule. */
export function inspectorList(text) {
  return splitMultiList(text);
}

/** True when `location` is among the movement's locations. */
export function hasLocation(mOrText, location) {
  const raw = typeof mOrText === 'string' ? mOrText : mOrText?.location;
  return locationList(raw).includes(String(location || '').trim().toUpperCase());
}

export function sentenceCase(s) {
  return s ? s[0].toUpperCase() + s.slice(1).toLowerCase() : '';
}

/** Round axis ticks (…, 50,000, 100,000, …) covering min..max. */
export function niceTicks(min, max, target = 5) {
  const span = max - min || 1;
  const raw = span / target;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
  const ticks = [];
  for (let v = Math.ceil(min / step) * step; v <= max + step * 1e-6; v += step) ticks.push(v);
  return ticks;
}

export function fmtDateTime(s) {
  if (!s) return '';
  const d = new Date(s);
  return `${fmtDate(iso(d))} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

export function fmtWindow(a, b) {
  if (!a) return '';
  if (!b || a === b) return fmtDate(a);
  const da = parseISO(a), db = parseISO(b);
  if (da.getMonth() === db.getMonth()) return `${da.getDate()}–${db.getDate()} ${MONTHS[da.getMonth()]}`;
  return `${fmtDate(a)}–${fmtDate(b)}`;
}

export function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

export function daysBetween(a, b) {
  const da = parseISO(a), db = parseISO(b);
  if (!da || !db) return 0;
  return Math.round((db - da) / 86400000);
}

export function toast(message, { kind = '', action, timeout } = {}) {
  const root = document.getElementById('toasts');
  const ms = timeout !== undefined ? timeout : (kind === 'error' ? 7000 : kind === 'warn' || action ? 5000 : 2800);
  for (const prev of [...root.querySelectorAll('.toast')]) {
    if (prev.dataset.msg === String(message)) prev.remove();
  }
  while (root.children.length >= 3) root.firstElementChild.remove();
  const el = h('div', { class: `toast ${kind}`, dataset: { msg: String(message) } }, h('span', {}, message));
  if (action) el.append(h('button', { onclick: () => { action.run(); el.remove(); } }, action.label));
  el.append(h('button', { class: 'toast-x', onclick: () => el.remove(), title: 'Dismiss' }, '×'));
  root.append(el);
  if (ms) setTimeout(() => el.remove(), ms);
}

export function isTyping(e) {
  const t = e.target;
  return t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
}

// What each stage is called on screen. The stored names are unchanged, so existing data needs no conversion.
const STAGE_NAMES = { Booked: 'New Deal', Planned: 'Confirmed', Gauged: 'In Progress' };
export const stageName = (s) => STAGE_NAMES[s] || s;

export function options(values, current, { blank = false, blankLabel = '—' } = {}) {
  const out = [];
  if (blank) out.push(h('option', { value: '' }, blankLabel));
  for (const v of values) {
    const [val, label] = Array.isArray(v) ? v : [v, v];
    out.push(h('option', { value: val, selected: String(val) === String(current ?? '') }, label));
  }
  return out;
}

export function parseNumber(s) {
  if (s == null) return null;
  const t = String(s).replace(/[,\s]/g, '').replace('−', '-');
  if (t === '') return null;
  // shorthand: 45k -> 45000
  const m = t.match(/^(-?\d*\.?\d+)([kK])$/);
  if (m) return Number(m[1]) * 1000;
  const n = Number(t);
  return Number.isFinite(n) ? n : NaN;
}
