import { addDays, fmtDate, fmtDay, fmtNum, fmtSigned, h, setChildren, svg } from './util.js';
import { rolling, WINDOWS } from './tank_usage.js';

const barrels = value => value == null ? '—' : fmtNum(value);
const percent = ratio => ratio == null ? '—' : `${fmtNum(ratio * 100, 1)}%`;
const turns = stats => stats?.turns == null ? '—' : `${fmtNum(stats.turns, 2)}×`;
const td = (cls, ...content) => h('td', { class: cls }, ...content);
const sub = (...content) => h('small', {}, ...content);

function volumeCell(stats, incoming) {
  if (!stats) return td('num', '—');
  const total = incoming ? stats.incoming : stats.outgoing;
  const plan = incoming ? stats.plannedIn : stats.plannedOut;
  return h('td', {
    class: 'num',
    title: `${fmtNum(total - plan)} bbl actual · ${fmtNum(plan)} bbl planned`,
  }, fmtNum(total), plan > 0 ? sub(`${fmtNum(plan)} plan`) : null);
}

function comparison(current, previous, metric) {
  if (current?.[metric] == null || previous?.[metric] == null) return null;
  const fill = metric === 'fill';
  const diff = (current[metric] - previous[metric]) * (fill ? 100 : 1);
  const dp = fill ? 1 : 2;
  const delta = Math.abs(diff) < 0.5 * 10 ** -dp ? 'Unchanged' : `${fmtSigned(diff, dp)}${fill ? ' pp' : '×'}`;
  return h('small', { class: 'usage-delta',
    title: `Prior ${previous.days} days: ${fill ? percent(previous.fill) : turns(previous)}`,
  }, delta);
}

function fillCell(stats, previous) {
  if (stats?.fill == null) return td('num', '—');
  const width = Math.min(100, Math.max(0, stats.fill * 100));
  return td('num', h('div', { class: 'usage-fill' },
    h('span', { class: 'usage-track' }, h('i', { style: { width: `${width}%` } })),
    h('b', { class: stats.fill > 1 || stats.fill < 0 ? 'neg' : '' }, percent(stats.fill))),
    comparison(stats, previous, 'fill'));
}

function limitCell({ points, tank }, from, inspect) {
  const day = points.find(p => p.date >= from && (p.state || p.breach));
  if (!day) return td('usage-limit', 'Within limits');
  const level = day.breach?.level ?? day.close;
  const over = level > tank.gross_safe_fill;
  const gap = over ? level - tank.gross_safe_fill : tank.min_circ - level;
  return td(`usage-limit ${over ? 'danger' : 'warning'}`, h('button', { class: 'linkbtn',
    title: 'Inspect this day in the tank ledger', onclick: () => inspect(day.date, tank.id, day.breach?.id) },
    `${fmtNum(Math.ceil(gap))} ${over ? 'over' : 'below min'}`), sub(fmtDate(day.date), !day.state ? ' · intraday' : ''));
}

function trend(row, stats, context) {
  const { days, offset, today, index, window, select, tip, cursors } = context;
  const points = row.points.slice(offset);
  const cap = row.tank.gross_safe_fill;
  const W = 400, H = 40;
  const x = i => days.length === 1 ? W / 2 : i * W / (days.length - 1);
  const y = value => Math.max(2, Math.min(H - 2, 35 - 30 * value / (cap || 1)));
  const path = (d, cls) => svg('path', { d, class: cls, 'vector-effect': 'non-scaling-stroke' });
  const graph = svg('svg', { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: 'none', 'aria-hidden': 'true' });
  const future = days.findIndex(day => day.date > today);
  if (future >= 0) {
    const start = future ? x(future - 1) : 0;
    graph.append(svg('rect', { x: start, y: 0, width: W - start, height: H, fill: '#eff4f8' }));
  }
  graph.append(path(`M0 5H${W}`, 'usage-cap'));
  if (row.tank.min_circ) graph.append(path(`M0 ${y(row.tank.min_circ)}H${W}`, 'usage-min'));
  let close = '', mean = '', first = -1;
  points.forEach((p, i) => {
    const s = stats[i + offset];
    if (!s) return;
    const px = x(i).toFixed(2);
    if (first < 0) first = i;
    close += i === first ? `M${px} ${y(p.close)}` : `H${px}V${y(p.close)}`;
    mean += `${i === first ? 'M' : 'L'}${px} ${y(s.average)}`;
  });
  if (close) {
    graph.append(path(`${close}V35H${x(first)}Z`, 'usage-area'), path(close, 'usage-close'), path(mean, 'usage-mean'));
  }
  points.forEach((p, i) => {
    if (!stats[i + offset] || (!p.state && !p.breach && !p.gauge)) return;
    const level = p.breach?.level ?? p.close;
    graph.append(svg('circle', { cx: x(i), cy: y(level), r: 2.2,
      fill: level > cap ? '#bd2028' : p.state || p.breach ? '#aa5800' : '#fff',
      stroke: p.state || p.breach ? 'none' : '#253846' }));
  });
  graph.append(path(`M${x(index)} 0V${H}`, 'usage-anchor'));
  if (stats[index + offset]) graph.append(svg('circle', {
    cx: x(index), cy: y(points[index].close), r: 3, fill: '#0b2039', stroke: '#fff',
  }));
  const cursor = path('', 'usage-cursor');
  graph.append(cursor);
  cursors.push(cursor);
  const pick = e => {
    const rect = graph.getBoundingClientRect();
    return Math.min(days.length - 1, Math.max(0, Math.round((e.clientX - rect.left) / rect.width * (days.length - 1))));
  };
  const cell = td('usage-trend', graph);
  cell.addEventListener('mousemove', e => {
    const i = pick(e), p = points[i], s = stats[i + offset];
    for (const line of cursors) line.setAttribute('d', `M${x(i)} 0V${H}`);
    const pair = (label, text) => h('div', { class: 'r' }, label, h('b', {}, text));
    setChildren(tip, h('div', { class: 'tip-title' },
      `${row.tank.id || 'Active leases'} · ${fmtDay(p.date)}${p.date > today ? ' · projected' : ''}${p.gauge ? ' · gauge' : ''}`),
      s ? [
        pair('Closing balance', `${barrels(p.close)} bbl`),
        p.breach ? pair('First breach', `${barrels(p.breach.level)} bbl`) : null,
        pair(`${s.days}d average`, `${barrels(s.average)} bbl`),
        pair('Average fill', percent(s.fill)),
        pair(`${s.days}d out`, `${barrels(s.outgoing)} bbl`),
        pair('Inventory turns', turns(s)),
        s.days < window ? `Only ${s.days} of ${window} days tracked` : null,
      ] : 'No balance history',
      h('div', { class: 'tip-moves' }, 'Click to end the window here'));
    tip.classList.remove('hidden');
    tip.style.left = `${Math.max(4, Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8))}px`;
    tip.style.top = `${Math.max(4, Math.min(e.clientY + 12, innerHeight - tip.offsetHeight - 8))}px`;
  });
  cell.addEventListener('mouseleave', () => {
    tip.classList.add('hidden');
    for (const line of cursors) line.setAttribute('d', '');
  });
  cell.addEventListener('click', e => select({ asOf: days[pick(e)].date }));
  return cell;
}

export function utilizationPanel(data, opts, select, openTank, inspect) {
  const { days, start, end, today, offset, usage } = data;
  const window = opts.window;
  const requested = opts.asOf || today;
  const asOf = requested < start ? start : requested > end ? end : requested;
  const index = days.findIndex(day => day.date === asOf);
  const priorDates = `${fmtDate(addDays(asOf, 1 - 2 * window))} – ${fmtDate(addDays(asOf, -window))}`;
  const tip = h('div', { class: 'chart-tip hidden' });
  const context = { days, offset, today, index, window, select, tip, cursors: [] };
  const heading = h('div', { class: 'usage-heading' },
    h('h2', {}, 'Asset utilization'),
    h('div', { class: 'group seg', role: 'group', 'aria-label': 'Trailing calendar days' },
      WINDOWS.map(n => h('button', {
        class: `toggle-pill ${window === n ? 'on' : ''}`, 'aria-pressed': String(window === n),
        onclick: () => select({ window: n }),
      }, `${n}d`))),
    h('label', {}, 'Through ', h('input', {
      type: 'date', value: asOf, min: start, max: end, onchange: e => {
        if (e.target.value && e.target.validity.valid) select({ asOf: e.target.value });
        else e.target.value = asOf;
      },
    })),
    asOf !== today && start <= today && end >= today
      ? h('button', { class: 'btn xs', onclick: () => select({ asOf: null }) }, 'Today') : null,
    h('span', { class: `usage-basis ${asOf > today ? 'forecast' : ''}` },
      `${asOf > today ? 'Projected' : 'Book'} · ${fmtDate(addDays(asOf, 1 - window))} – ${fmtDate(asOf)} · ${data.include_potential ? 'includes potential' : 'firm only'}`),
    h('select', { 'aria-label': 'Order utilization', value: opts.order, onchange: e => select({ order: e.target.value }) },
      [['tank', 'Tank order'], ['breach', 'First limit breach'], ['turns', 'Lowest turns'], ['idle', 'Most idle days'], ['fill', 'Lowest avg fill']]
        .map(([key, label]) => h('option', { value: key }, label))),
    h('button', { class: 'linkbtn', 'aria-expanded': String(opts.showMath), onclick: () => select({ showMath: !opts.showMath }) },
      opts.showMath ? 'Hide definitions' : 'How it’s calculated'));

  const th = (text, title, cls = 'num') => h('th', { class: cls, title, scope: 'col' }, text);
  const head = h('thead', {}, h('tr', {},
    th('Tank', 'Open specifications and movement history', ''),
    th('Close · bbl', `Closing stock on ${fmtDay(asOf)}`),
    th(h('div', { class: 'usage-axis' }, fmtDate(start), h('span', {}, 'Balance'), h('span', {}, `${window}d avg`), fmtDate(end)),
      'Click any trend to change the end date for all tanks', 'usage-plot-head'),
    th('Avg · bbl', 'Mean daily closing balance'),
    th('Avg fill', 'Average balance ÷ gross safe fill'),
    th('In · bbl', 'Receipts and transfers in during the window'),
    th('Out · bbl', 'Withdrawals and transfers out during the window'),
    th('Turns', 'Outbound barrels ÷ average inventory for this window'),
    th('Idle days', 'Days without a receipt or withdrawal'),
    th('First breach', `First movement or closing breach from ${fmtDay(asOf)} through ${fmtDay(end)}`, 'usage-limit')));

  const seriesByTank = new Map([...usage.rows, usage.fleet].map(row => [row, rolling(row, window)]));
  const rank = row => {
    const s = seriesByTank.get(row)[offset + index];
    if (!s) return Infinity;
    if (opts.order === 'breach') {
      const i = row.points.findIndex(p => p.date >= asOf && (p.state || p.breach));
      return i < 0 ? Infinity : i;
    }
    return opts.order === 'idle' ? -s.idle : s[opts.order] ?? Infinity;
  };
  const rows = [...usage.rows];
  if (opts.order !== 'tank') rows.sort((a, b) => rank(a) - rank(b));
  function line(row, fleet = false) {
    const t = row.tank;
    const series = seriesByTank.get(row);
    const s = series[offset + index];
    const prior = series[offset + index - window];
    const previous = prior?.days === window && s?.days === window ? prior : null;
    const point = row.points[offset + index];
    const inactive = !fleet && t.is_active_lease != null && !t.is_active_lease;
    return h('tr', { class: inactive ? 'usage-inactive' : '', dataset: { tank: t.id || 'fleet' } },
      h('th', { scope: 'row', title: `Gross safe fill ${barrels(t.gross_safe_fill)} bbl` },
        fleet ? ['Active leases', sub(`${usage.activeCount} tanks`)] :
          [h('button', { class: 'linkbtn', title: `Open ${t.id} specs and history`, onclick: () => openTank(t.id) }, t.id, ' ›'),
            sub(h('i', { class: `grade-dot grade-${t.grade}` }), t.grade, inactive ? ' · inactive' : '')]),
      td(`num usage-stock ${point.state || ''}`, s ? barrels(point.close) : '—',
        s && t.gross_safe_fill > 0 ? sub(percent(point.close / t.gross_safe_fill)) : null),
      trend(row, series, context),
      td('num', barrels(s?.average), !s ? sub('No history') : s.days < window ? sub(`${s.days}/${window} days`) : null),
      fillCell(s, previous), volumeCell(s, true), volumeCell(s, false),
      td('num usage-turns', h('span', {}, turns(s)),
        s && s.turns == null ? sub('Check stock') : comparison(s, previous, 'turns')),
      td('num', s ? `${s.idle} / ${s.days}` : '—'),
      fleet || !s ? td('usage-limit', '—') : limitCell(row, asOf, inspect));
  }
  return h('div', { class: 'usage' }, heading,
    opts.showMath ? h('div', { class: 'usage-math' },
      h('div', {}, h('b', {}, 'Average fill. '), 'Mean daily close ÷ gross safe fill. Quiet days count. Short windows start at the first gauge or nonzero movement and show days covered. Changes in fill (percentage points) and turns require two complete windows.'),
      h('div', {}, h('b', {}, 'Inventory turns. '), 'Outbound bbl ÷ mean daily close, not annualized. Actuals replace plans; smaller plan figures are included in totals. Gauge changes never count as flow. Negative closes or a zero mean suppress turns.'),
      h('div', {}, h('b', {}, 'Active leases. '), 'Current active tanks only, from their first shared day. Transfers count at each tank but net within each movement for the fleet. Mixed net flows are marked planned. Idle days have no flow across the relevant boundary.')) : null,
    h('div', { class: 'usage-scroll' },
      h('table', { class: 'usage-table', 'aria-label': `Tank utilization over ${window} days through ${asOf}` },
        head, h('tbody', {}, rows.map(row => line(row))), h('tfoot', {}, line(usage.fleet, true)))),
    h('div', { class: 'usage-key' },
      h('span', {}, 'Click a trend to change the date'),
      h('span', { class: 'usage-shade' }, 'Forecast'),
      h('span', { class: 'usage-alert' }, 'Over fill / below minimum'),
      h('span', {}, `Changes vs ${priorDates}`),
      h('span', {}, 'Turns = out ÷ average stock'),
      h('span', {}, 'Actuals where entered, otherwise plan')),
    tip);
}
