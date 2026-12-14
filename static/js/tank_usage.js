// Projection owns the daily closes (including gauge resets); only movement legs
// contribute to throughput. Keep the two series independent even on gauge days.
export const WINDOWS = [7, 30, 90];

function series(tank) {
  return { tank, first: null, flows: new Map(), points: [] };
}

function track(row, date) {
  if (!row.first || date < row.first) row.first = date;
}

function record(row, date, volume, planned) {
  if (!volume) return;
  track(row, date);
  const flow = row.flows.get(date) || { incoming: 0, outgoing: 0, plannedIn: 0, plannedOut: 0 };
  if (volume > 0) {
    flow.incoming += volume;
    if (planned) flow.plannedIn += volume;
  } else {
    flow.outgoing -= volume;
    if (planned) flow.plannedOut -= volume;
  }
  row.flows.set(date, flow);
}

/** `projection.days` includes warm-up days before the displayed chart starts. */
export function buildUsage(projection, movements, gauges) {
  const rows = projection.tanks.map(series);
  const byId = new Map(rows.map(row => [row.tank.id, row]));
  const active = rows.filter(row => row.tank.is_active_lease !== 0 && row.tank.is_active_lease !== false);
  const fleet = series({ gross_safe_fill: active.reduce((sum, row) => sum + row.tank.gross_safe_fill, 0) });
  const activeIds = new Set(active.map(row => row.tank.id));
  for (const g of gauges) {
    const row = byId.get(g.tank_id);
    if (row) track(row, g.gauge_date);
  }
  for (const m of movements) {
    if (m.is_potential && !projection.include_potential) continue;
    let net = 0, planned = false;
    for (const leg of m.tank_legs) {
      const row = byId.get(leg.tank_id);
      if (!row || !leg.effective_bbl) continue;
      record(row, m.move_date, leg.effective_bbl, !leg.is_actual);
      if (activeIds.has(leg.tank_id)) {
        net += leg.effective_bbl;
        planned ||= !leg.is_actual;
      }
    }
    // The fleet boundary is the active tanks. Cancel transfers within a single
    // movement, never two unrelated receipts and deliveries on the same day.
    record(fleet, m.move_date, net, planned);
  }
  fleet.first = active.length && active.every(row => row.first)
    ? active.map(row => row.first).sort().at(-1) : null;
  for (const day of projection.days) {
    let balance = 0, invalid = false;
    for (const row of rows) {
      const id = row.tank.id;
      const close = day.balances[id];
      const steps = (day.moves || []).filter(m => Number.isFinite(m.after_bbl?.[id]))
        .map(m => ({ id: m.id, level: m.after_bbl[id] }));
      const breach = steps.find(s => s.level > row.tank.gross_safe_fill + 1e-6 || s.level < row.tank.min_circ - 1e-6);
      row.points.push({
        date: day.date, close, state: day.states[id], gauge: !!day.gauges?.[id],
        invalid: close < 0, flow: row.flows.get(day.date), steps, breach,
      });
      if (activeIds.has(id)) {
        balance += close;
        invalid ||= close < 0;
      }
    }
    fleet.points.push({ date: day.date, close: balance, invalid, flow: fleet.flows.get(day.date) });
  }
  return { rows, fleet, activeCount: active.length };
}

/** Sliding calendar windows including quiet days. Never turn missing history
 * into empty inventory or extrapolate a short period into a full one. */
export function rolling(row, window) {
  let sum = 0, days = 0, idle = 0, negatives = 0;
  const volume = { incoming: 0, outgoing: 0, plannedIn: 0, plannedOut: 0 };
  function change(point, sign) {
    if (!point || !row.first || point.date < row.first) return;
    sum += sign * point.close;
    days += sign;
    if (point.invalid) negatives += sign;
    if (!point.flow) idle += sign;
    else for (const key of Object.keys(volume)) volume[key] += sign * point.flow[key];
  }
  return row.points.map((point, i) => {
    change(row.points[i - window], -1);
    change(point, 1);
    if (!days) return null;
    const average = sum / days;
    return {
      ...volume, days, idle, average,
      fill: row.tank.gross_safe_fill > 0 ? average / row.tank.gross_safe_fill : null,
      turns: !negatives && average > 0 ? volume.outgoing / average : null,
    };
  });
}
