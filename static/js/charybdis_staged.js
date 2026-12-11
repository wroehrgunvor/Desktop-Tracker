// Charybdis Staged Plan — Multi-Step, Multi-Parcel Pooling & Joint Optimization
// (Incoming Supplies -> Intermediate Low/Mid/High-S Tanks -> Multiple Outgoing Parcels)
import { post } from './api.js';
import { h, setChildren, fmtNum, options, toast } from './util.js';
import {
  openCarrierPickerModal,
  openSpotStreamModal,
  openEditStreamSpecsModal,
  openCustomLimitsDialog,
} from './charybdis_modals.js';
import { renderBulletGauge } from './charybdis_visuals.js';

function numOrNull(v) {
  if (v === '' || v == null) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function quickSpecText(specs = []) {
  const byKey = {};
  for (const s of specs || []) {
    if (s?.key && s.value != null && s.value !== '' && byKey[s.key] == null) byKey[s.key] = s.value;
  }
  const parts = [];
  if (byKey.api != null) parts.push(`API ${byKey.api}`);
  if (byKey.visc50 != null) parts.push(`V50 ${byKey.visc50}`);
  if (byKey.sulfur != null) parts.push(`S ${byKey.sulfur}%`);
  if (byKey.flash != null) parts.push(`Fl ${byKey.flash}°F`);
  return parts.join(' · ') || 'No specs';
}

function riskPillClass(risk) {
  if (risk === 'high') return 'chy-compat-pill chy-compat-high';
  if (risk === 'watch') return 'chy-compat-pill chy-compat-watch';
  if (risk === 'low') return 'chy-compat-pill chy-compat-low';
  return 'chy-compat-pill chy-compat-unassessed';
}

function countCustomLimits(lim) {
  if (!lim || typeof lim !== 'object') return 0;
  return Object.values(lim).filter((v) => v && (v.min != null || v.max != null)).length;
}

export function createStagedPlanController({ getCtx, getBlends, onMaterialized, onRefreshContext }) {
  let hostEl = null;
  let plan = null;
  let evalRes = null;
  let optRes = null;
  let undoFlows = null;
  let busyEval = false;
  let busyOpt = false;
  let evalTimer = null;
  let selectedParcelTab = 'all'; // 'all' | parcel.id
  let optSettings = {
    objective: 'max_margin',
    giveaway_spec: 'sulfur',
    avoid_high_compat_risk: false,
  };

  function makeTwoTankDemoPlan(todayIso) {
    const dt = todayIso || new Date().toISOString().slice(0, 10);
    return {
      name: 'Two-Tank Staged Loadout Demo',
      target_date: dt,
      location: 'BOSTCO',
      headroom_pct: 0,
      model_config: { drain_floor_mode: 'critical_heel', visc_basis: 'vol' },
      feeds: [
        {
          id: 'feed_cutter',
          label: 'Low-S Cutter Barge',
          source_kind: 'BARGE',
          avail_bbl: 4000,
          min_use_bbl: 0,
          cost_per_bbl: 78.0,
          allow_bypass: false,
          solvency_role: 'stabilizer',
          specs: [
            { key: 'api', value: '20.0', unit: '°API' },
            { key: 'visc50', value: '18', unit: 'cSt' },
            { key: 'sulfur', value: '0.10', unit: 'wt%' },
            { key: 'flash', value: '175', unit: '°F' },
          ],
        },
        {
          id: 'feed_base',
          label: 'High-S Base Cargo',
          source_kind: 'VESSEL',
          avail_bbl: 30000,
          min_use_bbl: 0,
          cost_per_bbl: 58.0,
          allow_bypass: false,
          solvency_role: 'asphaltenic',
          specs: [
            { key: 'api', value: '12.5', unit: '°API' },
            { key: 'visc50', value: '360', unit: 'cSt' },
            { key: 'sulfur', value: '0.60', unit: 'wt%' },
            { key: 'flash', value: '195', unit: '°F' },
          ],
        },
      ],
      pools: [
        {
          id: 'POOL-A',
          tank_id: 'POOL-A',
          label: 'Tank A (Light Draw)',
          opening_bbl: 5000,
          opening_cost_per_bbl: 58.0,
          opening_specs: [
            { key: 'api', value: '12.5', unit: '°API' },
            { key: 'visc50', value: '360', unit: 'cSt' },
            { key: 'sulfur', value: '0.60', unit: 'wt%' },
            { key: 'flash', value: '195', unit: '°F' },
          ],
          gross_safe_fill: 20000,
          critical_heel: 2000,
          min_circ: 4000,
          transfer_cost_per_bbl: 0.25,
          min_draw_bbl: 0,
          max_draw_bbl: 5000,
        },
        {
          id: 'POOL-B',
          tank_id: 'POOL-B',
          label: 'Tank B (Primary Draw)',
          opening_bbl: 5000,
          opening_cost_per_bbl: 58.0,
          opening_specs: [
            { key: 'api', value: '12.5', unit: '°API' },
            { key: 'visc50', value: '360', unit: 'cSt' },
            { key: 'sulfur', value: '0.60', unit: 'wt%' },
            { key: 'flash', value: '195', unit: '°F' },
          ],
          gross_safe_fill: 20000,
          critical_heel: 2000,
          min_circ: 4000,
          transfer_cost_per_bbl: 0.25,
          min_draw_bbl: 0,
          max_draw_bbl: 15000,
        },
      ],
      parcels: [
        {
          id: 'parcel_1',
          name: 'Two-Tank Staged Loadout Demo',
          target_date: dt,
          location: 'BOSTCO',
          volume_mode: 'exact',
          target_total_bbl: 20000,
          min_total_bbl: null,
          max_total_bbl: null,
          spec_profile: 'CUSTOM',
          custom_limits: { sulfur: { max: 0.55 }, visc50: { max: 380 } },
          sell_price_per_bbl: 68.0,
          sell_price_per_mt: null,
          delivery_temp_f: 125,
          headroom_pct: 0,
        },
      ],
      flows: {
        receipts: [
          [2000, 2000],
          [13000, 13000],
        ],
        bypass: [[0], [0]],
        draws: [[5000], [15000]],
      },
    };
  }

  function makeMultiParcelDemoPlan(todayIso) {
    const dt = todayIso || new Date().toISOString().slice(0, 10);
    return {
      name: 'Multi-Sulfur Terminal Campaign (0.5% / 1.0% / HSFO)',
      target_date: dt,
      location: 'BOSTCO',
      headroom_pct: 1.0,
      model_config: { drain_floor_mode: 'critical_heel', visc_basis: 'vol' },
      feeds: [
        {
          id: 'feed_vlsfo_cut',
          label: 'VLSFO / Sweet Cutter Barge (0.12% S)',
          source_kind: 'BARGE',
          avail_bbl: 22000,
          min_use_bbl: 0,
          cost_per_bbl: 77.5,
          allow_bypass: false,
          solvency_role: 'stabilizer',
          specs: [
            { key: 'api', value: '21.5', unit: '°API' },
            { key: 'visc50', value: '22', unit: 'cSt' },
            { key: 'sulfur', value: '0.12', unit: 'wt%' },
            { key: 'flash', value: '172', unit: '°F' },
            { key: 'pour', value: '25', unit: '°F' },
            { key: 'alsi', value: '12', unit: 'mg/kg' },
          ],
        },
        {
          id: 'feed_mid_s',
          label: 'Intermediate Sweet Resid (0.85% S)',
          source_kind: 'BARGE',
          avail_bbl: 28000,
          min_use_bbl: 0,
          cost_per_bbl: 64.0,
          allow_bypass: false,
          solvency_role: 'neutral',
          specs: [
            { key: 'api', value: '16.0', unit: '°API' },
            { key: 'visc50', value: '145', unit: 'cSt' },
            { key: 'sulfur', value: '0.85', unit: 'wt%' },
            { key: 'flash', value: '185', unit: '°F' },
            { key: 'pour', value: '40', unit: '°F' },
            { key: 'alsi', value: '25', unit: 'mg/kg' },
          ],
        },
        {
          id: 'feed_hsfo',
          label: 'Cracked HSFO Cargo (3.25% S)',
          source_kind: 'VESSEL',
          avail_bbl: 38000,
          min_use_bbl: 0,
          cost_per_bbl: 51.0,
          allow_bypass: false,
          solvency_role: 'asphaltenic',
          specs: [
            { key: 'api', value: '11.6', unit: '°API' },
            { key: 'visc50', value: '370', unit: 'cSt' },
            { key: 'sulfur', value: '3.25', unit: 'wt%' },
            { key: 'flash', value: '198', unit: '°F' },
            { key: 'pour', value: '35', unit: '°F' },
            { key: 'alsi', value: '38', unit: 'mg/kg' },
          ],
        },
      ],
      pools: [
        {
          id: 'TK-LOW-S',
          tank_id: 'TK-LOW-S',
          label: 'Low-S Tank (0.35% S Heel)',
          opening_bbl: 12000,
          opening_cost_per_bbl: 72.0,
          opening_solvency_role: 'neutral',
          opening_specs: [
            { key: 'api', value: '18.5', unit: '°API' },
            { key: 'visc50', value: '75', unit: 'cSt' },
            { key: 'sulfur', value: '0.35', unit: 'wt%' },
            { key: 'flash', value: '178', unit: '°F' },
            { key: 'pour', value: '35', unit: '°F' },
            { key: 'alsi', value: '18', unit: 'mg/kg' },
          ],
          gross_safe_fill: 50000,
          critical_heel: 2500,
          min_circ: 5000,
          transfer_cost_per_bbl: 0.20,
          min_draw_bbl: 0,
          max_draw_bbl: null,
        },
        {
          id: 'TK-MID-S',
          tank_id: 'TK-MID-S',
          label: 'Intermediate-S Tank (1.15% S Heel)',
          opening_bbl: 14000,
          opening_cost_per_bbl: 63.0,
          opening_solvency_role: 'neutral',
          opening_specs: [
            { key: 'api', value: '15.2', unit: '°API' },
            { key: 'visc50', value: '195', unit: 'cSt' },
            { key: 'sulfur', value: '1.15', unit: 'wt%' },
            { key: 'flash', value: '186', unit: '°F' },
            { key: 'pour', value: '42', unit: '°F' },
            { key: 'alsi', value: '28', unit: 'mg/kg' },
          ],
          gross_safe_fill: 55000,
          critical_heel: 2500,
          min_circ: 5000,
          transfer_cost_per_bbl: 0.20,
          min_draw_bbl: 0,
          max_draw_bbl: null,
        },
        {
          id: 'TK-HIGH-S',
          tank_id: 'TK-HIGH-S',
          label: 'High-S Tank (2.90% S Heel)',
          opening_bbl: 16000,
          opening_cost_per_bbl: 52.5,
          opening_solvency_role: 'asphaltenic',
          opening_specs: [
            { key: 'api', value: '12.0', unit: '°API' },
            { key: 'visc50', value: '350', unit: 'cSt' },
            { key: 'sulfur', value: '2.90', unit: 'wt%' },
            { key: 'flash', value: '194', unit: '°F' },
            { key: 'pour', value: '38', unit: '°F' },
            { key: 'alsi', value: '35', unit: 'mg/kg' },
          ],
          gross_safe_fill: 65000,
          critical_heel: 3000,
          min_circ: 6000,
          transfer_cost_per_bbl: 0.20,
          min_draw_bbl: 0,
          max_draw_bbl: null,
        },
      ],
      parcels: [
        {
          id: 'parcel_vlsfo',
          name: 'VLSFO 0.50% Cargo',
          target_date: dt,
          location: 'BOSTCO',
          target_grade: 'VLSFO',
          volume_mode: 'exact',
          target_total_bbl: 30000,
          spec_profile: 'USGC_MF_05',
          custom_limits: null,
          sell_price_per_bbl: 76.0,
          delivery_temp_f: 125,
          headroom_pct: 1.0,
        },
        {
          id: 'parcel_eca10',
          name: 'Utility / ECA 1.0% S Parcel',
          target_date: dt,
          location: 'BOSTCO',
          target_grade: 'LSFO',
          volume_mode: 'exact',
          target_total_bbl: 25000,
          spec_profile: 'USGC_NO6_10',
          custom_limits: null,
          sell_price_per_bbl: 68.5,
          delivery_temp_f: 125,
          headroom_pct: 1.0,
        },
        {
          id: 'parcel_hsfo',
          name: 'HSFO 3.50% Cargo',
          target_date: dt,
          location: 'BOSTCO',
          target_grade: 'HSFO',
          volume_mode: 'exact',
          target_total_bbl: 35000,
          spec_profile: 'USGC_HSFO',
          custom_limits: null,
          sell_price_per_bbl: 57.5,
          delivery_temp_f: 130,
          headroom_pct: 1.0,
        },
      ],
      // Intentionally unoptimized initial desk split so clicking Optimize visibly improves margin & spec compliance
      flows: {
        receipts: [
          [16000, 6000, 0],
          [6000, 16000, 6000],
          [0, 6000, 28000],
        ],
        bypass: [
          [0, 0, 0],
          [0, 0, 0],
          [0, 0, 0],
        ],
        draws: [
          [26000, 4000, 0],
          [4000, 19000, 5000],
          [0, 2000, 30000],
        ],
      },
    };
  }

  function makeLivePlanFromCtx(ctx) {
    const todayIso = ctx?.target_date || ctx?.today || new Date().toISOString().slice(0, 10);
    const tanks = (ctx?.tanks || []).filter((t) => t.coa?.specs?.length);
    if (tanks.length < 2) return makeMultiParcelDemoPlan(todayIso);

    const pickPools = tanks.slice(0, Math.min(3, tanks.length));
    const pools = pickPools.map((t) => ({
      id: t.id,
      tank_id: t.id,
      label: `Tank ${t.id} (${t.grade || 'FO'})`,
      grade: t.grade || null,
      coa_id: t.coa?.id || null,
      opening_bbl: Math.max(0, Math.round(Number(t.projected_bbl || 0))),
      opening_cost_per_bbl: null,
      opening_specs: JSON.parse(JSON.stringify(t.coa?.specs || [])),
      gross_safe_fill: t.gross_safe_fill != null ? Number(t.gross_safe_fill) : null,
      critical_heel: Number(t.critical_heel || 0),
      min_circ: t.min_circ != null ? Number(t.min_circ) : null,
      transfer_cost_per_bbl: 0,
      min_draw_bbl: 0,
      max_draw_bbl: null,
    }));

    const usedIds = new Set(pools.map((p) => p.tank_id));
    const feeds = [];
    for (const u of (ctx?.delivery_units || []).slice(0, 3)) {
      if (!u.specs?.length) continue;
      feeds.push({
        id: `du_${u.id}`,
        label: u.name || `Parcel ${u.id}`,
        source_kind: u.unit_type || 'BARGE',
        delivery_unit_id: u.id,
        grade: u.grade || null,
        avail_bbl: Math.max(5000, Math.round(Number(u.volume_bbl || 25000))),
        min_use_bbl: 0,
        cost_per_bbl: null,
        allow_bypass: false,
        specs: JSON.parse(JSON.stringify(u.specs)),
      });
    }
    if (feeds.length < 2) {
      for (const t of tanks) {
        if (usedIds.has(t.id) || feeds.length >= 3) continue;
        const cap = Math.max(10000, Math.round(Number(t.pumpable_bbl || 25000)));
        feeds.push({
          id: `tk_${t.id}`,
          label: `Donor Tank ${t.id} (${t.grade || 'FO'})`,
          source_kind: 'TANK',
          tank_id: t.id,
          coa_id: t.coa?.id || null,
          grade: t.grade || null,
          avail_bbl: cap,
          min_use_bbl: 0,
          cost_per_bbl: null,
          allow_bypass: true,
          specs: JSON.parse(JSON.stringify(t.coa?.specs || [])),
        });
      }
    }
    if (!feeds.length) return makeMultiParcelDemoPlan(todayIso);

    const parcels = [
      {
        id: 'parcel_1',
        name: 'VLSFO 0.5% Outgoing Parcel',
        target_date: todayIso,
        location: 'BOSTCO',
        target_grade: 'VLSFO',
        volume_mode: 'exact',
        target_total_bbl: 25000,
        spec_profile: 'USGC_MF_05',
        custom_limits: null,
        sell_price_per_bbl: null,
        delivery_temp_f: 125,
        headroom_pct: 1.5,
      },
      {
        id: 'parcel_2',
        name: 'HSFO 3.5% Outgoing Parcel',
        target_date: todayIso,
        location: 'BOSTCO',
        target_grade: 'HSFO',
        volume_mode: 'exact',
        target_total_bbl: 25000,
        spec_profile: 'USGC_HSFO',
        custom_limits: null,
        sell_price_per_bbl: null,
        delivery_temp_f: 130,
        headroom_pct: 1.5,
      },
    ];

    const receipts = feeds.map((f) => pools.map((p) => {
      const room = p.gross_safe_fill != null ? Math.max(0, p.gross_safe_fill - p.opening_bbl) : f.avail_bbl;
      return Math.round(Math.min(f.avail_bbl / pools.length, room * 0.35));
    }));
    const draws = pools.map((p, l) => {
      const post = p.opening_bbl + receipts.reduce((s, r) => s + r[l], 0);
      const avail = Math.max(0, (post - p.critical_heel) * 0.5);
      return parcels.map((_, j) => (j === l % parcels.length ? Math.round(avail) : 0));
    });
    for (let j = 0; j < parcels.length; j++) {
      const sumJ = draws.reduce((s, row) => s + row[j], 0);
      if (sumJ > 0) parcels[j].target_total_bbl = sumJ;
    }

    return {
      name: `Staged Plan (${todayIso})`,
      target_date: todayIso,
      location: 'BOSTCO',
      headroom_pct: 1.5,
      model_config: { drain_floor_mode: 'critical_heel', visc_basis: 'vol' },
      feeds,
      pools,
      parcels,
      flows: {
        receipts,
        bypass: feeds.map(() => parcels.map(() => 0)),
        draws,
      },
    };
  }

  function ensurePlan() {
    if (!plan) {
      plan = makeMultiParcelDemoPlan(getCtx()?.today);
    }
    if (!Array.isArray(plan.parcels) || !plan.parcels.length) {
      plan.parcels = [plan.parcel || {
        id: 'parcel_1',
        name: plan.name || 'Parcel 1',
        volume_mode: 'exact',
        target_total_bbl: 25000,
        spec_profile: 'USGC_MF_05',
      }];
    }
    delete plan.parcel;
    syncFlowDimensions();
    if (selectedParcelTab !== 'all' && !plan.parcels.some((p) => p.id === selectedParcelTab)) {
      selectedParcelTab = 'all';
    }
  }

  function syncFlowDimensions() {
    const nf = plan.feeds.length;
    const np = plan.pools.length;
    const nj = plan.parcels.length;

    while (plan.flows.receipts.length < nf) plan.flows.receipts.push(new Array(np).fill(0));
    plan.flows.receipts.length = nf;
    for (let i = 0; i < nf; i++) {
      if (!Array.isArray(plan.flows.receipts[i])) plan.flows.receipts[i] = [];
      while (plan.flows.receipts[i].length < np) plan.flows.receipts[i].push(0);
      plan.flows.receipts[i].length = np;
    }

    while (plan.flows.bypass.length < nf) plan.flows.bypass.push(new Array(nj).fill(0));
    plan.flows.bypass.length = nf;
    for (let i = 0; i < nf; i++) {
      if (!Array.isArray(plan.flows.bypass[i])) {
        const v0 = Number(plan.flows.bypass[i]) || 0;
        plan.flows.bypass[i] = [v0, ...new Array(Math.max(0, nj - 1)).fill(0)];
      }
      while (plan.flows.bypass[i].length < nj) plan.flows.bypass[i].push(0);
      plan.flows.bypass[i].length = nj;
    }

    while (plan.flows.draws.length < np) plan.flows.draws.push(new Array(nj).fill(0));
    plan.flows.draws.length = np;
    for (let l = 0; l < np; l++) {
      if (!Array.isArray(plan.flows.draws[l])) {
        const v0 = Number(plan.flows.draws[l]) || 0;
        plan.flows.draws[l] = [v0, ...new Array(Math.max(0, nj - 1)).fill(0)];
      }
      while (plan.flows.draws[l].length < nj) plan.flows.draws[l].push(0);
      plan.flows.draws[l].length = nj;
    }
  }

  function scheduleEvaluate() {
    if (evalTimer) clearTimeout(evalTimer);
    evalTimer = setTimeout(() => { runEvaluate(); }, 180);
  }

  async function runEvaluate() {
    ensurePlan();
    busyEval = true;
    try {
      evalRes = await post('/charybdis/staged/evaluate', plan);
    } catch (err) {
      toast(err.message || 'Staged plan evaluation failed', { kind: 'error' });
    } finally {
      busyEval = false;
      render();
    }
  }

  async function runOptimize() {
    ensurePlan();
    busyOpt = true;
    render();
    try {
      optRes = await post('/charybdis/staged/optimize', {
        ...plan,
        objective: optSettings.objective,
        giveaway_spec: optSettings.giveaway_spec,
        avoid_high_compat_risk: optSettings.avoid_high_compat_risk,
      });
      if (optRes?.desk) evalRes = optRes.desk;
      toast(optRes?.certificate || 'Staged optimization complete');
    } catch (err) {
      toast(err.message || 'Staged optimization failed', { kind: 'error' });
    } finally {
      busyOpt = false;
      render();
    }
  }

  function applyOptimized() {
    if (!optRes?.optimized?.flows) return;
    undoFlows = JSON.parse(JSON.stringify(plan.flows));
    plan.flows = JSON.parse(JSON.stringify(optRes.optimized.flows));
    syncFlowDimensions();
    evalRes = optRes.optimized;
    toast('Applied optimized receipts & multi-parcel draws (Undo available)');
    render();
  }

  function undoApply() {
    if (!undoFlows) return;
    plan.flows = JSON.parse(JSON.stringify(undoFlows));
    syncFlowDimensions();
    undoFlows = null;
    toast('Restored prior staged flows');
    runEvaluate();
  }

  async function materializeLinkedBlends() {
    ensurePlan();
    try {
      const res = await post('/charybdis/staged/materialize', { ...plan, status: 'potential' });
      const iCodes = (res.intermediates || []).map((x) => x.blend_code).join(', ');
      const pCodes = (res.parcel_blends || (res.parcel_blend ? [res.parcel_blend] : [])).map((x) => x.blend_code).join(', ');
      toast(`Saved ${res.intermediates?.length || 0} pool blend(s) (${iCodes}) + ${(res.parcel_blends || []).length || 1} parcel blend(s) (${pCodes})`);
      await onMaterialized?.(res);
    } catch (err) {
      toast(err.message || 'Failed to save linked blends', { kind: 'error' });
    }
  }

  function addFeedFromStream(comp) {
    const avail = Math.max(1000, Math.round(Number(comp.volume_bbl || comp.input_qty || 25000)));
    plan.feeds.push({
      id: `feed_${Date.now()}_${Math.floor(Math.random() * 1000)}`,
      label: comp.label || 'Supply Stream',
      source_kind: comp.source_kind || 'ADHOC',
      tank_id: comp.tank_id || null,
      delivery_unit_id: comp.delivery_unit_id || null,
      coa_id: comp.coa_id || null,
      source_blend_id: comp.source_blend_id || null,
      source_forecast_id: comp.source_forecast_id || null,
      source_evidence: comp.source_evidence || null,
      grade: comp.grade || null,
      avail_bbl: avail,
      min_use_bbl: 0,
      cost_per_bbl: comp.cost_per_bbl != null ? Number(comp.cost_per_bbl) : null,
      allow_bypass: false,
      solvency_role: comp.solvency_role || null,
      specs: JSON.parse(JSON.stringify(comp.specs || [])),
    });
    syncFlowDimensions();
    optRes = null;
    runEvaluate();
  }

  function addPoolFromTank(t) {
    if (plan.pools.length >= 8) {
      toast('Up to 8 intermediate tanks supported in Staged Plan', { kind: 'error' });
      return;
    }
    plan.pools.push({
      id: t.id,
      tank_id: t.id,
      label: `Tank ${t.id} (${t.grade || 'FO'})`,
      grade: t.grade || null,
      coa_id: t.coa?.id || null,
      opening_bbl: Math.max(0, Math.round(Number(t.projected_bbl || 0))),
      opening_cost_per_bbl: null,
      opening_specs: JSON.parse(JSON.stringify(t.coa?.specs || [])),
      gross_safe_fill: t.gross_safe_fill != null ? Number(t.gross_safe_fill) : null,
      critical_heel: Number(t.critical_heel || 0),
      min_circ: t.min_circ != null ? Number(t.min_circ) : null,
      transfer_cost_per_bbl: 0,
      min_draw_bbl: 0,
      max_draw_bbl: null,
    });
    syncFlowDimensions();
    optRes = null;
    runEvaluate();
  }

  function addOutgoingParcelPreset({ name, spec_profile, target_grade = null, custom_limits = null, sell_price_per_bbl = null, target_total_bbl = 25000 }) {
    if (plan.parcels.length >= 6) {
      toast('Up to 6 simultaneous outgoing parcels supported', { kind: 'error' });
      return;
    }
    const id = `parcel_${Date.now()}_${Math.floor(Math.random() * 1000)}`;
    plan.parcels.push({
      id,
      name,
      target_date: plan.target_date,
      location: plan.location || 'BOSTCO',
      target_grade,
      volume_mode: 'exact',
      target_total_bbl,
      min_total_bbl: null,
      max_total_bbl: null,
      spec_profile,
      custom_limits,
      sell_price_per_bbl,
      sell_price_per_mt: null,
      delivery_temp_f: 125,
      headroom_pct: plan.headroom_pct ?? 1.0,
    });
    syncFlowDimensions();
    optRes = null;
    runEvaluate();
  }

  function renderSetupStrip() {
    const ctx = getCtx();
    const cfg = plan.model_config || (plan.model_config = { drain_floor_mode: 'critical_heel', visc_basis: 'vol' });

    return h('div', { class: 'panel chy-staged-setup' },
      h('div', { class: 'chy-staged-setup-head' },
        h('div', {},
          h('h3', { style: { margin: 0 } }, 'Multi-Stage, Multi-Parcel Pooling Plan (Supplies → Intermediate Tanks → Outgoing Parcels)'),
          h('div', { class: 'small muted' },
            'Jointly blend multiple incoming parcels across Low-S, Intermediate-S, and High-S shore tanks to supply multiple outgoing cargoes (0.5% VLSFO, 1.0% S, HSFO, or custom specs) on one ledger.')),
        h('div', { class: 'chy-staged-head-actions' },
          h('button', {
            type: 'button',
            class: 'btn xs',
            title: 'Load 3-tank (Low / Mid / High S) × 3-incoming × 3-outgoing campaign (0.50% VLSFO, 1.00% S FO, 3.50% HSFO)',
            onclick: () => {
              plan = makeMultiParcelDemoPlan(ctx?.today || new Date().toISOString().slice(0, 10));
              selectedParcelTab = 'all';
              optRes = null;
              undoFlows = null;
              runEvaluate();
            },
          }, 'Load Multi-Parcel Demo (0.5% / 1% / HSFO)'),
          h('button', {
            type: 'button',
            class: 'btn xs',
            title: 'Load the classic 2-tank single-parcel cutter routing study',
            onclick: () => {
              plan = makeTwoTankDemoPlan(ctx?.today || new Date().toISOString().slice(0, 10));
              selectedParcelTab = 'all';
              optRes = null;
              undoFlows = null;
              runEvaluate();
            },
          }, 'Load 2-Tank Demo'),
          h('button', {
            type: 'button',
            class: 'btn xs',
            title: 'Seed staged plan from live shore tanks and cargo COA objects on the selected date',
            onclick: () => {
              plan = makeLivePlanFromCtx(getCtx());
              selectedParcelTab = 'all';
              optRes = null;
              undoFlows = null;
              runEvaluate();
            },
          }, 'Reset from Live Tanks'))),
      h('div', { class: 'chy-staged-setup-grid' },
        h('div', { class: 'chy-f' },
          h('label', {}, 'Campaign / Plan Name'),
          h('input', {
            type: 'text',
            value: plan.name || '',
            oninput: (e) => { plan.name = e.target.value; },
          })),
        h('div', { class: 'chy-f' },
          h('label', {}, 'Target Date'),
          h('input', {
            type: 'date',
            value: plan.target_date || '',
            onchange: async (e) => {
              plan.target_date = e.target.value;
              for (const pr of plan.parcels) pr.target_date = plan.target_date;
              await onRefreshContext?.(plan.target_date);
              runEvaluate();
            },
          })),
        h('div', { class: 'chy-f' },
          h('label', {}, 'Drain Floor Mode'),
          h('select', {
            onchange: (e) => { cfg.drain_floor_mode = e.target.value; optRes = null; runEvaluate(); },
          }, options([['critical_heel', 'Critical Heel'], ['min_circ', 'Min Circulation']], cfg.drain_floor_mode || 'critical_heel'))),
        h('div', { class: 'chy-f' },
          h('label', {}, 'Viscosity Basis'),
          h('select', {
            onchange: (e) => { cfg.visc_basis = e.target.value; optRes = null; runEvaluate(); },
          }, options([['vol', 'Classic Refutas (Vol)'], ['mass', 'ASTM D7152 (Mass)'], ['linear', 'Linear Vol Avg']], cfg.visc_basis || 'vol'))),
        h('div', { class: 'chy-f' },
          h('label', {}, 'Default Headroom (%)'),
          h('input', {
            type: 'number',
            step: '0.5',
            min: '0',
            max: '15',
            value: plan.headroom_pct ?? 0,
            oninput: (e) => {
              const hv = Math.max(0, Number(e.target.value) || 0);
              plan.headroom_pct = hv;
              for (const pr of plan.parcels) pr.headroom_pct = hv;
              optRes = null;
            },
          }))));
  }

  function renderLeftColumn() {
    const ctx = getCtx();
    const tanks = ctx?.tanks || [];
    const profiles = ctx?.profiles || [];
    const poolIds = new Set(plan.pools.map((p) => p.tank_id));
    const addableTanks = tanks.filter((t) => !poolIds.has(t.id));

    // 1. Incoming Supplies
    const feedCards = plan.feeds.map((f, i) => {
      const fSum = evalRes?.feeds?.[i];
      const rem = fSum ? fSum.remaining_bbl : f.avail_bbl;
      const over = fSum && fSum.used_bbl > f.avail_bbl + 0.1;
      return h('div', { class: 'chy-staged-item' },
        h('div', { class: 'chy-staged-item-top' },
          h('span', { class: `chy-src-badge chy-src-${f.source_kind}` }, f.source_kind),
          h('input', {
            type: 'text',
            class: 'chy-stream-name',
            value: f.label,
            oninput: (e) => { f.label = e.target.value; },
          }),
          h('span', { class: `pill ${over ? 'danger' : ''}` },
            over ? `Over by ${fmtNum(fSum.used_bbl - f.avail_bbl)}` : `${fmtNum(rem)} bbl left`),
          h('button', {
            type: 'button',
            class: 'btn xs',
            onclick: () => openEditStreamSpecsModal(f, {
              ctx,
              onSpecsUpdated: () => { optRes = null; runEvaluate(); },
            }),
          }, 'Specs'),
          plan.feeds.length > 1
            ? h('button', {
                type: 'button',
                class: 'btn xs danger',
                onclick: () => {
                  plan.feeds.splice(i, 1);
                  plan.flows.receipts.splice(i, 1);
                  plan.flows.bypass.splice(i, 1);
                  optRes = null;
                  runEvaluate();
                },
              }, '×')
            : null),
        h('div', { class: 'small muted', style: { marginBottom: '6px' } }, quickSpecText(f.specs)),
        h('div', { class: 'chy-staged-mini-grid' },
          h('label', { class: 'chy-staged-mini-f' },
            h('span', {}, 'Avail (bbl)'),
            h('input', {
              type: 'number',
              step: '500',
              value: f.avail_bbl,
              oninput: (e) => { f.avail_bbl = Math.max(0, Number(e.target.value) || 0); optRes = null; scheduleEvaluate(); },
            })),
          h('label', { class: 'chy-staged-mini-f' },
            h('span', {}, 'Cost ($/bbl)'),
            h('input', {
              type: 'number',
              step: '0.25',
              placeholder: '—',
              value: f.cost_per_bbl ?? '',
              oninput: (e) => { f.cost_per_bbl = numOrNull(e.target.value); optRes = null; scheduleEvaluate(); },
            })),
          h('label', { class: 'chy-staged-check' },
            h('input', {
              type: 'checkbox',
              checked: !!f.allow_bypass,
              onchange: (e) => {
                f.allow_bypass = e.target.checked;
                if (!f.allow_bypass) plan.flows.bypass[i] = plan.parcels.map(() => 0);
                optRes = null;
                runEvaluate();
              },
            }),
            h('span', {}, 'Allow direct bypass'))));
    });

    // 2. Intermediate Tank Pools
    const poolAddSel = h('select', {
      style: { maxWidth: '175px' },
      onchange: (e) => {
        const tid = e.target.value;
        e.target.value = '';
        if (!tid) return;
        const tk = tanks.find((t) => t.id === tid);
        if (tk) addPoolFromTank(tk);
      },
    }, options(
      addableTanks.map((t) => [t.id, `Tank ${t.id} (${t.grade || 'FO'} · ${fmtNum(t.projected_bbl)} bbl)`]),
      '',
      { blank: true, blankLabel: '+ Add Live Tank…' },
    ));

    const poolSetupCards = plan.pools.map((p, l) => h('div', { class: 'chy-staged-item' },
      h('div', { class: 'chy-staged-item-top' },
        h('span', { class: 'chy-src-badge chy-src-TANK' }, 'POOL'),
        h('input', {
          type: 'text',
          class: 'chy-stream-name',
          value: p.label,
          oninput: (e) => { p.label = e.target.value; },
        }),
        h('button', {
          type: 'button',
          class: 'btn xs',
          onclick: () => {
            const proxy = {
              label: `${p.label} Opening Heel`,
              specs: p.opening_specs,
              solvency_role: p.opening_solvency_role || '',
            };
            openEditStreamSpecsModal(proxy, {
              ctx,
              onSpecsUpdated: () => {
                p.opening_specs = proxy.specs;
                p.opening_solvency_role = proxy.solvency_role;
                optRes = null;
                runEvaluate();
              },
            });
          },
        }, 'Opening Specs'),
        plan.pools.length > 1
          ? h('button', {
              type: 'button',
              class: 'btn xs danger',
              onclick: () => {
                plan.pools.splice(l, 1);
                for (const row of plan.flows.receipts) row.splice(l, 1);
                plan.flows.draws.splice(l, 1);
                optRes = null;
                runEvaluate();
              },
            }, '×')
          : null),
      h('div', { class: 'small muted', style: { marginBottom: '6px' } }, `Opening COA: ${quickSpecText(p.opening_specs)}`),
      h('div', { class: 'chy-staged-mini-grid' },
        h('label', { class: 'chy-staged-mini-f' },
          h('span', {}, 'Opening (bbl)'),
          h('input', {
            type: 'number',
            step: '500',
            value: p.opening_bbl,
            oninput: (e) => { p.opening_bbl = Math.max(0, Number(e.target.value) || 0); optRes = null; scheduleEvaluate(); },
          })),
        h('label', { class: 'chy-staged-mini-f' },
          h('span', {}, 'Safe Fill (bbl)'),
          h('input', {
            type: 'number',
            step: '1000',
            placeholder: 'no cap',
            value: p.gross_safe_fill ?? '',
            oninput: (e) => { p.gross_safe_fill = numOrNull(e.target.value); optRes = null; scheduleEvaluate(); },
          })),
        h('label', { class: 'chy-staged-mini-f' },
          h('span', {}, 'Crit Heel (bbl)'),
          h('input', {
            type: 'number',
            step: '250',
            value: p.critical_heel ?? 0,
            oninput: (e) => { p.critical_heel = Math.max(0, Number(e.target.value) || 0); optRes = null; scheduleEvaluate(); },
          })),
        h('label', { class: 'chy-staged-mini-f' },
          h('span', {}, 'Max Draw (bbl)'),
          h('input', {
            type: 'number',
            step: '500',
            placeholder: 'drawable',
            value: p.max_draw_bbl ?? '',
            oninput: (e) => { p.max_draw_bbl = numOrNull(e.target.value); optRes = null; scheduleEvaluate(); },
          })),
        h('label', { class: 'chy-staged-mini-f' },
          h('span', {}, 'Xfer ($/bbl)'),
          h('input', {
            type: 'number',
            step: '0.05',
            value: p.transfer_cost_per_bbl ?? 0,
            oninput: (e) => { p.transfer_cost_per_bbl = Math.max(0, Number(e.target.value) || 0); optRes = null; scheduleEvaluate(); },
          })),
        h('label', { class: 'chy-staged-mini-f' },
          h('span', {}, 'Open ($/bbl)'),
          h('input', {
            type: 'number',
            step: '0.25',
            placeholder: '—',
            value: p.opening_cost_per_bbl ?? '',
            oninput: (e) => { p.opening_cost_per_bbl = numOrNull(e.target.value); optRes = null; scheduleEvaluate(); },
          })))));

    // 3. Outgoing Parcels (1..6 simultaneous cargoes / barges with distinct specs)
    const profileOpts = profiles.length
      ? profiles.map((pr) => [pr.code, `${pr.short_name} (${pr.symbols})`])
      : [
          ['USGC_MF_05', 'USGC MF 0.5%S (VLSFO)'],
          ['USGC_NO6_10', 'USGC No. 6 1.0%S'],
          ['NYH_NO6_10', 'NYH No. 6 1.0%S'],
          ['LATAM_FO_16', 'LatAm FO 1.6%S'],
          ['USGC_HSFO', 'USGC HSFO 3.5%S'],
          ['CUSTOM', 'Custom Contract Specs'],
        ];

    const parcelSetupCards = plan.parcels.map((pr, j) => {
      const pe = evalRes?.parcels?.[j];
      const customCnt = countCustomLimits(pr.custom_limits);
      const sCapOverride = pr.custom_limits?.sulfur?.max ?? '';
      return h('div', { class: 'chy-staged-item chy-staged-parcel-item' },
        h('div', { class: 'chy-staged-item-top' },
          h('span', { class: 'chy-src-badge chy-src-BLEND' }, `OUT ${j + 1}`),
          h('input', {
            type: 'text',
            class: 'chy-stream-name',
            value: pr.name || '',
            oninput: (e) => { pr.name = e.target.value; },
          }),
          pe
            ? h('span', { class: `pill ${pe.feasible ? 'ok' : 'danger'}` },
                pe.feasible ? `OK · S ${pe.headline?.sulfur != null ? `${Number(pe.headline.sulfur).toFixed(2)}%` : '—'}` : 'Off-Spec / Vol')
            : null,
          h('button', {
            type: 'button',
            class: 'btn xs',
            title: 'Configure custom contract limits or override individual parameters for this outgoing parcel',
            onclick: () => openCustomLimitsDialog({
              ctx,
              draft: pr,
              onLimitsUpdated: () => { optRes = null; runEvaluate(); },
            }),
          }, customCnt ? `Limits (${customCnt})` : 'Limits…'),
          plan.parcels.length > 1
            ? h('button', {
                type: 'button',
                class: 'btn xs danger',
                onclick: () => {
                  const removedId = pr.id;
                  plan.parcels.splice(j, 1);
                  for (const row of plan.flows.draws) row.splice(j, 1);
                  for (const row of plan.flows.bypass) row.splice(j, 1);
                  if (selectedParcelTab === removedId) selectedParcelTab = 'all';
                  optRes = null;
                  runEvaluate();
                },
              }, '×')
            : null),
        h('div', { class: 'chy-staged-mini-grid' },
          h('label', { class: 'chy-staged-mini-f', style: { flex: '1.6 1 155px' } },
            h('span', {}, 'Spec Profile'),
            h('select', {
              onchange: (e) => {
                pr.spec_profile = e.target.value;
                if (pr.spec_profile !== 'CUSTOM' && !customCnt) pr.custom_limits = null;
                optRes = null;
                runEvaluate();
              },
            }, options(profileOpts, pr.spec_profile))),
          h('label', { class: 'chy-staged-mini-f', title: 'Optional sulfur cap override (wt%), e.g. 1.00, 0.80, 1.50' },
            h('span', {}, 'Max S% Override'),
            h('input', {
              type: 'number',
              step: '0.05',
              placeholder: 'profile',
              value: sCapOverride,
              oninput: (e) => {
                const v = numOrNull(e.target.value);
                if (v == null) {
                  if (pr.custom_limits?.sulfur) {
                    delete pr.custom_limits.sulfur.max;
                    if (!Object.keys(pr.custom_limits.sulfur).length) delete pr.custom_limits.sulfur;
                    if (!Object.keys(pr.custom_limits).length) pr.custom_limits = null;
                  }
                } else {
                  pr.custom_limits = pr.custom_limits || {};
                  pr.custom_limits.sulfur = { ...(pr.custom_limits.sulfur || {}), max: v };
                }
                optRes = null;
                scheduleEvaluate();
              },
            })),
          h('label', { class: 'chy-staged-mini-f' },
            h('span', {}, 'Volume Mode'),
            h('select', {
              onchange: (e) => { pr.volume_mode = e.target.value; optRes = null; render(); runEvaluate(); },
            }, options([['exact', 'Exact'], ['range', 'Range'], ['free', 'Free']], pr.volume_mode))),
          pr.volume_mode === 'exact'
            ? h('label', { class: 'chy-staged-mini-f' },
                h('span', {}, 'Target (bbl)'),
                h('input', {
                  type: 'number',
                  step: '1000',
                  value: pr.target_total_bbl ?? '',
                  oninput: (e) => { pr.target_total_bbl = numOrNull(e.target.value); optRes = null; scheduleEvaluate(); },
                }))
            : pr.volume_mode === 'range'
              ? h('label', { class: 'chy-staged-mini-f', style: { flex: '1.4 1 130px' } },
                  h('span', {}, 'Min / Max (bbl)'),
                  h('div', { style: { display: 'flex', gap: '4px' } },
                    h('input', {
                      type: 'number',
                      placeholder: 'Min',
                      value: pr.min_total_bbl ?? '',
                      oninput: (e) => { pr.min_total_bbl = numOrNull(e.target.value); optRes = null; scheduleEvaluate(); },
                    }),
                    h('input', {
                      type: 'number',
                      placeholder: 'Max',
                      value: pr.max_total_bbl ?? '',
                      oninput: (e) => { pr.max_total_bbl = numOrNull(e.target.value); optRes = null; scheduleEvaluate(); },
                    })))
              : null,
          h('label', { class: 'chy-staged-mini-f' },
            h('span', {}, 'Sell ($/bbl)'),
            h('input', {
              type: 'number',
              step: '0.25',
              placeholder: 'optional',
              value: pr.sell_price_per_bbl ?? '',
              oninput: (e) => { pr.sell_price_per_bbl = numOrNull(e.target.value); optRes = null; scheduleEvaluate(); },
            }))));
    });

    // 4A. Stage 1 Receipts Matrix (`Supplies -> Intermediate Tank Pools`)
    const recHead = h('tr', {},
      h('th', {}, 'Stage 1: Supply → Tank'),
      ...plan.pools.map((p) => h('th', { style: { textAlign: 'right' } }, `→ ${p.label}`)),
      h('th', { style: { textAlign: 'right' } }, 'Used / Avail'));

    const recRows = plan.feeds.map((f, i) => {
      const recSum = plan.flows.receipts[i].reduce((s, v) => s + Number(v || 0), 0);
      const bypSum = plan.flows.bypass[i].reduce((s, v) => s + Number(v || 0), 0);
      const used = recSum + bypSum;
      const over = used > f.avail_bbl + 0.1;
      return h('tr', {},
        h('td', {}, h('b', {}, f.label)),
        ...plan.pools.map((_, l) => h('td', { style: { textAlign: 'right' } },
          h('input', {
            type: 'number',
            class: 'chy-staged-cell-inp',
            step: '500',
            min: '0',
            value: Math.round(plan.flows.receipts[i][l] || 0),
            oninput: (e) => {
              plan.flows.receipts[i][l] = Math.max(0, Number(e.target.value) || 0);
              optRes = null;
              scheduleEvaluate();
            },
          }))),
        h('td', { style: { textAlign: 'right', color: over ? 'var(--red)' : undefined } },
          `${fmtNum(used)} / ${fmtNum(f.avail_bbl)}`));
    });

    // 4B. Stage 2 Draws & Bypass Matrix (`Mixed Pools & Bypass -> Outgoing Parcels`)
    const drawHead = h('tr', {},
      h('th', {}, 'Stage 2: Pool / Bypass → Parcel'),
      ...plan.parcels.map((pr, j) => h('th', { style: { textAlign: 'right' } }, `→ ${pr.name || `Parcel ${j + 1}`}`)),
      h('th', { style: { textAlign: 'right' } }, 'Drawn / Max'));

    const poolDrawRows = plan.pools.map((p, l) => {
      const prPool = evalRes?.pools?.[l];
      const maxDrawable = prPool ? prPool.drawable_bbl : Math.max(0, p.opening_bbl - (p.critical_heel || 0));
      const effCap = p.max_draw_bbl != null ? Math.min(maxDrawable, p.max_draw_bbl) : maxDrawable;
      const totDrawn = plan.flows.draws[l].reduce((s, v) => s + Number(v || 0), 0);
      const over = totDrawn > effCap + 0.5;
      return h('tr', {},
        h('td', {}, h('b', {}, p.label)),
        ...plan.parcels.map((_, j) => h('td', { style: { textAlign: 'right' } },
          h('input', {
            type: 'number',
            class: 'chy-staged-cell-inp',
            step: '500',
            min: '0',
            value: Math.round(plan.flows.draws[l][j] || 0),
            oninput: (e) => {
              plan.flows.draws[l][j] = Math.max(0, Number(e.target.value) || 0);
              optRes = null;
              scheduleEvaluate();
            },
          }))),
        h('td', { style: { textAlign: 'right', color: over ? 'var(--red)' : undefined } },
          `${fmtNum(totDrawn)} / ${fmtNum(effCap)}`));
    });

    const bypassFeedRows = plan.feeds.map((f, i) => {
      if (!f.allow_bypass) return null;
      const recSum = plan.flows.receipts[i].reduce((s, v) => s + Number(v || 0), 0);
      const remAvail = Math.max(0, f.avail_bbl - recSum);
      const bypTot = plan.flows.bypass[i].reduce((s, v) => s + Number(v || 0), 0);
      const over = bypTot > remAvail + 0.5;
      return h('tr', {},
        h('td', {}, h('span', { class: 'small muted' }, 'Bypass: '), h('b', {}, f.label)),
        ...plan.parcels.map((_, j) => h('td', { style: { textAlign: 'right' } },
          h('input', {
            type: 'number',
            class: 'chy-staged-cell-inp',
            step: '500',
            min: '0',
            value: Math.round(plan.flows.bypass[i][j] || 0),
            oninput: (e) => {
              plan.flows.bypass[i][j] = Math.max(0, Number(e.target.value) || 0);
              optRes = null;
              scheduleEvaluate();
            },
          }))),
        h('td', { style: { textAlign: 'right', color: over ? 'var(--red)' : undefined } },
          `${fmtNum(bypTot)} / ${fmtNum(remAvail)}`));
    }).filter(Boolean);

    const parcelTotalsRow = h('tr', { class: 'chy-staged-draw-row' },
      h('td', {}, h('b', {}, 'Delivered Parcel Gross (bbl)')),
      ...plan.parcels.map((pr, j) => {
        const totJ = plan.pools.reduce((s, _, l) => s + Number(plan.flows.draws[l][j] || 0), 0)
          + plan.feeds.reduce((s, _, i) => s + Number(plan.flows.bypass[i][j] || 0), 0);
        const tgt = pr.volume_mode === 'exact' ? pr.target_total_bbl : null;
        const mismatch = tgt != null && Math.abs(totJ - tgt) > 1;
        return h('td', { style: { textAlign: 'right', color: mismatch ? 'var(--red)' : undefined } },
          h('b', {}, fmtNum(totJ)),
          tgt != null ? h('div', { class: 'small muted' }, `tgt ${fmtNum(tgt)}`) : null);
      }),
      h('td', { style: { textAlign: 'right' } },
        h('b', {}, `${fmtNum(evalRes?.summary?.parcel_gross_bbl || 0)} bbl`)));

    return h('div', { class: 'chy-col' },
      h('div', { class: 'panel' },
        h('div', { class: 'panel-head' },
          h('h3', {}, `1. Incoming Supplies (${plan.feeds.length})`),
          h('div', { style: { display: 'flex', gap: '6px', flexWrap: 'wrap' } },
            h('button', {
              type: 'button',
              class: 'btn xs',
              onclick: () => openCarrierPickerModal({
                ctx,
                blends: getBlends(),
                initialTab: 'units',
                onAddStream: (comp) => addFeedFromStream(comp),
              }),
            }, '+ Cargo / Blend…'),
            h('button', {
              type: 'button',
              class: 'btn xs',
              onclick: () => openSpotStreamModal({
                onAddStream: (comp) => addFeedFromStream(comp),
              }),
            }, '+ Spot Supply…'))),
        h('div', { class: 'chy-staged-list' }, feedCards)),

      h('div', { class: 'panel' },
        h('div', { class: 'panel-head' },
          h('h3', {}, `2. Intermediate Tank Pools (${plan.pools.length})`),
          h('div', { style: { display: 'flex', gap: '6px', alignItems: 'center', flexWrap: 'wrap' } },
            poolAddSel,
            h('button', {
              type: 'button',
              class: 'btn xs',
              onclick: () => {
                if (plan.pools.length >= 8) {
                  toast('Up to 8 intermediate tanks supported', { kind: 'error' });
                  return;
                }
                const idx = plan.pools.length + 1;
                plan.pools.push({
                  id: `POOL-${idx}`,
                  tank_id: `POOL-${idx}`,
                  label: `Pool ${idx}`,
                  opening_bbl: 0,
                  opening_cost_per_bbl: null,
                  opening_specs: [],
                  gross_safe_fill: 55000,
                  critical_heel: 2000,
                  min_circ: 4000,
                  transfer_cost_per_bbl: 0,
                  min_draw_bbl: 0,
                  max_draw_bbl: null,
                });
                syncFlowDimensions();
                optRes = null;
                runEvaluate();
              },
            }, '+ Custom Pool'))),
        h('div', { class: 'chy-staged-list' }, poolSetupCards)),

      h('div', { class: 'panel' },
        h('div', { class: 'panel-head' },
          h('h3', {}, `3. Outgoing Parcels (${plan.parcels.length})`),
          h('div', { style: { display: 'flex', gap: '5px', flexWrap: 'wrap' } },
            h('button', {
              type: 'button',
              class: 'btn xs',
              title: 'Add a 0.50% S VLSFO outgoing parcel (USGC MF 0.5%)',
              onclick: () => addOutgoingParcelPreset({
                name: `VLSFO 0.5% Parcel ${plan.parcels.length + 1}`,
                spec_profile: 'USGC_MF_05',
                target_grade: 'VLSFO',
                sell_price_per_bbl: 75.0,
              }),
            }, '+ 0.5% VLSFO'),
            h('button', {
              type: 'button',
              class: 'btn xs',
              title: 'Add a 1.00% S No. 6 / ECA outgoing parcel',
              onclick: () => addOutgoingParcelPreset({
                name: `1.0% S FO Parcel ${plan.parcels.length + 1}`,
                spec_profile: 'USGC_NO6_10',
                target_grade: 'LSFO',
                sell_price_per_bbl: 68.0,
              }),
            }, '+ 1.0% S FO'),
            h('button', {
              type: 'button',
              class: 'btn xs',
              title: 'Add a 3.50% S HSFO outgoing parcel',
              onclick: () => addOutgoingParcelPreset({
                name: `HSFO 3.5% Parcel ${plan.parcels.length + 1}`,
                spec_profile: 'USGC_HSFO',
                target_grade: 'HSFO',
                sell_price_per_bbl: 57.0,
              }),
            }, '+ 3.5% HSFO'),
            h('button', {
              type: 'button',
              class: 'btn xs',
              title: 'Add an outgoing parcel with custom sulfur / viscosity limits',
              onclick: () => addOutgoingParcelPreset({
                name: `Custom Spec Parcel ${plan.parcels.length + 1}`,
                spec_profile: 'CUSTOM',
                custom_limits: { sulfur: { max: 1.0 }, visc50: { max: 380 } },
              }),
            }, '+ Custom Spec'))),
        h('div', { class: 'chy-staged-list' }, parcelSetupCards)),

      h('div', { class: 'panel' },
        h('div', { class: 'panel-head' },
          h('h3', {}, '4. Unified Routing & Multi-Parcel Draw Ledger (bbl)'),
          h('span', { class: 'small muted' }, 'Edit receipts or parcel draws, or optimize jointly →')),
        h('div', { class: 'chy-staged-table-wrap', style: { marginBottom: '10px' } },
          h('table', { class: 'chy-staged-matrix' },
            h('thead', {}, recHead),
            h('tbody', {}, ...recRows))),
        h('div', { class: 'chy-staged-table-wrap' },
          h('table', { class: 'chy-staged-matrix chy-staged-draw-matrix' },
            h('thead', {}, drawHead),
            h('tbody', {}, ...poolDrawRows, ...bypassFeedRows, parcelTotalsRow)))));
  }

  function renderRightResults() {
    const sm = evalRes?.summary || {};
    const parcelEvals = evalRes?.parcels || [];
    const issues = evalRes?.ledger_issues || [];

    // Stage 1 Intermediate Tank Outcome Cards
    const tankOutcomeCards = (evalRes?.pools || []).map((pr) => {
      const hl = pr.headline || {};
      const fillPct = pr.fill_pct != null ? Math.min(100, pr.fill_pct) : null;
      const overFill = pr.gross_safe_fill != null && pr.post_receipt_gross_bbl > pr.gross_safe_fill + 0.5;
      const shares = (pr.source_shares || []).slice(0, 4);
      const parcelDrawBreak = (pr.draws_by_parcel_bbl || [])
        .map((v, j) => (v > 0.5 ? `${plan.parcels[j]?.name || `P${j + 1}`}: ${fmtNum(v)}` : null))
        .filter(Boolean);

      return h('div', { class: 'chy-staged-pool-card' },
        h('div', { class: 'chy-staged-pool-head' },
          h('b', {}, pr.label),
          h('span', { class: riskPillClass(pr.compatibility_risk) },
            `Compat: ${String(pr.compatibility_risk || 'unassessed').toUpperCase()}`)),
        h('div', { class: 'chy-staged-pool-metrics' },
          h('div', {}, h('span', { class: 'small muted' }, 'Post-Receipt'), h('b', { style: { color: overFill ? 'var(--red)' : undefined } }, `${fmtNum(pr.post_receipt_gross_bbl)} bbl`)),
          h('div', {}, h('span', { class: 'small muted' }, 'Drawable'), h('b', {}, `${fmtNum(pr.drawable_bbl)} bbl`)),
          h('div', {}, h('span', { class: 'small muted' }, 'Total Drawn'), h('b', {}, `${fmtNum(pr.draw_bbl)} (${pr.draw_fraction_pct}%)`)),
          h('div', {}, h('span', { class: 'small muted' }, 'Ending Stock'), h('b', {}, `${fmtNum(pr.ending_bbl)} bbl`))),
        parcelDrawBreak.length > 0 && plan.parcels.length > 1
          ? h('div', { class: 'small muted', style: { marginTop: '4px' } }, `Draws → ${parcelDrawBreak.join(' · ')}`)
          : null,
        fillPct != null
          ? h('div', { class: 'chy-staged-fill-track', title: `${pr.fill_pct}% of ${fmtNum(pr.gross_safe_fill)} bbl safe fill` },
              h('div', { class: `chy-staged-fill-bar ${overFill ? 'over' : ''}`, style: { width: `${fillPct}%` } }))
          : null,
        h('div', { class: 'small muted', style: { marginTop: '6px' } },
          `Mixed Quality: API ${hl.api != null ? Number(hl.api).toFixed(2) : '—'} · Visc ${hl.visc50 != null ? Number(hl.visc50).toFixed(1) : '—'} cSt · S ${hl.sulfur != null ? Number(hl.sulfur).toFixed(3) : '—'}%${pr.avg_cost_per_bbl != null ? ` · $${Number(pr.avg_cost_per_bbl).toFixed(2)}/bbl` : ''}`),
        shares.length
          ? h('div', { class: 'small muted', style: { marginTop: '4px' } },
              `Mix (equal in all draws & ending): ${shares.map((s) => `${s.label} ${s.share_pct}%`).join(' · ')}`)
          : null);
    });

    // Joint Optimizer Controls + 3-Way Portfolio Comparison Table
    const optCard = h('div', { class: 'panel chy-staged-opt-panel' },
      h('div', { class: 'panel-head' },
        h('h3', {}, '⚡ Joint Multi-Parcel Optimizer (Receipts + Draws)'),
        h('div', { style: { display: 'flex', gap: '6px', flexWrap: 'wrap' } },
          undoFlows
            ? h('button', { type: 'button', class: 'btn xs', onclick: undoApply }, 'Undo')
            : null,
          optRes?.optimized?.flows
            ? h('button', { type: 'button', class: 'btn xs primary', onclick: applyOptimized }, 'Apply Optimized Plan')
            : null,
          h('button', {
            type: 'button',
            class: 'btn xs',
            title: 'Save Stage 1 intermediate In-Tank blends + all Stage 2 outgoing Inline Out parcel blends to Saved Blends & Templates',
            onclick: materializeLinkedBlends,
          }, '💾 Save Linked Blends'))),
      h('div', { class: 'chy-staged-opt-bar' },
        h('select', {
          'aria-label': 'Staged optimization objective',
          onchange: (e) => { optSettings.objective = e.target.value; },
        }, options([
          ['max_margin', 'Maximize Portfolio Margin ($)'],
          ['min_cost', 'Minimize Total Landed Cost'],
          ['min_giveaway', 'Minimize Sulfur Giveaway'],
          ['max_volume', 'Maximize Total On-Spec Volume'],
          ['min_change', 'Minimal Change from Desk Plan'],
        ], optSettings.objective)),
        h('label', { class: 'chy-staged-check' },
          h('input', {
            type: 'checkbox',
            checked: !!optSettings.avoid_high_compat_risk,
            onchange: (e) => { optSettings.avoid_high_compat_risk = e.target.checked; },
          }),
          h('span', {}, 'Penalize high pool compat risk')),
        h('button', {
          type: 'button',
          class: 'btn primary',
          disabled: busyOpt,
          onclick: runOptimize,
        }, busyOpt ? 'Optimizing…' : '⚡ Optimize Staged Plan')),
      optRes
        ? h('div', { class: 'chy-staged-opt-results' },
            h('div', { class: 'small', style: { marginBottom: '8px' } },
              h('b', {}, optRes.certificate),
              optRes.deltas?.total_margin != null
                ? h('span', { class: 'muted' }, ` · Δ Margin vs Desk: ${optRes.deltas.total_margin >= 0 ? '+' : ''}$${fmtNum(optRes.deltas.total_margin)}`)
                : optRes.deltas?.avg_cost_per_bbl != null
                  ? h('span', { class: 'muted' }, ` · Δ Cost vs Desk: ${optRes.deltas.avg_cost_per_bbl >= 0 ? '+' : ''}$${Number(optRes.deltas.avg_cost_per_bbl).toFixed(2)}/bbl`)
                  : null),
            renderThreeWayComparison(optRes))
        : h('div', { class: 'small muted', style: { marginTop: '6px' } },
            'Jointly optimizes incoming supply receipts across Low/Mid/High-S pools and draws across all outgoing parcels simultaneously, benchmarking against your desk plan and direct blending.'));

    // Stage 2 Outgoing Parcels Quality vs Target
    const visibleParcels = selectedParcelTab === 'all'
      ? parcelEvals
      : parcelEvals.filter((pe) => pe.id === selectedParcelTab);

    const parcelFilterBar = parcelEvals.length > 1
      ? h('div', { class: 'chy-picker-tabs', style: { marginBottom: '10px' } },
          h('button', {
            type: 'button',
            class: `toggle-pill ${selectedParcelTab === 'all' ? 'on' : ''}`,
            onclick: () => { selectedParcelTab = 'all'; render(); },
          }, `All Parcels (${parcelEvals.length})`),
          ...parcelEvals.map((pe) => h('button', {
            type: 'button',
            class: `toggle-pill ${selectedParcelTab === pe.id ? 'on' : ''}`,
            onclick: () => { selectedParcelTab = pe.id; render(); },
          }, `${pe.feasible ? '✓' : '⚠'} ${pe.name}`)))
      : null;

    const parcelDetailCards = visibleParcels.map((pe) => {
      const pred = pe.prediction;
      const specRows = (pred?.evaluation?.rows || []).filter((r) => r.limit);
      const hl = pe.headline || {};
      const recipeParts = [
        ...(pe.draws_from_pools_bbl || []).map((v, l) => (v > 0.5 ? `${plan.pools[l]?.label || `Pool ${l + 1}`}: ${fmtNum(v)} bbl` : null)),
        ...(pe.bypass_from_feeds_bbl || []).map((v, i) => (v > 0.5 ? `Bypass ${plan.feeds[i]?.label || `Feed ${i + 1}`}: ${fmtNum(v)} bbl` : null)),
      ].filter(Boolean);

      return h('div', { class: 'chy-staged-parcel-eval' },
        h('div', { class: 'chy-staged-pool-head' },
          h('div', { style: { display: 'flex', gap: '6px', alignItems: 'center', flexWrap: 'wrap' } },
            h('b', {}, pe.name),
            h('span', { class: 'pill' }, pe.spec_profile),
            h('span', { class: `pill ${pe.feasible ? 'ok' : 'danger'}` }, pe.feasible ? 'On-Spec' : 'Off-Spec / Vol')),
          pred?.compatibility?.level
            ? h('span', { class: riskPillClass(pred.compatibility.level) },
                `Compat: ${String(pred.compatibility.level).toUpperCase()}`)
            : null),
        h('div', { class: 'small muted', style: { marginBottom: '6px' } },
          `${fmtNum(pe.gross_bbl)} bbl · API ${hl.api != null ? Number(hl.api).toFixed(2) : '—'} · Visc ${hl.visc50 != null ? Number(hl.visc50).toFixed(1) : '—'} cSt · S ${hl.sulfur != null ? Number(hl.sulfur).toFixed(3) : '—'}%`
          + (pe.avg_cost_per_bbl != null ? ` · Cost $${Number(pe.avg_cost_per_bbl).toFixed(2)}/bbl` : '')
          + (pe.margin_per_bbl != null ? ` · Margin $${Number(pe.margin_per_bbl).toFixed(2)}/bbl ($${fmtNum(pe.total_margin)})` : '')),
        recipeParts.length
          ? h('div', { class: 'small muted', style: { marginBottom: '8px' } }, `Sources: ${recipeParts.join(' · ')}`)
          : null,
        specRows.length
          ? h('div', { class: 'chy-spec-list' }, specRows.map((row) => renderBulletGauge(row)))
          : h('div', { class: 'empty small' }, 'Set positive draws or bypass volumes onto this parcel.'));
    });

    const feasBadgeText = busyEval
      ? 'Evaluating…'
      : evalRes?.feasible
        ? (parcelEvals.length > 1 ? `Feasible & On-Spec (${sm.feasible_parcel_count}/${sm.parcel_count} Parcels)` : 'Feasible & On-Spec')
        : 'Review Issues';

    const parcelsPanel = h('div', { class: 'panel' },
      h('div', { class: 'panel-head' },
        h('h3', {}, parcelEvals.length > 1 ? `Stage 2 Outgoing Parcels (${parcelEvals.length})` : 'Final Parcel Quality vs Target'),
        h('span', { class: `pill ${evalRes?.feasible ? 'ok' : 'danger'}` }, feasBadgeText)),
      issues.length
        ? h('div', { class: 'chy-staged-issues' },
            issues.map((msg) => h('div', { class: 'small' }, `• ${msg}`)))
        : null,
      h('div', { class: 'chy-staged-kpis', style: { marginBottom: '10px' } },
        h('div', { class: 'chy-staged-kpi' }, h('span', { class: 'small muted' }, 'Total Delivered'), h('b', {}, `${fmtNum(sm.parcel_gross_bbl || 0)} bbl`)),
        h('div', { class: 'chy-staged-kpi' }, h('span', { class: 'small muted' }, 'Portfolio Cost'), h('b', {}, sm.avg_cost_per_bbl != null ? `$${Number(sm.avg_cost_per_bbl).toFixed(2)}/bbl` : '—')),
        h('div', { class: 'chy-staged-kpi' }, h('span', { class: 'small muted' }, 'Portfolio Margin'), h('b', {}, sm.total_margin != null ? `$${fmtNum(sm.total_margin)}` : (sm.margin_per_bbl != null ? `$${Number(sm.margin_per_bbl).toFixed(2)}/bbl` : '—'))),
        h('div', { class: 'chy-staged-kpi' }, h('span', { class: 'small muted' }, 'Ending Tank Stock'), h('b', {}, `${fmtNum(sm.total_ending_bbl || 0)} bbl`))),
      parcelFilterBar,
      h('div', { class: 'chy-staged-list' }, parcelDetailCards));

    return h('div', { class: 'chy-col' },
      optCard,
      h('div', { class: 'panel' },
        h('div', { class: 'panel-head' },
          h('h3', {}, 'Stage 1 Intermediate Tank Outcomes'),
          h('span', { class: 'small muted' }, 'Quality & compatibility screened in every pool')),
        h('div', { class: 'chy-staged-pools-grid' }, tankOutcomeCards)),
      parcelsPanel);
  }

  function renderThreeWayComparison(res) {
    const dbm = res.direct_benchmark;
    const cols = [
      ['Desk Plan', res.desk],
      ['Optimized Staged', res.optimized],
      ['Direct-Only Benchmark', dbm ? {
        feasible: dbm.feasible,
        parcels: dbm.parcels || [],
        summary: {
          parcel_count: (dbm.parcels || []).length || 1,
          feasible_parcel_count: (dbm.parcels || []).filter((p) => p.feasible).length,
          parcel_gross_bbl: dbm.parcel_gross_bbl,
          avg_cost_per_bbl: dbm.avg_cost_per_bbl,
          margin_per_bbl: dbm.margin_per_bbl,
          total_margin: dbm.total_margin,
          total_transfer_cost: 0,
          total_ending_bbl: null,
        },
      } : null],
    ].filter(([, d]) => d);

    const fmtMoney = (v, dec = 2) => (v != null ? `$${Number(v).toLocaleString('en-US', { minimumFractionDigits: dec, maximumFractionDigits: dec })}` : '—');
    const metricRows = [
      ['Status', (d) => (d.feasible ? 'Feasible' : `${d.summary?.feasible_parcel_count ?? 0}/${d.summary?.parcel_count ?? 1} Parcels OK`)],
      ['Total Delivered', (d) => `${fmtNum(d.summary?.parcel_gross_bbl || 0)} bbl`],
      ['Avg Cost ($/bbl)', (d) => fmtMoney(d.summary?.avg_cost_per_bbl, 2)],
      ['Margin ($/bbl)', (d) => fmtMoney(d.summary?.margin_per_bbl, 2)],
      ['Total Margin ($)', (d) => fmtMoney(d.summary?.total_margin, 0)],
      ['Transfer Cost ($)', (d) => fmtMoney(d.summary?.total_transfer_cost, 0)],
      ...plan.parcels.map((pr, j) => [
        `${pr.name || `Parcel ${j + 1}`} S%`,
        (d) => {
          const pj = d.parcels?.[j];
          const s = pj?.headline?.sulfur;
          if (s == null) return '—';
          return `${Number(s).toFixed(3)}% (${pj.feasible ? 'OK' : 'Off'})`;
        },
      ]),
      ['Ending Pool Stock', (d) => (d.summary?.total_ending_bbl != null ? `${fmtNum(d.summary.total_ending_bbl)} bbl` : 'n/a')],
    ];

    return h('div', { class: 'chy-staged-table-wrap' },
      h('table', { class: 'chy-staged-compare-tbl' },
        h('thead', {},
          h('tr', {},
            h('th', {}, 'Metric'),
            ...cols.map(([lbl]) => h('th', { style: { textAlign: 'right' } }, lbl)))),
        h('tbody', {},
          metricRows.map(([lbl, getter]) => h('tr', {},
            h('td', {}, lbl),
            ...cols.map(([, d]) => h('td', { style: { textAlign: 'right' } }, getter(d))))))));
  }

  function render() {
    if (!hostEl) return;
    ensurePlan();
    setChildren(hostEl,
      renderSetupStrip(),
      h('div', { class: 'chy-staged-grid' },
        renderLeftColumn(),
        renderRightResults()));
  }

  return {
    mount(el) {
      hostEl = el;
      ensurePlan();
      render();
      if (!evalRes) runEvaluate();
    },
    render,
    getPlan: () => plan,
  };
}
