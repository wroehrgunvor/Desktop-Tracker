// node --test tests/test_studio_sensitivity_renderer.mjs — real renderer, no API or database.
import test from 'node:test';
import assert from 'node:assert/strict';
import { renderSensitivitySweepPanel } from '../static/js/charybdis_visuals.js';
import { sensitivitySheet } from '../static/js/charybdis_sensitivity.js';
import { options } from '../static/js/util.js';

class Element extends EventTarget {
  constructor(tag) {
    super(); Object.assign(this, { tag, children: [], style: {}, dataset: {}, disabled: false, value: '' });
  }
  append(...xs) { this.children.push(...xs); }
  replaceChildren(...xs) { this.children = xs; }
  setAttribute(k, v) { this[k] = String(v); }
  set textContent(s) { this.children = [String(s)]; }
  get textContent() { return this.children.map(x => x instanceof Element ? x.textContent : x).join(' '); }
  getBoundingClientRect() { return { left: 10, width: 504 }; }
  *walk() { yield this; for (const x of this.children) if (x instanceof Element) yield* x.walk(); }
}
globalThis.Node = Element;
globalThis.document = { createElement: t => new Element(t), createElementNS: (_, t) => new Element(t) };
const nodes = (root, pred) => [...root.walk()].filter(pred);
const where = (r, k, v) => nodes(r, n => n[k] === v)[0];
const aria = (r, s) => where(r, 'aria-label', s);
const button = (r, s) => nodes(r, n => n.tag === 'button' && n.textContent === s)[0];
const card = (r, key) => nodes(r, n => n.dataset.metric === key)[0];
const values = r => nodes(r, n => n.tag === 'option').map(n => n.value);
const dispatch = (n, type, extra = {}) => n.dispatchEvent(Object.assign(new Event(type, { cancelable: true }), extra));
const enter = (n, v, event = 'input') => { n.value = String(v); dispatch(n, event); };
const freeze = x => { if (x && typeof x === 'object') { Object.values(x).forEach(freeze); Object.freeze(x); } return x; };

function data() {
  const components = [
    { label: 'Resid', volume_bbl: 200 }, { label: 'Cutter', volume_bbl: 300 }, { label: 'Cycle oil', volume_bbl: 300 },
    { label: 'T-7 heel', source_kind: 'HEEL', volume_bbl: 100 }, { label: 'Locked lot', is_fixed: true, volume_bbl: 50 },
    { label: 'Rail parcel', source_kind: 'RAIL', volume_bbl: 50 },
  ];
  const p = pct => ({
    pct, volumes_bbl: [8 * pct, (800 - 8 * pct) / 2, (800 - 8 * pct) / 2, 100, 50, 50],
    values: { visc50: 20 + pct, sulfur: pct === 50 ? null : pct / 100, api: 12 + pct / 10, cost_per_bbl: pct / 5,
      margin_per_bbl: pct / 2 - 30, water: null, tsp: .07, net_sell_per_bbl: 42, slider_adj_per_bbl: 0 },
    status: pct === 100 ? 'fail' : 'ok', issues: pct === 75 ? ['Resid exceeds tank inventory.'] : [],
    by_key: { visc50: { status: 'ok', lo: 10, hi: 200, coverage_pct: 100 }, sulfur: { status: 'ok', hi: .5, coverage_pct: pct === 0 ? 99.999 : 100 },
      api: { status: pct === 100 ? 'fail' : 'ok', lo: 10, hi: 21, coverage_pct: 100 },
      water: { status: 'unverified', hi: .5, coverage_pct: 0 }, tsp: { status: 'unverified', hi: .1 },
      cost_per_bbl: { status: 'modeled', coverage_pct: 100 } },
  });
  const sensitivity = { mode: 'rest', comp_a_idx: 0, comp_b_idx: null, adjustable_indices: [0, 1, 2],
    current: p(25), current_pct: 25, pool_bbl: 800, total_bbl: 1000, points: [p(0), p(25), p(50), p(75), p(100)] };
  return { components, sensitivity, p };
}
function fixture(overrides = {}) {
  const { sensitivity, components } = data();
  const applied = [], requested = [], settings = [];
  const props = { sensitivity, components, optionsHelper: options, viscBasis: 'mass', pendingSediment: true,
    onChangeSettings: (...args) => settings.push(args), onApplyPoint: p => applied.push(p), onRequestPct: pct => requested.push(pct),
    ...overrides };
  freeze(props.components); freeze(props.sensitivity);
  return { root: renderSensitivitySweepPanel(props), props, applied, requested, settings };
}
function checkRatio(root, pct, displayed = String(pct)) {
  assert.equal(where(root, 'className', 'chy-sens-ratio').textContent, `Preview ${displayed}%`);
  assert.equal(Number(where(root, 'type', 'range').value), pct);
  assert.equal(Number(aria(root, 'Exact pool percentage').value), pct);
  for (const svg of nodes(root, n => n.tag === 'svg')) assert.equal(svg['aria-valuenow'], String(pct));
}

test('one coordinated preview updates every chart, marker and full-volume ledger; only Apply sends the modeled point', () => {
  const { root, props, applied, requested } = fixture();
  const c = card(root, 'visc50'), chart = where(c, 'tag', 'svg');
  checkRatio(root, 25);
  assert.match(root.textContent, /Resid as % of the adjustable gross pool/);
  assert.match(root.textContent, /800 bbl.*1,000 bbl gross/);
  assert.match(root.textContent, /mass-weighted/);
  assert.deepEqual(nodes(root, n => n.dataset.streamIdx !== undefined).map(n => +n.dataset.streamIdx), [0, 1, 2, 3, 4, 5]);
  // CSS-pixel coordinates use the actual SVG plot margins, not the whole viewBox.
  dispatch(chart, 'mousemove', { clientX: 10 + 2 * (43 + 192 / 2) });
  checkRatio(root, 50);
  const stream = i => nodes(root, n => n.dataset.streamIdx === i)[0];
  assert.match(stream(0).textContent, /Resid Varied 200 bbl 20% 400 bbl 40%/);
  assert.match(stream(1).textContent, /Cutter Proportional 300 bbl 30% 200 bbl 20%/);
  assert.match(stream(3).textContent, /T-7 heel Fixed heel 100 bbl 10% 100 bbl 10%/);
  assert.match(stream(4).textContent, /Locked lot Locked 50 bbl 5% 50 bbl 5%/);
  assert.match(stream(5).textContent, /Rail parcel Held 50 bbl 5% 50 bbl 5%/);
  const stacks = nodes(root, n => n.className === 'chy-sens-stack');
  assert.deepEqual(stacks[1].children.map(n => n.style.width), ['40%', '20%', '20%', '10%', '5%', '5%']);
  const markers = nodes(root, n => n.class === 'chy-sens-preview');
  assert.ok(markers.length > 3 && markers.every(n => n.x1 === '139' && n.x2 === '139'));
  assert.equal(where(c, 'className', 'chy-sens-preview-value').textContent, '70');
  assert.equal(where(card(root, 'sulfur'), 'className', 'chy-sens-preview-value').textContent, '—');
  dispatch(chart, 'mouseleave');
  checkRatio(root, 25);
  dispatch(chart, 'click', { clientX: 10 + 2 * 235 });
  dispatch(chart, 'mousemove', { clientX: 10 + 2 * 43 });
  dispatch(chart, 'mouseleave');
  checkRatio(root, 100);
  assert.match(card(root, 'api').textContent, /Outside target/);
  const apply = button(root, 'Apply preview');
  assert.equal(apply.disabled, false, 'a target miss is disclosed, not a quantity blocker');
  dispatch(chart, 'keydown', { key: 'ArrowLeft' });
  checkRatio(root, 75);
  assert.match(root.textContent, /Cannot apply: Resid exceeds tank inventory/);
  assert.equal(apply.disabled, true);
  dispatch(apply, 'click');
  enter(where(root, 'type', 'range'), 44.37);
  checkRatio(root, 50);
  dispatch(where(root, 'type', 'range'), 'keydown', { key: 'Home' });
  checkRatio(root, 0);
  assert.deepEqual(applied, []); assert.deepEqual(requested, []);
  dispatch(apply, 'click');
  assert.strictEqual(applied[0], props.sensitivity.points[0]);
});

test('exact input waits for that exact server point; no interpolated values, stale Apply, or percent coercion', () => {
  const { root, requested, applied } = fixture();
  const exact = aria(root, 'Exact pool percentage'), model = button(root, 'Model exact %'), apply = button(root, 'Apply preview');
  for (const blankOrInvalid of ['', '-1', '101']) {
    enter(exact, blankOrInvalid);
    assert.ok(apply.disabled && model.disabled);
    dispatch(model, 'click'); dispatch(apply, 'click');
  }
  enter(exact, '43.123456');
  assert.ok(apply.disabled && !model.disabled);
  assert.match(root.textContent, /Not modeled at this split/);
  assert.equal(where(card(root, 'api'), 'className', 'chy-sens-preview-value').textContent, '—');
  assert.equal(nodes(root, n => n.className === 'chy-sens-stack')[1].children.length, 0);
  dispatch(exact, 'keydown', { key: 'Enter' }); dispatch(apply, 'click');
  assert.deepEqual(requested, [43.123456]); assert.deepEqual(applied, []);
  const { sensitivity, p } = data();
  const modeled = p(43.123456);
  sensitivity.points.push(modeled);
  const returned = fixture({ sensitivity, previewPct: 43.123456 });
  checkRatio(returned.root, 43.123456, '≈ 43.123');
  const returnedApply = button(returned.root, 'Apply preview');
  assert.ok(!returnedApply.disabled && button(returned.root, 'Model exact %').disabled);
  dispatch(returnedApply, 'click'); assert.strictEqual(returned.applied[0], modeled);
  const near = fixture({ sensitivity, previewPct: 43.12345601 });
  assert.ok(button(near.root, 'Apply preview').disabled);
});

test('native units, explicit limits, partial coverage and missing observations; no sediment curve or inferred target pass', () => {
  const { root } = fixture({ previewPct: 0, profile: { envelope: { api_max: 500 } } });
  for (const [k, unit] of [['visc50','cSt'], ['sulfur','wt%'], ['api','°API'], ['margin_per_bbl','$/bbl'],
    ['cost_per_bbl','$/bbl'], ['net_sell_per_bbl','$/bbl'], ['slider_adj_per_bbl','$/bbl']]) {
    assert.ok(card(root, k).textContent.includes(unit));
  }
  assert.equal(where(card(root, 'cost_per_bbl'), 'className', 'chy-sens-preview-value').textContent, '0');
  assert.match(card(root, 'api').textContent, /Target ≥ 10 and ≤ 21 °API/);
  assert.doesNotMatch(card(root, 'api').textContent, /500/);
  assert.match(card(root, 'sulfur').textContent, /Partial coverage.*100% → >99.99%/);
  assert.equal((where(card(root, 'sulfur'), 'tag', 'path').d.match(/M/g) || []).length, 2, 'missing interior value must split the line');
  assert.match(card(root, 'water').textContent, /No modeled values.*Target ≤ 0.5 vol% · No modeled value/);
  assert.equal(where(card(root, 'water'), 'tag', 'path'), undefined);
  assert.equal(card(root, 'tsp'), undefined);
  assert.match(root.textContent, /Sediment target unverified/);
  assert.doesNotMatch(root.textContent, /overall.*pass|all targets met/i);
});

test('mode dropdowns use eligible global component indices, exclude the first from its pair, and retain unavailable reasons', () => {
  const { components, sensitivity } = data();
  const rest = fixture();
  assert.deepEqual(values(aria(rest.root, 'Vary stream')), ['0','1','2']);
  assert.equal(aria(rest.root, 'Exchange with'), undefined);
  enter(aria(rest.root, 'Vary by'), 'pair', 'change');
  assert.deepEqual(rest.settings, [['pair', 0, 1]]);
  assert.ok(button(rest.root, 'Apply preview').disabled);
  dispatch(button(rest.root, 'Apply preview'), 'click');
  assert.deepEqual(rest.applied, [], 'old pool cannot be applied while changing settings');
  const pair = fixture({ sensitivity: { ...sensitivity, mode: 'pair', comp_a_idx: 2, comp_b_idx: 0 } });
  const partner = aria(pair.root, 'Exchange with');
  assert.deepEqual(values(partner), ['0', '1']);
  assert.ok(nodes(partner, n => n.selected)[0].textContent.includes('Resid'));
  enter(aria(pair.root, 'Vary stream'), '0', 'change');
  assert.deepEqual(pair.settings, [['pair', 0, 2]]);
  enter(partner, '1', 'change'); assert.deepEqual(pair.settings[1], ['pair', 2, 1]);
  assert.deepEqual(pair.applied, []);
  const unavailable = fixture({ components, sensitivity: { ...sensitivity, mode: 'pair', adjustable_indices: [1, 2],
    comp_a_idx: 4, comp_b_idx: 2, current: null, points: [], reason: 'Select an adjustable Stream A.' } });
  assert.match(unavailable.root.textContent, /Select an adjustable Stream A/);
  const fix = aria(unavailable.root, 'Vary stream');
  assert.deepEqual(values(fix), ['', '1','2']);
  enter(fix, '1', 'change'); assert.deepEqual(unavailable.settings[0], ['pair', 1, 2]);
  assert.equal(button(unavailable.root, 'Apply preview'), undefined);
});

test('malformed volume vector or missing issue report cannot enable Apply', () => {
  for (const patch of [{ volumes_bbl: [123] }, { volumes_bbl: [0, 0, NaN, 0, 0, 0] }, { issues: null }]) {
    const { sensitivity } = data();
    Object.assign(sensitivity.points[0], patch);
    const { root, applied } = fixture({ sensitivity, previewPct: 0 });
    const apply = button(root, 'Apply preview');
    assert.ok(apply.disabled); dispatch(apply, 'click');
    assert.deepEqual(applied, []);
    assert.match(root.textContent, /quantities are incomplete/);
  }
});

test('a remote limit stays labeled off-plot without flattening the trend; nearby target is drawn at its native value', () => {
  const { sensitivity } = data();
  for (const p of sensitivity.points) {
    p.values.visc50 = 35 + .14 * p.pct;
    p.by_key.visc50 = { lo: 30, hi: 380, status: 'unverified' };
    p.values.margin_per_bbl = -49 + .14 * p.pct;
    p.by_key.margin_per_bbl = { lo: -380, hi: -30, status: 'unverified' };
  }
  sensitivity.current = sensitivity.points[1];
  const { root } = fixture({ sensitivity });
  for (const [k, match] of [['visc50', /Target ≥ 30 and ≤ 380 cSt · max above plot · Unverified/],
    ['margin_per_bbl', /Target ≥ -380 and ≤ -30 \$\/bbl · min below plot · Unverified/]]) {
    const c = card(root, k), ys = nodes(c, n => n.class === 'chy-sens-sample').map(n => +n.cy);
    assert.ok(Math.max(...ys) - Math.min(...ys) > 30, '35–49 should occupy over half the 56-unit plotting height');
    const lines = nodes(c, n => n.class === 'chy-sens-limit');
    assert.equal(lines.length, 1);
    assert.ok(+lines[0].y1 >= 10 && +lines[0].y1 <= 66);
    assert.match(c.textContent, match);
  }
});

test('computed percentage labels round only for display; inactive remainder is held at zero, not proportional', () => {
  const { sensitivity, components, p } = data();
  const ratio = 100 / 3;
  sensitivity.current = p(ratio); sensitivity.current_pct = ratio;
  sensitivity.points.push(sensitivity.current);
  for (const point of sensitivity.points) {
    point.volumes_bbl[1] += point.volumes_bbl[2]; point.volumes_bbl[2] = 0;
  }
  const { root, requested, applied } = fixture({ sensitivity, components });
  const compare = where(root, 'className', 'chy-sens-compare').textContent;
  assert.match(compare, /Current ≈ 33.333% Preview ≈ 33.333%/);
  assert.equal(Number(aria(root, 'Exact pool percentage').value), ratio);
  assert.equal(where(root, 'type', 'range')['aria-valuetext'], '≈ 33.333% modeled');
  dispatch(button(root, 'Apply preview'), 'click');
  assert.strictEqual(applied[0], sensitivity.current);
  const reset = nodes(root, n => n.dataset.streamIdx === 2)[0];
  assert.match(reset.textContent, /Cycle oil Held at zero/);
  assert.match(nodes(root, n => n.dataset.streamIdx === 1)[0].textContent, /Cutter Proportional/);
  const pct = 33.3333333334;
  enter(aria(root, 'Exact pool percentage'), pct);
  assert.ok(button(root, 'Apply preview').disabled);
  dispatch(button(root, 'Model exact %'), 'click');
  assert.deepEqual(requested, [pct], 'display-equivalent numbers are not the same modeled split');
  const pair = fixture({ sensitivity: { ...sensitivity, mode: 'pair', comp_b_idx: 2 } });
  assert.match(nodes(pair.root, n => n.dataset.streamIdx === 2)[0].textContent, /Cycle oil Exchange/);
});

test('primary grid prioritizes modeled core/economics and every active target; other trends remain coordinated in disclosure', () => {
  const { root } = fixture();
  const primary = where(root, 'className', 'chy-sens-metrics'), more = where(root, 'tag', 'details');
  assert.deepEqual(primary.children.map(c => c.dataset.metric), ['visc50','sulfur','api','cost_per_bbl','margin_per_bbl','water']);
  assert.equal(!!more.open, false);
  assert.match(more.textContent, /More properties \(2\)/);
  assert.ok(card(more, 'net_sell_per_bbl') && card(more, 'slider_adj_per_bbl'));
  enter(where(root, 'type', 'range'), 100);
  assert.equal(where(card(more, 'net_sell_per_bbl'), 'tag', 'svg')['aria-valuenow'], '100');
  const { sensitivity } = data();
  for (const p of sensitivity.points) for (const k of ['flash_f', 'alsi', 'pour_f']) p.by_key[k] = { hi: 10, status: 'unverified' };
  const manyTargets = fixture({ sensitivity }).root;
  const visible = where(manyTargets, 'className', 'chy-sens-metrics');
  assert.equal(visible.children.length, 9);
  for (const k of ['flash_f', 'alsi', 'pour_f', 'water']) assert.ok(card(visible, k), `${k} stays visible even without modeled values`);
});

test('active trace target keeps its native unit and blanks in Studio and browser workbook', () => {
  const { sensitivity, components } = data();
  sensitivity.metric_meta = { vanadium: { label: 'Vanadium', unit: 'mg/kg' } };
  sensitivity.preview_pct = 50;
  for (const p of sensitivity.points) {
    p.values.vanadium = p.pct === 50 ? null : p.pct;
    p.by_key.vanadium = { hi: 100, status: p.pct === 50 ? 'unverified' : 'ok' };
  }
  const { root } = fixture({ sensitivity, previewPct: 50 });
  assert.match(card(root, 'vanadium').textContent, /Vanadium.*mg\/kg.*No modeled value/);
  const { rows } = sensitivitySheet(sensitivity, components, 'Volume Refutas');
  const head = rows[0].cells, ix = head.indexOf('Vanadium (mg/kg)');
  assert.ok(ix >= 0);
  const preview = rows.find(r => r.cells[0] === 'Preview');
  assert.equal(preview.cells[ix], null);
  assert.deepEqual(preview.cells.slice(2, 8), sensitivity.points[2].volumes_bbl);
  assert.match(preview.cells.at(-2), /Vanadium: not modeled/);
  assert.match(preview.cells.at(-1), /Unverified/);
  assert.ok(!head.includes('TSP (wt%)'));
});

test('heel can be toggled into the adjustable pool and labeled accordingly in composition', () => {
  const { components, sensitivity } = data();
  const toggled = [];
  const withHeel = {
    ...sensitivity,
    include_heel: true,
    comp_a_idx: 3,
    adjustable_indices: [0, 1, 2, 3],
  };
  const { root } = fixture({ components, sensitivity: withHeel, includeHeel: true, onToggleHeel: v => toggled.push(v) });
  const vary = where(root, 'aria-label', 'Vary stream');
  assert.ok(vary.children.some(o => o.value === '3' && o.textContent.includes('T-7 heel')));
  const heelRow = where(root, 'tag', 'tbody').children[3];
  assert.match(heelRow.textContent, /T-7 heel Heel · Varied/);
  const cb = where(root, 'aria-label', 'Include heel in sensitivity');
  assert.equal(cb.checked, true);
  cb.checked = false;
  dispatch(cb, 'change');
  assert.deepEqual(toggled, [false]);
});
