// The server owns scenario volumes, property models, constraints and target judgments.
// The browser chooses a returned point; it never interpolates a recipe or a property.
import { h, svg, fmtNum, options } from './util.js';

const METRICS = {
  visc50: ['Viscosity @ 50°C', 'cSt'], sulfur: ['Sulfur', 'wt%'], api: ['API gravity', '°API'],
  cost_per_bbl: ['Blend cost', '$/bbl'], margin_per_bbl: ['Margin', '$/bbl'],
  net_sell_per_bbl: ['Net sale price', '$/bbl'], slider_adj_per_bbl: ['Price adjustment', '$/bbl'],
  flash_f: ['Flash point', '°F'], pour_f: ['Pour point', '°F'], alsi: ['Al + Si', 'mg/kg'],
  water: ['Water', 'vol%'], density: ['Density @ 15°C', 'kg/m³'], ccai: ['CCAI', 'index'],
  bsw: ['BS&W', 'vol%'], ash: ['Ash', 'wt%'], carbon: ['Carbon residue', 'wt%'],
  visc40: ['Viscosity @ 40°C', 'cSt'], visc100: ['Viscosity @ 100°C', 'cSt'],
};
const finite = Number.isFinite;
const isPct = n => finite(n) && n >= 0 && n <= 100;
const isVolume = n => finite(n) && n >= 0;
const show = n => finite(n) ? String(n) : '—';
function pctText(n) {
  if (!isPct(n)) return '—';
  const rounded = +n.toFixed(3);
  return `${n === rounded ? '' : '≈ '}${rounded}%`; // display only; never used to look up or request a point
}
const coverageText = n => !isPct(n) ? '—' : n > 99.99 && n < 100 ? '>99.99%' : n > 0 && n < .01 ? '<0.01%' : `${+n.toFixed(2)}%`;
const volText = n => isVolume(n) ? `${fmtNum(n, 3)} bbl` : '—';
const valueOf = (p, key) => p?.values?.[key];
const unitValue = (n, unit) => finite(n) ? `${show(n)} ${unit}`.trim() : '—';
const nameOf = (c, i) => c?.label || c?.name || c?.source_kind || `Stream ${i + 1}`;

function metricsFor(s) {
  const metrics = { ...METRICS };
  for (const [k, m] of Object.entries(s.metric_meta ?? {})) {
    if (!(k in metrics) && m?.label && !['tsp','tsa','tse','sediment'].includes(k)) metrics[k] = [m.label, m.unit ?? ''];
  }
  return metrics;
}

// Browser-only workbook fallback consumes the same returned scenarios as the charts.
export function sensitivitySheet(s, components, viscLabel) {
  const core = ['visc50', 'sulfur', 'api', 'flash_f', 'pour_f', 'alsi', 'water', 'cost_per_bbl'];
  const points = s.points ?? [];
  const metrics = metricsFor(s);
  const keys = [...core, ...Object.keys(metrics).filter(k => !core.includes(k) && points.some(p =>
    finite(p.values[k]) || hasBounds(p.by_key[k])))];
  const headers = ['Scenario', 'Stream A share of variable pool (%)',
    ...components.map((c, i) => `Stream ${i + 1}: ${nameOf(c, i)} (gross bbl)`), 'Modeled net blend (bbl)',
    ...keys.map(k => `${metrics[k][0]} (${metrics[k][1]})`), 'Price coverage (%)', 'Model status',
    'Quantity blockers', 'Missing / unverified metrics', 'Sediment verification'];
  const rows = [{ s: 3, cells: headers }, ...points.map(p => {
    const marked = [p.pct === s.current_pct && 'Current', p.pct === s.preview_pct && 'Preview'].filter(Boolean);
    const missing = keys.filter(k => !finite(p.values[k]) || p.by_key[k]?.status === 'unverified')
      .map(k => `${metrics[k][0]}: ${!finite(p.values[k]) ? 'not modeled' : 'unverified'}`);
    const sed = ['tsp', 'tsa', 'tse', 'sediment'].filter(k => p.by_key[k]);
    return { cells: [marked.join(' + ') || 'Modeled', p.pct, ...p.volumes_bbl, p.net_bbl,
      ...keys.map(k => p.values[k]), p.by_key.cost_per_bbl?.coverage_pct, p.status, p.issues.join('; '),
      [...missing, ...(p.other_unverified_targets ?? []).map(k => `${k}: unverified contract target`)].join('; '),
      sed.length ? `Unverified (${sed.join(', ')}); representative blend lab test required.` : ''] };
  }), { cells: [] }, { s: 3, cells: ['Sensitivity settings', 'Value'] }];
  const src = i => components[i] ? nameOf(components[i], i) : null;
  for (const [k,v] of Object.entries({ Mode: s.mode, 'Stream A': src(s.comp_a_idx),
    'Exchange with': s.mode === 'pair' ? src(s.comp_b_idx) : 'Active adjustable streams in their current proportions',
    'Variable pool (gross bbl)': s.pool_bbl, 'Whole recipe (gross bbl)': s.total_bbl,
    'Viscosity model': viscLabel, 'Unavailable reason': s.reason })) rows.push({ cells: [k,v] });
  return { rows, widths: headers.map((_, i) => i >= headers.length - 3 ? 48 : 25) };
}

function envelopeBounds(envelope, key) {
  const temp = /^(flash|pour)_f$/.exec(key);
  return temp
    ? { lo: envelope[`${temp[1]}_min_f`], hi: envelope[`${temp[1]}_max_f`] }
    : { lo: envelope[`${key}_min`], hi: envelope[`${key}_max`] };
}
const hasBounds = row => finite(row?.lo) || finite(row?.hi);
function limitText(row, unit) {
  const bounds = [finite(row?.lo) ? `≥ ${show(row.lo)}` : '', finite(row?.hi) ? `≤ ${show(row.hi)}` : ''].filter(Boolean);
  return bounds.length ? `Target ${bounds.join(' and ')} ${unit}`.trim() : 'No target reported';
}
function verdict(row, value) {
  if (!finite(value)) return 'No modeled value';
  if (row?.status === 'unverified') return 'Unverified';
  if (!hasBounds(row)) return '';
  if (row.status === 'fail') return 'Outside target';
  if (row.status === 'warn') return 'Near limit';
  if (row.status === 'slider') return 'Pricing adjustment';
  if (isPct(row.coverage_pct) && row.coverage_pct < 100) return 'Partial coverage';
  return row.status === 'ok' ? 'Within modeled limits' : 'Not verified';
}

function controls(s, components, opts, onChange, { includeHeel, onToggleHeel } = {}) {
  const hasHeel = components.some(c => c.source_kind === 'HEEL');
  const heelOn = includeHeel != null ? !!includeHeel : !!s.include_heel;
  const eligible = components.flatMap((c, i) => {
    if (Array.isArray(s.adjustable_indices)) return s.adjustable_indices.includes(i) ? [i] : [];
    if (c.source_kind === 'HEEL') return (heelOn || !c.is_fixed) ? [i] : [];
    return !c.is_fixed ? [i] : [];
  });
  const mode = s.mode === 'pair' ? 'pair' : 'rest';
  const a = eligible.includes(s.comp_a_idx) ? s.comp_a_idx : s.reason ? null : eligible[0] ?? null;
  const partner = (first, preferred) => eligible.includes(preferred) && first !== preferred
    ? preferred : eligible.find(i => i !== first) ?? null;
  const b = mode === 'pair' && s.reason && (!eligible.includes(s.comp_b_idx) || s.comp_b_idx === a) ? null : partner(a, s.comp_b_idx);
  const streamOptions = indices => indices.map(i => [String(i), `${i + 1}. ${nameOf(components[i], i)}`]);
  function field(label, choices, selected, change) {
    return h('label', { class: 'chy-sens-field' }, label, h('select', {
      'aria-label': label, disabled: !onChange || !choices.length,
      onchange: e => change(e.target.value),
    }, choices.length ? [
      selected == null && h('option', { value: '', disabled: true, selected: true }, 'Choose a stream'),
      opts(choices, String(selected)),
    ] : h('option', {}, 'None available')));
  }
  const node = h('div', { class: 'chy-sens-controls' },
    field('Vary by', [['rest', 'One vs. rest'], ['pair', 'Pair exchange']], mode,
      v => { const first = a ?? eligible[0] ?? null; onChange(v, first, partner(first, b)); }),
    field('Vary stream', streamOptions(eligible), a, v => onChange(mode, Number(v), partner(Number(v), b === Number(v) ? a : b))),
    mode === 'pair' && field('Exchange with', streamOptions(eligible.filter(i => i !== a)), b, v => onChange(mode, a, Number(v))),
    hasHeel && onToggleHeel && h('label', {
      class: 'chy-sens-check',
      title: 'Include the receiving-tank heel in the adjustable sensitivity pool (respecting min/max & tank balance bounds)',
    }, h('input', {
      type: 'checkbox',
      checked: heelOn,
      'aria-label': 'Include heel in sensitivity',
      onchange: e => onToggleHeel(e.target.checked),
    }), 'Include heel'));
  return { node, a, b, mode, eligible };
}

function composition(components, s, config, color) {
  const current = components.map((c, i) => s.current?.volumes_bbl?.[i] ?? c.volume_bbl);
  const total = isVolume(s.total_bbl) ? s.total_bbl
    : current.every(isVolume) ? current.reduce((sum, n) => sum + n, 0) : null;
  const pool = new Set(config.mode === 'pair' ? [config.a, config.b] : s.adjustable_indices ?? config.eligible);
  const share = v => isVolume(v) && total > 0 ? 100 * v / total : null;
  function cell(v) {
    return [h('b', {}, volText(v)), h('small', {}, share(v) == null ? '—' : `${fmtNum(share(v), 3)}%`)];
  }
  function bar(label) {
    const track = h('div', { class: 'chy-sens-stack', 'aria-hidden': 'true' });
    const update = vols => track.replaceChildren(...components.flatMap((c, i) => {
      const pct = share(vols?.[i]);
      return pct > 0 ? [h('span', { title: `${nameOf(c, i)}: ${volText(vols[i])}`, style: {
        width: `${pct}%`, background: color(c, i),
      } })] : [];
    }));
    return { node: h('div', { class: 'chy-sens-bar' }, h('span', {}, label), track), update };
  }
  const nowBar = bar('Current'), nextBar = bar('Preview');
  nowBar.update(current);
  const previewCells = [];
  const rows = components.map((c, i) => {
    const held = current[i] === 0 ? 'Held at zero' : 'Held';
    const isHeel = c.source_kind === 'HEEL';
    const role = !pool.has(i)
      ? (isHeel ? 'Fixed heel' : c.is_fixed ? 'Locked' : held)
      : i === config.a ? (isHeel ? 'Heel · Varied' : 'Varied')
      : config.mode === 'pair' ? (isHeel ? 'Heel · Exchange' : 'Exchange')
      : current[i] > 0 ? (isHeel ? 'Heel · Proportional' : 'Proportional')
      : current[i] === 0 ? held : 'Quantity unavailable';
    const preview = h('td', {});
    previewCells.push(preview);
    return h('tr', { dataset: { streamIdx: i } },
      h('th', { scope: 'row' }, h('span', { class: 'chy-sens-dot', style: { background: color(c, i) } }),
        nameOf(c, i), h('small', {}, role)),
      h('td', {}, cell(current[i])), preview);
  });
  const node = h('section', { class: 'chy-sens-section' },
    h('h4', {}, 'Whole-blend composition', h('small', {}, `${volText(total)} gross`)),
    nowBar.node, nextBar.node,
    h('table', { class: 'chy-sens-volumes', 'aria-label': 'Gross volumes and shares of the whole blend' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Stream'), h('th', {}, 'Current'), h('th', {}, 'Preview'))),
      h('tbody', {}, rows)));
  return { node, update(point) {
    nextBar.update(point?.volumes_bbl);
    previewCells.forEach((c, i) => c.replaceChildren(...cell(point?.volumes_bbl?.[i])));
  } };
}

const plot = { width: 252, left: 43, right: 235, top: 10, bottom: 66, height: 85 };
const xOf = pct => plot.left + pct * (plot.right - plot.left) / 100;
function trendCard({ key, label, unit, points, current, currentPct, fallback, axis, chooseNearest, restoreSelection, keydown }) {
  // A reported per-point assessment takes precedence, including explicit null bounds.
  const rowOf = p => p?.by_key?.[key] ?? fallback;
  const values = points.map(p => valueOf(p, key)).filter(finite);
  const rows = points.map(rowOf);
  const commonBounds = {};
  for (const k of ['lo', 'hi']) {
    if (finite(rows[0]?.[k]) && rows.every(r => r?.[k] === rows[0][k])) commonBounds[k] = rows[0][k];
  }
  const fixedLimits = Object.values(commonBounds);
  // Fit the observations first. A remote contractual ceiling is important context,
  // but must not compress the entire recipe response into a nearly horizontal pixel.
  const minVal = Math.min(...values), maxVal = Math.max(...values);
  const reach = 0.75 * (maxVal - minVal || Math.abs(minVal) * 0.1 || 1);
  const nearLimits = fixedLimits.filter(v => !values.length || (v >= minVal - reach && v <= maxVal + reach));
  const ys = [...values, ...nearLimits];
  const low = Math.min(...ys), high = Math.max(...ys);
  const pad = (high - low || Math.abs(low) || 1) * 0.1;
  const offPlot = v => !values.length || !finite(v) ? '' : v < low - pad ? 'below plot' : v > high + pad ? 'above plot' : '';
  const yOf = v => plot.bottom - (v - low + pad) / (high - low + 2 * pad) * (plot.bottom - plot.top);
  const hline = (v, cls) => svg('line', { x1: plot.left, x2: plot.right, y1: yOf(v), y2: yOf(v), class: cls });
  const marker = cls => svg('line', { y1: plot.top, y2: plot.bottom, class: cls });
  function placeMarker(el, pct) {
    el.setAttribute('visibility', isPct(pct) ? 'visible' : 'hidden');
    if (isPct(pct)) {
      el.setAttribute('x1', xOf(pct));
      el.setAttribute('x2', xOf(pct));
    }
  }
  const nowLine = marker('chy-sens-current'), previewLine = marker('chy-sens-preview');
  placeMarker(nowLine, currentPct);
  const path = [], dots = [];
  let connected = false;
  for (const p of points) {
    const val = valueOf(p, key);
    if (finite(val)) {
      path.push(`${connected ? 'L' : 'M'}${xOf(p.pct)},${yOf(val)}`);
      dots.push(svg('circle', { cx: xOf(p.pct), cy: yOf(val), r: 1.8, class: 'chy-sens-sample' }));
    }
    connected = finite(val); // missing observations break the trend, including interior gaps
  }
  const previewDot = svg('circle', { r: 3.8, class: 'chy-sens-focus-dot' });
  const currentVal = valueOf(current, key);
  const chart = svg('svg', { class: 'chy-sens-chart', viewBox: `0 0 ${plot.width} ${plot.height}`,
    tabindex: 0, role: 'slider', 'aria-label': `${label} (${unit}); ${axis}`, 'aria-valuemin': 0, 'aria-valuemax': 100 },
    [...new Set(ys.length ? [low, high] : [])].map(v => [
      hline(v, 'chy-sens-gridline'),
      svg('text', { x: plot.left - 4, y: yOf(v) + 3.5, 'text-anchor': 'end' }, Number(v.toPrecision(4))),
    ]),
    [0, 50, 100].map(n => svg('text', { x: xOf(n), y: plot.height - 4, 'text-anchor': 'middle' }, `${n}%`)),
    fixedLimits.filter(v => !offPlot(v)).map(v => hline(v, 'chy-sens-limit')), nowLine,
    path.length ? svg('path', { class: 'chy-sens-trend', d: path.join(' ') }) : null,
    dots,
    isPct(currentPct) && finite(currentVal) ? svg('circle', { class: 'chy-sens-now-dot',
      cx: xOf(currentPct), cy: yOf(currentVal), r: 3.2 }) : null,
    previewLine, previewDot,
    values.length ? null : svg('text', { x: xOf(50), y: 40, 'text-anchor': 'middle' }, 'No modeled values'));
  const pointer = event => {
    const rect = chart.getBoundingClientRect();
    if (rect.width <= 0 || !finite(event.clientX)) return;
    const x = (event.clientX - rect.left) / rect.width * plot.width;
    if (x >= plot.left - 2 && x <= plot.right + 2) chooseNearest(100 * (x - plot.left) / (plot.right - plot.left), event.type === 'click');
  };
  chart.addEventListener('mousemove', pointer);
  chart.addEventListener('click', pointer);
  chart.addEventListener('mouseleave', restoreSelection);
  chart.addEventListener('keydown', keydown);
  const previewValue = h('b', { class: 'chy-sens-preview-value' });
  const limits = h('div', {}), evidence = h('div', {});
  const node = h('article', { class: 'chy-sens-metric', dataset: { metric: key } },
    h('h5', {}, label, h('small', {}, unit)),
    h('div', { class: 'chy-sens-values', 'aria-label': 'Current to preview' },
      h('span', { title: 'Current value' }, show(currentVal)), ' → ', previewValue),
    chart, limits, evidence);
  return { node, update(pct, point) {
    const val = valueOf(point, key), row = rowOf(point);
    placeMarker(previewLine, pct);
    previewDot.setAttribute('visibility', finite(val) && isPct(pct) ? 'visible' : 'hidden');
    if (finite(val) && isPct(pct)) {
      previewDot.setAttribute('cx', xOf(pct));
      previewDot.setAttribute('cy', yOf(val));
    }
    previewValue.textContent = show(val);
    chart.setAttribute('aria-valuenow', isPct(pct) ? pct : 0);
    chart.setAttribute('aria-valuetext', `${pctText(pct)}; ${point ? unitValue(val, unit) : 'not modeled'}`);
    const status = point ? verdict(row, val) : 'Not modeled';
    const shownBounds = point ? row : commonBounds;
    const target = !point && !fixedLimits.length && rows.some(hasBounds) ? 'Target varies by split'
      : limitText(shownBounds, unit);
    const offScale = [['lo', 'min'], ['hi', 'max']].flatMap(([k, label]) => {
      const direction = offPlot(shownBounds?.[k]);
      return direction ? [`${label} ${direction}`] : [];
    });
    limits.textContent = [target, ...offScale, status].filter(Boolean).join(' · ');
    limits.className = `chy-sens-assessment${point && row?.status === 'fail' ? ' is-fail' : ''}`;
    evidence.className = 'chy-sens-coverage';
    const curCov = current?.by_key?.[key]?.coverage_pct;
    const nextCov = point?.by_key?.[key]?.coverage_pct;
    evidence.textContent = !isPct(curCov) && !isPct(nextCov) ? 'Coverage not reported'
      : `${['cost_per_bbl', 'margin_per_bbl'].includes(key) ? 'Price coverage' : 'Input coverage'} ${coverageText(curCov)} → ${coverageText(nextCov)}`;
  } };
}

export function sensitivityDashboard({
  sensitivity, components = [], viscBasis, onChangeSettings, onToggleHeel, includeHeel, onRequestPct, onKeepPct, onApplyPoint, previewPct,
  optionsHelper = options, profile, pendingSediment = false,
}, { streamColor, viscosityMethodLabel, isSedimentAssay }) {
  const s = sensitivity ?? {};
  let invalidate = () => {};
  const config = controls(s, components, optionsHelper, onChangeSettings && ((...args) => {
    invalidate();
    onChangeSettings(...args);
  }), {
    includeHeel,
    onToggleHeel: onToggleHeel && ((checked) => {
      invalidate();
      onToggleHeel(checked);
    }),
  });
  const aName = config.a == null ? 'Selected stream' : nameOf(components[config.a], config.a);
  const axis = `${aName} as % of the adjustable gross pool`;
  const comp = composition(components, s, config, streamColor);
  const panel = h('section', { class: 'panel chy-sensitivity', 'aria-label': 'Blend sensitivity' },
    h('h3', {}, 'Blend sensitivity', h('span', { class: 'chy-sens-kicker' }, 'Scenario preview')),
    config.node,
    h('p', { class: 'chy-sens-mode-note' }, config.mode === 'pair'
      ? 'Exchange volume between the selected streams. All other streams stay fixed.'
      : 'Vary one stream. Other adjustable streams with volume share the remainder in their current proportions.'));
  const byPct = new Map((s.points ?? []).filter(p => isPct(p?.pct)).map(p => [p.pct, p]));
  if (isPct(s.current?.pct) && !byPct.has(s.current.pct)) byPct.set(s.current.pct, s.current);
  const points = [...byPct.values()].sort((a, b) => a.pct - b.pct);
  const currentPct = isPct(s.current?.pct) ? s.current.pct : s.current_pct;
  const current = s.current ?? byPct.get(currentPct);
  const envelope = profile?.envelope ?? {};
  const hasSediment = pendingSediment || Object.keys(envelope).some(k => envelope[k] != null && isSedimentAssay(k.replace(/_(min|max)$/, '')))
    || points.some(p => Object.keys(p.by_key ?? {}).some(k => isSedimentAssay(k) && hasBounds(p.by_key[k])));
  const sedimentNote = () => h('p', { class: 'chy-sens-notice' }, 'Sediment target unverified. A blend lab assay is required; no sediment curve is modeled.');
  if (s.reason || !(s.points?.length && points.length) || config.eligible.length < 2) {
    panel.append(h('p', { class: 'chy-sens-notice', role: 'status' }, s.reason || (config.eligible.length < 2
      ? 'Add or unlock at least two adjustable streams (or enable Include heel) to compare splits.' : 'No modeled splits available for this pool.')));
    if (components.length) { comp.update(null); panel.append(comp.node); }
    if (hasSediment) panel.append(sedimentNote());
    return panel;
  }

  let selectedPct = isPct(previewPct) ? previewPct : isPct(currentPct) ? currentPct : points[0].pct;
  let keptPct = selectedPct;
  let settingsChanged = false;
  function select(pct, { keep = true, editing = false } = {}) {
    if (settingsChanged) return;
    if (keep) {
      keptPct = pct;
      // Only a pinned, modeled point is the export preview; hovering is transient.
      onKeepPct?.(byPct.has(pct) ? pct : null);
    }
    if (selectedPct === pct && !editing) {
      range.value = pct; // the pointer may be between samples
      return;
    }
    selectedPct = pct;
    refresh(editing);
  }
  function nearest(pct, keep = true) {
    const closest = points.reduce((a, b) => Math.abs(a.pct - pct) <= Math.abs(b.pct - pct) ? a : b);
    select(closest.pct, { keep });
  }
  function keydown(event) {
    const keys = {
      ArrowRight: () => points.find(p => p.pct > (selectedPct ?? -1)) ?? points.at(-1),
      ArrowLeft: () => points.findLast(p => p.pct < (selectedPct ?? 101)) ?? points[0],
      Home: () => points[0], End: () => points.at(-1),
    };
    const key = ({ ArrowUp: 'ArrowRight', ArrowDown: 'ArrowLeft' })[event.key] ?? event.key;
    if (Object.hasOwn(keys, key)) {
      event.preventDefault();
      select(keys[key]().pct);
    }
  }
  const range = h('input', { type: 'range', min: 0, max: 100, step: 'any', 'aria-label': axis,
    oninput: e => nearest(Number(e.target.value)), onkeydown: keydown });
  const exact = h('input', { type: 'number', min: 0, max: 100, step: 'any', 'aria-label': 'Exact pool percentage',
    oninput: e => { const n = e.target.value.trim() ? Number(e.target.value) : null; select(isPct(n) ? n : null, { editing: true }); },
    onkeydown: e => { if (e.key === 'Enter' && !model.disabled) { e.preventDefault(); request(); } } });
  const request = () => { if (!model.disabled && isPct(selectedPct) && !byPct.has(selectedPct)) onRequestPct(selectedPct); };
  const model = h('button', { type: 'button', class: 'btn xs', onclick: request }, 'Model exact %');
  const apply = h('button', { type: 'button', class: 'btn primary xs', onclick: () => {
    if (!apply.disabled && canApply(byPct.get(selectedPct))) onApplyPoint(byPct.get(selectedPct));
  } }, 'Apply preview');
  function canApply(p) {
    return !!onApplyPoint && Array.isArray(p?.issues) && !p.issues.length && Array.isArray(p.volumes_bbl)
      && p.volumes_bbl.length === components.length && p.volumes_bbl.every(isVolume);
  }
  const readout = h('b', { class: 'chy-sens-ratio' }), feedback = h('div', { class: 'chy-sens-feedback', role: 'status' });
  // The host may be fetching the new mode/pair while this panel is still mounted.
  invalidate = () => {
    settingsChanged = true;
    for (const input of [range, exact, model, apply]) input.disabled = true;
    feedback.textContent = 'Updating the selected pool…';
  };
  const metrics = metricsFor(s);
  const keys = new Set([...Object.keys(metrics), ...points.flatMap(p => Object.keys(p.by_key ?? {}))]);
  const core = ['visc50', 'sulfur', 'api'];
  const cards = [...keys].flatMap(key => {
    if (isSedimentAssay(key)) return [];
    const fallback = envelopeBounds(envelope, key);
    const targeted = points.some(p => hasBounds(p.by_key?.[key] ?? fallback));
    const vals = new Set(points.map(p => valueOf(p, key)).filter(finite));
    const partialCost = key === 'cost_per_bbl' && points.some(p => p.by_key?.[key]?.coverage_pct > 0);
    if (!targeted && !vals.size && !partialCost && !core.includes(key)) return [];
    const rule = profile?.rules?.find(r => r.key === key);
    const [label, unit] = metrics[key] ?? [rule?.label ?? key.replaceAll('_', ' '), rule?.unit ?? 'unit not reported'];
    const card = trendCard({ key, label, unit, points, current, currentPct, fallback, axis,
      keydown, chooseNearest: nearest, restoreSelection: () => select(keptPct) });
    const primary = targeted || partialCost || (vals.size > 0 && [...core, 'cost_per_bbl', 'margin_per_bbl'].includes(key));
    return [{ ...card, primary, priority: primary ? 0 : vals.size > 1 ? 1 : vals.size ? 2 : 3 }];
  });
  cards.sort((a, b) => a.priority - b.priority);
  const showCount = Math.max(6, cards.filter(c => c.primary).length);
  const more = cards.slice(showCount);
  const grid = group => h('div', { class: 'chy-sens-metrics' }, group.map(c => c.node));
  function refresh(editing = false) {
    const p = byPct.get(selectedPct);
    if (!editing) exact.value = isPct(selectedPct) ? String(selectedPct) : '';
    range.value = isPct(selectedPct) ? selectedPct : currentPct ?? points[0].pct;
    range.setAttribute('aria-valuetext', `${pctText(selectedPct)}${p ? ' modeled' : ' not modeled'}`);
    readout.textContent = `Preview ${pctText(selectedPct)}`;
    comp.update(p);
    for (const card of cards) card.update(selectedPct, p);
    model.disabled = !onRequestPct || !isPct(selectedPct) || !!p;
    apply.disabled = !canApply(p);
    const modelStatus = { fail: 'One or more modeled targets are outside limits.', warn: 'One or more modeled targets are near a limit.',
      unverified: 'One or more targets are unverified.' }[p?.status] || '';
    feedback.textContent = !isPct(selectedPct) ? 'Enter a percentage from 0 to 100.'
      : !p ? 'Not modeled at this split. Model the exact percentage to see values and enable Apply.'
      : p.issues?.length ? `Cannot apply: ${p.issues.join(' · ')}`
      : !Array.isArray(p.issues) || !Array.isArray(p.volumes_bbl) || p.volumes_bbl.length !== components.length || !p.volumes_bbl.every(isVolume)
        ? 'Cannot apply: scenario quantities are incomplete.'
        : modelStatus || 'Modeled split. Your recipe is unchanged until you apply it.';
    feedback.dataset.blocked = String(!!p && !canApply(p));
  }
  panel.append(h('section', { class: 'chy-sens-explore' },
    h('h4', {}, axis), h('p', {}, `Adjustable pool: ${volText(s.pool_bbl)} · Whole blend: ${volText(s.total_bbl)} gross`),
    h('div', { class: 'chy-sens-range' }, '0%', range, '100%'),
    h('div', { class: 'chy-sens-compare' }, h('span', {}, `Current ${pctText(currentPct)}`), readout),
    h('div', { class: 'chy-sens-actions' }, h('label', { class: 'chy-sens-exact' }, 'Exact %', exact), model, apply), feedback), comp.node,
    h('section', { class: 'chy-sens-section' }, h('h4', {}, 'Property trends'),
      h('p', { class: 'chy-sens-guide' }, 'Hover to inspect. Click to keep a split, or use arrow keys. Dashed gray: current. Blue: preview. Amber: target. Gaps: no modeled value.'),
      grid(cards.slice(0, showCount)),
      more.length > 0 && h('details', { class: 'chy-sens-more' },
        h('summary', {}, `More properties (${more.length})`), grid(more)),
      h('p', { class: 'chy-sens-guide' }, `Viscosity model: ${viscosityMethodLabel(viscBasis)}.`)));
  if (hasSediment) panel.append(sedimentNote());
  refresh();
  return panel;
}
