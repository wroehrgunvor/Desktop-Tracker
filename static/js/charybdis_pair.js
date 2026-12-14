// A pair is a scratch calculation. Only an explicit handoff opens a Studio draft.
import { h, setChildren, fmtNum, parseNumber } from './util.js';
import { post } from './api.js';

const metrics = [
  ['sulfur', 'Sulfur', '%', 3], ['visc50', 'Visc 50°C', ' cSt', 1],
  ['api', 'Gravity', '°API', 2], ['flash_f', 'Flash', '°F', 1], ['alsi', 'Al + Si', ' ppm', 1],
];
const states = { clear: 'Inside', near: 'Near limit', fail: 'Outside', unknown: 'Unverified', free: 'No limit' };
const sides = ['A', 'B'];
const pctText = p => `${fmtNum(p, 3)}%`;
export function available(t, floor) {
  const cap = floor === 'min_circ'
    ? t.above_min_circ_bbl ?? ((t.projected_bbl || 0) - (t.min_circ || 0))
    : t.pumpable_bbl;
  return Math.max(0, Math.floor(cap || 0));
}

export function initialPair(tanks, sulfurMax) {
  const pool = [...tanks].sort((a, b) => {
    const score = t => Number(t.pumpable_bbl > 0) * 4 + Number(t.coa?.sulfur != null) * 2
      + Number(t.coa?.visc50 > 0);
    return score(b) - score(a) || b.pumpable_bbl - a.pumpable_bbl;
  });
  const a = pool.find(t => t.pumpable_bbl > 0 && t.coa?.sulfur != null &&
    sulfurMax != null && t.coa.sulfur <= sulfurMax) || pool[0];
  return [a, pool.find(t => t !== a)].filter(Boolean).map(t => t.id);
}

export function splitVolumes(total, pct) {
  const first = Math.round(total * pct) / 100;
  return [first, Math.round((total - first) * 100) / 100];
}

export function metricState(point, key) {
  const r = point?.by_key?.[key], value = point?.values?.[key];
  if (!r || !Number.isFinite(value) || r.status === 'unverified' || !(r.coverage_pct >= 100))
    return 'unknown';
  if (r.status === 'fail' || (r.lo != null && value < r.lo) || (r.hi != null && value > r.hi)) return 'fail';
  if (r.status === 'warn' || r.status === 'slider') return 'near';
  return r.lo == null && r.hi == null ? 'free' : 'clear';
}

export function stockOK(point, caps) {
  return point?.issues?.length === 0 && point.volumes_bbl?.length === 2 &&
    point.volumes_bbl.every((v, i) => Number.isFinite(v) && v >= 0 && v <= caps[i] + 1e-6);
}

// The shortcut only screens the two named properties. A whole-blend verdict
// (including unmeasured or lab-only limits) stays separate.
export function nearestSplit(points, pct, caps) {
  return points.filter(p => fitsCore(p, caps))
    .sort((a, b) => Math.abs(a.pct - pct) - Math.abs(b.pct - pct))[0];
}

function fitsCore(point, caps) {
  return stockOK(point, caps) && point.status !== 'fail' &&
    ['sulfur', 'visc50'].every(k => metricState(point, k) === 'clear');
}

function metricText(point, [key, , unit, dp]) {
  const n = point.values[key];
  return Number.isFinite(n) ? `${n.toFixed(dp)}${unit}` : '—';
}

function limitText(r) {
  if (r?.hi != null && r.lo != null) return `${r.lo}–${r.hi}`;
  if (r?.hi != null) return `≤ ${r.hi}`;
  return r?.lo != null ? `≥ ${r.lo}` : '—';
}

function matrix(points, p, caps, choose) {
  const cell = (state, title) => h('span', { class: `pair-cell ${state}`, title });
  const labels = (className, content) => h('div', { class: `pair-column ${className}` },
    ...content.map(text => h('span', {}, text)));
  return h('div', { class: 'pair-matrix' },
    labels('pair-keys', ['A share', 'Inventory', ...metrics.map(m => m[1])]),
    h('div', { class: 'pair-steps' }, points.map(pt => {
      const stock = stockOK(pt, caps);
      const description = [`A ${pctText(pt.pct)} · B ${pctText(100 - pt.pct)}`,
        stock ? 'Stock available' : 'Exceeds inventory', ...metrics.map(m =>
          `${m[1]} ${metricText(pt, m)} · ${states[metricState(pt, m[0])]}`)].join('\n');
      return h('button', { type: 'button', class: 'pair-column pair-step',
        title: description, 'aria-label': description, 'aria-pressed': String(Math.abs(pt.pct - p.pct) < 1e-7),
        onclick: () => choose(pt.pct) },
        h('span', {}, pt.pct % 25 === 0 ? `${pt.pct}` : ''),
        cell(stock ? 'clear' : 'fail', stock ? 'Stock available' : pt.issues.join('\n')),
        ...metrics.map(m => cell(metricState(pt, m[0]), description)));
    })),
    labels('pair-limits', ['Limit', 'bbl', ...metrics.map(([key]) => limitText(p.by_key[key]))]),
    h('div', { class: 'pair-column pair-readings' }, h('span', {}, `${pctText(p.pct)} A`),
      h('b', { class: stockOK(p, caps) ? '' : 'fail' }, stockOK(p, caps) ? 'Available' : 'Short'),
      ...metrics.map(m => {
        const s = metricState(p, m[0]);
        return h('b', { class: s, title: states[s] }, metricText(p, m), s === 'unknown' ? ' ?' : '');
      })));
}

export function createPairExplorer() {
  const state = { ids: [], total: 45000, pct: 50, floor: 'critical_heel' };
  let generation = 0, timer;

  function select(id, index) {
    if (state.ids[1 - index] === id) state.ids.reverse();
    else state.ids[index] = id;
  }

  function mount({ tanks, profile, makeDraft, open, onDraw }) {
    clearTimeout(timer);
    ++generation;
    if (state.ids.length !== 2 || state.ids.some(id => !tanks.some(t => t.id === id))) {
      state.ids = initialPair(tanks, profile?.envelope?.sulfur_max);
    }
    const pair = state.ids.map(id => tanks.find(t => t.id === id));
    if (pair.length !== 2 || !profile) return h('div', { class: 'empty' }, 'Two tanks and a profile are needed to test a split.');

    const results = h('div', { class: 'pair-results' });
    const notice = h('div', { class: 'pair-notice', role: 'status' });
    const handoff = h('button', { class: 'btn primary', disabled: true }, 'Use split in Studio ↗');
    const shortcut = h('div', { class: 'pair-shortcut' });
    const total = h('input', { type: 'text', inputmode: 'numeric', 'aria-label': 'Parcel barrels',
      value: fmtNum(state.total), oninput: update, onblur: () => {
        if (validTotal()) total.value = fmtNum(state.total);
      } });
    const floor = h('select', { 'aria-label': 'Minimum stock remaining', value: state.floor,
      onchange: () => { state.floor = floor.value; update(); } },
      h('option', { value: 'critical_heel' }, 'Critical heel'), h('option', { value: 'min_circ' }, 'Minimum circulation'));
    const slider = h('input', { type: 'range', min: 0, max: 100, step: 1, value: state.pct,
      'aria-label': 'Tank A share (%)', oninput: () => choose(Number(slider.value)) });
    const quantity = pair.map((t, i) => h('input', { type: 'text', inputmode: 'decimal',
      'aria-label': `Tank ${sides[i]} draw in barrels`,
      oninput: e => {
        const n = parseNumber(e.target.value);
        if (!Number.isFinite(n) || n < 0 || n > state.total || !validTotal()) {
          invalidate('Enter a draw between zero and the parcel volume.');
          return;
        }
        choose(100 * (i ? state.total - n : n) / state.total);
      }, onblur: e => {
        const committed = splitVolumes(state.total, state.pct)[i];
        const reset = parseNumber(e.target.value) !== committed;
        e.target.value = fmtNum(committed, 3);
        if (reset) update();
      } }));
    const pct = sides.map(() => h('strong'));
    const left = sides.map(() => h('small'));
    let cached, ready;
    const validTotal = () => Number.isSafeInteger(parseNumber(total.value)) && parseNumber(total.value) > 0;
    function choose(value) {
      state.pct = value;
      update();
    }
    function invalidate(message) {
      ++generation;
      clearTimeout(timer);
      ready = null;
      handoff.disabled = true;
      setChildren(shortcut);
      notice.textContent = message;
      results.inert = true;
      results.classList.add('pending');
    }
    function update() {
      if (!validTotal()) {
        invalidate('Enter a positive whole number of barrels.');
        onDraw([]);
        return;
      }
      state.total = parseNumber(total.value);
      const volumes = splitVolumes(state.total, state.pct);
      const share = 100 * volumes[0] / state.total;
      const caps = pair.map(t => available(t, state.floor));
      slider.value = share;
      slider.style.setProperty('--share', `${share}%`);
      const warnings = [];
      pair.forEach((t, i) => {
        const v = volumes[i], shortage = v - caps[i];
        pct[i].textContent = pctText(100 * v / state.total);
        if (quantity[i] !== document.activeElement) quantity[i].value = fmtNum(v, 3);
        left[i].classList.toggle('short', shortage > 0);
        left[i].textContent = shortage > 0 ? `${fmtNum(shortage, 3)} bbl short`
          : `${fmtNum(t.projected_bbl - v, 3)} bbl left`;
        if (!v) return;
        if (!t.coa) warnings.push(`${t.id}: no COA`);
        else if (t.coa.freshness?.total_bbl > 0) warnings.push(`${t.id}: receipts after sample`);
        if (v > t.above_min_circ_bbl && v <= caps[i]) warnings.push(`${t.id}: below min circ`);
      });
      invalidate('Calculating split…');
      onDraw(pair.map((t, i) => ({ id: t.id, volume: volumes[i], cap: caps[i] })));
      if (caps.includes(0)) {
        setChildren(results, h('div', { class: 'empty' }, 'Choose another source with stock above the selected floor.'));
        results.inert = false;
        results.classList.remove('pending');
        notice.textContent = `${pair[caps.indexOf(0)].id} has no available stock.`;
        return;
      }
      const seq = generation;
      const key = `${state.total}:${state.floor}`;
      const recipe = makeDraft(pair, volumes, state.floor);
      function display(sweep, point) {
        const steps = sweep.points.filter(pt => Math.abs(pt.pct / 5 - Math.round(pt.pct / 5)) < 1e-10);
        const ok = stockOK(point, caps);
        const unverified = new Set([...Object.keys(point.by_key).filter(k => {
          const r = point.by_key[k];
          return r.status === 'unverified' && (r.lo != null || r.hi != null);
        }), ...(point.other_unverified_targets || [])]);
        const verdict = { fail: 'Off spec', ok: 'Inside modeled limits', warn: 'Near limit',
          slider: 'Slider', unverified: 'Unverified' }[point.status] || 'Not verified';
        const nearest = nearestSplit(steps, share, caps);
        const capacity = caps[0] + caps[1];
        results.inert = false;
        results.classList.remove('pending');
        setChildren(results, matrix(steps, point, caps, choose));
        setChildren(notice, h('strong', { class: !ok || point.status === 'fail' ? 'neg' : '' },
          !ok ? 'Exceeds stock' : verdict),
          unverified.size ? h('details', {}, h('summary', {}, `${unverified.size} ${unverified.size === 1 ? 'check' : 'checks'} unverified`),
            [...unverified].map(k => k.replace(/_f$/, '').replaceAll('_', ' ').toUpperCase()).join(' · ')) : null,
          warnings.length ? warnings.join(' · ') : null);
        if (capacity < state.total) {
          setChildren(shortcut, capacity ? h('button', { class: 'linkbtn', onclick: () => {
            total.value = fmtNum(capacity);
            choose(100 * caps[0] / capacity);
          } }, `Use available ${fmtNum(capacity)} bbl`) : 'No stock above floor');
        } else if (!ok) {
          const fit = Math.min(caps[0], Math.max(state.total - caps[1], volumes[0]));
          setChildren(shortcut, h('button', { class: 'linkbtn', onclick: () => choose(100 * fit / state.total) },
            `Fit inventory · ${pctText(100 * fit / state.total)} A`));
        } else if (nearest && !fitsCore(point, caps)) {
          setChildren(shortcut, h('button', { class: 'linkbtn', onclick: () => choose(nearest.pct),
            title: 'Nearest 5% step within stock, sulfur and viscosity limits, outside guard bands. Other tests may still be missing.' },
            `Nearest S + V50 fit · ${nearest.pct}% A`));
        } else if (point.by_key.sulfur?.hi != null && point.by_key.visc50?.hi != null) {
          const count = steps.filter(pt => fitsCore(pt, caps)).length;
          setChildren(shortcut, h('span', { class: 'small muted',
            title: 'Steps with enough inventory, full sulfur and viscosity coverage, no guard-band readings on either, and no known failures.' },
            `${count} of ${steps.length} steps fit S + V50`));
        }
        ready = ok ? recipe : null;
        handoff.disabled = !ok;
      }
      const exact = sweep => sweep?.points?.find(p => p.volumes_bbl?.length === 2 &&
        p.volumes_bbl.every((v, i) => Math.abs(v - volumes[i]) < 1e-7));
      if (cached?.key === key && exact(cached.sweep)) {
        display(cached.sweep, exact(cached.sweep));
        return;
      }
      timer = setTimeout(async () => {
        try {
          const response = await post('/charybdis/calc/evaluate', { ...recipe,
            sensitivity: { mode: 'pair', comp_a_idx: 0, comp_b_idx: 1 } });
          if (seq !== generation) return;
          const sweep = response.sensitivity, point = exact(sweep);
          if (!point) throw Error(sweep?.reason || 'No modeled split returned.');
          cached = { key, sweep };
          display(sweep, point);
        } catch (err) {
          if (seq !== generation) return;
          setChildren(results, h('div', { class: 'empty' }, err.message));
          notice.textContent = 'Split unavailable';
          results.inert = false;
          results.classList.remove('pending');
        }
      }, 110);
    }
    handoff.addEventListener('click', () => { if (ready) open(ready); });
    const panel = h('div', { class: 'pair-body' },
      h('div', { class: 'pair-setup' }, h('label', {}, 'Parcel ', total, ' bbl'), h('label', {}, 'Keep ', floor)),
      h('div', { class: 'pair-sources' }, pair.map((t, i) =>
        h('div', { class: `pair-source side-${sides[i]}` },
          h('div', {}, h('b', {}, `${sides[i]}  /  ${t.id}`), pct[i]),
          h('div', {}, quantity[i], ' bbl'), left[i]))),
      slider,
      h('div', { class: 'pair-axis' }, '0% A', h('span', {}, 'Drag or choose a 5% step below'), '100% A'),
      results,
      h('div', { class: 'pair-legend' }, ['clear', 'near', 'fail', 'unknown', 'free'].map(s =>
        h('span', {}, h('i', { class: `pair-cell ${s}` }), states[s]))),
      notice, h('div', { class: 'pair-actions' }, shortcut, handoff));
    update();
    return panel;
  }
  return { select, mount, state };
}
