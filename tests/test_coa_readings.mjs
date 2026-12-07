// node --experimental-default-type=module --test tests/test_coa_readings.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readingRow, fileReadings, mergeReadings, earlierTankReadings } from '../static/js/coa_readings.js';

class Element extends EventTarget {
  constructor(tag) {
    super();
    this.tag = tag;
    this.children = [];
    this.classList = { toggle() {} };
  }
  setAttribute(k, v) { this[k] = v; }
  append(child) { this.children.push(child); }
}
globalThis.Node = Element;
globalThis.document = { createElement: tag => new Element(tag) };

const pending = { key: 'tsp', label: 'TSP (potential total sediment)', value: 'Pending', status: 'pending',
  method: 'ASTM D4870', procedure: 'Procedure A', coa_revision: '5', sample_id: 'HB2',
  reported_label: 'Potential Total Sediment', source_document_id: 21, unit: 'wt%' };
const tsa = { ...pending, key: 'tsa', label: 'TSA (accelerated total sediment)', value: '0.11', status: 'reported',
  procedure: 'Procedure B', reported_label: 'Accelerated Total Sediment' };
const revised = { ...pending, status: 'reported', value: '0.08', coa_revision: '6', source_document_id: 42 };
const rowOf = s => readingRow(s, new Map(), () => false, () => null, () => {});

test('ordinary editor round-trip keeps baseline metadata, qualifier, source and override', () => {
  const baseline = { ...tsa, value: '≤0.12', evidence: 'baseline', coverage_mass_pct: 0,
    qualifier: '≤', user_override: true };
  assert.deepEqual(rowOf(baseline).read(), baseline);
  assert.deepEqual(fileReadings([baseline], 42), [baseline]);
  const row = rowOf(pending);
  const result = row.tr.children[1].children[0];
  result.value = '0';
  result.dispatchEvent(new Event('input'));
  const saved = row.read();
  assert.equal(saved.value, '0');
  assert.equal(saved.status, undefined); // server derives reported, not stale pending
  assert.equal(saved.user_override, true);
  assert.equal(saved.method, pending.method);
  assert.equal(saved.reported_label, pending.reported_label);
  assert.deepEqual(mergeReadings([saved], [revised]), [saved]);
});

test('same sample / different methods survive a revision and retry', () => {
  const otherMethod = { ...pending, method: 'ISO 10307-2' };
  const otherProcedure = { ...pending, procedure: 'Modified Procedure A' };
  const otherSample = { ...pending, sample_id: 'HB1' };
  const merged = mergeReadings([pending, tsa, otherMethod, otherProcedure, otherSample], [revised]);
  assert.deepEqual(merged, [revised, tsa, otherMethod, otherProcedure, otherSample]);
  assert.deepEqual(mergeReadings(merged, [revised]), merged);
  assert.deepEqual(mergeReadings(merged, [pending]), merged);
});

test('ordinary review keeps viscosity temperatures and coverage, but invalidates a changed prediction', () => {
  const s = { key: 'visc50', label: 'Viscosity @ 50°C', value: '170', unit: 'cSt', evidence: 'predicted',
    visc_basis: 'mass', coverage_volume_pct: null, coverage_mass_pct: 45, visc_note: 'Walther estimate',
    viscosity_sources: [{ source: 'Cutter', method: 'walther_one_point', source_temps_c: [100],
      source_values_cst: [25], target_temp_c: 50, value_cst: 170, walther_slope: 3.5 }] };
  assert.deepEqual(rowOf(s).read(), s);
  for (const [cell, text] of [[1, '180'], [2, 'cP']]) {
    const row = rowOf(s);
    const inp = row.tr.children[cell].children[0];
    inp.value = text;
    inp.dispatchEvent(new Event('input'));
    const updated = row.read();
    assert.equal(updated.evidence, 'assumed');
    assert.equal(updated._override, true);
    assert.equal(updated.coverage_volume_pct, 0);
    assert.equal(updated.coverage_mass_pct, 0);
    for (const k of ['visc_basis', 'visc_note', 'viscosity_sources']) assert.ok(!(k in updated));
    assert.ok(s.viscosity_sources.length); // the original reading was not mutated
  }
});

test('new shore-tank certificate retains only previous revisions of that tank and lab sample', () => {
  const cert = { tank_id: 'T1', lab: 'AmSpec', document_id: 21, specs: [pending, tsa] };
  const history = [cert, { ...cert, tank_id: 'T2', specs: [{ ...tsa, value: '7' }] },
    { ...cert, lab: 'Another lab', specs: [{ ...tsa, value: '6' }] },
    { ...cert, specs: [{ ...tsa, coa_revision: '12', value: '5' }, { ...tsa, sample_id: '', value: '4' },
      { ...tsa, sample_id: 'Other', value: '3' }] }];
  const prior = earlierTankReadings(history, 'T1', ' AMSPEC ', [revised]);
  assert.deepEqual(mergeReadings(prior, [revised]), [revised, tsa]);
  assert.deepEqual(earlierTankReadings(history, 'T1', '', [revised]), []);
});
