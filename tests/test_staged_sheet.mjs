import assert from 'node:assert/strict';
import test from 'node:test';
import {
  barrels, blankPlan, example, fillVolume, handoff, missingInputs, parcel, pricing, removeRow,
  resizeFlows, supply, transfers,
} from '../static/js/charybdis_staged_plan.js';

test('fresh live plan uses actual tank balances and never inserts sample deliveries, prices or target sizes', () => {
  const p = blankPlan('2026-12-16', [{ id: '007', projected_bbl: 344.25, coa: { specs: [] } }]);
  assert.equal(p.pools[0].opening_bbl, 344.25);
  assert.deepEqual(p.parcels, []);
  assert.deepEqual(p.feeds, []);
  p.feeds.push(supply({ label: 'Small parcel', volume_bbl: 100 }));
  p.parcels.push(parcel('USGC_NO6_10', 1));
  resizeFlows(p);
  assert.equal(p.feeds[0].avail_bbl, 100);
  assert.equal(p.parcels[0].target_total_bbl, null);
  assert.deepEqual(pricing(p), { costs: false, margin: false });
  assert.match(missingInputs(p)[0], /target/);
  assert.deepEqual(p.flows, { receipts: [[0]], draws: [[0]], bypass: [[0]] });
});

test('incoming parcels default to shore loops, share supply across targets and export without tanks', () => {
  const plan = blankPlan('2026-12-16');
  plan.feeds.push(supply({ label: 'Incoming', volume_bbl: 100 }));
  plan.parcels.push(parcel('USGC_NO6_10', 1, 60), parcel('USGC_HSFO', 2, 50));
  resizeFlows(plan);
  assert.equal(plan.feeds[0].allow_bypass, true);
  assert.deepEqual(missingInputs(plan), []);
  plan.flows.bypass[0][0] = 60;
  assert.equal(fillVolume(plan, {}, 'bypass', 0, 1), 40);
  const sheet = handoff(plan, { pools: [], parcels: [], ledger_issues: [] });
  assert.deepEqual(sheet.tabs[1][2], [['Shore loop', 'Incoming', plan.parcels[0].name, 60]]);
  plan.feeds[0] = supply({ volume_bbl: 100, allow_bypass: false });
  assert.match(missingInputs(plan)[0], /enable a shore loop/);
});

test('filling reserves bypass, other parcels, supply limits, tank space and max draw', () => {
  const plan = example('2026-12-16');
  const ev = { pools: [{ drawable_bbl: 31500 }] };
  plan.flows.bypass[0][1] = 1500;
  assert.equal(fillVolume(plan, ev, 'receipts', 0, 0), 14500);
  plan.pools[0].gross_safe_fill = 30000;
  assert.equal(fillVolume(plan, ev, 'receipts', 0, 0), 12000);
  plan.flows.receipts[0][0] = 12000;
  plan.flows.draws[0][0] = 0;
  assert.equal(fillVolume(plan, ev, 'bypass', 0, 0), 2500);
  assert.equal(fillVolume(plan, ev, 'draws', 0, 0), 26000);
  plan.pools[0].max_draw_bbl = 23000;
  assert.equal(fillVolume(plan, ev, 'draws', 0, 0), 19000);
  plan.parcels[0].volume_mode = 'range';
  plan.parcels[0].max_total_bbl = 15000;
  assert.equal(fillVolume(plan, ev, 'draws', 0, 0), 11000);
});

test('removing middle rows keeps routes attached to the correct assets, including direct deliveries', () => {
  const plan = example('2026-12-16');
  plan.flows.bypass[2][2] = 500;
  for (const key of ['pools', 'parcels', 'feeds']) removeRow(plan, key, 1);
  resizeFlows(plan);
  assert.deepEqual(plan.flows.receipts, [[16000, 0], [0, 28000]]);
  assert.deepEqual(plan.flows.draws, [[26000, 0], [0, 30000]]);
  assert.deepEqual(plan.flows.bypass, [[0, 0], [0, 500]]);
  const next = structuredClone(plan.flows);
  next.bypass[1][1] = 0;
  assert.deepEqual(transfers(plan, next).at(-1),
    { key: 'bypass', from: 'Cracked resid', to: '3.5% HSFO', before: 500, value: 0 });
});

test('Excel volume cells accept grouping and k shorthand without silently treating bad paste as zero', () => {
  assert.deepEqual(['', ' 23.25k ', '23,250', '100.4', '-1', '12,34', 'n/a', '1e5'].map(barrels),
    [0, 23250, 23250, 100.4, null, null, null, null]);
});
