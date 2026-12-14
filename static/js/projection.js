import { get, post, del, download } from './api.js';
import { state, on, refreshBoard, movementById } from './state.js';
import { h, svg, setChildren, fmtNum, fmtSigned, fmtDate, fmtDay, dow, addDays, parseISO, iso, toast, parseNumber, niceTicks, shortT4 } from './util.js';
import { openModal, confirmDialog } from './modals.js';
import { initTankDetail, openTank, closeTank, reloadTank, openTankId, redrawTankChart } from './tankdetail.js';
import { buildUsage, WINDOWS } from './tank_usage.js';
import { utilizationPanel } from './utilization.js';
import { capacityPanel } from './tank_capacity.js';

const root = () => document.getElementById('view-tanks');
const TANK_COLORS = ['#d48a00', '#9b6a00', '#0a8fc4', '#e2b33c', '#b4441f', '#13527a'];
const RANGES = [
  { label: '2w back · 2w ahead', back: 14, fwd: 14 },
  { label: '3w back · 30d ahead', back: 21, fwd: 30 },
  { label: '90d back · 45d ahead', back: 90, fwd: 45 },
  { label: 'Last 30 days', back: 29, fwd: 0 },
  { label: 'Last 90 days', back: 89, fwd: 0 },
  { label: 'Next 30 days', back: 0, fwd: 29 },
  { label: 'Next 90 days', back: 0, fwd: 89 },
];
const opts = { start: null, end: null, potential: true, mode: 'usage', movesOnly: false, chartsOpen: true, gaugesOpen: false,
  window: 30, asOf: null, showMath: false, order: 'tank', parcel: 45000, direction: 'in', grade: '',
  focus: '', ledgerDate: null, measure: 'balance', limitsOnly: false };
let els = null;
let data = null;
let lastGauges = [];
let requestId = 0;

export function initProjection() {
  const r = root();
  els = {
    toolbar: h('div', { class: 'toolbar projection-tools' }),
    error: h('div', { class: 'note warn hidden', role: 'alert' }),
    chart: h('div', { class: 'panel chart-panel' }),
    split: h('div', { class: 'split' }),
    main: h('div', { class: 'proj-main' }),             // all tanks
    detail: h('div', { class: 'tank-detail hidden' }),  // one tank: volume, specs, history
  };
  els.main.append(els.toolbar, els.error, els.chart, els.split);
  r.append(els.main, els.detail);
  initTankDetail(els.detail, {
    shown: (open) => {
      els.main.classList.toggle('hidden', open);
      els.detail.classList.toggle('hidden', !open);
      if (!open) showProjection();
    },
  });
  on('board', () => {
    if (state.view !== 'tanks') return;
    if (openTankId()) reloadTank(); else load();
  });
  window.addEventListener('resize', () => {
    if (state.view !== 'tanks') return;
    if (openTankId()) redrawTankChart(); else if (data && !['usage', 'capacity'].includes(opts.mode)) renderChart();
  });
}

/** Esc steps back from one tank to all tanks. */
export function projectionKey(e) {
  if (e.key !== 'Escape' || !openTankId()) return false;
  closeTank();
  return true;
}

/** "111-PTO" for a movement in the projection's day list (the board holds the T4 numbers). */
function t4Of(move) {
  const t4 = movementById(move.id)?.t4_number;
  return t4 ? shortT4(t4, '') : '';
}

const moveLine = (m) => `${t4Of(m) ? `${t4Of(m)} · ` : ''}${(m.description || m.code).split('\n')[0]}`;
const touches = (m, id) => m.after_bbl ? id in m.after_bbl : movementById(m.id)?.tank_legs?.some(l => l.tank_id === id);

export function checkTermParcel({ direction, parcel, grade, date, end }) {
  Object.assign(opts, { direction, parcel, grade, start: date, end, asOf: date, mode: 'capacity',
    chartsOpen: true, focus: '', ledgerDate: date, limitsOnly: false, gaugesOpen: false });
  if (openTankId()) closeTank();
  else showProjection();
}

export async function showProjection() {
  if (openTankId()) { await reloadTank(); return; }
  if (!opts.start) {
    opts.start = addDays(state.meta.today, -RANGES[1].back);
    opts.end = addDays(state.meta.today, RANGES[1].fwd);
  }
  buildToolbar();
  await load();
}

async function load() {
  const mine = ++requestId;
  const { start, end, potential } = opts;
  els.chart.inert = els.split.inert = true;
  els.main.setAttribute('aria-busy', 'true');
  const error = message => {
    els.main.removeAttribute('aria-busy');
    els.error.textContent = message;
    els.error.classList.remove('hidden');
    els.chart.classList.add('hidden');
    els.split.classList.add('hidden');
    data = null;
  };
  if (!start || !end || start > end) return error('Choose a start date on or before the end date.');
  // Include the preceding comparison period even at the plot's left edge.
  const warmup = addDays(start, 1 - 2 * Math.max(...WINDOWS));
  const q = new URLSearchParams({ start: warmup, end, include_potential: potential });
  try {
    const [proj, gauges] = await Promise.all([get(`/projection?${q}`), get('/gauges')]);
    if (mine !== requestId) return;
    const usage = buildUsage(proj, state.board.movements, gauges);
    const offset = proj.days.findIndex(d => d.date === start);
    if (offset < 0) return error('No projection available for these dates.');
    data = { ...proj, start, days: proj.days.slice(offset), usage, offset };
    if (!proj.tanks.some(t => t.id === opts.focus)) opts.focus = '';
    if (!proj.tanks.some(t => t.grade === opts.grade)) opts.grade = '';
    els.chart.inert = els.split.inert = false;
    els.main.removeAttribute('aria-busy');
    lastGauges = gauges;
    els.error.classList.add('hidden');
    els.split.classList.remove('hidden');
    buildToolbar();
    renderChart();
    renderGrid(gauges);
  } catch (err) {
    if (mine === requestId) error(`Could not load projection: ${err.message}`);
  }
}

function buildToolbar() {
  const today = state.meta.today;
  const changeRange = (start, end) => {
    Object.assign(opts, { start, end, asOf: null, ledgerDate: null });
    buildToolbar(); load();
  };
  const start = h('input', { type: 'date', value: opts.start, onchange: e => changeRange(e.target.value, opts.end) });
  const end = h('input', { type: 'date', value: opts.end, onchange: e => changeRange(opts.start, e.target.value) });
  const pot = h('input', { type: 'checkbox', checked: opts.potential, onchange: (e) => { opts.potential = e.target.checked; load(); } });
  const modes = [['usage', 'Utilization'], ['capacity', 'Parcel check'], ['each', 'Limits'], ['grade', 'By grade'], ['tank', '% full']];
  const range = RANGES.findIndex(r => opts.start === addDays(today, -r.back) && opts.end === addDays(today, r.fwd));
  const quick = h('select', { 'aria-label': 'Projection date range', onchange: e => {
    const r = RANGES[e.target.value];
    if (r) changeRange(addDays(today, -r.back), addDays(today, r.fwd));
  } }, h('option', { disabled: true, selected: range === -1 }, 'Custom dates'),
    RANGES.map((r, i) => h('option', { value: i, selected: range === i }, r.label)));
  const gaugeDates = [...new Set(lastGauges.map((g) => g.gauge_date))].sort().reverse();
  setChildren(els.toolbar,
    h('div', { class: 'group seg', role: 'group', 'aria-label': 'Projection view' }, modes.map(([mode, label]) => {
      const selected = opts.mode === mode && opts.chartsOpen;
      return h('button', { class: `toggle-pill ${selected ? 'on' : ''}`, 'aria-pressed': String(selected),
        onclick: () => { opts.mode = mode; opts.chartsOpen = true; buildToolbar(); renderChart(); } }, label);
    })),
    quick,
    h('label', {}, 'From', start), h('label', {}, 'to', end),
    h('label', { title: 'Movements ticked "Potential — not yet firm"' }, pot, 'Potential'),
    h('div', { class: 'spacer' }),
    h('button', {
      class: `toggle-pill ${opts.chartsOpen ? 'on' : ''}`,
      title: opts.chartsOpen ? 'Collapse charts to give the daily table full height' : 'Show tank projection charts',
      onclick: () => { opts.chartsOpen = !opts.chartsOpen; buildToolbar(); renderChart(); },
    }, opts.chartsOpen ? 'Hide charts' : 'Show charts'),
    h('button', {
      class: `toggle-pill ${opts.gaugesOpen ? 'on' : ''}`,
      title: gaugeDates.length ? `Show/hide month-end gauge history (latest: ${fmtDate(gaugeDates[0], true)})` : 'Show/hide month-end gauge history',
      onclick: () => { opts.gaugesOpen = !opts.gaugesOpen; buildToolbar(); if (data) renderGrid(lastGauges); },
    }, `Gauges (${gaugeDates.length})`),
    h('button', {
      class: 'btn',
      title: 'Export an Excel snapshot (.xlsx) of each tank\'s volume and all specs from its most recent COA on a chosen date',
      onclick: () => snapshotModal(opts.ledgerDate || opts.asOf || undefined),
    }, 'Snapshot .xlsx'),
    h('button', { class: 'btn primary', title: 'Enter the physical month-end gauge for each tank', onclick: () => gaugeModal() }, 'Enter gauge…'));
}

// ---------------------------------------------------------------- charts

function inspect(date, tank, moveId = null) {
  Object.assign(opts, { ledgerDate: date, focus: tank, limitsOnly: false, moveId });
  renderGrid(lastGauges);
  els.split.scrollIntoView({ block: 'nearest' });
}

function updateChart(patch) {
  Object.assign(opts, patch);
  renderChart();
  if ('asOf' in patch) {
    opts.ledgerDate = opts.asOf;
    opts.moveId = null;
    renderGrid(lastGauges);
  }
}

function renderChart() {
  els.chart.classList.toggle('hidden', !data || !opts.chartsOpen);
  els.chart.classList.toggle('usage-panel', ['usage', 'capacity'].includes(opts.mode));
  if (!data || !opts.chartsOpen) return;
  if (opts.mode === 'usage') {
    setChildren(els.chart, utilizationPanel(data, opts, updateChart, openTank, inspect));
  } else if (opts.mode === 'capacity') {
    setChildren(els.chart, capacityPanel(data, opts, updateChart, inspect, openTank));
  } else if (opts.mode === 'each') renderTankCharts();
  else renderCombinedChart();
}

/** One small chart per tank: balance against that tank's own safe fill and min circulation. */
function renderTankCharts() {
  const days = data.days;
  const n = days.length;
  const ti = days.findIndex((d) => d.date === data.today);
  const cols = 3;
  const W = Math.max(280, Math.floor((els.chart.clientWidth - 20 - (cols - 1) * 14) / cols));
  const H = 108;
  const M = { l: 6, r: 6, t: 6, b: 16 };
  const x = (i) => M.l + (n <= 1 ? 0 : (i * (W - M.l - M.r)) / (n - 1));
  const x0 = M.l, x1 = W - M.r, yb = H - M.b;
  const tip = h('div', { class: 'chart-tip hidden' });

  const cards = data.tanks.map((t, k) => {
    const vals = days.map((d) => d.balances[t.id]);
    const yMax = Math.max(t.gross_safe_fill * 1.24, ...vals.map((v) => v * 1.08));
    const y = (v) => M.t + (yb - M.t) * (1 - Math.max(0, v) / yMax);
    const yNet = y(t.gross_safe_fill), yMin = y(t.min_circ);
    const color = t.grade === 'HSFO' ? '#0a8fc4' : '#d48a00';
    const g = svg('svg', { class: 'mini-chart', viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none' });

    // zones: red above safe fill, green operating band, amber below min circulation
    g.append(svg('rect', { x: x0, y: M.t, width: x1 - x0, height: Math.max(0, yNet - M.t), fill: '#fdecec' }));
    g.append(svg('rect', { x: x0, y: yNet, width: x1 - x0, height: Math.max(0, yMin - yNet), fill: '#f1f8f3' }));
    g.append(svg('rect', { x: x0, y: yMin, width: x1 - x0, height: Math.max(0, yb - yMin), fill: '#fff4dc' }));
    g.append(svg('line', { x1: x0, x2: x1, y1: yNet, y2: yNet, stroke: '#c0262d', 'stroke-width': 1.2, 'stroke-dasharray': '5 3' }));
    g.append(svg('line', { x1: x0, x2: x1, y1: yMin, y2: yMin, stroke: '#a85d00', 'stroke-width': 1, 'stroke-dasharray': '2 3' }));
    g.append(svg('line', { x1: x0, x2: x1, y1: yb, y2: yb, stroke: '#c9cfd8' }));

    if (ti >= 0) {
      g.append(svg('line', { x1: x(ti), x2: x(ti), y1: M.t, y2: yb, class: 'today' }));
      const nearRight = x(ti) > W - 90;
      g.append(svg('text', { x: x(ti) + (nearRight ? -4 : 4), y: yb - 3, class: 'today-label', 'text-anchor': nearRight ? 'end' : 'start' },
        nearRight ? 'today' : 'today →'));
    }

    // balance as a step line: it holds overnight and jumps on the day of a movement
    let path = `M${x(0).toFixed(1)},${y(vals[0]).toFixed(1)}`;
    for (let i = 1; i < n; i++) path += ` H${x(i).toFixed(1)} V${y(vals[i]).toFixed(1)}`;
    const defs = svg('defs', {},
      svg('clipPath', { id: `clip-over-${k}` }, svg('rect', { x: 0, y: 0, width: W, height: yNet })),
      svg('clipPath', { id: `clip-under-${k}` }, svg('rect', { x: 0, y: yMin, width: W, height: Math.max(0, H - yMin) })));
    g.append(defs);
    g.append(svg('path', { d: path, fill: 'none', stroke: color, 'stroke-width': 2.2, 'stroke-linejoin': 'round' }));
    g.append(svg('path', { d: path, fill: 'none', stroke: '#c0262d', 'stroke-width': 2.6, 'clip-path': `url(#clip-over-${k})` }));
    g.append(svg('path', { d: path, fill: 'none', stroke: '#a85d00', 'stroke-width': 2.6, 'clip-path': `url(#clip-under-${k})` }));
    days.forEach((d, i) => {
      if (d.gauges?.[t.id]) g.append(svg('circle', { cx: x(i), cy: y(vals[i]), r: 3.2, fill: '#fff', stroke: color, 'stroke-width': 2 }));
    });
    // Drawn after the line with a crisp white halo so the step line never makes the limit unreadable.
    g.append(svg('text', { x: x1 - 4, y: Math.max(11, yNet - 3), class: 'lim over', 'text-anchor': 'end' }, `Cap ${fmtNum(t.gross_safe_fill)}`));
    if (yb - yMin > 3) g.append(svg('text', { x: x1 - 4, y: yMin - 3, class: 'lim under', 'text-anchor': 'end' }, `Min ${fmtNum(t.min_circ)}`));

    g.append(svg('text', { x: x0, y: H - 3, class: 'tick' }, fmtDate(days[0].date)));
    g.append(svg('text', { x: x1, y: H - 3, class: 'tick', 'text-anchor': 'end' }, fmtDate(days[n - 1].date)));

    const hoverLine = svg('line', { y1: M.t, y2: yb, stroke: '#13263d', 'stroke-width': 1, opacity: 0 });
    const overlay = svg('rect', { x: x0, y: M.t, width: x1 - x0, height: yb - M.t, fill: 'transparent' });
    g.append(hoverLine, overlay);
    overlay.addEventListener('mousemove', (e) => {
      const rect = g.getBoundingClientRect();
      const px = ((e.clientX - rect.left) / rect.width) * W;
      const i = Math.max(0, Math.min(n - 1, Math.round(((px - M.l) / (W - M.l - M.r)) * (n - 1))));
      hoverLine.setAttribute('x1', x(i)); hoverLine.setAttribute('x2', x(i)); hoverLine.setAttribute('opacity', 0.35);
      const d = days[i];
      const v = vals[i];
      const st = d.states[t.id];
      setChildren(tip,
        h('div', { class: 'tip-title' }, `${t.id} · ${fmtDay(d.date)}${d.date > data.today ? ' (projected)' : ''}${d.gauges?.[t.id] ? ' · gauge' : ''}`),
        h('div', { class: 'r' }, h('span', {}, 'End of day'), h('b', {}, `${fmtNum(v)} bbl`)),
        h('div', { class: 'r' },
          h('span', {}, st === 'danger' ? 'Over safe fill by' : st === 'warning' ? 'Under min circ by' : 'Room to safe fill'),
          h('b', { class: st || '' }, fmtNum(st === 'danger' ? v - t.gross_safe_fill : st === 'warning' ? t.min_circ - v : t.gross_safe_fill - v))),
        d.moves.length ? h('div', { class: 'tip-moves' }, d.moves.filter(m => touches(m, t.id)).slice(0, 4).map((m) => h('div', {}, moveLine(m).slice(0, 64)))) : null);
      tip.classList.remove('hidden');
      const host = els.chart.getBoundingClientRect();
      tip.style.left = `${Math.max(4, Math.min(e.clientX - host.left + 14, host.width - 260))}px`;
      tip.style.top = `${rect.top - host.top + 6}px`;
    });
    overlay.addEventListener('mouseleave', () => { tip.classList.add('hidden'); hoverLine.setAttribute('opacity', 0); });

    // headline: where the tank is now and whether it stays inside its limits
    const ahead = days.slice(Math.max(ti, 0));
    const over = ahead.find((d) => d.states[t.id] === 'danger');
    const under = ahead.find((d) => d.states[t.id] === 'warning');
    const when = (d) => (d.date === data.today ? 'now' : `from ${fmtDate(d.date)}`);
    const status = over ? h('span', { class: 'mini-status danger' }, `▲ Over safe fill ${when(over)}`)
      : under ? h('span', { class: 'mini-status warning' }, `▼ Under min circ ${when(under)}`)
      : h('span', { class: 'mini-status ok' }, '✓ Within limits');
    return h('div', {
      class: `mini clickable ${over ? 'danger' : under ? 'warning' : ''}`,
      title: `Click for ${t.id}'s specs, volume and full history`,
      onclick: () => openTank(t.id),
    },
      h('div', { class: 'mini-head' },
        h('b', {}, t.id), h('span', { class: `grade-tag grade-${t.grade}` }, t.grade),
        ti >= 0 ? h('span', { class: 'muted' }, `${fmtNum(vals[ti])} / ${fmtNum(t.gross_safe_fill)}`) : null,
        status,
        h('span', { class: 'mini-open' }, 'Specs & history ›')),
      g);
  });

  const legend = h('div', { class: 'chart-legend' },
    h('span', {}, h('span', { class: 'sw box', style: { background: '#f1f8f3', borderColor: '#b9d9c1' } }), 'safe operating range'),
    h('span', {}, h('span', { class: 'sw box', style: { background: '#fdecec', borderColor: '#eab5b5' } }), 'above gross safe fill'),
    h('span', {}, h('span', { class: 'sw box', style: { background: '#fff4dc', borderColor: '#e6cf9a' } }), 'below min circulation'),
    h('span', { class: 'muted' }, '○ month-end gauge'),
    h('span', { class: 'muted' }, 'Hover a chart for the daily figure'),
    !opts.potential ? h('span', { class: 'pill warn' }, 'potential deals excluded') : null);
  setChildren(els.chart, legend, h('div', { class: 'tank-charts' }, cards), tip);
}

/** All series on one chart: grade totals in bbl, or every tank as % of its gross safe fill. */
function renderCombinedChart() {
  const days = data.days;
  const tanks = data.tanks;
  const W = Math.max(600, els.chart.clientWidth - 20);
  const H = 290;
  const M = { l: 70, r: 14, t: 12, b: 26 };
  const n = days.length;
  const x = (i) => M.l + (n <= 1 ? 0 : (i * (W - M.l - M.r)) / (n - 1));

  let series = [];
  let limits = [];
  let yFmt;
  if (opts.mode === 'grade') {
    const sumBy = (grade, key) => tanks.filter((t) => t.grade === grade).reduce((s, t) => s + t[key], 0);
    series = [
      { name: 'LSFO', color: '#d48a00', tipColor: '#ffcf6b', values: days.map((d) => d.lsfo) },
      { name: 'HSFO', color: '#0a8fc4', tipColor: '#7fd3f5', values: days.map((d) => d.hsfo) },
    ];
    limits = [
      { name: 'LSFO combined safe fill', color: '#d48a00', v: sumBy('LSFO', 'gross_safe_fill') },
      { name: 'HSFO combined safe fill', color: '#0a8fc4', v: sumBy('HSFO', 'gross_safe_fill') },
    ];
    yFmt = (v) => fmtNum(v);
  } else {
    series = tanks.map((t, i) => ({
      name: t.id, color: TANK_COLORS[i % TANK_COLORS.length], tipColor: '#fff',
      values: days.map((d) => (d.balances[t.id] / t.gross_safe_fill) * 100),
    }));
    limits = [{ name: 'Gross safe fill (100%)', color: '#c0262d', v: 100 }];
    yFmt = (v) => `${fmtNum(v)}%`;
  }
  const yMin = Math.min(0, ...series.flatMap((s) => s.values));
  const ticks = niceTicks(yMin, Math.max(...series.flatMap((s) => s.values), ...limits.map((l) => l.v)) * 1.04);
  const yMax = ticks[ticks.length - 1];
  const y = (v) => M.t + (H - M.t - M.b) * (1 - (v - yMin) / (yMax - yMin || 1));

  const g = svg('svg', { class: 'chart', viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none' });
  const axis = svg('g', { class: 'axis' });
  for (const v of ticks) {
    axis.append(svg('line', { x1: M.l, x2: W - M.r, y1: y(v), y2: y(v), class: 'gridline' }));
    axis.append(svg('text', { x: M.l - 6, y: y(v) + 3, 'text-anchor': 'end' }, yFmt(v)));
  }
  const step = Math.max(1, Math.round(n / 12));
  days.forEach((d, i) => {
    if (i % step === 0) axis.append(svg('text', { x: x(i), y: H - 8, 'text-anchor': 'middle' }, fmtDate(d.date)));
  });
  g.append(axis);

  for (const l of limits) {
    g.append(svg('line', { x1: M.l, x2: W - M.r, y1: y(l.v), y2: y(l.v), stroke: l.color, 'stroke-width': 1.5, 'stroke-dasharray': '6 4', opacity: 0.9 }));
  }
  const ti = days.findIndex((d) => d.date === data.today);
  if (ti >= 0) {
    g.append(svg('line', { x1: x(ti), x2: x(ti), y1: M.t, y2: H - M.b, class: 'today' }));
    g.append(svg('text', { x: x(ti) + 4, y: M.t + 10, class: 'today-label' }, 'today · projected →'));
  }
  for (const s of series) {
    let path = `M${x(0).toFixed(1)},${y(s.values[0]).toFixed(1)}`;
    for (let i = 1; i < n; i++) path += ` H${x(i).toFixed(1)} V${y(s.values[i]).toFixed(1)}`;
    g.append(svg('path', { d: path, fill: 'none', stroke: s.color, 'stroke-width': 2, 'stroke-linejoin': 'round' }));
  }
  days.forEach((d, i) => {
    if (!d.gauges) return;
    for (const s of series) g.append(svg('circle', { cx: x(i), cy: y(s.values[i]), r: 3.5, fill: '#fff', stroke: s.color, 'stroke-width': 2 }));
  });

  const hoverLine = svg('line', { y1: M.t, y2: H - M.b, stroke: '#13263d', 'stroke-width': 1, opacity: 0 });
  const overlay = svg('rect', { x: M.l, y: M.t, width: W - M.l - M.r, height: H - M.t - M.b, fill: 'transparent' });
  g.append(hoverLine, overlay);
  const tip = h('div', { class: 'chart-tip hidden' });
  overlay.addEventListener('mousemove', (e) => {
    const rect = g.getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * W;
    const i = Math.max(0, Math.min(n - 1, Math.round(((px - M.l) / (W - M.l - M.r)) * (n - 1))));
    hoverLine.setAttribute('x1', x(i)); hoverLine.setAttribute('x2', x(i)); hoverLine.setAttribute('opacity', 0.35);
    const d = days[i];
    setChildren(tip,
      h('div', { class: 'tip-title' }, `${fmtDay(d.date)}${d.date > data.today ? ' (projected)' : ''}${d.gauges ? ' · gauge' : ''}`),
      ...series.map((s) => h('div', { class: 'r' }, h('span', { style: { color: s.tipColor } }, s.name), h('b', {}, yFmt(s.values[i])))),
      d.moves.length ? h('div', { class: 'tip-moves' }, d.moves.slice(0, 4).map((m) => h('div', {}, moveLine(m).slice(0, 64)))) : null);
    tip.classList.remove('hidden');
    const host = els.chart.getBoundingClientRect();
    tip.style.left = `${Math.max(4, Math.min(e.clientX - host.left + 14, host.width - 260))}px`;
    tip.style.top = '34px';
  });
  overlay.addEventListener('mouseleave', () => { tip.classList.add('hidden'); hoverLine.setAttribute('opacity', 0); });

  const legend = h('div', { class: 'chart-legend' },
    series.map((s) => h('span', {}, h('span', { class: 'sw', style: { background: s.color } }), s.name)),
    limits.map((l) => h('span', {}, h('span', { class: 'sw dash', style: { color: l.color } }), l.name)),
    h('span', { class: 'muted' }, '○ month-end gauge'),
    opts.mode === 'grade' ? h('span', { class: 'muted' }, 'Totals can hide a single tank over its limit — see "Each tank vs its limits"') : null,
    !opts.potential ? h('span', { class: 'pill warn' }, 'potential deals excluded') : null);
  setChildren(els.chart, legend, g, tip);
}

// ---------------------------------------------------------------- grid & gauges

function renderGrid(gauges) {
  const tanks = data.tanks.filter(t => !opts.focus || t.id === opts.focus);
  const focus = opts.focus && tanks[0];
  const pinned = opts.ledgerDate || opts.asOf || data.today;
  const labels = { balance: 'Closing bbl', room: 'Ullage', draw: 'Above min circ', fill: '% full' };
  const byId = new Map(data.usage.rows.map(r => [r.tank.id, r]));
  const focusedHead = ['In', 'Out', 'Closing bbl', 'Ullage', 'Above min circ', 'Fill'];
  const edge = (i) => `${i === 0 ? 'tank-first' : ''} ${i === tanks.length - 1 ? 'tank-last' : ''}`.trim();
  const head = h('thead', {}, h('tr', {},
    h('th', {}, 'Date'), h('th', {}, 'Movements'),
    focus ? focusedHead.map(label => h('th', { class: 'num' }, label)) : [tanks.map((t, i) => h('th', {
      class: `num tank clickable ${edge(i)} tank-grade-${t.grade}`,
      title: `Gross safe fill ${fmtNum(t.gross_safe_fill)} · min circulation ${fmtNum(t.min_circ)}\nClick for ${t.id}'s specs, volume and full history`,
      onclick: () => openTank(t.id),
    }, t.id, ' ›', h('div', { class: `th-grade grade-text-${t.grade}` }, t.grade))),
    opts.measure === 'balance' ? ['LSFO', 'HSFO'].map(g =>
      h('th', { class: 'num total' }, g, h('div', { class: 'th-grade' }, 'total'))) : null]));

  const entries = data.days.map((day, idx) => ({
    d: focus ? { ...day, moves: day.moves.filter(m => touches(m, focus.id)),
      gauges: day.gauges?.[focus.id] ? day.gauges : null } : day,
    prev: data.days[idx - 1], idx,
  })).filter(({ d, idx }) => {
    if (opts.limitsOnly && !tanks.some(t => {
      const row = byId.get(t.id);
      return row.first && d.date >= row.first && (d.states[t.id] || row.points[data.offset + idx].breach);
    })) return false;
    return !opts.movesOnly || d.moves.length || d.gauges || d.date === pinned || d.date === data.today || idx === 0 || idx === data.days.length - 1;
  });

  function balances(d, prev, t, k, idx) {
    const row = byId.get(t.id);
    if (!row.first || d.date < row.first) return h('td', { class: 'num muted', colspan: focus ? 6 : 1 }, '—');
    const flow = row.flows.get(d.date);
    const gg = d.gauges?.[t.id], close = d.balances[t.id], st = d.states[t.id];
    const change = prev && !gg && prev.date >= row.first ? close - prev.balances[t.id] : 0;
    const room = t.gross_safe_fill - close, draw = close - t.min_circ;
    const values = { balance: fmtNum(close), room: fmtNum(room), draw: fmtNum(draw),
      fill: t.gross_safe_fill > 0 ? `${fmtNum(close * 100 / t.gross_safe_fill, 1)}%` : '—' };
    const breach = row.points[data.offset + idx].breach;
    const tip = `${t.id} · ${fmtDay(d.date)}\nClose ${values.balance} · Ullage ${values.room} · Above min ${values.draw}` +
      (breach ? `\nFirst movement outside limits: ${fmtNum(breach.level)} bbl` : '') +
      (gg ? `\nGauged ${fmtNum(gg.gauged_bbl, 2)} · Book ${fmtNum(gg.prior_book_bbl, 2) || '—'} · Variance ${fmtSigned(gg.variance_bbl, 2) || '—'}` : '');
    if (focus) return [
      ...['incoming', 'outgoing'].map((key, i) => h('td', { class: 'num' },
        flow?.[key] ? fmtNum(flow[key]) : '—',
        flow?.[i ? 'plannedOut' : 'plannedIn'] ? h('small', { class: 'muted' }, ` (${fmtNum(flow[i ? 'plannedOut' : 'plannedIn'])} plan)`) : null)),
      ...Object.values(values).map(v => h('td', { class: `num bal ${st || ''}`, title: tip }, v)),
    ];
    return h('td', { class: `num tank bal ${edge(k)} ${st || ''}`, title: `${tip}\nInspect tank movements`,
      onclick: e => { e.stopPropagation(); inspect(d.date, t.id, breach?.id); } },
      h('div', { class: 'bal-wrap' },
        breach && !st ? h('small', { class: 'intraday-flag' }, 'Intraday') : null,
        opts.measure === 'balance' && Math.abs(change) >= 0.5 ? h('span', { class: `delta ${change > 0 ? 'pos' : 'neg'}` }, fmtSigned(change)) : null,
        h('span', { class: 'bal-num' }, values[opts.measure])));
  }

  const body = h('tbody', {}, entries.map(({ d, prev, idx }) => {
    const dt = parseISO(d.date);
    const weekend = dt.getDay() === 0 || dt.getDay() === 6;
    const cls = [
      d.gauges ? 'gauge-row' : '', weekend ? 'weekend' : '',
      d.date === data.today ? 'today-day' : d.date < data.today ? 'past' : '',
      d.moves.length ? 'has-moves' : 'quiet',
    ].join(' ');
    const showDay = () => document.dispatchEvent(new CustomEvent('show-date', { detail: d.date }));
    return h('tr', {
      class: `${cls} ${pinned === d.date ? 'pinned' : ''}`, dataset: { day: d.date },
      title: d.moves.length ? `${d.moves.map((m) => `${movementById(m.id)?.t4_number || m.code}${m.potential ? ' (potential)' : ''}: ${(m.description || '').split('\n')[0]}`).join('\n')}\n\nClick to see these on the Operations Board` : '',
      onclick: () => { if (d.moves.length) showDay(); },
    },
      h('td', { class: 'date-cell' }, h('span', { class: 'dow' }, dow(d.date)),
        d.moves.length ? h('button', {
          class: 'btn xs', title: `Show all movements for ${fmtDate(d.date, true)} on the Operations Board`,
          onclick: (e) => { e.stopPropagation(); showDay(); },
        }, fmtDate(d.date)) : fmtDate(d.date),
        d.date === data.today ? h('span', { class: 'rel-tag today' }, 'Today') : null,
        d.gauges ? h('span', { class: 'g-tag', title: 'Month-end gauge entered' }, 'Gauge') : null),
      // each movement leads with its T4 number, the way it is known on the desk
      h('td', { class: 'moves-cell', style: { whiteSpace: 'normal' } }, d.moves.map((m, i) => [
        i ? h('span', { class: 'sep' }, '·') : null,
        h('button', {
          class: `btn xs ${focus && opts.moveId === m.id && d.date === pinned ? 'inspected' : ''}`,
          style: { whiteSpace: 'normal', textAlign: 'left' }, title: `Open ${m.code}`,
          onclick: (e) => {
            e.stopPropagation();
            document.dispatchEvent(new CustomEvent('open-movement', { detail: { movementId: m.id } }));
          },
        }, t4Of(m) ? h('span', { class: 't4-tag' }, t4Of(m)) : null,
        h('span', { class: m.potential ? 'tentative' : '' }, (m.description || m.code).split('\n')[0]),
        focus && m.after_bbl?.[focus.id] != null ? h('b', {
          class: m.after_bbl[focus.id] < focus.min_circ || m.after_bbl[focus.id] > focus.gross_safe_fill ? 'neg' : 'muted',
        }, ` → ${fmtNum(m.after_bbl[focus.id])} bbl`) : null),
      ])),
      tanks.map((t, k) => balances(d, prev, t, k, idx)),
      !focus && opts.measure === 'balance' ? ['LSFO', 'HSFO'].map(g => h('td', { class: 'num total' },
        tanks.some(t => t.grade === g && (!byId.get(t.id).first || byId.get(t.id).first > d.date)) ? '—' : fmtNum(d[g.toLowerCase()]))) : null);
  }));

  const byDate = {};
  for (const g of gauges) (byDate[g.gauge_date] ||= []).push(g);
  const gaugeList = Object.entries(byDate).sort((a, b) => b[0].localeCompare(a[0])).map(([date, list]) => {
    const net = list.reduce((s, g) => s + (g.variance_bbl || 0), 0);
    const baseline = list.every((g) => g.prior_book_bbl == null);
    return h('div', { class: 'gauge-block' },
      h('div', { class: 'gauge-head' },
        h('b', {}, fmtDate(date, true)),
        baseline
          ? h('span', { class: 'small muted' }, 'opening balances')
          : h('span', { class: 'small muted' }, 'net ', h('b', { class: net < 0 ? 'neg' : 'pos' }, fmtSigned(net, 2))),
        h('div', { class: 'spacer' }),
        h('button', { class: 'btn xs', onclick: () => gaugeModal(date) }, 'Edit')),
      h('table', { class: 'sub' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Tank'), h('th', { class: 'num' }, 'Gauged'), h('th', { class: 'num' }, 'Book'), h('th', { class: 'num', title: 'Gauged − book' }, 'Gain / loss'), h('th', {}))),
        h('tbody', {}, list.sort((a, b) => a.tank_id.localeCompare(b.tank_id, undefined, { numeric: true })).map((g) => h('tr', {},
          h('td', {}, g.tank_id),
          h('td', { class: 'num' }, fmtNum(g.gauged_bbl, 2)),
          h('td', { class: 'num muted' }, g.prior_book_bbl == null ? '—' : fmtNum(g.prior_book_bbl, 2)),
          h('td', { class: `num ${(g.variance_bbl || 0) < 0 ? 'neg' : 'pos'}` }, g.variance_bbl == null ? '' : fmtSigned(g.variance_bbl, 2)),
          h('td', {}, h('button', {
            class: 'btn xs danger', title: 'Delete this gauge',
            onclick: async () => {
              if (!(await confirmDialog(`Delete the ${g.tank_id} gauge on ${fmtDate(date, true)}? The projection will fall back to book balances.`, { okLabel: 'Delete', danger: true }))) return;
              await del(`/gauges/${g.id}`); await refreshBoard(); await load();
            },
          }, '✕')))))));
  });

  els.split.classList.toggle('with-gauges', opts.gaugesOpen);
  setChildren(els.split,
    h('div', { class: 'panel' },
      h('h3', { class: 'projection-ledger' }, 'Daily book',
        h('select', { 'aria-label': 'Ledger tank', value: opts.focus,
          onchange: e => { opts.focus = e.target.value; opts.moveId = null; renderGrid(lastGauges); } },
          h('option', { value: '' }, 'All tanks'), data.tanks.map(t => h('option', { value: t.id }, t.id))),
        focus ? h('button', { class: 'linkbtn', onclick: () => inspect(pinned, '') }, 'Show all tanks')
          : h('select', { 'aria-label': 'Ledger measure', value: opts.measure,
            onchange: e => { opts.measure = e.target.value; renderGrid(lastGauges); } },
            Object.entries(labels).map(([key, text]) => h('option', { value: key }, text))),
        h('label', { class: 'ledger-days', title: 'Only filters this ledger. Averages always include quiet days.' },
          h('input', { type: 'checkbox', checked: opts.movesOnly, onchange: e => {
            opts.movesOnly = e.target.checked; renderGrid(lastGauges);
          } }), 'Movement days only'),
        h('label', { class: 'ledger-days' }, h('input', { type: 'checkbox', checked: opts.limitsOnly,
          onchange: e => { opts.limitsOnly = e.target.checked; renderGrid(lastGauges); } }), 'Outside limits'),
        h('span', { class: 'small muted' }, `${entries.length} / ${data.days.length} days · ${focus ? 'book bbl' : 'Click a value to isolate a tank'}`),
        h('span', { class: 'legend' },
          h('span', {}, h('span', { class: 'sw over' }), 'over safe fill'),
          h('span', {}, h('span', { class: 'sw under' }), 'under min circ'))),
      h('div', { class: 'scroll' }, h('table', { class: 'grid ledger' }, head, body),
        entries.length ? null : h('div', { class: 'empty' }, 'No days match these filters.'))),
    opts.gaugesOpen ? h('div', { class: 'panel' },
      h('h3', {}, 'Month-end gauges', h('span', { class: 'small muted' }, 'physical vs book'),
        h('button', {
          class: 'btn xs', style: { marginLeft: 'auto' }, title: 'Hide gauges panel',
          onclick: () => { opts.gaugesOpen = false; buildToolbar(); renderGrid(lastGauges); if (opts.chartsOpen) renderChart(); },
        }, '✕')),
      h('div', { class: 'scroll' }, gaugeList.length ? gaugeList : h('div', { class: 'empty' }, 'No gauges yet. Use "Enter gauge…" above.'))) : null);
  const scroller = els.split.querySelector('.scroll');
  const row = scroller?.querySelector('.pinned') || scroller?.querySelector('tbody tr.today-day');
  if (row) scroller.scrollTop = Math.max(0, row.offsetTop - 78);
}

function lastDayOfPrevMonth(today) {
  const d = parseISO(today);
  return iso(new Date(d.getFullYear(), d.getMonth(), 0));
}

function lastDayOfMonth(today) {
  const d = parseISO(today);
  return iso(new Date(d.getFullYear(), d.getMonth() + 1, 0));
}

function headlineSpecs(c) {
  if (!c) return '';
  const m = c.spec_map || {};
  const parts = [];
  if (m.api != null || c.api != null) parts.push(`API ${m.api ?? c.api}`);
  if (m.visc50 != null) parts.push(`Visc50 ${m.visc50}`);
  if (m.sulfur != null) parts.push(`S ${m.sulfur}%`);
  return parts.join(' · ');
}

export async function snapshotModal(date) {
  const today = state.meta.today;
  let day = date || today;
  let includePotential = opts.potential;
  let seq = 0;

  const dateInput = h('input', { type: 'date', value: day });
  const potInput = h('input', { type: 'checkbox', checked: includePotential });
  const summaryHost = h('div', { class: 'snap-summary' });
  const tableHost = h('div');

  const quickBtn = (label, target) => h('button', {
    type: 'button',
    class: 'btn xs',
    onclick: () => {
      day = target;
      dateInput.value = day;
      loadPreview();
    },
  }, label);

  const loadPreview = async () => {
    if (!day) return;
    const mine = ++seq;
    setChildren(tableHost, h('div', { class: 'empty' }, `Loading snapshot for ${fmtDate(day, true)}…`));
    try {
      const q = new URLSearchParams({ on: day, include_potential: String(includePotential) });
      const snap = await get(`/projection/snapshot?${q}`);
      if (mine !== seq) return;
      const tot = snap.totals || {};
      setChildren(summaryHost,
        h('span', {}, h('b', {}, fmtDay(snap.as_of_date)), snap.is_future ? h('span', { class: 'tag', style: { marginLeft: '6px' } }, 'projected') : null),
        h('span', { class: 'muted' }, `Total ${fmtNum(tot.total_bbl, 0)} bbl (LSFO ${fmtNum(tot.lsfo_bbl, 0)} · HSFO ${fmtNum(tot.hsfo_bbl, 0)})`),
        h('span', { class: 'muted' }, `${tot.tanks_with_coa ?? 0} / ${tot.total_tanks ?? snap.tanks.length} tanks with COA`));

      setChildren(tableHost, h('table', { class: 'sub snap-preview' },
        h('thead', {}, h('tr', {},
          h('th', {}, 'Tank'),
          h('th', { class: 'num' }, 'Volume (bbl)'),
          h('th', {}, 'Volume basis'),
          h('th', {}, 'Most recent COA'),
          h('th', { class: 'num' }, 'Specs'),
          h('th', {}, 'Headline & freshness'))),
        h('tbody', {}, snap.tanks.map((t) => {
          const c = t.coa;
          const rec = c?.received_since?.total_bbl || 0;
          const volCls = t.limit_state === 'danger' ? 'neg' : t.limit_state === 'warning' ? 'warn-text' : '';
          return h('tr', {},
            h('td', {}, h('b', {}, t.id), ' ', h('span', { class: `grade-tag grade-${t.grade}` }, t.grade)),
            h('td', { class: `num ${volCls}`, style: { fontWeight: '600' } }, fmtNum(t.volume_bbl, 2)),
            h('td', { class: 'small muted' }, t.volume_basis),
            h('td', {}, c
              ? [fmtDate(c.sample_date, true), c.lab ? h('span', { class: 'small muted' }, ` · ${c.lab}`) : null]
              : h('span', { class: 'muted' }, 'No COA on or before date')),
            h('td', { class: 'num' }, c ? String(c.spec_count) : '—'),
            h('td', { class: 'small' },
              c ? [
                headlineSpecs(c) ? h('span', { class: 'muted' }, headlineSpecs(c)) : h('span', { class: 'muted' }, 'No numeric headline specs'),
                rec > 0 ? h('span', { class: 'tag after-coa', style: { marginLeft: '6px' }, title: 'Volume received after this COA sample date' }, `+${fmtNum(rec, 0)} bbl since COA`) : null,
              ] : '—'));
        }))));
    } catch (err) {
      if (mine !== seq) return;
      setChildren(summaryHost);
      setChildren(tableHost, h('div', { class: 'note warn' }, err.message));
    }
  };

  dateInput.addEventListener('change', () => { day = dateInput.value; loadPreview(); });
  potInput.addEventListener('change', () => { includePotential = potInput.checked; loadPreview(); });

  openModal({
    title: 'Export Tank Projection Snapshot (.xlsx)',
    wide: true,
    body: h('div', {},
      h('div', { class: 'note' },
        'Exports an unlocked 3-sheet Excel workbook (', h('b', {}, 'Tank Snapshot'), ', ', h('b', {}, 'Specs Matrix'), ', and ', h('b', {}, 'All COA Readings'),
        ') with each tank\'s end-of-day volume and every spec from its most recent COA sampled on or before the selected date.'),
      h('div', { class: 'snap-controls' },
        h('label', {}, 'Snapshot date', dateInput),
        h('div', { class: 'group seg' },
          quickBtn('Today', today),
          quickBtn('Prev month-end', lastDayOfPrevMonth(today)),
          quickBtn('This month-end', lastDayOfMonth(today))),
        h('label', { title: 'Include movements ticked "Potential — not yet firm" in the volume balance' }, potInput, 'Include potential')),
      summaryHost,
      tableHost),
    actions: [
      { label: 'Cancel' },
      {
        label: '⬇ Export Snapshot (.xlsx)', primary: true, run: async () => {
          if (!day) throw new Error('Choose a snapshot date first.');
          const q = new URLSearchParams({ on: day, include_potential: String(includePotential) });
          const fallback = `Tank_Snapshot_${day}${includePotential ? '' : '_Firm'}.xlsx`;
          const name = await download(`/projection/snapshot.xlsx?${q}`, fallback);
          toast(`Exported ${name}`);
        },
      },
    ],
  });
  await loadPreview();
}

export async function gaugeModal(date) {
  let day = date || lastDayOfPrevMonth(state.meta.today);
  const dateInput = h('input', { type: 'date', value: day });
  const tableHost = h('div');
  let rows = [];

  const load = async () => {
    const book = await get(`/gauges/book?on=${day}`);
    rows = book.tanks.map((t) => {
      const input = h('input', {
        type: 'text', class: 'num', placeholder: 'gauged bbl',
        value: t.existing ? String(t.existing.gauged_bbl) : '',
      });
      const notes = h('input', { type: 'text', placeholder: 'notes', value: t.existing?.notes || '' });
      const varCell = h('td', { class: 'num' });
      const update = () => {
        const v = parseNumber(input.value);
        if (v == null || Number.isNaN(v)) { varCell.textContent = ''; return; }
        const diff = v - t.book_bbl;
        varCell.textContent = fmtSigned(diff, 2);
        varCell.style.color = diff < 0 ? 'var(--danger)' : 'var(--ok)';
      };
      input.addEventListener('input', update);
      update();
      return { t, input, notes, tr: h('tr', {},
        h('td', {}, h('b', {}, t.tank_id), ' ', h('span', { class: `grade-tag grade-${t.grade}` }, t.grade)),
        h('td', { class: 'num' }, fmtNum(t.book_bbl, 2)),
        h('td', { style: { width: '150px' } }, input),
        varCell,
        h('td', {}, notes)) };
    });
    setChildren(tableHost, h('table', { class: 'sub' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Tank'), h('th', { class: 'num' }, 'Book balance'), h('th', {}, 'Physical gauge'), h('th', { class: 'num' }, 'Gain / loss'), h('th', {}, 'Notes'))),
      h('tbody', {}, rows.map((r) => r.tr))));
    rows[0]?.input.focus();
  };
  dateInput.addEventListener('change', () => { day = dateInput.value; load(); });

  openModal({
    title: 'Enter month-end gauge',
    wide: true,
    body: h('div', {},
      h('div', { class: 'note' }, 'Type the physical gauge for each tank. From that date forward the projection starts from the gauged figure; ',
        'movement history is untouched and the gain / loss (gauge − book) is recorded. Leave a tank blank to remove its gauge.'),
      h('label', { class: 'muted', style: { display: 'flex', gap: '6px', alignItems: 'center', marginBottom: '8px' } }, 'Gauge date (end of day)', dateInput),
      tableHost),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Save gauges', primary: true, run: async () => {
          const entries = rows.map((r) => {
            const v = parseNumber(r.input.value);
            if (Number.isNaN(v)) throw new Error(`${r.t.tank_id}: not a number`);
            return { tank_id: r.t.tank_id, gauged_bbl: v, notes: r.notes.value };
          });
          await post('/gauges/batch', { gauge_date: day, entries });
          toast(`Gauges saved for ${fmtDate(day, true)}`);
          await refreshBoard();
          if (state.view === 'tanks') await showProjection();
        },
      },
    ],
  });
  await load();
}
