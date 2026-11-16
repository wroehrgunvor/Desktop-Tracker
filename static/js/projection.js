import { get, post, del } from './api.js';
import { state, on, refreshBoard } from './state.js';
import { h, svg, setChildren, fmtNum, fmtSigned, fmtDate, fmtDay, dow, addDays, parseISO, iso, toast, parseNumber, niceTicks } from './util.js';
import { openModal, confirmDialog } from './modals.js';

const root = () => document.getElementById('view-tanks');
const TANK_COLORS = ['#d48a00', '#9b6a00', '#0a8fc4', '#e2b33c', '#b4441f', '#13527a'];
const RANGES = [
  { label: '2 weeks back · 2 ahead', back: 14, fwd: 14 },
  { label: '3 weeks back · 30 days ahead', back: 21, fwd: 30 },
  { label: '90 days back · 45 ahead', back: 90, fwd: 45 },
];
const opts = { start: null, end: null, potential: true, mode: 'each' };
let els = null;
let data = null;

export function initProjection() {
  const r = root();
  els = {
    toolbar: h('div', { class: 'toolbar' }),
    chart: h('div', { class: 'panel chart-panel' }),
    split: h('div', { class: 'split' }),
  };
  r.append(els.toolbar, els.chart, els.split);
  on('board', () => { if (state.view === 'tanks') load(); });
  window.addEventListener('resize', () => { if (state.view === 'tanks' && data) renderChart(); });
}

export async function showProjection() {
  if (!opts.start) {
    opts.start = addDays(state.meta.today, -RANGES[1].back);
    opts.end = addDays(state.meta.today, RANGES[1].fwd);
  }
  buildToolbar();
  await load();
}

async function load() {
  const q = new URLSearchParams({ start: opts.start, end: opts.end, include_potential: opts.potential });
  try {
    const [proj, gauges] = await Promise.all([get(`/projection?${q}`), get('/gauges')]);
    data = proj;
    renderChart();
    renderGrid(gauges);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function buildToolbar() {
  const today = state.meta.today;
  const start = h('input', { type: 'date', value: opts.start, onchange: (e) => { opts.start = e.target.value; buildToolbar(); load(); } });
  const end = h('input', { type: 'date', value: opts.end, onchange: (e) => { opts.end = e.target.value; buildToolbar(); load(); } });
  const pot = h('input', { type: 'checkbox', checked: opts.potential, onchange: (e) => { opts.potential = e.target.checked; load(); } });
  const mode = h('select', { onchange: (e) => { opts.mode = e.target.value; renderChart(); } },
    h('option', { value: 'each', selected: opts.mode === 'each' }, 'Each tank vs its limits'),
    h('option', { value: 'grade', selected: opts.mode === 'grade' }, 'LSFO / HSFO totals'),
    h('option', { value: 'tank', selected: opts.mode === 'tank' }, 'All tanks, % full'));
  const quick = (r) => {
    const on = opts.start === addDays(today, -r.back) && opts.end === addDays(today, r.fwd);
    return h('button', {
      class: `toggle-pill ${on ? 'on' : ''}`,
      onclick: () => { opts.start = addDays(today, -r.back); opts.end = addDays(today, r.fwd); buildToolbar(); load(); },
    }, r.label);
  };
  setChildren(els.toolbar,
    h('div', { class: 'group seg' }, h('span', { class: 'bar-label' }, 'Show'), RANGES.map(quick)),
    h('label', {}, 'or from', start), h('label', {}, 'to', end),
    h('label', { title: 'Movements ticked "Potential — not yet firm"' }, pot, 'Include potential deals'),
    h('label', {}, 'Chart', mode),
    h('div', { class: 'spacer' }),
    h('button', { class: 'btn primary', title: 'Enter the physical month-end gauge for each tank', onclick: () => gaugeModal() }, 'Enter month-end gauge…'));
}

// ---------------------------------------------------------------- charts

function renderChart() {
  if (!data) return;
  if (opts.mode === 'each') renderTankCharts();
  else renderCombinedChart();
}

/** One small chart per tank: balance against that tank's own safe fill and min circulation. */
function renderTankCharts() {
  const days = data.days;
  const n = days.length;
  const ti = days.findIndex((d) => d.date === data.today);
  const cols = 3;
  const W = Math.max(280, Math.floor((els.chart.clientWidth - 20 - (cols - 1) * 16) / cols));
  const H = 132;
  const M = { l: 6, r: 6, t: 8, b: 18 };
  const x = (i) => M.l + (n <= 1 ? 0 : (i * (W - M.l - M.r)) / (n - 1));
  const x0 = M.l, x1 = W - M.r, yb = H - M.b;
  const tip = h('div', { class: 'chart-tip hidden' });

  const cards = data.tanks.map((t, k) => {
    const vals = days.map((d) => d.balances[t.id]);
    const yMax = Math.max(t.gross_safe_fill * 1.18, ...vals.map((v) => v * 1.06));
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
    g.append(svg('text', { x: x0 + 4, y: yNet - 4, class: 'lim over' }, `Safe fill ${fmtNum(t.gross_safe_fill)}`));
    if (yb - yMin > 3) g.append(svg('text', { x: x0 + 4, y: yMin - 3, class: 'lim under' }, `Min circ ${fmtNum(t.min_circ)}`));

    if (ti >= 0) {
      g.append(svg('line', { x1: x(ti), x2: x(ti), y1: M.t, y2: yb, class: 'today' }));
      const nearRight = x(ti) > W - 90;
      g.append(svg('text', { x: x(ti) + (nearRight ? -4 : 4), y: yb - 4, class: 'today-label', 'text-anchor': nearRight ? 'end' : 'start' },
        nearRight ? 'today' : 'today · projected →'));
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
      if (d.gauges?.[t.id]) g.append(svg('circle', { cx: x(i), cy: y(vals[i]), r: 3.4, fill: '#fff', stroke: color, 'stroke-width': 2 }));
    });

    g.append(svg('text', { x: x0, y: H - 4, class: 'tick' }, fmtDate(days[0].date)));
    g.append(svg('text', { x: x1, y: H - 4, class: 'tick', 'text-anchor': 'end' }, fmtDate(days[n - 1].date)));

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
        d.moves.length ? h('div', { class: 'tip-moves' }, d.moves.slice(0, 4).map((m) => h('div', {}, (m.description || m.code).split('\n')[0].slice(0, 60)))) : null);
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
    return h('div', { class: `mini ${over ? 'danger' : under ? 'warning' : ''}` },
      h('div', { class: 'mini-head' },
        h('b', {}, t.id), h('span', { class: `grade-tag grade-${t.grade}` }, t.grade),
        ti >= 0 ? h('span', { class: 'muted' }, `${fmtNum(vals[ti])} bbl today`) : null,
        status),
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
      d.moves.length ? h('div', { class: 'tip-moves' }, d.moves.slice(0, 4).map((m) => h('div', {}, (m.description || m.code).split('\n')[0].slice(0, 60)))) : null);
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
  const tanks = data.tanks;
  const head = h('thead', {}, h('tr', {},
    h('th', {}, 'Date'), h('th', {}, 'Movements'),
    tanks.map((t) => h('th', { class: 'num', title: `Gross safe fill ${fmtNum(t.gross_safe_fill)} · min circulation ${fmtNum(t.min_circ)}` },
      t.id, h('div', { class: `th-grade grade-text-${t.grade}` }, t.grade))),
    h('th', { class: 'num total' }, 'LSFO', h('div', { class: 'th-grade' }, 'total')),
    h('th', { class: 'num total' }, 'HSFO', h('div', { class: 'th-grade' }, 'total'))));
  const body = h('tbody', {}, data.days.map((d, i) => {
    const prev = data.days[i - 1];
    const dt = parseISO(d.date);
    const weekend = dt.getDay() === 0 || dt.getDay() === 6;
    const cls = [
      d.gauges ? 'gauge-row' : '', weekend ? 'weekend' : '',
      d.date === data.today ? 'today-day' : d.date < data.today ? 'past' : '',
      d.moves.length ? 'has-moves' : 'quiet',
    ].join(' ');
    const first = d.moves[0];
    return h('tr', {
      class: cls,
      title: d.moves.length ? `${d.moves.map((m) => `${m.code}${m.potential ? ' (potential)' : ''}: ${(m.description || '').split('\n')[0]}`).join('\n')}\n\nClick to see these on the Operations Board` : '',
      onclick: () => { if (d.moves.length) document.dispatchEvent(new CustomEvent('show-date', { detail: d.date })); },
    },
      h('td', { class: 'date-cell' }, h('span', { class: 'dow' }, dow(d.date)), fmtDate(d.date),
        d.date === data.today ? h('span', { class: 'rel-tag today' }, 'Today') : null,
        d.gauges ? h('span', { class: 'g-tag', title: 'Month-end gauge entered' }, 'Gauge') : null),
      h('td', { class: 'moves-cell' }, first
        ? [h('span', {}, (first.description || first.code).split('\n')[0]), d.moves.length > 1 ? h('span', { class: 'more' }, ` +${d.moves.length - 1}`) : null]
        : null),
      tanks.map((t) => {
        const gg = d.gauges?.[t.id];
        const delta = prev && !gg ? d.balances[t.id] - prev.balances[t.id] : 0;
        const st = d.states[t.id];
        return h('td', {
          class: `num bal ${st || ''}`,
          title: gg ? `Gauged ${fmtNum(gg.gauged_bbl, 2)}\nBook ${fmtNum(gg.prior_book_bbl, 2)}\nVariance ${fmtSigned(gg.variance_bbl, 2)}`
            : st === 'danger' ? `${fmtNum(d.balances[t.id] - t.gross_safe_fill)} over gross safe fill`
            : st === 'warning' ? `${fmtNum(t.min_circ - d.balances[t.id])} under min circulation` : '',
        },
          Math.abs(delta) >= 0.5 ? h('span', { class: `delta ${delta > 0 ? 'pos' : 'neg'}` }, fmtSigned(delta)) : null,
          fmtNum(d.balances[t.id]));
      }),
      h('td', { class: 'num total' }, fmtNum(d.lsfo)), h('td', { class: 'num total' }, fmtNum(d.hsfo)));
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
          : h('span', { class: 'small muted' }, 'net gain / loss ', h('b', { class: net < 0 ? 'neg' : 'pos' }, fmtSigned(net, 2))),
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

  setChildren(els.split,
    h('div', { class: 'panel' },
      h('h3', {}, 'Daily end-of-day balances',
        h('span', { class: 'small muted' }, 'small figure = that day\'s change'),
        h('span', { class: 'legend' },
          h('span', {}, h('span', { class: 'sw over' }), 'over gross safe fill'),
          h('span', {}, h('span', { class: 'sw under' }), 'under min circulation'))),
      h('div', { class: 'scroll' }, h('table', { class: 'grid ledger' }, head, body))),
    h('div', { class: 'panel' },
      h('h3', {}, 'Month-end gauges', h('span', { class: 'small muted' }, 'physical vs book')),
      h('div', { class: 'scroll' }, gaugeList.length ? gaugeList : h('div', { class: 'empty' }, 'No gauges yet. Use "Enter month-end gauge…" above.'))));
  const scroller = els.split.querySelector('.scroll');
  const todayRow = scroller?.querySelector('tbody tr.today-day');
  if (todayRow) scroller.scrollTop = Math.max(0, todayRow.offsetTop - 140);
}

function lastDayOfPrevMonth(today) {
  const d = parseISO(today);
  return iso(new Date(d.getFullYear(), d.getMonth(), 0));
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
