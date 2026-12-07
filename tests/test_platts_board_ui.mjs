// Real schedule, flag, To Do and movement-drawer renderers; no database or network.
import test from 'node:test';
import assert from 'node:assert/strict';
import { ISSUES } from '../static/js/board.js';
import { flagsCell, moveIndicators } from '../static/js/sheet.js';
import { todoRow } from '../static/js/todo.js';
import { renderPlattsCheck } from '../static/js/drawer.js';
import { specChips } from '../static/js/coas.js';

class Element extends EventTarget {
  constructor(tag) { super(); Object.assign(this, { tag, children: [], style: {}, dataset: {} }); }
  append(...xs) { this.children.push(...xs); }
  setAttribute(key, value) { this[key] = value; }
  get text() { return this.children.map(x => x instanceof Element ? x.text : x).join(' '); }
  *all(tag) {
    if (this.tag === tag) yield this;
    for (const child of this.children) if (child instanceof Element) yield* child.all(tag);
  }
}
globalThis.Node = Element;
globalThis.document = { createElement: tag => new Element(tag) };

test('schedule indicator, Flags and To Do show verification in amber, not green or off-spec', () => {
  const flag = { code: 'platts_verify', title: 'Platts: TSP unverified — obtain a representative lab result',
    short: 'TSP unverified', severity: 'warning', detail: 'Cargo composite: ≤0.08 wt% baseline; 100% mass coverage.' };
  const m = { deals: [{ is_platts_window: true }], platts_status: { status: 'warn', unverified_assays: ['TSP'], tooltip: flag.detail },
    warnings: [flag] };
  const badge = () => moveIndicators(m).children[0];
  assert.match(badge().text, /TSP unverified/);
  assert.match(badge().className, /\bwarn\b/);
  assert.match(badge().title, /≤0.08/);
  assert.ok(ISSUES.some(x => x.code === flag.code));
  const flagBtn = [...flagsCell({ key: 'flags' }, m).all('button')][0];
  assert.equal(flagBtn.text, flag.short);
  assert.match(flagBtn.className, /warning/);
  const task = todoRow({ key: flag.code, group: 'later', by: 'us', text: flag.title, severity: 'warning', due: '2026-12-01',
    counterparties: [], movement_type: 'BARGE', move_date: '2026-12-01' }, false);
  assert.ok([...task.all('button')].some(b => b.className === 'status warning' && b.text.includes('TSP unverified')));
  m.platts_status.status = 'fail';
  assert.match(badge().className, /\bfail\b/);
  m.platts_status = { status: 'pending' };
  assert.doesNotMatch(badge().className, /\bok\b/);
  assert.match(badge().text, /pending/);
});

const row = { key: 'tsp', label: 'Total sediment potential', short: 'TSP', limit: '≤0.1 wt%',
  shore_status: 'unverified', shore_evidence: 'baseline', shore_reading: '≤0.08 wt%', shore_coverage_mass_pct: 25,
  loaded_status: 'unverified', loaded_evidence: 'baseline', loaded_reading: '0.04 wt%', loaded_coverage_mass_pct: 100,
  status: 'unverified' };
const render = (r, status) => renderPlattsCheck({ platts_check: { status, legs: [{ source_tanks: [], profile_name: 'Marine fuel',
  profile_symbols: 'MF05', shore_label: 'Predicted blend', loaded_label: 'Cargo', rows: [r] }] } });

test('drawer keeps bounds and labels both sides, including full-coverage modeled cargo', () => {
  const el = render(row, 'warn');
  assert.match(el.text, /TSP unverified/);
  const cells = [...el.all('td')];
  assert.match(cells[2].text, /≤0.08 wt%.*Planning baseline.*Unverified.*25% input mass covered · 75% without matching assay/);
  assert.match(cells[3].text, /0.04 wt%.*Planning baseline.*Unverified.*100% input mass covered/);
  assert.equal(cells[4].text, 'Unverified');
  assert.ok(![...el.all('span')].some(x => /\bok\b/.test(x.className || '')));
  const missing = render({ ...row, loaded_evidence: 'missing', loaded_reading: 'Not reported', loaded_coverage_mass_pct: 0 }, 'warn');
  assert.match(missing.text, /Not reported.*No matching assay.*Unverified.*100% without matching assay/);
});

test('direct cargo lab can supersede shore baseline; the shore reading never inherits its OK badge', () => {
  const lab = { ...row, loaded_status: 'ok', loaded_evidence: 'measured', status: 'ok' };
  const cells = [...render(lab, 'ok').all('td')];
  assert.match(cells[2].text, /Planning baseline.*Unverified/);
  assert.doesNotMatch(cells[2].text, /\bOK\b/);
  assert.match(cells[3].text, /Reported measurement.*OK/);
  const bound = render({ ...lab, loaded_status: 'fail', loaded_evidence: 'reported_bound',
    loaded_reading: '>0.10 wt%', status: 'fail' }, 'fail');
  assert.match(bound.text, />0.10 wt%.*Reported bound.*OFF-SPEC/);
  assert.match(bound.text, /Off-spec/);
});

test('cargo quality chip and overflow keep separate qualifiers and legacy forecast evidence', () => {
  const s = { key: 'tsp', label: 'TSP', value: '0.08', qualifier: '<', unit: 'wt%' };
  const source = { notes: 'Predicted post-blend specs for sale' };
  assert.match(specChips([s], 1, source)[0].text, /<0.08 wt%.*unverified.*0% input mass covered/);
  assert.match(specChips([s], 0, source)[0].title, /<0.08 wt%.*unverified/);
  assert.doesNotMatch(specChips([s], 1)[0].text, /baseline/);
});
