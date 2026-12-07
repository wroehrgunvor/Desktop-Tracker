// node --test tests/charybdis_evidence_ui.mjs — pure browser-side calculations, no live API.
import test from 'node:test';
import assert from 'node:assert/strict';
import { sedimentInputDisplay, sedimentReadout, savedSedimentSummary, blendVerdict, viscosityMethodLabel } from '../static/js/charybdis_visuals.js';
import { initCharybdis, showCharybdis, savedBlendToDraft, componentPayload, restoreRecipeSources, optimizerVerification,
  computeTargetVariance, solveTwoClientExact, solveClientOptimize, buildFallbackBlendXlsxBytes } from '../static/js/charybdis.js';

const predicted = { key: 'tsp', label: 'TSP', value: '≤0.08', unit: 'wt%', evidence: 'baseline', coverage_mass_pct: 25 };
const lineage = { source_lot: 'Lot-56', feedstock_origin: 'Origin X', feedstock_family: 'Stated family',
  source_ref: 'Ref-X', source_evidence: 'predicted', source_forecast_id: 1754 };
const result = {
  headline: { visc50: 120, tsp: 0.08, tsa: 0.03 },
  predicted_specs: [predicted],
  sediment_evidence: { tsp: predicted },
  evaluation: { status: 'warn', rows: [{ key: 'tsp', hi: 0.1, status: 'unverified', evidence: 'baseline', coverage_mass_pct: 25 }] },
};

test('baseline preserves bounds, gaps and method; no false pass at any coverage', () => {
  assert.equal(sedimentReadout(result, 'tsp').value, '≤0.08');
  assert.match(sedimentReadout(result, 'tsp').basis, /25% measured input mass · 75% without matching assay/);
  assert.deepEqual(sedimentReadout(result, 'tse'), { value: null, coverage: 0, basis: '0% measured input mass · 100% without matching assay' });
  assert.match(savedSedimentSummary(result)[0], /≤0.08 wt% planning baseline.+blend unverified/);
  assert.equal(blendVerdict(result), 'unverified');
  assert.equal(blendVerdict({ ...result, evaluation: { ...result.evaluation, status: 'fail' } }), 'fail');
  const full = { ...result, sediment_evidence: { tsp: { coverage_mass_pct: 100 } } };
  assert.equal(blendVerdict(full), 'unverified');
  const stale = { ...result, predicted_specs: [{ ...predicted, value: '0.005' }] };
  assert.equal(sedimentReadout(stale, 'tsp').value, '≤0.08');
  assert.equal(sedimentReadout({ ...stale, sediment_evidence: {} }, 'tsp').value, null);
  assert.equal(optimizerVerification({ status: 'unverified', solver_status: 'optimal' }).unverified, true);
  assert.equal(optimizerVerification({ status: 'optimal' }).unverified, false);
  // A legacy saved-blend number alone is neither a measured component nor a new-method TSP.
  const legacy = { headline: { sediment: 0.09 }, predicted_specs: [{ key: 'sediment', value: '0.09' }] };
  assert.equal(sedimentReadout(legacy, 'sediment').coverage, null);
  assert.equal(sedimentReadout(legacy, 'tsp').value, null);
  for (const key of ['tsp', 'tsa', 'tse', 'sediment']) {
    for (const value of [null, 0, 0.07, 0.20]) {
      assert.equal(computeTargetVariance(key, value, { max: 0.10 }).solveGoal, null);
      assert.match(computeTargetVariance(key, value, { max: 0.10 }).text, /Unverified/);
    }
    assert.throws(() => solveTwoClientExact(0, 1, key, 0.10), /cannot be solved/);
  }
  assert.ok(computeTargetVariance('sulfur', 0.4, { max: 0.5 }).solveGoal > 0);
});

test('draft copy, payload and solver preserve source identity, not the inferred family', () => {
  const a = { ...lineage, source_kind: 'BARGE', id: 32, label: 'Repeated', specs: [predicted] };
  const b = { ...a, id: 33, source_lot: 'Lot-other', source_forecast_id: null, feedstock_family: null };
  const draft = savedBlendToDraft({ raw_components: [a, b], components: [] });
  const calc = [a, b].map((c, i) => ({ index: i, source_kind: 'BARGE', label: 'Repeated', id: c.id, feedstock_family: 'inferred' }));
  const solved = restoreRecipeSources(calc, draft.components).map(componentPayload);
  for (const [i, raw] of [a, b].entries()) {
    for (const k of Object.keys(lineage)) assert.equal(solved[i][k], raw[k], k);
    assert.deepEqual(solved[i].specs, raw.specs);
    assert.notEqual(draft.components[i].specs[0], raw.specs[0], 'do not alias saved data');
  }
  const archived = { ...predicted, evidence: 'measured', coverage_mass_pct: 100 };
  for (const source_evidence of ['predicted', 'historical_average']) {
    const stream = { source_kind: 'BARGE', source_evidence, specs: [archived] };
    assert.equal(componentPayload(stream).specs[0].coverage_mass_pct, 0);
    if (source_evidence === 'historical_average') assert.ok(!componentPayload({ ...stream, predicted: true }).predicted);
    assert.equal(sedimentInputDisplay(stream, archived).coverage, 0);
    assert.equal(archived.coverage_mass_pct, 100, 'do not rewrite original');
    const edit = { ...predicted, _override: true };
    assert.match(sedimentInputDisplay(stream, edit).evidence, /Assumed/);
    assert.equal(componentPayload({ ...stream, specs: [edit] }).specs[0].coverage_mass_pct, 0);
  }
  const read = (value, extra) => sedimentInputDisplay({}, { key: 'tsp', value, ...extra });
  for (const value of ['Pending', 'ND', '', 'Trace']) assert.equal(read(value).coverage, 0);
  assert.equal(read('0.12', { status: 'pending' }).coverage, 0);
  assert.equal(read('0.12', { qualifier: '<' }).value, '<0.12');
  assert.equal(read('ND (<0.12)').coverage, 100);
  assert.match(read('ND (<0.12)').evidence, /bound/);
});

test('client LP and alternate strategies optimize other constraints without enforcing sediment', () => {
  const stream = (label, sulfur, cost, tsp) => ({
    label, source_kind: 'ADHOC', volume_bbl: 500, input_qty: 500, input_unit: 'BBL', max_bbl: 1000, cost_per_bbl: cost,
    specs: [{ key: 'sulfur', value: String(sulfur) }, { key: 'tsp', value: String(tsp) }],
  });
  const payload = {
    components: [stream('A', 0.4, 10, 0.80), stream('B', 0.4, 40, 0.70)], model_config: { missing_spec_mode: 'zero_trace' },
    custom_limits: { sulfur: { max: 0.5 }, tsp: { max: 0.1 } }, spec_aims: { tsp: { max: 0.05 } }, spec_profile: 'CUSTOM',
    target_total_bbl: 1000, objective: 'min_cost', volume_mode: 'exact', prefer_fewer_streams: false, grade_economics: false,
  };
  const sol = solveClientOptimize(payload);
  assert.equal(sol.status, 'unverified');
  assert.equal(sol.solver_status, 'optimal');
  assert.deepEqual(sol.unverified_specs, ['tsp']);
  assert.equal(sol.components[0].volume_bbl, 1000);
  assert.equal(sol.effective_aims.tsp, undefined);
  assert.ok(sol.alternatives.length);
  for (const alt of sol.alternatives) {
    assert.equal(alt.status, 'unverified');
    assert.deepEqual(alt.unverified_specs, ['tsp']);
  }
  assert.throws(() => solveClientOptimize({ ...payload, objective: 'min_giveaway', giveaway_spec: 'tsa' }), /cannot be optimized/);
});

test('browser XLSX keeps method per recipe, numeric coverage and qualified baseline', () => {
  const incoming = { ...lineage, source_kind: 'BLEND', label: 'Earlier recipe', specs: [{ ...predicted, coverage_mass_pct: 99 }] };
  const draft = { custom_limits: { tsp: { max: 0.10 }, tse: { max: 0.10 } }, model_config: { visc_basis: 'mass' }, components: [incoming] };
  const calc = { source_kind: 'BLEND', label: 'Earlier recipe', index: 0, feedstock_family: 'Model inference', specs: [predicted] };
  const book = buildFallbackBlendXlsxBytes({ draft, evalRes: { ...result, predicted_specs: [{ ...predicted, value: '0.123456' }], components: [calc], sweep: { points: [{}] } },
    blendsList: [{ ...result, model_config: { visc_basis: 'linear' } }], ctx: {} });
  const xml = new TextDecoder().decode(book); // Fallback writes uncompressed OOXML parts.
  assert.ok(xml.includes(viscosityMethodLabel('mass')) && xml.includes(viscosityMethodLabel('linear')));
  assert.ok(xml.includes('≤0.08') && xml.includes('Unverified · blend lab needed'));
  assert.ok(xml.includes('Planning baseline · not measured on blend') && xml.includes('Input mass without matching assay'));
  assert.match(xml, /<v>25<\/v>.*?<v>75<\/v>/s);
  assert.doesNotMatch(xml, /Model inference|0\.123456|<v>99<\/v>/);
  for (const v of Object.values(lineage)) assert.ok(xml.includes(`>${v}<`), `missing workbook provenance: ${v}`);
  assert.doesNotMatch(xml, /Visc 50 \(Refutas\)|TSP \/ Sediment/);
});

test('live Studio renders matching baseline, explicitly missing assay and legacy target without a Hit action', async (t) => {
  class Element {
    constructor(tag) { Object.assign(this, { tag, children: [], style: {}, dataset: {}, classList: { toggle() {} } }); }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute(k, v) { this[k] = v; }
    addEventListener(event, fn) { this[`on${event}`] = fn; }
    remove() {}
    querySelector() { return null; }
    querySelectorAll() { return []; }
    get text() { return this.children.map((c) => c instanceof Element ? c.text : c).join(' '); }
    *walk(tag) {
      if (this.tag === tag) yield this;
      for (const c of this.children) if (c instanceof Element) yield* c.walk(tag);
    }
  }
  const root = new Element('root');
  const toasts = new Element('div');
  const draft = { id: 8, name: 'Historic', target_date: '2026-01-02', spec_profile: 'CUSTOM',
    blend_mode: 'in_tank', receiving_tank_id: 'T1', include_heel: true,
    custom_limits: { sulfur: { max: 0.5 }, sediment: { max: 0.12 }, tse: { max: 0.08 } },
    model_config: { visc_basis: 'mass' }, components: [
      { ...lineage, source_kind: 'BLEND', source_blend_id: 3, label: 'Saved', volume_bbl: 500, specs: [predicted] },
      { source_kind: 'ADHOC', label: 'Lot', volume_bbl: 500, specs: [] },
      { ...lineage, source_kind: 'HEEL', tank_id: 'T1', label: 'Saved heel (no COA)', volume_bbl: 0,
        _heelBasis: 'custom', specs: [], coa_id: null },
    ] };
  const mock = {
    Node: Element, document: { createElement: (tag) => new Element(tag), createElementNS: (_, tag) => new Element(tag),
      getElementById: (id) => id === 'toasts' ? toasts : root },
    location: { search: '?popout=charybdis' },
    localStorage: { getItem: (k) => k === 'charybdis_handoff' ? JSON.stringify(draft) : null, removeItem() {} },
    fetch: async (url, opts) => {
      if (url === '/api/blends') return Response.json({ blends: [] });
      if (url.includes('/context?')) return Response.json({ tanks: [{ id: 'T1', grade: 'LSFO', projected_bbl: 2000,
        coa: { id: 99, specs: [{ key: 'tse', value: '0.06' }] } }], profiles: [], target_date: draft.target_date });
      const request = JSON.parse(opts.body);
      assert.deepEqual(request.custom_limits, draft.custom_limits);
      assert.deepEqual(request.components[0].specs, [predicted]);
      for (const k of Object.keys(lineage)) assert.equal(request.components[0][k], lineage[k], k);
      const heel = request.components.find((c) => c.source_kind === 'HEEL');
      assert.deepEqual(heel.specs, [], 'loading a saved heel must not import the current tank assay into a historical gap');
      for (const k of Object.keys(lineage)) assert.equal(heel[k], lineage[k], k);
      if (url === '/api/charybdis/calc/optimize') {
        return Response.json({ engine_version: 2, status: 'unverified', evaluation_result: { ...result, components: request.components },
          alternatives: [{ label: 'Alternative recipe', objective: 'min_cost', status: 'unverified', unverified_specs: ['tsp'],
            sediment_evidence: { tsp: { ...predicted, value: '≥0.13' } }, total_bbl: 1000, components: request.components }] });
      }
      assert.equal(url, '/api/charybdis/calc/evaluate');
      return Response.json({ ...result, evaluation: { rows: [] }, coverage: { tsp: 100 }, components: request.components,
        total_bbl: 1000, total_mt: 140, model_config: draft.model_config, headline: { sulfur: 0.41, visc50: 120 } });
    },
  };
  for (const [k, v] of Object.entries(mock)) {
    const prev = Object.getOwnPropertyDescriptor(globalThis, k);
    Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true });
    t.after(() => prev ? Object.defineProperty(globalThis, k, prev) : delete globalThis[k]);
  }
  initCharybdis();
  await showCharybdis();
  const rows = [...root.walk('tr')];
  const quality = (label) => rows.find((r) => r.children[0]?.text === label)?.text;
  assert.match(quality('Sulfur'), /Hit /);
  assert.match(quality('Viscosity @ 50°C'), /mass-weighted/);
  assert.match(quality('TSP (potential)'), /≤0.08 wt% baseline.*Unverified.*25% measured input mass/);
  assert.match(quality('TSE (existent)'), /No baseline.*≤ 0.08 wt%.*0% measured input mass/);
  assert.match(quality('Sediment (method unspecified)'), /No baseline.*≤ 0.12 wt%.*100% without matching assay/);
  for (const key of ['TSP (potential)', 'TSE (existent)', 'Sediment (method unspecified)']) {
    assert.doesNotMatch(quality(key), /Hit |headroom|% vol/);
  }
  await [...root.walk('button')].find((b) => b.text === '⚡ Optimize').onclick();
  assert.match(root.text, /Modeled targets optimized · sediment unverified/);
  assert.doesNotMatch(root.text, /✓ Optimal Recipe/);
  const alt = [...root.walk('button')].find((b) => b.text.includes('Alternative recipe'));
  assert.match(alt.title, /≥0.13 wt% baseline/);
  await alt.onclick();
  assert.match(root.text, /Modeled targets optimized · sediment unverified/);
  assert.match(toasts.text, /sediment unverified/);
});
