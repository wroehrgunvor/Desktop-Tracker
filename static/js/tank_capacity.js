import { fmtDate, fmtDay, fmtNum, h, parseNumber, setChildren } from './util.js';

// Place the parcel last on the start date. All subsequent movement balances
// and closes shift by the same amount. Gauges would break that assumption.
export function checkParcel(row, from, quantity, receive) {
  const { tank, points, first } = row;
  const { gross_safe_fill: cap, min_circ: min } = tank;
  const delta = receive ? quantity : -quantity;
  const days = points.filter(p => p.date >= from);
  if (!days.length || !first || from < first) return { unavailable: 'No opening history' };
  // A physical gauge supersedes the book close, including same-day moves.
  const reset = days.findLast(p => p.gauge);
  if (reset) return { unavailable: `Gauge ${fmtDate(reset.date)} · start later` };
  if (!Number.isFinite(cap) || !Number.isFinite(min) || cap < min) return { unavailable: 'Check tank limits' };
  let low = Infinity, high = -Infinity, earliest = null, firstIssue = null, worst = 0;
  const trial = days.map((p, index) => {
    const close = p.close + delta;
    const day = { date: p.date, base: p.close, close, breach: '', gap: 0 };
    const check = (level, moveId) => {
      low = Math.min(low, level);
      high = Math.max(high, level);
      const over = level + delta - cap, under = min - level - delta;
      const gap = Math.max(over, under);
      if (gap <= 1e-6) return;
      worst = Math.max(worst, gap);
      if (!day.breach) Object.assign(day, { gap, moveId, level, breach: over > under ? 'over' : 'under' });
    };
    if (index) for (const step of p.steps || []) check(step.level, step.id);
    check(p.close);
    return day;
  });
  for (let i = trial.length - 1; i >= 0; i--) {
    const day = trial[i];
    // The parcel may arrive after an intraday pinch on its own start date.
    if (!firstIssue && day.close >= min - 1e-6 && day.close <= cap + 1e-6) earliest = day.date;
    if (day.breach) firstIssue = day;
  }
  const lower = Math.ceil(Math.max(0, receive ? min - low : high - cap) - 1e-6);
  const upper = Math.floor((receive ? cap - high : low - min) + 1e-6);
  return {
    trial, earliest, firstIssue, worst, lower, upper,
    startRoom: receive ? cap - days[0].close : days[0].close - min,
    inactive: tank.is_active_lease === 0 || tank.is_active_lease === false,
  };
}

// Intersect the admissible ranges of A and (parcel − B). Choosing the midpoint
// leaves adjustment room either way. Never combine grades or inactive leases.
export function splitOptions(checks, quantity) {
  const options = [];
  const valid = checks.filter(r => !r.unavailable && !r.inactive && r.t.grade && r.upper > 0 && r.upper >= r.lower);
  for (const [i, a] of valid.entries()) {
    for (const b of valid.slice(i + 1)) {
      if (a.t.grade !== b.t.grade || !a.firstIssue || !b.firstIssue) continue;
      const low = Math.max(a.lower, quantity - b.upper);
      const high = Math.min(a.upper, quantity - b.lower);
      if (low > high || high <= 0 || low >= quantity) continue;
      const first = Math.min(high, Math.max(low, Math.round((low + high) / 2)));
      if (first <= 0 || first >= quantity) continue;
      options.push({ grade: a.t.grade, room: high - low, draws: [
        { id: a.t.id, bbl: first }, { id: b.t.id, bbl: quantity - first },
      ] });
    }
  }
  return options.sort((a, b) => b.room - a.room);
}

export function capacityPanel(data, opts, select, inspect, openTank) {
  const { start, end, today } = data;
  if (data.days.some(d => d.moves.some(m => !m.after_bbl))) {
    return h('div', { class: 'empty' }, 'Restart Scylla to load movement-by-movement balances for Parcel check.');
  }
  const from = opts.asOf || (today < start ? start : today > end ? end : today);
  const move = h('select', { 'aria-label': 'Parcel direction', value: opts.direction,
    onchange: () => { opts.direction = move.value; draw(); } },
    h('option', { value: 'in' }, 'Receive'), h('option', { value: 'out' }, 'Withdraw'));
  const qty = h('input', { class: 'pc-qty', inputmode: 'decimal', value: fmtNum(opts.parcel, 3),
    'aria-label': 'Parcel barrels', oninput: () => draw(), onblur: () => {
      if (parseNumber(qty.value) === opts.parcel) qty.value = fmtNum(opts.parcel, 3);
    } });
  const date = h('input', { type: 'date', value: from, min: start, max: end,
    onchange: () => date.value && date.validity.valid ? select({ asOf: date.value }) : (date.value = from) });
  const grade = h('select', { 'aria-label': 'Tank grade', value: opts.grade,
    onchange: () => { opts.grade = grade.value; draw(); } },
    h('option', { value: '' }, 'All grades'),
    [...new Set(data.tanks.map(t => t.grade))].map(g => h('option', { value: g }, g)));
  const host = h('div', { class: 'pc-scroll' });
  const summary = h('strong', { role: 'status' });
  const hint = h('div', { class: 'pc-hint', role: 'status' });
  const splits = h('div', { class: 'pc-splits' });
  function draw(selected = '') {
    setChildren(splits);
    hint.textContent = '';
    const n = parseNumber(qty.value);
    const receive = opts.direction === 'in';
    if (!(n > 0 && n <= Number.MAX_SAFE_INTEGER) || Math.round(n * 1000) / 1000 !== n) {
      summary.textContent = '';
      setChildren(host, h('div', { class: 'empty' }, 'Enter a positive parcel size in bbl, up to three decimal places.'));
      return;
    }
    opts.parcel = n;
    const tanks = data.usage.rows.filter(r => !opts.grade || r.tank.grade === opts.grade);
    const checks = tanks.map(r => ({ t: r.tank, ...checkParcel(r, from, n, receive) }));
    const fits = checks.filter(r => !r.unavailable && !r.inactive && !r.firstIssue);
    summary.textContent = `${fits.length} active ${fits.length === 1 ? 'tank fits' : 'tanks fit'} through ${fmtDate(end)}`;
    const pairs = splitOptions(checks, n).filter(p => !fits.some(r => r.t.grade === p.grade));
    const pair = pairs[selected];
    const preview = pair ? pair.draws.map(({ id, bbl }) => {
      const row = tanks.find(r => r.tank.id === id);
      return { t: row.tank, amount: bbl, ...checkParcel(row, from, bbl, receive) };
    }) : checks;
    if (pairs.length) {
      const describe = p => p.draws.map(d => `${d.id}: ${fmtNum(d.bbl, 3)}`).join(' + ');
      setChildren(splits, h('b', {}, 'Two-tank alternatives'),
        h('select', { 'aria-label': 'Same-grade parcel splits',
          title: 'Active tanks of the same grade, ordered by flexibility. Each draw keeps all closes inside limits.',
          onchange: e => draw(e.target.value) },
        h('option', { value: '', selected: !pair }, `Compare single tanks · ${pairs.length} split options`),
        pairs.map((p, i) => h('option', { value: String(i), selected: p === pair }, `${p.grade} · ${describe(p)} bbl`))),
        pair ? h('button', { class: 'linkbtn', onclick: () => draw() }, 'Show single tanks') :
          h('button', { class: 'linkbtn', onclick: () => draw('0') }, `Preview ${describe(pairs[0])} bbl`));
    }
    if (pair) summary.textContent = `Split · ${fmtNum(n, 3)} bbl through ${fmtDate(end)}`;
    const rows = preview.map(r => {
      const { t, firstIssue: issue, trial, earliest, upper, lower } = r;
      const name = h('th', { scope: 'row' },
        h('button', { class: 'linkbtn', onclick: () => openTank(t.id) }, t.id),
        h('small', {}, `${t.grade}${t.is_active_lease === 0 || t.is_active_lease === false ? ' · inactive' : ''}`),
        pair ? h('b', { class: 'pc-draw' }, `${receive ? '+' : '−'}${fmtNum(r.amount, 3)} bbl`) : null);
      if (r.unavailable) return h('tr', {}, name, h('td', { colspan: 6, class: 'muted' }, r.unavailable));
      const jump = (day, label) => h('button', { class: 'linkbtn', onclick: () => inspect(day.date, t.id, day.moveId) }, label);
      const describe = d => `${t.id} · ${fmtDay(d.date)} · ${d.moveId ? 'After move' : 'Close'} ` +
        `${fmtNum(d.level ?? d.base, 3)} → ${fmtNum(d.level == null ? d.close : d.level + d.close - d.base, 3)} bbl` +
        (d.breach ? ` · ${fmtNum(d.gap, 3)} ${d.breach === 'over' ? 'above safe fill' : 'below min circ'}` : ' · inside limits');
      const ribbon = h('div', { class: 'pc-ribbon', role: 'img',
        'aria-label': `Trial closes for ${t.id}, ${issue ? describe(issue) : 'all within limits'}` },
        trial.map(d => h('i', { class: d.breach || 'inside',
          onmouseenter: () => { hint.textContent = describe(d); }, onclick: () => inspect(d.date, t.id, d.moveId) })));
      ribbon.onmouseleave = () => { hint.textContent = ''; };
      return h('tr', { dataset: { tank: t.id }, class: r.inactive ? 'pc-inactive' : '' }, name,
        h('td', { class: 'num' }, fmtNum(trial[0].base), h('small', {}, `→ ${fmtNum(trial[0].close)}`)),
        h('td', { class: 'num' }, fmtNum(r.startRoom)),
        h('td', { class: 'num' }, h('b', {}, upper < lower || upper <= 0 ? 'None' :
          lower > 0 ? `${fmtNum(lower)}–${fmtNum(upper)}` : `≤ ${fmtNum(upper)}`)),
        h('td', { class: 'pc-strip' }, ribbon),
        h('td', { class: `pc-verdict ${issue?.breach || 'inside'}` },
          issue ? [jump(issue, `${fmtDate(issue.date)} · ${issue.breach === 'over' ? 'Over fill' : 'Below min'}`),
            h('small', {}, `Worst gap ${fmtNum(Math.ceil(r.worst))} bbl`)] : r.inactive ? 'Inactive lease' : 'Fits full period'),
        h('td', {}, r.inactive ? '—' : !earliest ? 'No fit' : earliest === from ? fmtDate(from) :
          h('button', { class: 'btn xs', title: `Retest all tanks starting ${fmtDay(earliest)}`,
            onclick: () => select({ asOf: earliest }) }, `${fmtDate(earliest)} →`)));
    });
    setChildren(host, h('table', { class: 'pc-table' }, h('thead', {}, h('tr', {},
      h('th', {}, 'Tank'), h('th', { class: 'num' }, `${fmtDate(from)} · bbl`, h('small', {}, 'Book → trial')),
      h('th', { class: 'num' }, receive ? 'Ullage' : 'Above min', h('small', {}, 'On start date')),
      h('th', { class: 'num', title: 'Whole-barrel range keeping every trial close within both limits' }, 'Parcel range', h('small', {}, 'Full period · bbl')),
      h('th', {}, h('div', { class: 'pc-axis' }, fmtDate(from), h('span', {}, 'Daily limit check'), fmtDate(end))),
      h('th', {}, 'First conflict'), h('th', {}, 'First fit'))), h('tbody', {}, rows)));
  }
  draw();
  return h('div', { class: 'parcel-check' },
    h('div', { class: 'usage-heading' }, h('h2', {}, 'Parcel check'), move, h('label', {}, qty, ' bbl'),
      h('label', {}, 'On ', date), grade, summary),
    h('div', { class: 'pc-caption' }, `Parcel added last on ${fmtDate(from)}. Checks every later movement and close through ${fmtDate(end, true)}. `,
      `${data.include_potential ? 'Includes potential' : 'Firm only'} · Volume only. Nothing is scheduled.`),
    host, splits, h('div', { class: 'usage-key' }, h('span', {}, 'Select a day to inspect book movements'),
      h('span', { class: 'inside' }, 'Within limits'), h('span', { class: 'under' }, 'Below min circ'),
      h('span', { class: 'over' }, 'Above safe fill'), hint));
}
