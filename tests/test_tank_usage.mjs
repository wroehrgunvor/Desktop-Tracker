import test from 'node:test';
import assert from 'node:assert/strict';
import { buildUsage, rolling } from '../static/js/tank_usage.js';
import { addDays } from '../static/js/util.js';

const date = i => addDays('2026-10-01', i);
const move = (i, ...tank_legs) => ({ move_date: date(i), tank_legs });
const leg = (tank_id, effective_bbl, is_actual = true) => ({ tank_id, effective_bbl, is_actual });
const gauge = (tank_id, i = 0) => ({ tank_id, gauge_date: date(i) });
function projection(closes) {
  return {
    tanks: [
      { id: 'A', gross_safe_fill: 100 },
      { id: 'B', gross_safe_fill: 300, is_active_lease: 1 },
      { id: 'C', gross_safe_fill: 900, is_active_lease: 0 },
    ],
    days: closes.map(([A, B = 0, C = 0], i) => ({ date: date(i), balances: { A, B, C }, states: {} })),
    include_potential: false,
  };
}

test('calendar averages roll on quiet days and include gauge resets without fabricating flow', () => {
  const data = projection([[50], [30], [30], [30], [30], [30], [30], [45]]);
  const { rows } = buildUsage(data, [move(1, leg('A', -20))], [gauge('A'), gauge('A', 7)]);
  const values = rolling(rows[0], 7);
  assert.equal(values[6].average, 230 / 7);
  assert.equal(values[7].average, 225 / 7);
  assert.equal(values[7].incoming, 0);
  assert.equal(values[7].idle, 6);
  assert.equal(values[7].turns, 20 / (225 / 7));
});

test('same-day opposite movements, actual zero, potential and planned amounts stay distinct', () => {
  const data = projection([[80], [80]]);
  const moves = [
    move(1, leg('A', -20, false)), move(1, leg('A', 20)),
    move(0, { ...leg('A', 0), planned_bbl: -100 }),
    { ...move(1, leg('A', -10, false)), is_potential: true },
  ];
  const gauges = [gauge('A'), gauge('B')];
  const { rows, fleet } = buildUsage(data, moves, gauges);
  const result = rolling(rows[0], 30)[1];
  assert.equal(result.incoming, 20);
  assert.equal(result.outgoing, 20);
  assert.equal(result.plannedOut, 20);
  assert.equal(result.idle, 1);
  assert.equal(result.turns, 0.25);
  assert.equal(rolling(fleet, 30)[1].outgoing, 20);
  data.include_potential = true;
  data.days[1].balances.A = 70;
  const withPotential = rolling(buildUsage(data, moves, gauges).rows[0], 30)[1];
  assert.equal(withPotential.plannedOut, 30);
  assert.equal(withPotential.turns, 30 / 75);
});

test('active fleet uses summed balances and capacity, excluding transfers within the fleet', () => {
  const data = projection([[80, 120, 600], [60, 140, 500], [60, 100, 500]]);
  const { rows, fleet, activeCount } = buildUsage(data, [
    move(1, leg('A', -20), leg('B', 20)), move(1, leg('C', -100)), move(2, leg('B', -40)),
  ], [gauge('A'), gauge('B'), gauge('C')]);
  assert.equal(activeCount, 2);
  assert.equal(rolling(rows[0], 7)[2].outgoing, 20);
  assert.equal(rolling(rows[1], 7)[2].incoming, 20);
  assert.equal(rolling(rows[2], 7)[2].outgoing, 100);
  const summary = rolling(fleet, 7)[2];
  assert.equal(summary.idle, 2);
  assert.equal(summary.outgoing, 40);
  assert.equal(summary.incoming, 0);
  assert.equal(summary.fill, (560 / 3) / 400);
  assert.equal(summary.turns, 40 / (560 / 3));
});

test('first shared day governs coverage; missing, negative or zero stock cannot imply turnover', () => {
  const data = projection([[0], [0], [0, 30], [-10, 30], [20, 30]]);
  const { rows, fleet } = buildUsage(data, [move(3, leg('A', -10))], [gauge('A', 1), gauge('B', 2)]);
  assert.equal(rolling(rows[0], 90)[0], null);
  assert.equal(rolling(rows[0], 90)[1].turns, null);
  assert.equal(rolling(rows[0], 90)[4].days, 4);
  assert.equal(rolling(rows[0], 90)[4].turns, null);
  assert.equal(rolling(rows[2], 90)[4], null);
  assert.equal(rolling(fleet, 90)[4].days, 3);
  assert.equal(rolling(fleet, 90)[4].turns, null);
});

test('the first displayed day has full 7, 30 and 90-day lookbacks with sufficient history', () => {
  const data = projection(Array.from({ length: 91 }, (_, i) => [i + 1]));
  const { rows } = buildUsage(data, [], [gauge('A')]);
  for (const window of [7, 30, 90]) {
    const result = rolling(rows[0], window)[89];
    assert.equal(result.days, window);
    assert.equal(result.average, 90 - (window - 1) / 2);
    assert.equal(result.turns, 0);
  }
});
