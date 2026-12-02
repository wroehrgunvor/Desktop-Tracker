// Charybdis Modal Dialogs — Cargo / Parcel Picker, Spot COA Intake, Stream COA Editor,
// Custom Spec Limits, Push to HELM Schedule, Duplicate / Scale, Side-by-Side Compare & Post-Blend Lab Backcast.

import { post, put } from './api.js';
import { h, setChildren, fmtNum, fmtDate, options, toast, parseNumber } from './util.js';
import { openModal } from './modals.js';
import { renderRecipeStack } from './charybdis_visuals.js';

export function savedBlendToStreamComponent(b) {
  const isTemplate = b?.status === 'template';
  const rawVol = Number(b?.total_bbl || 0);
  const vol = !isTemplate && rawVol > 0 ? Math.round(rawVol) : 25000;
  const avgCost = b?.economics?.avg_cost_per_bbl;
  const specs = Array.isArray(b?.predicted_specs)
    ? JSON.parse(JSON.stringify(b.predicted_specs))
    : [];
  const code = b?.blend_code ? `${b.blend_code} · ` : '';
  return {
    source_kind: 'BLEND',
    source_blend_id: b?.id ?? null,
    label: `${code}${b?.name || 'Saved Blend'}`.slice(0, 80),
    volume_bbl: vol,
    input_qty: vol,
    input_unit: 'BBL',
    max_bbl: null,
    is_fixed: false,
    cost_per_bbl: avgCost != null && Number.isFinite(Number(avgCost)) ? Number(Number(avgCost).toFixed(2)) : null,
    specs,
  };
}

export function openCarrierPickerModal({ ctx, blends = [], excludeBlendId = null, initialTab = 'units', onAddStream } = {}) {
  let tab = ['units', 'moves', 'avg', 'blends'].includes(initialTab) ? initialTab : 'units';
  let q = '';
  let typeFilter = '';
  let includeArchived = false;

  const listHost = h('div', { class: 'chy-picker-list' });
  const searchInp = h('input', {
    type: 'search',
    placeholder: tab === 'blends'
      ? 'Filter saved blends by code, name, grade, receiving tank or component…'
      : 'Filter by cargo / parcel name, counterparty, grade, move code…',
    style: { flex: '1 1 240px' },
    oninput: (e) => { q = e.target.value.toLowerCase(); drawList(); },
  });
  const typeSel = h('select', {
    onchange: (e) => { typeFilter = e.target.value; drawList(); },
  }, options([
    ['BARGE', 'Marine Parcels (Barge)'],
    ['VESSEL', 'Marine Cargoes (Vessel)'],
    ['RAIL', 'Rail Cuts'],
    ['TRUCK', 'Truck Parcels'],
    ['TRANSFER', 'Tank Transfers'],
  ], '', { blank: true, blankLabel: 'All cargo / parcel types' }));
  const archLbl = h('label', { class: 'small muted', style: { display: 'none', alignItems: 'center', gap: '4px', whiteSpace: 'nowrap' } },
    h('input', {
      type: 'checkbox',
      onchange: (e) => { includeArchived = e.target.checked; drawList(); },
    }),
    'Show archived');

  const usableBlends = (blends || []).filter((b) => b && b.id !== excludeBlendId);
  const activeBlendCount = usableBlends.filter((b) => b.status !== 'archived').length;

  const tabBar = h('div', { class: 'chy-picker-tabs' });
  let closeModalFn = null;

  function syncToolbar() {
    const isBlends = tab === 'blends';
    const isAvg = tab === 'avg';
    typeSel.style.display = isBlends || isAvg ? 'none' : '';
    archLbl.style.display = isBlends ? 'inline-flex' : 'none';
    searchInp.placeholder = isBlends
      ? 'Filter saved blends by code, name, grade, receiving tank or component…'
      : 'Filter by cargo / parcel name, counterparty, grade, move code…';
  }

  function drawTabs() {
    setChildren(tabBar,
      [['blends', `Saved Blends (${activeBlendCount})`],
       ['units', `Cargo / Parcel COA Objects (${ctx?.delivery_units?.length || 0})`],
       ['moves', `Scheduled Cargo / Parcel Moves (${ctx?.ununitized_movements?.length || 0})`],
       ['avg', `Counterparty Quality Avgs (${ctx?.counterparty_composites?.length || 0})`]].map(([k, lbl]) =>
        h('button', {
          class: `toggle-pill ${tab === k ? 'on' : ''}`,
          onclick: () => { tab = k; syncToolbar(); drawTabs(); drawList(); },
        }, lbl)));
  }

  function drawList() {
    if (tab === 'blends') {
      const items = usableBlends.filter((b) => {
        if (!includeArchived && b.status === 'archived') return false;
        if (q) {
          const hay = `${b.blend_code || ''} ${b.name || ''} ${b.target_grade || ''} ${b.status || ''} ${b.receiving_tank_id || ''} ${(b.components || []).map((c) => c.label).join(' ')}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
      setChildren(listHost, items.length ? items.map((b) => {
        const hl = b.headline || {};
        const cost = b.economics?.avg_cost_per_bbl;
        const compSummary = (b.components || []).slice(0, 4)
          .map((c) => `${c.label}${c.vol_pct != null ? ` ${Math.round(c.vol_pct)}%` : ''}`)
          .join(' · ');
        const volStr = b.status === 'template' ? '100% Template (25k default)' : `${fmtNum(b.total_bbl)} bbl`;
        return h('div', { class: 'chy-picker-item' },
          h('div', {},
            h('div', { style: { display: 'flex', gap: '6px', alignItems: 'center', flexWrap: 'wrap' } },
              h('span', { class: 'chy-src-badge chy-src-BLEND' }, 'BLEND'),
              b.blend_code ? h('span', { class: 'chy-code-pill' }, b.blend_code) : null,
              h('b', {}, b.name),
              h('span', { class: 'pill' }, b.status === 'template' ? '% template' : b.status),
              b.target_grade ? h('span', { class: `grade-tag grade-${b.target_grade}` }, b.target_grade) : null,
              h('span', { class: 'small muted' }, fmtDate(b.target_date, true))),
            h('div', { class: 'small muted' },
              `${volStr} · API ${hl.api != null ? Number(hl.api).toFixed(2) : '—'} · Visc ${hl.visc50 != null ? Number(hl.visc50).toFixed(1) : '—'} cSt · S ${hl.sulfur != null ? Number(hl.sulfur).toFixed(3) : '—'}%${hl.alsi != null ? ` · Al+Si ${Math.round(hl.alsi)}` : ''}${cost != null ? ` · $${Number(cost).toFixed(2)}/bbl` : ''}`),
            compSummary
              ? h('div', { class: 'small muted', style: { opacity: '0.8' } }, `Recipe: ${compSummary}${(b.components || []).length > 4 ? ' …' : ''}`)
              : null),
          h('button', {
            class: 'btn xs primary',
            onclick: () => {
              onAddStream?.(savedBlendToStreamComponent(b));
              toast(`Added saved blend ${b.blend_code || b.name} as an input stream`);
              closeModalFn?.();
            },
          }, '+ Use as Input'));
      }) : h('div', { class: 'empty small' },
        excludeBlendId && (blends || []).length <= 1
          ? 'No other saved blends yet. Save a blend first to reuse it as an input stream.'
          : 'No saved blends match your filter.'));
    } else if (tab === 'units') {
      const items = (ctx?.delivery_units || []).filter((u) => {
        if (typeFilter && u.unit_type !== typeFilter) return false;
        if (q && !`${u.name} ${u.counterparty || ''} ${u.grade || ''} ${u.move_code || ''}`.toLowerCase().includes(q)) return false;
        return true;
      });
      setChildren(listHost, items.length ? items.map((u) => h('div', { class: 'chy-picker-item' },
        h('div', {},
          h('div', { style: { display: 'flex', gap: '6px', alignItems: 'center' } },
            h('span', { class: `unit-badge unit-${(u.unit_type || 'BARGE').toLowerCase()}` }, u.unit_type),
            h('b', {}, u.name),
            h('span', { class: 'small muted' }, `${u.move_code} · ${fmtDate(u.effective_date || u.move_date)}`)),
          h('div', { class: 'small muted' },
            `${u.counterparty || '—'} · ${u.grade || '—'} · ${u.volume_bbl ? `${fmtNum(u.volume_bbl)} bbl` : 'vol open'} · API ${u.api ?? '—'} · Visc ${u.visc50 ?? '—'} · S ${u.sulfur ?? '—'}%`)),
        h('button', {
          class: 'btn xs primary',
          onclick: () => {
            const isRail = u.unit_type === 'RAIL';
            const vol = u.volume_bbl || (isRail ? 5500 : 25000);
            onAddStream?.({
              source_kind: u.unit_type || 'BARGE',
              delivery_unit_id: u.id,
              label: `${u.name}${u.counterparty ? ` (${u.counterparty})` : ''}`,
              volume_bbl: vol,
              input_qty: isRail ? Math.max(1, Math.round(vol / 550)) : vol,
              input_unit: isRail ? 'CARS' : 'BBL',
              max_bbl: u.volume_bbl || null,
              is_fixed: false,
              specs: u.specs || [],
            });
            closeModalFn?.();
          },
        }, '+ Add Parcel'))) : h('div', { class: 'empty small' }, 'No matching cargo / parcel COA objects.'));
    } else if (tab === 'moves') {
      const items = (ctx?.ununitized_movements || []).filter((m) => {
        if (typeFilter && m.unit_type !== typeFilter) return false;
        if (q && !`${m.move_code} ${m.transport} ${m.counterparty} ${m.grade} ${m.description}`.toLowerCase().includes(q)) return false;
        return true;
      });
      setChildren(listHost, items.length ? items.map((m) => h('div', { class: 'chy-picker-item' },
        h('div', {},
          h('div', { style: { display: 'flex', gap: '6px', alignItems: 'center' } },
            h('span', { class: `unit-badge unit-${m.unit_type.toLowerCase()}` }, m.unit_type),
            h('b', {}, m.transport || m.move_code),
            h('span', { class: 'small muted' }, `${m.move_code} · ${fmtDate(m.move_date)}`)),
          h('div', { class: 'small muted' },
            `${m.counterparty || m.description || '—'} · ${m.grade || '—'} · ${m.volume_bbl ? `${fmtNum(m.volume_bbl)} bbl` : 'vol open'} (no COA filed yet — auto-pairs with Counterparty Avg if available)`)),
        h('button', {
          class: 'btn xs primary',
          onclick: () => {
            const isRail = m.unit_type === 'RAIL';
            const vol = m.volume_bbl || (isRail ? 5500 : 25000);
            const cpFirst = (m.counterparty || '').split('/')[0].trim().toLowerCase();
            const matchAvg = cpFirst
              ? (ctx?.counterparty_composites || []).find((a) => a.counterparty.toLowerCase() === cpFirst)
              : null;
            onAddStream?.({
              source_kind: m.unit_type,
              label: `${m.transport && m.transport !== 'TBN' ? m.transport : m.move_code}${m.counterparty ? ` (${m.counterparty})` : ''}`,
              volume_bbl: vol,
              input_qty: isRail ? Math.max(1, Math.round(vol / 550)) : vol,
              input_unit: isRail ? 'CARS' : 'BBL',
              max_bbl: m.volume_bbl || null,
              is_fixed: false,
              specs: matchAvg?.specs || [],
            });
            if (matchAvg) toast(`Pre-filled ${matchAvg.label} quality onto ${m.move_code}`);
            closeModalFn?.();
          },
        }, '+ Add Parcel'))) : h('div', { class: 'empty small' }, 'No un-unitized cargo / parcel movements matching filter.'));
    } else {
      const items = (ctx?.counterparty_composites || []).filter((a) =>
        !q || a.label.toLowerCase().includes(q));
      setChildren(listHost, items.length ? items.map((a) => h('div', { class: 'chy-picker-item' },
        h('div', {},
          h('b', {}, a.label),
          h('div', { class: 'small muted' },
            `Historical composite · API ${a.api?.toFixed(2) ?? '—'} · Visc ${a.visc50 ?? '—'} cSt · S ${a.sulfur?.toFixed(3) ?? '—'}% · Al+Si ${a.alsi ?? '—'} ppm`)),
        h('button', {
          class: 'btn xs primary',
          onclick: () => {
            onAddStream?.({
              source_kind: 'COUNTERPARTY_AVG',
              label: a.label,
              volume_bbl: 25000,
              input_qty: 25,
              input_unit: 'KB',
              is_fixed: false,
              specs: a.specs || [],
            });
            closeModalFn?.();
          },
        }, '+ Add Composite'))) : h('div', { class: 'empty small' }, 'Record cargo / parcel COAs on movements to build historical counterparty composites.'));
    }
  }

  syncToolbar();
  drawTabs();
  drawList();
  closeModalFn = openModal({
    title: tab === 'blends'
      ? 'Pull Saved Blend as Input Stream'
      : 'Pull Saved Blend, Cargo / Parcel COA, Scheduled Move or Counterparty Stream',
    wide: true,
    body: h('div', {},
      tabBar,
      h('div', { style: { display: 'flex', gap: '6px', marginBottom: '8px', alignItems: 'center' } }, searchInp, typeSel, archLbl),
      listHost),
    actions: [{ label: 'Close' }],
  });
}

export function openSpotStreamModal({ onPickFile, onAddStream } = {}) {
  const lblInp = h('input', { type: 'text', placeholder: 'e.g. Spot VGO Parcel — Broker Offer', style: { width: '100%' } });
  const volInp = h('input', { type: 'text', class: 'num', value: '25,000', placeholder: 'barrels' });
  const costInp = h('input', { type: 'text', class: 'num', placeholder: 'optional $/bbl' });
  const txtArea = h('textarea', {
    rows: 5,
    style: { width: '100%', fontFamily: 'var(--mono)', fontSize: '12px' },
    placeholder: 'Paste broker email specs or type shorthand, e.g.:\nAPI 21.4, Visc 50C 4.2, S 0.14, Flash 158F, Pour 15F, Al+Si 8, MCR 0.45, Aniline 184F',
  });

  let closeFn = null;
  closeFn = openModal({
    title: 'Add Spot / Broker Cargo or Parcel Stream',
    wide: true,
    body: h('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
      h('div', {
        class: 'dropzone compact',
        onclick: () => { closeFn?.(); onPickFile?.(); },
      }, h('b', {}, 'Click to pick a COA PDF / .msg / .xlsx file'), ' — or paste figures below (nothing is filed to the schedule vault)'),
      h('div', { style: { display: 'grid', gridTemplateColumns: '2fr 1fr 1fr', gap: '8px' } },
        h('div', { class: 'chy-f' }, h('label', {}, 'Parcel / Stream Label'), lblInp),
        h('div', { class: 'chy-f' }, h('label', {}, 'Volume (bbl)'), volInp),
        h('div', { class: 'chy-f' }, h('label', {}, 'Offer Price ($/bbl)'), costInp)),
      h('div', { class: 'chy-f' }, h('label', {}, 'COA Text or Shorthand Figures'), txtArea)),
    actions: [
      { label: 'Cancel' },
      {
        label: '+ Add to Blend',
        primary: true,
        run: async () => {
          const parsed = await post('/charybdis/calc/parse-text', {
            label: lblInp.value.trim(),
            text: txtArea.value,
          });
          const vol = parseNumber(volInp.value) || parsed.volume_bbl || 25000;
          const cost = parseNumber(costInp.value);
          onAddStream?.({
            source_kind: 'ADHOC',
            label: lblInp.value.trim() || parsed.label,
            volume_bbl: vol,
            input_qty: vol,
            input_unit: 'BBL',
            cost_per_bbl: Number.isFinite(cost) ? cost : null,
            is_fixed: false,
            specs: parsed.specs,
          });
        },
      },
    ],
  });
}

export function openEditStreamSpecsModal(comp, { ctx, onSpecsUpdated } = {}) {
  const catalog = ctx?.spec_catalog || [];
  const listId = 'chy-spec-dl';
  const dl = h('datalist', { id: listId }, catalog.map((c) => h('option', { value: c.label })));
  const byLbl = new Map(catalog.map((c) => [c.label.toLowerCase(), c]));

  const tbody = h('tbody');
  let rowReaders = [];

  const addSpecRow = (s = {}) => {
    const lInp = h('input', { type: 'text', list: listId, value: s.label || '', placeholder: 'Property (e.g. API gravity, Sulfur)' });
    const vInp = h('input', { type: 'text', class: 'num', value: s.value ?? '', placeholder: 'value' });
    const uInp = h('input', { type: 'text', value: s.unit || '', placeholder: 'unit' });
    lInp.onchange = () => {
      const m = byLbl.get(lInp.value.trim().toLowerCase());
      if (m && !uInp.value) uInp.value = m.unit || '';
    };
    const rec = {
      read: () => {
        const lbl = lInp.value.trim();
        const val = vInp.value.trim();
        if (!lbl || !val) return null;
        const m = byLbl.get(lbl.toLowerCase());
        return { key: m?.key || s.key || lbl.toLowerCase(), label: m?.label || lbl, value: val, unit: uInp.value.trim() };
      },
    };
    const tr = h('tr', {},
      h('td', {}, lInp),
      h('td', {}, vInp),
      h('td', {}, uInp),
      h('td', {}, h('button', {
        class: 'btn xs',
        onclick: () => { tr.remove(); rowReaders = rowReaders.filter((x) => x !== rec); },
      }, '✕')));
    rowReaders.push(rec);
    tbody.append(tr);
  };

  const initial = comp.specs?.length
    ? comp.specs
    : [
        { key: 'api', label: 'API gravity', value: '', unit: '°API' },
        { key: 'visc50', label: 'Viscosity @ 50°C', value: '', unit: 'cSt' },
        { key: 'sulfur', label: 'Sulfur', value: '', unit: 'wt%' },
        { key: 'flash', label: 'Flash point', value: '', unit: '°F' },
        { key: 'pour', label: 'Pour point', value: '', unit: '°F' },
        { key: 'alsi', label: 'Aluminium + silicon', value: '', unit: 'mg/kg' },
      ];
  initial.forEach(addSpecRow);

  openModal({
    title: `Edit Stream COA Specs · ${comp.label}`,
    wide: true,
    body: h('div', {},
      dl,
      h('div', { class: 'small muted', style: { marginBottom: '8px' } },
        'Changes here apply to this Charybdis blend study without altering the master tank or parcel certificate.'),
      h('table', { class: 'sub coa-specs', style: { width: '100%' } },
        h('thead', {}, h('tr', {}, h('th', {}, 'Property'), h('th', {}, 'Value'), h('th', {}, 'Unit'), h('th', {}))),
        tbody),
      h('div', { style: { marginTop: '8px' } },
        h('button', { class: 'btn xs', onclick: () => addSpecRow({}) }, '+ Add property'))),
    actions: [
      ...(comp.tank_id && ctx?.tanks?.some((t) => t.id === comp.tank_id && t.coa?.specs?.length)
        ? [{
            label: `Reset to Tank ${comp.tank_id} Date Specs`,
            run: () => {
              const tk = ctx.tanks.find((t) => t.id === comp.tank_id);
              if (tk?.coa?.specs?.length) {
                comp.specs = tk.coa.specs;
                comp.coa_id = tk.coa.id || null;
                comp._customSpecsEdited = false;
                onSpecsUpdated?.();
              }
            },
          }]
        : []),
      { label: 'Cancel' },
      {
        label: 'Apply Specs',
        primary: true,
        run: () => {
          comp.specs = rowReaders.map((r) => r.read()).filter(Boolean);
          comp._customSpecsEdited = true;
          onSpecsUpdated?.();
        },
      },
    ],
  });
}

export function openCustomLimitsDialog({ ctx, draft, onLimitsUpdated } = {}) {
  const cat = ctx?.custom_catalog || {};
  const cur = draft?.custom_limits || {};
  const inputs = {};

  const rows = Object.entries(cat).map(([key, meta]) => {
    const isTemp = meta.kind === 'temp';
    const existing = cur[key] || {};
    const minInp = h('input', { type: 'text', class: 'num', style: { width: '80px' }, value: existing.min ?? '', placeholder: 'min' });
    const maxInp = h('input', { type: 'text', class: 'num', style: { width: '80px' }, value: existing.max ?? '', placeholder: 'max' });
    const scaleSel = isTemp
      ? h('select', {}, options([['F', '°F'], ['C', '°C']], existing.scale || 'F'))
      : null;
    inputs[key] = { minInp, maxInp, scaleSel };
    return h('tr', {},
      h('td', {}, h('b', {}, meta.label)),
      h('td', {}, minInp),
      h('td', {}, maxInp),
      h('td', { class: 'muted' }, scaleSel || meta.unit || ''));
  });

  openModal({
    title: 'Custom Contract Target Limits & Overrides',
    wide: true,
    body: h('div', {},
      h('div', { class: 'small muted', style: { marginBottom: '8px' } },
        'Any min or max entered below overrides that parameter on the selected Platts profile (or defines your Custom Specs profile).'),
      h('div', { style: { maxHeight: '400px', overflowY: 'auto' } },
        h('table', { class: 'sub', style: { width: '100%' } },
          h('thead', {}, h('tr', {}, h('th', {}, 'Property'), h('th', {}, 'Min'), h('th', {}, 'Max'), h('th', {}, 'Unit'))),
          h('tbody', {}, rows)))),
    actions: [
      {
        label: 'Clear All Custom Limits',
        danger: true,
        run: () => {
          draft.custom_limits = {};
          onLimitsUpdated?.();
        },
      },
      { label: 'Cancel' },
      {
        label: 'Apply Limits',
        primary: true,
        run: () => {
          const next = {};
          for (const [k, { minInp, maxInp, scaleSel }] of Object.entries(inputs)) {
            const mn = parseNumber(minInp.value);
            const mx = parseNumber(maxInp.value);
            if (Number.isFinite(mn) || Number.isFinite(mx)) {
              next[k] = {};
              if (Number.isFinite(mn)) next[k].min = mn;
              if (Number.isFinite(mx)) next[k].max = mx;
              if (scaleSel) next[k].scale = scaleSel.value;
            }
          }
          draft.custom_limits = next;
          onLimitsUpdated?.();
        },
      },
    ],
  });
}

export function openPushToScheduleModal({ ctx, draft, onPushed, onViewMove } = {}) {
  const moves = ctx?.allocatable_movements || [];
  const tankDraws = (draft?.components || []).filter((c) => c.source_kind === 'TANK' && (c.volume_bbl || 0) > 0);
  const multiTank = new Set(tankDraws.map((c) => c.tank_id)).size >= 2;

  let mode = draft.receiving_tank_id ? 'potential_transfer' : (draft.movement_id ? 'allocate_existing' : 'potential_outbound');
  const modeSel = h('select', { style: { width: '100%' } }, options([
    ['potential_transfer', '1. Tentative In-Tank Blend (Potential TANK TRANSFER row)'],
    ['firm_transfer', '2. Firm In-Tank Blend (Confirmed TANK TRANSFER row)'],
    ['allocate_existing', '3. Allocate Shore Tank Draws onto an Existing Scheduled Movement'],
    ['two_step_platts', '4. Two-Step Platts MOC Safe Blend (Prior-day Tank Transfer + Single-Tank Outbound Load)'],
    ['potential_outbound', '5. New Tentative Outbound Cargo / Parcel Row (Potential)'],
    ['firm_outbound', '6. New Firm Outbound Cargo / Parcel Row'],
  ], mode));

  const moveSel = h('select', { style: { width: '100%' } },
    options(moves.map((m) => [
      String(m.id),
      `${m.move_code} · ${fmtDate(m.move_date)} · ${m.movement_type} · ${m.deals.map((d) => `${d.side} ${d.counterparty || ''} ${d.grade || ''}`).join(' / ') || m.description || ''}`,
    ]), String(draft.movement_id || moves[0]?.id || ''), { blank: true, blankLabel: '— Pick scheduled movement —' }));

  const recvSel = h('select', {},
    options((ctx?.tanks || []).map((t) => [t.id, `Tank ${t.id} (${t.grade})`]), draft.receiving_tank_id, { blank: true, blankLabel: '— Choose receiving tank —' }));

  const outTypeSel = h('select', {}, options([
    ['BARGE', 'Marine Parcel (BARGE)'],
    ['VESSEL', 'Marine Cargo (VESSEL)'],
    ['RAIL', 'Rail Cut (RAIL)'],
    ['TRUCK', 'Truck Parcel (TRUCK)'],
  ], 'BARGE'));
  const cpInp = h('input', { type: 'text', placeholder: 'Counterparty (optional)' });
  const plattsChk = h('input', { type: 'checkbox', checked: draft.spec_profile !== 'CUSTOM' });

  const detailBox = h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px', marginTop: '10px' } });

  function syncPushForm() {
    mode = modeSel.value;
    const chosenMove = moves.find((m) => String(m.id) === moveSel.value);
    const hasPlatts05 = chosenMove?.deals?.some((d) => d.side === 'SELL' && d.is_platts_window && (d.platts_spec === 'USGC_MF_05' || (!d.platts_spec && ['LSFO', 'VLSFO'].includes(d.grade))));

    if (mode === 'potential_transfer' || mode === 'firm_transfer') {
      setChildren(detailBox,
        h('div', { class: 'chy-f' }, h('label', {}, 'Receiving Shore Tank'), recvSel),
        h('div', { class: 'small muted' },
          'Creates a TANK TRANSFER on ', h('b', {}, draft.target_date),
          ' drawing from your shore tank streams into the receiving tank, and attaches Charybdis\'s predicted post-blend specs as a TRANSFER COA object.'));
    } else if (mode === 'allocate_existing' || mode === 'two_step_platts') {
      setChildren(detailBox,
        h('div', { class: 'chy-f' }, h('label', {}, 'Target Scheduled Movement'), moveSel),
        mode === 'two_step_platts'
          ? h('div', { class: 'chy-f' }, h('label', {}, 'Pre-Blend Receiving Tank (day prior)'), recvSel)
          : null,
        (mode === 'allocate_existing' && multiTank && hasPlatts05)
          ? h('div', { class: 'platts-alert warning' },
              'Platts USGC 0.5%S Marine Fuel prohibits MOC hand-blends from multiple shore tanks. Consider switching above to "4. Two-Step Platts MOC Safe Blend" to schedule a prior-day Tank Transfer first!')
          : null);
    } else {
      setChildren(detailBox,
        h('div', { style: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' } },
          h('div', { class: 'chy-f' }, h('label', {}, 'Cargo / Parcel Mode'), outTypeSel),
          h('div', { class: 'chy-f' }, h('label', {}, 'Counterparty'), cpInp)),
        h('label', { class: 'chy-heel-toggle' }, plattsChk, 'Mark SELL leg as Platts Window assessment'));
    }
  }

  modeSel.onchange = syncPushForm;
  moveSel.onchange = syncPushForm;
  syncPushForm();

  openModal({
    title: 'Push Blend from Charybdis to HELM Schedule',
    wide: true,
    body: h('div', {},
      h('div', { class: 'chy-f' }, h('label', {}, 'Push Action'), modeSel),
      detailBox),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Push to HELM',
        primary: true,
        run: async () => {
          if (recvSel.value) draft.receiving_tank_id = recvSel.value;
          const res = await post('/charybdis/push', {
            blend_id: draft.id,
            blend: draft,
            push_mode: modeSel.value,
            target_movement_id: moveSel.value ? Number(moveSel.value) : null,
            movement_type: outTypeSel.value,
            counterparty: cpInp.value.trim(),
            is_platts_window: plattsChk.checked,
          });
          await onPushed?.(res);
          toast(`Pushed to ${res.movement.move_code}${res.pre_blend_movement ? ` (with pre-blend ${res.pre_blend_movement.move_code})` : ''}`, {
            action: { label: 'View Move', run: () => onViewMove?.(res.movement.id) },
            timeout: 7000,
          });
        },
      },
    ],
  });
}

export function openDuplicateScaleDialog(b, { primaryLabel = 'Create & Open in Charybdis', onDuplicated } = {}) {
  const nameInp = h('input', { type: 'text', value: `${b.name}${b.status === 'template' ? ' (Batch)' : ' (Copy)'}`, style: { width: '100%' } });
  const volInp = h('input', { type: 'text', class: 'num', value: String(Math.round(b.target_total_bbl || b.total_bbl || 50000)), style: { width: '140px' } });

  openModal({
    title: b.status === 'template' ? `Instantiate % Template · ${b.blend_code}` : `Clone & Scale · ${b.blend_code}`,
    body: h('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
      h('div', { class: 'chy-f' }, h('label', {}, 'New Blend Study Name'), nameInp),
      h('div', { class: 'chy-f' }, h('label', {}, 'Target Batch Volume (bbl)'), volInp)),
    actions: [
      { label: 'Cancel' },
      {
        label: primaryLabel,
        primary: true,
        run: async () => {
          const v = parseNumber(volInp.value);
          const copy = await post(`/blends/${b.id}/duplicate`, {
            name: nameInp.value.trim(),
            target_total_bbl: Number.isFinite(v) && v > 0 ? v : null,
          });
          await onDuplicated?.(copy);
        },
      },
    ],
  });
}

export function openCompareModal(ids = [], blendsList = []) {
  const chosen = ids.map((id) => blendsList.find((b) => b.id === id)).filter(Boolean).slice(0, 4);
  if (chosen.length < 2) return;

  const metrics = [
    ['Total Volume', (b) => b.status === 'template' ? '100% Template Basis' : `${fmtNum(b.total_bbl)} bbl (${fmtNum(b.total_mt, 1)} mt)`],
    ['Profile Verdict', (b) => `${(b.evaluation?.status || 'pending').toUpperCase()} (${b.profile?.short_name || b.spec_profile || ''})`],
    ['API Gravity', (b) => b.headline?.api != null ? `${b.headline.api.toFixed(2)} °API` : '—'],
    ['Density @ 15°C', (b) => b.headline?.density != null ? `${b.headline.density} kg/m³` : '—'],
    ['Refutas Visc @ 50°C', (b) => b.headline?.visc50 != null ? `${fmtNum(b.headline.visc50, 1)} cSt` : '—'],
    ['Sulfur', (b) => b.headline?.sulfur != null ? `${b.headline.sulfur.toFixed(3)} wt%` : '—'],
    ['Flash Point', (b) => b.headline?.flash_f != null ? `${b.headline.flash_f.toFixed(1)} °F` : '—'],
    ['Pour Point', (b) => b.headline?.pour_f != null ? `${b.headline.pour_f.toFixed(1)} °F` : '—'],
    ['Al + Si (Cat Fines)', (b) => b.headline?.alsi != null ? `${b.headline.alsi} mg/kg` : '—'],
    ['MCR', (b) => b.headline?.carbon != null ? `${b.headline.carbon} wt%` : '—'],
    ['CCAI', (b) => b.headline?.ccai != null ? String(Math.round(b.headline.ccai)) : '—'],
    ['Avg Blend Cost', (b) => b.economics?.avg_cost_per_bbl != null ? `$${b.economics.avg_cost_per_bbl.toFixed(2)}/bbl` : '—'],
    ['Gross Margin', (b) => b.economics?.margin_per_bbl != null ? `${b.economics.margin_per_bbl >= 0 ? '+' : '−'}$${Math.abs(b.economics.margin_per_bbl).toFixed(2)}/bbl` : '—'],
    ['Recipe Mix', (b) => renderRecipeStack(b.components, b.total_bbl, { isTemplate: b.status === 'template' })],
  ];

  openModal({
    title: `Side-by-Side Blend Comparison (${chosen.length} Scenarios)`,
    wide: true,
    body: h('div', { style: { overflowX: 'auto' } },
      h('table', { class: 'grid chy-compare-table' },
        h('thead', {}, h('tr', {},
          h('th', {}, 'Metric'),
          chosen.map((b) => h('th', {}, `${b.blend_code} · ${b.name}`)))),
        h('tbody', {}, metrics.map(([lbl, fn]) => h('tr', {},
          h('td', { style: { fontWeight: '600' } }, lbl),
          chosen.map((b) => {
            const v = fn(b);
            return h('td', { class: typeof v === 'string' ? 'mono' : '' }, v);
          })))))),
    actions: [{ label: 'Close' }],
  });
}

export function openBackcastModal(b, { ctx, onUpdated } = {}) {
  const hist = ctx?.tank_coas_history || [];
  const coaSel = h('select', { style: { width: '100%' } },
    options(hist.map((c) => [
      String(c.id),
      `Tank ${c.tank_id || '—'} · Sampled ${fmtDate(c.sample_date, true)} · ${c.lab || 'Lab'} (${c.filename})`,
    ]), String(b.actual_coa_id || ''), { blank: true, blankLabel: '— Unlinked (no post-blend COA yet) —' }));

  openModal({
    title: `Post-Blend Lab Backcast · ${b.blend_code}`,
    wide: true,
    body: h('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
      h('div', { class: 'small muted' },
        'Link the post-blend shore tank certificate filed on the COAs tab to compare Charybdis\'s Refutas / OMS predictions against actual lab results.'),
      h('div', { class: 'chy-f' }, h('label', {}, 'Post-Blend Shore Tank COA'), coaSel),
      b.backcast?.deltas?.length
        ? h('table', { class: 'sub', style: { width: '100%' } },
            h('thead', {}, h('tr', {},
              h('th', {}, 'Property'),
              h('th', { class: 'num' }, 'Predicted'),
              h('th', { class: 'num' }, 'Lab Actual'),
              h('th', { class: 'num' }, 'Variance (Actual − Pred)'))),
            h('tbody', {}, b.backcast.deltas.map((d) => h('tr', {},
              h('td', {}, d.label),
              h('td', { class: 'num' }, d.predicted != null ? `${d.predicted} ${d.unit}` : '—'),
              h('td', { class: 'num' }, h('b', {}, d.actual != null ? `${d.actual} ${d.unit}` : '—')),
              h('td', { class: `num ${d.delta > 0 ? 'neg' : 'pos'}` },
                d.delta != null ? `${d.delta >= 0 ? '+' : ''}${d.delta} ${d.unit}` : '—')))))
        : null),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Save Backcast Link',
        primary: true,
        run: async () => {
          const cid = coaSel.value ? Number(coaSel.value) : null;
          await put(`/blends/${b.id}`, {
            actual_coa_id: cid,
            status: cid ? 'executed' : b.status,
          });
          await onUpdated?.();
          toast(cid ? `Linked post-blend COA onto ${b.blend_code}` : `Cleared COA link on ${b.blend_code}`);
        },
      },
    ],
  });
}
