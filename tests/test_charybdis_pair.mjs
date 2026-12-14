import test from 'node:test';
import assert from 'node:assert/strict';
import { available, initialPair, metricState, nearestSplit, splitVolumes, stockOK } from '../static/js/charybdis_pair.js';

test('pair allocation preserves parcel size, never rounds inventory up, and respects the circulation floor', () => {
  assert.deepEqual(splitVolumes(45001, 25), [11250.25, 33750.75]);
  assert.deepEqual(splitVolumes(45001, 100), [45001, 0]);
  const tank = { pumpable_bbl: 6000.9, above_min_circ_bbl: 1120.9 };
  assert.equal(available(tank, 'critical_heel'), 6000);
  assert.equal(available(tank, 'min_circ'), 1120);
  assert.equal(stockOK({ volumes_bbl: [1120, 6000] }, [1120, 6000]), false);
  assert.equal(stockOK({ issues: [], volumes_bbl: [1120, 6000] }, [1120, 6000]), true);
  assert.equal(stockOK({ issues: [], volumes_bbl: [1120.01, 5999.99] }, [1120, 6000]), false);
});

test('first pair prefers tested stock, including a low sulfur source, over larger untested tanks', () => {
  const tanks = [{ id: 'large', pumpable_bbl: 100000 }, { id: 'a', pumpable_bbl: 15000, coa: { sulfur: 0.4, visc50: 100 } },
    { id: 'b', pumpable_bbl: 80000, coa: { sulfur: 2.4, visc50: 400 } }];
  assert.deepEqual(initialPair(tanks, .5), ['a', 'b']);
});

test('split shortcut never interpolates, promotes unverified core readings or ignores a different known breach', () => {
  function point(pct) {
    return { pct, status: 'unverified', issues: [], volumes_bbl: [pct, 100-pct],
      values: { sulfur: .4, visc50: 190 }, by_key: {
        sulfur: { hi: .5, coverage_pct: 100, status: 'ok' },
        visc50: { lo: 30, hi: 380, coverage_pct: 100, status: 'ok' },
      } };
  }
  const points = [50, 55, 60, 65, 70, 75, 80].map(point);
  points[0].issues.push('exceeds stock');
  points[1].by_key.visc50.status = 'unverified';
  points[2].by_key.sulfur.coverage_pct = 99.99;
  points[3].status = 'fail';
  points[4].by_key.sulfur.status = 'warn';
  points[5].values.sulfur = .5001;
  assert.equal(metricState(points[2], 'sulfur'), 'unknown');
  assert.equal(metricState(points[4], 'sulfur'), 'near');
  assert.equal(nearestSplit(points, 51, [80, 80]), points[6]);
  assert.equal(nearestSplit(points, 51, [79, 80]), undefined);
});
