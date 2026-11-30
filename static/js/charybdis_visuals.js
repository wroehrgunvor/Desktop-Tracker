// Charybdis Visual Components — SVG Spec Envelope Map, Manifold + Tank Cutaway Flow Schematic,
// Shore Tank Spec Silos, Proportional Stacked Recipe Bars, Spec Bullet Gauges & Sensitivity Sweep Plot.

import { h, svg, fmtNum, fmtDate } from './util.js';

export const STREAM_COLORS = [
  '#2563eb', // royal blue
  '#0d9488', // teal
  '#d97706', // amber
  '#7c3aed', // violet
  '#db2777', // pink-rose
  '#4f46e5', // indigo
  '#059669', // emerald
  '#ea580c', // orange
];
export const HEEL_COLOR = '#64748b';

export function streamColor(comp, idx = 0) {
  if (comp?.source_kind === 'HEEL') return HEEL_COLOR;
  return STREAM_COLORS[idx % STREAM_COLORS.length];
}

export function gradeSiloClass(grade = '', limitState = '') {
  if (limitState === 'danger') return 'danger';
  const g = String(grade || '').toUpperCase();
  if (g.includes('CUT') || g.includes('LCO') || g.includes('VGO') || g.includes('MGO')) return 'cutter';
  if (g.includes('HSFO') || g.includes('NO. 6') || g.includes('NO6') || g.includes('SLURRY')) return 'hsfo';
  return 'lsfo';
}

export function gradeMarkerColor(grade = '') {
  const g = String(grade || '').toUpperCase();
  if (g.includes('CUT') || g.includes('LCO') || g.includes('VGO') || g.includes('MGO')) return '#d97706';
  if (g.includes('HSFO') || g.includes('NO6') || g.includes('SLURRY')) return '#4f46e5';
  return '#0284c7';
}

export function statusColor(status = 'pending') {
  if (status === 'ok') return '#16a34a';
  if (status === 'warn') return '#d97706';
  if (status === 'slider') return '#2563eb';
  if (status === 'fail') return '#dc2626';
  return '#64748b';
}

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

// ---------------------------------------------------------------- Spec Lens Envelope Helpers

export function summarizeEnvelopeLimits(env = {}) {
  if (!env) return 'Custom user-defined contract limits';
  const parts = [];
  if (env.sulfur_max != null) parts.push(`S ≤ ${env.sulfur_max}%`);
  if (env.visc50_min != null && env.visc50_max != null) {
    parts.push(`Visc ${env.visc50_min}–${env.visc50_max} cSt`);
  } else if (env.visc50_max != null) {
    parts.push(`Visc ≤ ${env.visc50_max} cSt`);
  } else if (env.visc50_min != null) {
    parts.push(`Visc ≥ ${env.visc50_min} cSt`);
  }
  if (env.api_min != null && env.api_max != null) {
    parts.push(`API ${env.api_min}–${env.api_max}°`);
  } else if (env.api_min != null) {
    parts.push(`API ≥ ${env.api_min}°`);
  } else if (env.density_max != null) {
    parts.push(`Dens ≤ ${env.density_max}`);
  }
  if (env.flash_min_f != null) parts.push(`Flash ≥ ${Math.round(env.flash_min_f)}°F`);
  if (env.alsi_max != null) parts.push(`Al+Si ≤ ${env.alsi_max} ppm`);
  return parts.join(' · ') || 'No fixed limits';
}

export function evaluateAgainstEnvelope(hl = {}, env = {}) {
  if (!hl || !env) return 'pending';
  let checked = 0;
  let warn = false;

  const checkUpper = (val, hi, guardHi) => {
    if (val == null || hi == null) return 'ok';
    checked++;
    if (val > hi + 1e-9) return 'fail';
    if (guardHi != null && val > guardHi + 1e-9) warn = true;
    return 'ok';
  };
  const checkLower = (val, lo, guardLo) => {
    if (val == null || lo == null) return 'ok';
    checked++;
    if (val < lo - 1e-9) return 'fail';
    if (guardLo != null && val < guardLo - 1e-9) warn = true;
    return 'ok';
  };

  if (checkUpper(hl.sulfur, env.sulfur_max, env.sulfur_guard_max) === 'fail') return 'fail';
  if (checkLower(hl.visc50, env.visc50_min, env.visc50_guard_min) === 'fail') return 'fail';
  if (checkUpper(hl.visc50, env.visc50_max, env.visc50_guard_max) === 'fail') return 'fail';
  if (env.density_max != null && hl.density != null) {
    if (checkUpper(hl.density, env.density_max, env.density_max - 2) === 'fail') return 'fail';
  } else if (checkLower(hl.api, env.api_min, null) === 'fail') {
    return 'fail';
  }
  if (checkUpper(hl.api, env.api_max, null) === 'fail') return 'fail';
  if (checkLower(hl.flash_f, env.flash_min_f, null) === 'fail') return 'fail';
  if (checkUpper(hl.pour_f, env.pour_max_f, null) === 'fail') return 'fail';
  if (checkUpper(hl.alsi, env.alsi_max, null) === 'fail') return 'fail';

  if (!checked) return 'pending';
  return warn ? 'warn' : 'ok';
}

// ---------------------------------------------------------------- Mini Segmented KPI Bar & Stacked Recipe Bar

export function renderMiniSegBar(segments = []) {
  const total = segments.reduce((s, x) => s + Math.max(0, x.value || 0), 0);
  if (total <= 0) {
    return h('div', { class: 'chy-mini-segbar' },
      h('div', { style: { width: '100%', background: '#e2e8f0' } }));
  }
  return h('div', { class: 'chy-mini-segbar' },
    segments.filter((x) => (x.value || 0) > 0).map((x) => h('div', {
      title: x.label || '',
      style: {
        width: `${clamp((x.value / total) * 100, 1.5, 100)}%`,
        background: x.color || '#2563eb',
      },
    })));
}

export function renderRecipeStack(components = [], totalBbl = 0, { isTemplate = false, showMassBar = false } = {}) {
  const indexed = (components || [])
    .map((c, idx) => ({ c, idx }))
    .filter(({ c }) => (c.volume_bbl || 0) > 0 || (isTemplate && (c.vol_pct || c.input_qty || 0) > 0));

  if (!indexed.length) {
    return h('div', { class: 'small muted' }, 'No active blend streams');
  }

  const tot = totalBbl || indexed.reduce((s, { c }) => s + (c.volume_bbl || 0), 0) || 1;
  const volSegs = indexed.map(({ c, idx }) => {
    const pct = c.vol_pct != null && c.vol_pct > 0
      ? c.vol_pct
      : (isTemplate && c.input_unit === 'PCT' ? Number(c.input_qty || 0) : (100 * (c.volume_bbl || 0)) / tot);
    const kb = ((c.volume_bbl || 0) / 1000).toFixed(1);
    const color = streamColor(c, idx);
    return { c, idx, pct, massPct: c.mass_pct ?? pct, kb, color };
  });

  const volBar = h('div', { class: 'chy-recipe-bar', title: 'Volumetric blend share (% vol)' },
    volSegs.map((s) => h('div', {
      class: 'chy-recipe-seg',
      dataset: { streamIdx: s.idx, barKind: 'vol' },
      title: `${s.c.label || s.c.source_kind}: ${s.pct.toFixed(1)}% vol${isTemplate ? '' : ` · ${s.kb} kb (${fmtNum(s.c.volume_bbl)} bbl)`}`,
      style: { width: `${clamp(s.pct, 1, 100)}%`, background: s.color },
    })));

  const massBar = showMassBar
    ? h('div', { style: { display: 'grid', gridTemplateColumns: '48px 1fr', alignItems: 'center', gap: '6px' } },
        h('span', { class: 'small muted', style: { fontSize: '10.5px', fontWeight: '700' } }, 'WT %'),
        h('div', { class: 'chy-recipe-bar', style: { height: '7px' }, title: 'Gravimetric blend share (% mass)' },
          volSegs.map((s) => h('div', {
            class: 'chy-recipe-seg',
            dataset: { streamIdx: s.idx, barKind: 'mass' },
            title: `${s.c.label || s.c.source_kind}: ${s.massPct.toFixed(1)}% mass (${fmtNum(s.c.mass_mt, 1)} mt)`,
            style: { width: `${clamp(s.massPct, 1, 100)}%`, background: s.color, opacity: '0.78' },
          }))))
    : null;

  const topBarRow = showMassBar
    ? h('div', { style: { display: 'grid', gridTemplateColumns: '48px 1fr', alignItems: 'center', gap: '6px' } },
        h('span', { class: 'small muted', style: { fontSize: '10.5px', fontWeight: '700' } }, 'VOL %'),
        volBar)
    : volBar;

  const legend = h('div', { class: 'chy-recipe-legend' },
    volSegs.map((s) => h('span', { class: 'chy-leg-item' },
      h('span', { class: 'chy-leg-dot', style: { background: s.color } }),
      h('span', {},
        h('b', {}, s.c.label || s.c.source_kind),
        isTemplate
          ? ` ${s.pct.toFixed(1)}%`
          : ` ${s.pct.toFixed(1)}% (${s.kb} kb${showMassBar && s.c.mass_pct != null ? ` · ${s.massPct.toFixed(1)}% wt` : ''})`))));

  return h('div', { class: 'chy-recipe-stack' }, topBarRow, massBar, legend);
}

// ---------------------------------------------------------------- Visual Spec Bullet Gauges

function computeBulletDomain(row) {
  const { key, num, lo, hi } = row;
  if (lo != null && hi != null) {
    const span = Math.max(hi - lo, 1e-6);
    const pad = span * 0.2;
    const floorZero = key !== 'pour' && key !== 'flash' && lo >= 0;
    const dMin = Math.min(floorZero ? Math.max(0, lo - pad) : lo - pad, num != null ? num - pad * 0.35 : lo);
    const dMax = Math.max(hi + pad, num != null ? num + pad * 0.35 : hi);
    return [dMin, Math.max(dMin + 1e-6, dMax)];
  }
  if (hi != null) {
    if (key === 'density_api' || key === 'density') {
      const baseLo = Math.min(915, (num ?? hi) - 12);
      const baseHi = Math.max(hi + 10, (num ?? hi) + 4);
      return [baseLo, baseHi];
    }
    if (key === 'pour') {
      const baseLo = Math.min(0, (num ?? 20) - 12);
      const baseHi = Math.max(hi + 24, (num ?? hi) + 8);
      return [baseLo, baseHi];
    }
    if (key === 'ccai') {
      const baseLo = Math.min(790, (num ?? 830) - 15);
      const baseHi = Math.max(hi + 20, (num ?? hi) + 8);
      return [baseLo, baseHi];
    }
    const dMin = Math.min(0, num ?? 0);
    const dMax = Math.max(hi * 1.28, (num ?? 0) * 1.1, 1e-6);
    return [dMin, dMax];
  }
  if (lo != null) {
    if (key === 'flash' || key === 'aniline') {
      const dMin = Math.min(lo - 28, (num ?? lo) - 8);
      const dMax = Math.max(lo + 75, (num ?? lo) + 12);
      return [dMin, dMax];
    }
    if (key === 'api' || key === 'density_api') {
      const dMin = Math.min(lo - 4, (num ?? lo) - 1.2);
      const dMax = Math.max(lo + 14, (num ?? lo) + 2);
      return [dMin, dMax];
    }
    const span = Math.max(Math.abs(lo) * 0.35, 10);
    const dMin = Math.min(lo - span * 0.5, (num ?? lo) - span * 0.2);
    const dMax = Math.max(lo + span, (num ?? lo) + span * 0.2);
    return [dMin, dMax];
  }
  const v = num ?? 0;
  return [Math.min(0, v - 10), Math.max(100, v * 1.4 + 10)];
}

export function renderBulletGauge(row) {
  if (!row || (row.lo == null && row.hi == null)) {
    return h('div', { class: 'chy-bullet-track', title: row?.reading || 'No active bound' },
      row?.num != null
        ? h('div', {
            class: `chy-bullet-pin ${row.status || 'ok'}`,
            style: { left: '50%' },
          })
        : null);
  }

  const [dMin, dMax] = computeBulletDomain(row);
  const span = dMax - dMin || 1;
  const pct = (v) => clamp(((v - dMin) / span) * 100, 0, 100);

  const zones = [];
  const addZone = (a, b, cls) => {
    const pA = pct(a);
    const pB = pct(b);
    if (pB > pA + 0.2) {
      zones.push(h('div', {
        class: `chy-bullet-zone ${cls}`,
        style: { left: `${pA.toFixed(1)}%`, width: `${(pB - pA).toFixed(1)}%` },
      }));
    }
  };

  const { lo, hi, guard_lo: gLo, guard_hi: gHi, num, status } = row;
  if (lo != null && hi != null) {
    const safeLo = gLo != null && gLo > lo ? gLo : lo;
    const safeHi = gHi != null && gHi < hi ? gHi : hi;
    addZone(dMin, lo, 'breach');
    if (safeLo > lo) addZone(lo, safeLo, 'guard');
    addZone(safeLo, safeHi, 'safe');
    if (safeHi < hi) addZone(safeHi, hi, 'guard');
    addZone(hi, dMax, 'breach');
  } else if (hi != null) {
    const safeHi = gHi != null && gHi < hi ? gHi : hi;
    addZone(dMin, safeHi, 'safe');
    if (safeHi < hi) addZone(safeHi, hi, 'guard');
    addZone(hi, dMax, 'breach');
  } else if (lo != null) {
    const safeLo = gLo != null && gLo > lo ? gLo : lo;
    addZone(dMin, lo, 'breach');
    if (safeLo > lo) addZone(lo, safeLo, 'guard');
    addZone(safeLo, dMax, 'safe');
  }

  const ticks = [];
  if (lo != null) {
    ticks.push(h('div', {
      class: 'chy-bullet-limit-tick',
      style: { left: `${pct(lo).toFixed(1)}%` },
      title: `Min limit: ${lo}`,
    }));
  }
  if (hi != null) {
    ticks.push(h('div', {
      class: 'chy-bullet-limit-tick',
      style: { left: `${pct(hi).toFixed(1)}%` },
      title: `Max limit: ${hi}`,
    }));
  }

  const tipParts = [`${row.label || row.key}: ${row.reading || '—'}`];
  if (row.limit) tipParts.push(`Limit: ${row.limit}`);
  if (row.note) tipParts.push(row.note);

  const pinCls = ['ok', 'warn', 'slider', 'fail'].includes(status) ? status : 'ok';
  const pin = num != null
    ? h('div', {
        class: `chy-bullet-pin ${pinCls}`,
        style: { left: `${clamp(pct(num), 4, 96).toFixed(1)}%` },
      })
    : null;

  return h('div', { class: 'chy-bullet-track', title: tipParts.join(' · ') },
    h('div', { class: 'chy-bullet-zones' }, zones),
    ticks,
    pin);
}

export function renderKeyBulletStrip(blend, fallbackEnv = null) {
  const byKey = blend?.evaluation?.by_key || Object.fromEntries((blend?.evaluation?.rows || []).map((r) => [r.key, r]));
  const hl = blend?.headline || {};
  const env = blend?.profile?.envelope || fallbackEnv || {};

  const specs = [
    {
      title: 'Sulfur',
      row: byKey.sulfur || (hl.sulfur != null ? {
        key: 'sulfur',
        label: 'Sulfur',
        reading: `${hl.sulfur.toFixed(3)} wt%`,
        num: hl.sulfur,
        hi: env.sulfur_max,
        guard_hi: env.sulfur_guard_max,
        limit: env.sulfur_max != null ? `≤ ${env.sulfur_max} wt%` : 'unconstrained',
        status: env.sulfur_max != null ? (hl.sulfur > env.sulfur_max ? 'fail' : 'ok') : 'ok',
      } : null),
      fallbackLimit: env.sulfur_max != null ? `≤ ${env.sulfur_max} wt%` : '—',
    },
    {
      title: 'Visc @ 50°C',
      row: byKey.visc50 || (hl.visc50 != null ? {
        key: 'visc50',
        label: 'Viscosity @ 50°C',
        reading: `${fmtNum(hl.visc50, 1)} cSt`,
        num: hl.visc50,
        lo: env.visc50_min,
        hi: env.visc50_max,
        guard_lo: env.visc50_guard_min,
        guard_hi: env.visc50_guard_max,
        limit: env.visc50_max != null ? `${env.visc50_min ? `${env.visc50_min}–` : '≤ '}${env.visc50_max} cSt` : 'unconstrained',
        status: (env.visc50_max != null && hl.visc50 > env.visc50_max) || (env.visc50_min != null && hl.visc50 < env.visc50_min) ? 'fail' : 'ok',
      } : null),
      fallbackLimit: env.visc50_max != null ? `≤ ${env.visc50_max} cSt` : '—',
    },
    {
      title: 'API / Density',
      row: byKey.density_api || byKey.api || byKey.density || (hl.api != null ? {
        key: 'api',
        label: 'API Gravity',
        reading: `${hl.api.toFixed(2)} °API`,
        num: hl.api,
        lo: env.api_min,
        hi: env.api_max,
        limit: env.api_min != null ? `≥ ${env.api_min} °API` : (env.density_max != null ? `≤ ${env.density_max} kg/m³` : 'unconstrained'),
        status: env.api_min != null && hl.api < env.api_min ? 'fail' : 'ok',
      } : null),
      fallbackLimit: env.density_max != null ? `≤ ${env.density_max} kg/m³` : (env.api_min != null ? `≥ ${env.api_min}°` : '—'),
    },
    {
      title: 'Flash',
      row: byKey.flash || (hl.flash_f != null ? {
        key: 'flash',
        label: 'Flash Point',
        reading: `${hl.flash_f.toFixed(0)} °F`,
        num: hl.flash_f,
        lo: env.flash_min_f,
        limit: env.flash_min_f != null ? `≥ ${Math.round(env.flash_min_f)} °F` : 'unconstrained',
        status: env.flash_min_f != null && hl.flash_f < env.flash_min_f ? 'fail' : 'ok',
      } : null),
      fallbackLimit: env.flash_min_f != null ? `≥ ${Math.round(env.flash_min_f)} °F` : '—',
    },
    {
      title: 'Al + Si',
      row: byKey.alsi || (hl.alsi != null ? {
        key: 'alsi',
        label: 'Al + Si (Cat Fines)',
        reading: `${fmtNum(hl.alsi, 0)} mg/kg`,
        num: hl.alsi,
        hi: env.alsi_max,
        limit: env.alsi_max != null ? `≤ ${env.alsi_max} mg/kg` : 'unconstrained',
        status: env.alsi_max != null && hl.alsi > env.alsi_max ? 'fail' : 'ok',
      } : null),
      fallbackLimit: env.alsi_max != null ? `≤ ${env.alsi_max} mg/kg` : '—',
    },
  ];

  return h('div', { class: 'chy-bullet-strip' },
    specs.map((sp) => {
      const r = sp.row;
      const shortReading = r?.reading
        ? r.reading.replace(/\s*\([^)]*\)/g, '')
        : '—';
      return h('div', { class: 'chy-bullet-cell' },
        h('div', { class: 'chy-bullet-lbl' },
          h('span', {}, sp.title),
          h('b', { class: r?.status === 'fail' ? 'neg' : '' }, shortReading)),
        renderBulletGauge(r),
        h('div', { class: 'chy-bullet-lim', title: r?.limit || sp.fallbackLimit },
          r?.limit || sp.fallbackLimit));
    }));
}

// ---------------------------------------------------------------- Surface 1: Shore Tank Silo Card

export function renderTankSiloCard(t, { onBlendTank } = {}) {
  const gross = Math.max(1, t.gross_safe_fill || 100000);
  const bal = Math.max(0, t.projected_bbl || 0);
  const critHeel = Math.max(0, t.critical_heel ?? 0);
  const aboveCirc = Math.max(0, t.above_min_circ_bbl ?? Math.max(0, bal - (t.min_circ || 0)));
  const fillPct = clamp((bal / gross) * 100, 0, 100);
  const minPct = clamp(((t.min_circ || 0) / gross) * 100, 0, 100);
  const critPct = clamp((critHeel / gross) * 100, 0, 100);
  const netPct = t.net_safe_fill ? clamp((t.net_safe_fill / gross) * 100, 0, 100) : null;
  const c = t.coa;
  const postCoaBbl = c?.freshness?.total_bbl ?? 0;
  const isStale = postCoaBbl > 0;
  const asOfLbl = t.as_of_date ? fmtDate(t.as_of_date, true) : 'Today';

  let coaBadge;
  if (!c) {
    coaBadge = h('span', { class: 'pill', title: `No shore tank COA filed on or before ${asOfLbl}` }, 'No COA');
  } else if (isStale) {
    const mvSummary = (c.freshness?.moves || []).map((m) => `${m.move_code} (+${fmtNum(m.bbl)} bbl on ${fmtDate(m.move_date)})`).join('\n');
    coaBadge = h('span', {
      class: 'pill warn',
      title: `Using last lab COA (${fmtDate(c.sample_date, true)}${c.lab ? ` · ${c.lab}` : ''}).\n+${fmtNum(postCoaBbl)} bbl inbound since sample:\n${mvSummary}`,
    }, `COA ${fmtDate(c.sample_date)} · +${fmtNum(postCoaBbl / 1000, 1)}kb`);
  } else {
    coaBadge = h('span', {
      class: 'pill ok',
      title: `Last lab COA sampled ${fmtDate(c.sample_date, true)}${c.lab ? ` · ${c.lab}` : ''} (no receipts since sample)`,
    }, `COA ${fmtDate(c.sample_date)}`);
  }

  return h('div', { class: `chy-silo-card ${isStale ? 'stale' : ''}` },
    h('div', {
      class: 'chy-silo-cyl-wrap',
      title: `Tank ${t.id} (${t.grade}) — As of ${asOfLbl}\nBalance on date: ${fmtNum(bal)} bbl${t.same_day_net_bbl ? ` (opened ${fmtNum(t.opening_bbl)} bbl, same-day ${t.same_day_net_bbl > 0 ? '+' : ''}${fmtNum(t.same_day_net_bbl)} bbl)` : ''}\nDrainable (to crit heel): ${fmtNum(t.pumpable_bbl)} bbl\nAbove Min Circ: ${fmtNum(aboveCirc)} bbl\nCritical Heel: ${fmtNum(critHeel)} bbl\nMin Circulation: ${fmtNum(t.min_circ)} bbl\nNet Safe Fill: ${fmtNum(t.net_safe_fill)} bbl\nGross Safe Fill: ${fmtNum(t.gross_safe_fill)} bbl`,
    },
      h('div', { class: 'chy-silo-cyl' },
        h('div', {
          class: `chy-silo-liquid ${gradeSiloClass(t.grade, t.limit_state)}`,
          style: { height: `${fillPct.toFixed(1)}%` },
        }),
        netPct != null && netPct < 99.5
          ? h('div', {
              style: {
                position: 'absolute',
                left: 0,
                right: 0,
                bottom: `${netPct.toFixed(1)}%`,
                borderTop: '1px dotted #0f766e',
                zIndex: 2,
              },
              title: `Net Safe Fill: ${fmtNum(t.net_safe_fill)} bbl`,
            })
          : null,
        minPct > 0
          ? h('div', {
              class: 'chy-silo-minline',
              style: { bottom: `${minPct.toFixed(1)}%` },
              title: `Min Circulation: ${fmtNum(t.min_circ)} bbl`,
            })
          : null,
        critPct > 0
          ? h('div', {
              class: 'chy-silo-critline',
              style: { bottom: `${critPct.toFixed(1)}%` },
              title: `Critical Heel (unpumpable floor): ${fmtNum(critHeel)} bbl`,
            })
          : null),
      h('span', { class: 'chy-silo-pct' }, `${Math.round(fillPct)}%`)),
    h('div', { class: 'chy-silo-info' },
      h('div', { class: 'chy-silo-head' },
        h('span', { style: { display: 'inline-flex', alignItems: 'center', gap: '5px' } },
          h('span', { class: 'chy-silo-id' }, t.id),
          h('span', { class: `grade-tag grade-${t.grade}` }, t.grade)),
        coaBadge),
      h('div', { class: 'chy-silo-vols' },
        h('div', {},
          'Drain ', h('b', {}, `${fmtNum(t.pumpable_bbl)}`),
          ' · Ullage ', h('b', {}, `${fmtNum(t.ullage_bbl)}`)),
        h('div', { style: { fontSize: '10.5px', color: '#64748b' } },
          `Heel ${fmtNum(critHeel / 1000, 1)}k · Circ ${fmtNum((t.min_circ || 0) / 1000, 1)}k · Safe ${fmtNum((t.net_safe_fill || gross) / 1000, 0)}k/${fmtNum(gross / 1000, 0)}k`)),
      h('div', { class: 'chy-silo-specs' },
        h('span', {}, 'API ', h('b', {}, c?.api != null ? c.api.toFixed(1) : '—')),
        h('span', {}, 'Visc ', h('b', {}, c?.visc50 != null ? `${fmtNum(c.visc50, 1)}` : '—')),
        h('span', {}, 'Sulfur ', h('b', {}, c?.sulfur != null ? `${c.sulfur.toFixed(2)}%` : '—')),
        h('span', {}, 'Flash ', h('b', {}, c?.flash_f != null ? `${Math.round(c.flash_f)}°F` : '—')),
        h('span', {}, 'Al+Si ', h('b', {}, c?.alsi != null ? `${fmtNum(c.alsi, 0)}` : '—')),
        h('span', { class: 'muted' }, c?.sample_date ? fmtDate(c.sample_date) : 'no sample')),
      h('div', { class: 'chy-silo-foot' },
        h('span', { class: `small ${t.limit_state === 'danger' ? 'neg' : (t.limit_state === 'warning' ? 'muted' : 'muted')}` },
          t.limit_state === 'danger'
            ? '▲ Over safe fill'
            : (t.limit_state === 'warning' ? '▼ Below min circ' : `${fmtNum(bal)} bbl book`)),
        h('button', {
          class: 'btn xs primary',
          title: `Open Charybdis Blending Studio with Shore Tank ${t.id}`,
          onclick: () => onBlendTank?.(t),
        }, 'Blend ↗'))));
}

// ---------------------------------------------------------------- Surface 1: Interactive SVG Sulfur-vs-Viscosity Quality Map

export function renderQualityMapSvg({ tanks = [], blends = [], profile = null, onSelectTank, onSelectBlend }) {
  const W = 540, H = 260;
  const padL = 48, padR = 18, padT = 16, padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const env = profile?.envelope || {};

  const tankPts = (tanks || [])
    .filter((t) => t.coa?.sulfur != null && t.coa?.visc50 != null && t.coa.visc50 > 0)
    .map((t) => ({
      t,
      s: Number(t.coa.sulfur),
      v: Number(t.coa.visc50),
      r: clamp(5.5 + Math.sqrt(Math.max(0, t.pumpable_bbl || 0) / 65000) * 7.5, 5.5, 13),
    }));

  const blendPts = (blends || [])
    .filter((b) => b.status !== 'archived' && b.headline?.sulfur != null && b.headline?.visc50 != null && b.headline.visc50 > 0)
    .map((b) => {
      const st = profile?.code && b.spec_profile !== profile.code
        ? evaluateAgainstEnvelope(b.headline, env)
        : (b.evaluation?.status || evaluateAgainstEnvelope(b.headline, env));
      return {
        b,
        s: Number(b.headline.sulfur),
        v: Number(b.headline.visc50),
        st,
      };
    });

  const allS = [
    ...tankPts.map((p) => p.s),
    ...blendPts.map((p) => p.s),
    env.sulfur_max || 0.5,
  ];
  const sMaxRaw = Math.max(0.8, ...allS) * 1.18;
  const sMax = sMaxRaw <= 1.0 ? 1.0 : (sMaxRaw <= 1.5 ? 1.5 : (sMaxRaw <= 2.2 ? 2.2 : Math.ceil(sMaxRaw * 2) / 2));

  const allV = [
    ...tankPts.map((p) => p.v),
    ...blendPts.map((p) => p.v),
    env.visc50_max || 380,
    env.visc50_min || 4,
  ];
  const vMin = Math.min(2.0, Math.max(1.0, Math.min(...allV) * 0.75));
  const vMax = Math.max(650, Math.max(...allV) * 1.28);
  const logMin = Math.log10(vMin);
  const logMax = Math.log10(vMax);

  const xOf = (s) => padL + (clamp(s, 0, sMax) / sMax) * plotW;
  const yOf = (v) => {
    const lv = Math.log10(clamp(v, vMin, vMax));
    return padT + plotH - ((lv - logMin) / (logMax - logMin || 1)) * plotH;
  };

  // Grid ticks
  const sStep = sMax <= 1.0 ? 0.2 : (sMax <= 2.2 ? 0.5 : 0.5);
  const xGrid = [];
  for (let s = 0; s <= sMax + 1e-6; s += sStep) {
    const x = xOf(s);
    xGrid.push(
      svg('line', { x1: x, y1: padT, x2: x, y2: padT + plotH, stroke: '#e2e8f0', 'stroke-width': 1 }),
      svg('text', { x, y: padT + plotH + 13, 'text-anchor': 'middle', fill: '#64748b', 'font-size': '10' }, `${s.toFixed(sStep < 0.5 ? 1 : 1)}%`),
    );
  }

  const vTicks = [2, 5, 10, 30, 100, 380, 600].filter((v) => v >= vMin * 0.95 && v <= vMax * 1.05);
  const yGrid = vTicks.map((v) => {
    const y = yOf(v);
    return [
      svg('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#e2e8f0', 'stroke-width': 1 }),
      svg('text', { x: padL - 6, y: y + 3.5, 'text-anchor': 'end', fill: '#64748b', 'font-size': '10' }, String(v)),
    ];
  });

  // Shaded Spec Envelope (Guard Band + On-Spec Box)
  const envelopeShapes = [];
  if (env.sulfur_max != null || env.visc50_max != null || env.visc50_min != null) {
    const sHi = env.sulfur_max ?? sMax;
    const sGuard = env.sulfur_guard_max ?? sHi;
    const vLo = env.visc50_min ?? vMin;
    const vHi = env.visc50_max ?? vMax;
    const vGuardLo = env.visc50_guard_min ?? vLo;
    const vGuardHi = env.visc50_guard_max ?? vHi;

    const bxX = xOf(0);
    const bxW = Math.max(0, xOf(sHi) - bxX);
    const bxY = yOf(vHi);
    const bxH = Math.max(0, yOf(vLo) - bxY);

    // Outer guard-band box
    envelopeShapes.push(
      svg('rect', {
        x: bxX,
        y: bxY,
        width: bxW,
        height: bxH,
        fill: 'rgba(251, 191, 36, 0.14)',
        stroke: '#d97706',
        'stroke-width': 1.3,
        'stroke-dasharray': '4 3',
        rx: 2,
      }),
    );

    // Inner safe on-spec box
    const gxW = Math.max(0, xOf(sGuard) - bxX);
    const gxY = yOf(vGuardHi);
    const gxH = Math.max(0, yOf(vGuardLo) - gxY);
    envelopeShapes.push(
      svg('rect', {
        x: bxX,
        y: gxY,
        width: gxW,
        height: gxH,
        fill: 'rgba(22, 163, 74, 0.13)',
        stroke: '#16a34a',
        'stroke-width': 1.5,
        rx: 2,
      }),
      svg('text', {
        x: bxX + 6,
        y: Math.max(padT + 12, bxY + 13),
        fill: '#15803d',
        'font-size': '10',
        'font-weight': '700',
      }, `✓ ${profile?.short_name || 'Spec'} Window`),
    );

    if (env.sulfur_max != null && env.sulfur_max <= sMax) {
      envelopeShapes.push(svg('text', {
        x: xOf(env.sulfur_max) + 3,
        y: padT + 11,
        fill: '#b45309',
        'font-size': '9.5',
        'font-weight': '700',
      }, `S ≤ ${env.sulfur_max}%`));
    }
  }

  // Shore Tank circle markers
  const placedLabels = [];
  const placeLabelOffset = (cx, cy, r) => {
    const candidates = [
      { dx: r + 4, dy: 3, anchor: 'start' },
      { dx: 0, dy: -(r + 5), anchor: 'middle' },
      { dx: -(r + 4), dy: 3, anchor: 'end' },
      { dx: 0, dy: r + 11, anchor: 'middle' },
    ];
    for (const cand of candidates) {
      const lx = cx + cand.dx;
      const ly = cy + cand.dy;
      if (lx < padL + 8 || lx > W - padR - 24 || ly < padT + 9 || ly > padT + plotH - 3) continue;
      const clash = placedLabels.some((p) => Math.abs(p.x - lx) < 34 && Math.abs(p.y - ly) < 12);
      if (!clash) {
        placedLabels.push({ x: lx, y: ly });
        return cand;
      }
    }
    const fb = cx > W - 90 ? { dx: -(r + 4), dy: 3, anchor: 'end' } : { dx: r + 4, dy: 3, anchor: 'start' };
    placedLabels.push({ x: cx + fb.dx, y: cy + fb.dy });
    return fb;
  };

  const tankNodes = tankPts.map(({ t, s, v, r }) => {
    const cx = xOf(s);
    const cy = yOf(v);
    const off = placeLabelOffset(cx, cy, r);
    const g = svg('g', { style: 'cursor:pointer' },
      svg('title', {},
        `Shore Tank ${t.id} (${t.grade})\nPumpable: ${fmtNum(t.pumpable_bbl)} bbl\nSulfur: ${s.toFixed(3)} wt% · Visc 50°C: ${fmtNum(v, 1)} cSt · API: ${t.coa?.api ?? '—'}°\nClick to blend Tank ${t.id} in Charybdis App ↗`),
      svg('circle', {
        cx,
        cy,
        r,
        fill: gradeMarkerColor(t.grade),
        'fill-opacity': '0.84',
        stroke: '#ffffff',
        'stroke-width': 1.8,
      }),
      svg('text', {
        x: cx + off.dx,
        y: cy + off.dy,
        'text-anchor': off.anchor,
        fill: '#0f172a',
        'font-size': '10.5',
        'font-weight': '700',
      }, t.id));
    g.addEventListener('click', () => onSelectTank?.(t));
    return g;
  });

  // Saved Blend diamond markers (◆)
  const blendNodes = blendPts.map(({ b, s, v, st }) => {
    const cx = xOf(s);
    const cy = yOf(v);
    const d = 7;
    const fill = statusColor(st);
    const shortCode = (b.blend_code || '').replace(/^BLD-\d+-/, 'B-');
    const off = placeLabelOffset(cx, cy, d);
    const g = svg('g', { style: 'cursor:pointer' },
      svg('title', {},
        `${b.blend_code} · ${b.name} (${b.status})\nVolume: ${b.status === 'template' ? '100% Template' : `${fmtNum(b.total_bbl)} bbl`}\nSulfur: ${s.toFixed(3)} wt% · Visc 50°C: ${fmtNum(v, 1)} cSt\nSpec Verdict: ${st.toUpperCase()} (${profile?.short_name || b.spec_profile})\nClick to open in Charybdis App ↗`),
      svg('polygon', {
        points: `${cx},${cy - d} ${cx + d},${cy} ${cx},${cy + d} ${cx - d},${cy}`,
        fill,
        stroke: '#ffffff',
        'stroke-width': 1.8,
      }),
      svg('text', {
        x: cx + off.dx,
        y: cy + off.dy,
        'text-anchor': off.anchor,
        fill,
        'font-size': '10',
        'font-weight': '800',
      }, shortCode || b.name.slice(0, 10)));
    g.addEventListener('click', () => onSelectBlend?.(b));
    return g;
  });

  return svg('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chy-qmap-svg' },
    svg('rect', { x: padL, y: padT, width: plotW, height: plotH, fill: '#f8fafc', stroke: '#cbd5e1', 'stroke-width': 1 }),
    xGrid,
    yGrid,
    envelopeShapes,
    tankNodes,
    blendNodes,
    svg('text', { x: padL + plotW / 2, y: H - 5, 'text-anchor': 'middle', fill: '#475569', 'font-size': '10.5', 'font-weight': '700' },
      'Sulfur (wt%)'),
    svg('text', {
      x: 13,
      y: padT + plotH / 2,
      'text-anchor': 'middle',
      fill: '#475569',
      'font-size': '10.5',
      'font-weight': '700',
      transform: `rotate(-90 13 ${padT + plotH / 2})`,
    }, 'Visc @ 50°C (cSt, log)'));
}

// ---------------------------------------------------------------- Surface 2: Interactive SVG Blend Flow Schematic

export function renderBlendFlowSvg({ draft, evalRes, onClickStream }) {
  const W = 1120, H = 132;
  const comps = evalRes?.components?.length ? evalRes.components : (draft.components || []);
  const active = comps
    .map((c, idx) => ({ c, idx }))
    .filter(({ c }) => (c.volume_bbl || 0) > 0 || (c.input_qty || 0) > 0);

  const hl = evalRes?.headline || {};
  const hyd = evalRes?.hydraulics || null;
  const overFill = (hyd?.over_gross_bbl || 0) > 0;
  const pipeColor = overFill ? '#dc2626' : '#0284c7';
  const totBbl = evalRes?.total_bbl ?? active.reduce((s, { c }) => s + (c.volume_bbl || 0), 0);
  const totMt = evalRes?.total_mt ?? 0;
  const tgtBbl = draft.target_total_bbl && draft.target_total_bbl > 0 ? Number(draft.target_total_bbl) : null;
  const remBbl = tgtBbl != null ? Math.round(tgtBbl - totBbl) : null;

  // Left stream nodes & Bezier pipes
  const visible = active.slice(0, 6);
  const nVis = Math.max(1, visible.length);
  const slotH = (H - 12) / nVis;
  const boxH = Math.min(23, Math.max(16, slotH - 3));

  const streamNodes = [];
  const pipes = [];
  const manifoldX = 446, manifoldW = 248, manifoldY = 10, manifoldH = H - 20;
  const manifoldMidY = manifoldY + manifoldH / 2;

  if (!visible.length) {
    streamNodes.push(
      svg('rect', { x: 14, y: 43, width: 290, height: 44, rx: 8, fill: '#f1f5f9', stroke: '#cbd5e1', 'stroke-dasharray': '4 3' }),
      svg('text', { x: 159, y: 69, 'text-anchor': 'middle', fill: '#64748b', 'font-size': '12', 'font-weight': '600' },
        'Click a Shore Tank chip below to add streams'),
    );
  } else {
    visible.forEach(({ c, idx }, vIdx) => {
      const cy = 6 + slotH * (vIdx + 0.5);
      const y0 = cy - boxH / 2;
      const color = streamColor(c, idx);
      const pct = c.vol_pct != null ? c.vol_pct : (totBbl > 0 ? (100 * (c.volume_bbl || 0)) / totBbl : 0);
      const kb = ((c.volume_bbl || 0) / 1000).toFixed(1);
      const strokeW = clamp(2 + (pct / 100) * 14, 2, 14);
      const portY = manifoldY + 14 + ((manifoldH - 28) * (vIdx + 0.5)) / nVis;

      pipes.push(
        svg('path', {
          d: `M 314,${cy.toFixed(1)} C 378,${cy.toFixed(1)} 384,${portY.toFixed(1)} ${manifoldX},${portY.toFixed(1)}`,
          fill: 'none',
          stroke: color,
          'stroke-width': strokeW.toFixed(1),
          'stroke-opacity': '0.72',
          'stroke-linecap': 'round',
        }),
      );

      const srcShort = c.source_kind === 'COUNTERPARTY_AVG' ? 'AVG' : (c.source_kind === 'ADHOC' ? 'SPOT' : c.source_kind);
      const lbl = String(c.label || srcShort);
      const truncLbl = lbl.length > 22 ? `${lbl.slice(0, 21)}…` : lbl;

      const node = svg('g', { style: 'cursor:pointer' },
        svg('title', {}, `${lbl}\n${fmtNum(c.volume_bbl)} bbl (${pct.toFixed(1)}% vol)\nClick to edit stream specs`),
        svg('rect', { x: 12, y: y0, width: 302, height: boxH, rx: 5, fill: '#ffffff', stroke: '#cbd5e1', 'stroke-width': 1 }),
        svg('rect', { x: 12, y: y0, width: 6, height: boxH, rx: 3, fill: color }),
        svg('rect', { x: 24, y: cy - 7, width: 42, height: 14, rx: 3, fill: '#f1f5f9' }),
        svg('text', { x: 45, y: cy + 3.5, 'text-anchor': 'middle', fill: '#334155', 'font-size': '9', 'font-weight': '800' }, srcShort),
        svg('text', { x: 72, y: cy + 4, fill: '#0f172a', 'font-size': '11.5', 'font-weight': '700' }, truncLbl),
        svg('text', { x: 306, y: cy + 4, 'text-anchor': 'end', fill: '#334155', 'font-size': '11', 'font-weight': '700' },
          `${kb}kb · ${pct.toFixed(0)}%`));
      node.addEventListener('click', () => onClickStream?.(idx));
      streamNodes.push(node);
    });
  }

  // Central Charybdis Manifold
  const manifoldGroup = svg('g', {},
    svg('rect', {
      x: manifoldX,
      y: manifoldY,
      width: manifoldW,
      height: manifoldH,
      rx: 10,
      fill: '#0f172a',
      stroke: pipeColor,
      'stroke-width': 2.2,
    }),
    svg('text', { x: manifoldX + 12, y: manifoldY + 17, fill: '#93c5fd', 'font-size': '10', 'font-weight': '800', 'letter-spacing': '0.5' },
      '◎ CHARYBDIS MANIFOLD'),
    svg('text', { x: manifoldX + manifoldW - 12, y: manifoldY + 17, 'text-anchor': 'end', fill: '#cbd5e1', 'font-size': '9.5', 'font-weight': '700' },
      `${active.length} stream${active.length === 1 ? '' : 's'}`),
    svg('text', { x: manifoldX + 12, y: manifoldY + 38, fill: '#ffffff', 'font-size': '15', 'font-weight': '800' },
      tgtBbl != null ? `${fmtNum(totBbl)} / ${fmtNum(tgtBbl)} bbl` : `${fmtNum(totBbl)} bbl`),
    svg('text', { x: manifoldX + manifoldW - 12, y: manifoldY + 38, 'text-anchor': 'end', fill: '#94a3b8', 'font-size': '11', 'font-weight': '600' },
      `${fmtNum(totMt, 1)} mt`),
    // Metric chips inside manifold
    svg('rect', { x: manifoldX + 12, y: manifoldY + 46, width: 108, height: 28, rx: 5, fill: '#1e293b' }),
    svg('text', { x: manifoldX + 18, y: manifoldY + 57, fill: '#94a3b8', 'font-size': '8.5', 'font-weight': '700' },
      draft.model_config?.visc_basis === 'linear' ? 'LINEAR VISC' : (draft.model_config?.visc_basis === 'mass' ? 'ASTM D7152' : 'REFUTAS VISC')),
    svg('text', { x: manifoldX + 18, y: manifoldY + 69, fill: '#f8fafc', 'font-size': '11', 'font-weight': '800' },
      hl.visc50 != null ? `${fmtNum(hl.visc50, 1)} cSt` : '—'),

    svg('rect', { x: manifoldX + 126, y: manifoldY + 46, width: 110, height: 28, rx: 5, fill: '#1e293b' }),
    svg('text', { x: manifoldX + 132, y: manifoldY + 57, fill: '#94a3b8', 'font-size': '8.5', 'font-weight': '700' }, 'SULFUR'),
    svg('text', { x: manifoldX + 132, y: manifoldY + 69, fill: '#f8fafc', 'font-size': '11', 'font-weight': '800' },
      hl.sulfur != null ? `${hl.sulfur.toFixed(3)} wt%` : '—'),

    svg('rect', { x: manifoldX + 12, y: manifoldY + 79, width: 108, height: 24, rx: 5, fill: '#1e293b' }),
    svg('text', { x: manifoldX + 18, y: manifoldY + 95, fill: '#e2e8f0', 'font-size': '10.5', 'font-weight': '700' },
      `API ${hl.api != null ? `${hl.api.toFixed(2)}°` : '—'}`),

    svg('rect', { x: manifoldX + 126, y: manifoldY + 79, width: 110, height: 24, rx: 5, fill: '#1e293b' }),
    svg('text', { x: manifoldX + 132, y: manifoldY + 95, fill: '#e2e8f0', 'font-size': '10.5', 'font-weight': '700' },
      `Flash ${hl.flash_f != null ? `${hl.flash_f.toFixed(0)} °F` : '—'}`));

  // Discharge pipe from Manifold to Destination
  const outPipe = svg('g', {},
    svg('line', {
      x1: manifoldX + manifoldW,
      y1: manifoldMidY,
      x2: 786,
      y2: manifoldMidY,
      stroke: pipeColor,
      'stroke-width': 8,
      'stroke-linecap': 'round',
      'stroke-opacity': '0.82',
    }),
    svg('polygon', {
      points: `782,${manifoldMidY - 6} 794,${manifoldMidY} 782,${manifoldMidY + 6}`,
      fill: pipeColor,
    }));

  // Right Destination: Cutaway Receiving Shore Tank Cylinder OR Outbound Cargo Parcel Card
  let destGroup;
  if (draft.blend_mode === 'in_tank' && hyd) {
    const cylX = 800, cylY = 10, cylW = 70, cylH = H - 20;
    const gross = Math.max(1, hyd.gross_safe_fill || 100000);
    const heelBbl = Math.max(0, (hyd.final_tank_bbl || 0) - (hyd.transferred_in_bbl || 0));
    const heelH = clamp((heelBbl / gross) * cylH, 0, cylH);
    const xferH = clamp(((hyd.transferred_in_bbl || 0) / gross) * cylH, 0, Math.max(0, cylH - heelH));
    const minY = cylY + cylH - clamp(((hyd.min_circ || 0) / gross) * cylH, 0, cylH);
    const critY = cylY + cylH - clamp(((hyd.critical_heel || 0) / gross) * cylH, 0, cylH);
    const netY = hyd.net_safe_fill ? cylY + cylH - clamp((hyd.net_safe_fill / gross) * cylH, 0, cylH) : cylY + 6;
    const over = (hyd.over_gross_bbl || 0) > 0;

    destGroup = svg('g', {},
      svg('rect', { x: cylX, y: cylY, width: cylW, height: cylH, rx: 7, fill: '#f1f5f9', stroke: over ? '#dc2626' : '#64748b', 'stroke-width': 1.8 }),
      heelH > 0.5
        ? svg('rect', {
            x: cylX + 1.5,
            y: cylY + cylH - heelH,
            width: cylW - 3,
            height: heelH,
            fill: '#64748b',
            'fill-opacity': '0.75',
          })
        : null,
      xferH > 0.5
        ? svg('rect', {
            x: cylX + 1.5,
            y: cylY + cylH - heelH - xferH,
            width: cylW - 3,
            height: xferH,
            fill: over ? '#dc2626' : '#0284c7',
            'fill-opacity': '0.82',
          })
        : null,
      svg('line', { x1: cylX, y1: netY, x2: cylX + cylW, y2: netY, stroke: '#0f766e', 'stroke-width': 1.2, 'stroke-dasharray': '3 2' }),
      svg('line', { x1: cylX, y1: minY, x2: cylX + cylW, y2: minY, stroke: '#334155', 'stroke-width': 1.4, 'stroke-dasharray': '4 2' }),
      (hyd.critical_heel || 0) > 0
        ? svg('line', { x1: cylX, y1: critY, x2: cylX + cylW, y2: critY, stroke: '#ea580c', 'stroke-width': 1.6 })
        : null,
      svg('text', { x: cylX + cylW / 2, y: cylY + 14, 'text-anchor': 'middle', fill: '#0f172a', 'font-size': '10.5', 'font-weight': '800' },
        `${hyd.fill_pct ?? 0}%`),

      svg('text', { x: 882, y: 24, fill: '#0f172a', 'font-size': '13', 'font-weight': '800' },
        `Tank ${hyd.receiving_tank_id} Cutaway`),
      svg('text', { x: 882, y: 42, fill: '#475569', 'font-size': '11' },
        `Heel ${fmtNum(heelBbl)} + In ${fmtNum(hyd.transferred_in_bbl)} bbl`),
      svg('text', { x: 882, y: 60, fill: '#0f172a', 'font-size': '11.5', 'font-weight': '700' },
        `Final: ${fmtNum(hyd.final_tank_bbl)} / ${fmtNum(hyd.gross_safe_fill)} bbl`),
      svg('text', { x: 882, y: 79, fill: over ? '#dc2626' : '#15803d', 'font-size': '11', 'font-weight': '700' },
        over ? `▲ OVER SAFE FILL +${fmtNum(hyd.over_gross_bbl)} bbl` : `Ullage Left: ${fmtNum(hyd.ullage_remaining_bbl)} bbl`),
      svg('text', { x: 882, y: 98, fill: '#64748b', 'font-size': '10.5' },
        `Crit Heel ${fmtNum(hyd.critical_heel || 0)} · Circ ${fmtNum(hyd.min_circ)}${hyd.est_fill_hours != null ? ` · ~${hyd.est_fill_hours}h` : ''}`));
  } else {
    const modeTitles = {
      in_tank: '🛢 In-Tank Batch (Select Tank)',
      inline_out: '🚢 Outbound Cargo / Parcel',
      floating: '⚓ Floating / B2B Parcel',
      what_if: '🧪 What-If Lab Study',
    };
    const econ = evalRes?.economics;
    const volStatusTxt = tgtBbl != null
      ? (Math.abs(remBbl) <= 50
          ? `✓ Target ${fmtNum(tgtBbl)} bbl matched`
          : (remBbl > 0
              ? `${fmtNum(remBbl)} bbl remaining to target`
              : `+${fmtNum(Math.abs(remBbl))} bbl above target`))
      : `${fmtNum(totBbl)} bbl (${fmtNum(totMt, 1)} mt)`;
    const volStatusColor = tgtBbl != null
      ? (Math.abs(remBbl) <= 50 ? '#15803d' : (remBbl > 0 ? '#0369a1' : '#b45309'))
      : '#0f172a';

    destGroup = svg('g', {},
      svg('rect', { x: 798, y: 10, width: 308, height: H - 20, rx: 10, fill: '#f8fafc', stroke: '#94a3b8', 'stroke-width': 1.5 }),
      svg('text', { x: 812, y: 30, fill: '#0f172a', 'font-size': '12.5', 'font-weight': '800' },
        modeTitles[draft.blend_mode] || 'Outbound Cargo / Parcel'),
      svg('text', { x: 812, y: 49, fill: volStatusColor, 'font-size': '11.5', 'font-weight': '800' },
        volStatusTxt),
      svg('text', { x: 812, y: 68, fill: '#0f172a', 'font-size': '11', 'font-weight': '700' },
        `${draft.target_grade || 'LSFO'} · ${draft.location || 'BOSTCO'} · ${fmtDate(draft.target_date, true) || 'Today'}`),
      svg('text', { x: 812, y: 87, fill: '#475569', 'font-size': '11' },
        `Al+Si ${hl.alsi ?? '—'} ppm · CCAI ${hl.ccai != null ? Math.round(hl.ccai) : '—'} · Pour ${hl.pour_f != null ? `${hl.pour_f.toFixed(0)}°F` : '—'}`),
      svg('text', { x: 812, y: 106, fill: econ?.margin_per_bbl != null && econ.margin_per_bbl < 0 ? '#dc2626' : '#0f766e', 'font-size': '11', 'font-weight': '700' },
        econ?.avg_cost_per_bbl != null
          ? `Cost $${econ.avg_cost_per_bbl.toFixed(2)}/bbl${econ.margin_per_bbl != null ? ` · Margin ${econ.margin_per_bbl >= 0 ? '+' : '−'}$${Math.abs(econ.margin_per_bbl).toFixed(2)}/bbl` : ''}`
          : (hl.shrinkage_pct ? `Net after ${hl.shrinkage_pct}% shrinkage (−${fmtNum(hl.shrinkage_bbl, 1)} bbl)` : `SG ${hl.sg != null ? hl.sg.toFixed(4) : '—'} · ${hl.density != null ? `${hl.density} kg/m³` : '—'}`)));
  }

  return svg('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chy-flow-svg' },
    pipes,
    streamNodes,
    manifoldGroup,
    outPipe,
    destGroup);
}

// ---------------------------------------------------------------- Surface 2: Interactive Sensitivity Sweep Chart

export function renderSensitivitySweepPanel({
  sweep,
  components = [],
  profile = null,
  metric = 'visc50',
  compA = 0,
  compB = 1,
  onChangePair,
  onChangeMetric,
  onApplyPoint,
  optionsHelper,
}) {
  if (!sweep || !sweep.points?.length || components.length < 2) {
    return null;
  }

  const metricMeta = {
    visc50: { short: 'Visc 50°C', label: 'Viscosity @ 50°C (cSt)', unit: 'cSt', dp: 1 },
    sulfur: { short: 'Sulfur', label: 'Sulfur (wt%)', unit: 'wt%', dp: 3 },
    api: { short: 'API', label: 'API Gravity (°API)', unit: '°API', dp: 2 },
    flash_f: { short: 'Flash', label: 'Flash Point (°F)', unit: '°F', dp: 1 },
    pour_f: { short: 'Pour', label: 'Pour Point (°F)', unit: '°F', dp: 1 },
    cost_per_bbl: { short: '$/bbl', label: 'Blend Cost ($/bbl)', unit: '$/bbl', dp: 2 },
  };
  const mInfo = metricMeta[metric] || metricMeta.visc50;
  const streamOpts = components.map((c, i) => [String(i), `${i + 1}. ${c.label || c.source_kind}`]);

  const controls = h('div', { class: 'chy-chart-controls' },
    h('span', { class: 'bar-label' }, 'Sweep Pair'),
    h('select', {
      onchange: (e) => {
        const nextA = Number(e.target.value);
        const nextB = nextA === compB ? (nextA === 0 ? 1 : 0) : compB;
        onChangePair?.(nextA, nextB);
      },
    }, optionsHelper(streamOpts, String(compA))),
    h('span', { class: 'muted' }, '↔'),
    h('select', {
      onchange: (e) => {
        const nextB = Number(e.target.value);
        const nextA = nextB === compA ? (nextB === 0 ? 1 : 0) : compA;
        onChangePair?.(nextA, nextB);
      },
    }, optionsHelper(streamOpts, String(compB))));

  const metricTabs = h('div', { class: 'chy-chart-tabs' },
    Object.entries(metricMeta).map(([k, meta]) => h('button', {
      class: `chy-prop-pill ${metric === k ? 'active' : ''}`,
      onclick: () => onChangeMetric?.(k),
    }, meta.short)));

  const pts = sweep.points.filter((p) => p[metric] != null);
  if (pts.length < 2) {
    return h('div', { class: 'panel' },
      h('h3', {}, 'Mixing-Ratio Sensitivity Sweep'),
      controls,
      metricTabs,
      h('div', { class: 'empty small' }, `Selected streams do not report ${mInfo.label}.`));
  }

  // Extract active spec min/max limits for the chosen metric
  const env = profile?.envelope || {};
  let specLo = null;
  let specHi = null;
  if (metric === 'visc50') { specLo = env.visc50_min; specHi = env.visc50_max; }
  else if (metric === 'sulfur') { specHi = env.sulfur_max; }
  else if (metric === 'api') { specLo = env.api_min; specHi = env.api_max; }
  else if (metric === 'flash_f') { specLo = env.flash_min_f; }
  else if (metric === 'pour_f') { specHi = env.pour_max_f; }

  const W = 540, H = 212, padL = 50, padR = 18, padT = 16, padB = 28;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const yVals = pts.map((p) => p[metric]);
  if (metric === 'visc50') {
    pts.forEach((p) => { if (p.visc50_linear != null) yVals.push(p.visc50_linear); });
  }
  const dataMin = Math.min(...yVals);
  const dataMax = Math.max(...yVals);
  const dataSpan = Math.max(dataMax - dataMin, Math.abs(dataMax) * 0.12, 1e-3);

  // Include spec min/max in Y-axis range whenever reasonably near the curve so horizontal limit lines are visible
  if (specLo != null && specLo >= dataMin - dataSpan * 2.2 && specLo <= dataMax + dataSpan * 2.2) {
    yVals.push(specLo);
  }
  if (specHi != null && specHi >= dataMin - dataSpan * 2.2 && specHi <= dataMax + dataSpan * 2.2) {
    yVals.push(specHi);
  }

  let yMin = Math.min(...yVals);
  let yMax = Math.max(...yVals);
  const span = yMax - yMin || Math.max(1, Math.abs(yMax) * 0.1);
  yMin = Math.max(metric === 'pour_f' || metric === 'api' ? -50 : 0, yMin - span * 0.14);
  yMax += span * 0.14;

  const xOf = (pct) => padL + (pct / 100) * plotW;
  const yOf = (val) => padT + plotH - ((val - yMin) / (yMax - yMin || 1)) * plotH;

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((f) => {
    const v = yMin + f * (yMax - yMin);
    const y = yOf(v);
    return [
      svg('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#e2e8f0', 'stroke-width': 1 }),
      svg('text', { x: padL - 6, y: y + 3.5, 'text-anchor': 'end', fill: '#64748b', 'font-size': '10' },
        fmtNum(v, mInfo.dp === 3 ? 2 : mInfo.dp)),
    ];
  });

  // Horizontal Spec Min / Max Limit Lines
  const limitLines = [];
  if (specHi != null) {
    if (specHi >= yMin && specHi <= yMax) {
      const y = yOf(specHi);
      limitLines.push(
        svg('rect', { x: padL, y: padT, width: plotW, height: Math.max(0, y - padT), fill: 'rgba(220, 38, 38, 0.05)' }),
        svg('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#dc2626', 'stroke-width': 1.5, 'stroke-dasharray': '5 3' }),
        svg('text', { x: W - padR - 4, y: Math.max(padT + 10, y - 4), 'text-anchor': 'end', fill: '#dc2626', 'font-size': '10', 'font-weight': '700' },
          `Spec Max ≤ ${specHi} ${mInfo.unit}`),
      );
    } else if (specHi > yMax) {
      limitLines.push(
        svg('text', { x: W - padR - 4, y: padT + 11, 'text-anchor': 'end', fill: '#15803d', 'font-size': '9.5', 'font-weight': '700' },
          `✓ Spec Max ≤ ${specHi} ${mInfo.unit} ↑`),
      );
    }
  }
  if (specLo != null) {
    if (specLo >= yMin && specLo <= yMax) {
      const y = yOf(specLo);
      limitLines.push(
        svg('rect', { x: padL, y, width: plotW, height: Math.max(0, padT + plotH - y), fill: 'rgba(220, 38, 38, 0.05)' }),
        svg('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#dc2626', 'stroke-width': 1.5, 'stroke-dasharray': '5 3' }),
        svg('text', { x: W - padR - 4, y: Math.min(padT + plotH - 4, y + 11), 'text-anchor': 'end', fill: '#dc2626', 'font-size': '10', 'font-weight': '700' },
          `Spec Min ≥ ${specLo} ${mInfo.unit}`),
      );
    } else if (specLo < yMin) {
      limitLines.push(
        svg('text', { x: W - padR - 4, y: padT + plotH - 5, 'text-anchor': 'end', fill: '#15803d', 'font-size': '9.5', 'font-weight': '700' },
          `✓ Spec Min ≥ ${specLo} ${mInfo.unit} ↓`),
      );
    }
  }

  const mainPath = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.pct_a).toFixed(1)},${yOf(p[metric]).toFixed(1)}`).join(' ');
  const linPath = metric === 'visc50'
    ? pts.filter((p) => p.visc50_linear != null).map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.pct_a).toFixed(1)},${yOf(p.visc50_linear).toFixed(1)}`).join(' ')
    : null;

  const curX = xOf(clamp(sweep.current_pct_a ?? 50, 0, 100));
  const xTicks = [0, 25, 50, 75, 100].map((pct) => svg('text', {
    x: xOf(pct), y: H - 7, 'text-anchor': 'middle', fill: '#64748b', 'font-size': '10',
  }, `${pct}%`));

  const dots = pts.map((p) => {
    const color = statusColor(p.status);
    const c = svg('circle', {
      cx: xOf(p.pct_a),
      cy: yOf(p[metric]),
      r: 3.8,
      fill: color,
      stroke: '#fff',
      'stroke-width': 1.2,
      style: 'cursor:pointer',
    }, svg('title', {},
      `${p.pct_a}% ${sweep.label_a} (${fmtNum(p.vol_a_bbl)} bbl) + ${(100 - p.pct_a).toFixed(0)}% ${sweep.label_b} (${fmtNum(p.vol_b_bbl)} bbl)\n${mInfo.short}: ${fmtNum(p[metric], mInfo.dp)} ${mInfo.unit} · Overall: ${p.status.toUpperCase()}\nClick to apply this mixing ratio`));
    c.addEventListener('click', (ev) => {
      ev.stopPropagation();
      onApplyPoint?.(p);
    });
    return c;
  });

  const hoverLine = svg('line', {
    x1: padL, y1: padT, x2: padL, y2: padT + plotH,
    stroke: '#64748b', 'stroke-width': 1, 'stroke-dasharray': '2 2', visibility: 'hidden',
  });
  const hoverLabel = svg('text', {
    x: padL + 6, y: padT + 12,
    fill: '#0f172a', 'font-size': '10', 'font-weight': '700', visibility: 'hidden',
  }, '');

  const chartSvg = svg('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chy-svg', style: 'cursor:crosshair' },
    svg('rect', { x: padL, y: padT, width: plotW, height: plotH, fill: '#ffffff' }),
    gridLines,
    limitLines,
    xTicks,
    linPath
      ? svg('path', { d: linPath, fill: 'none', stroke: '#94a3b8', 'stroke-width': 1.6, 'stroke-dasharray': '4 3' })
      : null,
    svg('path', { d: mainPath, fill: 'none', stroke: '#2563eb', 'stroke-width': 2.4 }),
    svg('line', { x1: curX, y1: padT, x2: curX, y2: padT + plotH, stroke: '#0f172a', 'stroke-width': 1.4, 'stroke-dasharray': '3 2' }),
    hoverLine,
    hoverLabel,
    dots);

  const poolBbl = Math.max(1, (pts[0]?.vol_a_bbl || 0) + (pts[0]?.vol_b_bbl || 0));
  const interpAtPct = (pct) => {
    const clamped = clamp(pct, 0, 100);
    let lo = pts[0];
    let hi = pts[pts.length - 1];
    for (let i = 0; i < pts.length - 1; i += 1) {
      if (clamped >= pts[i].pct_a && clamped <= pts[i + 1].pct_a) {
        lo = pts[i];
        hi = pts[i + 1];
        break;
      }
    }
    const spanPct = (hi.pct_a - lo.pct_a) || 1;
    const t = clamp((clamped - lo.pct_a) / spanPct, 0, 1);
    const val = lo[metric] + t * (hi[metric] - lo[metric]);
    return {
      pct_a: Math.round(clamped * 10) / 10,
      vol_a_bbl: Math.round(poolBbl * (clamped / 100)),
      vol_b_bbl: Math.round(poolBbl * (1 - clamped / 100)),
      [metric]: val,
    };
  };

  chartSvg.addEventListener('mousemove', (ev) => {
    const rect = chartSvg.getBoundingClientRect();
    if (!rect.width) return;
    const svgX = ((ev.clientX - rect.left) / rect.width) * W;
    if (svgX < padL || svgX > W - padR) {
      hoverLine.setAttribute('visibility', 'hidden');
      hoverLabel.setAttribute('visibility', 'hidden');
      return;
    }
    const pct = clamp(((svgX - padL) / plotW) * 100, 0, 100);
    const est = interpAtPct(pct);
    hoverLine.setAttribute('x1', svgX.toFixed(1));
    hoverLine.setAttribute('x2', svgX.toFixed(1));
    hoverLine.setAttribute('visibility', 'visible');
    const anchorEnd = svgX > padL + plotW * 0.62;
    hoverLabel.setAttribute('x', (anchorEnd ? svgX - 6 : svgX + 6).toFixed(1));
    hoverLabel.setAttribute('text-anchor', anchorEnd ? 'end' : 'start');
    hoverLabel.textContent = `${est.pct_a.toFixed(1)}% A (${fmtNum(est.vol_a_bbl)} bbl) → ${fmtNum(est[metric], mInfo.dp)} ${mInfo.unit}`;
    hoverLabel.setAttribute('visibility', 'visible');
  });
  chartSvg.addEventListener('mouseleave', () => {
    hoverLine.setAttribute('visibility', 'hidden');
    hoverLabel.setAttribute('visibility', 'hidden');
  });

  // Clicking anywhere on the plot sets exact continuous mixing ratio (0.1% precision) at pool volume
  chartSvg.addEventListener('click', (ev) => {
    const rect = chartSvg.getBoundingClientRect();
    if (!rect.width) return;
    const svgX = ((ev.clientX - rect.left) / rect.width) * W;
    if (svgX < padL || svgX > W - padR) return;
    const targetPct = clamp(((svgX - padL) / plotW) * 100, 0, 100);
    onApplyPoint?.(interpAtPct(targetPct));
  });

  return h('div', { class: 'panel' },
    h('h3', {},
      'Mixing-Ratio Sensitivity Sweep',
      h('span', { class: 'small muted' }, 'hover or click anywhere on curve to pick exact split')),
    controls,
    metricTabs,
    h('div', { class: 'chy-chart-wrap' }, chartSvg),
    h('div', { class: 'chy-chart-foot' },
      h('span', {}, `0% ${sweep.label_a} (100% ${sweep.label_b})`),
      metric === 'visc50'
        ? h('span', {}, 'Solid blue: VBI model · Dashed grey: Naive linear')
        : h('span', {}, `Current mix: ${sweep.current_pct_a ?? '—'}% ${sweep.label_a}`),
      h('span', {}, `100% ${sweep.label_a}`)));
}
