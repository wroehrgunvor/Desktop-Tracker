// Operations Board: tank readings and movement filters around the schedule.
// The schedule itself is drawn by sheet.js and edited in place through cells.js.
import { post, del } from './api.js';
import { state, on, refreshBoard, movementById } from './state.js';
import { h, svg, setChildren, fmtNum, fmtDate, fmtDay, toast, debounce, options, stageName, addDays, parseISO, iso, hasLocation } from './util.js';
import { openDrawer, closeDrawer } from './drawer.js';
import { openMonthEndDrawer } from './monthend.js';
import { colorKey } from './colorkey.js';
import { initSheet, renderSheet, scrollToToday } from './sheet.js';
import { gridKey, select, edit, selection, pushUndo } from './cells.js';

export { scrollToToday };

const root = () => document.getElementById('view-board');
let els = null;

// Display order of the issue filters.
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
    strip: h('div', { class: 'tank-strip', role: 'group', 'aria-label': 'Tank balances at today’s close. Filter movements by tank.' }),
    filters: h('div', { class: 'filters' }),
    issues: h('div', { class: 'issue-bar' }),
    sheet: h('div', { class: 'sheet-panel' }),
  };
  r.append(els.strip, h('div', { class: 'board-bar' }, els.filters, els.issues), els.sheet);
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

// Side elevation: 50 drawing units from empty to gross safe fill. Clamp only the
// drawing; the adjacent percentage must still show a negative or overfull balance.
function tankGauge(t) {
  const y = pct => 64 - Math.min(100, Math.max(0, pct)) / 2;
  const level = y(t.pct_net);
  const min = t.gross_safe_fill > 0 ? y(100 * t.min_circ / t.gross_safe_fill) : null;
  const path = (d, attrs) => svg('path', { d, ...attrs });
  const rim = cy => svg('ellipse', { cx: 25, cy, rx: 21, ry: 5 });
  const shell = 'M4 14v50a21 5 0 0 0 42 0V14';
  return svg('svg', { class: 'tank-gauge', viewBox: '0 0 56 73', 'aria-hidden': 'true', fill: 'none' },
    path(shell, { fill: '#edf1f3' }),
    level < 64 ? svg('g', { fill: 'currentColor' },
      path(`M4 ${level}V64a21 5 0 0 0 42 0V${level}Z`),
      rim(level),
      svg('ellipse', { cx: 25, cy: level, rx: 21, ry: 5, fill: 'white', opacity: 0.36 })) : null,
    path('M9 16v51l5 1V16Z', { fill: 'white', opacity: 0.35 }),
    path('M37 15v53l9-3V15Z', { fill: '#14324a', opacity: 0.1 }),
    svg('g', { stroke: '#526879', 'stroke-linejoin': 'round' },
      path(shell), svg('g', { fill: '#fafcfd' }, rim(14)),
      path('M11 10V5h16v4M19 5v4M33 13V8h6v6z', { fill: '#fff' }),
      path('M49 14h6m-6 5h3m-3 5h3m-3 5h3m-3 5h3m-3 5h6m-6 5h3m-3 5h3m-3 5h3m-3 5h3m-3 5h6')),
    min !== null ? svg('g', { class: 'min-mark', transform: `translate(0 ${min})` },
      path('M4 0H46', { stroke: '#172f43', 'stroke-dasharray': '2 2' }),
      path('M0 -3 5 0 0 3Z', { fill: '#172f43' })) : null);
}

function tankButton(t, today, active, onclick) {
  const over = t.current_bbl > t.gross_safe_fill;
  const under = t.current_bbl < t.min_circ;
  const b = t.worst_breach;
  const days = t.lookahead_days ?? 14;
  const outlook = b
    ? `${b.kind === 'danger' ? 'Over safe fill' : 'Below min circulation'} from ${fmtDay(b.since)}; worst by ${fmtNum(b.excess)} bbl on ${fmtDay(b.date)}`
    : `Within limits for the next ${days} days`;
  return h('button', {
    class: `tank-card ${active ? 'active' : ''} ${over ? 'over' : under ? 'under' : ''}`,
    'aria-pressed': String(active), onclick,
    title: `${t.id} · ${fmtDay(today)} closing balance · ${fmtNum(t.current_bbl)} bbl\n` +
      `Gross safe fill ${fmtNum(t.gross_safe_fill)} · Net ${fmtNum(t.net_safe_fill)} · Min circulation (dashed) ${fmtNum(t.min_circ)}\n` +
      `Rates: in ${fmtNum(t.rate_in)}/hr · out ${fmtNum(t.rate_out)}/hr · strip ${fmtNum(t.rate_strip)}/hr\n${outlook}\n\n` +
      (active ? 'Show all tanks' : 'Filter movements by this tank'),
  },
    tankGauge(t),
    h('span', { class: 'tank-reading' },
      h('span', { class: 'head' },
        h('strong', { class: 'name' }, t.id),
        h('span', { class: `grade-tag grade-${t.grade}` }, t.grade),
        h('span', { class: 'pct' }, `${fmtNum(t.pct_net)}%`)),
      h('span', { class: 'bbl' }, fmtNum(t.current_bbl), h('small', {}, ' bbl')),
      h('span', { class: 'room' }, over ? 'Over ' : 'Room ', h('b', {}, fmtNum(Math.abs(t.ullage_bbl))),
        h('span', { class: 'cap' }, ` / ${fmtNum(t.gross_safe_fill)}`)),
      h('span', { class: `outlook-tag ${b?.kind || 'ok'}`, title: outlook },
        b ? `${b.kind === 'danger' ? '▲ +' : '▼ −'}${fmtNum(b.excess)} · ${b.since === today ? 'today' : fmtDate(b.since)}`
          : `Within limits · ${days}d`)));
}

function renderStrip() {
  const tanks = state.board?.tanks || [];
  const focused = [...els.strip.children].indexOf(document.activeElement);
  setChildren(els.strip, tanks.map(t => {
    const active = state.filters.tank === t.id;
    return tankButton(t, state.board.today, active, () => {
      state.filters.tank = active ? '' : t.id;
      applyFilters();
    });
  }));
  els.strip.children[focused]?.focus({ preventScroll: true });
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
    type: 'search', placeholder: 'Search movements…', value: f.q, 'aria-label': 'Search movements across all dates',
    title: 'Search counterparty, vessel, trade #, T4, linkage and notes across all dates (/)',
    oninput: debounce((e) => { f.q = e.target.value; renderTable(); syncReset(); }, 120),
    onkeydown: (e) => {
      if (e.key !== 'Enter') return;
      e.preventDefault(); e.stopPropagation(); // Enter here means "go to the first match", not "edit it"
      e.target.blur();
      const first = filtered()[0];
      if (first) select(first.id, 'description');
    },
  });

  const searchBox = h('label', { class: 'board-search' },
    svg('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' },
      svg('circle', { cx: 10, cy: 10, r: 7 }), svg('path', { d: 'm15 15 6 6' })),
    search, h('kbd', {}, '/'));
  els.todayLabel = h('span', {}, `Today · ${fmtDay(state.board?.today || m.today)}`);
  const today = h('button', {
    class: 'btn jump-today', title: 'Jump to today or the nearest visible day (T)', onclick: scrollToToday,
  }, svg('svg', { viewBox: '0 0 24 24', 'aria-hidden': 'true' },
    svg('rect', { x: 3, y: 5, width: 18, height: 16, rx: 2 }),
    svg('path', { d: 'M7 3v4m10-4v4M3 10h18M7 15h3' })), els.todayLabel);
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

  const stagePill = (label, active, onclick) => h('button', { class: `toggle-pill ${active ? 'on' : ''}`, 'aria-pressed': String(active), onclick }, label);
  const stages = h('div', { class: 'group seg', role: 'group', 'aria-label': 'Filter by stage' },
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

  els.count = h('span', { class: 'result-count', role: 'status' });
  els.reset = h('button', { class: 'btn xs', onclick: resetFilters, title: 'Back to the default view' }, 'Reset');
  setChildren(els.filters, h('h2', {}, 'Movements', els.count), today, searchBox, period, custom, loc, stages, tankChip, els.reset);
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
  const actionCount = moves.filter(m => issueMatches(m, 'action')).length;
  const toggle = code => { f.issue = f.issue === code ? '' : code; applyFilters(); };
  const chips = [];
  for (const def of ISSUES) {
    const hits = moves.filter((m) => m.warnings.some((w) => w.code === def.code));
    if (!hits.length && f.issue !== def.code) continue;
    const sev = hits.some((m) => m.warnings.some((w) => w.code === def.code && w.severity === 'danger')) ? 'danger'
      : hits.some((m) => m.warnings.some((w) => w.code === def.code && w.severity === 'warning')) ? 'warning' : 'info';
    const active = f.issue === def.code;
    chips.push(h('button', {
      class: `issue-chip ${sev} ${active ? 'on' : ''}`,
      'aria-pressed': String(active),
      title: active ? 'Clear issue filter' : `Show ${hits.length} movement${hits.length > 1 ? 's' : ''} with this issue across all dates`,
      onclick: () => toggle(def.code),
    }, def.label, h('b', {}, hits.length)));
  }
  setChildren(els.issues,
    actionCount || f.issue === 'action' ? h('button', {
      class: 'action-filter', 'aria-pressed': String(f.issue === 'action'),
      title: 'Movements with a warning or blocker across all dates, counted once (A)',
      onclick: () => toggle('action'),
    }, 'Needs action', h('b', {}, actionCount)) : h('span', { class: 'all-clear' }, 'No movement warnings'),
    chips,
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
    if (f.location && !hasLocation(m, f.location)) return false;
    if (f.tank && !m.tank_legs.some((l) => l.tank_id === f.tank)) return false;
    if (!issueMatches(m, f.issue)) return false;
    // Search and issue filters look across all dates.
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
  els.todayLabel.textContent = `Today · ${fmtDay(today)}`;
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
