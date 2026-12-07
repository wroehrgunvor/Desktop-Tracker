import test from 'node:test';
import assert from 'node:assert/strict';
import { viscositySource, solveTwoClientExact, buildFallbackBlendXlsxBytes } from '../static/js/charybdis.js';

const row = (key, value, extra = {}) => ({ key, value: String(value), ...extra });
const stream = (label, volume_bbl, api, ...specs) => ({ label, volume_bbl, input_unit: 'BBL', input_qty: volume_bbl,
  specs: [row('api', api), ...specs] });
const translate = (v, t, b) => Number((Math.exp(Math.log(v + .7) * ((t + 273.15)/323.15)**b) - .7).toFixed(2));

test('50°C qualification honors source temperature, both Walther forms, and unsupported readings', () => {
  const c = stream('retained stock', 900, 12, row('visc', 530, { label:'Kinematic viscosity @ 104°F', unit: 'cSt' }));
  assert.equal(viscositySource(c, {walther_slope: 4.5}).value_cst, translate(530, 40, 4.5));
  c.specs.push(row('visc100', 18, {unit:'mm²/s'}));
  const src = viscositySource(c, {walther_slope: 1});
  const fitted = Math.log(Math.log(530.7) / Math.log(18.7)) / Math.log(373.15 / 313.15);
  assert.equal(src.value_cst, translate(530, 40, fitted));
  assert.deepEqual(src.source_temps_c, [40, 100]);
  assert.equal(src.evidence, 'estimated');
  for (const bad of [row('visc', 20), row('visc50', 20, {reported_label:'120°C'}), row('visc40', 20, {unit:'cP'})]) {
    assert.equal(viscositySource({specs: [bad]}).value_cst, null);
  }
  c.specs.push(row('visc50', 200));
  assert.equal(viscositySource(c).value_cst, 200);
  assert.equal(viscositySource(c).evidence, 'measured');
});

test('ratio inversion and Excel agree on translated input without promoting it to measured', () => {
  const c = [stream('A', 700, 10, row('visc40', 530)), stream('B', 300, 24, row('visc100', 4))];
  for (const basis of ['vol', 'mass', 'linear']) {
    const cfg = {visc_basis:basis, walther_slope:4};
    const vals = [translate(530, 40, 4), translate(4, 100, 4)];
    const weights = [700, 300].map((q,i) => basis === 'mass' ? q * 141.5/(131.5 + [10,24][i]) : q);
    const avg = a => (weights[0]*a[0]+weights[1]*a[1])/(weights[0]+weights[1]);
    const offset = basis === 'mass' ? .7 : .8;
    const t = basis === 'linear' ? avg(vals) : Math.exp(Math.exp(avg(vals.map(v=>Math.log(Math.log(v+offset)))))) - offset;
    const draft = {name:'fixture',components:c,spec_profile:'CUSTOM',target_total_bbl:1000,model_config:cfg};
    const sol = solveTwoClientExact(0, 1, 'visc50', t, draft);
    assert.equal(sol.vol_a_bbl, 700);
    assert.equal(sol.vol_b_bbl, 300);
    const book = buildFallbackBlendXlsxBytes({draft, evalRes:{headline:{visc50:t}, components:c}, blendsList:[], ctx:{}});
    const xml = new TextDecoder().decode(book);
    assert.match(xml,/Walther estimate from 530 cSt @ 40°C/);
    assert.match(xml,/Walther estimate from 4 cSt @ 100°C/);
  }
});
