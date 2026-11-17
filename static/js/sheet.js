// The schedule drawn as a sheet: one line per movement, one cell per field, tank volumes in the tank columns
// and each day's closing balances on the day's heading row. cells.js makes the cells editable in place.
import { post } from './api.js';
import { state, movementById, refreshBoard } from './state.js';
import { h, setChildren, fmtNum, fmtSigned, fmtDate, fmtDay, relDay, fmtWindow, fmtQty, sentenceCase, shortT4, toast, stageName } from './util.js';
import { slug, openFields, typeClass } from './colorkey.js';
import { initCells, paint, selection, select, isEditing, toggleActual, undo, undoLabel } from './cells.js';
import { wireReorder } from './reorder.js';

let host = null;   // the scrolling area holding the table
let bar = null;    // the line under it describing the cell the cursor is on
let hooks = null;  // { open(id), close(), add(date) } from board.js
let cols = [];
let rowIds = [];
let last = null;
let pending = false;
let dragging = false; // a deal leg is being dragged: the table is not redrawn under it
const LEFT_COLS = 11; // everything before the tank columns

function buildCols() {
  const meta = state.meta;
  return [
    { key: 'open', kind: 'head' },
    { key: 'move_date', label: 'Date', kind: 'date', cls: 'c-date' },
    { key: 'stage', label: 'Stage', kind: 'select', cls: 'c-stage', options: () => meta.stages.map((s) => [s, stageName(s)]) },
    { key: 'movement_type', label: 'Type', kind: 'select', cls: 'c-type', options: () => meta.movement_types.map((t) => [t, sentenceCase(t)]) },
    { key: 'description', label: 'Movement', kind: 'text', cls: 'c-desc', multiline: true },
    { key: 'deal', label: 'Deal', kind: 'open', cls: 'c-deal' },
    { key: 'transport', label: 'Transport', kind: 'text', cls: 'c-transport' },
    { key: 'location', label: 'Location', kind: 'select', cls: 'c-loc', options: () => meta.locations },
    { key: 't4_number', label: 'T4 #', kind: 'text', cls: 'c-t4' },
    { key: 'linkage', label: 'Linkage', kind: 'text', cls: 'c-linkage' },
    { key: 'inspector', label: 'Inspector', kind: 'select', cls: 'c-insp', blank: true, options: () => meta.inspectors },
    ...meta.tanks.map((t) => ({ key: `tank:${t.id}`, label: t.id, kind: 'tank', cls: 'c-tank', tank: t.id })),
    { key: 'flags', label: 'To do', kind: 'open', cls: 'c-flags' },
  ];
}

export function initSheet(panel, callbacks) {
  hooks = callbacks;
  host = h('div', { class: 'sheet-scroll' });
  bar = h('div', { class: 'cellbar' });
  panel.append(host, bar);
  initCells({
    host,
    col: (key) => cols.find((c) => c.key === key),
    navCols: () => cols.filter((c) => c.kind !== 'head').map((c) => c.key),
    rowIds: () => rowIds,
    open: (id) => hooks.open(id),
    close: () => hooks.close(),
    changed: renderBar,
    afterEdit: () => { if (pending) renderSheet(last); else renderBar(); },
  });
  // The legs of a deal can be dragged up and down inside their cell.
  wireReorder(host, {
    item: 'td.deal.multi .leg',
    busy: (flag) => { dragging = flag; if (!flag && pending) renderSheet(last); },
    order: async (ids, leg) => {
      const id = Number(leg.closest('tr').dataset.id);
      try {
        await post(`/movements/${id}/deals/order`, { order: ids.map(Number) });
        await refreshBoard();
        if (state.drawerId === id) hooks.open(id);
      } catch (err) {
        toast(err.message, { kind: 'error' });
      }
    },
  });
}

// ---------------------------------------------------------------- cells

function cell(col, cls, content, title) {
  return h('td', { class: `cell ${cls}`, dataset: { col: col.key }, title: title || null }, h('div', { class: 'c' }, content));
}

const ph = (text) => h('span', { class: 'ph' }, text);
const tankEdge = (i, n) => `${i === 0 ? 'tank-first' : ''} ${i === n - 1 ? 'tank-last' : ''}`;

function dealText(m, between = '  /  ') {
  return m.deals.map((d) => [d.side === 'INTERNAL' ? 'Internal' : sentenceCase(d.side), d.counterparty,
    fmtQty(d.contract_qty, d.contract_unit), d.grade, d.incoterm, d.trade_number].filter(Boolean).join(' ')).join(between);
}

// Every deal leg gets its own line: side, incoterm, counterparty, then the quantity and the grade's colour in
// columns of their own at the right, so a buy can be checked against its sell at a glance. The server lists
// buys before sells unless the legs were dragged into another order (wireReorder in initSheet).
// The grade's name is in the tooltip and in the line under the grid.
function dealCell(col, m) {
  if (!m.deals.length) return cell(col, 'deal', ph('add deal'));
  const multi = m.deals.length > 1;
  return cell(col, `deal ${multi ? 'multi' : ''}`, m.deals.map((d) => h('div', { class: 'leg', dataset: { id: d.id } },
    h('span', { class: `side side-${d.side}` }, d.side === 'INTERNAL' ? 'INT' : d.side),
    h('span', { class: d.incoterm ? `inco inco-${slug(d.incoterm)}` : 'inco none' }, d.incoterm || ''),
    h('span', { class: 'cp' }, d.counterparty || (d.side === 'INTERNAL' ? 'Internal' : '—')),
    h('span', { class: 'qty' }, d.contract_qty != null ? fmtQty(d.contract_qty, d.contract_unit) : ''),
    h('span', { class: d.grade ? `gdot grade-word grade-word-${slug(d.grade)}` : 'gdot' }))),
  dealText(m, '\n') + (multi ? '\nDrag a line up or down to change the order' : ''));
}

const SHORT_MISSING = { 'Final inspection report': 'report', 'Actual bbl': 'actual', Linkage: 'linkage' };
const TINY_MISSING = { 'Final inspection report': 'rpt', 'Actual bbl': 'act', Linkage: 'link' };

function flagText(w) {
  if (w.code === 'tank_limit') {
    const tank = /^(\S+)/.exec(w.title)?.[1] || '';
    const hit = /,\s*([\d,]+)\s+(over|under)/i.exec(w.detail || '');
    if (tank && hit) return hit[2].toLowerCase() === 'over' ? `${tank} +${hit[1]} over` : `${tank} −${hit[1]} low`;
  }
  if (w.code === 'unbalanced') return `≠ ${fmtNum(w.gap_bbl)}`; // how many barrels apart the two sides are
  if (w.code === 'unallocated') return 'No tank';
  if (w.code === 'paperwork') { // the column is headed "To do", so the chip only names what is missing
    const miss = w.missing || [];
    return miss.length === 1 ? (SHORT_MISSING[miss[0]] || miss[0]) : miss.map((x) => TINY_MISSING[x] || x).join(', ');
  }
  return w.title;
}

function flagsCell(col, m) {
  const order = { danger: 0, warning: 1, info: 2 };
  const ws = [...m.warnings].sort((a, b) => order[a.severity] - order[b.severity]);
  const tip = [...ws.map((w) => `${w.title}: ${w.detail}`), m.doc_count ? `Documents: ${m.doc_types.join(', ')}` : null].filter(Boolean).join('\n');
  return cell(col, 'flags', [
    ws.map((w) => h('span', { class: `status ${w.severity}` }, flagText(w))),
    m.doc_count ? h('span', { class: 'docs' }, `📎${m.doc_count}`) : null,
  ], tip);
}

function tankCell(col, m, i, n) {
  const legs = m.tank_legs.filter((l) => l.tank_id === col.tank);
  if (!legs.length) return cell(col, `num tank ${tankEdge(i, n)}`, null);
  const v = legs.reduce((s, l) => s + l.effective_bbl, 0);
  const planned = legs.some((l) => !l.is_actual);
  return cell(col, `num tank ${tankEdge(i, n)} ${planned ? 'planned' : 'actual'}`,
    h('span', { class: v >= 0 ? 'pos' : 'neg' }, fmtSigned(v)));
}

function moveRow(m, today) {
  const open = openFields(m, today);
  const lines = (m.description || '').split('\n').map((s) => s.trim()).filter(Boolean);
  const nTanks = state.meta.tanks.length;
  const type = typeClass(m.movement_type);
  let tankNo = 0;
  const cells = cols.map((col) => {
    switch (col.key) {
      case 'open':
        return h('td', { class: 'rowhead' }, h('button', {
          title: `Open ${m.move_code} — deal legs, documents, checklist`,
          onclick: (e) => { e.currentTarget.blur(); select(m.id, null, { scroll: false }); hooks.open(m.id); },
        }, '›'));
      case 'move_date': return cell(col, 'date', fmtDate(m.move_date));
      case 'stage':
        return cell(col, '', h('span', {
          class: `pill stage stage-${m.stage} ${m.is_potential ? 'is-potential' : ''}`,
          title: m.is_potential ? 'Potential — not yet firm' : null,
        }, stageName(m.stage), m.is_potential ? ' ?' : null));
      // Whole cells are filled, as in the sheet: one colour family per column.
      case 'movement_type': // "Transfer" fits the column
        return cell(col, `fill ${type}`, m.movement_type === 'TANK TRANSFER' ? 'Transfer' : sentenceCase(m.movement_type), sentenceCase(m.movement_type));
      case 'description':
        return cell(col, 'desc', h('span', { class: 't' }, lines.length ? lines.join(' · ') : ph('describe the movement')),
          [lines.join('\n'), m.window_start ? `Window ${fmtWindow(m.window_start, m.window_end)}` : null].filter(Boolean).join('\n'));
      case 'deal': return dealCell(col, m);
      // the sheet colours the transport cell by movement type; yellow still wins while it is to be filled in
      case 'transport': return cell(col, open.transport ? 'todo' : type, m.transport || ph('TBN'), m.transport);
      case 'location': return cell(col, `fill loc-${slug(m.location)}`, m.location, m.location); // a long name of your own is cut short: hover shows it
      case 't4_number': return cell(col, `mono ${open.t4 ? 'todo' : ''}`, m.t4_number ? shortT4(m.t4_number) : ph('T4 #'), m.t4_number);
      case 'linkage': return cell(col, `mono ${open.linkage ? 'todo' : m.linkage ? 'lk-done' : ''}`, m.linkage || ph('linkage'), m.linkage);
      case 'inspector': return cell(col, m.inspector ? `fill insp-${slug(m.inspector)}` : '', m.inspector || '', m.inspector);
      case 'flags': return flagsCell(col, m);
      default: return tankCell(col, m, tankNo++, nTanks);
    }
  });
  return h('tr', { class: `${m.move_date < today ? 'past' : ''} ${m.is_potential ? 'tentative' : ''}`, dataset: { id: m.id } }, cells);
}

function dayRow(date, count, touched) {
  const today = state.board.today;
  const rel = relDay(date, today);
  const bal = state.board.eod?.[date];
  const tanks = state.meta.tanks;
  return h('tr', { class: `day-row ${date === today ? 'today' : date < today ? 'past' : 'future'}`, dataset: { date } },
    h('td', { colspan: LEFT_COLS },
      h('div', { class: 'day-head' },
        h('span', { class: 'day-name' }, fmtDay(date)),
        rel ? h('span', { class: `rel-tag ${rel.toLowerCase()}` }, rel) : null,
        h('button', {
          class: 'day-add', title: `Add a movement on ${fmtDay(date)}`,
          onclick: (e) => { e.currentTarget.blur(); hooks.add(date); },
        }, '+ Add row'),
        !count ? h('span', { class: 'day-count' }, 'No movements') : null,
        bal ? h('span', { class: 'eod-label' }, date > today ? 'Closing balance · projected' : 'Closing balance') : null)),
    tanks.map((t, i) => {
      const b = bal?.[t.id];
      return h('td', {
        // balances that moved that day stand out
        class: `num tank eod ${tankEdge(i, tanks.length)} ${b?.state || ''} ${touched?.has(t.id) ? 'changed' : ''}`,
        title: b ? `${t.id} end of ${fmtDay(date)}: ${fmtNum(b.bbl, 2)} bbl` +
          (b.state === 'danger' ? `\n${fmtNum(b.bbl - t.gross_safe_fill)} over gross safe fill ${fmtNum(t.gross_safe_fill)}`
            : b.state === 'warning' ? `\n${fmtNum(t.min_circ - b.bbl)} under min circulation ${fmtNum(t.min_circ)}`
            : `\nRoom to safe fill: ${fmtNum(t.gross_safe_fill - b.bbl)}`) : null,
      }, b ? fmtNum(b.bbl) : '');
    }),
    h('td', {}));
}

// ---------------------------------------------------------------- the table

/** view = { rows, withToday, activeTank, empty } */
export function renderSheet(view) {
  last = view;
  rowIds = view.rows.map((m) => m.id);
  if (isEditing() || dragging) { pending = true; return; } // never redraw the table under an open cell or a drag
  pending = false;
  cols = buildCols();
  const today = state.board.today;
  const tanks = state.meta.tanks;

  const groups = [];
  for (const m of view.rows) {
    const g = groups[groups.length - 1];
    if (g && g.date === m.move_date) g.moves.push(m);
    else groups.push({ date: m.move_date, moves: [m] });
  }
  if (view.withToday && !groups.some((g) => g.date === today)) {
    const at = groups.findIndex((g) => g.date > today);
    groups.splice(at < 0 ? groups.length : at, 0, { date: today, moves: [] });
  }
  if (!groups.length) {
    setChildren(host, view.empty);
    paint();
    return;
  }
  const touched = {}; // date -> tanks with a movement that day (whatever the filters)
  for (const m of state.board.movements) {
    for (const l of m.tank_legs) (touched[m.move_date] ||= new Set()).add(l.tank_id);
  }
  let tankNo = 0;
  const head = h('thead', {}, h('tr', {}, cols.map((col) => {
    if (col.kind === 'head') return h('th', {});
    if (col.kind !== 'tank') return h('th', {}, col.label);
    const t = tanks[tankNo];
    return h('th', {
      class: `num tank ${tankEdge(tankNo++, tanks.length)} tank-grade-${t.grade} ${view.activeTank === t.id ? 'active' : ''}`,
      title: `${t.id} · ${t.grade} · gross safe fill ${fmtNum(t.gross_safe_fill)}\nType barrels in this column: + into the tank, − out of it`,
    }, t.id, h('div', { class: `th-grade grade-text-${t.grade}` }, t.grade));
  })));
  const body = h('tbody', {}, groups.flatMap((g) => [dayRow(g.date, g.moves.length, touched[g.date]), ...g.moves.map((m) => moveRow(m, today))]));
  const colgroup = h('colgroup', {}, cols.map((c) => h('col', { class: c.cls || 'c-open' })));
  setChildren(host, h('table', { class: 'grid sheet' }, colgroup, head, body));
  paint();
}

// ---------------------------------------------------------------- the line under the grid

function barValue(m, col) {
  if (col.kind === 'tank') {
    const legs = m.tank_legs.filter((l) => l.tank_id === col.tank);
    if (!legs.length) return 'empty — type barrels: + into the tank, − out of it';
    return legs.map((l) => (l.is_actual
      ? `actual ${fmtSigned(l.actual_bbl, 2)}${l.planned_bbl != null ? ` (planned ${fmtSigned(l.planned_bbl)})` : ''}`
      : `planned ${fmtSigned(l.planned_bbl, 2)}`)).join(' + ');
  }
  if (col.key === 'deal') return dealText(m) || 'no deal legs yet — Enter opens the movement to add them';
  if (col.key === 'flags') return m.warnings.map((w) => w.detail).join(' · ') || 'nothing to do';
  if (col.key === 'move_date') return fmtDay(m.move_date);
  return (m[col.key] || '').replace(/\n/g, ' ⏎ ') || 'empty';
}

function renderBar() {
  const s = selection();
  const m = s && movementById(s.id);
  const col = s && cols.find((c) => c.key === s.col);
  const press = (fn) => (e) => { e.currentTarget.blur(); fn(); };
  const undoBtn = undoLabel()
    ? h('button', { class: 'btn xs', title: `Undo: ${undoLabel()} (Ctrl+Z)`, onclick: press(undo) }, '↶ Undo')
    : null;
  if (!m || !col || !rowIds.includes(m.id)) {
    setChildren(bar,
      h('span', { class: 'val muted' }, 'Click a cell and type to change it, as in the spreadsheet. Enter moves down, Tab moves across, Esc cancels.'),
      undoBtn);
    return;
  }
  const legs = col.kind === 'tank' ? m.tank_legs.filter((l) => l.tank_id === col.tank) : [];
  setChildren(bar,
    h('span', { class: 'what' }, m.move_code, ' · ', col.label),
    h('span', { class: 'val' }, barValue(m, col)),
    legs.length === 1 ? h('button', {
      class: `btn xs ${legs[0].is_actual ? '' : 'mark-actual'}`,
      title: legs[0].is_actual ? 'Turn this back into a planned (yellow) volume (A)' : 'This is the shore tank actual: turn the cell green (A)',
      onclick: press(toggleActual),
    }, legs[0].is_actual ? 'Back to planned' : 'Mark actual') : null,
    undoBtn,
    h('button', { class: 'btn xs', title: 'Deal legs, documents and checklist for this movement', onclick: press(() => hooks.open(m.id)) }, 'Open movement ›'));
}

/** Put today's heading (or the next day with movements) near the top, with a little history above it. */
export function scrollToToday() {
  const today = state.board?.today;
  const days = [...host.querySelectorAll('tr.day-row')];
  const row = days.find((r) => r.dataset.date >= today) || days[days.length - 1];
  if (!row) return;
  const headH = host.querySelector('thead')?.offsetHeight || 0;
  // Measure on screen (robust to the sticky header) and leave a couple of rows of history above.
  const gap = row.getBoundingClientRect().top - host.getBoundingClientRect().top - headH;
  host.scrollTop = Math.max(0, host.scrollTop + gap - 56);
}
