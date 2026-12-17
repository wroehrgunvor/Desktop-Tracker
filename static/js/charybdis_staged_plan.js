// Staged drafts are local what-ifs. Only the save action creates library records.
import { fmtNum, parseNumber } from './util.js';

export const grades = {
  USGC_MF_05: ['0.5% VLSFO', 'VLSFO'],
  USGC_NO6_10: ['1.0% No. 6', 'LSFO'],
  USGC_HSFO: ['3.5% HSFO', 'HSFO'],
  CUSTOM: ['Custom', null],
};

export const sum = values => values.reduce((a, b) => a + b, 0);
export const column = (matrix, j) => sum(matrix.map(row => row[j]));
export const assay = (specs, key) => specs?.find(s => s.key === key && s.value !== '')?.value;
export const cap = (p, result) => Math.min(p.max_draw_bbl ?? Infinity, result.drawable_bbl);
export const cash = (v, dp = 0) => v == null ? '—' : `${v < 0 ? '−' : ''}$${fmtNum(Math.abs(v), dp)}`;
export const pct = v => v == null ? '—' : `${Number(v).toFixed(3)}%`;
export const quantity = n => n == null ? '—' : fmtNum(n, 3);
let nextId = 0;
export const localId = () => `study-${Date.now()}-${++nextId}`;

export function barrels(text) {
  if (!text.trim()) return 0;
  if (!/^(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?k?$/i.test(text.trim())) return null;
  const value = parseNumber(text);
  return Number.isFinite(value) ? value : null;
}

export function resizeFlows(plan) {
  const { feeds, pools, parcels, flows } = plan;
  for (const [key, from, to] of [
    ['receipts', feeds, pools], ['draws', pools, parcels], ['bypass', feeds, parcels],
  ]) {
    const old = flows[key];
    flows[key] = from.map((_, i) => to.map((_, j) => old?.[i]?.[j] ?? 0));
  }
  return plan;
}

export function removeRow(plan, kind, i) {
  plan[kind].splice(i, 1);
  const { receipts, draws, bypass } = plan.flows;
  if (kind === 'feeds') {
    receipts.splice(i, 1);
    bypass.splice(i, 1);
  } else if (kind === 'pools') {
    receipts.forEach(row => row.splice(i, 1));
    draws.splice(i, 1);
  } else {
    [...draws, ...bypass].forEach(row => row.splice(i, 1));
  }
}

export function parcel(code, n, volume = null, price = null) {
  const [label, grade] = grades[code];
  return {
    id: localId(), name: `${label} · ${n}`, target_grade: grade, spec_profile: code,
    volume_mode: 'exact', target_total_bbl: volume, sell_price_per_bbl: price,
    custom_limits: code === 'CUSTOM' ? { sulfur: { max: 1 }, visc50: { max: 380 } } : {},
    delivery_temp_f: grade === 'HSFO' ? 130 : 125,
  };
}

export function tank(t) {
  return {
    id: t.id, tank_id: t.id, label: `Tank ${t.id}`, grade: t.grade, coa_id: t.coa?.id,
    opening_bbl: Math.max(0, Number(t.projected_bbl ?? 0)),
    opening_specs: structuredClone(t.coa?.specs || []), gross_safe_fill: t.gross_safe_fill,
    critical_heel: t.critical_heel ?? 0, min_circ: t.min_circ, transfer_cost_per_bbl: 0,
    live: true,
  };
}

export function supply(comp) {
  return {
    ...structuredClone(comp), id: localId(), label: comp.label || 'Supply',
    avail_bbl: Math.max(0, Number(comp.volume_bbl ?? 0)), min_use_bbl: 0, allow_bypass: comp.allow_bypass ?? true,
  };
}

export function blankPlan(date, tanks = []) {
  return resizeFlows({
    name: 'Loadout plan', target_date: date, location: 'BOSTCO', headroom_pct: 0,
    model_config: { drain_floor_mode: 'critical_heel', visc_basis: 'vol' },
    pools: tanks.map(tank), feeds: [], parcels: [], flows: {},
  });
}

export function example(date, small = false) {
  const plan = blankPlan(date);
  plan.example = true;
  plan.name = small ? 'Two-tank loadout' : 'Multi-grade loadout';
  plan.headroom_pct = small ? 0 : 1;
  const specs = values => ['api', 'visc50', 'sulfur', 'flash', 'pour', 'alsi'].slice(0, values.length)
    .map((key, i) => ({ key, value: String(values[i]), unit: ['°API', 'cSt', 'wt%', '°F', '°F', 'mg/kg'][i] }));
  const feed = (label, volume_bbl, cost_per_bbl, values, role = 'neutral') => supply({
    label, volume_bbl, cost_per_bbl, specs: specs(values), solvency_role: role,
    source_kind: role === 'asphaltenic' ? 'VESSEL' : 'BARGE',
  });
  const pool = (label, opening_bbl, opening_cost_per_bbl, values, gross_safe_fill, critical_heel, max_draw_bbl) => {
    const id = `EX-${label.replaceAll(' ', '-')}`;
    return {
      label, id, tank_id: id, opening_bbl, opening_cost_per_bbl, opening_specs: specs(values),
      gross_safe_fill, critical_heel, min_circ: 2 * critical_heel, max_draw_bbl,
      transfer_cost_per_bbl: small ? 0.25 : 0.2,
    };
  };
  if (small) {
    const base = [12.5, 360, 0.60, 195];
    plan.feeds = [feed('Low-S cutter', 4000, 78, [20, 18, 0.10, 175], 'stabilizer'),
      feed('Base cargo', 30000, 58, base, 'asphaltenic')];
    plan.pools = [pool('Tank A', 5000, 58, base, 20000, 2000, 5000),
      pool('Tank B', 5000, 58, base, 20000, 2000, 15000)];
    plan.parcels = [parcel('CUSTOM', 1, 20000, 68)];
    plan.parcels[0].name = 'Cutter study';
    plan.parcels[0].custom_limits.sulfur.max = 0.55;
    plan.flows = { receipts: [[2000, 2000], [13000, 13000]], draws: [[5000], [15000]] };
  } else {
    plan.feeds = [
      feed('Sweet cutter', 22000, 77.5, [21.5, 22, 0.12, 172, 25, 12], 'stabilizer'),
      feed('Sweet resid', 28000, 64, [16, 145, 0.85, 185, 40, 25]),
      feed('Cracked resid', 38000, 51, [11.6, 370, 3.25, 198, 35, 38], 'asphaltenic'),
    ];
    plan.pools = [
      pool('Low S', 12000, 72, [18.5, 75, 0.35, 178, 35, 18], 50000, 2500),
      pool('Mid S', 14000, 63, [15.2, 195, 1.15, 186, 42, 28], 55000, 2500),
      pool('High S', 16000, 52.5, [12, 350, 2.9, 194, 38, 35], 65000, 3000),
    ];
    plan.pools[2].opening_solvency_role = 'asphaltenic';
    plan.parcels = [parcel('USGC_MF_05', 1, 30000, 76), parcel('USGC_NO6_10', 2, 25000, 68.5),
      parcel('USGC_HSFO', 3, 35000, 57.5)];
    plan.parcels.forEach(p => { p.name = grades[p.spec_profile][0]; });
    plan.flows = {
      receipts: [[16000, 6000, 0], [6000, 16000, 6000], [0, 6000, 28000]],
      draws: [[26000, 4000, 0], [4000, 19000, 5000], [0, 2000, 30000]],
    };
  }
  return resizeFlows(plan);
}

export function missingInputs(plan, forOptimization = true) {
  const problems = [];
  if (!plan.parcels.length) problems.push('Add an outgoing parcel.');
  if (forOptimization && !plan.feeds.some(f => f.avail_bbl > 0) && !plan.pools.some(p => p.opening_bbl > 0)) {
    problems.push('Select incoming parcels or tanks with opening stock.');
  } else if (!plan.pools.length && !plan.feeds.some(f => f.allow_bypass && f.avail_bbl > 0)) {
    problems.push('Select a tank or enable a shore loop on an incoming parcel.');
  }
  for (const p of plan.parcels) {
    if (p.volume_mode === 'exact' && !p.target_total_bbl) problems.push(`${p.name}: enter a target volume.`);
    if (p.spec_profile === 'CUSTOM' && !Object.keys(p.custom_limits || {}).length) problems.push(`${p.name}: set contract limits.`);
  }
  return problems;
}

// Replace one cell, reserving everything already assigned to the other routes.
export function fillVolume(plan, ev, key, i, j) {
  const { receipts, draws, bypass } = plan.flows;
  const old = plan.flows[key][i][j];
  const supplyLeft = () => plan.feeds[i].avail_bbl - sum(receipts[i]) - sum(bypass[i]) + old;
  let value;
  if (key === 'receipts') {
    const p = plan.pools[j];
    const room = (p.gross_safe_fill ?? Infinity) - p.opening_bbl - column(receipts, j) + old;
    value = Math.min(room, supplyLeft());
  } else {
    const p = plan.parcels[j];
    const target = p.volume_mode === 'exact' ? p.target_total_bbl : p.volume_mode === 'range' ? p.max_total_bbl : null;
    const needed = (target ?? Infinity) - column(draws, j) - column(bypass, j) + old;
    const available = key === 'draws' ? cap(plan.pools[i], ev.pools[i]) - sum(draws[i]) + old : supplyLeft();
    value = Math.min(needed, available);
  }
  return Math.max(0, Math.floor(value * 100 + 1e-6) / 100);
}

export function pricing(plan) {
  const costs = !plan.feeds.some(f => f.avail_bbl && f.cost_per_bbl == null)
    && !plan.pools.some(t => t.opening_bbl && t.opening_cost_per_bbl == null);
  return { costs, margin: costs && plan.parcels.every(p => p.sell_price_per_bbl != null) };
}

export function transfers(plan, flows) {
  const rows = [];
  for (const [key, from, to] of [
    ['receipts', plan.feeds, plan.pools], ['draws', plan.pools, plan.parcels], ['bypass', plan.feeds, plan.parcels],
  ]) {
    flows[key].forEach((row, i) => row.forEach((value, j) => {
      const before = plan.flows[key][i][j];
      if (value || before) rows.push({
        key, from: from[i].label, to: to[j].name || to[j].label, before, value,
      });
    }));
  }
  return rows;
}

// One set of values for clipboard and workbook. Never export an unrelated Studio draft.
export function handoff(plan, ev, preview = false) {
  const prices = pricing(plan);
  const title = [plan.example ? 'EXAMPLE' : plan.location, plan.name, plan.target_date,
    preview ? 'Proposal · not applied' : 'Current study', ev.feasible ? 'Model feasible' : 'Review required'];
  const routes = transfers(plan, preview ? ev.flows : plan.flows);
  return {
    title,
    tabs: [
      ['Parcels', ['Parcel', 'Profile', 'Mode', 'Target bbl', 'Min bbl', 'Max bbl', 'Allocated bbl', 'S wt%', 'V50 cSt',
        'Sell $/bbl', 'Cost $/bbl', 'Margin $', 'Feasible', 'Breaches', 'Unverified', 'Compatibility'],
      ev.parcels.map((p, i) => {
        const pr = plan.parcels[i];
        const range = pr.volume_mode === 'range';
        return [p.name, p.spec_profile, pr.volume_mode, pr.volume_mode === 'exact' ? pr.target_total_bbl : null,
          range ? pr.min_total_bbl : null, range ? pr.max_total_bbl : null, p.gross_bbl, p.headline.sulfur, p.headline.visc50,
          pr.sell_price_per_bbl, prices.costs ? p.avg_cost_per_bbl : null, prices.costs ? p.total_margin : null,
          p.feasible ? 'Yes' : 'No', p.off_spec_count, p.unverified_count, p.compatibility_risk];
      })],
      ['Transfers', ['Stage', 'From', 'To', preview ? 'Proposed bbl' : 'bbl', ...(preview ? ['Current bbl'] : [])],
        routes.filter(r => preview || r.value > 0).map(r => [r.key === 'bypass' ? 'Shore loop' : r.key, r.from, r.to, r.value, ...(preview ? [r.before] : [])])],
      ['Tanks', ['Tank', 'Opening bbl', 'Receipts bbl', 'Safe fill', 'Drawn bbl', 'Ending bbl', 'Floor bbl', 'Mixed S wt%', 'Compatibility'],
        ev.pools.map(t => [t.label, t.opening_bbl, t.receipts_bbl, t.gross_safe_fill, t.draw_bbl, t.ending_bbl, t.drain_floor_bbl,
          t.headline.sulfur, t.compatibility_risk])],
      ['Checks', ['Parcel', 'Property', 'Prediction', 'Limit', 'Result', 'Notes'],
        [...ev.ledger_issues.map(msg => ['Inventory', '', '', '', 'Review', msg]),
          ...ev.parcels.flatMap(p => (p.prediction?.evaluation?.rows || []).map(r =>
            [p.name, r.label, r.reading, r.limit, r.status, r.note]))]],
    ],
  };
}
