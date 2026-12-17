// One tank in detail (opened from Tank Projection): what is in it and how full, the specs on its certificates,
// and everything that has gone through it — movements, gauges and COA samples on one timeline.
import { get } from './api.js';
import { state } from './state.js';
import { h, svg, setChildren, fmtNum, fmtSigned, fmtDate, fmtDay, dow, addDays, iso, parseISO, toast, niceTicks, shortT4, sentenceCase, stageName, hasLocation, locationList, inspectorList } from './util.js';
import { typeClass, locClass, inspClass } from './colorkey.js';
import { openDoc, copyDoc } from './drawer.js';
import { coaDialog, ago, freshness, SPEC_PRIORITY, parseTempSpec, isTempSpecLabel } from './coas.js';

const RANGES = [
  { key: 'near', label: '3w back · 30d ahead', back: 21, fwd: 30 },
  { key: 'wide', label: '90d back · 45d ahead', back: 90, fwd: 45 },
  { key: 'all', label: 'Everything' },
];
const COLS = 10;
let host = null;
let hooks = null;   // { shown(open) } from projection.js
let tankId = null;
let trace = null;   // { month, date } only when looking at a reconciliation
let d = null;       // { proj, coas, rows } for the open tank
let range = 'near';
let seq = 0;

export function initTankDetail(el, callbacks) {
  host = el;
  hooks = callbacks;
}

export const openTankId = () => tankId;
export const openTankContext = () => trace ? { ...trace } : {};

export async function openTank(id, context = {}) {
  const date = context?.date;
  const month = context?.month || date?.slice(0, 7);
  const next = /^\d{4}-\d\d-\d\d$/.test(date) && date.slice(0, 7) === month && iso(parseISO(date)) === date
    ? { month, date, movementId: Number(context.movementId) || null } : null;
  const fresh = id !== tankId || trace?.date !== next?.date || trace?.movementId !== next?.movementId;
  tankId = id;
  trace = next;
  hooks.shown(true);
  if (fresh) { d = null; setChildren(host, h('div', { class: 'empty' }, `Loading ${id}…`)); }
  await reloadTank();
}

export function closeTank() {
  if (!tankId) return;
  tankId = null;
  trace = null;
  d = null;
  seq += 1;
  hooks.shown(false);
}

export async function reloadTank() {
  if (!tankId) return;
  const mine = ++seq;
  try {
    if (trace) {
      const { month, date } = trace;
      const first = `${month}-01`;
      const last = iso(new Date(+month.slice(0, 4), +month.slice(5, 7), 0));
      const q = new URLSearchParams({ start: addDays(first, -1), end: last, include_potential: true });
      const [proj, gauges, me] = await Promise.all([get(`/projection?${q}`), get('/gauges'), get(`/month-ends/${month}`)]);
      if (mine !== seq) return;
      const t = tank();
      if (!t) { closeTank(); return; }
      const scroll = host.querySelector('.tank-trace .scroll')?.scrollTop;
      setChildren(host, toolbar(t), tracePanel(t, first, date, proj, gauges, me));
      if (scroll != null) host.querySelector('.tank-trace .scroll').scrollTop = scroll;
      else host.querySelector('tr.trace-selected')?.scrollIntoView({ block: 'center' });
      return;
    }
    const gauges = await get('/gauges');
    if (mine !== seq) return;
    const today = state.board.today;
    const dates = [today, ...state.board.movements.map((m) => m.move_date), ...gauges.map((g) => g.gauge_date)].sort();
    // from the day before anything happened, so every balance has a day before it
    const q = new URLSearchParams({ start: addDays(dates[0], -1), end: addDays(dates[dates.length - 1], 14) });
    const [proj, coas] = await Promise.all([get(`/projection?${q}`), get('/coas')]);
    if (mine !== seq || !tankId) return;
    const keepScroll = d ? host.querySelector('.tank-history .scroll')?.scrollTop : null;
    d = { proj, coas };
    render(keepScroll);
  } catch (err) {
    if (mine !== seq) return;
    if (!d) setChildren(host, h('div', { class: 'empty' }, `Could not load ${tankId}. `,
      h('button', { class: 'btn', onclick: reloadTank }, 'Retry')));
    toast(err.message, { kind: 'error' });
  }
}

const tank = () => state.board.tanks.find((t) => t.id === tankId);
const limitState = (t, bal) => (bal > t.gross_safe_fill + 1e-6 ? 'danger' : bal < t.min_circ - 1e-6 ? 'warning' : '');
const specId = (s) => s.key || s.label;
const openMovement = (id, targetTank) => document.dispatchEvent(new CustomEvent('open-movement', {
  detail: targetTank ? { movementId: id, target: { key: 'actuals', tankId: targetTank } } : id,
}));
/** "A / B" as one line each, so two T4 or linkage numbers do not stretch the table sideways. */
const stack = (s) => (s || '').split(' / ').filter(Boolean).map((x) => h('div', {}, x));

/** Movements, gauges and certificate samples for this tank, oldest first, each with the balance after it. */
function history(t, certs) {
  const byDate = {};
  for (const m of state.board.movements) {
    const legs = m.tank_legs.filter((l) => l.tank_id === t.id);
    if (legs.length) (byDate[m.move_date] ||= []).push({ m, legs });
  }
  const eod = {};
  const rows = [];
  d.proj.days.forEach((day, i) => {
    let bal = i ? d.proj.days[i - 1].balances[t.id] : 0;
    for (const { m, legs } of byDate[day.date] || []) {
      const v = legs.reduce((s, l) => s + l.effective_bbl, 0);
      bal += v;
      rows.push({ kind: 'move', date: day.date, m, v, planned: legs.some((l) => !l.is_actual), bal });
    }
    const g = day.gauges?.[t.id];
    if (g) rows.push({ kind: 'gauge', date: day.date, g, bal: day.balances[t.id] });
    eod[day.date] = day.balances[t.id];
  });
  // A sample describes the tank as it stood at the end of its day (receipts "since" start the day after).
  for (const c of certs) rows.push({ kind: 'coa', date: c.sample_date, c, bal: eod[c.sample_date] ?? null });
  const order = { move: 0, gauge: 1, coa: 2 };
  return rows.map((r, i) => [r, i]).sort((a, b) => a[0].date.localeCompare(b[0].date) || order[a[0].kind] - order[b[0].kind] || a[1] - b[1]).map((x) => x[0]);
}

function render(keepScroll) {
  const t = tank();
  if (!t) { closeTank(); return; }
  const certs = d.coas.coas.filter((c) => c.tank_id === t.id); // newest sample first
  const latest = d.coas.tanks.find((x) => x.id === t.id)?.latest || null;
  d.rows = history(t, certs);
  d.certs = certs;
  setChildren(host,
    toolbar(t),
    h('div', { class: 'tank-top' }, volumeCard(t), chartCard(t), specsCard(t, certs, latest)),
    historyPanel(t, latest));
  drawChart();
  const scroller = host.querySelector('.tank-history .scroll');
  if (!scroller) return;
  if (keepScroll != null) { scroller.scrollTop = keepScroll; return; }
  const mark = scroller.querySelector('tr.today-row');
  if (mark) scroller.scrollTop = Math.max(0, mark.offsetTop - scroller.clientHeight * 0.55);
}

// ---------------------------------------------------------------- top bar

function toolbar(t) {
  return h('div', { class: 'toolbar' },
    h('button', { class: 'btn', title: 'Back to all tanks (Esc)', onclick: closeTank }, '← All tanks'),
    h('div', { class: 'group seg' }, state.board.tanks.map((x) => h('button', {
      class: `toggle-pill tank-pill ${x.id === t.id ? 'on' : ''}`,
      title: `${x.id} · ${x.grade} · ${fmtNum(x.current_bbl)} bbl${x.worst_breach ? (x.worst_breach.kind === 'danger' ? ' · over safe fill ahead' : ' · under min circulation ahead') : ''}`,
      onclick: () => openTank(x.id, openTankContext()),
    }, h('span', { class: `grade-dot grade-${x.grade}` }), x.id, x.worst_breach ? h('span', { class: `breach-dot ${x.worst_breach.kind}` }) : null))),
    h('div', { class: 'spacer' }),
    h('button', {
      class: 'btn',
      title: `Load Tank ${t.id} into Charybdis as a blend source or receiving tank`,
      onclick: () => document.dispatchEvent(new CustomEvent('open-charybdis', { detail: { kind: 'tank', tankId: t.id, onDate: trace?.date } })),
    }, 'Blend in Charybdis →'),
    trace ? h('button', { class: 'btn', onclick: () => openTank(t.id) }, 'Full tank history ›') : [
      h('span', { class: 'bar-label' }, 'Chart'), h('div', { class: 'group seg' }, RANGES.map((r) => h('button', {
        class: `toggle-pill ${range === r.key ? 'on' : ''}`,
        onclick: () => { range = r.key; render(host.querySelector('.tank-history .scroll')?.scrollTop); },
      }, r.label)))]);
}

// Trace the selected tank only. Within a day the board and projection use the
// same saved movement order; a physical gauge replaces book *after* all moves.
function tracePanel(t, first, date, proj, gauges, me) {
  const tid = t.id;
  const closing = me.tanks[tid];
  const opening = proj.days[0]; // requested the previous month's final day as well
  const priorGauge = gauges.filter((g) => g.tank_id === tid && g.gauge_date < first)
    .sort((a, b) => b.gauge_date.localeCompare(a.gauge_date))[0];
  const moves = new Map(state.board.movements.map((m) => [m.id, m]));
  const qty = (n) => n == null ? '—' : fmtNum(n, 2);
  const signed = (n) => n == null ? '—' : fmtSigned(n, 2);
  const presented = (field, legs) => {
    const known = legs.filter((l) => l[field] != null);
    if (!known.length) return '—';
    const total = signed(known.reduce((sum, l) => sum + l[field], 0));
    return known.length < legs.length ? `${total} (partial)` : total;
  };
  const rows = [];
  let movementCount = 0;
  let asOf;
  for (let i = 1; i < proj.days.length; i++) {
    const day = proj.days[i];
    const before = proj.days[i - 1].balances[tid];
    let running = before;
    for (const ref of day.moves) {
      const m = moves.get(ref.id);
      const legs = m?.tank_legs.filter((l) => l.tank_id === tid);
      if (!legs?.length) continue;
      movementCount++;
      const change = legs.reduce((sum, l) => sum + l.effective_bbl, 0);
      const actual = legs.filter((l) => l.actual_bbl != null).length;
      const status = actual === legs.length ? 'Actual' : actual ? 'Partial actuals' :
        legs.some((l) => l.planned_bbl != null) ? 'Planned' : 'No quantity';
      const previous = running;
      running += change;
      rows.push(h('tr', { class: trace.movementId === m.id ? 'trace-selected' : '', 'aria-current': trace.movementId === m.id ? 'true' : null },
        h('td', {}, fmtDate(day.date)), h('td', { class: 'desc' },
          h('button', {
            class: 'btn xs', title: `Open ${m.move_code} · ${tid} actuals`, onclick: () => openMovement(m.id, tid),
          }, [m.t4_number && shortT4(m.t4_number, ''), m.description?.split('\n')[0] || m.move_code].filter(Boolean).join(' · '))),
        h('td', {}, status, m.is_potential ? ' · Potential' : ''),
        h('td', { class: 'num' }, presented('planned_bbl', legs)), h('td', { class: 'num' }, presented('actual_bbl', legs)),
        h('td', { class: 'num' }, signed(change)), h('td', { class: 'num' }, qty(previous)), h('td', { class: 'num' }, qty(running))));
    }
    const gauge = day.gauges?.[tid];
    if (gauge) {
      // The month-end drawer distinguishes an opening gauge (no prior book)
      // from a gauge on a first day that also had movements. Use its result.
      const book = day.date === me.end_date ? closing.book_bbl : gauge.prior_book_bbl;
      rows.push(h('tr', { class: 'gauge-row' },
        h('td', {}, fmtDate(day.date)), h('td', {}, 'Physical gauge'),
        h('td', { colspan: 3 }, book == null ? 'Opening baseline' : 'End-of-day reset'),
        h('td', { class: 'num' }, signed(book == null ? null : gauge.gauged_bbl - book)),
        h('td', { class: 'num' }, qty(book)), h('td', { class: 'num' }, qty(gauge.gauged_bbl))));
    }
    if (day.date === date) {
      const book = day.date === me.end_date ? closing.book_bbl : gauge ? gauge.prior_book_bbl : day.balances[tid];
      asOf = { before, book, after: day.balances[tid] };
    }
  }
  const stats = (label, text) => h('div', {}, h('b', {}, `${label}: `), text);
  return h('section', { class: 'panel tank-history tank-trace' },
    h('h3', {}, `${trace.movementId ? 'Movement trace' : 'Month-end trace'} · ${tid} · ${me.month}`, h('span', { class: 'small muted' }, 'All volumes in bbl')),
    h('div', { class: 'scroll' },
      h('div', { class: 'note' },
        stats('Month opening', `${qty(opening.balances[tid])} book at ${fmtDate(opening.date, true)} EOD · ${priorGauge
          ? `opening gauge baseline ${qty(priorGauge.gauged_bbl)} on ${fmtDate(priorGauge.gauge_date, true)}`
          : 'missing opening gauge baseline; projection starts from zero before recorded activity'}`),
        stats(`As of ${fmtDate(date, true)}`, `Before day ${qty(asOf.before)} · after movements / before gauge ${qty(asOf.book)} · EOD ${qty(asOf.after)}`),
        stats(`Month-end reconciliation (${fmtDate(me.end_date, true)})`, `Book ${qty(closing.book_bbl)} · saved gauge ${qty(closing.gauged_bbl)} · variance ${signed(closing.variance_bbl)}${closing.gauged_bbl == null ? ' · no closing gauge entered' : closing.book_bbl == null ? ' · opening gauge only; no prior book' : ''}`)),
      h('p', { class: 'small muted' }, 'Actual replaces plan per tank leg. Missing actuals use plan in the book balance; potential movements are included. Select a movement to inspect its tank actuals.'),
      h('table', { class: 'grid tank-ledger' },
        h('thead', {}, h('tr', {}, ['Day', 'Movement / gauge', 'Basis', 'Signed plan', 'Signed actual', 'Book change', 'Before', 'After'].map((s, i) => h('th', { class: i >= 3 ? 'num' : '' }, s)))),
        h('tbody', {}, rows)),
      !movementCount ? h('div', { class: 'empty' }, `No movements for ${tid} this month.`) : null));
}

// ---------------------------------------------------------------- volume

function volumeCard(t) {
  const today = d.proj.today;
  const over = t.current_bbl > t.gross_safe_fill;
  const under = t.current_bbl < t.min_circ;
  const b = t.worst_breach;
  const days = t.lookahead_days ?? 14;
  const lastGauge = [...d.rows].reverse().find((r) => r.kind === 'gauge' && r.date <= today);
  const fact = (label, value, cls = '') => [h('dt', {}, label), h('dd', { class: cls }, value)];
  const when = b && (b.since === today ? 'today' : `from ${fmtDate(b.since)}`);
  return h('div', { class: `panel tank-vol ${b ? b.kind : ''}` },
    h('div', { class: 'tv-head' },
      h('span', { class: 'tv-name' }, t.id), h('span', { class: `grade-tag grade-${t.grade}` }, t.grade),
      h('span', { class: 'small muted' }, 'in the tank, end of today')),
    h('div', { class: 'tv-big' }, fmtNum(t.current_bbl), h('span', { class: 'unit' }, ' bbl'),
      h('span', { class: 'tv-pct' }, `${fmtNum(t.pct_net)}% of safe fill`)),
    h('div', { class: 'meter' },
      h('div', { class: `fill ${over ? 'danger' : under ? 'warn' : ''}`, style: { width: `${Math.max(0, Math.min(100, t.pct_net))}%` } }),
      h('div', { class: 'circ', style: { left: `${(t.min_circ / t.gross_safe_fill) * 100}%` } })),
    h('div', { class: `tv-outlook ${b ? b.kind : 'ok'}` }, b
      ? (b.kind === 'danger' ? `▲ Over gross safe fill by ${fmtNum(b.excess)} bbl ${when}` : `▼ Under min circulation by ${fmtNum(b.excess)} bbl ${when}`)
      : `✓ Within limits for the next ${days} days`),
    h('dl', { class: 'tv-facts' },
      fact('Room to safe fill', over ? `over by ${fmtNum(-t.ullage_bbl)}` : fmtNum(t.ullage_bbl), over ? 'neg' : ''),
      fact('Above min circulation', under ? `short by ${fmtNum(t.min_circ - t.current_bbl)}` : fmtNum(t.current_bbl - t.min_circ), under ? 'neg' : ''),
      fact('Gross safe fill', fmtNum(t.gross_safe_fill)),
      fact('Net safe fill', fmtNum(t.net_safe_fill)),
      fact('Min circulation', fmtNum(t.min_circ)),
      fact('In / out / strip per hr', `${fmtNum(t.rate_in) || '—'} / ${fmtNum(t.rate_out) || '—'} / ${fmtNum(t.rate_strip) || '—'}`),
      ...(t.nominal_shell_bbl ? (() => {
        const curMonth = today.slice(0, 7);
        let monthIn = 0;
        let xferIn = 0;
        for (const m of state.board.movements || []) {
          if (!hasLocation(m, 'BOSTCO') || (m.move_date || '').slice(0, 7) !== curMonth) continue;
          const isXfer = m.movement_type === 'TANK TRANSFER'
            || (m.tank_legs.some((l) => l.effective_bbl > 0) && m.tank_legs.some((l) => l.effective_bbl < 0));
          for (const l of m.tank_legs) {
            if (l.tank_id === t.id && l.effective_bbl > 0) {
              monthIn += l.effective_bbl;
              if (isXfer) xferIn += l.effective_bbl;
            }
          }
        }
        const pctTurn = (monthIn / t.nominal_shell_bbl) * 100;
        const excess = Math.max(0, monthIn - t.nominal_shell_bbl);
        return [
          fact(`1× Shell turn (${curMonth})`,
            excess > 0
              ? `${fmtNum(monthIn)} / ${fmtNum(t.nominal_shell_bbl)} (${pctTurn.toFixed(0)}% · +$${fmtNum(excess * 0.24)} excess)`
              : `${fmtNum(monthIn)} / ${fmtNum(t.nominal_shell_bbl)} (${pctTurn.toFixed(0)}%${xferIn > 0 ? `, incl. ${fmtNum(xferIn)} xfer` : ''})`,
            excess > 0 ? 'neg' : ''),
          ...(t.lease_end && t.lease_end !== 'Exited'
            ? fact('TSA lease / notice', `${t.lease_end}${t.notice_deadline ? ` (${t.notice_deadline})` : ''}`)
            : []),
        ];
      })() : []),
      fact(lastGauge ? `Gauged ${fmtDate(lastGauge.date)}` : 'Last gauge', lastGauge
        ? `${fmtNum(lastGauge.g.gauged_bbl)}${lastGauge.g.variance_bbl != null ? ` (${fmtSigned(lastGauge.g.variance_bbl)} vs book)` : ''}`
        : 'none')));
}

// ---------------------------------------------------------------- chart

function chartCard(t) {
  const color = t.grade === 'HSFO' ? '#0a8fc4' : '#d48a00';
  return h('div', { class: 'panel tank-chart-card' },
    h('div', { class: 'chart-legend' },
      h('b', {}, 'Volume'),
      h('span', {}, h('span', { class: 'sw', style: { background: color } }), 'end-of-day balance'),
      h('span', {}, h('span', { class: 'sw box', style: { background: '#fdecec', borderColor: '#eab5b5' } }), 'above gross safe fill'),
      h('span', {}, h('span', { class: 'sw box', style: { background: '#fff4dc', borderColor: '#e6cf9a' } }), 'below min circulation'),
      h('span', { class: 'muted' }, '○ gauge'),
      h('span', {}, h('span', { class: 'coa-mark' }, '◆'), ' COA sample')),
    h('div', { class: 'tank-chart' }),
    h('div', { class: 'chart-tip hidden' }));
}

export function redrawTankChart() {
  if (tankId && d?.rows) drawChart();
}

function drawChart() {
  const el = host.querySelector('.tank-chart');
  const tip = host.querySelector('.tank-chart-card .chart-tip');
  const t = tank();
  if (!el || !t) return;
  const today = d.proj.today;
  const r = RANGES.find((x) => x.key === range);
  const from = r.back == null ? null : addDays(today, -r.back);
  const to = r.back == null ? null : addDays(today, r.fwd);
  const days = d.proj.days.filter((x, i) => (from ? x.date >= from && x.date <= to : i > 0));
  const n = days.length;
  if (!n) { setChildren(el, h('div', { class: 'empty' }, 'Nothing in this period.')); return; }
  const W = Math.max(360, el.clientWidth);
  const H = Math.max(150, el.clientHeight);
  const M = { l: 56, r: 10, t: 14, b: 20 };
  const vals = days.map((x) => x.balances[t.id]);
  const lo = Math.min(0, ...vals);
  const hi = Math.max(t.gross_safe_fill * 1.12, ...vals.map((v) => v * 1.05));
  const x = (i) => M.l + (n <= 1 ? 0 : (i * (W - M.l - M.r)) / (n - 1));
  const y = (v) => M.t + (H - M.t - M.b) * (1 - (v - lo) / (hi - lo || 1));
  const x0 = M.l, x1 = W - M.r, yb = H - M.b;
  const yCap = y(t.gross_safe_fill), yMin = y(t.min_circ);
  const color = t.grade === 'HSFO' ? '#0a8fc4' : '#d48a00';
  const g = svg('svg', { class: 'tank-chart-svg', viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none' });

  g.append(svg('rect', { x: x0, y: M.t, width: x1 - x0, height: Math.max(0, yCap - M.t), fill: '#fdecec' }));
  g.append(svg('rect', { x: x0, y: yCap, width: x1 - x0, height: Math.max(0, yMin - yCap), fill: '#f1f8f3' }));
  g.append(svg('rect', { x: x0, y: yMin, width: x1 - x0, height: Math.max(0, yb - yMin), fill: '#fff4dc' }));
  for (const v of niceTicks(lo, hi, 4)) {
    g.append(svg('line', { x1: x0, x2: x1, y1: y(v), y2: y(v), stroke: '#dfe4ea', 'stroke-width': 1 }));
    g.append(svg('text', { x: x0 - 6, y: y(v) + 3, class: 'tick', 'text-anchor': 'end' }, fmtNum(v)));
  }
  g.append(svg('line', { x1: x0, x2: x1, y1: yCap, y2: yCap, stroke: '#c0262d', 'stroke-width': 1.2, 'stroke-dasharray': '5 3' }));
  g.append(svg('line', { x1: x0, x2: x1, y1: yMin, y2: yMin, stroke: '#a85d00', 'stroke-width': 1, 'stroke-dasharray': '2 3' }));
  const step = Math.max(1, Math.ceil(n / 10));
  days.forEach((day, i) => {
    if (i % step === 0 && x(i) < x1 - 30) g.append(svg('text', { x: x(i), y: H - 5, class: 'tick', 'text-anchor': i ? 'middle' : 'start' }, fmtDate(day.date)));
  });

  const ti = days.findIndex((day) => day.date === today);
  if (ti >= 0) {
    g.append(svg('line', { x1: x(ti), x2: x(ti), y1: M.t, y2: yb, class: 'today' }));
    const nearRight = x(ti) > W - 120;
    g.append(svg('text', { x: x(ti) + (nearRight ? -4 : 4), y: yb - 4, class: 'today-label', 'text-anchor': nearRight ? 'end' : 'start' },
      nearRight ? 'today' : 'today · planned →'));
  }

  // balance as a step line: it holds overnight and jumps on the day of a movement
  let path = `M${x(0).toFixed(1)},${y(vals[0]).toFixed(1)}`;
  for (let i = 1; i < n; i++) path += ` H${x(i).toFixed(1)} V${y(vals[i]).toFixed(1)}`;
  g.append(svg('defs', {},
    svg('clipPath', { id: 'tank-clip-over' }, svg('rect', { x: 0, y: 0, width: W, height: yCap })),
    svg('clipPath', { id: 'tank-clip-under' }, svg('rect', { x: 0, y: yMin, width: W, height: Math.max(0, H - yMin) }))));
  g.append(svg('path', { d: path, fill: 'none', stroke: color, 'stroke-width': 2.4, 'stroke-linejoin': 'round' }));
  g.append(svg('path', { d: path, fill: 'none', stroke: '#c0262d', 'stroke-width': 2.8, 'clip-path': 'url(#tank-clip-over)' }));
  g.append(svg('path', { d: path, fill: 'none', stroke: '#a85d00', 'stroke-width': 2.8, 'clip-path': 'url(#tank-clip-under)' }));
  days.forEach((day, i) => {
    if (day.gauges?.[t.id]) g.append(svg('circle', { cx: x(i), cy: y(vals[i]), r: 3.6, fill: '#fff', stroke: color, 'stroke-width': 2 }));
  });
  // certificate samples: where on the volume curve each set of specs was taken
  const sampled = new Map(d.certs.map((c) => [c.sample_date, c]));
  days.forEach((day, i) => {
    if (!sampled.has(day.date)) return;
    g.append(svg('line', { x1: x(i), x2: x(i), y1: M.t, y2: yb, class: 'coa-line' }));
    g.append(svg('text', { x: x(i), y: M.t - 3, class: 'coa-label', 'text-anchor': 'middle' }, '◆ COA'));
  });
  g.append(svg('text', { x: x1 - 4, y: Math.max(M.t + 10, yCap - 4), class: 'lim over', 'text-anchor': 'end' }, `Gross safe fill ${fmtNum(t.gross_safe_fill)}`));
  if (yb - yMin > 3) g.append(svg('text', { x: x1 - 4, y: yMin - 4, class: 'lim under', 'text-anchor': 'end' }, `Min circulation ${fmtNum(t.min_circ)}`));

  const movesOn = {};
  for (const row of d.rows) if (row.kind === 'move') (movesOn[row.date] ||= []).push(row);
  const hoverLine = svg('line', { y1: M.t, y2: yb, stroke: '#13263d', 'stroke-width': 1, opacity: 0 });
  const overlay = svg('rect', { x: x0, y: M.t, width: x1 - x0, height: yb - M.t, fill: 'transparent' });
  g.append(hoverLine, overlay);
  overlay.addEventListener('mousemove', (e) => {
    const rect = g.getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * W;
    const i = Math.max(0, Math.min(n - 1, Math.round(((px - M.l) / (W - M.l - M.r)) * (n - 1))));
    hoverLine.setAttribute('x1', x(i)); hoverLine.setAttribute('x2', x(i)); hoverLine.setAttribute('opacity', 0.35);
    const day = days[i];
    const v = vals[i];
    const st = limitState(t, v);
    const c = sampled.get(day.date);
    setChildren(tip,
      h('div', { class: 'tip-title' }, `${fmtDay(day.date)}${day.date > today ? ' (planned)' : ''}${day.gauges?.[t.id] ? ' · gauge' : ''}`),
      h('div', { class: 'r' }, h('span', {}, 'End of day'), h('b', {}, `${fmtNum(v)} bbl`)),
      h('div', { class: 'r' },
        h('span', {}, st === 'danger' ? 'Over safe fill by' : st === 'warning' ? 'Under min circ by' : 'Room to safe fill'),
        h('b', { class: st }, fmtNum(st === 'danger' ? v - t.gross_safe_fill : st === 'warning' ? t.min_circ - v : t.gross_safe_fill - v))),
      c ? h('div', { class: 'tip-moves' }, `◆ COA sampled${c.lab ? ` · ${c.lab}` : ''}${specLine(c) ? ` · ${specLine(c)}` : ''}`) : null,
      movesOn[day.date] ? h('div', { class: 'tip-moves' }, movesOn[day.date].slice(0, 5).map((row) => h('div', {},
        `${fmtSigned(row.v)}  ${row.m.t4_number ? `${shortT4(row.m.t4_number, '')} · ` : ''}${(row.m.description || row.m.move_code).split('\n')[0].slice(0, 52)}`))) : null);
    tip.classList.remove('hidden');
    const card = el.parentElement.getBoundingClientRect();
    tip.style.left = `${Math.max(4, Math.min(e.clientX - card.left + 14, card.width - 330))}px`;
    tip.style.top = `${rect.top - card.top + 8}px`;
  });
  overlay.addEventListener('mouseleave', () => { tip.classList.add('hidden'); hoverLine.setAttribute('opacity', 0); });
  setChildren(el, g);
}

// ---------------------------------------------------------------- specs

/** "S 0.47 wt% · API 11.7 · Flash point 208 °F 97.8 °C": the first few specs of a certificate, most important first. */
function specLine(c, count = 3) {
  const rank = (s) => { const i = SPEC_PRIORITY.indexOf(s.key); return i < 0 ? 100 : i; };
  const items = [...c.specs].sort((a, b) => rank(a) - rank(b)).slice(0, count);
  const nodes = [];
  items.forEach((s, idx) => {
    if (idx > 0) nodes.push(' · ');
    const tp = parseTempSpec(s.value, s.unit);
    if (tp) {
      nodes.push(`${s.label} ${tp.primaryValue} ${tp.primaryUnit}`, h('span', { class: 'temp-alt' }, tp.altText));
    } else {
      nodes.push(`${s.label} ${s.value}${s.unit ? ` ${s.unit}` : ''}`);
    }
  });
  return nodes;
}

function specsCard(t, certs, latest) {
  if (!latest) {
    return h('div', { class: 'panel tank-specs' },
      h('h3', {}, 'Specs'),
      h('div', { class: 'empty' },
        h('div', {}, `No certificate of analysis is filed for ${t.id} yet.`),
        h('button', {
          class: 'btn', style: { marginTop: '10px' },
          onclick: () => document.querySelector('#tabs button[data-view=coas]').click(),
        }, 'Go to the COAs tab to drop one')));
  }
  // one row per spec, one column per certificate (newest first), so a figure can be followed back in time
  const labels = new Map();
  for (const c of certs) for (const s of c.specs) if (!labels.has(specId(s))) labels.set(specId(s), s);
  const catalog = new Map(d.coas.catalog.map((c, i) => [c.key, i]));
  const rank = (s) => {
    const i = SPEC_PRIORITY.indexOf(s.key);
    return i >= 0 ? i : 100 + (catalog.get(s.key) ?? 900);
  };
  const specs = [...labels.values()].sort((a, b) => rank(a) - rank(b));
  const sulfur = latest.specs.find((s) => s.key === 'sulfur');
  return h('div', { class: 'panel tank-specs' },
    h('h3', {}, 'Specs',
      h('span', { class: 'small muted' }, certs.length > 1 ? `latest of ${certs.length} certificates` : 'from its certificate'),
      h('span', { class: 'right' },
        h('button', { class: 'btn xs primary', title: latest.filename, onclick: () => openDoc(latest.document_id) }, 'Open COA'),
        h('button', { class: 'btn xs', title: `Copy ${latest.filename} to clipboard — press Ctrl+V in Outlook to attach`, onclick: () => copyDoc(latest.document_id, latest.filename) }, 'Copy'),
        h('button', { class: 'btn xs', onclick: () => coaDialog(latest.document_id) }, 'Edit'))),
    h('div', { class: 'ts-lead' },
      sulfur ? h('div', { class: 'ts-hero', title: 'Sulfur on the latest certificate' },
        h('span', { class: 'k' }, 'Sulfur'), h('span', { class: 'v' }, sulfur.value), h('span', { class: 'u' }, sulfur.unit || '')) : null,
      h('div', { class: 'ts-meta' },
        h('div', {}, 'Sampled ', h('b', {}, fmtDate(latest.sample_date, true)), h('span', { class: 'muted' }, ` · ${ago(latest.age_days)}${latest.lab ? ` · ${latest.lab}` : ''}`)),
        h('div', {}, freshness(latest)))),
    h('div', { class: 'scroll' },
      h('table', { class: 'tank-spec-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Property'), certs.map((c, i) => h('th', {
          class: `num ${i === 0 ? 'latest' : ''}`, title: `${c.filename}\nClick to check or change this certificate`,
          onclick: () => coaDialog(c.document_id),
        }, fmtDate(c.sample_date, true), h('div', { class: 'lab' }, c.lab || (i === 0 ? 'latest' : '')))))),
        h('tbody', {}, specs.map((s) => {
          const isTempRow = isTempSpecLabel(s.key || s.label) || certs.some((c) => {
            const hit = c.specs.find((x) => specId(x) === specId(s));
            return hit && Boolean(parseTempSpec(hit.value, hit.unit));
          });
          return h('tr', { class: s.key === 'sulfur' ? 'key-spec' : '' },
            h('th', {}, s.label, (!isTempRow && s.unit) ? h('span', { class: 'unit' }, ` ${s.unit}`) : null),
            certs.map((c, i) => {
              const v = c.specs.find((x) => specId(x) === specId(s));
              if (!v) return h('td', { class: `num ${i === 0 ? 'latest' : ''}` }, h('span', { class: 'muted' }, '—'));
              const tp = parseTempSpec(v.value, v.unit);
              if (tp) {
                return h('td', { class: `num ${i === 0 ? 'latest' : ''}`, title: `${v.label}: ${tp.summaryText}` },
                  tp.primaryValue, ' ', h('span', { class: 'temp-unit' }, tp.primaryUnit),
                  h('span', { class: 'temp-alt' }, tp.altText));
              }
              return h('td', { class: `num ${i === 0 ? 'latest' : ''}` }, v.value, (isTempRow && v.unit) ? ` ${v.unit}` : null);
            }));
        })))));
}

// ---------------------------------------------------------------- history

function historyPanel(t, latest) {
  const today = d.proj.today;
  const rows = d.rows;
  const body = [];
  let marked = false;
  const mark = () => {
    marked = true;
    body.push(h('tr', { class: 'today-row' }, h('td', { colspan: COLS },
      h('span', { class: 'rel-tag today' }, 'Today'), ` ${fmtDay(today)} — ${fmtNum(t.current_bbl)} bbl in the tank. Below this line is planned.`)));
  };
  let lastDate = null;
  for (const r of rows) {
    if (!marked && r.date > today) mark();
    const first = r.date !== lastDate;
    lastDate = r.date;
    const dateCell = h('td', { class: 'date-cell' }, first ? [h('span', { class: 'dow' }, dow(r.date)), fmtDate(r.date, true)] : null);
    const st = r.bal == null ? '' : limitState(t, r.bal);
    const balCell = h('td', {
      class: `num bal ${st}`,
      title: st === 'danger' ? `${fmtNum(r.bal - t.gross_safe_fill)} over gross safe fill` : st === 'warning' ? `${fmtNum(t.min_circ - r.bal)} under min circulation` : null,
    }, r.bal == null ? '' : fmtNum(r.bal));
    if (r.kind === 'gauge') {
      const g = r.g;
      body.push(h('tr', { class: `gauge-row ${first ? 'day-first' : ''}` }, dateCell,
        h('td', {}, h('span', { class: 'g-tag' }, 'Gauge')),
        h('td', { colspan: 3 }, g.prior_book_bbl == null
          ? 'Opening balance'
          : ['Month-end gauge — book was ', h('b', {}, fmtNum(g.prior_book_bbl, 2)), ', gauged ', h('b', {}, fmtNum(g.gauged_bbl, 2))]),
        h('td', { class: `num ${g.variance_bbl == null ? '' : g.variance_bbl < 0 ? 'neg' : 'pos'}`, title: 'Gain / loss: gauged − book' },
          g.variance_bbl == null ? '' : fmtSigned(g.variance_bbl)),
        balCell, h('td', { colspan: 3 })));
      continue;
    }
    if (r.kind === 'coa') {
      const c = r.c;
      body.push(h('tr', {
        class: `coa-row ${first ? 'day-first' : ''}`, title: 'Check or change this certificate', onclick: () => coaDialog(c.document_id),
      }, dateCell,
        h('td', {}, h('span', { class: 'coa-tag' }, '◆ COA')),
        h('td', { colspan: 4 }, h('b', {}, 'Sampled'), c.lab ? ` · ${c.lab}` : '', c.specs.length ? [' · ', ...specLine(c, 5)] : ' · no specs entered',
          c.document_id === latest?.document_id ? h('span', { class: 'pill ok coa-current' }, 'current') : null),
        balCell,
        h('td', { colspan: 3 },
          h('button', { class: 'btn xs', onclick: (e) => { e.stopPropagation(); openDoc(c.document_id); } }, 'Open'), ' ',
          h('button', { class: 'btn xs', title: `Copy ${c.filename} to clipboard — press Ctrl+V in Outlook to attach`, onclick: (e) => { e.stopPropagation(); copyDoc(c.document_id, c.filename); } }, 'Copy'))));
      continue;
    }
    const m = r.m;
    const lines = (m.description || '').split('\n').map((s) => s.trim()).filter(Boolean);
    // product that came in after the latest sample: the certificate no longer describes all of the tank
    const afterCoa = latest && r.v > 0 && !m.is_potential && r.date > latest.sample_date && r.date <= today;
    body.push(h('tr', {
      class: `${r.date < today ? 'past' : ''} ${first ? 'day-first' : ''} ${m.is_potential ? 'tentative' : ''}`,
      title: `${m.move_code} — click to open it on the Operations Board`,
      onclick: () => openMovement(m.id),
    },
      dateCell,
      h('td', { class: 'mono t4' }, stack(m.t4_number)),
      h('td', { class: 'desc' },
        h('span', { class: 't' }, lines.join('\n') || m.move_code),
        m.is_potential ? h('span', { class: 'tag' }, 'potential') : null,
        afterCoa ? h('span', { class: 'tag after-coa', title: `Came in after the latest certificate's sample (${fmtDate(latest.sample_date, true)})` }, 'after COA') : null),
      h('td', { class: `transport ${typeClass(m.movement_type)}`, title: sentenceCase(m.movement_type) }, m.transport || h('span', { class: 'type-word' }, sentenceCase(m.movement_type))),
      (() => {
        const locs = locationList(m.location);
        if (locs.length <= 1) return h('td', { class: `fill ${locClass(locs[0] || m.location)}` }, locs[0] || m.location);
        return h('td', { class: 'fill-stack', title: locs.join('\n') },
          h('div', { class: 'c' }, locs.map((loc) => h('div', { class: `t fill-item ${locClass(loc)}` }, loc))));
      })(),
      h('td', {
        class: `num tank ${r.planned ? 'planned' : 'actual'}`,
        title: r.planned ? 'Planned — not yet actualised' : 'Actual',
      }, h('span', {}, fmtSigned(r.v))),
      balCell,
      h('td', {}, h('span', { class: `pill stage stage-${m.stage}` }, stageName(m.stage))),
      h('td', { class: `mono ${m.linkage ? 'lk-done' : ''}` }, stack(m.linkage)),
      (() => {
        const insps = inspectorList(m.inspector);
        if (!insps.length) return h('td', {}, '');
        if (insps.length === 1) return h('td', { class: `fill ${inspClass(insps[0])}` }, insps[0]);
        return h('td', { class: 'fill-stack', title: insps.join('\n') },
          h('div', { class: 'c' }, insps.map((ins) => h('div', { class: `t fill-item ${inspClass(ins)}` }, ins))));
      })()));
  }
  if (!marked) mark();
  const moves = rows.filter((r) => r.kind === 'move').length;
  return h('div', { class: 'panel tank-history' },
    h('h3', {}, `Everything through ${t.id}`,
      h('span', { class: 'small muted' }, `${moves} movement${moves === 1 ? '' : 's'} · oldest first · click a row to open it`),
      h('span', { class: 'legend' },
        h('span', {}, h('span', { class: 'sw planned' }), 'planned'),
        h('span', {}, h('span', { class: 'sw actual' }), 'actual'),
        h('span', {}, h('span', { class: 'sw over' }), 'over safe fill'),
        h('span', {}, h('span', { class: 'sw under' }), 'under min circ'))),
    h('div', { class: 'scroll' },
      h('table', { class: 'grid tank-ledger' },
        h('thead', {}, h('tr', {},
          h('th', {}, 'Date'), h('th', {}, 'T4 #'), h('th', {}, 'Movement'), h('th', {}, 'Transport'), h('th', {}, 'Location'),
          h('th', { class: 'num' }, 'In / out'), h('th', { class: 'num' }, 'Balance after'),
          h('th', {}, 'Stage'), h('th', {}, 'Linkage'), h('th', {}, 'Inspector'))),
        h('tbody', {}, body))));
}
