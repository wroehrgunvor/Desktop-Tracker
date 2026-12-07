// Operations Board: tank cards, filters and the "attention" chips around the schedule.
// The schedule itself is drawn by sheet.js and edited in place through cells.js.
import { post, del } from './api.js';
import { state, on, refreshBoard, movementById } from './state.js';
import { h, setChildren, fmtNum, fmtDate, toast, debounce, options, stageName, addDays, parseISO, iso } from './util.js';
import { openDrawer, closeDrawer } from './drawer.js';
import { openMonthEndDrawer } from './monthend.js';
import { colorKey } from './colorkey.js';
import { initSheet, renderSheet, scrollToToday } from './sheet.js';
import { gridKey, select, edit, selection, pushUndo } from './cells.js';

export { scrollToToday };

const root = () => document.getElementById('view-board');
let els = null;

// What each guardrail is called on screen. Order = order of the "Attention" chips.
export const ISSUES = [
  { code: 'platts_spec', label: 'Platts spec' },
  { code: 'platts_verify', label: 'Platts verification' },
  { code: 'bostco_tsa', label: 'TSA / H2S' },
  { code: 'bostco_lockout', label: 'Terminal blocker' },
  { code: 'tank_limit', label: 'Tank limit' },
  { code: 'unbalanced', label: 'Not balanced' },
  { code: 'unallocated', label: 'No tank assigned' },
  { code: 'paperwork', label: 'Paperwork open' },
];

const PERIODS = [
  ['recent', 'Last 3 weeks + upcoming'],
  ['upcoming', 'Today onward'],
  ['month', 'This month'],
  ['all', 'All dates'],
  ['custom', 'Custom dates…'],
];

export function initBoard() {
  const r = root();
  els = {
    strip: h('div', { class: 'tank-strip' }),
    filters: h('div', { class: 'filters' }),
    issues: h('div', { class: 'issue-bar' }),
    sheet: h('div', { class: 'sheet-panel' }),
  };
  r.append(els.strip, h('div', { class: 'board-bar panel' }, els.filters, els.issues), els.sheet);
  initSheet(els.sheet, { open: openDrawer, close: closeDrawer, add: addMovement, openMonthEnd: openMonthEndDrawer });
  buildFilters();
  on('board', () => renderAll());
  // A location added in Settings belongs in the location filter (left alone while someone is typing in the search box).
  on('meta', () => { if (!els.filters.contains(document.activeElement)) buildFilters(); });
}

export function focusSearch() {
  els?.filters.querySelector('input[type=search]')?.focus();
}

function renderAll() {
  renderStrip();
  renderIssues();
  renderTable();
}

/** Re-render everything that depends on the filter state (used by every control except search-as-you-type). */
function applyFilters() {
  buildFilters();
  renderAll();
}

export const boardContext = () => ({ ...state.filters, stages: [...state.filters.stages] });
export function restoreBoard(ctx) {
  Object.assign(state.filters, ctx, { stages: new Set(ctx.stages) });
  applyFilters();
}

// ---------------------------------------------------------------- tank strip

function renderStrip() {
  const tanks = state.board?.tanks || [];
  const today = state.board?.today;
  setChildren(els.strip, ...tanks.map((t) => {
    const pct = Math.max(0, Math.min(100, t.pct_net));
    const circPct = (t.min_circ / t.gross_safe_fill) * 100;
    const over = t.current_bbl > t.gross_safe_fill;
    const under = t.current_bbl < t.min_circ;
    const b = t.worst_breach;
    let statusTag;
    if (b) {
      const when = b.since === today ? 'now' : fmtDate(b.since);
      statusTag = h('span', {
        class: `outlook-tag ${b.kind}`,
        title: b.kind === 'danger'
          ? `Over gross safe fill by ${fmtNum(b.excess)} bbl (${when === 'now' ? 'today' : 'from ' + when})`
          : `Under min circulation by ${fmtNum(b.excess)} bbl (${when === 'now' ? 'today' : 'from ' + when})`,
      }, b.kind === 'danger' ? `▲ +${fmtNum(b.excess)} · ${when}` : `▼ −${fmtNum(b.excess)} · ${when}`);
    } else {
      const days = t.lookahead_days ?? 14;
      statusTag = h('span', { class: 'outlook-tag ok', title: `Within limits for the next ${days} days` }, `✓ ${days}d ok`);
    }
    const active = state.filters.tank === t.id;
    return h('div', {
      class: `tank-card ${active ? 'active' : ''} ${b ? b.kind : ''}`,
      title: `Gross safe fill ${fmtNum(t.gross_safe_fill)} · Net ${fmtNum(t.net_safe_fill)} · Min circulation ${fmtNum(t.min_circ)}\n` +
        `Rates: in ${fmtNum(t.rate_in)}/hr · out ${fmtNum(t.rate_out)}/hr · strip ${fmtNum(t.rate_strip)}/hr\n\n` +
        (active ? 'Click to show all tanks again' : 'Click to show only movements touching this tank'),
      onclick: () => { state.filters.tank = active ? '' : t.id; applyFilters(); },
    },
      h('div', { class: 'head' },
        h('span', { class: 'name' }, t.id),
        h('span', { class: `grade-tag grade-${t.grade}` }, t.grade),
        h('span', { class: 'bbl' }, fmtNum(t.current_bbl)),
        h('span', { class: 'pct' }, `${fmtNum(t.pct_net)}%`)),
      h('div', { class: 'meter' },
        h('div', { class: `fill ${over ? 'danger' : under ? 'warn' : ''}`, style: { width: `${pct}%` } }),
        h('div', { class: 'circ', style: { left: `${circPct}%` } })),
      h('div', { class: 'foot' },
        over
          ? h('span', { class: 'over' }, `Over +${fmtNum(-t.ullage_bbl)}`)
          : h('span', { class: 'room' }, 'Room ', h('b', {}, fmtNum(t.ullage_bbl)), h('span', { class: 'cap' }, ` / ${fmtNum(t.gross_safe_fill)}`)),
        statusTag));
  }));
}

// ---------------------------------------------------------------- filters

function applyPeriod(period) {
  const f = state.filters;
  const today = state.meta.today;
  f.period = period;
  if (period === 'recent') { f.from = addDays(today, -21); f.to = ''; }
  else if (period === 'upcoming') { f.from = today; f.to = ''; }
  else if (period === 'month') {
    const d = parseISO(today);
    f.from = iso(new Date(d.getFullYear(), d.getMonth(), 1));
    f.to = iso(new Date(d.getFullYear(), d.getMonth() + 1, 0));
  } else if (period === 'all') { f.from = ''; f.to = ''; }
}

function filtersChanged() {
  const f = state.filters;
  return !!(f.q || f.stages.size || f.location || f.tank || f.issue || f.period !== 'recent');
}

function clearFilters(period) {
  const f = state.filters;
  f.q = ''; f.stages.clear(); f.location = ''; f.tank = ''; f.issue = '';
  applyPeriod(period);
  applyFilters();
}

const resetFilters = () => clearFilters('recent');

function buildFilters() {
  const f = state.filters;
  const m = state.meta;
  const search = h('input', {
    type: 'search', placeholder: 'Search counterparty, vessel, trade #, T4, linkage…', value: f.q,
    title: 'Searches every date. Shortcut: /',
    oninput: debounce((e) => { f.q = e.target.value; renderTable(); syncReset(); }, 120),
    onkeydown: (e) => {
      if (e.key !== 'Enter') return;
      e.preventDefault(); e.stopPropagation(); // Enter here means "go to the first match", not "edit it"
      e.target.blur();
      const first = filtered()[0];
      if (first) select(first.id, 'description');
    },
  });

  const period = h('select', {
    title: 'Which dates to show',
    onchange: (e) => { applyPeriod(e.target.value); applyFilters(); },
  }, options(PERIODS, f.period));
  const custom = f.period === 'custom'
    ? h('div', { class: 'group' },
        h('input', { type: 'date', value: f.from || '', onchange: (e) => { f.from = e.target.value; renderTable(); } }),
        h('span', { class: 'muted' }, 'to'),
        h('input', { type: 'date', value: f.to || '', onchange: (e) => { f.to = e.target.value; renderTable(); } }))
    : null;

  const stagePill = (label, active, onclick) => h('button', { class: `toggle-pill ${active ? 'on' : ''}`, onclick }, label);
  const stages = h('div', { class: 'group seg' },
    stagePill('All', !f.stages.size, () => { f.stages.clear(); applyFilters(); }),
    m.stages.map((s) => stagePill(stageName(s), f.stages.has(s), () => {
      f.stages.has(s) ? f.stages.delete(s) : f.stages.add(s);
      applyFilters();
    })));

  const loc = h('select', {
    title: 'Location',
    onchange: (e) => { f.location = e.target.value; applyFilters(); },
  }, options(m.locations, f.location, { blank: true, blankLabel: 'All locations' }));

  const tankChip = f.tank
    ? h('button', { class: 'active-chip', title: 'Show all tanks again', onclick: () => { f.tank = ''; applyFilters(); } }, `Tank ${f.tank}`, h('span', { class: 'x' }, '✕'))
    : null;

  els.count = h('span', { class: 'result-count' });
  els.reset = h('button', { class: 'btn xs', onclick: resetFilters, title: 'Back to the default view' }, 'Reset');
  setChildren(els.filters, search, period, custom, stages, loc, tankChip, els.count, els.reset);
  syncReset();
}

function syncReset() {
  els.reset?.classList.toggle('hidden', !filtersChanged());
}

// ---------------------------------------------------------------- attention bar

function issueMatches(m, issue) {
  if (!issue) return true;
  if (issue === 'action') return m.warnings.some((w) => w.severity !== 'info');
  return m.warnings.some((w) => w.code === issue);
}

function renderIssues() {
  const f = state.filters;
  const moves = state.board?.movements || [];
  const chips = [];
  for (const def of ISSUES) {
    const hits = moves.filter((m) => m.warnings.some((w) => w.code === def.code));
    if (!hits.length) continue;
    const sev = hits.some((m) => m.warnings.some((w) => w.code === def.code && w.severity === 'danger')) ? 'danger'
      : hits.some((m) => m.warnings.some((w) => w.code === def.code && w.severity === 'warning')) ? 'warning' : 'info';
    const active = f.issue === def.code || (f.issue === 'action' && sev !== 'info');
    chips.push(h('button', {
      class: `issue-chip ${sev} ${active ? 'on' : ''}`,
      title: active ? 'Click to show everything again' : `Show only the ${hits.length} movement${hits.length > 1 ? 's' : ''} with this issue`,
      onclick: () => { f.issue = f.issue === def.code ? '' : def.code; applyFilters(); },
    }, h('b', {}, hits.length), ` ${def.label}`));
  }
  setChildren(els.issues,
    h('span', { class: 'bar-label' }, 'Attention'),
    chips.length ? chips : h('span', { class: 'all-clear' }, '✓ All clear'),
    colorKey());
}

// ---------------------------------------------------------------- filtering

function haystack(m) {
  const parts = [m.move_code, m.description, m.transport, m.t4_number, m.linkage, m.inspector, m.notes, m.location, m.movement_type];
  for (const d of m.deals) parts.push(d.trade_number, d.counterparty, d.term_stem, d.grade);
  return parts.filter(Boolean).join(' ').toLowerCase();
}

function filtered() {
  const f = state.filters;
  const terms = f.q.toLowerCase().split(/\s+/).filter(Boolean);
  return (state.board?.movements || []).filter((m) => {
    if (f.stages.size && !f.stages.has(m.stage)) return false;
    if (f.location && m.location !== f.location) return false;
    if (f.tank && !m.tank_legs.some((l) => l.tank_id === f.tank)) return false;
    if (!issueMatches(m, f.issue)) return false;
    // Search and the "Attention" chips look across all dates.
    if (!terms.length && !f.issue) {
      if (f.from && m.move_date < f.from) return false;
      if (f.to && m.move_date > f.to) return false;
    }
    if (terms.length) {
      const hay = haystack(m);
      if (!terms.every((t) => hay.includes(t))) return false;
    }
    return true;
  });
}

// ---------------------------------------------------------------- the schedule

function renderTable() {
  if (!state.board) return;
  const f = state.filters;
  const rows = filtered();
  els.count.textContent = `${rows.length} / ${state.board.movements.length}${f.q || f.issue ? ' · all dates' : ''}`;
  syncReset();
  const today = state.board.today;
  const plain = !f.q && !f.issue && !f.stages.size && !f.location && !f.tank;
  const searchTerms = f.q.toLowerCase().split(/\s+/).filter(Boolean);
  const showMonthEnds = !searchTerms.length && !f.issue && !f.stages.size && (!f.location || f.location === 'BOSTCO');
  renderSheet({
    rows,
    activeTank: f.tank,
    showMonthEnds,
    from: f.from,
    to: f.to,
    searchTerms,
    // Today always has a heading in the plain view, so there is somewhere to add a row.
    withToday: plain && (!f.from || f.from <= today) && (!f.to || f.to >= today),
    empty: h('div', { class: 'empty' },
      h('div', {}, 'No movements match these filters.'),
      filtersChanged() ? h('button', { class: 'btn', style: { marginTop: '10px' }, onclick: resetFilters }, 'Reset filters') : null),
  });
}

/** Add a row to the schedule and start typing its description — no dialog. */
export async function addMovement(date) {
  if (!state.board) return;
  const s = selection();
  const day = date || (s && movementById(s.id)?.move_date) || state.board.today;
  try {
    const made = await post('/movements', { move_date: day, movement_type: 'BARGE' });
    pushUndo(`new row ${made.move_code}`, () => del(`/movements/${made.id}`));
    await refreshBoard();
    if (!filtered().some((m) => m.id === made.id)) clearFilters('all'); // the new row must be on screen
    select(made.id, 'description');
    edit();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

export function boardKey(e) {
  if (gridKey(e)) return true;
  if (e.ctrlKey || e.metaKey || e.altKey) return false;
  // While the cursor is on a cell, letters and digits belong to the sheet, not to the app shortcuts.
  if (e.key.length === 1 && els.sheet.querySelector('.cell-sel')) return true;
  if (e.key === 'a') { state.filters.issue = state.filters.issue ? '' : 'action'; applyFilters(); return true; }
  return false;
}

export function showOnBoard(id) {
  if (movementById(id) && !filtered().some((m) => m.id === id)) clearFilters('all');
  select(id);
}

export function filterToDate(day) {
  const f = state.filters;
  f.period = 'custom';
  f.from = day;
  f.to = day;
  f.q = '';
  f.issue = '';
  applyFilters();
}
