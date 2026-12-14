// A schedule counts against quota at nominated barrels, never shore actuals.
// Don't declare coverage when one of the nominated quantities is still blank.
export function coverage(month, extra = 0, tolerancePct = 0) {
  if (!month || (!month.in_period && !month.is_override && !month.liftings && month.monthly_bbl == null))
    return { state: 'outside' };
  const target = month.monthly_bbl;
  const lifted = month.lifted_bbl;
  const scheduled = month.scheduled_bbl + extra;
  const nominated = lifted + scheduled;
  const remaining = target == null ? null : target - nominated;
  const result = { target, lifted, scheduled, nominated, remaining, missing: month.missing_qty || 0 };
  if (result.missing) return { ...result, state: 'missing' };
  if (target == null) return { ...result, state: 'unset' };
  if (!target && !nominated) return { ...result, state: 'skip' };
  const within = extra ? nominated > 0 && Math.abs(remaining) <= target * tolerancePct / 100 + 1e-6
    : month.within_tolerance;
  const covered = Math.abs(remaining) <= 0.5 || within;
  return { ...result, state: covered ? 'covered' : remaining > 0 ? 'short' : 'over' };
}

export function currentCoverage(term) {
  const { month, month_detail: detail } = term;
  const missing_qty = term.liftings.filter(l => l.effective_month === month.month && l.bbl_equiv == null).length;
  return coverage({ ...month, ...detail, missing_qty });
}

export function sideSummary(terms, side) {
  const totals = { count: 0, lifted: 0, scheduled: 0, target: 0, short: 0, over: 0, review: 0 };
  for (const term of terms) {
    if (term.side !== side || term.period_status !== 'active') continue;
    const c = currentCoverage(term);
    totals.count++;
    totals.lifted += c.lifted;
    totals.scheduled += c.scheduled;
    totals.target += c.target || 0;
    // Opposite gaps across contracts cannot settle one another.
    if (c.state === 'short') totals.short += c.remaining;
    if (c.state === 'over') totals.over -= c.remaining;
    if (c.state === 'missing' || c.state === 'unset') totals.review++;
  }
  return totals;
}
