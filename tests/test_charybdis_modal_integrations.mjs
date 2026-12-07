// node --test tests/test_charybdis_modal_integrations.mjs — renders the actual dialogs without a server.
import test from 'node:test';
import assert from 'node:assert/strict';
import { editedStreamReading, openBackcastModal, openCarrierPickerModal, openCompareModal, openEditStreamSpecsModal } from '../static/js/charybdis_modals.js';
import { viscosityMethodLabel } from '../static/js/charybdis_visuals.js';

class Element extends EventTarget {
  constructor(tag = '') { super(); this.tag = tag; this.children = []; this.style = {}; this.dataset = {}; this.value = ''; }
  append(x) { this.children.push(x); if (x instanceof Element) x.parent = this; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this); }
  replaceChildren(...xs) { this.children = xs; }
  setAttribute(k, v) { this[k] = v; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  *walk() { yield this; for (const x of this.children) if (x instanceof Element) yield* x.walk(); }
  get text() { return this.children.map(x => x instanceof Element ? x.text : x).join(' '); }
}
globalThis.Node = Element;
const root = new Element(), toasts = new Element();
globalThis.document = { createElement: tag => new Element(tag), getElementById: id => id === 'toasts' ? toasts : root };

test('editing a frozen value clears inherited qualifiers, method and coverage on just that row', () => {
  const s = { key: 'tsp', label: 'TSP', value: '<0.04', qualifier: '<', unit: 'wt%', status: 'reported',
    evidence: 'baseline', bound_kind: 'upper', coverage_mass_pct: 75, method: 'stored method', sample_id: 'HB1' };
  assert.deepEqual(editedStreamReading(s, s.label, s.value, s.unit), s);
  assert.deepEqual(editedStreamReading(s, s.label, '0.06', s.unit), {
    key: 'tsp', label: 'TSP', value: '0.06', unit: 'wt%', _override: true, evidence: 'assumed', coverage_mass_pct: 0 });
  assert.equal(editedStreamReading(s, s.label, '', s.unit), null);
  assert.equal(s.coverage_mass_pct, 75);
  const v = { key: 'visc50', label: 'Viscosity', unit: 'cSt', value: '81', evidence: 'predicted',
    coverage_volume_pct: 100, visc_trace_for: ['visc50', '81.0', 'cst', ''] };
  assert.deepEqual(editedStreamReading(v, v.label, '44', v.unit), {
    key: 'visc50', label: 'Viscosity', unit: 'cSt', value: '44', evidence: 'assumed', _override: true, coverage_volume_pct: 0 });
});

test('saved comparison and picker preview label each modeled viscosity with its own method', () => {
  const blends = ['mass', 'linear'].map((basis, i) => ({ id: i + 1, blend_code: `S${i}`, name: `Study ${i}`,
    headline: { visc50: i ? 22 : 12 }, model_config: { visc_basis: basis }, evaluation: { status: 'warn',
      rows: [{ key: 'tsp', status: 'unverified' }] }, custom_limits: { tsp: { max: 0.1 } } }));
  openCompareModal([1, 2], blends);
  const comparison = root.children.at(-1).text;
  assert.ok(comparison.includes(`12.0 cSt · ${viscosityMethodLabel('mass')}`) || comparison.includes(`12 cSt · ${viscosityMethodLabel('mass')}`));
  assert.ok(comparison.includes(viscosityMethodLabel('linear')));
  assert.match(comparison, /UNVERIFIED/);
  openCarrierPickerModal({ blends, initialTab: 'blends' });
  const preview = root.children.at(-1).text;
  assert.ok(preview.includes(`12.0 cSt (${viscosityMethodLabel('mass')})`));
  assert.ok(preview.includes(`22.0 cSt (${viscosityMethodLabel('linear')})`));
  assert.ok(!preview.includes(viscosityMethodLabel('vol')));
});

test('a confirmed family and origin can be entered without adopting the model inference', () => {
  const c = { label: 'Resid', modeled_feedstock_family: 'SLURRY', feedstock_origin: 'Previous plant', specs: [] };
  openEditStreamSpecsModal(c);
  const nodes = [...root.children.at(-1).walk()];
  const family = nodes.find(n => n.placeholder?.includes('ATB'));
  assert.equal(family.value, '');
  family.value = 'ATB';
  nodes.find(n => n.placeholder?.includes('stated origin')).value = 'Plant 7';
  nodes.find(n => n.tag === 'button' && n.text === 'Apply Specs').dispatchEvent(new Event('click'));
  assert.equal(c.feedstock_family, 'ATB');
  assert.equal(c.feedstock_origin, 'Plant 7');
  assert.notEqual(c._customSpecsEdited, true);
});

test('backcast accepts quantities without percentage entry and reloads original units for revision', async t => {
  const prior = { id: 8, revision: 1, is_current_revision: true, coa_id: 7, actual_basis: 'volume', sample_ref: 'HB1',
    actual_recipe: [{ label: 'Resid', input_qty: 30, input_unit: 'mL', pct: 60 },
      { label: 'Cutter', input_qty: .02, input_unit: 'L', pct: 40 }] };
  const requests = [];
  t.mock.method(globalThis, 'fetch', async (path, opts) => {
    requests.push([path, JSON.parse(opts.body)]); return { ok: true, text: async () => '{}' };
  });
  for (const revising of [false, true]) {
    let done;
    const updated = new Promise(resolve => { done = resolve; });
    await openBackcastModal({ id: 3, blend_code: 'B3', backcast_history: [prior] }, { onUpdated: done });
    const modal = root.children.at(-1), all = () => [...modal.walk()];
    const field = label => all().find(n => n.tag === 'label' && n.children[0] === label).children[1];
    const btn = text => all().find(n => n.tag === 'button' && n.text === text);
    const inputs = p => all().filter(n => n.placeholder === p);
    const units = () => all().filter(n => n['aria-label'] === 'Actual recipe unit');
    assert.match(modal.text, /30 mL \(60%\)/);
    const basis = field('Actual recipe basis');
    if (revising) {
      const rev = field('New sample or update a report'); rev.value = '8'; rev.onchange();
      assert.equal(basis.value, 'volume');
      assert.deepEqual(inputs('Amount').map(n => n.value), [30, .02]);
      assert.deepEqual(units().map(n => n.value), ['mL', 'L']);
    } else {
      basis.value = 'mass'; basis.onchange();
      btn('+ Add actual source').dispatchEvent(new Event('click'));
      units()[0].value = 'g';
      basis.value = 'volume'; basis.onchange();
      assert.equal(units()[0].value, ''); // no silent g -> mL or mass% -> vol%
      units()[0].value = 'mL';
      btn('+ Add actual source').dispatchEvent(new Event('click'));
      assert.equal(units()[1].value, 'mL');
      units()[1].value = 'L';
      inputs('Actual source / stream').forEach((n, i) => { n.value = prior.actual_recipe[i].label; });
      inputs('Amount').forEach((n, i) => { n.value = prior.actual_recipe[i].input_qty; });
      field('Filed COA').value = '7';
    }
    btn('Save lab report').dispatchEvent(new Event('click'));
    await updated;
    const [path, body] = requests.at(-1);
    assert.equal(path, '/api/blends/3/backcasts');
    assert.equal(body.actual_basis, 'volume');
    assert.deepEqual(body.actual_recipe, prior.actual_recipe.map(({ label, input_qty, input_unit }) =>
      ({ label, input_qty, input_unit, source_lot: '' })));
    assert.equal(body.revises_id, revising ? 8 : null);
  }
});
