import test from 'node:test';
import assert from 'node:assert/strict';
import { checkParcel, splitOptions } from '../static/js/tank_capacity.js';
import { coverage, currentCoverage, sideSummary } from '../static/js/term_coverage.js';

const date = i => `2026-11-${10 + i}`;
const row = (...closes) => ({
  first: date(0), tank: { min_circ: 20, gross_safe_fill: 100 },
  points: closes.map((close, i) => ({ date: date(i), close })),
});
test('parcel fits today but blocks a later receipt; first fit must survive all later dates', () => {
  const r = row(50, 85, 35, 95, 65, 70);
  const check = checkParcel(r, date(0), 30, true);
  assert.equal(check.startRoom, 50);
  assert.equal(check.upper, 5);
  assert.equal(check.firstIssue.date, date(1));
  assert.equal(check.worst, 25);
  assert.equal(check.earliest, date(4));
  assert.equal(checkParcel(r, date(4), 30, true).firstIssue, null);
  assert.equal(checkParcel(r, date(4), 31, true).earliest, null);
  assert.equal(r.points[1].close, 85);
});
test('later intraday peak blocks an earlier start even when the closing balance is safe', () => {
  const r = row(50, 45, 50);
  r.points[1].steps = [{ id: 5, level: 90 }, { id: 6, level: 45 }];
  const check = checkParcel(r, date(0), 20, true);
  assert.equal(check.firstIssue.moveId, 5);
  assert.equal(check.upper, 10);
  assert.equal(check.earliest, date(1));
  assert.equal(checkParcel(r, date(1), 20, true).firstIssue, null);
});

test('withdrawals respect both safe fill and minimum, round inward, and never invent history', () => {
  const r = row(111.1, 34.9, 65);
  const c = checkParcel(r, date(0), 12, false);
  assert.deepEqual([c.lower, c.upper, c.firstIssue], [12, 14, null]);
  assert.equal(checkParcel(r, date(0), 15, false).firstIssue.breach, 'under');
  assert.equal(checkParcel(r, date(0), 11, false).firstIssue.breach, 'over');
  assert.ok(checkParcel({ ...r, first: null }, date(0), 12, false).unavailable);
  r.points[1].gauge = true;
  assert.ok(checkParcel(r, date(1), 12, false).unavailable);
  assert.equal(checkParcel(r, date(2), 12, false).upper, 45);
});

test('split proposals stay within both ranges and exclude other grades, unknown history and inactive leases', () => {
  const checks = [row(75, 55), row(60, 62), row(66), row(55)].map((r, i) => ({
    t: { id: i, grade: i === 2 ? 'HSFO' : 'LSFO' }, ...checkParcel(r, date(0), 55.25, true), inactive: i === 3,
  }));
  checks.push({ unavailable: 'missing' });
  const options = splitOptions(checks, 55.25);
  assert.equal(options.length, 1);
  const [a, b] = options[0].draws;
  assert.ok(a.bbl <= 25 && b.bbl <= 38);
  assert.equal(a.bbl + b.bbl, 55.25);
  assert.equal(splitOptions(checks, 63.01).length, 0);
});

const term = (scheduled, target = 100, within = false) => ({
  side: 'BUY', period_status: 'active', liftings: [],
  month: { month: '2026-11', monthly_bbl: target, lifted_bbl: 0, scheduled_bbl: scheduled },
  month_detail: { in_period: true, within_tolerance: within, actual_bbl: 999 },
});
test('portfolio does not net opposite gaps or use shore actuals, archived deals or unrelated sides', () => {
  const terms = [term(70), term(130), term(97, 100, true), term(20, null),
    { ...term(90), period_status: 'archived' }, { ...term(75), side: 'SELL' }];
  assert.deepEqual(sideSummary(terms, 'BUY'),
    { count: 4, lifted: 0, scheduled: 317, target: 300, short: 30, over: 30, review: 1 });
  assert.equal(currentCoverage(term(15, 0)).state, 'over');
  assert.equal(currentCoverage(term(0, 0)).state, 'skip');
});
test('quota month determines missing nominations; adding a parcel recomputes tolerance', () => {
  const t = term(97, 100, true);
  t.liftings.push({ effective_month: '2026-12', bbl_equiv: null });
  assert.equal(currentCoverage(t).state, 'covered');
  t.liftings.push({ effective_month: '2026-11', bbl_equiv: null });
  assert.equal(currentCoverage(t).state, 'missing');
  assert.equal(sideSummary([t], 'BUY').review, 1);
  const m = { ...t.month, ...t.month_detail };
  assert.equal(coverage(m, 8, 5).state, 'covered');
  assert.equal(coverage(m, 9, 5).state, 'over');
});
