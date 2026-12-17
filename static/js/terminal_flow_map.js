// BOSTCO site schematic, drawn the way the terminal is laid out (BOSTCO 101 deck, SCADA overview):
// the pipe spine runs west to east, Manifold 10 to Manifold 1, across Bridges 6, 5 and 4, and ends at the docks.
// Every pipe is one straight lane, every tank taps in at its own manifold, every dock sits at the east end of
// the lines that feed it. The picture answers one question: where is oil moving, and through which pipe.
// No tank volumes here (they are on the Tanks tab). Schematic, not to scale.
import { h, svg, fmtDate, fmtDay, addDays, hasLocation } from './util.js';
import { renderSiteMapSvg } from './terminal_site_map.js';

const VIEW_W = 960;
const BASE_H = 618;        // drawing height when the panel is wide and short
const MAX_H = 800;
const RACK_TOP = 138;
const BASE_RACK_H = 352;   // the pipe rack is the only part that stretches with the panel

// West -> east. Spacing is schematic: the island (M3-M1) and the two areas holding Gunvor tanks get the room.
const STATION_X = {
  M10: 84, M9: 136, M8: 192, M7: 252, M6: 312, B6: 356, M5: 432, M4: 492, B5: 544, B4: 590, M3: 642, M2: 702, M1: 772,
};
const STATION_ORDER = ['M10', 'M9', 'M8', 'M7', 'M6', 'B6', 'M5', 'M4', 'B5', 'B4', 'M3', 'M2', 'M1'];
const AREAS = [
  { label: 'AREA 5', x0: 66, x1: 162 },
  { label: 'AREA 4', x0: 166, x1: 340 },
  { label: 'AREA 3', x0: 372, x1: 518 },
  { label: 'AREA 1 · ISLAND', x0: 616, x1: 842 },
];

const RACK_X0 = 66;
const RACK_X1 = 846;
const DOCK_X = 852;
const DOCK_W = 102;
const FORK_X = 838;   // where the 12" LSFO line splits to Ship Dock 1 and Ship Dock 2
const FORK_X_20 = 830;   // where the 20" Area 1 VGO/FO line splits to Ship Dock 1 and Ship Dock 2
const RAIL_TIE_X = 168;   // the rail lines come down from the rack beside Manifold 8

// One lane per pipe, ordered so that no lane has to cross another to reach its dock. y is for the base height.
const BASE_LANES = [
  { id: 'RAIL_RC',    y: 160, x0: RAIL_TIE_X, x1: STATION_X.M5 + 30, label: null },   // ends past the M5 tanks
  { id: 'BD1A',       y: 184, x0: 70, x1: DOCK_X, label: '16" 1A', dock: 'BD1' },
  { id: 'BD1B',       y: 204, x0: 70, x1: DOCK_X, label: '16" 1B', dock: 'BD1' },
  { id: 'SD1B_MAIN',  y: 242, x0: 70, x1: DOCK_X, label: '36" B', dock: 'SD1' },
  { id: 'SD12_SEG',   y: 268, x0: 70, x1: FORK_X, label: '12" LSFO', dock: null },
  { id: 'SD12_20',    y: 292, x0: STATION_X.M3, x1: FORK_X_20, label: '20" VGO/FO', dock: null },
  { id: 'SD2A_MAIN',  y: 318, x0: 70, x1: DOCK_X, label: '36" A', dock: 'SD2' },
  { id: 'BD2A',       y: 356, x0: 70, x1: DOCK_X, label: '16" 2A', dock: 'BD2' },
  { id: 'BD2B',       y: 376, x0: 70, x1: DOCK_X, label: '16" 2B', dock: 'BD2' },
  { id: 'BD3A',       y: 414, x0: 70, x1: DOCK_X, label: '16" 3A', dock: 'BD3' },
  { id: 'BD3B',       y: 434, x0: 70, x1: DOCK_X, label: '16" 3B', dock: 'BD3' },
  { id: 'SPINE_XFER', y: 468, x0: 70, x1: STATION_X.M1, label: 'Transfer' },
];
const DOCK_H = 46;
const BASE_DOCKS = [
  { id: 'BD1', y: 171, lines: ['BD1A', 'BD1B'] },
  { id: 'SD1', y: 229, lines: ['SD1B_MAIN', 'SD12_SEG', 'SD12_20'] },
  { id: 'SD2', y: 285, lines: ['SD2A_MAIN', 'SD12_SEG', 'SD12_20'] },
  { id: 'BD2', y: 343, lines: ['BD2A', 'BD2B'] },
  { id: 'BD3', y: 401, lines: ['BD3A', 'BD3B'] },
];
const RAIL_BOX = { x: 92, y: 78, w: 152, h: 42 };
const TANK_W = 50;
const TANK_H = 34;

// Vertical layout, set at the start of every draw: the rack stretches so the drawing fills the panel instead of
// leaving empty bands above and below; boxes and text keep their size.
let VIEW_H;
let RACK;
let LANES;
let LANE_BY_ID;
let FORK_Y;
let FORK_Y_20;
let DOCK_BOXES;
let TANK_Y;
let PEER_Y;

function setLayout(viewH) {
  VIEW_H = viewH;
  const k = (viewH - (BASE_H - BASE_RACK_H)) / BASE_RACK_H;
  const sy = (y) => Math.round(RACK_TOP + (y - RACK_TOP) * k);
  RACK = { x0: RACK_X0, x1: RACK_X1, y0: RACK_TOP, y1: sy(RACK_TOP + BASE_RACK_H) };
  LANES = BASE_LANES.map((l) => ({ ...l, y: sy(l.y) }));
  LANE_BY_ID = Object.fromEntries(LANES.map((l) => [l.id, l]));
  DOCK_BOXES = BASE_DOCKS.map((d) => ({ ...d, y: sy(d.y + DOCK_H / 2) - DOCK_H / 2 }));
  const dockY = Object.fromEntries(DOCK_BOXES.map((d) => [d.id, d.y]));
  FORK_Y = { SD1: dockY.SD1 + DOCK_H - 9, SD2: dockY.SD2 + 9 };         // 12" LSFO enters each ship dock box
  FORK_Y_20 = { SD1: dockY.SD1 + DOCK_H - 15, SD2: dockY.SD2 + 15 };    // 20" VGO/FO enters just inside
  TANK_Y = RACK.y1 + 30;
  PEER_Y = TANK_Y + 54;
}

/** Drawing height that matches the shape of the map panel (measured from the panel, not from what is in it). */
function pickViewHeight() {
  const panel = document.querySelector('.tm-map-panel');
  const host = panel || document.getElementById('view-terminal');
  const rect = host?.getBoundingClientRect();
  if (!rect || rect.width < 300 || rect.height < 300) return BASE_H;
  // Below the panel bar and up to two rows of movement chips; without a panel yet, the left 58% of the view.
  const w = (panel ? rect.width : rect.width * 0.575) - 12;
  const hgt = (panel ? rect.height : rect.height - 50) - 104;
  return Math.max(BASE_H, Math.min(MAX_H, Math.round((VIEW_W * hgt) / w)));
}
// Which side of its manifold a Gunvor tank hangs on (two tanks of a pair sit either side of the same manifold).
const TANK_SIDE = { '100-14': 'L', '100-16': 'R', '30-1': 'L', '30-2': 'R', '200-7': 'L', '200-3': 'R' };

const COLOR = {
  hsfo: '#0a8fc4', lsfo: '#c57f00', mixed: '#0b5cad', rail: '#6d28d9', xfer: '#0f766e', danger: '#c0262d',
  idle: '#c3ccd8', idleLsfo: '#dcc588', explore: '#2563eb',
};

const clipTxt = (s, n = 22) => {
  const str = String(s || '').trim();
  return str.length > n ? `${str.slice(0, n - 1)}…` : str;
};

function clickable(el, fn) {
  el.style.cursor = 'pointer';
  el.addEventListener('click', (ev) => { ev.stopPropagation(); fn(); });
  return el;
}

const txt = (x, y, str, o = {}) => svg('text', {
  x, y, fill: o.fill || '#15191f', 'font-size': o.size || 8.6, 'font-weight': o.weight || 500,
  'text-anchor': o.anchor || 'start', ...(o.spacing ? { 'letter-spacing': o.spacing } : {}),
}, str);

const tip = (str) => svg('title', {}, str);

function dockIdFromCode(code) {
  const m = String(code || '').toUpperCase().match(/^(SHIP|BAR)\D*(\d)/);
  return m ? `${m[1] === 'SHIP' ? 'SD' : 'BD'}${m[2]}` : null;
}

/** Where every Gunvor tank is drawn: under its manifold, left or right of the tick. */
function tankGeometry(data) {
  const tankManifold = data.topology?.tank_manifold || {};
  const out = {};
  const used = {};
  for (const tk of data.tanks || []) {
    const mf = tankManifold[tk.id];
    const xm = STATION_X[mf];
    if (xm == null) continue;
    let side = TANK_SIDE[tk.id];
    if (!side || used[`${mf}${side}`]) side = used[`${mf}L`] ? 'R' : 'L';
    used[`${mf}${side}`] = true;
    const x = side === 'L' ? xm - 4 - TANK_W : xm + 4;
    out[tk.id] = { id: tk.id, grade: tk.grade, manifold: mf, xm, x, cx: x + TANK_W / 2, side };
  }
  return out;
}

function moveColor(m, kind, tankGeo) {
  if (m.status === 'danger') return COLOR.danger;
  if (kind === 'rail') return COLOR.rail;
  if (kind === 'xfer' || kind === 'local') return COLOR.xfer;
  const grades = new Set((m.grades || []).map((g) => String(g).toUpperCase().slice(0, 2)));
  for (const tid of m.tanks || []) if (tankGeo[tid]) grades.add(String(tankGeo[tid].grade || '').toUpperCase().slice(0, 2));
  if (m.multi_grade || (grades.has('HS') && grades.has('LS'))) return COLOR.mixed;
  return grades.has('HS') ? COLOR.hsfo : COLOR.lsfo;
}

/** The path oil takes for one movement, as polylines drawn in the direction of flow. */
function computeFlow(m, ctx) {
  const { tankGeo, corMeta, tankManifold } = ctx;
  const ex = m.execution || {};
  const cid = ex.corridor_id || '';
  if (!cid) return null;
  const deltas = (m.leg_deltas || []).filter((d) => tankGeo[d.tank_id]);
  const outT = [...new Set(deltas.filter((d) => d.bbl < -0.5).map((d) => d.tank_id))];
  const inT = [...new Set(deltas.filter((d) => d.bbl > 0.5).map((d) => d.tank_id))];
  const known = [...new Set((m.tanks || []).filter((t) => tankGeo[t]))];
  const name = clipTxt(m.transport && m.transport !== 'TBN' ? m.transport : (m.counterparty || m.description || m.move_code), 18);
  const kb = ex.gross_bbl >= 500 ? ` (${Math.round(ex.gross_bbl / 1000)} kb)` : '';
  const flow = { move: m, lane: cid, paths: [], dots: [], dockId: null, tanks: {}, peers: [], jumper: null };
  const top = (tid) => [tankGeo[tid].cx, TANK_Y];

  if (cid === 'NO_LINE') {
    flow.kind = 'local';
    flow.color = moveColor(m, 'local', tankGeo);
    if (outT.length === 1 && inT.length === 1 && tankGeo[outT[0]].manifold === tankGeo[inT[0]].manifold) {
      flow.jumper = { from: outT[0], to: inT[0] };
      flow.tanks[outT[0]] = 'out';
      flow.tanks[inT[0]] = 'in';
      flow.chipLabel = `${outT[0]} → ${inT[0]} · in-pair, no line${kb}`;
    } else {
      for (const t of known) flow.tanks[t] = 'work';
      flow.chipLabel = `${known.join(' + ') || 'Tank'} · in-tank work · ${name}`;
    }
    return flow;
  }

  const lane = LANE_BY_ID[cid];
  if (!lane) return null;

  if (cid === 'SPINE_XFER') {
    flow.kind = 'xfer';
    flow.color = moveColor(m, 'xfer', tankGeo);
    const peers = (m.peer_tanks || []).filter((t) => STATION_X[tankManifold[t]] != null);
    const peerPt = (t) => [STATION_X[tankManifold[t]], PEER_Y];
    let sources = outT.map((t) => ({ id: t, pt: top(t) }));
    let sinks = inT.map((t) => ({ id: t, pt: top(t) }));
    if (sources.length && !sinks.length) { sinks = peers.map((t) => ({ id: t, pt: peerPt(t), peer: true })); flow.peers = peers; }
    else if (sinks.length && !sources.length) { sources = peers.map((t) => ({ id: t, pt: peerPt(t), peer: true })); flow.peers = peers; }
    for (const s of sources) if (!s.peer) flow.tanks[s.id] = 'out';
    for (const s of sinks) if (!s.peer) flow.tanks[s.id] = 'in';
    for (const s of sources) {
      for (const d of sinks) {
        flow.paths.push([s.pt, [s.pt[0], lane.y], [d.pt[0], lane.y], d.pt]);
        flow.dots.push([s.pt[0], lane.y], [d.pt[0], lane.y]);
      }
    }
    if (!flow.paths.length) {
      // The far end is not known: show the tank tied in to the transfer line.
      for (const s of sources) { flow.paths.push([s.pt, [s.pt[0], lane.y]]); flow.dots.push([s.pt[0], lane.y]); }
      for (const d of sinks) { flow.paths.push([[d.pt[0], lane.y], d.pt]); flow.dots.push([d.pt[0], lane.y]); }
    }
    const a = sources.map((s) => s.id).join(' + ') || 'other customer';
    const b = sinks.map((s) => s.id).join(' + ') || 'other customer';
    flow.chipLabel = `${a} → ${b} · transfer line${kb}`;
    return flow;
  }

  if (cid === 'RAIL_RC') {
    flow.kind = 'rail';
    flow.color = moveColor(m, 'rail', tankGeo);
    flow.dockId = 'RAIL';
    const start = [RAIL_TIE_X, RAIL_BOX.y + RAIL_BOX.h];
    const dest = inT.length ? inT : known;
    for (const t of dest) {
      // The rail lines run from Manifold 8 to Manifold 5: a tank further east is not reached, so the path stops short.
      const reachable = tankGeo[t].xm >= STATION_X.M8 && tankGeo[t].xm <= STATION_X.M5;
      const endX = reachable ? tankGeo[t].cx : STATION_X.M5;
      const path = [start, [RAIL_TIE_X, lane.y], [endX, lane.y]];
      if (reachable) { path.push(top(t)); flow.dots.push([endX, lane.y]); }
      flow.paths.push(path);
      flow.tanks[t] = 'in';
    }
    if (!dest.length) flow.paths.push([start, [RAIL_TIE_X, lane.y]]);
    flow.chipLabel = `Rail → ${dest.join(' + ') || 'tank'} · ${name}${kb}`;
    return flow;
  }

  // Dock lines
  flow.kind = 'marine';
  flow.color = moveColor(m, 'marine', tankGeo);
  flow.dockId = ex.dock_id || lane.dock || null;
  const discharge = ex.direction === 'discharge' || (!outT.length && inT.length > 0);
  const tanks = discharge ? (inT.length ? inT : known) : (outT.length ? outT : known);
  let tail;   // from the lane to the dock, west to east
  if (cid === 'SD12_SEG' || cid === 'SD12_20') {
    const fx = cid === 'SD12_20' ? FORK_X_20 : FORK_X;
    const fy = (cid === 'SD12_20' ? FORK_Y_20 : FORK_Y)[flow.dockId];
    tail = fy ? [[fx, lane.y], [fx, fy], [DOCK_X, fy]] : [[fx, lane.y]];
  } else {
    tail = [[DOCK_X, lane.y]];
  }
  for (const t of tanks) {
    const outbound = [top(t), [tankGeo[t].cx, lane.y], ...tail];
    flow.paths.push(discharge ? [...outbound].reverse() : outbound);
    flow.dots.push([tankGeo[t].cx, lane.y]);
    flow.tanks[t] = discharge ? 'in' : 'out';
  }
  const dockShort = (corMeta[cid]?.short_name || cid).replace(' · ', ' ');
  flow.chipLabel = discharge
    ? `${dockShort} → ${tanks.join(' + ') || 'tank'} · ${name}${kb}`
    : `${tanks.join(' + ') || 'Tank'} → ${dockShort} · ${name}${kb}`;
  return flow;
}

const pathD = (pts) => pts.map((p, i) => `${i === 0 ? 'M' : 'L'} ${p[0]} ${p[1]}`).join(' ');

/** Arrowheads along a polyline: one in the middle of each leg, more on a long run. */
function arrowPoints(pts) {
  const out = [];
  for (let i = 0; i < pts.length - 1; i += 1) {
    const [x0, y0] = pts[i];
    const [x1, y1] = pts[i + 1];
    const len = Math.hypot(x1 - x0, y1 - y0);
    if (len < 26) continue;
    const n = Math.max(1, Math.round(len / 190));
    const deg = (Math.atan2(y1 - y0, x1 - x0) * 180) / Math.PI;
    for (let k = 1; k <= n; k += 1) {
      const f = k / (n + 1);
      out.push({ x: x0 + (x1 - x0) * f, y: y0 + (y1 - y0) * f, deg });
    }
  }
  return out;
}

const clock = (isoTs, dayIso) => {
  if (!isoTs) return '';
  const hm = isoTs.slice(11, 16);
  return isoTs.slice(0, 10) === dayIso ? hm : `${fmtDate(isoTs)} ${hm}`;
};

export function renderOilFlowMap(ctx) {
  const { data, mapDate, mapScope, mapView = 'site', horizonDays, selectedCorridor, selectedTankId, highlightMoveId, activeMoves, onStateChange } = ctx;
  setLayout(pickViewHeight());
  const todayIso = data.today;
  const topo = data.topology || {};
  const tankManifold = topo.tank_manifold || {};
  const pairs = topo.pairs || {};
  const docksMeta = topo.docks || {};
  const lsfoOnly = new Set(topo.lsfo_dedicated || []);
  const corMeta = Object.fromEntries((data.corridors || []).map((c) => [c.id, c]));
  const tankGeo = tankGeometry(data);
  const flowCtx = { tankGeo, corMeta, tankManifold };

  const dayFlows = activeMoves.map((m) => computeFlow(m, flowCtx)).filter(Boolean);
  const focusMove = highlightMoveId ? ((data.gantt_movements || []).find((m) => m.id === highlightMoveId) || null) : null;
  const focusFlow = focusMove && hasLocation(focusMove, 'BOSTCO') ? computeFlow(focusMove, flowCtx) : null;
  const shown = focusFlow ? [focusFlow] : dayFlows;
  const exploring = !focusFlow && (selectedTankId || selectedCorridor);
  const dim = Boolean(focusFlow || exploring);

  // ---- what is in use
  const dockFlows = {};
  const tankState = {};
  const peerState = {};
  const busyLanes = new Set();
  for (const fl of shown) {
    if (fl.dockId) (dockFlows[fl.dockId] ||= []).push(fl);
    if (fl.paths.length) busyLanes.add(fl.lane);
    for (const [tid, st] of Object.entries(fl.tanks)) (tankState[tid] ||= []).push({ st, color: fl.color, flow: fl });
    for (const p of fl.peers) peerState[p] = fl;
  }

  // ---- tank reach (click a tank): every line passes every manifold, except that high-sulphur cannot use the
  // LSFO-only lines and the rail lines only run M8 to M5.
  const reachLanes = new Set();
  const dockVisits = {};
  const selTank = selectedTankId && !focusFlow ? tankGeo[selectedTankId] : null;
  if (selTank) {
    const highSulfur = String(selTank.grade || '').toUpperCase().startsWith('HS');
    for (const lane of LANES) {
      if (lane.id === 'RAIL_RC') {
        if (selTank.xm >= STATION_X.M8 && selTank.xm <= STATION_X.M5) reachLanes.add(lane.id);
      } else if (lane.id === 'SD12_20') {
        if (selTank.xm >= STATION_X.M3) reachLanes.add(lane.id);
      } else if (!(highSulfur && lsfoOnly.has(lane.id))) {
        reachLanes.add(lane.id);
      }
    }
    for (const [code, st] of Object.entries(data.dock_logs?.tank_dock_matrix?.[selectedTankId] || {})) {
      const dk = dockIdFromCode(code);
      if (dk) dockVisits[dk] = (dockVisits[dk] || 0) + (st.count || 0);
    }
  }
  const selLane = !focusFlow && !selTank && selectedCorridor ? LANE_BY_ID[selectedCorridor] : null;

  // ---- top bar and the list of flows
  const topBar = h('div', { class: 'tm-panel-bar' },
    h('div', { class: 'tm-day-scrubber' },
      h('button', { class: 'btn xs', title: 'Previous day', onclick: () => onStateChange({ mapDate: addDays(mapDate || todayIso, -1), mapScope: 'day' }) }, '◀'),
      h('span', { class: `tm-day-readout ${mapScope === 'day' && mapDate === todayIso ? 'is-today' : ''}` },
        mapScope === 'window' ? `Next ${horizonDays} days` : `${fmtDay(mapDate)}${mapDate === todayIso ? ' · Today' : ''}`),
      h('button', { class: 'btn xs', title: 'Next day', onclick: () => onStateChange({ mapDate: addDays(mapDate || todayIso, 1), mapScope: 'day' }) }, '▶'),
      mapDate !== todayIso || mapScope !== 'day' ? h('button', { class: 'btn xs', onclick: () => onStateChange({ mapDate: todayIso, mapScope: 'day' }) }, 'Today') : null),
    h('div', { class: 'group seg' },
      h('button', { class: `toggle-pill ${mapScope === 'day' ? 'on' : ''}`, style: { padding: '1px 7px', fontSize: '11.5px' }, onclick: () => onStateChange({ mapScope: 'day' }) }, 'One day'),
      h('button', { class: `toggle-pill ${mapScope === 'window' ? 'on' : ''}`, style: { padding: '1px 7px', fontSize: '11.5px' }, onclick: () => onStateChange({ mapScope: 'window' }) }, `${horizonDays} days`)),
    h('div', { class: 'group seg', title: 'Switch between the BOSTCO site layout and the pipe-by-pipe lane schematic' },
      h('button', { class: `toggle-pill ${mapView === 'site' ? 'on' : ''}`, style: { padding: '1px 7px', fontSize: '11.5px' }, onclick: () => onStateChange({ mapView: 'site' }) }, 'Site map'),
      h('button', { class: `toggle-pill ${mapView === 'schematic' ? 'on' : ''}`, style: { padding: '1px 7px', fontSize: '11.5px' }, onclick: () => onStateChange({ mapView: 'schematic' }) }, 'Pipe lanes')),
    h('div', { class: 'spacer' }),
    h('span', { class: 'tm-map-legend' },
      h('i', { class: 'tm-leg-line', style: { background: COLOR.lsfo } }), 'LSFO',
      h('i', { class: 'tm-leg-line', style: { background: COLOR.hsfo } }), 'HSFO',
      h('i', { class: 'tm-leg-line', style: { background: COLOR.xfer } }), 'Transfer',
      h('i', { class: 'tm-leg-line', style: { background: COLOR.rail } }), 'Rail',
      mapView === 'schematic' ? h('i', { class: 'tm-leg-line', style: { background: COLOR.idleLsfo } }) : null,
      mapView === 'schematic' ? 'LSFO-only' : null));

  const flowsStrip = h('div', { class: 'tm-active-flows' },
    h('span', { class: 'tm-flows-lbl' }, mapScope === 'window' ? `Moving in ${horizonDays} days (${dayFlows.length}):` : `Moving ${fmtDate(mapDate)} (${dayFlows.length}):`),
    dayFlows.length
      ? dayFlows.map((fl) => h('button', {
          type: 'button',
          class: `tm-flow-chip ${highlightMoveId === fl.move.id ? 'on' : ''} ${fl.move.status === 'danger' ? 'danger' : fl.move.status === 'warning' ? 'warn' : ''}`,
          title: `${fl.move.move_code} · ${fl.move.execution?.route_text || ''}\nClick to show only this movement (click again for all)`,
          onclick: () => onStateChange({ highlightMoveId: highlightMoveId === fl.move.id ? null : fl.move.id, selectedTankId: '', selectedCorridor: '' }),
        }, h('span', { class: 'tm-flow-dot', style: { background: fl.color } }), fl.chipLabel))
      : h('span', { class: 'small muted' }, `Nothing is planned through BOSTCO pipes on ${fmtDay(mapDate)}. Step ◀ ▶, or click a tank to see where it can go.`),
    focusFlow && !dayFlows.some((f) => f.move.id === focusFlow.move.id)
      ? h('button', { type: 'button', class: 'tm-flow-chip on', onclick: () => onStateChange({ highlightMoveId: null }) },
          h('span', { class: 'tm-flow-dot', style: { background: focusFlow.color } }), `${focusFlow.chipLabel} ×`)
      : null);

  if (mapView === 'site') {
    const siteSvg = renderSiteMapSvg({
      data, mapDate, mapScope, shown, activeMoves, dockFlows, tankState, peerState,
      selTank, reachLanes, dockVisits, selLane, exploring, dim,
      highlightMoveId, selectedTankId, selectedCorridor, onStateChange,
      COLOR, clipTxt, clickable, txt, tip, pathD, arrowPoints, clock,
    });
    return h('div', { class: 'panel tm-map-panel' }, topBar, flowsStrip, h('div', { class: 'tm-map-canvas tm-site-canvas' }, siteSvg));
  }

  // ---- drawing (pipe-by-pipe lane schematic)
  const els = [];
  const add = (...nodes) => els.push(...nodes.flat().filter(Boolean));

  // Water and the dock column at the east end
  add(svg('rect', { x: RACK.x1, y: 20, width: VIEW_W - RACK.x1, height: VIEW_H - 20, fill: '#dcebfb' }),
    svg('line', { x1: RACK.x1, y1: 20, x2: RACK.x1, y2: VIEW_H, stroke: '#7fa6cf', 'stroke-width': 1.4 }),
    txt(DOCK_X + DOCK_W / 2, 158, 'DOCKS', { anchor: 'middle', size: 8.4, weight: 700, fill: '#19497d', spacing: 0.6 }),
    txt(DOCK_X + DOCK_W / 2, DOCK_BOXES[DOCK_BOXES.length - 1].y + DOCK_H + 19, 'Houston Ship Channel', { anchor: 'middle', size: 7.8, fill: '#3b6491' }));

  // Header line
  add(txt(8, 13, 'BOSTCO · PIPE SPINE WEST → EAST', { size: 9.6, weight: 700, fill: '#26303d', spacing: 0.4 }),
    txt(VIEW_W - 8, 13, 'schematic, not to scale', { anchor: 'end', size: 8.2, fill: '#6b7482' }));

  // Tank yards
  for (const a of AREAS) {
    add(svg('rect', { x: a.x0, y: RACK.y1 + 6, width: a.x1 - a.x0, height: VIEW_H - RACK.y1 - 14, rx: 5, fill: '#eef1f5', stroke: '#d5dbe4', 'stroke-width': 1 }),
      txt((a.x0 + a.x1) / 2, VIEW_H - 14, a.label, { anchor: 'middle', size: 8, weight: 700, fill: '#7a8493', spacing: 0.6 }));
  }

  // Pipe rack, manifold ticks, bridges
  add(svg('rect', { x: RACK.x0, y: RACK.y0, width: RACK.x1 - RACK.x0, height: RACK.y1 - RACK.y0, rx: 4, fill: '#ffffff', stroke: '#c5cdd8', 'stroke-width': 1 }));
  for (const st of STATION_ORDER) {
    const x = STATION_X[st];
    const isBridge = st.startsWith('B');
    if (isBridge) {
      add(svg('rect', { x: x - 9, y: RACK.y0, width: 18, height: RACK.y1 - RACK.y0, fill: '#f1f4f8' }),
        svg('line', { x1: x - 9, y1: RACK.y0, x2: x - 9, y2: RACK.y1, stroke: '#cdd4de', 'stroke-width': 1, 'stroke-dasharray': '3,3' }),
        svg('line', { x1: x + 9, y1: RACK.y0, x2: x + 9, y2: RACK.y1, stroke: '#cdd4de', 'stroke-width': 1, 'stroke-dasharray': '3,3' }),
        txt(x, RACK.y0 - 5, `Bridge ${st.slice(1)}`, { anchor: 'middle', size: 8, weight: 700, fill: '#5b6676' }));
    } else {
      add(svg('line', { x1: x, y1: RACK.y0, x2: x, y2: RACK.y1, stroke: '#e3e7ed', 'stroke-width': 1 }),
        txt(x, RACK.y0 - 5, st, { anchor: 'middle', size: 8.4, weight: 700, fill: '#3d4755' }));
    }
  }

  // Lanes: every pipe, faint when idle
  for (const lane of LANES) {
    const isLsfo = lsfoOnly.has(lane.id);
    const cor = corMeta[lane.id] || {};
    const isSel = selLane?.id === lane.id;
    const reach = selTank && reachLanes.has(lane.id);
    const faded = dim && !busyLanes.has(lane.id) && !isSel && !reach;
    const pts = [[lane.x0, lane.y], [lane.x1, lane.y]];
    if (lane.id === 'SD12_20') {
      add(
        svg('path', { d: pathD([[70, lane.y], [lane.x0, lane.y]]), fill: 'none', stroke: '#dde3ec', 'stroke-width': 1, 'stroke-dasharray': '2,4', opacity: faded ? 0.35 : 0.8 }),
        svg('circle', { cx: lane.x0, cy: lane.y, r: 2, fill: COLOR.idle, opacity: faded ? 0.45 : 1 }),
      );
    }
    add(svg('path', {
      d: pathD(pts), fill: 'none', stroke: isLsfo ? COLOR.idleLsfo : COLOR.idle, 'stroke-width': 1.5,
      'stroke-linecap': 'round', opacity: faded ? 0.45 : 1,
    }));
    if (lane.id === 'SD12_SEG' || lane.id === 'SD12_20') {
      const fx = lane.id === 'SD12_20' ? FORK_X_20 : FORK_X;
      const fyMap = lane.id === 'SD12_20' ? FORK_Y_20 : FORK_Y;
      const stroke = isLsfo ? COLOR.idleLsfo : COLOR.idle;
      for (const fy of Object.values(fyMap)) {
        add(svg('path', { d: pathD([[fx, lane.y], [fx, fy], [DOCK_X, fy]]), fill: 'none', stroke, 'stroke-width': 1.5, opacity: faded ? 0.45 : 1 }));
      }
    }
    if (lane.id === 'RAIL_RC') {
      add(svg('path', { d: pathD([[RAIL_TIE_X, RAIL_BOX.y + RAIL_BOX.h], [RAIL_TIE_X, lane.y]]), fill: 'none', stroke: COLOR.idle, 'stroke-width': 1.5, opacity: faded ? 0.45 : 1 }));
    }
    if (isSel) {
      const selPts = lane.id === 'SD12_SEG' ? [[lane.x0, lane.y], [FORK_X, lane.y]]
        : lane.id === 'SD12_20' ? [[lane.x0, lane.y], [FORK_X_20, lane.y]]
        : pts;
      add(svg('path', { d: pathD(selPts), fill: 'none', stroke: COLOR.explore, 'stroke-width': 3, 'stroke-dasharray': '6,3', 'stroke-linecap': 'round' }));
    }
    if (lane.label) {
      add(txt(RACK.x0 - 5, lane.y + 3, lane.label, { anchor: 'end', size: 8.2, weight: isSel || busyLanes.has(lane.id) ? 700 : 600, fill: isSel ? COLOR.explore : isLsfo ? '#8a5a00' : '#4a5563' }));
    }
    // A wide invisible strip makes the thin pipe easy to click.
    const hitX = lane.label ? 2 : lane.x0;
    const hit = svg('rect', { x: hitX, y: lane.y - 7, width: lane.x1 - hitX, height: 14, fill: 'transparent' },
      tip(`${cor.name || lane.id}\n${cor.notes || ''}\nClick to filter the schedule to this line`));
    add(clickable(hit, () => onStateChange({ highlightMoveId: null, selectedTankId: '', selectedCorridor: selectedCorridor === lane.id ? '' : lane.id })));
  }

  // Reach of the selected tank
  if (selTank) {
    for (const lane of LANES) {
      if (!reachLanes.has(lane.id)) continue;
      const from = [selTank.cx, lane.y];
      const segs = [];
      if (lane.id === 'SPINE_XFER') segs.push([[lane.x0, lane.y], [lane.x1, lane.y]]);
      else if (lane.id === 'RAIL_RC') segs.push([[RAIL_TIE_X, lane.y], from]);
      else if (lane.id === 'SD12_SEG') segs.push([from, [FORK_X, lane.y]], [[FORK_X, FORK_Y.SD1], [FORK_X, FORK_Y.SD2]], [[FORK_X, FORK_Y.SD1], [DOCK_X, FORK_Y.SD1]], [[FORK_X, FORK_Y.SD2], [DOCK_X, FORK_Y.SD2]]);
      else if (lane.id === 'SD12_20') segs.push([from, [FORK_X_20, lane.y]], [[FORK_X_20, FORK_Y_20.SD1], [FORK_X_20, FORK_Y_20.SD2]], [[FORK_X_20, FORK_Y_20.SD1], [DOCK_X, FORK_Y_20.SD1]], [[FORK_X_20, FORK_Y_20.SD2], [DOCK_X, FORK_Y_20.SD2]]);
      else segs.push([from, [lane.x1, lane.y]]);
      for (const s of segs) add(svg('path', { d: pathD(s), fill: 'none', stroke: COLOR.explore, 'stroke-width': 2.4, 'stroke-dasharray': '5,3', opacity: 0.85 }));
      add(svg('circle', { cx: selTank.cx, cy: lane.y, r: 2.4, fill: COLOR.explore }));
    }
    const topLaneY = Math.min(...LANES.filter((l) => reachLanes.has(l.id)).map((l) => l.y));
    add(svg('path', { d: pathD([[selTank.cx, TANK_Y], [selTank.cx, topLaneY]]), fill: 'none', stroke: COLOR.explore, 'stroke-width': 2.4, 'stroke-dasharray': '5,3', opacity: 0.85 }));
  }

  // Idle tank stubs up to the rack
  for (const tg of Object.values(tankGeo)) {
    if (tankState[tg.id] || selTank?.id === tg.id) continue;
    add(svg('line', { x1: tg.cx, y1: TANK_Y, x2: tg.cx, y2: RACK.y1, stroke: COLOR.idle, 'stroke-width': 1.5, opacity: dim ? 0.45 : 1 }));
  }

  // Oil moving: path, pulse, arrowheads, tie-in dots. While a tank or a line is being explored the day's
  // movements stay as a faint trace so the explored reach is what reads.
  const arrows = [];
  for (const fl of shown) {
    if (exploring) {
      for (const pts of fl.paths) {
        add(svg('path', { d: pathD(pts), fill: 'none', stroke: fl.color, 'stroke-width': 3, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', opacity: 0.2 }));
      }
      continue;
    }
    for (const pts of fl.paths) {
      const d = pathD(pts);
      add(svg('path', { d, fill: 'none', stroke: fl.color, 'stroke-width': 3.4, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }),
        svg('path', { d, fill: 'none', stroke: '#ffffff', 'stroke-width': 1.3, 'stroke-linecap': 'round', opacity: 0.85, class: 'tm-flow-pulse' }));
      for (const a of arrowPoints(pts)) {
        arrows.push(svg('polygon', {
          points: '5.5,0 -4.2,-4 -2.6,0 -4.2,4', fill: fl.color, stroke: '#ffffff', 'stroke-width': 0.8,
          transform: `translate(${a.x.toFixed(1)},${a.y.toFixed(1)}) rotate(${a.deg.toFixed(1)})`,
        }));
      }
    }
    for (const [dx, dy] of fl.dots) add(svg('circle', { cx: dx, cy: dy, r: 3, fill: fl.color, stroke: '#ffffff', 'stroke-width': 1 }));
    if (fl.jumper) {
      const a = tankGeo[fl.jumper.from];
      const b = tankGeo[fl.jumper.to];
      const y = TANK_Y + TANK_H / 2;
      const x0 = a.cx < b.cx ? a.x + TANK_W : a.x;
      const x1 = a.cx < b.cx ? b.x : b.x + TANK_W;
      add(svg('path', { d: pathD([[x0, y], [x1, y]]), fill: 'none', stroke: fl.color, 'stroke-width': 3.4 }));
      arrows.push(svg('polygon', {
        points: '4.5,0 -3.4,-3.4 -3.4,3.4', fill: fl.color, stroke: '#ffffff', 'stroke-width': 0.7,
        transform: `translate(${((x0 + x1) / 2).toFixed(1)},${y}) rotate(${x1 > x0 ? 0 : 180})`,
      }));
    }
  }
  add(arrows);

  // Rail rack
  {
    const rFlows = exploring ? [] : (dockFlows.RAIL || []);
    const first = rFlows[0];
    const isSel = selLane?.id === 'RAIL_RC';
    const rail = docksMeta.RAIL || {};
    const g = svg('g', { opacity: dim && !first && !isSel && !(selTank && reachLanes.has('RAIL_RC')) ? 0.5 : 1 },
      tip(`${rail.name || 'Rail rack'}\n${rail.notes || ''}\nRail lines run from the rack (M8) east to M5 only: they cannot reach Area 1.`),
      svg('rect', { x: RAIL_BOX.x, y: RAIL_BOX.y, width: RAIL_BOX.w, height: RAIL_BOX.h, rx: 5, fill: first ? '#f5f0ff' : '#ffffff', stroke: first ? first.color : isSel ? COLOR.explore : '#9aa6b5', 'stroke-width': first || isSel ? 2 : 1.2 }),
      txt(RAIL_BOX.x + 7, RAIL_BOX.y + 14, 'Rail rack', { size: 9.6, weight: 700 }),
      txt(RAIL_BOX.x + RAIL_BOX.w - 7, RAIL_BOX.y + 14, `${rail.capacity || 24} spots · Mon–Fri`, { anchor: 'end', size: 7.8, fill: '#5d6673' }),
      txt(RAIL_BOX.x + 7, RAIL_BOX.y + 30, first
        ? `${clipTxt(first.move.transport && first.move.transport !== 'TBN' ? first.move.transport : (first.move.description || first.move.move_code), 17)}${rFlows.length > 1 ? ` +${rFlows.length - 1}` : ''}`
        : 'reaches M8 to M5 only', { size: 8.6, weight: first ? 700 : 500, fill: first ? '#4c1d95' : '#7a8493' }));
    add(clickable(g, () => (first
      ? onStateChange({ highlightMoveId: highlightMoveId === first.move.id ? null : first.move.id, selectedTankId: '', selectedCorridor: '' })
      : onStateChange({ highlightMoveId: null, selectedTankId: '', selectedCorridor: selectedCorridor === 'RAIL_RC' ? '' : 'RAIL_RC' }))));
  }

  // Docks
  for (const box of DOCK_BOXES) {
    const meta = docksMeta[box.id] || {};
    const flows = exploring ? [] : (dockFlows[box.id] || []);   // exploring: the box says what the tank or line can do
    const first = flows[0];
    const isSel = selLane && box.lines.includes(selLane.id);
    const visits = dockVisits[box.id] || 0;
    const reach = selTank && box.lines.some((l) => reachLanes.has(l));
    const stroke = first ? first.color : isSel || reach ? COLOR.explore : '#8da9c8';
    const sub = meta.kind === 'ship'
      ? `${(meta.bridge || '').replace('B', 'Bridge ')} · ${meta.max_loa_ft || ''}' × ${meta.max_beam_ft || ''}'`
      : `${(meta.bridge || '').replace('B', 'Bridge ')} · ${meta.capacity || 4} barges`;
    let line3 = '';
    let line3Fill = '#7a8493';
    let line3Weight = 500;
    if (first) {
      const nm = clipTxt(first.move.transport && first.move.transport !== 'TBN' ? first.move.transport : (first.move.counterparty || first.move.move_code), 15);
      line3 = `${nm}${flows.length > 1 ? ` +${flows.length - 1}` : ''}`;
      line3Fill = '#0c2d4f';
      line3Weight = 700;
    } else if (selTank) {
      line3 = visits ? `${visits} visit${visits > 1 ? 's' : ''} from ${selTank.id}` : (reach ? 'no visits logged' : 'not on an LSFO-only line');
      line3Fill = visits ? '#1e40af' : '#7a8493';
      line3Weight = visits ? 700 : 500;
    }
    const names = flows.map((f) => `${f.move.move_code} ${f.move.transport || ''}${f.move.execution?.berth ? ` (berth ${f.move.execution.berth})` : ''}`).join('\n');
    const g = svg('g', { opacity: dim && !first && !isSel && !reach ? 0.5 : 1 },
      tip(`${meta.name || box.id}\n${meta.notes || ''}${names ? `\n\n${names}` : ''}`),
      svg('rect', { x: DOCK_X, y: box.y, width: DOCK_W, height: DOCK_H, rx: 5, fill: '#ffffff', stroke, 'stroke-width': first || isSel ? 2.1 : 1.2 }),
      txt(DOCK_X + 7, box.y + 14, meta.name || box.id, { size: 9.6, weight: 700 }),
      txt(DOCK_X + 7, box.y + 25, sub, { size: 7.6, fill: '#5d6673' }),
      txt(DOCK_X + 7, box.y + 39, line3, { size: 8.6, weight: line3Weight, fill: line3Fill }));
    add(clickable(g, () => (first
      ? onStateChange({ highlightMoveId: highlightMoveId === first.move.id ? null : first.move.id, selectedTankId: '', selectedCorridor: '' })
      : onStateChange({ highlightMoveId: null, selectedTankId: '', selectedCorridor: selectedCorridor === box.lines[0] ? '' : box.lines[0] }))));
  }

  // Gunvor tanks
  for (const tg of Object.values(tankGeo)) {
    const states = exploring ? [] : (tankState[tg.id] || []);
    const primary = states[0];
    const isSel = selTank?.id === tg.id;
    const highSulfur = String(tg.grade || '').toUpperCase().startsWith('HS');
    const partner = pairs[tg.id];
    const glyph = primary ? (primary.st === 'out' ? '▲' : primary.st === 'in' ? '▼' : '●') : '';
    const g = svg('g', { opacity: dim && !primary && !isSel ? 0.5 : 1 },
      tip(`Tank ${tg.id} · ${tg.grade || ''} · ${tg.manifold}${partner ? `\nPaired with ${partner}: two cargo pumps and one strip pump between them` : ''}\nClick to see which lines and docks it can use`),
      svg('rect', { x: tg.x, y: TANK_Y, width: TANK_W, height: TANK_H, rx: 5, fill: isSel ? '#f0f6ff' : '#ffffff', stroke: isSel ? COLOR.explore : primary ? primary.color : '#aab4c2', 'stroke-width': isSel || primary ? 2.2 : 1.3 }),
      svg('rect', { x: tg.x, y: TANK_Y + TANK_H - 5, width: TANK_W, height: 5, rx: 2, fill: highSulfur ? COLOR.hsfo : COLOR.lsfo }),
      txt(tg.x + 6, TANK_Y + 14, tg.id, { size: 10.4, weight: 800 }),
      txt(tg.x + 6, TANK_Y + 24, tg.grade || '', { size: 7.6, weight: 600, fill: highSulfur ? '#075985' : '#8a5a00' }),
      glyph ? txt(tg.x + TANK_W - 6, TANK_Y + 25, glyph, { anchor: 'end', size: 9, weight: 700, fill: primary.color }) : null,
      partner ? txt(tg.x + TANK_W / 2, TANK_Y + TANK_H + 10, `pair ${partner}`, { anchor: 'middle', size: 7.2, fill: '#7a8493' }) : null);
    add(clickable(g, () => onStateChange({ highlightMoveId: null, selectedCorridor: '', selectedTankId: selectedTankId === tg.id ? '' : tg.id })));
  }

  // Other customers' tanks, only when one of our transfers goes there
  const peersAt = {};
  for (const [pt, fl] of Object.entries(peerState)) (peersAt[tankManifold[pt]] ||= []).push({ pt, fl });
  for (const [mf, list] of Object.entries(peersAt)) {
    const x = STATION_X[mf];
    if (x == null) continue;
    const label = `${list[0].pt}${list.length > 1 ? ` +${list.length - 1}` : ''}`;
    add(svg('g', {},
      tip(`${list.map((p) => p.pt).join(', ')} · another customer's tank on ${mf}`),
      svg('rect', { x: x - 23, y: PEER_Y, width: 46, height: 16, rx: 4, fill: '#f0fdfa', stroke: list[0].fl.color, 'stroke-width': 1.4, 'stroke-dasharray': '4,2' }),
      txt(x, PEER_Y + 11.4, label, { anchor: 'middle', size: 8.4, weight: 700, fill: '#115e59' })));
  }

  // Line strips for the day: where the line content goes after pumping, and what it waits for
  if (mapScope === 'day') {
    const strips = activeMoves
      .filter((m) => m.execution?.stripper && m.execution?.pump_end && (m.execution.gross_bbl || 0) > 0)
      .filter((m) => m.execution.pump_end.slice(0, 10) <= mapDate && mapDate <= m.execution.strip_end.slice(0, 10))
      .sort((a, b) => a.execution.pump_end.localeCompare(b.execution.pump_end));
    const sx = 300;
    add(txt(sx, 40, `LINE STRIPS · ${fmtDay(mapDate).toUpperCase()}`, { size: 8.2, weight: 700, fill: '#4a5563', spacing: 0.5 }),
      txt(RACK.x1 - 8, 40, `strippers: A/B common ×${topo.strippers?.common ?? 2} · C LSFO-only ×${topo.strippers?.lsfo ?? 1} · first finished, first stripped`, { anchor: 'end', size: 7.8, fill: '#7a8493' }));
    if (!strips.length) {
      add(txt(sx, 56, 'No line strip falls on this day.', { size: 8.6, fill: '#7a8493' }));
    }
    strips.slice(0, 4).forEach((m, i) => {
      const ex = m.execution;
      const wait = ex.strip_wait_hours > 0 ? ` · waits ${ex.strip_wait_hours}h behind ${ex.strip_behind || 'another movement'}` : '';
      const who = clipTxt(m.transport && m.transport !== 'TBN' ? m.transport : m.move_code, 16);
      const line = `${ex.stripper === 'C' ? 'C' : 'A/B'}  ${ex.line_name} after ${who}: ${clock(ex.pump_end, mapDate)} to ${clock(ex.strip_end, mapDate)}${ex.strip_is_actual ? ' (actual)' : ''}${wait}`;
      const row = svg('g', {}, tip(`${m.move_code} · click to show this movement`),
        svg('circle', { cx: sx + 3, cy: 53 + i * 13, r: 2.6, fill: ex.strip_wait_hours > 0 ? '#d97706' : '#64748b' }),
        txt(sx + 10, 56 + i * 13, clipTxt(line, 112), { size: 8.6, weight: highlightMoveId === m.id ? 700 : 500, fill: ex.strip_wait_hours > 0 ? '#92400e' : '#2b333e' }));
      add(clickable(row, () => onStateChange({ highlightMoveId: highlightMoveId === m.id ? null : m.id, selectedTankId: '', selectedCorridor: '' })));
    });
    if (strips.length > 4) add(txt(sx + 10, 56 + 4 * 13, `+${strips.length - 4} more`, { size: 8.2, fill: '#7a8493' }));
  }

  const flowSvg = svg('svg', { viewBox: `0 0 ${VIEW_W} ${VIEW_H}`, preserveAspectRatio: 'xMidYMid meet' }, ...els);
  return h('div', { class: 'panel tm-map-panel' }, topBar, flowsStrip, h('div', { class: 'tm-map-canvas' }, flowSvg));
}
