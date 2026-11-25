// Charybdis — HELM's Blending Workbench, Multi-Stream Optimizer & Potential Blends Reference Library.
// Pulls live Shore Tanks, Vessels, Barges, Rail, Trucks, Transfers & Counterparty Composites;
// evaluates Refutas / ASTM D7152 + Walther viscosity, OMS Flash/Pour indices, CCAI & Platts Americas guardrails;
// and pushes potential / firm movements or tank allocations back to HELM (including across detached windows).

import { api, get, post, put, del, CLIENT } from './api.js';
import { state, on, refreshBoard } from './state.js';
import { h, svg, setChildren, fmtNum, fmtDate, options, toast, debounce, parseNumber } from './util.js';
import { openModal, confirmDialog } from './modals.js';
import { wireDrop } from './drawer.js';
import { postBus, onBus, hasOpenPeer } from './bus.js';

const root = () => document.getElementById('view-charybdis');
export const isCharybdisPopout = () => new URLSearchParams(location.search).get('popout') === 'charybdis';

let els = null;
let subMode = 'workbench'; // 'workbench' | 'library'
let ctx = null;            // /api/charybdis/context response
let evalRes = null;        // latest /api/charybdis/calc/evaluate response
let blendsList = [];       // /api/blends list
let solverBanner = null;   // { text, kind }
let evalSeq = 0;

// Sensitivity chart UI state
const chartState = {
  compA: 0,
  compB: 1,
  metric: 'visc50', // 'visc50' | 'sulfur' | 'api' | 'flash_f' | 'pour_f' | 'cost_per_bbl'
};

// Solver UI state
const solverState = {
  twoA: 0,
  twoB: 1,
  targetKey: 'visc50',
  targetVal: '180',
  lpObjective: 'min_cost',
  wholeRailcars: true,
};

// Potential Blends library filter & compare selection
const libFilter = {
  status: '',
  q: '',
  selected: new Set(),
};

function freshDraft(todayIso = '') {
  return {
    id: null,
    blend_code: null,
    name: 'BOSTCO Blend Study',
    status: 'potential',
    blend_mode: 'in_tank',
    target_date: todayIso || state.meta?.today || '',
    location: 'BOSTCO',
    target_grade: 'LSFO',
    spec_profile: 'USGC_MF_05',
    custom_limits: {},
    model_config: {
      visc_basis: 'vol',
      flash_method: 'ethyl',
      pour_method: 'ethyl',
      censored_mode: 'at_limit',
    },
    receiving_tank_id: '',
    include_heel: true,
    target_total_bbl: null,
    sell_price_per_bbl: null,
    movement_id: null,
    move_code: null,
    notes: '',
    components: [],
  };
}

let draft = freshDraft();

// ---------------------------------------------------------------- Initialization & Cross-Window Bus

export function initCharybdis() {
  const filePicker = h('input', {
    type: 'file',
    class: 'hidden',
    accept: '.pdf,.msg,.eml,.xlsx,.xls,.csv,.txt',
    onchange: (e) => {
      const f = e.target.files?.[0];
      e.target.value = '';
      if (f) handleSpotCoaFile(f);
    },
  });

  els = {
    filePicker,
    modeBar: h('div', { class: 'chy-mode-bar' }),
    wbWrap: h('div', { class: 'coa-view-stack' }),
    configPanel: h('div', { class: 'panel chy-config-panel' }),
    wbGrid: h('div', { class: 'chy-workbench-grid' }),
    leftCol: h('div', { class: 'chy-col' }),
    rightCol: h('div', { class: 'chy-col' }),
    streamsPanel: h('div', { class: 'panel' }),
    solverPanel: h('div', { class: 'panel' }),
    resultsWrap: h('div', { class: 'chy-col' }),
    libWrap: h('div', { class: 'coa-view-stack hidden' }),
  };

  els.leftCol.append(els.streamsPanel, els.solverPanel);
  els.wbGrid.append(els.leftCol, els.rightCol);
  els.wbWrap.append(els.configPanel, els.wbGrid);
  root().append(filePicker, els.modeBar, els.wbWrap, els.libWrap);

  wireDrop(root(), (files) => {
    if (files?.length) handleSpotCoaFile(files[0]);
  });

  // Check if a draft was handed off when popping out
  if (isCharybdisPopout()) {
    try {
      const raw = localStorage.getItem('charybdis_handoff');
      if (raw) {
        localStorage.removeItem('charybdis_handoff');
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') draft = { ...freshDraft(), ...parsed };
      }
    } catch { /* ignore storage errors */ }
  }

  // Listen for live board / remote / cross-window changes
  on('board', () => {
    updateTabCountBadge();
    if (state.view === 'charybdis') refreshContextQuietly();
  });
  on('blend-change', () => {
    if (state.view === 'charybdis') loadBlendsLibrary().catch(() => {});
  });

  onBus('load-draft', (incoming) => {
    if (incoming && isCharybdisPopout()) {
      draft = { ...freshDraft(ctx?.today), ...incoming };
      subMode = 'workbench';
      window.focus();
      showCharybdis();
      toast(`Loaded "${draft.name}" in Charybdis`);
    }
  });

  onBus('focus-request', (detail) => {
    if (isCharybdisPopout()) {
      window.focus();
      focusCharybdis(detail);
    }
  });
}

function updateTabCountBadge() {
  const badge = document.getElementById('charybdis-count');
  if (!badge) return;
  const n = state.board?.potential_blends_count || 0;
  badge.textContent = n > 0 ? String(n) : '';
}

export async function showCharybdis() {
  if (!draft.target_date && state.meta?.today) draft.target_date = state.meta.today;
  try {
    const [ctxRes, libRes] = await Promise.all([
      get(`/charybdis/context?on=${encodeURIComponent(draft.target_date || '')}`),
      get('/blends'),
    ]);
    ctx = ctxRes;
    blendsList = libRes.blends || [];
    if (!draft.target_date) draft.target_date = ctx.target_date;

    // Seed an intelligent starter 2-tank blend on first visit if workbench is empty
    if (!draft.components.length && !draft.id && ctx.tanks?.length >= 2) {
      seedStarterStreams();
    } else {
      syncHeelComponent();
    }
    renderAll();
    await runEvaluate();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

async function refreshContextQuietly() {
  try {
    const [ctxRes, libRes] = await Promise.all([
      get(`/charybdis/context?on=${encodeURIComponent(draft.target_date || '')}`),
      get('/blends'),
    ]);
    ctx = ctxRes;
    blendsList = libRes.blends || [];
    renderModeBar();
    if (subMode === 'library') renderLibrary();
  } catch { /* quiet */ }
}

async function loadBlendsLibrary() {
  const libRes = await get('/blends');
  blendsList = libRes.blends || [];
  renderModeBar();
  if (subMode === 'library') renderLibrary();
}

export async function focusCharybdis(detail = {}) {
  if (!ctx) await showCharybdis();
  subMode = 'workbench';
  solverBanner = null;
  if (detail.kind === 'tank' && detail.tankId) {
    const tk = ctx?.tanks?.find((t) => t.id === detail.tankId);
    if (tk) {
      addTankStream(tk);
      toast(`Added Tank ${tk.id} to Charybdis`);
    }
  } else if (detail.kind === 'movement' && detail.movementId) {
    try {
      const mDraft = await get(`/charybdis/from-movement/${detail.movementId}`);
      draft = { ...freshDraft(ctx?.today), ...mDraft };
      toast(`Loaded ${mDraft.move_code} into Charybdis`);
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  } else if (detail.kind === 'library') {
    subMode = 'library';
  }
  renderAll();
  if (subMode === 'workbench') await runEvaluate();
}

export function openOrRouteCharybdis(detail, switchTabFn) {
  if (!isCharybdisPopout() && hasOpenPeer('charybdis')) {
    postBus('focus-request', detail, CLIENT);
    toast('Sent to open Charybdis window');
    return;
  }
  switchTabFn('charybdis');
  focusCharybdis(detail);
}

function popoutCharybdis() {
  if (hasOpenPeer('charybdis')) {
    postBus('load-draft', draft, CLIENT);
    toast('Sent current blend to open Charybdis window');
    return;
  }
  try {
    localStorage.setItem('charybdis_handoff', JSON.stringify(draft));
  } catch { /* ignore */ }
  const win = window.open('/?popout=charybdis#charybdis', 'helm-charybdis', 'popup,width=1520,height=940');
  if (!win) {
    toast('Pop-up blocked by browser — allow pop-ups for localhost', { kind: 'warn' });
  }
}

function routeToMainMovement(movementId) {
  if (!movementId) return;
  if (isCharybdisPopout()) {
    if (hasOpenPeer('main')) {
      postBus('open-movement-main', { movementId }, CLIENT);
      toast('Opened movement in Main HELM window');
    } else {
      window.open(`/#m${movementId}`, 'helm-main');
    }
    return;
  }
  document.dispatchEvent(new CustomEvent('open-movement', { detail: movementId }));
}

function routeToMainAdjust(payload) {
  if (isCharybdisPopout()) {
    if (hasOpenPeer('main')) {
      postBus('open-adjust-main', payload, CLIENT);
      toast('Loaded figures into Adjustments on Main HELM window');
    } else {
      window.open('/#adjust', 'helm-main');
    }
    return;
  }
  document.dispatchEvent(new CustomEvent('open-adjust', { detail: payload }));
}

// ---------------------------------------------------------------- Stream Helpers

function seedStarterStreams() {
  const tanksWithCoa = (ctx?.tanks || []).filter((t) => t.coa?.specs?.length && t.pumpable_bbl > 1000);
  const pool = tanksWithCoa.length >= 2 ? tanksWithCoa : (ctx?.tanks || []).slice(0, 2);
  draft.receiving_tank_id = '';
  draft.blend_mode = 'inline_out';
  draft.components = pool.slice(0, 2).map((tk, idx) => {
    const defVol = Math.min(25000, Math.max(5000, Math.round((tk.pumpable_bbl || 20000) * 0.4 / 1000) * 1000));
    return {
      source_kind: 'TANK',
      tank_id: tk.id,
      coa_id: tk.coa?.id || null,
      label: `Tank ${tk.id} (${tk.grade})`,
      volume_bbl: defVol,
      input_qty: defVol,
      input_unit: 'BBL',
      min_bbl: 0,
      max_bbl: tk.pumpable_bbl > 0 ? tk.pumpable_bbl : tk.gross_safe_fill,
      is_fixed: false,
      cost_per_bbl: null,
      specs: tk.coa?.specs || [],
    };
  });
  solverState.twoA = 0;
  solverState.twoB = Math.min(1, draft.components.length - 1);
  chartState.compA = 0;
  chartState.compB = Math.min(1, draft.components.length - 1);
}

function syncHeelComponent() {
  const recvId = draft.receiving_tank_id;
  const existingHeelIdx = draft.components.findIndex((c) => c.source_kind === 'HEEL');
  if (draft.blend_mode !== 'in_tank' || !recvId || !draft.include_heel) {
    if (existingHeelIdx >= 0) draft.components.splice(existingHeelIdx, 1);
    return;
  }
  const tk = ctx?.tanks?.find((t) => t.id === recvId);
  if (!tk) return;
  const heelVol = Math.max(0, Math.round(tk.projected_bbl || 0));
  const heelObj = {
    source_kind: 'HEEL',
    tank_id: tk.id,
    coa_id: tk.coa?.id || null,
    label: `Tank ${tk.id} Heel`,
    volume_bbl: heelVol,
    input_qty: heelVol,
    input_unit: 'BBL',
    min_bbl: heelVol,
    max_bbl: heelVol,
    is_fixed: true,
    cost_per_bbl: existingHeelIdx >= 0 ? draft.components[existingHeelIdx].cost_per_bbl : null,
    specs: tk.coa?.specs || [],
  };
  if (existingHeelIdx >= 0) {
    draft.components[existingHeelIdx] = heelObj;
  } else {
    draft.components.unshift(heelObj);
  }
}

function addTankStream(tk) {
  const vol = Math.min(20000, Math.max(2000, Math.round((tk.pumpable_bbl || 15000) * 0.35 / 500) * 500));
  draft.components.push({
    source_kind: 'TANK',
    tank_id: tk.id,
    coa_id: tk.coa?.id || null,
    label: `Tank ${tk.id} (${tk.grade})`,
    volume_bbl: vol,
    input_qty: vol,
    input_unit: 'BBL',
    min_bbl: 0,
    max_bbl: tk.pumpable_bbl > 0 ? tk.pumpable_bbl : tk.gross_safe_fill,
    is_fixed: false,
    cost_per_bbl: null,
    specs: tk.coa?.specs || [],
  });
  fixStreamPairIndices();
  renderStreamsPanel();
  renderSolverPanel();
  scheduleEvaluate();
}

function fixStreamPairIndices() {
  const n = draft.components.length;
  if (n < 2) {
    chartState.compA = 0; chartState.compB = 0;
    solverState.twoA = 0; solverState.twoB = 0;
    return;
  }
  const nonHeel = draft.components.map((c, i) => [c, i]).filter(([c]) => c.source_kind !== 'HEEL').map(([, i]) => i);
  if (chartState.compA >= n) chartState.compA = nonHeel[0] ?? 0;
  if (chartState.compB >= n || chartState.compB === chartState.compA) {
    chartState.compB = nonHeel[1] ?? (chartState.compA === 0 ? 1 : 0);
  }
  if (solverState.twoA >= n) solverState.twoA = nonHeel[0] ?? 0;
  if (solverState.twoB >= n || solverState.twoB === solverState.twoA) {
    solverState.twoB = nonHeel[1] ?? (solverState.twoA === 0 ? 1 : 0);
  }
}

// ---------------------------------------------------------------- Live Calculation

async function runEvaluate() {
  const seq = ++evalSeq;
  try {
    const res = await post('/charybdis/calc/evaluate', {
      ...draft,
      sweep: draft.components.length >= 2
        ? { comp_a_idx: chartState.compA, comp_b_idx: chartState.compB }
        : null,
    });
    if (seq !== evalSeq) return;
    evalRes = res;
    updateInlineStreamShares(res);
    renderRightColumn();
  } catch (err) {
    if (seq === evalSeq) toast(err.message, { kind: 'error' });
  }
}

const scheduleEvaluate = debounce(() => runEvaluate(), 130);

function updateInlineStreamShares(res) {
  if (!res?.components || !els?.streamsPanel) return;
  res.components.forEach((c, idx) => {
    const rowEl = els.streamsPanel.querySelector(`tr[data-idx="${idx}"]`);
    if (!rowEl) return;
    const bblSpan = rowEl.querySelector('[data-role="bbl"]');
    const pctSpan = rowEl.querySelector('[data-role="pct"]');
    const barFill = rowEl.querySelector('[data-role="bar"]');
    if (bblSpan) bblSpan.textContent = `${fmtNum(c.volume_bbl)} bbl`;
    if (pctSpan) pctSpan.textContent = `${c.vol_pct.toFixed(1)}% vol · ${c.mass_pct.toFixed(1)}% wt`;
    if (barFill) barFill.style.width = `${Math.min(100, Math.max(0, c.vol_pct))}%`;
  });
}

// ---------------------------------------------------------------- Rendering: Top Bar & Config

function renderAll() {
  els.wbWrap.classList.toggle('hidden', subMode !== 'workbench');
  els.libWrap.classList.toggle('hidden', subMode !== 'library');
  renderModeBar();
  if (subMode === 'workbench') {
    renderConfigPanel();
    renderStreamsPanel();
    renderSolverPanel();
    renderRightColumn();
  } else {
    renderLibrary();
  }
}

function renderModeBar() {
  const potCount = blendsList.filter((b) => b.status === 'potential' || b.status === 'template').length;
  setChildren(els.modeBar,
    h('div', { class: 'coa-seg' },
      h('button', {
        class: `coa-seg-btn ${subMode === 'workbench' ? 'active' : ''}`,
        onclick: () => { subMode = 'workbench'; renderAll(); },
      }, 'Workbench'),
      h('button', {
        class: `coa-seg-btn ${subMode === 'library' ? 'active' : ''}`,
        onclick: () => { subMode = 'library'; loadBlendsLibrary().then(() => renderAll()); },
      }, 'Potential Blends', potCount ? h('span', { class: 'seg-count' }, String(potCount)) : null)),
    h('div', { class: 'chy-active-tag' },
      draft.blend_code
        ? h('span', { class: 'chy-code-pill' }, draft.blend_code)
        : h('span', { class: 'pill' }, 'Unsaved study'),
      draft.move_code
        ? h('button', {
            class: 'linkbtn small',
            title: 'Open linked movement on HELM schedule',
            onclick: () => routeToMainMovement(draft.movement_id),
          }, `Linked: ${draft.move_code} →`)
        : null),
    h('div', { class: 'spacer' }),
    h('button', {
      class: 'btn',
      title: 'Start a clean blend study',
      onclick: () => {
        draft = freshDraft(ctx?.today);
        solverBanner = null;
        seedStarterStreams();
        subMode = 'workbench';
        renderAll();
        runEvaluate();
      },
    }, '+ New Study'),
    !isCharybdisPopout()
      ? h('button', {
          class: 'btn',
          title: 'Launch Charybdis in a dedicated second window synced live with HELM',
          onclick: popoutCharybdis,
        }, '↗ Pop out window')
      : h('span', { class: 'pill ok', title: 'Synced live with HELM via local BroadcastChannel & SQLite WAL' }, '● Live Sync Active'));
}

function renderConfigPanel() {
  const tanks = ctx?.tanks || [];
  const profiles = ctx?.profiles || [];
  const grades = state.meta?.grades || ['LSFO', 'HSFO', 'VLSFO', 'CUTTERSTOCK'];
  const locations = state.meta?.locations || ['BOSTCO', 'HOFTI', 'MT AIRY'];
  const customCount = Object.keys(draft.custom_limits || {}).length;

  const nameInp = h('input', {
    type: 'text',
    value: draft.name,
    maxlength: 100,
    placeholder: 'e.g. BOSTCO 0.5% MF Trim into 100-16',
    oninput: (e) => { draft.name = e.target.value; },
  });

  const modeSel = h('select', {
    onchange: (e) => {
      draft.blend_mode = e.target.value;
      syncHeelComponent();
      fixStreamPairIndices();
      renderConfigPanel();
      renderStreamsPanel();
      renderSolverPanel();
      runEvaluate();
    },
  }, options([
    ['in_tank', 'In-Tank Blend'],
    ['inline_out', 'Inline Outbound Load'],
    ['floating', 'Floating / Barge-to-Barge'],
    ['what_if', 'What-If Study'],
  ], draft.blend_mode));

  const dateInp = h('input', {
    type: 'date',
    value: draft.target_date,
    onchange: async (e) => {
      draft.target_date = e.target.value;
      try {
        ctx = await get(`/charybdis/context?on=${encodeURIComponent(draft.target_date)}`);
        syncHeelComponent();
        renderConfigPanel();
        renderStreamsPanel();
        runEvaluate();
      } catch (err) {
        toast(err.message, { kind: 'error' });
      }
    },
  });

  const recvChoices = tanks.map((t) => [
    t.id,
    `${t.id} (${t.grade} · heel ${fmtNum(t.projected_bbl)} · ullage ${fmtNum(t.ullage_bbl)} bbl)`,
  ]);
  const recvSel = h('select', {
    onchange: (e) => {
      draft.receiving_tank_id = e.target.value;
      syncHeelComponent();
      fixStreamPairIndices();
      renderConfigPanel();
      renderStreamsPanel();
      renderSolverPanel();
      runEvaluate();
    },
  }, options(recvChoices, draft.receiving_tank_id, { blank: true, blankLabel: '— None / Outbound —' }));

  const heelChk = draft.receiving_tank_id && draft.blend_mode === 'in_tank'
    ? h('label', { class: 'chy-heel-toggle', title: 'Include the receiving tank\'s projected balance and COA as a fixed heel stream' },
        h('input', {
          type: 'checkbox',
          checked: !!draft.include_heel,
          onchange: (e) => {
            draft.include_heel = e.target.checked;
            syncHeelComponent();
            fixStreamPairIndices();
            renderStreamsPanel();
            renderSolverPanel();
            runEvaluate();
          },
        }),
        'Include tank heel')
    : null;

  const gradeSel = h('select', {
    onchange: (e) => { draft.target_grade = e.target.value; },
  }, options(grades, draft.target_grade));

  const locSel = h('select', {
    onchange: (e) => { draft.location = e.target.value; },
  }, options(locations, draft.location));

  const profSel = h('select', {
    onchange: (e) => {
      draft.spec_profile = e.target.value;
      if (draft.spec_profile === 'CUSTOM' && !Object.keys(draft.custom_limits || {}).length) {
        openCustomLimitsDialog();
      }
      runEvaluate();
    },
  }, options(profiles.map((p) => [p.code, `${p.short_name} (${p.symbols})`]), draft.spec_profile));

  const sellInp = h('input', {
    type: 'text',
    class: 'num',
    style: { width: '82px' },
    value: draft.sell_price_per_bbl ?? '',
    placeholder: 'optional',
    title: 'Optional target sale value ($/bbl) to compute blend gross margin. Stored only in Charybdis, never on the shared schedule.',
    oninput: (e) => {
      const n = parseNumber(e.target.value);
      draft.sell_price_per_bbl = Number.isFinite(n) ? n : null;
      scheduleEvaluate();
    },
  });

  setChildren(els.configPanel,
    h('div', { class: 'chy-config-row' },
      h('div', { class: 'chy-f grow' }, h('label', {}, 'Blend Study Name'), nameInp),
      h('div', { class: 'chy-f' }, h('label', {}, 'Mode'), modeSel),
      h('div', { class: 'chy-f' }, h('label', {}, 'Target Date'), dateInp),
      h('div', { class: 'chy-f' }, h('label', {}, 'Receiving Tank'), recvSel),
      heelChk,
      h('div', { class: 'chy-f' }, h('label', {}, 'Grade'), gradeSel),
      h('div', { class: 'chy-f' }, h('label', {}, 'Location'), locSel),
      h('div', { class: 'chy-f' }, h('label', {}, 'Target Spec Profile'), profSel),
      h('button', {
        class: `btn ${customCount ? 'primary' : ''}`,
        style: { marginBottom: '1px' },
        title: 'Set custom contract min/max limits or tighten any Platts limit',
        onclick: openCustomLimitsDialog,
      }, customCount ? `Limits (${customCount})` : 'Custom limits…'),
      h('div', { class: 'chy-f' }, h('label', {}, 'Sell $/bbl'), sellInp)));
}

// ---------------------------------------------------------------- Rendering: Stream Builder

function renderStreamsPanel() {
  const tanks = ctx?.tanks || [];
  const tankQuickSel = h('select', {},
    h('option', { value: '' }, '+ Add Shore Tank stream…'),
    tanks.map((t) => {
      const c = t.coa;
      const specTxt = c
        ? `API ${c.api ?? '—'} · Visc ${c.visc50 ?? '—'} · S ${c.sulfur ?? '—'}%${c.freshness?.total_bbl > 0 ? ' ⚠ stale' : ''}`
        : 'no COA on file';
      return h('option', { value: t.id }, `${t.id} (${t.grade}) · pumpable ${fmtNum(t.pumpable_bbl)} bbl · ${specTxt}`);
    }));
  tankQuickSel.onchange = () => {
    const tk = tanks.find((x) => x.id === tankQuickSel.value);
    tankQuickSel.value = '';
    if (tk) addTankStream(tk);
  };

  const addBar = h('div', { class: 'chy-add-bar' },
    tankQuickSel,
    h('button', {
      class: 'btn',
      title: 'Pull a Vessel, Barge, Rail cut, Truck, Tank Transfer, or Counterparty Quality Average',
      onclick: openCarrierPickerModal,
    }, '+ Vessel / Barge / Rail / Truck…'),
    h('button', {
      class: 'btn',
      title: 'Drop a broker COA PDF/email or paste shorthand figures (e.g. API 21.4, Visc 50C 4.1, S 0.14)',
      onclick: openSpotStreamModal,
    }, '+ Spot / Broker COA…'));

  const rows = draft.components.map((c, idx) => {
    const evalComp = evalRes?.components?.[idx] || null;
    const isHeel = c.source_kind === 'HEEL';
    const qtyInp = h('input', {
      type: 'text',
      class: 'num chy-qty-inp',
      value: c.input_qty ?? c.volume_bbl ?? 0,
      disabled: isHeel,
      title: isHeel ? 'Tank heel volume comes from projected book balance on Target Date' : 'Enter quantity (supports 25k shorthand)',
      oninput: (e) => {
        const n = parseNumber(e.target.value);
        if (Number.isFinite(n) && n >= 0) {
          c.input_qty = n;
          if (c.input_unit === 'BBL') c.volume_bbl = n;
          scheduleEvaluate();
        }
      },
    });

    const unitSel = h('select', {
      class: 'chy-unit-sel',
      disabled: isHeel,
      onchange: (e) => {
        c.input_unit = e.target.value;
        scheduleEvaluate();
      },
    }, options([['BBL', 'bbl'], ['KB', 'kb'], ['MT', 'mt'], ['CARS', 'cars'], ['PCT', '%']], c.input_unit || 'BBL'));

    const maxInp = h('input', {
      type: 'text',
      class: 'num chy-bound-inp',
      value: c.max_bbl ?? '',
      disabled: isHeel,
      placeholder: 'no cap',
      title: 'Maximum barrels available from this stream (defaults to tank pumpable stock above min circulation)',
      oninput: (e) => {
        const n = parseNumber(e.target.value);
        c.max_bbl = Number.isFinite(n) && n >= 0 ? n : null;
        scheduleEvaluate();
      },
    });

    const costInp = h('input', {
      type: 'text',
      class: 'num chy-cost-inp',
      value: c.cost_per_bbl ?? '',
      placeholder: '$/bbl',
      title: 'Optional component cost ($/bbl) for blend economics and Min-Cost LP optimization',
      oninput: (e) => {
        const n = parseNumber(e.target.value);
        c.cost_per_bbl = Number.isFinite(n) ? n : null;
        scheduleEvaluate();
      },
    });

    const nameInp = h('input', {
      type: 'text',
      class: 'chy-stream-name',
      value: c.label || '',
      oninput: (e) => { c.label = e.target.value; },
    });

    const byK = Object.fromEntries((c.specs || []).map((s) => [s.key, s]));
    const chip = (lbl, val, cls = '') => (val != null && val !== '' ? h('span', { class: `chy-mini-spec ${cls}` }, `${lbl} `, h('b', {}, String(val))) : null);
    const hasSpecs = (c.specs || []).length > 0;

    return h('tr', { class: isHeel ? 'is-heel' : '', dataset: { idx } },
      h('td', {},
        h('div', { class: 'chy-stream-title' },
          h('span', { class: `chy-src-badge chy-src-${c.source_kind}` },
            c.source_kind === 'COUNTERPARTY_AVG' ? 'AVG' : (c.source_kind === 'ADHOC' ? 'SPOT' : c.source_kind)),
          nameInp),
        h('div', {
          class: 'chy-stream-specs',
          title: 'Click to inspect or edit COA specs on this stream',
          onclick: () => openEditStreamSpecsModal(c, idx),
        },
          hasSpecs
            ? [
                chip('API', byK.api?.value || evalComp?.api),
                chip('V50', byK.visc50?.value || evalComp?.visc50, evalComp?.visc_note ? 'warn' : ''),
                chip('S', byK.sulfur ? `${byK.sulfur.value}%` : null),
                chip('FP', byK.flash ? `${byK.flash.value}${byK.flash.unit || ''}` : null),
                chip('PP', byK.pour ? `${byK.pour.value}${byK.pour.unit || ''}` : null),
                chip('Al+Si', byK.alsi?.value),
                h('span', { class: 'chy-mini-spec' }, '✎ specs'),
              ]
            : h('span', { class: 'chy-mini-spec warn' }, '+ Enter COA specs…'))),
      h('td', { class: 'num' },
        h('button', {
          class: `chy-lock-btn ${c.is_fixed || isHeel ? 'locked' : ''}`,
          disabled: isHeel,
          title: c.is_fixed || isHeel ? 'Volume is locked during optimization (click to unlock)' : 'Click to lock this stream\'s volume during optimization',
          onclick: () => {
            c.is_fixed = !c.is_fixed;
            renderStreamsPanel();
          },
        }, c.is_fixed || isHeel ? '🔒' : '🔓')),
      h('td', { class: 'num' }, h('div', { class: 'chy-qty-group' }, qtyInp, unitSel)),
      h('td', { class: 'chy-share-cell num' },
        h('div', { dataset: { role: 'bbl' }, style: { fontWeight: '600' } }, `${fmtNum(evalComp?.volume_bbl ?? c.volume_bbl ?? 0)} bbl`),
        h('div', { class: 'small muted', dataset: { role: 'pct' } },
          `${(evalComp?.vol_pct ?? 0).toFixed(1)}% vol · ${(evalComp?.mass_pct ?? 0).toFixed(1)}% wt`),
        h('div', { class: 'chy-share-bar' },
          h('div', { dataset: { role: 'bar' }, style: { width: `${Math.min(100, evalComp?.vol_pct ?? 0)}%` } }))),
      h('td', { class: 'num' }, maxInp),
      h('td', { class: 'num' }, costInp),
      h('td', { class: 'num' },
        !isHeel
          ? h('button', {
              class: 'btn xs danger',
              title: 'Remove stream from blend',
              onclick: () => {
                draft.components.splice(idx, 1);
                fixStreamPairIndices();
                renderStreamsPanel();
                renderSolverPanel();
                runEvaluate();
              },
            }, '✕')
          : null));
  });

  setChildren(els.streamsPanel,
    h('h3', {},
      `Component Streams (${draft.components.length})`,
      h('span', { class: 'small muted' }, 'drop a COA PDF anywhere to add a spot parcel')),
    addBar,
    draft.components.length
      ? h('div', { style: { overflowX: 'auto' } },
          h('table', { class: 'chy-streams-table' },
            h('thead', {}, h('tr', {},
              h('th', {}, 'Stream & COA Specs'),
              h('th', { class: 'num', title: 'Lock volume during optimization' }, 'Lock'),
              h('th', { class: 'num' }, 'Quantity'),
              h('th', { class: 'num' }, 'Blend Share'),
              h('th', { class: 'num', title: 'Pumpable / parcel cap (bbl)' }, 'Max bbl'),
              h('th', { class: 'num', title: 'Optional $/bbl stream cost' }, 'Cost'),
              h('th', {}))),
            h('tbody', {}, rows)))
      : h('div', { class: 'empty' }, 'Add two or more Shore Tanks, Barges, Vessels, Rail cuts, or Spot COAs above to model a blend.'));
}

// ---------------------------------------------------------------- Rendering: Physics & Optimization Solvers

function renderSolverPanel() {
  const cfg = draft.model_config;
  const streamOpts = draft.components.map((c, i) => [String(i), `${i + 1}. ${c.label || c.source_kind}`]);

  const viscBasisSel = h('select', {
    onchange: (e) => { cfg.visc_basis = e.target.value; runEvaluate(); },
  }, options([
    ['vol', 'Volume Fraction (Refutas / OMS)'],
    ['mass', 'Mass Fraction (ASTM D7152)'],
  ], cfg.visc_basis));

  const flashMethodSel = h('select', {
    onchange: (e) => { cfg.flash_method = e.target.value; runEvaluate(); },
  }, options([
    ['ethyl', 'OMS Ethyl Index (x = -0.06)'],
    ['texaco', 'OMS Texaco Index (x = -0.07)'],
    ['min', 'Conservative Min'],
  ], cfg.flash_method));

  const pourMethodSel = h('select', {
    onchange: (e) => { cfg.pour_method = e.target.value; runEvaluate(); },
  }, options([
    ['ethyl', 'OMS Ethyl Index (x = 0.08)'],
    ['generic', 'OMS Generic ASTM D5949'],
    ['max', 'Conservative Max'],
  ], cfg.pour_method));

  // 2-Stream Target Ratio controls
  const selA = h('select', {
    disabled: streamOpts.length < 2,
    onchange: (e) => { solverState.twoA = Number(e.target.value); },
  }, options(streamOpts, String(solverState.twoA)));

  const selB = h('select', {
    disabled: streamOpts.length < 2,
    onchange: (e) => { solverState.twoB = Number(e.target.value); },
  }, options(streamOpts, String(solverState.twoB)));

  const propSel = h('select', {
    onchange: (e) => {
      solverState.targetKey = e.target.value;
      const defaults = { visc50: '180', sulfur: '0.47', api: '14.5', flash: '150', pour: '55', alsi: '50' };
      if (defaults[solverState.targetKey]) {
        solverState.targetVal = defaults[solverState.targetKey];
        targetValInp.value = solverState.targetVal;
      }
    },
  }, options([
    ['visc50', 'Viscosity @ 50°C (cSt)'],
    ['sulfur', 'Sulfur (wt%)'],
    ['api', 'API Gravity (°API)'],
    ['flash', 'Flash Point (°F)'],
    ['pour', 'Pour Point (°F)'],
    ['alsi', 'Al + Si (mg/kg)'],
  ], solverState.targetKey));

  const targetValInp = h('input', {
    type: 'text',
    class: 'num',
    style: { width: '74px' },
    value: solverState.targetVal,
    oninput: (e) => { solverState.targetVal = e.target.value; },
  });

  // Multi-Stream LP Optimizer controls
  const lpObjSel = h('select', {
    onchange: (e) => { solverState.lpObjective = e.target.value; },
  }, options([
    ['min_cost', 'Minimize $/bbl Blend Cost'],
    ['min_cutter', 'Minimize Light Cutterstock'],
    ['max_heavy', 'Maximize Heavy / Sour Absorption'],
    ['min_sulfur_giveaway', 'Minimize Sulfur Giveaway'],
  ], solverState.lpObjective));

  const totTargetInp = h('input', {
    type: 'text',
    class: 'num',
    style: { width: '92px' },
    value: draft.target_total_bbl ?? '',
    placeholder: 'current sum',
    title: 'Target total blend barrels (supports 50k shorthand; leave blank to keep current total volume)',
    oninput: (e) => {
      const n = parseNumber(e.target.value);
      draft.target_total_bbl = Number.isFinite(n) && n > 0 ? n : null;
    },
  });

  const railChk = h('label', { class: 'chy-heel-toggle', style: { paddingBottom: '3px' }, title: 'Round un-locked RAIL streams to whole 550-bbl railcars' },
    h('input', {
      type: 'checkbox',
      checked: solverState.wholeRailcars,
      onchange: (e) => { solverState.wholeRailcars = e.target.checked; },
    }),
    'Whole railcars');

  setChildren(els.solverPanel,
    h('h3', {}, 'Quality Models & Recipe Solvers', h('span', { class: 'small muted' }, 'Refutas · OMS indices · Simplex LP')),
    h('div', { class: 'chy-solver-body' },
      solverBanner
        ? h('div', { class: `chy-solver-msg ${solverBanner.kind || ''}` }, solverBanner.text)
        : null,
      h('div', { class: 'chy-solver-row' },
        h('div', { class: 'chy-solver-title' }, '1. Blending Correlation Basis'),
        h('div', { class: 'chy-f' }, h('label', {}, 'Viscosity'), viscBasisSel),
        h('div', { class: 'chy-f' }, h('label', {}, 'Flash Point'), flashMethodSel),
        h('div', { class: 'chy-f' }, h('label', {}, 'Pour Point'), pourMethodSel)),
      h('div', { class: 'chy-solver-row' },
        h('div', { class: 'chy-solver-title' },
          h('span', {}, '2. Two-Stream Exact Target Ratio (Algebraic Inversion)'),
          h('span', { class: 'small muted' }, 'holds other / heel streams fixed')),
        h('div', { class: 'chy-f' }, h('label', {}, 'Stream A'), selA),
        h('div', { class: 'chy-f' }, h('label', {}, 'Stream B'), selB),
        h('div', { class: 'chy-f' }, h('label', {}, 'Target Spec'), propSel),
        h('div', { class: 'chy-f' }, h('label', {}, 'Value'), targetValInp),
        h('button', {
          class: 'btn primary',
          disabled: draft.components.length < 2,
          onclick: async () => {
            const tv = parseNumber(solverState.targetVal);
            if (!Number.isFinite(tv)) { toast('Enter a numeric target value', { kind: 'warn' }); return; }
            try {
              const r = await post('/charybdis/calc/solve-ratio', {
                ...draft,
                comp_a_idx: solverState.twoA,
                comp_b_idx: solverState.twoB,
                target_key: solverState.targetKey,
                target_value: tv,
                sweep: { comp_a_idx: solverState.twoA, comp_b_idx: solverState.twoB },
              });
              draft.components = r.components;
              chartState.compA = solverState.twoA;
              chartState.compB = solverState.twoB;
              evalRes = r.evaluation_result;
              solverBanner = {
                kind: r.clamped ? 'warn' : '',
                text: r.note || `Solved exact ratio: ${(r.fraction_a * 100).toFixed(1)}% (${fmtNum(r.vol_a_bbl)} bbl) vs ${(r.fraction_b * 100).toFixed(1)}% (${fmtNum(r.vol_b_bbl)} bbl).`,
              };
              renderStreamsPanel();
              renderSolverPanel();
              renderRightColumn();
            } catch (err) {
              toast(err.message, { kind: 'error' });
            }
          },
        }, 'Solve Ratio')),
      h('div', { class: 'chy-solver-row' },
        h('div', { class: 'chy-solver-title' },
          h('span', {}, '3. Multi-Stream LP Optimizer (All Active Profile Limits)'),
          h('span', { class: 'small muted' }, 'respects 🔒 locks, max pumpable & safe fill')),
        h('div', { class: 'chy-f' }, h('label', {}, 'Objective'), lpObjSel),
        h('div', { class: 'chy-f' }, h('label', {}, 'Target Total bbl'), totTargetInp),
        railChk,
        h('button', {
          class: 'btn primary',
          disabled: draft.components.length < 2,
          onclick: async () => {
            try {
              const r = await post('/charybdis/calc/optimize', {
                ...draft,
                objective: solverState.lpObjective,
                whole_railcars: solverState.wholeRailcars,
                sweep: { comp_a_idx: chartState.compA, comp_b_idx: chartState.compB },
              });
              evalRes = r.evaluation_result;
              draft.components = evalRes.components.map((ec, i) => ({
                ...draft.components[i],
                volume_bbl: ec.volume_bbl,
                input_qty: ec.input_qty,
                input_unit: ec.input_unit,
              }));
              solverBanner = {
                kind: r.status === 'relaxed' ? 'warn' : '',
                text: r.message,
              };
              renderStreamsPanel();
              renderSolverPanel();
              renderRightColumn();
            } catch (err) {
              toast(err.message, { kind: 'error' });
            }
          },
        }, 'Optimize Blend'))));
}

// ---------------------------------------------------------------- Rendering: Right Column (KPIs, Scorecard, Sweep Chart)

function renderRightColumn() {
  if (!evalRes) {
    setChildren(els.rightCol, h('div', { class: 'panel empty' }, 'Calculating blend properties…'));
    return;
  }

  const hl = evalRes.headline || {};
  const ev = evalRes.evaluation || { status: 'pending', rows: [], alerts: [] };
  const econ = evalRes.economics;
  const hyd = evalRes.hydraulics;

  // 1. Action & Push Bar
  const pushBar = h('div', { class: 'panel chy-push-bar' },
    h('button', {
      class: 'btn primary',
      onclick: () => saveCurrentBlend('potential'),
    }, draft.id ? 'Save Changes' : 'Save Potential Blend'),
    h('button', {
      class: 'btn',
      title: 'Save stream shares as a reusable % recipe template',
      onclick: () => saveCurrentBlend('template'),
    }, 'Save % Template'),
    h('button', {
      class: 'btn',
      title: 'Push as a Potential/Firm Tank Transfer, Outbound Movement, or Tank Allocation on HELM',
      onclick: openPushToScheduleModal,
    }, 'Push to Schedule…'),
    h('div', { class: 'spacer' }),
    (hl.api != null || hl.visc50 != null)
      ? h('button', {
          class: 'btn',
          title: 'Send blended API, SG, Viscosity and total volume to the Adjustments calculator',
          onclick: () => routeToMainAdjust({
            api: hl.api,
            sg: hl.sg,
            visc: hl.visc50,
            qtyBbl: evalRes.total_bbl,
            label: `${draft.name} (${draft.blend_code || 'Charybdis'})`,
          }),
        }, 'Adjustments →')
      : null);

  // 2. Headline 6-KPI Grid
  const stCls = ev.status === 'fail' ? 'fail' : (ev.status === 'warn' ? 'warn' : 'ok');
  const kpiGrid = h('div', { class: 'chy-kpi-grid' },
    h('div', { class: 'chy-kpi accent' },
      h('span', { class: 'k-lbl' }, 'Total Blend Volume'),
      h('span', { class: 'k-val' }, `${fmtNum(evalRes.total_bbl)} bbl`),
      h('span', { class: 'k-sub' }, `${fmtNum(evalRes.total_mt, 1)} mt${hyd ? ` · ${hyd.fill_pct ?? '—'}% of ${hyd.receiving_tank_id}` : ''}`)),
    h('div', { class: `chy-kpi ${ev.by_key?.visc50?.status === 'fail' ? 'fail' : 'accent'}` },
      h('span', { class: 'k-lbl' }, 'Refutas Visc @ 50°C'),
      h('span', { class: 'k-val' }, hl.visc50 != null ? `${fmtNum(hl.visc50, 1)} cSt` : '—'),
      h('span', { class: 'k-sub' }, hl.vbi50 != null ? `VBI ${hl.vbi50} · Linear ${fmtNum(hl.visc50_linear, 1)} cSt` : 'awaiting viscosity')),
    h('div', { class: `chy-kpi ${ev.by_key?.density_api?.status === 'fail' || ev.by_key?.api?.status === 'fail' ? 'fail' : ''}` },
      h('span', { class: 'k-lbl' }, 'API / Density @ 15°C'),
      h('span', { class: 'k-val' }, hl.api != null ? `${hl.api.toFixed(2)} °API` : '—'),
      h('span', { class: 'k-sub' }, hl.sg != null ? `SG ${hl.sg.toFixed(4)} · ${hl.density} kg/m³` : '')),
    h('div', { class: `chy-kpi ${ev.by_key?.sulfur?.status === 'fail' ? 'fail' : (ev.by_key?.sulfur?.status === 'warn' ? 'warn' : 'ok')}` },
      h('span', { class: 'k-lbl' }, 'Blended Sulfur'),
      h('span', { class: 'k-val' }, hl.sulfur != null ? `${hl.sulfur.toFixed(3)} wt%` : '—'),
      h('span', { class: 'k-sub' }, `Al+Si ${hl.alsi ?? '—'} ppm · CCAI ${hl.ccai ? Math.round(hl.ccai) : '—'}`)),
    h('div', { class: `chy-kpi ${ev.by_key?.flash?.status === 'fail' || ev.by_key?.pour?.status === 'fail' ? 'fail' : ''}` },
      h('span', { class: 'k-lbl' }, 'Flash & Pour (OMS)'),
      h('span', { class: 'k-val' }, hl.flash_f != null ? `${hl.flash_f.toFixed(1)} °F` : '—'),
      h('span', { class: 'k-sub' },
        `${hl.flash_c != null ? `(${hl.flash_c.toFixed(1)} °C)` : ''} · Pour ${hl.pour_f != null ? `${hl.pour_f.toFixed(1)} °F` : '—'}`)),
    h('div', { class: `chy-kpi ${stCls}` },
      h('span', { class: 'k-lbl' }, econ?.avg_cost_per_bbl != null ? 'Blend Economics' : 'Spec Status'),
      h('span', { class: 'k-val' },
        econ?.avg_cost_per_bbl != null
          ? `$${econ.avg_cost_per_bbl.toFixed(2)}/bbl`
          : ({ ok: '✓ ON-SPEC', warn: '⚠ NEAR LIMIT', fail: '✗ OFF-SPEC', pending: 'PENDING' }[ev.status] || ev.status)),
      h('span', { class: 'k-sub' },
        econ?.margin_per_bbl != null
          ? `Margin ${econ.margin_per_bbl >= 0 ? '+' : '−'}$${Math.abs(econ.margin_per_bbl).toFixed(2)}/bbl ($${fmtNum(econ.margin_total_usd)})`
          : (econ?.avg_cost_per_mt != null ? `$${fmtNum(econ.avg_cost_per_mt, 2)}/mt · $${fmtNum(econ.total_cost_usd)}` : evalRes.profile?.short_name || ''))));

  // 3. Specification Scorecard + Receiving Tank Hydraulic Meter
  const tankBar = hyd
    ? h('div', { class: 'chy-tank-bar-box' },
        h('div', { class: 'chy-tank-bar-head' },
          h('span', {}, h('b', {}, `Tank ${hyd.receiving_tank_id}`), ` after blend: ${fmtNum(hyd.final_tank_bbl)} / ${fmtNum(hyd.gross_safe_fill)} bbl gross`),
          h('span', { class: hyd.over_gross_bbl > 0 ? 'neg' : 'muted' },
            hyd.over_gross_bbl > 0
              ? `OVER SAFE FILL +${fmtNum(hyd.over_gross_bbl)} bbl`
              : `Ullage left: ${fmtNum(hyd.ullage_remaining_bbl)} bbl${hyd.est_fill_hours ? ` · ~${hyd.est_fill_hours}h pump` : ''}`)),
        h('div', { class: 'meter' },
          h('div', {
            class: `fill ${hyd.over_gross_bbl > 0 ? 'danger' : (hyd.final_tank_bbl < hyd.min_circ ? 'warn' : '')}`,
            style: { width: `${Math.min(100, Math.max(0, hyd.fill_pct || 0))}%` },
          }),
          hyd.gross_safe_fill > 0
            ? h('div', { class: 'circ', style: { left: `${(hyd.min_circ / hyd.gross_safe_fill) * 100}%` } })
            : null))
    : null;

  const badgePair = {
    ok: ['ok', '✓ All checked specs pass'],
    warn: ['warn', '⚠ Guard-band / operational caution'],
    fail: ['danger', `✗ ${ev.breaches?.length || 1} breach${(ev.breaches?.length || 1) > 1 ? 'es' : ''}`],
    pending: ['', 'Add stream specs'],
  }[ev.status] || ['', ev.status];

  const scorecardPanel = h('div', { class: 'panel' },
    h('h3', {},
      `Spec Scorecard · ${evalRes.profile?.name || ''}`,
      h('span', { class: `pill ${badgePair[0]}`, style: { marginLeft: 'auto' } }, badgePair[1])),
    tankBar,
    h('div', { style: { padding: '8px 10px' } },
      ev.alerts?.length
        ? h('div', { class: 'platts-alerts' },
            ev.alerts.map((a) => h('div', { class: `platts-alert ${a.severity}` }, a.text)))
        : null,
      ev.rows?.length
        ? h('table', { class: 'sub platts-table', style: { width: '100%' } },
            h('thead', {}, h('tr', {},
              h('th', {}, 'Property'),
              h('th', { class: 'num' }, 'Predicted Blend'),
              h('th', { class: 'num' }, 'Target Limit'),
              h('th', {}, 'Status'))),
            h('tbody', {}, ev.rows.map((r) => h('tr', { class: `row-${r.status}` },
              h('td', {}, r.label),
              h('td', { class: 'num val' }, h('b', {}, r.reading)),
              h('td', { class: 'num muted' }, r.limit),
              h('td', {}, h('span', { class: `platts-st ${r.status}` },
                { ok: 'PASS', warn: 'NEAR', slider: 'SLIDER', fail: 'OFF-SPEC' }[r.status] || r.status))))))
        : h('div', { class: 'small muted' },
            draft.spec_profile === 'CUSTOM'
              ? 'Click "Custom limits…" above to define min/max contract targets.'
              : 'Enter COA specs on your blend streams to evaluate against this profile.'),
      evalRes.predicted_specs?.length
        ? h('details', { style: { marginTop: '8px' } },
            h('summary', { class: 'small muted', style: { cursor: 'pointer', fontWeight: '600' } },
              `All predicted COA properties (${evalRes.predicted_specs.length})`),
            h('div', { class: 'coa-spec-pills', style: { marginTop: '6px' } },
              evalRes.predicted_specs.map((s) => h('span', { class: 'spec-chip' },
                h('span', { class: 'k' }, s.label), ' ', h('b', {}, s.value), s.unit ? ` ${s.unit}` : ''))))
        : null));

  // 4. Interactive SVG Mixing-Ratio Sensitivity Sweep Chart
  const sweepPanel = renderSweepChartPanel(evalRes.sweep);

  setChildren(els.rightCol, pushBar, kpiGrid, scorecardPanel, sweepPanel);
}

function renderSweepChartPanel(sweep) {
  if (!sweep || !sweep.points?.length || draft.components.length < 2) {
    return null;
  }

  const streamOpts = draft.components.map((c, i) => [String(i), `${i + 1}. ${c.label || c.source_kind}`]);
  const metricMeta = {
    visc50: { label: 'Viscosity @ 50°C (cSt)', unit: 'cSt', dp: 1, ruleKey: 'visc50' },
    sulfur: { label: 'Sulfur (wt%)', unit: 'wt%', dp: 3, ruleKey: 'sulfur' },
    api: { label: 'API Gravity (°API)', unit: '°API', dp: 2, ruleKey: 'api' },
    flash_f: { label: 'Flash Point (°F)', unit: '°F', dp: 1, ruleKey: 'flash' },
    pour_f: { label: 'Pour Point (°F)', unit: '°F', dp: 1, ruleKey: 'pour' },
    cost_per_bbl: { label: 'Blend Cost ($/bbl)', unit: '$/bbl', dp: 2, ruleKey: null },
  };
  const mInfo = metricMeta[chartState.metric] || metricMeta.visc50;

  const controls = h('div', { class: 'chy-chart-controls' },
    h('span', { class: 'bar-label' }, 'Sweep'),
    h('select', {
      onchange: (e) => {
        chartState.compA = Number(e.target.value);
        if (chartState.compA === chartState.compB) chartState.compB = chartState.compA === 0 ? 1 : 0;
        runEvaluate();
      },
    }, options(streamOpts, String(chartState.compA))),
    h('span', { class: 'muted' }, 'vs'),
    h('select', {
      onchange: (e) => {
        chartState.compB = Number(e.target.value);
        if (chartState.compB === chartState.compA) chartState.compA = chartState.compB === 0 ? 1 : 0;
        runEvaluate();
      },
    }, options(streamOpts, String(chartState.compB))),
    h('span', { class: 'spacer' }),
    h('select', {
      onchange: (e) => { chartState.metric = e.target.value; renderRightColumn(); },
    }, options(Object.entries(metricMeta).map(([k, v]) => [k, v.label]), chartState.metric)));

  const pts = sweep.points.filter((p) => p[chartState.metric] != null);
  if (pts.length < 2) {
    return h('div', { class: 'panel' },
      h('h3', {}, 'Mixing-Ratio Sensitivity Sweep'),
      controls,
      h('div', { class: 'empty small' }, `Selected streams do not report ${mInfo.label}.`));
  }

  const W = 520, H = 195, padL = 48, padR = 16, padT = 14, padB = 28;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const yVals = pts.map((p) => p[chartState.metric]);
  if (chartState.metric === 'visc50') {
    pts.forEach((p) => { if (p.visc50_linear != null) yVals.push(p.visc50_linear); });
  }
  let yMin = Math.min(...yVals);
  let yMax = Math.max(...yVals);
  const span = yMax - yMin || Math.max(1, Math.abs(yMax) * 0.1);
  yMin = Math.max(chartState.metric === 'pour_f' || chartState.metric === 'api' ? -40 : 0, yMin - span * 0.12);
  yMax += span * 0.12;

  const xOf = (pct) => padL + (pct / 100) * plotW;
  const yOf = (val) => padT + plotH - ((val - yMin) / (yMax - yMin || 1)) * plotH;

  const mainPath = pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.pct_a).toFixed(1)},${yOf(p[chartState.metric]).toFixed(1)}`).join(' ');
  const linPath = chartState.metric === 'visc50'
    ? pts.filter((p) => p.visc50_linear != null).map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.pct_a).toFixed(1)},${yOf(p.visc50_linear).toFixed(1)}`).join(' ')
    : null;

  const curX = xOf(Math.max(0, Math.min(100, sweep.current_pct_a)));

  const gridLines = [0, 0.25, 0.5, 0.75, 1].map((f) => {
    const v = yMin + f * (yMax - yMin);
    const y = yOf(v);
    return [
      svg('line', { x1: padL, y1: y, x2: W - padR, y2: y, stroke: '#e2e8f0', 'stroke-width': 1 }),
      svg('text', { x: padL - 5, y: y + 3.5, 'text-anchor': 'end', fill: '#64748b', 'font-size': '10' }, fmtNum(v, mInfo.dp === 3 ? 2 : mInfo.dp)),
    ];
  });

  const xTicks = [0, 25, 50, 75, 100].map((pct) => svg('text', {
    x: xOf(pct), y: H - 7, 'text-anchor': 'middle', fill: '#64748b', 'font-size': '10',
  }, `${pct}%`));

  const dots = pts.map((p) => {
    const color = p.status === 'fail' ? '#dc2626' : (p.status === 'warn' ? '#d97706' : '#16a34a');
    const c = svg('circle', {
      cx: xOf(p.pct_a),
      cy: yOf(p[chartState.metric]),
      r: 3.4,
      fill: color,
      stroke: '#fff',
      'stroke-width': 1,
      style: 'cursor:pointer',
    }, svg('title', {}, `${p.pct_a}% ${sweep.label_a} (${fmtNum(p.vol_a_bbl)} bbl) / ${(100 - p.pct_a).toFixed(0)}% ${sweep.label_b}: ${fmtNum(p[chartState.metric], mInfo.dp)} ${mInfo.unit} (${p.status.toUpperCase()}) — click to apply this mix`));
    c.addEventListener('click', () => {
      draft.components[sweep.comp_a_idx].volume_bbl = p.vol_a_bbl;
      draft.components[sweep.comp_a_idx].input_qty = p.vol_a_bbl;
      draft.components[sweep.comp_a_idx].input_unit = 'BBL';
      draft.components[sweep.comp_b_idx].volume_bbl = p.vol_b_bbl;
      draft.components[sweep.comp_b_idx].input_qty = p.vol_b_bbl;
      draft.components[sweep.comp_b_idx].input_unit = 'BBL';
      renderStreamsPanel();
      runEvaluate();
    });
    return c;
  });

  const chartSvg = svg('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chy-svg' },
    gridLines,
    xTicks,
    linPath
      ? svg('path', { d: linPath, fill: 'none', stroke: '#94a3b8', 'stroke-width': 1.5, 'stroke-dasharray': '4 3' })
      : null,
    svg('path', { d: mainPath, fill: 'none', stroke: '#2563eb', 'stroke-width': 2.3 }),
    svg('line', { x1: curX, y1: padT, x2: curX, y2: padT + plotH, stroke: '#0f172a', 'stroke-width': 1.3, 'stroke-dasharray': '3 2' }),
    dots);

  return h('div', { class: 'panel' },
    h('h3', {},
      'Mixing-Ratio Sensitivity Sweep',
      h('span', { class: 'small muted' }, 'click any point to apply ratio · green = pass, red = off-spec')),
    controls,
    h('div', { class: 'chy-chart-wrap' }, chartSvg),
    h('div', { class: 'chy-chart-foot' },
      h('span', {}, `0% ${sweep.label_a} (100% ${sweep.label_b})`),
      chartState.metric === 'visc50'
        ? h('span', {}, 'Solid blue: Refutas VBI · Dashed grey: Naive linear mix')
        : h('span', {}, `Current share: ${sweep.current_pct_a}% ${sweep.label_a}`),
      h('span', {}, `100% ${sweep.label_a}`)));
}

// ---------------------------------------------------------------- Save, Library, Compare & Backcast

async function saveCurrentBlend(targetStatus = null) {
  if (!draft.components.length) {
    toast('Add at least one stream before saving', { kind: 'warn' });
    return;
  }
  const payload = { ...draft };
  if (targetStatus === 'template') {
    payload.status = 'template';
    const tot = evalRes?.total_bbl || draft.components.reduce((s, c) => s + (c.volume_bbl || 0), 0) || 1;
    payload.components = draft.components.map((c, idx) => {
      const pct = evalRes?.components?.[idx]?.vol_pct ?? round2(100 * (c.volume_bbl || 0) / tot);
      return { ...c, input_qty: Number(pct.toFixed(2)), input_unit: 'PCT' };
    });
  } else if (targetStatus) {
    payload.status = targetStatus;
  }

  try {
    const saved = draft.id
      ? await put(`/blends/${draft.id}`, payload)
      : await post('/blends', payload);
    loadSavedIntoDraft(saved, false);
    await refreshBoard();
    await loadBlendsLibrary();
    renderAll();
    toast(`Saved ${saved.blend_code} (${saved.status === 'template' ? '% Template' : saved.name})`);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function round2(n) {
  return Math.round(n * 100) / 100;
}

function loadSavedIntoDraft(b, switchToWb = true) {
  draft = {
    id: b.id,
    blend_code: b.blend_code,
    name: b.name,
    status: b.status,
    blend_mode: b.blend_mode,
    target_date: b.target_date,
    location: b.location,
    target_grade: b.target_grade,
    spec_profile: b.spec_profile,
    custom_limits: b.custom_limits || {},
    model_config: b.model_config || { visc_basis: 'vol', flash_method: 'ethyl', pour_method: 'ethyl', censored_mode: 'at_limit' },
    receiving_tank_id: b.receiving_tank_id || '',
    include_heel: !!b.include_heel,
    target_total_bbl: b.target_total_bbl,
    sell_price_per_bbl: b.sell_price_per_bbl,
    movement_id: b.movement_id,
    move_code: b.move_code,
    notes: b.notes || '',
    components: (b.raw_components || b.components || []).map((c) => ({
      source_kind: c.source_kind,
      tank_id: c.tank_id,
      delivery_unit_id: c.delivery_unit_id,
      coa_id: c.coa_id,
      label: c.label,
      volume_bbl: c.volume_bbl,
      input_qty: c.input_qty ?? c.volume_bbl,
      input_unit: c.input_unit || 'BBL',
      min_bbl: c.min_bbl,
      max_bbl: c.max_bbl,
      is_fixed: !!c.is_fixed,
      cost_per_bbl: c.cost_per_bbl,
      specs: c.specs || [],
    })),
  };
  fixStreamPairIndices();
  if (switchToWb) {
    subMode = 'workbench';
    solverBanner = null;
    renderAll();
    runEvaluate();
  }
}

function renderLibrary() {
  const q = libFilter.q.trim().toLowerCase();
  const filtered = blendsList.filter((b) => {
    if (libFilter.status && b.status !== libFilter.status) return false;
    if (q) {
      const hay = `${b.blend_code} ${b.name} ${b.target_grade || ''} ${b.receiving_tank_id || ''} ${b.move_code || ''} ${(b.components || []).map((c) => c.label).join(' ')}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const selCount = libFilter.selected.size;
  const toolbar = h('div', { class: 'panel chy-lib-toolbar' },
    h('div', { class: 'group seg' },
      [['', 'All'], ['potential', 'Potential'], ['template', 'Templates (%)'], ['scheduled', 'Scheduled'], ['executed', 'Executed'], ['archived', 'Archived']].map(([st, lbl]) =>
        h('button', {
          class: `toggle-pill ${libFilter.status === st ? 'on' : ''}`,
          onclick: () => { libFilter.status = st; renderLibrary(); },
        }, lbl))),
    h('input', {
      type: 'search',
      placeholder: 'Search blends, tanks, move codes…',
      value: libFilter.q,
      oninput: (e) => { libFilter.q = e.target.value; renderLibrary(); },
    }),
    selCount >= 2
      ? h('button', {
          class: 'btn primary',
          onclick: () => openCompareModal([...libFilter.selected]),
        }, `Compare Selected (${selCount})`)
      : h('span', { class: 'small muted' }, 'Tick 2–4 blends to compare side-by-side'),
    h('div', { class: 'spacer' }),
    h('span', { class: 'small muted' }, `${filtered.length} saved blend${filtered.length === 1 ? '' : 's'}`));

  const rows = filtered.map((b) => {
    const hl = b.headline || {};
    const st = b.evaluation?.status || 'pending';
    const checked = libFilter.selected.has(b.id);
    const recipeTxt = (b.components || [])
      .filter((c) => c.volume_bbl > 0)
      .map((c) => `${c.label}: ${b.status === 'template' ? `${c.vol_pct.toFixed(0)}%` : `${(c.volume_bbl / 1000).toFixed(1)}kb`}`)
      .join(' + ');

    return h('tr', {},
      h('td', {},
        h('input', {
          type: 'checkbox',
          checked,
          onchange: (e) => {
            if (e.target.checked) libFilter.selected.add(b.id);
            else libFilter.selected.delete(b.id);
            renderLibrary();
          },
        }),
        h('button', {
          class: `chy-pin-btn ${b.pinned ? 'pinned' : ''}`,
          title: b.pinned ? 'Unpin blend' : 'Pin to top of library',
          onclick: async () => {
            await put(`/blends/${b.id}`, { pinned: !b.pinned });
            await loadBlendsLibrary();
          },
        }, '★')),
      h('td', { class: 'nowrap' },
        h('span', { class: 'chy-code-pill' }, b.blend_code),
        h('div', { class: 'small muted' }, fmtDate(b.target_date, true))),
      h('td', {},
        h('div', { style: { fontWeight: '600' } },
          b.name,
          ' ',
          h('span', { class: 'pill', style: { marginLeft: '4px' } }, b.status)),
        h('div', { class: 'small muted' }, recipeTxt || 'No streams'),
        b.has_drift
          ? h('div', { style: { marginTop: '4px', display: 'flex', gap: '6px', alignItems: 'center', flexWrap: 'wrap' } },
              h('span', { class: 'chy-drift-pill', title: b.drift_items.map((d) => d.reason).join('\n') },
                `⚠ ${b.drift_items[0].reason}`),
              h('button', {
                class: 'btn xs',
                title: 'Update this blend\'s snapshotted tank COAs to today\'s latest tank certificates',
                onclick: async () => {
                  await post(`/blends/${b.id}/refresh-live`);
                  await loadBlendsLibrary();
                  toast(`Refreshed ${b.blend_code} with latest shore tank COAs`);
                },
              }, 'Refresh Live COAs'))
          : null,
        b.backcast
          ? h('div', { class: 'chy-backcast-chips' },
              h('span', { class: 'small muted' }, `Lab (${b.backcast.tank_id} · ${fmtDate(b.backcast.sample_date)}):`),
              b.backcast.deltas.slice(0, 4).map((d) =>
                d.delta != null
                  ? h('span', { class: 'chy-bc-chip' }, `${d.label.split(' ')[0]} ${d.actual} (${d.delta >= 0 ? '+' : ''}${d.delta})`)
                  : null))
          : null),
      h('td', { class: 'num nowrap' },
        h('b', {}, b.status === 'template' ? '100% Basis' : `${fmtNum(b.total_bbl)} bbl`),
        b.receiving_tank_id ? h('div', { class: 'small muted' }, `→ Tank ${b.receiving_tank_id}`) : null),
      h('td', { class: 'num nowrap' }, hl.api != null ? `${hl.api.toFixed(2)}°` : '—'),
      h('td', { class: 'num nowrap' }, hl.visc50 != null ? `${fmtNum(hl.visc50, 1)} cSt` : '—'),
      h('td', { class: 'num nowrap' }, hl.sulfur != null ? `${hl.sulfur.toFixed(3)}%` : '—'),
      h('td', { class: 'num nowrap' }, hl.flash_f != null ? `${hl.flash_f.toFixed(0)} °F` : '—'),
      h('td', { class: 'num nowrap' }, b.economics?.avg_cost_per_bbl != null ? `$${b.economics.avg_cost_per_bbl.toFixed(2)}` : '—'),
      h('td', { class: 'nowrap' },
        h('span', { class: `platts-st ${st}` }, { ok: 'PASS', warn: 'NEAR', fail: 'OFF-SPEC', pending: '—' }[st] || st),
        b.move_code
          ? h('div', {}, h('button', {
              class: 'linkbtn small',
              onclick: () => routeToMainMovement(b.movement_id),
            }, b.move_code))
          : null),
      h('td', { class: 'nowrap num' },
        h('div', { style: { display: 'inline-flex', gap: '4px' } },
          h('button', {
            class: 'btn xs primary',
            onclick: () => loadSavedIntoDraft(b, true),
          }, 'Open'),
          h('button', {
            class: 'btn xs',
            title: b.status === 'template' ? 'Instantiate % template at a chosen barrel size' : 'Clone & scale blend',
            onclick: () => openDuplicateScaleDialog(b),
          }, b.status === 'template' ? 'Scale…' : 'Clone'),
          h('button', {
            class: 'btn xs',
            title: 'Link an actual post-blend shore tank lab COA to track prediction accuracy',
            onclick: () => openBackcastModal(b),
          }, 'Backcast'),
          h('button', {
            class: 'btn xs danger',
            onclick: async () => {
              if (await confirmDialog(`Delete saved blend ${b.blend_code} (${b.name})?`, { okLabel: 'Delete', danger: true })) {
                await del(`/blends/${b.id}`);
                libFilter.selected.delete(b.id);
                if (draft.id === b.id) { draft.id = null; draft.blend_code = null; }
                await refreshBoard();
                await loadBlendsLibrary();
              }
            },
          }, '✕'))));
  });

  setChildren(els.libWrap,
    toolbar,
    h('div', { class: 'panel' },
      filtered.length
        ? h('div', { style: { overflowX: 'auto' } },
            h('table', { class: 'grid chy-lib-table' },
              h('thead', {}, h('tr', {},
                h('th', { style: { width: '54px' } }, ''),
                h('th', {}, 'Code'),
                h('th', {}, 'Blend Recipe & Freshness'),
                h('th', { class: 'num' }, 'Volume'),
                h('th', { class: 'num' }, 'API'),
                h('th', { class: 'num' }, 'Visc 50°C'),
                h('th', { class: 'num' }, 'Sulfur'),
                h('th', { class: 'num' }, 'Flash'),
                h('th', { class: 'num' }, '$/bbl'),
                h('th', {}, 'Spec / Move'),
                h('th', { class: 'num' }, 'Actions'))),
              h('tbody', {}, rows)))
        : h('div', { class: 'empty' }, 'No potential blends or templates saved yet — build a study in the Workbench and click "Save Potential Blend".')));
}

// ---------------------------------------------------------------- Modals: Carrier Picker, Spot COA, Stream Specs, Custom Limits, Push, Compare, Backcast

function openCarrierPickerModal() {
  let tab = 'units'; // 'units' | 'moves' | 'avg'
  let q = '';
  let typeFilter = '';

  const listHost = h('div', { class: 'chy-picker-list' });
  const searchInp = h('input', {
    type: 'search',
    placeholder: 'Filter by barge/vessel/railcar, counterparty, grade, move code…',
    style: { flex: '1 1 240px' },
    oninput: (e) => { q = e.target.value.toLowerCase(); drawList(); },
  });
  const typeSel = h('select', {
    onchange: (e) => { typeFilter = e.target.value; drawList(); },
  }, options([
    ['BARGE', 'Barges'],
    ['VESSEL', 'Vessels'],
    ['RAIL', 'Rail'],
    ['TRUCK', 'Trucks'],
    ['TRANSFER', 'Transfers'],
  ], '', { blank: true, blankLabel: 'All carriers' }));

  const tabBar = h('div', { class: 'chy-picker-tabs' });
  let closeModalFn = null;

  function drawTabs() {
    setChildren(tabBar,
      [['units', `Carrier COA Objects (${ctx?.delivery_units?.length || 0})`],
       ['moves', `Scheduled Moves (${ctx?.ununitized_movements?.length || 0})`],
       ['avg', `Counterparty Quality Avgs (${ctx?.counterparty_composites?.length || 0})`]].map(([k, lbl]) =>
        h('button', {
          class: `toggle-pill ${tab === k ? 'on' : ''}`,
          onclick: () => { tab = k; drawTabs(); drawList(); },
        }, lbl)));
  }

  function drawList() {
    if (tab === 'units') {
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
            draft.components.push({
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
            fixStreamPairIndices();
            renderStreamsPanel();
            renderSolverPanel();
            runEvaluate();
            closeModalFn?.();
          },
        }, '+ Add Stream'))) : h('div', { class: 'empty small' }, 'No matching carrier COA objects.'));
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
            `${m.counterparty || m.description || '—'} · ${m.grade || '—'} · ${m.volume_bbl ? `${fmtNum(m.volume_bbl)} bbl` : 'vol open'} (no COA filed yet — pair with Counterparty Avg or type specs)`)),
        h('button', {
          class: 'btn xs primary',
          onclick: () => {
            const isRail = m.unit_type === 'RAIL';
            const vol = m.volume_bbl || (isRail ? 5500 : 25000);
            // Auto-prefill specs from matching counterparty composite if available!
            const cpFirst = (m.counterparty || '').split('/')[0].trim().toLowerCase();
            const matchAvg = cpFirst
              ? (ctx?.counterparty_composites || []).find((a) => a.counterparty.toLowerCase() === cpFirst)
              : null;
            draft.components.push({
              source_kind: m.unit_type,
              label: `${m.transport && m.transport !== 'TBN' ? m.transport : m.move_code}${m.counterparty ? ` (${m.counterparty})` : ''}`,
              volume_bbl: vol,
              input_qty: isRail ? Math.max(1, Math.round(vol / 550)) : vol,
              input_unit: isRail ? 'CARS' : 'BBL',
              max_bbl: m.volume_bbl || null,
              is_fixed: false,
              specs: matchAvg?.specs || [],
            });
            fixStreamPairIndices();
            renderStreamsPanel();
            renderSolverPanel();
            runEvaluate();
            if (matchAvg) toast(`Pre-filled ${matchAvg.label} quality onto ${m.move_code}`);
            closeModalFn?.();
          },
        }, '+ Add Stream'))) : h('div', { class: 'empty small' }, 'No un-unitized movements matching filter.'));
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
            draft.components.push({
              source_kind: 'COUNTERPARTY_AVG',
              label: a.label,
              volume_bbl: 25000,
              input_qty: 25,
              input_unit: 'KB',
              is_fixed: false,
              specs: a.specs || [],
            });
            fixStreamPairIndices();
            renderStreamsPanel();
            renderSolverPanel();
            runEvaluate();
            closeModalFn?.();
          },
        }, '+ Add Composite'))) : h('div', { class: 'empty small' }, 'Record delivery unit COAs on movements to build historical counterparty composites.'));
    }
  }

  drawTabs();
  drawList();
  closeModalFn = openModal({
    title: 'Pull Vessel, Barge, Rail, Truck or Counterparty Stream',
    wide: true,
    body: h('div', {},
      tabBar,
      h('div', { style: { display: 'flex', gap: '6px', marginBottom: '8px' } }, searchInp, typeSel),
      listHost),
    actions: [{ label: 'Close' }],
  });
}

async function handleSpotCoaFile(file) {
  try {
    const form = new FormData();
    form.append('file', file, file.name);
    const parsed = await api('/charybdis/calc/parse-coa', { method: 'POST', form });
    const vol = parsed.volume_bbl || 25000;
    draft.components.push({
      source_kind: 'ADHOC',
      label: parsed.label || file.name,
      volume_bbl: vol,
      input_qty: vol,
      input_unit: 'BBL',
      is_fixed: false,
      specs: parsed.specs || [],
    });
    fixStreamPairIndices();
    subMode = 'workbench';
    renderAll();
    await runEvaluate();
    toast(`Added "${parsed.label}" (${(parsed.specs || []).length} specs read from ${file.name})`);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function openSpotStreamModal() {
  const lblInp = h('input', { type: 'text', placeholder: 'e.g. Spot VGO Offer — Vitol Barge', style: { width: '100%' } });
  const volInp = h('input', { type: 'text', class: 'num', value: '25,000', placeholder: 'barrels' });
  const costInp = h('input', { type: 'text', class: 'num', placeholder: 'optional $/bbl' });
  const txtArea = h('textarea', {
    rows: 5,
    style: { width: '100%', fontFamily: 'var(--mono)', fontSize: '12px' },
    placeholder: 'Paste broker email specs or type shorthand, e.g.:\nAPI 21.4, Visc 50C 4.2, S 0.14, Flash 158F, Pour 15F, Al+Si 8, MCR 0.45, Aniline 184F',
  });

  let closeFn = null;
  closeFn = openModal({
    title: 'Add Spot / Broker Offer Stream',
    wide: true,
    body: h('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
      h('div', {
        class: 'dropzone compact',
        onclick: () => { closeFn?.(); els.filePicker.click(); },
      }, h('b', {}, 'Click to pick a COA PDF / .msg / .xlsx file'), ' — or paste figures below (nothing is filed to the schedule vault)'),
      h('div', { style: { display: 'grid', gridTemplateColumns: '2fr 1fr 1fr', gap: '8px' } },
        h('div', { class: 'chy-f' }, h('label', {}, 'Stream Label'), lblInp),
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
          draft.components.push({
            source_kind: 'ADHOC',
            label: lblInp.value.trim() || parsed.label,
            volume_bbl: vol,
            input_qty: vol,
            input_unit: 'BBL',
            cost_per_bbl: Number.isFinite(cost) ? cost : null,
            is_fixed: false,
            specs: parsed.specs,
          });
          fixStreamPairIndices();
          renderStreamsPanel();
          renderSolverPanel();
          runEvaluate();
        },
      },
    ],
  });
}

function openEditStreamSpecsModal(comp) {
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
        'Changes here apply to this Charybdis blend study without altering the master tank/barge certificate.'),
      h('table', { class: 'sub coa-specs', style: { width: '100%' } },
        h('thead', {}, h('tr', {}, h('th', {}, 'Property'), h('th', {}, 'Value'), h('th', {}, 'Unit'), h('th', {}))),
        tbody),
      h('div', { style: { marginTop: '8px' } },
        h('button', { class: 'btn xs', onclick: () => addSpecRow({}) }, '+ Add property'))),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Apply Specs',
        primary: true,
        run: () => {
          comp.specs = rowReaders.map((r) => r.read()).filter(Boolean);
          renderStreamsPanel();
          runEvaluate();
        },
      },
    ],
  });
}

function openCustomLimitsDialog() {
  const cat = ctx?.custom_catalog || {};
  const cur = draft.custom_limits || {};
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
          renderConfigPanel();
          runEvaluate();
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
          renderConfigPanel();
          runEvaluate();
        },
      },
    ],
  });
}

function openPushToScheduleModal() {
  const moves = ctx?.allocatable_movements || [];
  const tankDraws = draft.components.filter((c) => c.source_kind === 'TANK' && (c.volume_bbl || 0) > 0);
  const multiTank = new Set(tankDraws.map((c) => c.tank_id)).size >= 2;

  let mode = draft.receiving_tank_id ? 'potential_transfer' : (draft.movement_id ? 'allocate_existing' : 'potential_outbound');
  const modeSel = h('select', { style: { width: '100%' } }, options([
    ['potential_transfer', '1. Tentative In-Tank Blend (Potential TANK TRANSFER row)'],
    ['firm_transfer', '2. Firm In-Tank Blend (Confirmed TANK TRANSFER row)'],
    ['allocate_existing', '3. Allocate Shore Tank Draws onto an Existing Scheduled Movement'],
    ['two_step_platts', '4. Two-Step Platts MOC Safe Blend (Prior-day Tank Transfer + Single-Tank Outbound Load)'],
    ['potential_outbound', '5. New Tentative Outbound Deal Row (Potential BARGE / VESSEL / RAIL)'],
    ['firm_outbound', '6. New Firm Outbound Deal Row (BARGE / VESSEL / RAIL)'],
  ], mode));

  const moveSel = h('select', { style: { width: '100%' } },
    options(moves.map((m) => [
      String(m.id),
      `${m.move_code} · ${fmtDate(m.move_date)} · ${m.movement_type} · ${m.deals.map((d) => `${d.side} ${d.counterparty || ''} ${d.grade || ''}`).join(' / ') || m.description || ''}`,
    ]), String(draft.movement_id || moves[0]?.id || ''), { blank: true, blankLabel: '— Pick scheduled movement —' }));

  const recvSel = h('select', {},
    options((ctx?.tanks || []).map((t) => [t.id, `Tank ${t.id} (${t.grade})`]), draft.receiving_tank_id, { blank: true, blankLabel: '— Choose receiving tank —' }));

  const outTypeSel = h('select', {}, options(['BARGE', 'VESSEL', 'RAIL', 'TRUCK'], 'BARGE'));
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
          h('div', { class: 'chy-f' }, h('label', {}, 'Carrier Type'), outTypeSel),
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
          loadSavedIntoDraft(res.blend, false);
          await refreshBoard();
          await loadBlendsLibrary();
          renderAll();
          toast(`Pushed to ${res.movement.move_code}${res.pre_blend_movement ? ` (with pre-blend ${res.pre_blend_movement.move_code})` : ''}`, {
            action: { label: 'View Move', run: () => routeToMainMovement(res.movement.id) },
            timeout: 7000,
          });
        },
      },
    ],
  });
}

function openDuplicateScaleDialog(b) {
  const nameInp = h('input', { type: 'text', value: `${b.name}${b.status === 'template' ? ' (Batch)' : ' (Copy)'}`, style: { width: '100%' } });
  const volInp = h('input', { type: 'text', class: 'num', value: String(Math.round(b.target_total_bbl || 50000)), style: { width: '140px' } });

  openModal({
    title: b.status === 'template' ? `Instantiate % Template · ${b.blend_code}` : `Clone & Scale · ${b.blend_code}`,
    body: h('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
      h('div', { class: 'chy-f' }, h('label', {}, 'New Blend Study Name'), nameInp),
      h('div', { class: 'chy-f' }, h('label', {}, 'Target Batch Volume (bbl)'), volInp)),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Create & Open in Workbench',
        primary: true,
        run: async () => {
          const v = parseNumber(volInp.value);
          const copy = await post(`/blends/${b.id}/duplicate`, {
            name: nameInp.value.trim(),
            target_total_bbl: Number.isFinite(v) && v > 0 ? v : null,
          });
          await refreshBoard();
          await loadBlendsLibrary();
          loadSavedIntoDraft(copy, true);
        },
      },
    ],
  });
}

function openCompareModal(ids) {
  const chosen = ids.map((id) => blendsList.find((b) => b.id === id)).filter(Boolean).slice(0, 4);
  if (chosen.length < 2) return;

  const metrics = [
    ['Total Volume', (b) => `${fmtNum(b.total_bbl)} bbl (${fmtNum(b.total_mt, 1)} mt)`],
    ['Profile Status', (b) => `${(b.evaluation?.status || '').toUpperCase()} (${b.profile?.short_name || ''})`],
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
    ['Recipe Streams', (b) => (b.components || []).map((c) => `${c.label} (${(c.volume_bbl / 1000).toFixed(1)}kb)`).join(' + ')],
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
          chosen.map((b) => h('td', { class: 'mono' }, fn(b)))))))),
    actions: [{ label: 'Close' }],
  });
}

function openBackcastModal(b) {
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
          await refreshBoard();
          await loadBlendsLibrary();
          toast(cid ? `Linked post-blend COA onto ${b.blend_code}` : `Cleared COA link on ${b.blend_code}`);
        },
      },
    ],
  });
}
