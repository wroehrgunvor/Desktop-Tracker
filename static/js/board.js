import { put } from './api.js';
import { state, on, refreshBoard } from './state.js';
import {
  h, setChildren, fmtNum, fmtSigned, fmtDate, fmtDay, relDay, fmtWindow, fmtQty, sentenceCase,
  toast, debounce, options, addDays, parseISO, iso,
} from './util.js';
import { openDrawer } from './drawer.js';
import { isConflict, resolveConflict, withWas } from './share.js';
import { colorKey, typeChip, locClass, gradeWord, openFields } from './colorkey.js';

const root = () => document.getElementById('view-board');
let els = null;
let visibleIds = [];

const INLINE_FIELDS = { transport: 'transport', t4_number: 'T4 #', linkage: 'linkage' };
const LEFT_COLS = 5; // Stage, Movement, Deal, Transport, T4 / Linkage

// What each guardrail is called on screen. Order = order of the "Needs attention" chips.
export const ISSUES = [
  { code: 'tank_limit', label: 'Tank limit' },
  { code: 'allocation_mismatch', label: 'Allocation mismatch' },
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
    tableWrap: h('div', { class: 'table-wrap' }),
  };
  r.append(els.strip, els.filters, els.issues, els.tableWrap);
  buildFilters();
  on('board', () => renderAll());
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
  renderStrip();
  renderIssues();
  renderTable();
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
    let outlook;
    if (b) {
      const when = b.since === today ? 'now' : `from ${fmtDate(b.since)}`;
      outlook = h('div', { class: `outlook ${b.kind}` },
        b.kind === 'danger'
          ? `▲ Over safe fill by ${fmtNum(b.excess)} · ${when}`
          : `▼ Under min circulation by ${fmtNum(b.excess)} · ${when}`);
    } else {
      outlook = h('div', { class: 'outlook ok' }, `✓ Within limits for the next ${t.lookahead_days ?? 14} days`);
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
        h('span', { class: 'pct' }, `${fmtNum(t.pct_net)}% full`)),
      h('div', { class: 'bbl' }, fmtNum(t.current_bbl), h('span', { class: 'unit' }, ' bbl today')),
      h('div', { class: 'meter' },
        h('div', { class: `fill ${over ? 'danger' : under ? 'warn' : ''}`, style: { width: `${pct}%` } }),
        h('div', { class: 'circ', style: { left: `${circPct}%` } })),
      h('div', { class: 'foot' },
        over
          ? h('span', { class: 'over' }, `Over by ${fmtNum(-t.ullage_bbl)}`)
          : h('span', {}, 'Room ', h('b', {}, fmtNum(t.ullage_bbl))),
        h('span', {}, `Safe fill ${fmtNum(t.gross_safe_fill)}`)),
      outlook);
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

function resetFilters() {
  const f = state.filters;
  f.q = ''; f.stages.clear(); f.location = ''; f.tank = ''; f.issue = '';
  applyPeriod('recent');
  applyFilters();
}

function buildFilters() {
  const f = state.filters;
  const m = state.meta;
  const search = h('input', {
    type: 'search', placeholder: 'Search counterparty, vessel, trade #, T4, linkage…', value: f.q,
    title: 'Searches every date. Shortcut: /',
    oninput: debounce((e) => { f.q = e.target.value; renderTable(); syncReset(); }, 120),
    onkeydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); e.target.blur(); selectIndex(0); } },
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

  const stagePill = (label, on, onclick, cls = '') => h('button', { class: `toggle-pill ${cls} ${on ? 'on' : ''}`, onclick }, label);
  const stages = h('div', { class: 'group seg' },
    stagePill('All stages', !f.stages.size, () => { f.stages.clear(); applyFilters(); }),
    m.stages.map((s) => stagePill(s, f.stages.has(s), () => {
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
  els.reset = h('button', { class: 'btn xs', onclick: resetFilters, title: 'Back to the default view' }, 'Reset filters');
  setChildren(els.filters, search, period, custom, stages, loc, tankChip, els.count, els.reset);
  syncReset();
}

function syncReset() {
  els.reset?.classList.toggle('hidden', !filtersChanged());
}

// ---------------------------------------------------------------- needs-attention bar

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
    const on = f.issue === def.code || (f.issue === 'action' && sev !== 'info');
    chips.push(h('button', {
      class: `issue-chip ${sev} ${on ? 'on' : ''}`,
      title: on ? 'Click to show everything again' : `Show only the ${hits.length} movement${hits.length > 1 ? 's' : ''} with this issue`,
      onclick: () => { f.issue = f.issue === def.code ? '' : def.code; applyFilters(); },
    }, h('b', {}, hits.length), ` ${def.label}`));
  }
  setChildren(els.issues,
    h('span', { class: 'bar-label' }, 'Needs attention'),
    chips.length ? chips : h('span', { class: 'all-clear' }, '✓ Nothing needs attention'),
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
    // Search and the "Needs attention" chips look across all dates.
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

// ---------------------------------------------------------------- cells

function statusCell(m) {
  const order = { danger: 0, warning: 1, info: 2 };
  const ws = [...m.warnings].sort((a, b) => order[a.severity] - order[b.severity]);
  return h('td', { class: 'status-cell' }, ws.map((w) => {
    let text = w.title;
    if (w.code === 'unallocated') text = 'No tank assigned';
    else if (w.code === 'paperwork') text = `Paperwork: ${w.missing?.length ?? ''} open`;
    return h('div', { class: `status ${w.severity}`, title: w.detail }, text);
  }));
}

function dealsCell(m) {
  if (!m.deals.length) return h('td', { class: 'deal-cell muted' }, '—');
  const lines = m.deals.slice(0, 4).map((d) => {
    const side = d.side === 'INTERNAL' ? 'INT' : d.side;
    const what = [fmtQty(d.contract_qty, d.contract_unit), d.grade].filter(Boolean).join(' ');
    return h('div', { class: 'deal-line' },
      h('span', { class: `side side-${d.side}` }, side),
      h('span', { class: 'cp' }, d.counterparty || (d.side === 'INTERNAL' ? 'Internal' : '—')),
      what ? h('span', { class: 'what' }, fmtQty(d.contract_qty, d.contract_unit), ' ', gradeWord(d.grade)) : null,
      d.trade_number ? h('span', { class: 'trade' }, d.trade_number) : null);
  });
  if (m.deals.length > 4) lines.push(h('div', { class: 'small muted' }, `+${m.deals.length - 4} more`));
  return h('td', { class: 'deal-cell' }, lines);
}

function tankCells(m) {
  return state.meta.tanks.map((t) => {
    const legs = m.tank_legs.filter((l) => l.tank_id === t.id);
    if (!legs.length) return h('td', { class: 'num tank' });
    const v = legs.reduce((s, l) => s + l.effective_bbl, 0);
    const planned = legs.some((l) => !l.is_actual);
    return h('td', {
      class: `num tank ${planned ? 'planned' : 'actual'}`,
      title: `${t.id} — ${planned ? 'planned, not yet actualised' : 'actual'}\n` +
        legs.map((l) => `Planned ${fmtNum(l.planned_bbl, 2) || '—'} · BOL ${fmtNum(l.bol_bbl, 2) || '—'} · Actual ${fmtNum(l.actual_bbl, 2) || '—'}`).join('\n'),
    }, h('span', { class: v >= 0 ? 'pos' : 'neg' }, fmtSigned(v)));
  });
}

/** Text that turns into an input on double-click (transport, T4 #, linkage). */
function editable(m, field, cls, placeholder) {
  const label = INLINE_FIELDS[field];
  const show = () => m[field] || h('span', { class: 'ph' }, placeholder);
  const el = h('div', { class: `editable ${cls}`, title: `Double-click to edit ${label}` }, show());
  el.addEventListener('click', (e) => { e.stopPropagation(); select(m.id); });
  el.addEventListener('dblclick', (e) => {
    e.stopPropagation();
    if (el.classList.contains('editing')) return;
    const input = h('input', { type: 'text', value: m[field] || '', placeholder: label });
    el.classList.add('editing');
    setChildren(el, input);
    input.focus();
    input.select();
    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      if (save && input.value.trim() !== (m[field] || '')) {
        const body = { [field]: input.value };
        try {
          try {
            await put(`/movements/${m.id}`, withWas(body, m));
          } catch (err) {
            if (!isConflict(err)) throw err;
            // The other person changed this field first: show both values and let the user pick.
            if (await resolveConflict(err) === 'mine') await put(`/movements/${m.id}`, body);
          }
          el.classList.remove('editing'); // lets a refresh that was waiting for this edit go ahead
          await refreshBoard();
          return;
        } catch (err) { toast(err.message, { kind: 'error' }); }
      }
      el.classList.remove('editing');
      setChildren(el, show());
    };
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); finish(true); }
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); finish(false); }
    });
    input.addEventListener('blur', () => finish(true));
    input.addEventListener('click', (ev) => ev.stopPropagation());
  });
  return el;
}

function transportCell(m) {
  // The type is a chip in the sheet's colour for it; a transport still to be named shows yellow.
  const open = openFields(m, state.board?.today).transport;
  return h('td', { class: 'transport-cell' },
    editable(m, 'transport', `transport tbn${open ? ' open' : ''}`, 'TBN'),
    h('div', { class: 'sub-line' }, typeChip(m.movement_type), m.inspector ? ` · ${m.inspector}` : null));
}

function movementCell(m) {
  const lines = (m.description || '').split('\n').map((s) => s.trim()).filter(Boolean);
  const tags = [];
  if (m.window_start) tags.push(h('span', { class: 'tag' }, `Window ${fmtWindow(m.window_start, m.window_end)}`));
  if (m.location !== 'BOSTCO') tags.push(h('span', { class: `tag loc ${locClass(m.location)}` }, m.location));
  return h('td', { class: 'move-cell' },
    h('div', { class: 'move-title' }, lines[0] || h('span', { class: 'muted' }, 'No description'), tags),
    lines.length > 1 ? h('div', { class: 'sub-line pre' }, lines.slice(1).join('\n')) : null);
}

// ---------------------------------------------------------------- table

function dayRow(date, count, touched) {
  const today = state.board.today;
  const rel = relDay(date, today);
  const bal = state.board.eod?.[date];
  return h('tr', { class: `day-row ${date === today ? 'today' : date < today ? 'past' : 'future'}`, dataset: { date } },
    h('td', { colspan: LEFT_COLS },
      h('div', { class: 'day-head' },
        h('span', { class: 'day-name' }, fmtDay(date)),
        rel ? h('span', { class: `rel-tag ${rel.toLowerCase()}` }, rel) : null,
        h('span', { class: 'day-count' }, count ? `${count} movement${count > 1 ? 's' : ''}` : 'No movements'),
        bal ? h('span', { class: 'eod-label' }, date > today ? 'End of day · projected' : 'End of day') : null)),
    state.meta.tanks.map((t) => {
      const b = bal?.[t.id];
      return h('td', {
        // balances that moved that day stand out; untouched tanks stay quiet
        class: `num tank eod ${b?.state || ''} ${touched?.has(t.id) ? 'changed' : ''}`,
        title: b ? `${t.id} end of ${fmtDay(date)}: ${fmtNum(b.bbl, 2)} bbl` +
          (b.state === 'danger' ? `\n${fmtNum(b.bbl - t.gross_safe_fill)} over gross safe fill ${fmtNum(t.gross_safe_fill)}`
            : b.state === 'warning' ? `\n${fmtNum(t.min_circ - b.bbl)} under min circulation ${fmtNum(t.min_circ)}`
            : `\nRoom to safe fill: ${fmtNum(t.gross_safe_fill - b.bbl)}`) : '',
      }, b ? fmtNum(b.bbl) : '');
    }),
    h('td', { colspan: 2 }));
}

function moveRow(m) {
  const today = state.board.today;
  const cls = [];
  if (m.id === state.selectedId) cls.push('selected');
  if (m.move_date < today) cls.push('past');
  return h('tr', { class: cls.join(' '), dataset: { id: m.id }, onclick: () => { select(m.id); openDrawer(m.id); } },
    h('td', { class: 'stage-cell' }, h('span', { class: `pill stage stage-${m.stage}` }, m.stage),
      m.is_potential ? h('div', {}, h('span', { class: 'pill potential' }, 'potential')) : null),
    movementCell(m),
    dealsCell(m),
    transportCell(m),
    h('td', { class: 'ref-cell' },
      editable(m, 't4_number', `mono${openFields(m, today).t4 ? ' open' : ''}`, '+ T4 #'),
      editable(m, 'linkage', `mono${openFields(m, today).linkage ? ' open' : ''}`, '+ linkage')),
    tankCells(m),
    h('td', { class: 'docs-cell', title: m.doc_count ? `Linked: ${m.doc_types.join(', ')}` : 'No documents linked' }, m.doc_count ? `📎 ${m.doc_count}` : ''),
    statusCell(m));
}

export function renderTable() {
  if (!state.board) return;
  const f = state.filters;
  const rows = filtered();
  visibleIds = rows.map((m) => m.id);
  const total = state.board.movements.length;
  els.count.textContent = `${rows.length} of ${total} movements${f.q || f.issue ? ' · all dates' : ''}`;
  syncReset();

  const tanks = state.meta.tanks;
  const head = h('thead', {}, h('tr', {},
    h('th', {}, 'Stage'), h('th', {}, 'Movement'), h('th', {}, 'Deal'), h('th', {}, 'Transport'),
    h('th', {}, 'T4 # / Linkage'),
    tanks.map((t) => h('th', {
      class: `num tank ${f.tank === t.id ? 'active' : ''}`,
      title: `${t.id} · ${t.grade} · gross safe fill ${fmtNum(t.gross_safe_fill)}`,
    }, t.id, h('div', { class: `th-grade grade-text-${t.grade}` }, t.grade))),
    h('th', { title: 'Linked documents' }, 'Docs'), h('th', {}, 'Needs attention')));

  // Group by day. Each day gets a heading row carrying that day's end-of-day tank balances.
  const today = state.board.today;
  const groups = [];
  for (const m of rows) {
    const last = groups[groups.length - 1];
    if (last && last.date === m.move_date) last.moves.push(m);
    else groups.push({ date: m.move_date, moves: [m] });
  }
  const plain = !f.q && !f.issue && !f.stages.size && !f.location && !f.tank;
  if (plain && (!f.from || f.from <= today) && (!f.to || f.to >= today) && !groups.some((g) => g.date === today)) {
    const at = groups.findIndex((g) => g.date > today);
    groups.splice(at < 0 ? groups.length : at, 0, { date: today, moves: [] });
  }
  const touched = {}; // date -> tanks with a movement that day (regardless of filters)
  for (const m of state.board.movements) {
    for (const l of m.tank_legs) (touched[m.move_date] ||= new Set()).add(l.tank_id);
  }
  const body = h('tbody', {}, groups.flatMap((g) => [dayRow(g.date, g.moves.length, touched[g.date]), ...g.moves.map(moveRow)]));
  const cols = h('colgroup', {},
    ['c-stage', 'c-move', 'c-deal', 'c-transport', 'c-ref'].map((c) => h('col', { class: c })),
    tanks.map(() => h('col', { class: 'c-tank' })),
    h('col', { class: 'c-docs' }), h('col', { class: 'c-status' }));
  const table = h('table', { class: 'grid board' }, cols, head, body);
  setChildren(els.tableWrap, rows.length || groups.length ? table : h('div', { class: 'empty' },
    h('div', {}, 'No movements match these filters.'),
    filtersChanged() ? h('button', { class: 'btn', style: { marginTop: '10px' }, onclick: resetFilters }, 'Reset filters') : null));
}

function select(id) {
  state.selectedId = id;
  for (const tr of els.tableWrap.querySelectorAll('tbody tr[data-id]')) {
    tr.classList.toggle('selected', Number(tr.dataset.id) === id);
  }
  const row = els.tableWrap.querySelector(`tr[data-id="${id}"]`);
  row?.scrollIntoView({ block: 'nearest' });
}

function selectIndex(i) {
  if (!visibleIds.length) return;
  const idx = Math.max(0, Math.min(visibleIds.length - 1, i));
  select(visibleIds[idx]);
}

export function boardKey(e) {
  const idx = visibleIds.indexOf(state.selectedId);
  if (e.key === 'j' || e.key === 'ArrowDown') { selectIndex(idx < 0 ? 0 : idx + 1); if (state.drawerId) openDrawer(state.selectedId); return true; }
  if (e.key === 'k' || e.key === 'ArrowUp') { selectIndex(idx < 0 ? 0 : idx - 1); if (state.drawerId) openDrawer(state.selectedId); return true; }
  if (e.key === 'Enter' && state.selectedId) { openDrawer(state.selectedId); return true; }
  if (e.key === 'a') { state.filters.issue = state.filters.issue ? '' : 'action'; applyFilters(); return true; }
  return false;
}

/** Put today's heading (or the next day with movements) near the top, with a little history above it. */
export function scrollToToday() {
  const today = state.board?.today;
  const days = [...els.tableWrap.querySelectorAll('tr.day-row')];
  const row = days.find((r) => r.dataset.date >= today) || days[days.length - 1];
  if (!row) return;
  const wrap = els.tableWrap;
  const headH = wrap.querySelector('thead')?.offsetHeight || 0;
  // Measure on screen (robust to sticky headers and wrapped rows) and leave ~1 row of history above.
  const gap = row.getBoundingClientRect().top - wrap.getBoundingClientRect().top - headH;
  wrap.scrollTop = Math.max(0, wrap.scrollTop + gap - 56);
}

export function showOnBoard(id) {
  const m = state.board?.movements.find((x) => x.id === id);
  if (m && !filtered().some((x) => x.id === id)) {
    const f = state.filters;
    f.q = ''; f.stages.clear(); f.location = ''; f.tank = ''; f.issue = '';
    applyPeriod('all');
    applyFilters();
  }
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
