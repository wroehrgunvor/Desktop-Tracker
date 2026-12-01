// HELM Terminal Workbench (Tab 8 + ?popout=terminal)
// Modular controller for BOSTCO Oil-Flow Schematic, Berth Swimlanes, Contextual Inspector,
// Cross-Terminal Delay Ledger, Kinder Morgan Historical Dock Scheduler Log & SCADA CSV Audit.
import { api, get, post, put, del, download } from './api.js';
import { postBus, onBus, hasOpenPeer } from './bus.js';
import { state, on, refreshBoard } from './state.js';
import { h, setChildren, fmtNum, fmtSigned, fmtDate, fmtDay, options, toast, parseNumber } from './util.js';
import { openModal, confirmDialog } from './modals.js';
import { renderOilFlowMap } from './terminal_flow_map.js';

const root = () => document.getElementById('view-terminal');

let subTab = 'map';           // 'map' | 'delays' | 'portal'
let portalMode = 'dock_log';  // 'dock_log' | 'scada'
let data = null;
let loadSeq = 0;

// Map & Swimlane state
let mapDate = null;
let mapScope = 'day';         // 'day' | 'window'
let mapView = 'site';         // 'site' | 'schematic'
let horizonDays = 14;
let ganttLoc = 'BOSTCO';
let selectedCorridor = '';
let selectedTankId = '';
let highlightMoveId = null;
let alertsOpen = false;

// Delay & Portal filter state
let selectedMonth = null;
let delayLocFilter = '';
let delayCatFilter = '';
let delaySearch = '';
let showNewDelayForm = false;
let dockBerthFilter = '';     // '' or a dock id ('BD1', 'SD2', ...)
let dockLinkFilter = 'all';   // 'all' | 'linked' | 'unlinked'
let dockSearch = '';
let portalFilter = 'all';     // 'all' | 'idle' | 'jump' | 'unlinked'

const KNOWN_DOCK_CODES = new Set([
  'BARGEDOCK1', 'BARGEDOCK1A', 'BARDCK1A', 'BARDCK1B', 'BARGEDOCK1B',
  'BARGEDOCK2', 'BARGEDOCK2A', 'BARDCK2A', 'BARDCK2B', 'BARGEDOCK2B',
  'BARGEDOCK3', 'BARGEDOCK3A', 'BARDCK3A', 'BARDCK3B', 'BARGEDOCK3B',
  'SHIPDOCK1', 'SHIPDOCK1A', 'SHIPDOCK1B', 'SHIPDOCK2', 'SHIPDOCK2A', 'SHIPDOCK2B',
]);

// The portal's "BARGE DOCK 1A" heading is a berth position at Barge Dock 1, not the 16" line used.
const dockBerthLabel = (e) => (e.dock_id ? `${e.dock_id}${e.berth ? ` · berth ${e.berth}` : ''}` : (e.section_dock || e.dock_code || '—'));

function dockIdFromCode(code) {
  const m = String(code || '').toUpperCase().match(/^(SHIP|BAR)\D*(\d)/);
  return m ? `${m[1] === 'SHIP' ? 'SD' : 'BD'}${m[2]}` : null;
}

// Schedule rows are grouped by what the movements queue for: a dock, the transfer line, the rail rack.
const SWIMLANES = [
  { key: 'SD1',   label: 'Ship Dock 1 · 36" line B',                       match: (ex) => ex.dock_id === 'SD1' },
  { key: 'SD2',   label: 'Ship Dock 2 · 36" line A',                       match: (ex) => ex.dock_id === 'SD2' },
  { key: 'SD12',  label: 'Ship Dock 1 or 2 · 12" LSFO line',               match: (ex) => ex.corridor_id === 'SD12_SEG' && !ex.dock_id },
  { key: 'BD1',   label: 'Barge Dock 1 · lines 1A (LSFO only) and 1B',     match: (ex) => ex.dock_id === 'BD1' },
  { key: 'BD2',   label: 'Barge Dock 2 · lines 2A and 2B',                 match: (ex) => ex.dock_id === 'BD2' },
  { key: 'BD3',   label: 'Barge Dock 3 · lines 3A (LSFO only) and 3B',     match: (ex) => ex.dock_id === 'BD3' },
  { key: 'XFER',  label: 'Tank-to-tank · 16" transfer line',               match: (ex) => ex.corridor_id === 'SPINE_XFER' },
  { key: 'RAIL',  label: 'Rail rack · rail lines M8 to M5',                match: (ex) => ex.corridor_id === 'RAIL_RC' },
  { key: 'LOCAL', label: 'In-tank work · no line',                         match: (ex) => ex.corridor_id === 'NO_LINE' },
  { key: 'B2B',   label: 'Barge-to-barge / no shore tanks',                match: (ex) => !ex.corridor_id },
];

export function isTerminalPopout() {
  return new URLSearchParams(location.search).get('popout') === 'terminal';
}

export function isBostcoDockSchedulerText(text) {
  if (!text || typeof text !== 'string') return false;
  const clean = text.replace(/^\uFEFF/, '').trim();
  if (!clean || !clean.includes('\t')) return false;
  const low = clean.toLowerCase();
  if (low.includes('historical dock scheduler')) return true;
  if (low.includes('barge/ship') && low.includes('load / disc')
      && (low.includes('dock date/time') || low.includes('ready in all respects'))) {
    return true;
  }
  for (const line of clean.split(/\r?\n/)) {
    if (!line.includes('\t')) continue;
    const cols = line.split('\t');
    if (cols.length >= 13) {
      const dcode = cols[2].trim().toUpperCase();
      const ldir = cols[4].trim().toLowerCase();
      if (KNOWN_DOCK_CODES.has(dcode) && (ldir === 'load' || ldir === 'discharge' || ldir === 'disc')) {
        return true;
      }
    }
  }
  return false;
}

export async function importDockSchedulerText(text, { switchToTab = false, setView = null } = {}) {
  const res = await post('/bostco/dock-log/import', {
    text,
    auto_link: true,
    apply_to_movements: true,
  });
  toast(
    `BOSTCO Dock Log: ${res.rows_parsed} visit(s) (+${res.rows_inserted} new, ${res.rows_updated} updated) · ${res.matched_movements} matched to HELM`,
    { timeout: 7500 },
  );
  await refreshBoard();
  if (switchToTab && setView) {
    subTab = 'portal';
    portalMode = 'dock_log';
    setView('terminal');
  } else if (isTerminalPopout() || state.view === 'terminal') {
    await reloadOverview({ quiet: true });
  }
  return res;
}

function openDockPasteModal() {
  const ta = h('textarea', {
    rows: 10,
    style: { width: '100%', fontFamily: 'var(--mono)', fontSize: '11.5px', padding: '8px' },
    placeholder: 'Highlight & copy the Historical Dock Scheduler page in Kinder Morgan\'s BOSTCO portal (Ctrl+A, Ctrl+C), then paste here…',
  });
  openModal({
    title: 'Import BOSTCO Historical Dock Scheduler',
    wide: true,
    body: h('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } },
      h('div', { class: 'small muted' },
        'Reads the Kinder Morgan Dock Scheduler tables for every dock, skips visits already imported, matches each visit to its HELM movement, and fills in the actual berth and pump times and the dock used. Tip: you can also press ',
        h('b', {}, 'Ctrl+V'), ' anywhere on HELM when not typing in a field.'),
      ta),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Import & Auto-Link',
        primary: true,
        run: async () => {
          const raw = ta.value || '';
          if (!isBostcoDockSchedulerText(raw)) {
            toast('Paste tab-delimited text from BOSTCO Historical Dock Scheduler', { kind: 'warn' });
            return true;
          }
          await importDockSchedulerText(raw);
          subTab = 'portal';
          portalMode = 'dock_log';
          render();
        },
      },
    ],
  });
}

export function initTerminal() {
  on('board', () => {
    if (isTerminalPopout() || state.view === 'terminal') reloadOverview({ quiet: true });
  });
  onBus('terminal-focus', (payload) => {
    if (isTerminalPopout()) {
      window.focus();
      applyFocusPayload(payload);
    }
  });
}

function applyFocusPayload(detail) {
  if (!detail) return;
  if (detail.subTab) subTab = detail.subTab === 'gantt' ? 'map' : detail.subTab;
  if (detail.movementId) {
    highlightMoveId = Number(detail.movementId);
    selectedTankId = '';
    selectedCorridor = '';
    subTab = 'map';
    const mv = (state.board?.movements || []).find((m) => m.id === highlightMoveId);
    if (mv) {
      mapDate = mv.move_date;
      if (mv.location && mv.location !== 'BOSTCO') ganttLoc = '';
    }
  }
  if (detail.corridorId) {
    selectedCorridor = detail.corridorId;
    selectedTankId = '';
  }
  reloadOverview({ quiet: true });
}

export function openOrRouteTerminal(detail, setView) {
  if (!isTerminalPopout() && hasOpenPeer('terminal')) {
    postBus('terminal-focus', detail || {});
    toast('Focused detached Terminal window');
    return;
  }
  if (setView) setView('terminal');
  applyFocusPayload(detail);
}

export function showTerminal() {
  const todayStr = state.meta?.today || new Date().toISOString().slice(0, 10);
  if (!selectedMonth) selectedMonth = todayStr.slice(0, 7);
  if (!mapDate) mapDate = todayStr;
  reloadOverview();
}

function routeToMovement(movementId) {
  if (!movementId) return;
  if (isTerminalPopout()) {
    postBus('open-movement-main', { movementId });
    toast('Opened movement in main HELM window');
  } else {
    document.dispatchEvent(new CustomEvent('open-movement', { detail: movementId }));
  }
}

export async function exportTerminalXlsx() {
  const m = selectedMonth || (state.meta?.today || '').slice(0, 7);
  const q = m ? `?month=${encodeURIComponent(m)}` : '';
  const todayStr = state.meta?.today || new Date().toISOString().slice(0, 10);
  await download(`/terminal/export.xlsx${q}`, `HELM_Terminal_Delay_Evidence_${todayStr}.xlsx`);
  toast('Downloaded Delay, Dock Log & Berth Evidence .xlsx');
}

export async function uploadLineSegmentCsvFiles(files, { switchToTab = false, setView = null } = {}) {
  if (!files?.length) return;
  const form = new FormData();
  for (const f of files) form.append('files', f, f.name);
  try {
    const body = await api('/bostco/line-segments/import', { method: 'POST', form });
    toast(
      `BOSTCO Line Segment CSV: +${body.rows_inserted} new segment(s), ${body.rows_skipped} duplicate(s) skipped`
      + (body.auto_linked_orders ? `, ${body.auto_linked_orders} order(s) auto-linked` : ''),
      { timeout: 7500 },
    );
    await refreshBoard();
    if (switchToTab && setView) {
      subTab = 'portal';
      portalMode = 'scada';
      setView('terminal');
    } else if (isTerminalPopout() || state.view === 'terminal') {
      subTab = 'portal';
      portalMode = 'scada';
      await reloadOverview({ quiet: true });
    }
  } catch (err) {
    toast(err.message, { kind: 'error', timeout: 8000 });
  }
}

async function reloadOverview({ quiet = false } = {}) {
  const el = root();
  if (!el) return;
  const todayStr = state.meta?.today || new Date().toISOString().slice(0, 10);
  if (!selectedMonth) selectedMonth = todayStr.slice(0, 7);
  if (!mapDate) mapDate = todayStr;
  const mySeq = ++loadSeq;
  if (!data && !quiet) {
    setChildren(el, h('div', { class: 'empty' }, 'Loading the BOSTCO site map and schedule…'));
  }
  try {
    const q = new URLSearchParams({ month: selectedMonth, horizon_days: String(horizonDays), past_days: '7' });
    const next = await get(`/terminal/overview?${q}`);
    if (mySeq !== loadSeq) return;
    data = next;
    if (!mapDate) mapDate = data.today;
    render();
  } catch (err) {
    if (!quiet) toast(err.message, { kind: 'error' });
  }
}

function render() {
  const el = root();
  if (!el || !data) return;
  setChildren(
    el,
    renderToolbar(),
    subTab === 'map' ? renderMapAndScheduleSplit()
      : subTab === 'delays' ? renderDelaySubview()
      : renderPortalSubview(),
  );
}

// ================================================================
// TOP TOOLBAR
// ================================================================

function renderToolbar() {
  const pop = isTerminalPopout();
  const alerts = data.active_alerts || [];
  const dangerCnt = alerts.filter((a) => a.severity === 'danger').length;
  const da = data.delay_analytics || {};
  const uncCnt = (da.unclassified_waits || []).length;
  const tp = data.throughput || {};
  const topTank = [...(tp.tanks || [])].sort((a, b) => b.utilization_pct - a.utilization_pct)[0];
  const dockCnt = data.dock_logs?.summary?.total_entries || (data.dock_logs?.entries || []).length || 0;
  const portalBadge = dockCnt || (data.portal_orders || []).length;

  return h('div', { class: 'toolbar tm-toolbar' },
    h('div', { class: 'group seg' },
      h('button', {
        class: `toggle-pill ${subTab === 'map' ? 'on' : ''}`,
        onclick: () => { subTab = 'map'; render(); },
      }, 'BOSTCO Flow & Schedule'),
      h('button', {
        class: `toggle-pill ${subTab === 'delays' ? 'on' : ''}`,
        onclick: () => { subTab = 'delays'; render(); },
      }, `Delays${da.total_incidents ? ` (${da.total_incidents})` : ''}`),
      h('button', {
        class: `toggle-pill ${subTab === 'portal' ? 'on' : ''}`,
        onclick: () => { subTab = 'portal'; render(); },
      }, `Portal & Dock Log${portalBadge ? ` (${portalBadge})` : ''}`)),

    h('span', {
      class: `pill tm-stat-pill ${dangerCnt ? 'danger' : alerts.length ? 'warn' : 'ok'}`,
      title: 'Busy lines, full docks, shared pumps, settling tanks, working-fill and TSA checks. Click to list them.',
      onclick: () => { subTab = 'map'; alertsOpen = !alertsOpen; render(); },
    }, alerts.length ? `⚠ ${alerts.length} schedule alert${alerts.length > 1 ? 's' : ''}` : '✓ Schedule clear'),

    uncCnt ? h('span', {
      class: 'pill warn tm-stat-pill',
      title: 'Movements with >=6h berth wait or >=2h mid-op pause without a logged delay cause',
      onclick: () => { subTab = 'delays'; render(); },
    }, `${uncCnt} unclassified wait${uncCnt > 1 ? 's' : ''}`) : null,

    da.total_lost_hours > 0 ? h('span', {
      class: 'pill tm-stat-pill',
      onclick: () => { subTab = 'delays'; render(); },
    }, `${fmtNum(da.total_lost_hours, 0)}h delays logged`) : null,

    topTank ? h('span', {
      class: `pill tm-stat-pill ${(tp.monthly_excess_total_usd || 0) > 0 ? 'danger' : topTank.utilization_pct >= 85 ? 'warn' : ''}`,
      title: `BOSTCO 1× nominal shell prepaid throughput (${tp.month}) — click for tank breakdown`,
      onclick: () => { subTab = 'portal'; portalMode = 'scada'; render(); },
    }, (tp.monthly_excess_total_usd || 0) > 0
      ? `1× Excess $${fmtNum(tp.monthly_excess_total_usd)}`
      : `1× Peak: ${topTank.tank_id} ${fmtNum(topTank.utilization_pct, 0)}%`) : null,

    h('div', { class: 'spacer' }),

    h('button', {
      class: 'btn xs',
      title: 'Paste BOSTCO Historical Dock Scheduler text from Kinder Morgan portal (or press Ctrl+V anywhere)',
      onclick: openDockPasteModal,
    }, 'Paste Dock Log'),

    h('button', {
      class: 'btn xs',
      title: 'Scan filed T4 nominations and inspector PDFs to backfill blank arrival/berth/pump timestamps',
      onclick: async () => {
        try {
          const r = await post('/terminal/backfill-milestones', {});
          toast(r.movements_updated
            ? `Filled ${r.fields_filled} timestamp(s) across ${r.movements_updated} movement(s)`
            : 'All filed docs scanned — no blank timestamps found');
          await refreshBoard();
          await reloadOverview({ quiet: true });
        } catch (err) {
          toast(err.message, { kind: 'error' });
        }
      },
    }, 'Read Doc Times'),

    !pop
      ? h('button', {
          class: 'btn xs',
          title: 'Open Terminal oil-flow schematic & schedule in a second-monitor window synced live with HELM',
          onclick: () => window.open('/?popout=terminal', 'helm-terminal-studio', 'width=1560,height=920,resizable=yes,scrollbars=yes'),
        }, 'Pop out ↗')
      : h('span', { class: 'pill ok', title: 'Synced live with main HELM window' }, '● Live Sync'));
}

// ================================================================
// MODE 1: OIL-FLOW SCHEMATIC (LEFT) + BERTH SWIMLANES & INSPECTOR (RIGHT)
// ================================================================

function moveTouchesDate(m, dayIso) {
  const ws = (m.execution?.window_start || m.move_date || '').slice(0, 10);
  const we = (m.execution?.window_end || m.move_date || '').slice(0, 10);
  return (ws <= dayIso && dayIso <= we) || m.move_date === dayIso;
}

function activeMapMovements() {
  const bostcoMoves = (data.gantt_movements || []).filter((m) => m.location === 'BOSTCO');
  if (mapScope === 'window') return bostcoMoves;
  return bostcoMoves.filter((m) => moveTouchesDate(m, mapDate));
}

function renderMapAndScheduleSplit() {
  const mapEl = renderOilFlowMap({
    data,
    mapDate,
    mapScope,
    mapView,
    horizonDays,
    selectedCorridor,
    selectedTankId,
    highlightMoveId,
    activeMoves: activeMapMovements(),
    onStateChange: (patch) => {
      if ('mapDate' in patch) mapDate = patch.mapDate;
      if ('mapScope' in patch) mapScope = patch.mapScope;
      if ('mapView' in patch) mapView = patch.mapView;
      if ('selectedCorridor' in patch) selectedCorridor = patch.selectedCorridor;
      if ('selectedTankId' in patch) selectedTankId = patch.selectedTankId;
      if ('highlightMoveId' in patch) highlightMoveId = patch.highlightMoveId;
      render();
    },
  });

  return h('div', { class: 'tm-split' },
    mapEl,
    h('div', { class: 'tm-right-col' },
      renderSwimlaneSchedule(),
      renderContextualInspector()));
}

function renderSwimlaneSchedule() {
  const winStart = new Date(`${data.window.start}T00:00:00`).getTime();
  const winEnd = new Date(`${data.window.end}T23:59:59`).getTime();
  const spanMs = Math.max(1, winEnd - winStart);
  const nowMs = new Date(`${data.today}T12:00:00`).getTime();
  const selDayStart = new Date(`${mapDate}T00:00:00`).getTime();
  const selDayEnd = new Date(`${mapDate}T23:59:59`).getTime();
  const pctAt = (ms) => Math.max(0, Math.min(100, ((ms - winStart) / spanMs) * 100));

  const locSelect = h('select', {}, options([
    ['BOSTCO', 'BOSTCO Only'],
    ['', 'All Locations'],
    ...(state.meta?.locations || []).filter((l) => l !== 'BOSTCO' && l !== 'BOOKOUT').map((l) => [l, l]),
  ], ganttLoc));
  locSelect.addEventListener('change', () => { ganttLoc = locSelect.value; render(); });

  const horSelect = h('select', {}, options([
    ['7', '+7d'], ['14', '+14d'], ['21', '+21d'], ['30', '+30d'],
  ], String(horizonDays)));
  horSelect.addEventListener('change', () => {
    horizonDays = Number(horSelect.value);
    reloadOverview({ quiet: true });
  });

  const bar = h('div', { class: 'tm-panel-bar' },
    h('b', { style: { fontSize: '12.5px' } }, 'Dock & line schedule'),
    locSelect,
    horSelect,
    (selectedCorridor || selectedTankId) ? h('button', {
      class: 'active-chip',
      style: { padding: '1px 6px', fontSize: '11px' },
      onclick: () => { selectedCorridor = ''; selectedTankId = ''; render(); },
    }, `${selectedTankId ? `Tank ${selectedTankId}` : ((data.corridors || []).find((c) => c.id === selectedCorridor)?.short_name || selectedCorridor)} ×`) : null,
    h('div', { class: 'spacer' }),
    h('span', {
      class: 'small muted',
      title: 'Dashed amber = waiting for a berth · solid = pumping · dotted = line waiting for a stripper · hatched = line strip · thin green = receiving tank settling (4 h)',
    }, '░ Wait · █ Pump · ▨ Strip · ▁ Settle'));

  const alerts = (data.active_alerts || []).filter((a) => !ganttLoc || a.location === ganttLoc);
  let alertStrip = null;
  if (alerts.length) {
    alertStrip = h('details', { class: 'tm-alerts-drawer', ...(alertsOpen ? { open: '' } : {}) },
      h('summary', {},
        h('b', {}, `⚠ ${alerts.length} schedule alert${alerts.length > 1 ? 's' : ''}`),
        h('span', { class: 'muted' }, `— ${alerts[0].move_code}: ${alerts[0].title}${alerts.length > 1 ? ` (+${alerts.length - 1} more)` : ''}`)),
      h('div', { class: 'tm-inline-alerts' },
        alerts.map((a) => h('div', {
          class: `tm-inline-alert ${a.severity}`,
          onclick: () => { highlightMoveId = a.movement_id; mapDate = a.move_date; render(); },
          ondblclick: () => routeToMovement(a.movement_id),
        },
          h('span', { class: `pill ${a.severity === 'danger' ? 'danger' : 'warn'}` }, a.move_code),
          h('b', {}, a.title),
          h('span', { class: 'muted', style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } },
            `· ${fmtDate(a.move_date)} — ${a.detail}`)))));
    alertStrip.addEventListener('toggle', () => { alertsOpen = alertStrip.open; });
  }

  const allMoves = (data.gantt_movements || []).filter((m) => {
    if (ganttLoc && m.location !== ganttLoc) return false;
    if (selectedTankId && !(m.tanks || []).includes(selectedTankId)) return false;
    if (selectedCorridor && m.execution?.corridor_id !== selectedCorridor) return false;
    return true;
  });

  const dayTicks = [];
  const totalDays = Math.round(spanMs / 86400000);
  const labelEvery = totalDays > 24 ? 3 : totalDays > 15 ? 2 : 1;
  for (let i = 0; i <= totalDays; i += 1) {
    const tMs = winStart + i * 86400000;
    const dObj = new Date(tMs);
    const isoDay = dObj.toISOString().slice(0, 10);
    const dow = dObj.getDay();
    dayTicks.push({
      pct: pctAt(tMs),
      isoDay,
      isWeekend: dow === 0 || dow === 6,
      showLabel: i % labelEvery === 0,
      label: `${dObj.getMonth() + 1}/${dObj.getDate()}`,
    });
  }

  const axisBar = h('div', { class: 'tm-axis-bar' },
    h('div', { class: 'tm-axis-left' }, 'Dock / movement'),
    h('div', { class: 'tm-axis-track' },
      dayTicks.filter((t) => t.showLabel).map((t) => h('span', {
        class: `tm-axis-tick ${t.isoDay === mapDate ? 'is-sel' : ''}`,
        style: { left: `${t.pct}%`, cursor: 'pointer' },
        title: `Show ${t.isoDay} on the site map`,
        onclick: () => { mapDate = t.isoDay; mapScope = 'day'; render(); },
      }, t.label))));

  // Group BOSTCO movements by the dock (or line) they queue for; the first lane that matches takes the movement.
  const groups = [];
  const placed = new Set();
  for (const lane of SWIMLANES) {
    const rows = allMoves.filter((m) => m.location === 'BOSTCO' && !placed.has(m.id) && lane.match(m.execution || {}));
    rows.forEach((m) => placed.add(m.id));
    if (rows.length) groups.push({ label: lane.label, rows });
  }
  const nonBostco = allMoves.filter((m) => m.location !== 'BOSTCO');
  if (nonBostco.length) {
    groups.push({ label: 'Other terminals', rows: nonBostco });
  }

  const nowPct = pctAt(nowMs);
  const selLeft = pctAt(selDayStart);
  const selWidth = Math.max(0.6, pctAt(selDayEnd) - selLeft);

  const renderMoveRow = (m) => {
    const ex = m.execution || {};
    const pStart = ex.pump_start ? new Date(ex.pump_start.replace(' ', 'T')).getTime() : new Date(`${m.move_date}T08:00:00`).getTime();
    const pEnd = ex.pump_end ? new Date(ex.pump_end.replace(' ', 'T')).getTime() : pStart + 10 * 3600000;
    const wEnd = ex.window_end ? new Date(ex.window_end.replace(' ', 'T')).getTime() : pEnd;
    const wStart = ex.window_start ? new Date(ex.window_start.replace(' ', 'T')).getTime() : pStart;

    const pumpL = pctAt(pStart);
    const pumpW = Math.max(1.4, pctAt(pEnd) - pumpL);
    // After pumping: the line may wait for a stripper, is stripped, and a receiving tank then settles.
    const stripStart = pEnd + (ex.strip_is_actual ? 0 : (ex.strip_wait_hours || 0) * 3600000);
    const queueL = pctAt(pEnd);
    const queueW = Math.max(0, pctAt(Math.min(stripStart, wEnd)) - queueL);
    const stripL = pctAt(stripStart);
    const stripW = Math.max(0, pctAt(wEnd) - stripL);
    const readyMs = ex.tank_ready ? new Date(ex.tank_ready).getTime() : 0;
    const settleL = pctAt(wEnd);
    const settleW = readyMs > wEnd ? Math.max(0, pctAt(readyMs) - settleL) : 0;
    const waitL = pctAt(wStart);
    const waitW = wStart < pStart ? Math.max(0, pumpL - waitL) : 0;

    const mtype = m.movement_type;
    const isHs = (m.tanks || []).some((t) => String((data.tanks || []).find((x) => x.id === t)?.grade || '').toUpperCase().startsWith('HS'));
    let tone = mtype === 'RAIL' ? 'rail' : mtype === 'TANK TRANSFER' ? 'xfer' : isHs ? 'hsfo' : 'lsfo';
    if (m.status === 'danger') tone += ' danger';
    else if (m.status === 'warning') tone += ' warn';

    const titleTxt = m.transport && m.transport !== 'TBN' ? m.transport : (m.counterparty || m.description || m.move_code);
    const tanksTxt = (m.tanks || []).length ? m.tanks.join(', ') : (m.location !== 'BOSTCO' ? m.location : 'no shore tank');
    const stripTip = ex.stripper
      ? `\nLine strip ${ex.strip_is_actual ? `${fmtNum(ex.strip_hours, 1)}h (actual)` : `${fmtNum(ex.strip_nominal_hours, 1)}h planned`}${ex.strip_wait_hours ? `, after waiting ${fmtNum(ex.strip_wait_hours, 1)}h for a stripper` : ''}`
      : '';

    return h('div', {
      class: `tm-swim-row ${highlightMoveId === m.id ? 'selected' : ''}`,
      title: `${m.move_code} (${fmtDate(m.move_date)}) · ${titleTxt}\n${ex.route_text || tanksTxt}${ex.line_name ? ` · ${ex.line_name}` : ''}${stripTip}\nClick to show it on the map · double-click to open the movement`,
      onclick: () => {
        highlightMoveId = highlightMoveId === m.id ? null : m.id;
        if (highlightMoveId) mapDate = m.move_date;
        render();
      },
      ondblclick: () => routeToMovement(m.id),
    },
      h('div', { class: 'tm-swim-meta' },
        h('div', { class: 'tm-swim-title' },
          m.status === 'danger' ? '⛔ ' : m.status === 'warning' ? '⚠ ' : '',
          titleTxt),
        h('div', { class: 'tm-swim-sub' },
          `${fmtDate(m.move_date)} · ${tanksTxt}${ex.line_name && ex.corridor_id !== 'NO_LINE' ? ` · ${ex.line_name}` : ''}${ex.berth ? ` · berth ${ex.berth}` : ''}`)),
      h('div', { class: 'tm-swim-track' },
        dayTicks.map((t) => h('div', { class: `tm-gridline ${t.isWeekend ? 'weekend' : ''}`, style: { left: `${t.pct}%` } })),
        mapScope === 'day' ? h('div', { class: 'tm-day-band', style: { left: `${selLeft}%`, width: `${selWidth}%` } }) : null,
        h('div', { class: 'tm-now-line', style: { left: `${nowPct}%` } }),
        waitW > 0.3 ? h('div', { class: 'tm-bar-wait', style: { left: `${waitL}%`, width: `${waitW}%` } }) : null,
        h('div', { class: `tm-bar-pump ${tone}`, style: { left: `${pumpL}%`, width: `${pumpW}%` } },
          pumpW >= 7 ? (ex.corridor_name || m.move_code.slice(-3)) : ''),
        queueW > 0.2 ? h('div', { class: 'tm-bar-queue', style: { left: `${queueL}%`, width: `${queueW}%` } }) : null,
        stripW > 0.2 ? h('div', { class: 'tm-bar-strip', style: { left: `${stripL}%`, width: `${stripW}%` } }) : null,
        settleW > 0.2 ? h('div', { class: 'tm-bar-settle', style: { left: `${settleL}%`, width: `${settleW}%` } }) : null));
  };

  return h('div', { class: 'panel tm-lanes-panel' },
    bar,
    alertStrip,
    h('div', { class: 'tm-lanes-scroll' },
      axisBar,
      groups.length
        ? groups.flatMap((g) => [
            h('div', { class: 'tm-lane-group-hdr' },
              h('span', {}, g.label),
              h('span', { class: 'muted' }, `${g.rows.length} move${g.rows.length > 1 ? 's' : ''}`)),
            ...g.rows.map(renderMoveRow),
          ])
        : h('div', { class: 'empty' }, 'No movements in this filter window.')));
}

const GATE_ICON = { ok: '✓', todo: '○', warn: '!', danger: '✕' };

/** Chips for what BOSTCO needs before a barge is called in, a ship berths or railcars are unloaded. */
function gateChips(gates) {
  if (!gates?.length) return null;
  return h('div', { class: 'tm-gates' },
    h('span', { class: 'muted' }, 'Before arrival:'),
    gates.map((g) => h('span', { class: `tm-gate ${g.status}`, title: g.detail }, `${GATE_ICON[g.status] || '·'} ${g.label}`)));
}

const stripRangeTxt = (c) => (c?.strip_hours_range && c.strip_hours_range[1] > 0 ? `${c.strip_hours_range[0]}–${c.strip_hours_range[1]} h` : '');
const stripperTxt = (code) => (code === 'C' ? 'stripper C (LSFO lines)' : code === 'AB' ? 'common strippers A/B' : '');

function renderContextualInspector() {
  const corridors = data.corridors || [];
  const corMap = Object.fromEntries(corridors.map((c) => [c.id, c]));
  const topo = data.topology || {};
  const stripSeen = data.strip_observed || {};
  const mv = (data.gantt_movements || []).find((m) => m.id === highlightMoveId) || null;

  if (mv) {
    const ex = mv.execution || {};
    const cor = corMap[ex.corridor_id] || null;
    const isBostco = mv.location === 'BOSTCO';
    const corOpts = [
      ['', `Auto (${ex.corridor_name || 'detect'})`],
      ...corridors.map((c) => [c.id, `${c.short_name}${c.service === 'LSFO' ? ' · LSFO only' : ''}`]),
    ];
    const corSel = h('select', {}, options(corOpts, ex.corridor_inferred ? '' : (ex.corridor_id || '')));
    corSel.addEventListener('change', async () => {
      try {
        await put(`/movements/${mv.id}`, { corridor_id: corSel.value || null });
        toast(`Updated the dock and line for ${mv.move_code}`);
        await refreshBoard();
        await reloadOverview({ quiet: true });
      } catch (err) {
        toast(err.message, { kind: 'error' });
      }
    });

    const deltaStr = (mv.leg_deltas || []).map((d) => `${d.tank_id} (${fmtSigned(d.bbl)} bbl)`).join(', ') || mv.location;
    const issues = [...(mv.lockouts || []), ...(mv.tsa || []).filter((t) => t.severity !== 'ok')];
    const advisories = mv.advisories || [];
    const seen = stripSeen[ex.corridor_id];
    const hasLine = cor && ex.corridor_id !== 'NO_LINE';

    let stripTxt = null;
    if (hasLine && ex.stripper) {
      stripTxt = ex.strip_is_actual
        ? `Strip ${fmtNum(ex.strip_hours, 1)}h (actual)`
        : `Strip ${fmtNum(ex.strip_nominal_hours, 1)}h${ex.strip_wait_hours ? ` + ${fmtNum(ex.strip_wait_hours, 1)}h wait` : ''}`;
    }
    const stripTitle = hasLine
      ? `BOSTCO's figure for this line is ${stripRangeTxt(cor)} once a stripper is free (${stripperTxt(ex.stripper)}).`
        + (ex.strip_wait_hours ? ` It waits ${ex.strip_wait_hours}h behind ${ex.strip_behind || 'another movement'}.` : '')
        + ' Other customers ahead in the stripper queue are not visible here.'
        + (seen ? ` Recorded on this line so far: median ${seen.median_hours}h, longest ${seen.max_hours}h (${seen.n} movement${seen.n > 1 ? 's' : ''}).` : '')
      : '';

    return h('div', { class: 'panel tm-inspector' },
      h('div', { class: 'tm-insp-head' },
        h('span', { class: `pill ${mv.status === 'danger' ? 'danger' : mv.status === 'warning' ? 'warn' : 'ok'}` }, mv.move_code),
        h('b', { style: { fontSize: '12.5px' } }, mv.transport || mv.counterparty || mv.description || mv.movement_type),
        h('span', { class: 'small muted' }, `${fmtDay(mv.move_date)} · ${deltaStr}`),
        h('div', { class: 'spacer' }),
        h('button', { class: 'btn xs primary', onclick: () => routeToMovement(mv.id) }, 'Open movement →'),
        h('button', { class: 'btn xs ghost', onclick: () => { highlightMoveId = null; render(); } }, '✕')),
      ex.route_text ? h('div', { class: 'tm-insp-route', title: cor?.notes || '' },
        `${ex.route_text}${hasLine ? `  ·  ${ex.line_name}${ex.berth ? `, berth ${ex.berth}` : ''}` : ''}`) : null,
      hasLine ? h('div', { class: 'tm-insp-facts' },
        h('span', { class: 'pill', title: 'Line-fill of the sections this movement uses, from the tank\'s manifold to the far end (SCADA volumes).' },
          `Line-fill ${fmtNum(ex.linefill_bbl)} bbl`),
        h('span', { class: 'pill', title: `Planning rate: ${ex.rate_basis || ''}` },
          `${ex.achieved_rate_bbl_hr ? `${fmtNum(ex.achieved_rate_bbl_hr)} bbl/h achieved` : `Plan ${fmtNum(ex.est_rate_bbl_hr)} bbl/h`}`),
        !ex.achieved_rate_bbl_hr && ex.rate_basis ? h('span', { class: 'small muted' }, ex.rate_basis) : null,
        stripTxt ? h('span', { class: `pill ${ex.strip_wait_hours ? 'warn' : ''}`, title: stripTitle }, stripTxt) : null,
        seen && !ex.strip_is_actual ? h('span', { class: 'small muted', title: stripTitle }, `recorded median ${seen.median_hours}h`) : null,
        ex.tank_ready ? h('span', { class: 'pill', title: `Every receiving tank settles ${topo.settle_hours_inbound ?? 4}h after the line strip before close-out, unless BOSTCO waives it in writing.` },
          `Tank ready ${ex.tank_ready.slice(5).replace('T', ' ')}`) : null,
        ex.berth_wait_hours != null ? h('span', { class: 'pill warn' }, `Waited ${fmtNum(ex.berth_wait_hours, 1)}h for berth`) : null,
        ex.active_pump_hours != null ? h('span', { class: 'pill' }, `Pumped ${fmtNum(ex.active_pump_hours, 1)}h`) : null) : null,
      issues.length ? h('div', { class: 'tm-insp-issues' },
        issues.slice(0, 3).map((it) => h('div', { class: `tm-insp-issue ${it.severity}` }, h('b', {}, `${it.title}. `), it.detail)),
        issues.length > 3 ? h('div', { class: 'small muted' }, `+${issues.length - 3} more in the movement`) : null) : null,
      advisories.length ? h('div', { class: 'tm-insp-notes' },
        advisories.map((a) => h('div', {}, h('b', {}, `${a.title}. `), a.detail))) : null,
      gateChips(mv.gates),
      isBostco ? h('div', { class: 'tm-insp-controls' },
        h('span', { class: 'muted' }, 'Dock and line:'),
        corSel,
        ex.corridor_inferred ? h('span', { class: 'small muted' }, 'worked out from the tanks, cargo and dock log') : null) : null);
  }

  if (selectedTankId) {
    const tk = (data.tanks || []).find((t) => t.id === selectedTankId);
    const mf = topo.tank_manifold?.[selectedTankId];
    const areaName = topo.area_names?.[String(topo.manifold_area?.[mf])] || '';
    const partner = topo.pairs?.[selectedTankId];
    const partnerOurs = (data.tanks || []).some((t) => t.id === partner);
    const highSulfur = String(tk?.grade || '').toUpperCase().startsWith('HS');
    const railOk = ['M8', 'M7', 'M6', 'M5'].includes(mf);
    const byDock = {};
    for (const [dcode, st] of Object.entries(data.dock_logs?.tank_dock_matrix?.[selectedTankId] || {})) {
      const dk = dockIdFromCode(dcode) || dcode;
      byDock[dk] ||= { count: 0, bbl: 0 };
      byDock[dk].count += st.count || 0;
      byDock[dk].bbl += st.total_bbls || 0;
    }
    const visitTxt = Object.entries(byDock).map(([dk, v]) => `${dk} ${v.count}× (${Math.round(v.bbl / 1000)} kb)`).join(' · ');
    const tankMoves = (data.gantt_movements || []).filter((m) => (m.tanks || []).includes(selectedTankId));

    return h('div', { class: 'panel tm-inspector' },
      h('div', { class: 'tm-insp-head' },
        h('b', {}, `Tank ${selectedTankId}`),
        tk ? h('span', { class: `grade-tag grade-${tk.grade}` }, tk.grade) : null,
        h('span', { class: 'small muted' }, `${mf || ''}${areaName ? ` · ${areaName}` : ''} · ${tankMoves.length} movement${tankMoves.length === 1 ? '' : 's'} in view`),
        h('div', { class: 'spacer' }),
        h('button', { class: 'btn xs', onclick: () => { selectedTankId = ''; render(); } }, 'Clear')),
      h('div', { class: 'tm-insp-notes' },
        h('div', {}, h('b', {}, 'Lines. '),
          highSulfur
            ? 'Every general-service dock line and the transfer line. Not the LSFO-only lines (16" 1A, 16" 3A, 12" LSFO).'
            : 'Every dock line and the transfer line, including the LSFO-only lines (16" 1A, 16" 3A, 12" LSFO).',
          railOk ? ' Rail can unload into it.' : ' Rail cannot reach it: the rail lines run from M8 to M5 only.'),
        partner ? h('div', {}, h('b', {}, `Pair ${partner}${partnerOurs ? '' : ' (another customer)'}. `),
          'Two cargo pumps and one strip pump between the two tanks: full outbound rate needs both cargo pumps, and the strip pump serves one tank at a time.') : null,
        tk ? h('div', {}, h('b', {}, 'Rates. '),
          `In ${fmtNum(tk.rate_in)} · out ${fmtNum(tk.rate_out)} · strip ${fmtNum(tk.rate_strip)} bbl/h. Slow fill ${fmtNum(topo.slow_fill_bph ?? 2000)} bbl/h until the fill pipe is covered; ${topo.settle_hours_inbound ?? 4}h settling after every receipt.`) : null,
        h('div', {}, h('b', {}, 'Dock log. '), visitTxt || 'No visits recorded for this tank yet.')));
  }

  if (selectedCorridor && corMap[selectedCorridor]) {
    const c = corMap[selectedCorridor];
    const seen = stripSeen[c.id];
    const dock = topo.docks?.[c.dock_id];
    const segs = (c.scada_segments || []).map((s) => `${s.name} ${fmtNum(s.bbl)}${s.est ? '*' : ''}`);
    return h('div', { class: 'panel tm-inspector' },
      h('div', { class: 'tm-insp-head' },
        h('b', {}, c.name),
        c.service === 'LSFO' ? h('span', { class: 'pill warn' }, 'LSFO only') : null,
        c.typical_linefill_bbl ? h('span', { class: 'pill', title: 'Whole line, Manifold 10 to the dock. A movement only fills the sections east of its tank.' },
          `${fmtNum(c.typical_linefill_bbl)} bbl whole line${c.linefill_estimated ? ' (part estimated)' : ''}`) : null,
        stripRangeTxt(c) ? h('span', { class: 'pill', title: `BOSTCO's figure once a stripper is free. ${stripperTxt(c.stripper)}.` }, `Strip ${stripRangeTxt(c)}`) : null,
        seen ? h('span', { class: 'pill', title: 'From movements with both a pump-finish and a line-cleared time.' }, `recorded median ${seen.median_hours}h (${seen.n})`) : null,
        c.rate_cap_bbl_hr ? h('span', { class: 'pill' }, `max ${fmtNum(c.rate_cap_bbl_hr)} bbl/h`) : null,
        h('div', { class: 'spacer' }),
        h('button', { class: 'btn xs', onclick: () => { selectedCorridor = ''; render(); } }, 'Clear')),
      segs.length ? h('div', { class: 'tm-insp-route wrap', title: 'SCADA line sections and their line-fill in barrels, west to east. * = not yet seen in an export, copied from the sister line.' },
        segs.join('  ·  ')) : null,
      h('div', { class: 'tm-insp-notes' },
        h('div', {}, c.notes),
        dock ? h('div', {}, h('b', {}, `${dock.name}. `), dock.notes) : null));
  }

  return h('div', { class: 'panel tm-inspector' },
    h('div', { class: 'small muted' },
      'Click a movement to see its route, rate, line strip and what BOSTCO needs before it arrives. Click a tank to see where it can go, or a pipe or dock for its facts.'));
}

// ================================================================
// MODE 2: CROSS-TERMINAL DELAY LEDGER & PARETO
// ================================================================

function renderDelaySubview() {
  const da = data.delay_analytics || {};
  const delays = da.delays || [];
  const unc = da.unclassified_waits || [];
  const catMeta = state.meta?.delay_categories || [];
  const catLabel = Object.fromEntries(catMeta);

  const locSel = h('select', {}, options([['', 'All Locations'], ...(state.meta?.locations || []).map((l) => [l, l])], delayLocFilter));
  locSel.addEventListener('change', () => { delayLocFilter = locSel.value; render(); });

  const catSel = h('select', {}, options([['', 'All Root Causes'], ...catMeta], delayCatFilter));
  catSel.addEventListener('change', () => { delayCatFilter = catSel.value; render(); });

  const qInp = h('input', { type: 'search', placeholder: 'Search vessel, barge, tank, H₂S, TSA clause…', value: delaySearch, style: { width: '240px' } });
  qInp.addEventListener('input', () => { delaySearch = qInp.value; render(); });

  const filtered = delays.filter((d) => {
    if (delayLocFilter && d.location !== delayLocFilter) return false;
    if (delayCatFilter && d.category !== delayCatFilter) return false;
    if (delaySearch.trim()) {
      const q = delaySearch.trim().toLowerCase();
      const blob = [d.move_label, d.move_code, d.tanks_text, d.bostco_order_text, d.tsa_clause, d.summary, d.planning_rule]
        .filter(Boolean).join(' ').toLowerCase();
      if (!blob.includes(q)) return false;
    }
    return true;
  });

  const byCat = da.by_category || [];
  const maxCatH = Math.max(1, ...byCat.map((x) => x.hours));
  const byLoc = da.by_location || [];
  const maxLocH = Math.max(1, ...byLoc.map((x) => x.hours));

  const paretoRow = delays.length ? h('div', { class: 'tm-two-col' },
    h('div', { class: 'panel', style: { padding: '7px 10px' } },
      h('div', { class: 'bar-label', style: { marginBottom: '5px' } },
        `Lost Hours by Root Cause (${fmtNum(da.total_lost_hours || 0, 1)}h · ${fmtNum(da.total_lost_days || 0, 1)}d total)`),
      byCat.slice(0, 5).map((c) => h('div', { class: 'tm-pareto-row' },
        h('span', { class: `term-cat-badge cat-${c.category}` }, c.label),
        h('div', { class: 'tm-pareto-track' }, h('div', { class: 'tm-pareto-fill', style: { width: `${(c.hours / maxCatH) * 100}%` } })),
        h('span', { class: 'num mono small' }, `${fmtNum(c.hours, 1)}h`)))),
    h('div', { class: 'panel', style: { padding: '7px 10px' } },
      h('div', { class: 'bar-label', style: { marginBottom: '5px' } },
        unc.length ? `Unclassified Measured Waits (${unc.length}) — click to classify` : 'Lost Hours by Terminal Location'),
      unc.length
        ? unc.slice(0, 4).map((u) => h('div', {
            style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '2px 0', fontSize: '12px' },
          },
            h('span', {}, h('b', {}, u.move_code), ` · ${u.transport || u.location} (${u.berth_wait_hours ? `Wait ${u.berth_wait_hours}h` : `Pause ${u.pause_hours}h`})`),
            h('button', { class: 'btn xs', onclick: () => routeToMovement(u.movement_id) }, 'Log cause →')))
        : byLoc.map((l) => h('div', { class: 'tm-pareto-row' },
            h('b', {}, l.location),
            h('div', { class: 'tm-pareto-track' }, h('div', { class: 'tm-pareto-fill', style: { width: `${(l.hours / maxLocH) * 100}%` } })),
            h('span', { class: 'num mono small' }, `${fmtNum(l.hours, 1)}h`))))) : null;

  let formEl = null;
  if (showNewDelayForm) {
    const moveChoices = [['', 'Standalone / Historical Post-Mortem']];
    for (const m of [...(state.board?.movements || [])].slice(-60).reverse()) {
      moveChoices.push([String(m.id), `${m.move_code} (${fmtDate(m.move_date)}) · ${m.location} · ${(m.transport || m.description || m.movement_type).slice(0, 34)}`]);
    }
    const fMove = h('select', {}, options(moveChoices, ''));
    const fLoc = h('select', {}, options((state.meta?.locations || ['BOSTCO']).map((l) => [l, l]), 'BOSTCO'));
    const fCat = h('select', {}, options(catMeta, 'terminal_qa'));
    const fLabel = h('input', { type: 'text', placeholder: 'Vessel / barge / rail label' });
    const fHrs = h('input', { type: 'text', class: 'num', placeholder: 'hrs', style: { width: '68px' } });
    const fH2s = h('input', { type: 'text', class: 'num', placeholder: 'H₂S ppm', style: { width: '74px' } });
    const fCost = h('input', { type: 'text', class: 'num', placeholder: '$ exposure', style: { width: '92px' } });
    const fClause = h('input', { type: 'text', placeholder: 'TSA / SLA clause (e.g. Sec. 1.3 Prompt Notice)' });
    const fSummary = h('input', { type: 'text', placeholder: 'Summary of what held the movement up…', style: { flex: '1 1 280px' } });

    formEl = h('div', { class: 'panel', style: { padding: '8px 10px', display: 'flex', flexDirection: 'column', gap: '6px' } },
      h('div', { style: { display: 'flex', flexWrap: 'wrap', gap: '6px', alignItems: 'center' } },
        fMove, fLoc, fCat, fLabel, fHrs, fH2s, fCost),
      h('div', { style: { display: 'flex', flexWrap: 'wrap', gap: '6px', alignItems: 'center' } },
        fClause, fSummary,
        h('button', { class: 'btn xs', onclick: () => { showNewDelayForm = false; render(); } }, 'Cancel'),
        h('button', {
          class: 'btn xs primary',
          onclick: async () => {
            if (!fSummary.value.trim()) { toast('Enter a delay summary', { kind: 'warn' }); return; }
            const hrs = parseNumber(fHrs.value);
            const h2s = parseNumber(fH2s.value);
            const cost = parseNumber(fCost.value);
            try {
              await post('/delays', {
                movement_id: fMove.value ? Number(fMove.value) : null,
                location: fLoc.value,
                category: fCat.value,
                move_label: fLabel.value.trim() || null,
                lost_hours: Number.isNaN(hrs) ? 0 : (hrs ?? 0),
                h2s_ppm: Number.isNaN(h2s) ? null : h2s,
                cost_exposure_usd: Number.isNaN(cost) ? null : cost,
                tsa_clause: fClause.value.trim() || null,
                summary: fSummary.value.trim(),
              });
              showNewDelayForm = false;
              await refreshBoard();
              await reloadOverview({ quiet: true });
              toast('Delay saved');
            } catch (err) {
              toast(err.message, { kind: 'error' });
            }
          },
        }, 'Save Delay')));
  }

  return h('div', { class: 'tm-subview' },
    paretoRow,
    formEl,
    h('div', { class: 'panel tm-table-panel' },
      h('div', { class: 'tm-panel-bar' },
        qInp, locSel, catSel,
        h('div', { class: 'spacer' }),
        h('button', {
          class: 'btn xs',
          title: 'Seed the 11 historical November 2026 BOSTCO delay post-mortems (skips duplicates)',
          onclick: async () => {
            try {
              const r = await post('/bostco/seed-postmortems', {});
              toast(r.inserted ? `Loaded ${r.inserted} Nov 2026 BOSTCO delay chain(s)` : 'Nov 2026 baseline already loaded');
              await refreshBoard();
              await reloadOverview({ quiet: true });
            } catch (err) {
              toast(err.message, { kind: 'error' });
            }
          },
        }, 'Load Nov 2026 Baseline (11)'),
        h('button', { class: 'btn xs primary', onclick: () => { showNewDelayForm = !showNewDelayForm; render(); } },
          showNewDelayForm ? 'Close Form' : '+ Log Delay')),
      h('div', { class: 'tm-table-scroll' },
        filtered.length
          ? h('table', { class: 'grid' },
              h('thead', {}, h('tr', {},
                h('th', {}, 'Location'),
                h('th', {}, 'Movement / Window'),
                h('th', {}, 'Root Cause'),
                h('th', { class: 'num' }, 'Lost Hrs'),
                h('th', {}, 'Tanks / Order #'),
                h('th', {}, 'Clause & Operational Summary'),
                h('th', {}))),
              h('tbody', {}, filtered.map((d) => h('tr', {
                onclick: d.movement_id ? () => routeToMovement(d.movement_id) : null,
              },
                h('td', {}, h('b', {}, d.location || 'BOSTCO')),
                h('td', {},
                  h('div', { style: { fontWeight: '600' } }, d.move_label || d.move_code || '—'),
                  h('div', { class: 'small muted' }, d.date_window || '')),
                h('td', {}, h('span', { class: `term-cat-badge cat-${d.category}` }, catLabel[d.category] || d.category)),
                h('td', { class: 'num mono', style: { fontWeight: '700' } },
                  `${fmtNum(d.lost_hours, 1)}h`,
                  d.cost_exposure_usd != null ? h('div', { class: 'small neg' }, `$${fmtNum(d.cost_exposure_usd)}`) : null),
                h('td', { class: 'small' },
                  d.tanks_text || '—',
                  d.bostco_order_text ? h('div', { class: 'mono muted' }, `#${d.bostco_order_text}`) : null,
                  d.h2s_ppm != null ? h('span', { class: 'pill' }, `H₂S ${d.h2s_ppm} ppm`) : null),
                h('td', { class: 'desc' },
                  d.tsa_clause ? h('span', { class: 'term-clause-chip' }, d.tsa_clause) : null,
                  d.summary,
                  d.planning_rule ? h('div', { class: 'small muted' }, `Rule: ${d.planning_rule}`) : null),
                h('td', { onclick: (e) => e.stopPropagation() },
                  h('button', {
                    class: 'btn xs danger',
                    onclick: async () => {
                      if (await confirmDialog('Delete this delay record?', { okLabel: 'Delete', danger: true })) {
                        await del(`/delays/${d.id}`);
                        await refreshBoard();
                        await reloadOverview({ quiet: true });
                      }
                    },
                  }, '✕'))))))
          : h('div', { class: 'empty' }, 'No delays logged yet — click "Load Nov 2026 Baseline (11)" or "+ Log Delay".'))));
}

// ================================================================
// MODE 3: PORTAL & DOCK LOG (DOCK SCHEDULER BENCHMARKS + SCADA CSV)
// ================================================================

function shortTs(isoStr) {
  if (!isoStr) return '—';
  const s = String(isoStr).replace('T', ' ');
  return s.length >= 16 ? `${s.slice(5, 7)}/${s.slice(8, 10)} ${s.slice(11, 16)}` : s;
}

function renderPortalSubview() {
  const dockData = data.dock_logs || { entries: [], by_dock: [], summary: {} };
  const dockEntries = dockData.entries || [];
  const orders = data.portal_orders || [];

  const modeBar = h('div', { class: 'panel tm-panel-bar', style: { borderRadius: '6px', border: '1px solid var(--line)' } },
    h('div', { class: 'group seg' },
      h('button', {
        class: `toggle-pill ${portalMode === 'dock_log' ? 'on' : ''}`,
        onclick: () => { portalMode = 'dock_log'; render(); },
      }, `Dock Scheduler Log & Benchmarks (${dockEntries.length})`),
      h('button', {
        class: `toggle-pill ${portalMode === 'scada' ? 'on' : ''}`,
        onclick: () => { portalMode = 'scada'; render(); },
      }, `SCADA Line Segment CSV & 1× Shell (${orders.length})`)),
    h('div', { class: 'spacer' }),
    portalMode === 'dock_log' && dockData.summary?.total_entries
      ? h('span', { class: 'small muted' },
          `${dockData.summary.linked_entries}/${dockData.summary.total_entries} linked · ${fmtNum(Math.round((dockData.summary.total_bbls || 0) / 1000))} kb total`)
      : null);

  if (portalMode === 'scada') {
    return h('div', { class: 'tm-subview' }, modeBar, ...renderScadaAndShellElements());
  }

  // Dock Scheduler Paste Box
  const pasteArea = h('textarea', {
    rows: 1,
    placeholder: 'Paste BOSTCO Historical Dock Scheduler text directly from Kinder Morgan portal (Ctrl+A, Ctrl+C → Ctrl+V)…',
  });
  const pasteBox = h('div', { class: 'tm-dock-paste-box' },
    h('b', { style: { whiteSpace: 'nowrap', fontSize: '12px' } }, 'BOSTCO Dock Log:'),
    pasteArea,
    h('button', {
      class: 'btn xs primary',
      onclick: async () => {
        if (!isBostcoDockSchedulerText(pasteArea.value)) {
          toast('Paste tab-delimited text from BOSTCO Historical Dock Scheduler', { kind: 'warn' });
          return;
        }
        await importDockSchedulerText(pasteArea.value);
        pasteArea.value = '';
      },
    }, 'Import Dock Log'));

  // What each dock has actually done (berths A and B of a barge dock together). These averages are what the
  // schedule plans with once a dock has two or more visits. Click a card to filter the table.
  const benchStrip = (dockData.by_dock_id || []).length
    ? h('div', { class: 'tm-dock-bench-strip' },
        (dockData.by_dock_id || []).map((b) => {
          const onCard = dockBerthFilter === b.dock_id;
          const rateBits = [
            b.avg_load_rate_bbl_hr != null ? `load ${fmtNum(b.avg_load_rate_bbl_hr)}` : null,
            b.avg_discharge_rate_bbl_hr != null ? `disch ${fmtNum(b.avg_discharge_rate_bbl_hr)}` : null,
          ].filter(Boolean);
          return h('div', {
            class: `tm-dock-bench-card ${onCard ? 'on' : ''}`,
            title: `${b.dock_name}: average of ${b.rate_visits} visit(s) with a pump start and finish.`
              + ' The schedule does not plan with this average: it uses the visits closest in size to the parcel being planned, because small parcels average far lower rates than large ones.\nClick to filter the table.',
            onclick: () => { dockBerthFilter = onCard ? '' : b.dock_id; render(); },
          },
            h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' } },
              h('b', { style: { fontSize: '12.5px' } }, b.dock_name),
              h('span', { class: 'mono small muted' }, `${b.count} visit${b.count > 1 ? 's' : ''} · ${fmtNum(Math.round((b.total_bbls || 0) / 1000))} kb`)),
            h('div', { class: 'small', style: { marginTop: '3px', display: 'flex', justifyContent: 'space-between', gap: '4px' } },
              h('span', {}, b.avg_rate_bbl_hr != null ? `${fmtNum(b.avg_rate_bbl_hr, 0)} bbl/h` : '—'),
              h('span', { class: 'muted' }, rateBits.join(' · ') || '')),
            h('div', { class: 'small muted', style: { marginTop: '2px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } },
              `Berth wait ${b.avg_wait_hrs != null ? `${fmtNum(b.avg_wait_hrs, 1)}h` : '—'} · tanks ${(b.tanks_served || []).join(', ') || '—'}`));
        }))
    : null;

  const bostcoMoveChoices = [['', '— Unlinked —']];
  for (const m of [...(state.board?.movements || [])].filter((x) => x.location === 'BOSTCO').reverse()) {
    bostcoMoveChoices.push([
      String(m.id),
      `${m.move_code} (${fmtDate(m.move_date)}) · ${(m.transport || m.description || m.movement_type).slice(0, 28)}`,
    ]);
  }

  const searchInp = h('input', {
    type: 'search', value: dockSearch,
    placeholder: 'Search vessel, barge, tank, tender #, inspector…',
    style: { width: '230px' },
  });
  searchInp.addEventListener('input', () => { dockSearch = searchInp.value; render(); });

  const filteredEntries = dockEntries.filter((e) => {
    if (dockBerthFilter && e.dock_id !== dockBerthFilter) return false;
    if (dockLinkFilter === 'linked' && !e.movement_id) return false;
    if (dockLinkFilter === 'unlinked' && e.movement_id) return false;
    if (dockSearch.trim()) {
      const q = dockSearch.trim().toLowerCase();
      const blob = [e.vessel_name, e.section_dock, e.dock_code, e.tanks_raw, e.tender_nbr, e.inspector, e.move_code]
        .filter(Boolean).join(' ').toLowerCase();
      if (!blob.includes(q)) return false;
    }
    return true;
  });

  const unlinkedCnt = dockEntries.filter((e) => !e.movement_id).length;

  return h('div', { class: 'tm-subview' },
    modeBar,
    pasteBox,
    benchStrip,
    h('div', { class: 'panel tm-table-panel' },
      h('div', { class: 'tm-panel-bar' },
        h('b', { style: { fontSize: '12.5px' } }, `Historical Dock Visits (${filteredEntries.length}/${dockEntries.length})`),
        searchInp,
        h('div', { class: 'group seg' },
          [
            ['all', 'All'],
            ['linked', `Linked (${dockEntries.length - unlinkedCnt})`],
            ['unlinked', `Unlinked (${unlinkedCnt})`],
          ].map(([k, lbl]) => h('button', {
            class: `toggle-pill ${dockLinkFilter === k ? 'on' : ''}`,
            style: { padding: '1px 7px', fontSize: '11.5px' },
            onclick: () => { dockLinkFilter = k; render(); },
          }, lbl))),
        dockBerthFilter ? h('button', {
          class: 'active-chip', style: { padding: '1px 6px', fontSize: '11px' },
          onclick: () => { dockBerthFilter = ''; render(); },
        }, `${data.topology?.docks?.[dockBerthFilter]?.name || dockBerthFilter} ×`) : null),
      h('div', { class: 'tm-table-scroll' },
        filteredEntries.length
          ? h('table', { class: 'grid' },
              h('thead', {}, h('tr', {},
                h('th', { title: 'The portal heading "BARGE DOCK 1A" is berth A at Barge Dock 1, not the 16" line.' }, 'Dock · berth'),
                h('th', { title: 'The pipe most likely used, worked out from the dock and the cargo. The portal does not say.' }, 'Likely line'),
                h('th', {}, 'Vessel / Barge'),
                h('th', {}, 'Dir'),
                h('th', {}, 'Shore Tanks'),
                h('th', { class: 'num' }, 'BBL'),
                h('th', {}, 'Ready / NOR'),
                h('th', {}, 'Docked'),
                h('th', { class: 'num' }, 'Wait'),
                h('th', {}, 'Start → Finish'),
                h('th', { class: 'num' }, 'Pre-Pump Hold'),
                h('th', { class: 'num' }, 'Rate bbl/h'),
                h('th', {}, 'Inspector'),
                h('th', {}, 'Linked HELM Move'))),
              h('tbody', {}, filteredEntries.map((e) => {
                const linkSel = h('select', { style: { maxWidth: '175px', fontSize: '11px', padding: '1px 4px' } },
                  options(bostcoMoveChoices, e.movement_id ? String(e.movement_id) : ''));
                linkSel.addEventListener('change', async () => {
                  try {
                    await post(`/bostco/dock-log/${e.id}/link`, {
                      movement_id: linkSel.value ? Number(linkSel.value) : null,
                      apply_to_movement: true,
                    });
                    await refreshBoard();
                    await reloadOverview({ quiet: true });
                  } catch (err) {
                    toast(err.message, { kind: 'error' });
                  }
                });
                const isLoad = (e.direction || '').toLowerCase() === 'load';
                return h('tr', {},
                  h('td', {}, h('span', { class: 'pill', title: e.section_dock || e.dock_code }, dockBerthLabel(e))),
                  h('td', { class: 'small muted' }, (data.corridors || []).find((c) => c.id === e.corridor_id)?.line_name || '—'),
                  h('td', {},
                    h('b', {}, e.vessel_name),
                    e.tender_nbr && e.tender_nbr !== 'NOR' ? h('span', { class: 'small muted mono' }, ` #${e.tender_nbr}`) : null),
                  h('td', {}, h('span', { class: `pill ${isLoad ? '' : 'ok'}` }, e.direction || '—')),
                  h('td', { class: 'mono small' },
                    (e.tank_ids || []).join(', ') || e.tanks_raw || '—',
                    e.multi_grade ? h('span', { class: 'pill warn', style: { marginLeft: '4px' } }, 'Multi') : null),
                  h('td', { class: 'num mono' }, e.bbls != null ? fmtNum(e.bbls) : '—'),
                  h('td', { class: 'mono small' }, shortTs(e.ready_at || e.nor_at)),
                  h('td', { class: 'mono small' }, shortTs(e.docked_at)),
                  h('td', { class: 'num mono small' },
                    e.berth_wait_hrs != null
                      ? h('span', { class: e.berth_wait_hrs >= 6 ? 'neg' : '' }, `${fmtNum(e.berth_wait_hrs, 1)}h`)
                      : '—'),
                  h('td', { class: 'mono small' },
                    `${shortTs(e.start_at)} → ${e.finish_missing ? `${shortTs(e.hose_off_at)}*` : shortTs(e.finish_at)}`),
                  h('td', { class: 'num mono small' },
                    e.pre_pump_hrs != null
                      ? h('span', { class: e.pre_pump_hrs >= 4 ? 'neg' : '' }, `${fmtNum(e.pre_pump_hrs, 1)}h`)
                      : '—'),
                  h('td', { class: 'num mono small' },
                    e.achieved_rate_bbl_hr != null && !e.finish_missing ? fmtNum(e.achieved_rate_bbl_hr, 0) : '—'),
                  h('td', { class: 'small' }, e.inspector || e.inspector_raw || '—'),
                  h('td', {},
                    h('div', { style: { display: 'flex', alignItems: 'center', gap: '4px' } },
                      linkSel,
                      e.movement_id ? h('button', {
                        class: 'btn xs',
                        title: `Open ${e.move_code} in Movement Drawer`,
                        onclick: () => routeToMovement(e.movement_id),
                      }, 'Open →') : null)));
              })))
          : h('div', { class: 'empty' }, 'Paste the Kinder Morgan Historical Dock Scheduler text above (or press Ctrl+V) to fill in dock visits and the rates each dock has actually achieved.'))));
}

function renderScadaAndShellElements() {
  const tp = data.throughput || {};
  const cong = data.congestion || {};
  const orders = data.portal_orders || [];

  const monthInput = h('input', { type: 'month', value: selectedMonth || (data.today || '').slice(0, 7) });
  monthInput.addEventListener('change', () => {
    if (monthInput.value) { selectedMonth = monthInput.value; reloadOverview({ quiet: true }); }
  });

  const fileInp = h('input', {
    type: 'file', multiple: true, accept: '.csv', class: 'hidden',
    onchange: (e) => uploadLineSegmentCsvFiles([...(e.target.files || [])]),
  });
  const csvBar = h('div', { class: 'tm-csv-bar', onclick: () => fileInp.click() },
    h('b', {}, 'Drop Kinder Morgan BOSTCO Line Segment.csv'),
    h('span', { class: 'small muted' }, 'Deduplicates overlapping exports, measures ORDER_NBR queue velocity, and auto-links Gunvor moves.'),
    h('div', { class: 'spacer' }),
    cong.overall_orders_per_day ? h('span', { class: 'pill' }, `Velocity: ${cong.overall_orders_per_day} orders/day`) : null,
    h('span', { class: 'small muted' }, '1× Month:'),
    h('span', { onclick: (e) => e.stopPropagation() }, monthInput),
    fileInp);

  csvBar.addEventListener('dragover', (e) => { e.preventDefault(); csvBar.classList.add('over'); });
  csvBar.addEventListener('dragleave', () => csvBar.classList.remove('over'));
  csvBar.addEventListener('drop', (e) => {
    e.preventDefault();
    csvBar.classList.remove('over');
    const csvs = [...(e.dataTransfer?.files || [])].filter((f) => f.name.toLowerCase().endsWith('.csv'));
    if (csvs.length) uploadLineSegmentCsvFiles(csvs);
  });

  const shellStrip = h('div', { class: 'tm-shell-strip' },
    (tp.tanks || []).map((t) => {
      const pct = Math.min(100, t.utilization_pct || 0);
      const tone = t.excess_bbl > 0 ? 'danger' : pct >= 85 ? 'warn' : '';
      return h('div', { class: 'tm-shell-card' },
        h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' } },
          h('span', {}, h('b', {}, t.tank_id), ' ', h('span', { class: `grade-tag grade-${t.grade}` }, t.grade)),
          h('span', { class: `mono small ${t.excess_bbl > 0 ? 'neg' : 'muted'}` }, `${t.utilization_pct}%`)),
        h('div', { class: 'meter', style: { margin: '4px 0' } },
          h('div', { class: `fill ${tone}`, style: { width: `${pct}%` } })),
        h('div', { class: 'small muted', style: { display: 'flex', justifyContent: 'space-between' } },
          h('span', {}, `${fmtNum(t.total_inbound_bbl)} / ${fmtNum(t.nominal_shell_bbl)}`),
          t.excess_bbl > 0
            ? h('b', { class: 'neg' }, `+$${fmtNum(t.excess_fee_usd)}`)
            : h('span', {}, t.transfer_in_bbl > 0 ? `incl ${fmtNum(t.transfer_in_bbl)} xfer` : `${fmtNum(t.headroom_bbl)} left`)));
    }));

  const idleCnt = orders.filter((o) => o.is_idle_gap).length;
  const jumpCnt = orders.filter((o) => o.out_of_sequence).length;
  const unlinkedCnt = orders.filter((o) => !o.movement_id).length;

  const filteredOrders = orders.filter((o) => {
    if (portalFilter === 'idle' && !o.is_idle_gap) return false;
    if (portalFilter === 'jump' && !o.out_of_sequence) return false;
    if (portalFilter === 'unlinked' && o.movement_id) return false;
    return true;
  });

  const bostcoMoveChoices = [['', '— Unlinked —']];
  for (const m of [...(state.board?.movements || [])].filter((x) => x.location === 'BOSTCO').reverse()) {
    bostcoMoveChoices.push([String(m.id), `${m.move_code} (${fmtDate(m.move_date)}) · ${(m.transport || m.description || m.movement_type).slice(0, 30)}`]);
  }

  return [
    csvBar,
    shellStrip,
    h('div', { class: 'panel tm-table-panel' },
      h('div', { class: 'tm-panel-bar' },
        h('b', { style: { fontSize: '12.5px' } }, `Portal Line Segment Orders (${filteredOrders.length}/${orders.length})`),
        h('div', { class: 'group seg' },
          [
            ['all', 'All'],
            ['idle', `>=48h Idle (${idleCnt})`],
            ['jump', `Queue Jumps (${jumpCnt})`],
            ['unlinked', `Unlinked (${unlinkedCnt})`],
          ].map(([k, lbl]) => h('button', {
            class: `toggle-pill ${portalFilter === k ? 'on' : ''}`,
            style: { padding: '1px 8px', fontSize: '11.5px' },
            onclick: () => { portalFilter = k; render(); },
          }, lbl))),
        h('div', { class: 'spacer' }),
        h('span', { class: 'small muted' }, `Renewal notice: May 3, 2027 (${tp.renewal_120d_days_left}d) · Tank 100-14: 25d MTM`)),
      h('div', { class: 'tm-table-scroll' },
        filteredOrders.length
          ? h('table', { class: 'grid' },
              h('thead', {}, h('tr', {},
                h('th', {}, 'Order #'), h('th', {}, 'Closeout'), h('th', { title: 'Worked out from the SCADA segment names and their line-fill volumes' }, 'Line'),
                h('th', { class: 'num' }, 'Line BBL'), h('th', {}, 'Queue / Idle Audit'),
                h('th', {}, 'Physical Pipe Chain'), h('th', {}, 'HELM Movement'))),
              h('tbody', {}, [...filteredOrders].reverse().map((o) => {
                const linkSel = h('select', { style: { maxWidth: '210px', fontSize: '11.5px', padding: '2px 5px' } },
                  options(bostcoMoveChoices, o.movement_id ? String(o.movement_id) : ''));
                linkSel.addEventListener('change', async () => {
                  await post(`/bostco/orders/${o.order_nbr}/link`, { movement_id: linkSel.value ? Number(linkSel.value) : null, fill_milestones: true });
                  await refreshBoard();
                  await reloadOverview({ quiet: true });
                });
                return h('tr', {},
                  h('td', { class: 'mono', style: { fontWeight: '700' } }, String(o.order_nbr)),
                  h('td', { class: 'mono small' }, o.closeout_display),
                  h('td', {}, h('span', { class: 'pill' }, o.corridor_name || o.corridor_id), o.containers ? ` ${o.containers}` : ''),
                  h('td', { class: 'num mono' }, fmtNum(o.total_linefill_bbl)),
                  h('td', {},
                    o.is_idle_gap ? h('span', { class: 'pill warn' }, `Idle ${fmtNum(o.gap_from_prev_hours, 1)}h`) : null,
                    o.out_of_sequence ? h('span', { class: 'pill danger' }, `Jumped −${o.jumped_by_orders}`) : null,
                    !o.is_idle_gap && !o.out_of_sequence ? h('span', { class: 'small muted' }, `+${fmtNum(o.gap_from_prev_hours, 1)}h`) : null),
                  h('td', { class: 'mono small desc', title: o.route_chain }, o.route_chain),
                  h('td', {}, linkSel));
              })))
          : h('div', { class: 'empty' }, 'Drop Kinder Morgan Line Segment.csv above to audit dock gaps and ORDER_NBR queue sequence.'))),
  ];
}
