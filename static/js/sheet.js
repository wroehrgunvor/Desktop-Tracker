// The schedule drawn as a sheet: one line per movement, one cell per field, tank volumes in the tank columns
// and each day's closing balances on the day's heading row. cells.js makes the cells editable in place.
import { post, put, upload } from './api.js';
import { state, movementById, refreshBoard } from './state.js';
import { h, setChildren, fmtNum, fmtSigned, fmtDate, fmtDay, relDay, fmtWindow, fmtQty, sentenceCase, shortT4, t4List, toast, stageName, linkageList, locationList, inspectorList, shortTrade, parseNumber } from './util.js';
import { slug, openFields, typeClass, locClass, inspClass, isAdded, incotermTip } from './colorkey.js';
import { initCells, paint, selection, select, isEditing, toggleActual, undo, undoLabel, pushUndo } from './cells.js';
import { wireReorder } from './reorder.js';
import { fmtMonthShort, reloadMonthEndIfOpen } from './monthend.js';
import { summarizeUpload } from './drawer.js';

let host = null;   // the scrolling area holding the table
let bar = null;    // the line under it describing the cell the cursor is on
let hooks = null;  // { open(id), close(), add(date), openMonthEnd(ym) } from board.js
let cols = [];
let rowIds = [];
let last = null;
let pending = false;
let dragging = false; // a deal leg is being dragged: the table is not redrawn under it
let meEditing = false; // a BOSTCO month-end gauge cell is being edited inline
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
    { key: 'location', label: 'Location', kind: 'multiselect', cls: 'c-loc', classFor: locClass, list: locationList, options: () => meta.locations },
    { key: 't4_number', label: 'T4 #', kind: 'text', cls: 'c-t4', list: t4List }, // as many T4 numbers as needed, one per line
    { key: 'linkage', label: 'Linkage', kind: 'text', cls: 'c-linkage', list: linkageList }, // as many numbers as needed, one per line
    { key: 'inspector', label: 'Inspector', kind: 'multiselect', cls: 'c-insp', classFor: inspClass, blank: true, list: inspectorList, options: () => meta.inspectors },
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
    copyText: copyValue,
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
  // The rows of a day can be dragged up and down by the › at their start, to show the order things happen in.
  wireReorder(host, {
    item: 'tr[data-id]',
    handle: 'td.rowhead',
    fromButtons: true,
    group: (tr) => tr.dataset.date,
    busy: (flag) => { dragging = flag; if (!flag && pending) renderSheet(last); },
    order: async (ids, tr) => {
      const date = tr.dataset.date;
      const before = last.rows.filter((m) => m.move_date === date).map((m) => m.id);
      const send = (order) => post('/movements/order', { date, order });
      try {
        await send(ids.map(Number));
        pushUndo(`order of ${fmtDay(date)}`, () => send(before));
      } catch (err) {
        toast(err.message, { kind: 'error' });
      }
      await refreshBoard();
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
    fmtQty(d.contract_qty, d.contract_unit), d.grade, d.incoterm, d.trade_number,
    d.is_platts_window && '· Platts',
    d.api_slider && '· API slider', d.visc_slider && '· viscosity slider', d.flash_slider && '· flash point slider'].filter(Boolean).join(' ')).join(between);
}

const legWord = (d) => [d.side === 'INTERNAL' ? 'Internal' : sentenceCase(d.side), d.counterparty].filter(Boolean).join(' ');

function sliderWords(d) {
  const names = [d.api_slider && 'API', d.visc_slider && 'viscosity', d.flash_slider && 'flash point'].filter(Boolean);
  if (!names.length) return '';
  return names.length === 1 ? `${names[0]} slider`
    : `${names.slice(0, -1).join(', ')} & ${names[names.length - 1]} sliders`;
}

/** Readable summary of deal indicators on a movement (for hover text and the status bar). */
function moveIndicatorText(m) {
  const multi = m.deals.length > 1;
  const platts = m.deals.filter((d) => d.is_platts_window);
  const sliders = m.deals.filter((d) => d.api_slider || d.visc_slider || d.flash_slider);
  const parts = [];
  if (platts.length) {
    parts.push(multi ? `Platts deal (${platts.map(legWord).join(', ')})` : 'Platts deal');
    if (m.platts_status?.unverified_assays?.length) parts.push(`${m.platts_status.unverified_assays.join(', ')} unverified`);
  }
  if (sliders.length) {
    if (multi) {
      parts.push(sliders.map((d) => `${sliderWords(d)} (${legWord(d)})`).join(', '));
    } else {
      const w = sliderWords(sliders[0]);
      parts.push(w.charAt(0).toUpperCase() + w.slice(1));
    }
  }
  return parts.join(' · ');
}

/** Compact deal indicators pinned to the far right of the Movement column: Platts and A/V/F price sliders. */
export function moveIndicators(m) {
  const multi = m.deals.length > 1;
  const platts = m.deals.filter((d) => d.is_platts_window);
  const sliders = m.deals.filter((d) => d.api_slider || d.visc_slider || d.flash_slider);
  const delayH = (m.logged_delay_hours || 0) > 0 ? m.logged_delay_hours : 0;
  if (!platts.length && !sliders.length && !delayH) return null;
  const tags = [];
  if (delayH > 0) {
    tags.push(h('span', {
      class: `ind-tag${delayH >= 48 ? ' fail' : ''}`,
      title: `${fmtNum(m.logged_delay_hours, 1)} h logged across ${m.logged_delay_count || 1} operational delay(s)`,
    }, `⏱ ${Math.round(delayH)}h`));
  }
  if (platts.length) {
    const who = multi ? ` (${platts.map(legWord).join(', ')})` : '';
    const ps = m.platts_status;
    const isOffSpec = ps?.status === 'fail';
    const unresolved = ps?.unverified_assays?.join(', ');
    const review = unresolved || ['warn', 'unverified'].includes(ps?.status);
    const toneCls = isOffSpec ? ' fail' : review ? ' warn' : ps?.status === 'ok' ? ' ok' : '';
    const label = isOffSpec ? 'Platts !' : unresolved ? `Platts · ${unresolved} unverified`
      : review ? 'Platts · check' : ps?.status === 'pending' ? 'Platts · pending' : 'Platts';
    const baseTip = `Platts window deal${who}: loadport sales need terminal nomination 72 h before laycan`;
    const tip = ps?.tooltip ? `${baseTip}\n\n${ps.tooltip}` : baseTip;
    tags.push(h('span', {
      class: `ind-tag platts-tag${toneCls}`,
      title: tip,
    }, label));
  }
  if (sliders.length) {
    const letters = [
      sliders.some((d) => d.api_slider) && 'A',
      sliders.some((d) => d.visc_slider) && 'V',
      sliders.some((d) => d.flash_slider) && 'F',
    ].filter(Boolean);
    const tip = multi
      ? `${sliders.map((d) => `${legWord(d)}: ${sliderWords(d)}`).join('\n')}\nPrice adjustment to work out once moved`
      : `${sliderWords(sliders[0]).replace(/^./, (c) => c.toUpperCase())}: this deal has a price adjustment to work out once it has moved`;
    tags.push(h('span', { class: 'ind-tag adj-tag', title: tip }, letters.join('+')));
  }
  return h('span', { class: 'move-inds' }, tags);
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
    h('span', {
      class: d.incoterm ? (isAdded('incoterms', d.incoterm) ? 'inco added' : `inco inco-${slug(d.incoterm)}`) : 'inco none',
      title: incotermTip(d.incoterm) || null,
    }, d.incoterm || ''),
    h('span', { class: 'cp' }, d.counterparty || (d.side === 'INTERNAL' ? 'Internal' : '—')),
    h('span', { class: 'qty' }, d.contract_qty != null ? fmtQty(d.contract_qty, d.contract_unit) : ''),
    h('span', { class: d.grade ? `gdot grade-word grade-word-${slug(d.grade)}` : 'gdot' }))),
  dealText(m, '\n') + (multi ? '\nDrag a line up or down to change the order' : ''));
}

/** Until a movement has its linkage number, the Linkage cell shows its deal legs' trade numbers in grey, shortened
 *  to the part the desk goes by: one per leg, in line with the leg in the Deal cell. The full numbers are in the
 *  hover text and the line under the grid. The cell is still where the linkage number is typed. */
function tradeInLinkage(col, m, todo) {
  const legs = m.deals.map((d) => (d.trade_number || '').trim());
  if (!legs.some(Boolean)) return cell(col, `mono ${todo ? 'todo' : ''}`, ph('linkage'));
  const tip = ['No linkage number yet (type it here). Click a trade # and press Ctrl C to copy it in full:',
    ...m.deals.filter((d) => (d.trade_number || '').trim()).map((d) => `${d.trade_number}  ${legWord(d)}`)].join('\n');
  return cell(col, `mono tn ${todo ? 'todo' : ''} ${legs.length > 1 ? 'stack' : ''}`,
    legs.length > 1 ? legs.map((t) => h('div', { class: 't' }, shortTrade(t))) : shortTrade(legs[0]), tip);
}

const SHORT_MISSING = { 'Final inspection report': 'report', 'Actual bbl': 'actual', Linkage: 'linkage' };
const TINY_MISSING = { 'Final inspection report': 'rpt', 'Actual bbl': 'act', Linkage: 'link' };

function flagText(w) {
  if (w.code === 'tank_limit') {
    const tank = /^(\S+)/.exec(w.title)?.[1] || '';
    const hit = /,\s*([\d,]+)\s+(over|under)/i.exec(w.detail || '');
    if (tank && hit) return hit[2].toLowerCase() === 'over' ? `${tank} +${hit[1]} over` : `${tank} −${hit[1]} low`;
  }
  if (w.code === 'platts_spec' || w.code === 'platts_verify') return w.short || w.title;
  if (w.code === 'bostco_lockout') {
    if (/BD1/i.test(w.title)) return 'BD1 queue';
    if (/rail lockout/i.test(w.title)) return 'Rail lockout';
    if (/weekend rail/i.test(w.title)) return 'Weekend rail';
    if (/net working/i.test(w.title)) return 'Net ullage';
    if (/Predecessor/i.test(w.title)) return 'Pred overlap';
    if (/strip overlap/i.test(w.title)) return 'Strip lock';
    return w.title.slice(0, 18);
  }
  if (w.code === 'bostco_tsa') {
    if (/H2S.*> 100/i.test(w.title)) return 'H2S >100!';
    if (/H2S/i.test(w.title)) return 'H2S >10 ppm';
    if (/Rail storage/i.test(w.title)) return 'Rail >3d';
    if (/response lag|Unanswered/i.test(w.title)) return 'Notice lag';
    return w.title.slice(0, 18);
  }
  if (w.code === 'unbalanced') return `≠ ${fmtNum(w.gap_bbl)}`; // how many barrels apart the two sides are
  if (w.code === 'unallocated') return 'No tank';
  if (w.code === 'paperwork') { // the column is headed "To do", so the chip only names what is missing
    const miss = w.missing || [];
    return miss.length === 1 ? (SHORT_MISSING[miss[0]] || miss[0]) : miss.map((x) => TINY_MISSING[x] || x).join(', ');
  }
  return w.title;
}

export function flagsCell(col, m) {
  const order = { danger: 0, warning: 1, info: 2 };
  const ws = [...m.warnings].sort((a, b) => order[a.severity] - order[b.severity]);
  const tip = [...ws.map((w) => `${w.title}: ${w.detail}`), m.doc_count ? `Documents: ${m.doc_types.join(', ')}` : null].filter(Boolean).join('\n');
  return cell(col, 'flags', [
    ws.map((w) => h('button', { class: `status ${w.severity}`, title: w.detail,
      onclick: (event) => {
        event.stopPropagation();
        const key = w.code === 'paperwork'
          ? ({ Linkage: 'linkage', 'Actual bbl': 'actuals' })[w.missing?.[0]] || 'report' : w.code;
        document.dispatchEvent(new CustomEvent('open-movement', { detail: {
          movementId: m.id, target: { key, tankId: w.tank_id, rule: w.rule },
        } }));
      } }, flagText(w))),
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

/** Single filled cell for one value, or stacked colour bands when a movement has several locations / inspectors. */
function fillStackCell(col, items, classFor) {
  if (!items.length) return cell(col, '', '');
  if (items.length === 1) return cell(col, `fill ${classFor(items[0])}`, items[0], items[0]);
  return cell(col, 'fill-stack',
    items.map((v) => h('div', { class: `t fill-item ${classFor(v)}` }, v)),
    items.join('\n'));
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
          title: `Open ${m.move_code} — deal legs, documents, checklist\nDrag up or down to change its place in the day`,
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
      case 'description': {
        // a description typed on several lines (Alt Enter) shows them one above the other, like the deal legs;
        // deal indicators (Platts, A/V/F sliders) sit pinned to the far right edge of the Movement column.
        const inds = moveIndicators(m);
        const textNode = lines.length > 1
          ? h('div', { class: 'desc-lines' }, lines.map((s) => h('div', { class: 't' }, s)))
          : h('span', { class: 't' }, lines[0] || ph('describe the movement'));
        const indTip = moveIndicatorText(m);
        return cell(col, `desc ${lines.length > 1 ? 'multi' : ''}`,
          inds ? [textNode, inds] : textNode,
          [lines.join('\n'), m.window_start ? `Window ${fmtWindow(m.window_start, m.window_end)}` : null, indTip].filter(Boolean).join('\n'));
      }
      case 'deal': return dealCell(col, m);
      // the sheet colours the transport cell by movement type; yellow still wins while it is to be filled in
      case 'transport': return cell(col, open.transport ? 'todo' : type, m.transport || ph('TBN'), m.transport);
      case 'location': return fillStackCell(col, locationList(m.location), locClass);
      case 't4_number': { // several T4 numbers (one per tank, barge or grade) show one above the other
        const numbers = t4List(m.t4_number);
        return cell(col, `mono ${open.t4 ? 'todo' : ''} ${numbers.length > 1 ? 'stack' : ''}`,
          numbers.length > 1 ? numbers.map((n) => h('div', { class: 't' }, shortT4(n)))
            : numbers[0] ? shortT4(numbers[0]) : ph('T4 #'),
          numbers.join('\n'));
      }
      case 'linkage': { // several numbers (one per grade, or for product in transit) show one above the other
        const numbers = linkageList(m.linkage);
        if (!numbers.length) return tradeInLinkage(col, m, open.linkage);
        return cell(col, `mono ${open.linkage ? 'todo' : numbers.length ? 'lk-done' : ''} ${numbers.length > 1 ? 'stack' : ''}`,
          numbers.length > 1 ? numbers.map((n) => h('div', { class: 't' }, n)) : numbers[0] || ph('linkage'), numbers.join('\n'));
      }
      case 'inspector': return fillStackCell(col, inspectorList(m.inspector), inspClass);
      case 'flags': return flagsCell(col, m);
      default: return tankCell(col, m, tankNo++, nTanks);
    }
  });
  return h('tr', { class: `${m.move_date < today ? 'past' : ''} ${m.is_potential ? 'tentative' : ''}`, dataset: { id: m.id, date: m.move_date } }, cells);
}

function dayRow(date, count, touched) {
  const today = state.board.today;
  const rel = relDay(date, today);
  const bal = state.board.eod?.[date];
  const tanks = state.meta.tanks;
  const me = state.board.month_ends?.[date.slice(0, 7)];
  // When a month's last calendar day has BOSTCO ending gauges entered, show the pre-gauge book balance
  // on this day's heading row so the Month End row immediately below clearly displays the physical gauges.
  const showBookBeforeGauge = !!(me && me.end_date === date && me.has_gauges && me.tanks_list?.some((x) => x.book_bbl != null));
  return h('tr', { class: `day-row ${date === today ? 'today' : date < today ? 'past' : 'future'}`, dataset: { date } },
    h('td', { colspan: LEFT_COLS },
      h('div', { class: 'day-head' },
        h('span', { class: 'day-name' }, fmtDay(date)),
        rel ? h('span', { class: `rel-tag ${rel.toLowerCase()}` }, rel) : null,
        h('span', { class: 'day-count' }, count ? `${count} movement${count === 1 ? '' : 's'}` : 'No movements'),
        h('button', {
          class: 'day-add', title: `Add a movement on ${fmtDay(date)}`,
          onclick: (e) => { e.currentTarget.blur(); hooks.add(date); },
        }, '+ Add row'),
        bal ? h('span', { class: 'eod-label' },
          showBookBeforeGauge ? 'Book closing · pre-gauge' : (date > today ? 'Closing balance · projected' : 'Closing balance')) : null)),
    tanks.map((t, i) => {
      const b = bal?.[t.id];
      const meTank = showBookBeforeGauge ? me.tanks?.[t.id] : null;
      const val = (showBookBeforeGauge && meTank?.book_bbl != null) ? meTank.book_bbl : b?.bbl;
      const st = showBookBeforeGauge && meTank?.book_bbl != null
        ? (val > t.gross_safe_fill + 1e-6 ? 'danger' : val < t.min_circ - 1e-6 ? 'warning' : '')
        : (b?.state || '');
      return h('td', {
        // balances that moved that day stand out
        class: `num tank eod ${tankEdge(i, tanks.length)} ${st} ${touched?.has(t.id) ? 'changed' : ''}`,
        title: val != null ? `${t.id} ${showBookBeforeGauge ? 'book balance before gauge on' : 'end of'} ${fmtDay(date)}: ${fmtNum(val, 2)} bbl` +
          (st === 'danger' ? `\n${fmtNum(val - t.gross_safe_fill)} over gross safe fill ${fmtNum(t.gross_safe_fill)}`
            : st === 'warning' ? `\n${fmtNum(t.min_circ - val)} under min circulation ${fmtNum(t.min_circ)}`
            : `\nRoom to safe fill: ${fmtNum(t.gross_safe_fill - val)}`) : null,
      }, val != null ? fmtNum(val) : '');
    }),
    h('td', {}));
}

// ---------------------------------------------------------------- month-end row

function lastDayOfMonth(ym) {
  const [y, m] = ym.split('-').map(Number);
  const d = new Date(y, m, 0);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function monthEndFallback(ym) {
  const tanks = state.meta.tanks;
  return {
    month: ym,
    end_date: lastDayOfMonth(ym),
    reconciled: false,
    lsfo_linkage: null,
    hsfo_linkage: null,
    notes: null,
    tanks: {},
    tanks_list: [],
    gauged_count: 0,
    total_tanks: tanks.length,
    has_gauges: false,
    lsfo_variance_bbl: null,
    hsfo_variance_bbl: null,
    net_variance_bbl: null,
    doc_count: 0,
    doc_types: [],
    documents: [],
  };
}

function editMonthEndLinkages(td, ym) {
  if (meEditing || isEditing()) return;
  const me = state.board.month_ends?.[ym] || monthEndFallback(ym);
  const oldLs = me.lsfo_linkage || '';
  const oldHs = me.hsfo_linkage || '';

  const lsInput = h('input', { type: 'text', class: 'mono', placeholder: 'e.g. 048845FUO', value: oldLs });
  const hsInput = h('input', { type: 'text', class: 'mono', placeholder: 'e.g. 048846FUO', value: oldHs });
  const saveBtn = h('button', { type: 'button', class: 'btn xs primary' }, 'Save');
  const box = h('div', { class: 'me-lk-editor', onclick: (e) => e.stopPropagation() },
    h('div', { class: 'me-lk-row' },
      h('span', { class: 'grade-tag grade-LSFO' }, 'LSFO'),
      lsInput),
    h('div', { class: 'me-lk-row' },
      h('span', { class: 'grade-tag grade-HSFO' }, 'HSFO'),
      hsInput),
    h('div', { class: 'me-lk-foot' },
      h('span', { class: 'small muted' }, 'Adjustment linkages'),
      saveBtn));

  td.classList.add('cell-editing');
  td.append(box);
  meEditing = true;
  let closed = false;
  let busy = false;

  const close = () => {
    if (closed) return;
    closed = true;
    box.remove();
    td.classList.remove('cell-editing');
    meEditing = false;
    if (pending) renderSheet(last);
  };

  const finish = async (save) => {
    if (closed || busy) return;
    if (save) {
      const nextLs = linkageList(lsInput.value).join(' / ');
      const nextHs = linkageList(hsInput.value).join(' / ');
      if (nextLs !== oldLs || nextHs !== oldHs) {
        busy = true;
        try {
          await put(`/month-ends/${ym}`, {
            lsfo_linkage: nextLs || null,
            hsfo_linkage: nextHs || null,
          });
          pushUndo(`Month-end linkages (${fmtMonthShort(ym)})`, () =>
            put(`/month-ends/${ym}`, { lsfo_linkage: oldLs || null, hsfo_linkage: oldHs || null }));
          await refreshBoard();
          await reloadMonthEndIfOpen(ym);
          toast(`Saved ${fmtMonthShort(ym)} adjustment linkages`);
        } catch (err) {
          toast(err.message, { kind: 'error' });
          busy = false;
          return;
        }
        busy = false;
      }
    }
    close();
  };

  saveBtn.onclick = () => finish(true);
  for (const inp of [lsInput, hsInput]) {
    inp.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        e.preventDefault(); e.stopPropagation();
        finish(false);
      } else if (e.key === 'Enter') {
        e.preventDefault(); e.stopPropagation();
        finish(true);
      }
    });
  }
  box.addEventListener('focusout', () => {
    setTimeout(() => {
      if (!closed && !box.contains(document.activeElement)) finish(true);
    }, 0);
  });

  lsInput.focus();
  lsInput.select();
}

function editMonthEndTank(td, ym, tankId) {
  if (meEditing || isEditing()) return;
  const me = state.board.month_ends?.[ym] || monthEndFallback(ym);
  const info = me.tanks?.[tankId];
  const oldVal = info?.gauged_bbl ?? null;
  const input = h('input', {
    type: 'text',
    class: 'cell-editor num',
    placeholder: info?.book_bbl != null ? fmtNum(info.book_bbl, 2) : 'bbl',
    value: oldVal != null ? String(oldVal) : '',
  });
  td.classList.add('cell-editing');
  td.append(input);
  meEditing = true;
  let closed = false;
  let busy = false;

  const close = () => {
    if (closed) return;
    closed = true;
    input.remove();
    td.classList.remove('cell-editing');
    meEditing = false;
    if (pending) renderSheet(last);
  };

  const openSiblingTank = (step) => {
    const tanks = state.meta.tanks.map((t) => t.id);
    const nextTank = tanks[tanks.indexOf(tankId) + step];
    if (!nextTank) return;
    const nextTd = host.querySelector(`tr.month-end-row[data-month="${ym}"] td.me-tank[data-tank="${CSS.escape(nextTank)}"]`);
    if (nextTd) editMonthEndTank(nextTd, ym, nextTank);
  };

  const finish = async (save, tabStep = 0, fromBlur = false) => {
    if (closed || busy) return;
    if (save) {
      const parsed = parseNumber(input.value);
      if (Number.isNaN(parsed)) {
        toast(`"${input.value}" is not a number — enter barrels, e.g. 26388.12 or 26.4k`, { kind: 'error' });
        if (!fromBlur && input.isConnected) { input.focus(); return; }
        close();
        return;
      }
      const changed = (parsed == null ? null : Number(parsed)) !== (oldVal == null ? null : Number(oldVal));
      if (changed) {
        busy = true;
        try {
          await post(`/month-ends/${ym}/gauges`, {
            partial: true,
            entries: [{ tank_id: tankId, gauged_bbl: parsed }],
          });
          pushUndo(`BOSTCO gauge ${tankId} (${fmtMonthShort(ym)})`, () =>
            post(`/month-ends/${ym}/gauges`, {
              partial: true,
              entries: [{ tank_id: tankId, gauged_bbl: oldVal }],
            }));
          await refreshBoard();
          await reloadMonthEndIfOpen(ym);
          toast(parsed == null
            ? `Cleared ${tankId} BOSTCO gauge for ${fmtMonthShort(ym)}`
            : `Saved ${tankId} BOSTCO gauge: ${fmtNum(parsed, 2)} bbl`);
        } catch (err) {
          toast(err.message, { kind: 'error' });
          busy = false;
          if (!fromBlur && input.isConnected) { input.focus(); return; }
          close();
          return;
        }
        busy = false;
      }
    }
    close();
    if (tabStep) openSiblingTank(tabStep);
  };

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      e.preventDefault(); e.stopPropagation();
      finish(false);
    } else if (e.key === 'Tab') {
      e.preventDefault(); e.stopPropagation();
      finish(true, e.shiftKey ? -1 : 1);
    } else if (e.key === 'Enter') {
      e.preventDefault(); e.stopPropagation();
      finish(true);
    }
  });
  input.addEventListener('blur', () => setTimeout(() => finish(true, 0, true), 0));
  input.focus();
  input.select();
}

function monthEndRow(ym) {
  const me = state.board.month_ends?.[ym] || monthEndFallback(ym);
  const today = state.board.today;
  const tanks = state.meta.tanks;
  const isPast = me.end_date <= today;
  const openMe = () => hooks.openMonthEnd?.(ym);

  const stageLabel = me.reconciled
    ? 'Reconciled'
    : me.has_gauges
      ? (me.gauged_count === me.total_tanks ? 'Gauged' : `${me.gauged_count}/${me.total_tanks} gauged`)
      : isPast ? 'Needs gauge' : 'Projected';
  const stageCls = me.reconciled
    ? 'me-st-reconciled'
    : me.has_gauges
      ? 'me-st-gauged'
      : isPast ? 'me-st-open' : 'me-st-proj';

  const noteSnippet = (me.notes || '').split('\n').map((s) => s.trim()).filter(Boolean)[0] || '';
  const varPill = me.has_gauges && me.net_variance_bbl != null
    ? h('span', {
        class: `me-var-tag ${Math.abs(me.net_variance_bbl) < 0.5 ? 'even' : me.net_variance_bbl < 0 ? 'neg' : 'pos'}`,
        title: `Net BOSTCO gain / loss vs book across gauged tanks: ${fmtSigned(me.net_variance_bbl, 2)} bbl`,
      }, `Net ${fmtSigned(me.net_variance_bbl)}`)
    : null;

  const docSummary = me.doc_count
    ? h('span', { class: 'me-doc-summary', title: me.documents.map((d) => `${d.doc_type}: ${d.filename}`).join('\n') },
        `📎 ${me.doc_count} file${me.doc_count > 1 ? 's' : ''}`,
        me.doc_types?.length ? h('span', { class: 'me-doc-types' }, ` · ${me.doc_types.join(', ')}`) : null)
    : h('span', { class: 'me-doc-empty' }, 'Drop paperwork here');

  const lsLk = me.lsfo_linkage || '';
  const hsLk = me.hsfo_linkage || '';
  const hasLk = !!(lsLk || hsLk);
  const lkLines = [];
  if (lsLk) lkLines.push(h('div', { class: 'me-lk-line' }, h('span', { class: 'me-lk-tag ls' }, 'LS'), h('span', { class: 't' }, lsLk)));
  if (hsLk) lkLines.push(h('div', { class: 'me-lk-line' }, h('span', { class: 'me-lk-tag hs' }, 'HS'), h('span', { class: 't' }, hsLk)));
  const lkTip = [
    `${fmtMonthShort(ym)} adjustment linkages`,
    `LSFO: ${lsLk || '—'}${me.lsfo_variance_bbl != null ? ` (var ${fmtSigned(me.lsfo_variance_bbl, 2)} bbl)` : ''}`,
    `HSFO: ${hsLk || '—'}${me.hsfo_variance_bbl != null ? ` (var ${fmtSigned(me.hsfo_variance_bbl, 2)} bbl)` : ''}`,
    'Click to edit LSFO & HSFO linkage numbers',
  ].join('\n');

  const gradeVarLines = [];
  if (me.lsfo_variance_bbl != null) {
    gradeVarLines.push(h('div', { class: `me-gv-line ${me.lsfo_variance_bbl < 0 ? 'neg' : 'pos'}` },
      h('span', { class: 'me-lk-tag ls' }, 'LS'), fmtSigned(me.lsfo_variance_bbl)));
  }
  if (me.hsfo_variance_bbl != null) {
    gradeVarLines.push(h('div', { class: `me-gv-line ${me.hsfo_variance_bbl < 0 ? 'neg' : 'pos'}` },
      h('span', { class: 'me-lk-tag hs' }, 'HS'), fmtSigned(me.hsfo_variance_bbl)));
  }

  const flagContent = [];
  if (me.reconciled) {
    flagContent.push(h('span', { class: 'status me-ok' }, '✓ Reconciled'));
  } else if (isPast && !me.has_gauges) {
    flagContent.push(h('span', { class: 'status warning' }, 'Enter gauges'));
  } else if (isPast && !me.doc_count) {
    flagContent.push(h('span', { class: 'status info' }, 'No docs'));
  }
  if (me.doc_count) {
    flagContent.push(h('span', { class: 'docs' }, `📎${me.doc_count}`));
  }

  const tr = h('tr', {
    class: `month-end-row ${me.reconciled ? 'is-reconciled' : ''} ${me.has_gauges ? 'has-gauges' : 'no-gauges'} ${isPast ? 'past' : 'future'} ${lkLines.length > 1 || gradeVarLines.length > 1 ? 'me-tall' : ''}`,
    dataset: { month: ym, date: me.end_date },
  },
    h('td', { class: 'me-rowhead' }, h('button', {
      title: `Open ${fmtMonthShort(ym)} Month-End Reconciliation — BOSTCO ending gauges, linkages & paperwork`,
      onclick: (e) => { e.stopPropagation(); e.currentTarget.blur(); openMe(); },
    }, '›')),
    h('td', { class: 'me-cell me-date', title: `Last calendar day of ${fmtMonthShort(ym)}: ${fmtDate(me.end_date, true)}`, onclick: openMe },
      h('div', { class: 'c' }, fmtDate(me.end_date))),
    h('td', { class: 'me-cell me-stage', onclick: openMe },
      h('div', { class: 'c' }, h('span', { class: `pill me-pill ${stageCls}` }, stageLabel))),
    h('td', { class: 'me-cell me-type', onclick: openMe },
      h('div', { class: 'c' }, 'Month End')),
    h('td', {
      class: 'me-cell me-label',
      title: [
        `BOSTCO Month-End Gauges & Reconciliation — ${fmtMonthShort(ym)} (${fmtDate(me.end_date, true)})`,
        me.has_gauges ? `${me.gauged_count}/${me.total_tanks} tanks gauged` : 'No BOSTCO ending gauges entered yet',
        me.net_variance_bbl != null ? `Net gain / loss vs book: ${fmtSigned(me.net_variance_bbl, 2)} bbl` : null,
        noteSnippet ? `Notes: ${noteSnippet}` : null,
        'Click to open gauges & paperwork drawer',
      ].filter(Boolean).join('\n'),
      onclick: openMe,
    },
      h('div', { class: 'c me-label-wrap' },
        h('span', { class: 'me-title' }, fmtMonthShort(ym)),
        varPill,
        !varPill && !noteSnippet ? h('span', { class: 'me-sub' }, 'BOSTCO gauges') : null,
        noteSnippet ? h('span', { class: 'me-note-snip' }, noteSnippet) : null)),
    h('td', { class: 'me-cell me-paperwork', colspan: 2, onclick: openMe },
      h('div', { class: 'c me-pw-wrap' },
        docSummary,
        h('button', {
          class: 'me-open-btn',
          title: `Edit BOSTCO gauges, adjustment linkages & paperwork for ${fmtMonthShort(ym)}`,
          onclick: (e) => { e.stopPropagation(); e.currentTarget.blur(); openMe(); },
        }, me.has_gauges ? 'Reconcile ›' : 'Enter gauges ›'))),
    h('td', { class: 'me-cell fill loc-bostco me-loc', onclick: openMe },
      h('div', { class: 'c' }, 'BOSTCO')),
    h('td', {
      class: `me-cell mono me-gvar ${gradeVarLines.length > 1 ? 'stack' : ''}`,
      title: gradeVarLines.length
        ? [
            me.lsfo_variance_bbl != null ? `LSFO gain / loss: ${fmtSigned(me.lsfo_variance_bbl, 2)} bbl` : null,
            me.hsfo_variance_bbl != null ? `HSFO gain / loss: ${fmtSigned(me.hsfo_variance_bbl, 2)} bbl` : null,
          ].filter(Boolean).join('\n')
        : 'LSFO / HSFO gain-loss variance appears here once gauges are entered',
      onclick: openMe,
    }, h('div', { class: 'c' }, gradeVarLines.length ? gradeVarLines : null)),
    h('td', {
      class: `me-cell mono me-linkage ${hasLk ? 'me-lk-filled' : ''} ${lkLines.length > 1 ? 'stack' : ''}`,
      title: lkTip,
      onclick: (e) => {
        e.stopPropagation();
        editMonthEndLinkages(e.currentTarget, ym);
      },
    }, h('div', { class: 'c' }, hasLk ? lkLines : h('span', { class: 'ph' }, 'LS / HS link'))),
    h('td', { class: 'me-cell me-insp', onclick: openMe }, h('div', { class: 'c' }, null)),
    tanks.map((t, i) => {
      const info = me.tanks?.[t.id];
      const gauged = info?.gauged_bbl != null;
      const val = gauged ? info.gauged_bbl : info?.book_bbl;
      const st = info?.state || '';
      const tipLines = [
        `${t.id} · ${fmtMonthShort(ym)} Month End (${fmtDate(me.end_date, true)})`,
        gauged
          ? `BOSTCO ending gauge: ${fmtNum(info.gauged_bbl, 2)} bbl`
          : 'No BOSTCO ending gauge entered yet',
        info?.book_bbl != null
          ? `${gauged ? 'Book before gauge' : 'Book / projected EOD'}: ${fmtNum(info.book_bbl, 2)} bbl`
          : (gauged ? 'Opening baseline gauge' : null),
        info?.variance_bbl != null ? `Gain / loss: ${fmtSigned(info.variance_bbl, 2)} bbl` : null,
        info?.gauge_notes ? `Note: ${info.gauge_notes}` : null,
        'Click to type BOSTCO ending gauge in place',
      ].filter(Boolean);
      const td = h('td', {
        class: `num tank me-tank ${tankEdge(i, tanks.length)} ${gauged ? 'me-gauged' : 'me-unentered'} ${st}`,
        dataset: { month: ym, tank: t.id },
        title: tipLines.join('\n'),
        onclick: (e) => {
          e.stopPropagation();
          editMonthEndTank(e.currentTarget, ym, t.id);
        },
      }, h('div', { class: 'c' }, val != null ? fmtNum(val) : '—'));
      return td;
    }),
    h('td', {
      class: 'me-cell me-flags',
      title: [
        me.reconciled ? 'Reconciled' : 'Not yet marked reconciled',
        me.doc_count ? `Paperwork: ${me.documents.map((d) => d.filename).join(', ')}` : 'No reconciliation paperwork attached yet',
      ].join('\n'),
      onclick: openMe,
    }, h('div', { class: 'c' }, flagContent)));

  // Drag-and-drop reconciliation paperwork directly onto the Month End row!
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
  tr.addEventListener('dragover', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.stopPropagation();
    tr.classList.add('me-drop-over');
  });
  tr.addEventListener('dragleave', (e) => {
    if (!tr.contains(e.relatedTarget)) tr.classList.remove('me-drop-over');
  });
  tr.addEventListener('drop', async (e) => {
    tr.classList.remove('me-drop-over');
    const files = [...(e.dataTransfer?.files || [])];
    if (!files.length) return;
    e.preventDefault();
    e.stopPropagation();
    try {
      const r = await upload(files, { monthEnd: ym });
      toast(`${fmtMonthShort(ym)} Month End: ${summarizeUpload(r.results)}`, {
        kind: r.results.some((x) => x.status === 'duplicate') ? 'warn' : '',
      });
      await refreshBoard();
      await reloadMonthEndIfOpen(ym);
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  });

  return tr;
}

function monthEndMatchesSearch(ym, me, terms) {
  const parts = [
    'month end', 'month-end', 'bostco', 'gauge', 'gauges', 'reconciliation',
    ym, me.end_date, fmtMonthShort(ym), me.lsfo_linkage, me.hsfo_linkage, me.notes,
    ...(me.documents || []).flatMap((d) => [d.filename, d.doc_type]),
  ];
  const hay = parts.filter(Boolean).join(' ').toLowerCase();
  return terms.every((t) => hay.includes(t));
}

// ---------------------------------------------------------------- the table

/** view = { rows, withToday, activeTank, showMonthEnds, from, to, searchTerms, empty } */
export function renderSheet(view) {
  last = view;
  rowIds = view.rows.map((m) => m.id);
  if (isEditing() || meEditing || dragging) { pending = true; return; } // never redraw the table under an open cell or a drag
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

  // Decide which months get a Month End line right after their last calendar day.
  const monthEndSet = new Set();
  const boardMes = state.board.month_ends || {};
  if (view.showMonthEnds) {
    for (const g of groups) monthEndSet.add(g.date.slice(0, 7));
    for (const [ym, me] of Object.entries(boardMes)) {
      if (!(me.has_gauges || me.doc_count > 0 || me.notes || me.reconciled || me.lsfo_linkage || me.hsfo_linkage)) continue;
      if (view.from && me.end_date < view.from) continue;
      if (view.to && me.end_date > view.to) continue;
      monthEndSet.add(ym);
    }
  } else if (view.searchTerms?.length) {
    for (const [ym, me] of Object.entries(boardMes)) {
      if (monthEndMatchesSearch(ym, me, view.searchTerms)) monthEndSet.add(ym);
    }
  }

  if (!groups.length && !monthEndSet.size) {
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

  // Weave day groups and Month End rows chronologically, placing each Month End line right after the last day of its month.
  const groupsByMonth = new Map();
  for (const g of groups) {
    const ym = g.date.slice(0, 7);
    if (!groupsByMonth.has(ym)) groupsByMonth.set(ym, []);
    groupsByMonth.get(ym).push(g);
  }
  const allMonths = [...new Set([...groupsByMonth.keys(), ...monthEndSet])].sort();
  const bodyRows = [];
  for (const ym of allMonths) {
    for (const g of groupsByMonth.get(ym) || []) {
      bodyRows.push(dayRow(g.date, g.moves.length, touched[g.date]));
      for (const m of g.moves) bodyRows.push(moveRow(m, today));
    }
    if (monthEndSet.has(ym)) {
      bodyRows.push(monthEndRow(ym));
    }
  }

  const body = h('tbody', {}, bodyRows);
  const colgroup = h('colgroup', {}, cols.map((c) => h('col', { class: c.cls || 'c-open' })));
  setChildren(host, h('table', { class: 'grid sheet', 'aria-label': 'Movement schedule and closing balances' }, colgroup, head, body));
  if (!state.board.movements.length && view.withToday) {
    host.append(h('div', { class: 'first-movement' },
      h('div', {},
        h('h3', {}, 'No movements scheduled'),
        h('p', {}, 'Start a row for today or drop a deal recap here to review it.'),
        h('button', { class: 'btn primary', onclick: () => hooks.add(today) }, '+ Add movement'),
        h('button', { class: 'btn', onclick: () => document.getElementById('btn-read').click() }, 'Read email / PDF'))));
  }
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
  if (col.key === 'description') {
    const desc = (m.description || '').replace(/\n/g, ' ⏎ ') || 'empty';
    const inds = moveIndicatorText(m);
    return inds ? `${desc}  ·  ${inds}` : desc;
  }
  if (col.key === 'flags') return m.warnings.map((w) => w.detail).join(' · ') || 'nothing to do';
  if (col.key === 'move_date') return fmtDay(m.move_date);
  if (col.key === 'linkage' && !linkageList(m.linkage).length) { // no linkage yet: the trade numbers, in full
    const trades = m.deals.filter((d) => (d.trade_number || '').trim()).map((d) => `${d.trade_number} (${legWord(d)})`);
    return trades.length ? `no linkage yet — trade # ${trades.join(', ')}` : 'empty';
  }
  return (m[col.key] || '').replace(/\n/g, ' ⏎ ') || 'empty';
}

/** What Ctrl+C takes from a cell: the whole value, not the short form the board shows. In the T4 # or Linkage
 *  cell that is the number on the line that was clicked (or a trade number in full, while there is no linkage yet),
 *  or every number in the cell, one per line, when no one line was clicked. */
function copyValue(m, col, td, line) {
  if (col.key === 'location' || col.key === 'inspector') {
    const items = col.list(m[col.key]);
    return items[line] || items.join(' / ');
  }
  if (col.key === 't4_number') {
    const numbers = t4List(m.t4_number);
    return numbers[line] || numbers.join('\n');
  }
  if (col.key === 'linkage') {
    const numbers = linkageList(m.linkage);
    const list = numbers.length ? numbers : m.deals.map((d) => (d.trade_number || '').trim());
    return list[line] || [...new Set(list.filter(Boolean))].join('\n');
  }
  if (col.kind === 'tank') {
    const legs = m.tank_legs.filter((l) => l.tank_id === col.tank);
    return legs.length ? String(Math.round(legs.reduce((s, l) => s + l.effective_bbl, 0) * 100) / 100) : '';
  }
  if (col.key === 'deal') return dealText(m, '\n');
  if (col.key === 'flags') return m.warnings.map((w) => w.detail).join('\n');
  if (col.kind === 'text') return m[col.key] || '';
  return td.querySelector('.c').innerText.trim(); // date, stage, type, location, inspector: as shown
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
    const shortcut = (key, label) => h('span', {}, h('kbd', {}, key), label);
    setChildren(bar,
      h('span', { class: 'val muted shortcuts' },
        'Click a cell to edit', shortcut('Enter', 'Move down'), shortcut('Tab', 'Move across'),
        shortcut('Esc', 'Cancel'), shortcut('N', 'New movement'), shortcut('?', 'All shortcuts')),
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
