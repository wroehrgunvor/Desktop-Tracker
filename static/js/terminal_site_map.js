// Graphical BOSTCO Site Map — mimics the actual Kinder Morgan BOSTCO terminal layout (BOSTCO 101 Slide 9):
// Area 5 & 4 in the west with the Rail Rack on the north edge, Area 6 (ULSD) & 7 in the southwest,
// Bridge 6 into the angled Area 3 blend yard (across from Area 2 office/boilers), Bridges 5 & 4 across the
// channel onto the Area 1 island, and Bridges 3/2/1 out to Barge Dock 1, Ship Docks 1/2, and Barge Docks 2/3.
// All 62 tanks sit in their real positions; Gunvor's 6 tanks are prominent and active oil flows animate along
// the physical pipe spine from each tank to its dock, transfer tank, or rail rack.
import { svg, fmtDate, fmtDay } from './util.js';

const VIEW_W = 1040;
const VIEW_H = 610;

// Spine waypoints west -> east, following BOSTCO's actual pipeway corridor.
const SPINE_NODES = [
  { id: 'M10',    x: 68,  y: 444 },
  { id: 'M9',     x: 164, y: 438 },
  { id: 'RAIL_J', x: 211, y: 435 },   // rail lines drop down from the north rack into M8
  { id: 'M8',     x: 244, y: 433 },
  { id: 'M7',     x: 312, y: 429 },
  { id: 'M6',     x: 380, y: 425 },
  { id: 'B6_SW',  x: 416, y: 422 },
  { id: 'B6',     x: 438, y: 344 },
  { id: 'B6_N',   x: 442, y: 326 },
  { id: 'A3_S',   x: 548, y: 416 },
  { id: 'M5',     x: 570, y: 392 },
  { id: 'M4',     x: 618, y: 336 },
  { id: 'B5',     x: 644, y: 298 },
  { id: 'B4',     x: 654, y: 236 },
  { id: 'M3',     x: 702, y: 168 },
  { id: 'B3_J',   x: 714, y: 164 },   // Bridge 3 -> Barge Dock 1
  { id: 'M2',     x: 786, y: 152 },
  { id: 'B2_J',   x: 822, y: 147 },   // Bridge 2 -> Ship Docks 1 & 2
  { id: 'M1',     x: 866, y: 141 },
  { id: 'B1_J',   x: 912, y: 148 },   // Bridge 1 -> Barge Docks 2 & 3
];
const SPINE_IDX = Object.fromEntries(SPINE_NODES.map((n, i) => [n.id, i]));
const SPINE_PT = Object.fromEntries(SPINE_NODES.map((n) => [n.id, [n.x, n.y]]));

// All 62 BOSTCO tanks in their authentic positions (from Slide 9 & Area 1-6 detail slides).
// Gunvor's 6 tanks get slightly larger rings and full labels; other tanks render softly as site context
// and highlight automatically whenever a transfer targets them.
const SITE_TANKS = [
  // Area 5 (M10, M9)
  { id: '320-3',  x: 66,  y: 360, r: 21,   mf: 'M10' },
  { id: '320-2',  x: 102, y: 318, r: 21,   mf: 'M10' },
  { id: '320-1',  x: 100, y: 398, r: 21,   mf: 'M10' },
  { id: '200-12', x: 150, y: 316, r: 16.5, mf: 'M9' },
  { id: '200-11', x: 140, y: 356, r: 16.5, mf: 'M9' },
  { id: '200-10', x: 152, y: 396, r: 16.5, mf: 'M9' },
  { id: '200-9',  x: 182, y: 352, r: 16.5, mf: 'M9' },
  // Area 4 (M8, M7, M6)
  { id: '30-4',   x: 180, y: 302, r: 8,    mf: 'M8' },
  { id: '30-3',   x: 197, y: 302, r: 8,    mf: 'M8' },
  { id: '100-24', x: 228, y: 324, r: 13,   mf: 'M8' },
  { id: '100-23', x: 228, y: 358, r: 13,   mf: 'M8' },
  { id: '100-22', x: 228, y: 392, r: 13,   mf: 'M8' },
  { id: '100-21', x: 261, y: 322, r: 13,   mf: 'M8' },
  { id: '100-20', x: 261, y: 356, r: 13,   mf: 'M8' },
  { id: '100-19', x: 261, y: 390, r: 13,   mf: 'M8' },
  { id: '100-18', x: 295, y: 320, r: 13,   mf: 'M7' },
  { id: '100-17', x: 295, y: 355, r: 13,   mf: 'M7' },
  { id: '100-16', x: 295, y: 391, r: 15.5, mf: 'M7' },
  { id: '100-15', x: 329, y: 320, r: 13,   mf: 'M7' },
  { id: '100-14', x: 329, y: 355, r: 15.5, mf: 'M7' },
  { id: '100-13', x: 329, y: 391, r: 13,   mf: 'M7' },
  { id: '50-10',  x: 363, y: 320, r: 10,   mf: 'M6' },
  { id: '100-11', x: 363, y: 355, r: 13,   mf: 'M6' },
  { id: '100-10', x: 363, y: 390, r: 13,   mf: 'M6' },
  { id: '50-9',   x: 394, y: 320, r: 10,   mf: 'M6' },
  { id: '100-8',  x: 394, y: 354, r: 13,   mf: 'M6' },
  { id: '100-7',  x: 394, y: 389, r: 13,   mf: 'M6' },
  // Area 3 (M5, M4)
  { id: '30-1',   x: 500, y: 288, r: 15.5, mf: 'M5' },
  { id: '30-2',   x: 482, y: 324, r: 15.5, mf: 'M5' },
  { id: '20-1',   x: 544, y: 228, r: 9.5,  mf: 'M4' },
  { id: '20-2',   x: 528, y: 260, r: 9.5,  mf: 'M4' },
  { id: '50-8',   x: 514, y: 354, r: 12,   mf: 'M5' },
  { id: '50-6',   x: 538, y: 314, r: 12,   mf: 'M5' },
  { id: '50-4',   x: 558, y: 268, r: 12,   mf: 'M4' },
  { id: '50-2',   x: 586, y: 232, r: 12,   mf: 'M4' },
  { id: '50-7',   x: 544, y: 378, r: 12,   mf: 'M5' },
  { id: '50-5',   x: 570, y: 340, r: 12,   mf: 'M5' },
  { id: '50-3',   x: 594, y: 298, r: 12,   mf: 'M4' },
  { id: '50-1',   x: 616, y: 258, r: 12,   mf: 'M4' },
  // Area 1 Island (M3, M2, M1, M11)
  { id: '100-3',  x: 690, y: 226, r: 11.5, mf: 'M3' },
  { id: '100-2',  x: 706, y: 202, r: 11.5, mf: 'M3' },
  { id: '100-1',  x: 728, y: 192, r: 11.5, mf: 'M3' },
  { id: '100-6',  x: 694, y: 258, r: 11.5, mf: 'M3' },
  { id: '100-5',  x: 716, y: 250, r: 11.5, mf: 'M3' },
  { id: '100-4',  x: 738, y: 240, r: 11.5, mf: 'M3' },
  { id: '200-6',  x: 764, y: 194, r: 15,   mf: 'M2' },
  { id: '200-5',  x: 804, y: 190, r: 15,   mf: 'M2' },
  { id: '200-8',  x: 766, y: 238, r: 15,   mf: 'M2' },
  { id: '200-7',  x: 804, y: 234, r: 17.5, mf: 'M2' },
  { id: '200-2',  x: 844, y: 186, r: 15,   mf: 'M1' },
  { id: '200-1',  x: 884, y: 182, r: 15,   mf: 'M1' },
  { id: '200-4',  x: 846, y: 232, r: 15,   mf: 'M1' },
  { id: '200-3',  x: 884, y: 228, r: 17.5, mf: 'M1' },
  { id: '9-1',    x: 916, y: 182, r: 7.5,  mf: 'M11' },
  // Area 6 (ULSD — muted background context)
  { id: '150-1',  x: 176, y: 478, r: 11.5, mf: 'M12', ulsd: true },
  { id: '150-2',  x: 148, y: 494, r: 11.5, mf: 'M12', ulsd: true },
  { id: '150-3',  x: 188, y: 508, r: 11.5, mf: 'M12', ulsd: true },
  { id: '150-4',  x: 158, y: 524, r: 11.5, mf: 'M12', ulsd: true },
  { id: '150-5',  x: 198, y: 538, r: 11.5, mf: 'M12', ulsd: true },
  { id: '150-6',  x: 168, y: 554, r: 11.5, mf: 'M12', ulsd: true },
];
const TANK_BY_ID = Object.fromEntries(SITE_TANKS.map((t) => [t.id, t]));

// Docks along the north water edge of Area 1: BD1 (west, Bridge 3), SD1/SD2 (center, Bridge 2), BD2/BD3 (east, Bridge 1).
const DOCK_CARDS = [
  { id: 'BD1', x: 596, y: 38, w: 120, h: 48, lines: ['BD1A', 'BD1B'],                     junction: 'B3_J', trestle: [[714, 164], [656, 126], [656, 86]] },
  { id: 'SD2', x: 744, y: 14, w: 124, h: 44, lines: ['SD2A_MAIN', 'SD12_SEG', 'SD12_20'], junction: 'B2_J', trestle: [[822, 147], [806, 124], [734, 124], [734, 36], [744, 36]] },
  { id: 'SD1', x: 744, y: 66, w: 124, h: 44, lines: ['SD1B_MAIN', 'SD12_SEG', 'SD12_20'], junction: 'B2_J', trestle: [[822, 147], [806, 124], [734, 124], [734, 88], [744, 88]] },
  { id: 'BD2', x: 898, y: 14, w: 124, h: 44, lines: ['BD2A', 'BD2B'],                     junction: 'B1_J', trestle: [[912, 148], [888, 124], [888, 36], [898, 36]] },
  { id: 'BD3', x: 898, y: 66, w: 124, h: 44, lines: ['BD3A', 'BD3B'],                     junction: 'B1_J', trestle: [[912, 148], [888, 124], [888, 88], [898, 88]] },
];
const DOCK_CARD_BY_ID = Object.fromEntries(DOCK_CARDS.map((d) => [d.id, d]));

const RAIL_CARD = { x: 114, y: 192, w: 168, h: 42 };
const RAIL_DROP_X = 211;
const RAIL_TRACK_Y = [245, 251, 257];

// Clean alley routes from each Gunvor tank to its manifold on the spine, avoiding neighbor tanks.
function tankToSpine(tid) {
  const tk = TANK_BY_ID[tid];
  if (!tk) return null;
  const mfPt = SPINE_PT[tk.mf];
  if (!mfPt) return null;
  if (tid === '100-16') return [[tk.x, tk.y], [tk.x, mfPt[1]], mfPt];
  if (tid === '100-14') return [[tk.x, tk.y], [312, tk.y], mfPt];
  if (tid === '30-1')   return [[tk.x, tk.y], [526, 334], [560, 360], mfPt];
  if (tid === '30-2')   return [[tk.x, tk.y], [526, 334], [560, 360], mfPt];
  if (tid === '200-7')  return [[tk.x, tk.y], [786, tk.y], mfPt];
  if (tid === '200-3')  return [[tk.x, tk.y], [866, tk.y], mfPt];
  // Any other tank (third-party transfer endpoint): clean L-bend into its manifold
  return [[tk.x, tk.y], [tk.x, mfPt[1]], mfPt];
}

/** Return the spine polyline from nodeA to nodeB (inclusive, either direction). */
function spineSlice(nodeA, nodeB) {
  const iA = SPINE_IDX[nodeA];
  const iB = SPINE_IDX[nodeB];
  if (iA == null || iB == null) return [];
  const pts = [];
  const step = iA <= iB ? 1 : -1;
  for (let i = iA; i !== iB + step; i += step) pts.push([SPINE_NODES[i].x, SPINE_NODES[i].y]);
  return pts;
}

/** Perpendicularly offset a polyline by `dist` px with clamped miters so parallel pipes look like a real rack. */
function offsetPolyline(pts, dist) {
  if (!dist || pts.length < 2) return pts;
  const norm = (a, b) => {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const len = Math.hypot(dx, dy) || 1;
    return [-dy / len, dx / len];
  };
  const out = [];
  for (let i = 0; i < pts.length; i += 1) {
    if (i === 0) {
      const n = norm(pts[0], pts[1]);
      out.push([pts[0][0] + n[0] * dist, pts[0][1] + n[1] * dist]);
    } else if (i === pts.length - 1) {
      const n = norm(pts[i - 1], pts[i]);
      out.push([pts[i][0] + n[0] * dist, pts[i][1] + n[1] * dist]);
    } else {
      const n1 = norm(pts[i - 1], pts[i]);
      const n2 = norm(pts[i], pts[i + 1]);
      let bx = n1[0] + n2[0];
      let by = n1[1] + n2[1];
      const bl = Math.hypot(bx, by);
      if (bl < 0.15) {
        out.push([pts[i][0] + n1[0] * dist, pts[i][1] + n1[1] * dist]);
      } else {
        bx /= bl;
        by /= bl;
        const dot = Math.max(0.45, bx * n1[0] + by * n1[1]);
        const scale = dist / dot;
        out.push([pts[i][0] + bx * scale, pts[i][1] + by * scale]);
      }
    }
  }
  return out;
}

/** Drop consecutive identical points so SVG paths and arrowheads stay crisp. */
function cleanPts(pts) {
  const out = [];
  for (const p of pts) {
    const prev = out[out.length - 1];
    if (!prev || Math.hypot(p[0] - prev[0], p[1] - prev[1]) > 0.8) out.push(p);
  }
  return out;
}

/** Build the physical polylines on the site map for one movement flow. */
function siteFlowPaths(fl, tankManifold, spineOffset) {
  const m = fl.move;
  const ex = m.execution || {};
  const cid = ex.corridor_id || '';
  const deltas = (m.leg_deltas || []).filter((d) => TANK_BY_ID[d.tank_id]);
  const outT = [...new Set(deltas.filter((d) => d.bbl < -0.5).map((d) => d.tank_id))];
  const inT = [...new Set(deltas.filter((d) => d.bbl > 0.5).map((d) => d.tank_id))];
  const known = [...new Set((m.tanks || []).filter((t) => TANK_BY_ID[t]))];
  const paths = [];
  const dots = [];
  let jumper = null;
  let railBlocked = false;

  if (cid === 'NO_LINE') {
    if (outT.length === 1 && inT.length === 1 && TANK_BY_ID[outT[0]] && TANK_BY_ID[inT[0]]) {
      jumper = { from: outT[0], to: inT[0] };
    }
    return { paths, dots, jumper, railBlocked };
  }

  if (cid === 'SPINE_XFER') {
    const peers = (m.peer_tanks || []).filter((t) => TANK_BY_ID[t]);
    const sources = outT.length ? outT : peers;
    const sinks = inT.length ? inT : (outT.length ? peers : []);
    for (const s of sources) {
      const sStub = tankToSpine(s);
      const sMf = TANK_BY_ID[s]?.mf || tankManifold[s];
      for (const d of sinks) {
        const dStub = tankToSpine(d);
        const dMf = TANK_BY_ID[d]?.mf || tankManifold[d];
        if (!sStub || !dStub || !sMf || !dMf) continue;
        const spine = offsetPolyline(spineSlice(sMf, dMf), spineOffset);
        paths.push(cleanPts([...sStub.slice(0, -1), ...spine, ...[...dStub].reverse().slice(1)]));
        dots.push(SPINE_PT[sMf], SPINE_PT[dMf]);
      }
    }
    if (!paths.length) {
      for (const s of sources) { const st = tankToSpine(s); if (st) { paths.push(cleanPts(st)); dots.push(st[st.length - 1]); } }
      for (const d of sinks) { const st = tankToSpine(d); if (st) { paths.push(cleanPts([...st].reverse())); dots.push(st[st.length - 1]); } }
    }
    return { paths, dots, jumper, railBlocked };
  }

  if (cid === 'RAIL_RC') {
    const start = [[RAIL_DROP_X, RAIL_CARD.y + RAIL_CARD.h], [RAIL_DROP_X, SPINE_PT.RAIL_J[1]]];
    const dest = inT.length ? inT : known;
    for (const t of dest) {
      const mf = TANK_BY_ID[t]?.mf || tankManifold[t];
      const idx = SPINE_IDX[mf];
      if (idx == null) continue;
      if (idx <= SPINE_IDX.M5 && idx >= SPINE_IDX.M8) {
        const spine = offsetPolyline(spineSlice('RAIL_J', mf), spineOffset);
        const stub = tankToSpine(t);
        paths.push(cleanPts([...start, ...spine, ...(stub ? [...stub].reverse().slice(1) : [])]));
        dots.push(SPINE_PT[mf]);
      } else {
        // Rail cannot reach east of Manifold 5 (Area 1 island): stop visibly at M5.
        const spine = offsetPolyline(spineSlice('RAIL_J', 'M5'), spineOffset);
        paths.push(cleanPts([...start, ...spine]));
        railBlocked = true;
      }
    }
    if (!dest.length) paths.push(cleanPts(start));
    return { paths, dots, jumper, railBlocked };
  }

  // Marine dock lines
  const discharge = ex.direction === 'discharge' || (!outT.length && inT.length > 0);
  const tanks = discharge ? (inT.length ? inT : known) : (outT.length ? outT : known);
  const dockIds = fl.dockId && DOCK_CARD_BY_ID[fl.dockId]
    ? [fl.dockId]
    : (cid === 'SD12_SEG' || cid === 'SD12_20' ? ['SD1', 'SD2'] : []);

  for (const t of tanks) {
    const stub = tankToSpine(t);
    const mf = TANK_BY_ID[t]?.mf || tankManifold[t];
    if (!stub || !mf || SPINE_IDX[mf] == null) continue;
    for (const did of dockIds) {
      const card = DOCK_CARD_BY_ID[did];
      const spine = offsetPolyline(spineSlice(mf, card.junction), spineOffset);
      const trestle = card.trestle;
      const outbound = cleanPts([...stub.slice(0, -1), ...spine, ...trestle.slice(1)]);
      paths.push(discharge ? [...outbound].reverse() : outbound);
      dots.push(SPINE_PT[mf]);
    }
  }
  return { paths, dots, jumper, railBlocked };
}

export function renderSiteMapSvg(s) {
  const {
    data, mapDate, mapScope, shown, activeMoves, dockFlows, tankState, peerState,
    selTank, reachLanes, dockVisits, selLane, exploring, dim,
    highlightMoveId, selectedTankId, selectedCorridor, onStateChange,
    COLOR, clipTxt, clickable, txt, tip, pathD, arrowPoints, clock,
  } = s;

  const topo = data.topology || {};
  const tankManifold = topo.tank_manifold || {};
  const pairs = topo.pairs || {};
  const docksMeta = topo.docks || {};
  const gunvorMap = Object.fromEntries((data.tanks || []).map((t) => [t.id, t]));
  const gunvorIds = new Set(Object.keys(gunvorMap));
  const partnerIds = new Set(Object.keys(gunvorMap).map((id) => pairs[id]).filter(Boolean));

  const els = [];
  const add = (...nodes) => els.push(...nodes.flat().filter(Boolean));

  // ---- 1. Framed map viewport: land, Houston Ship Channel water, and the Area 1 island
  const mapEls = [];
  const addM = (...nodes) => mapEls.push(...nodes.flat().filter(Boolean));

  add(
    svg('defs', {},
      svg('clipPath', { id: 'tm-site-clip' },
        svg('rect', { x: 4, y: 4, width: VIEW_W - 8, height: VIEW_H - 8, rx: 8 }))),
  );
  addM(
    svg('rect', { x: 4, y: 4, width: VIEW_W - 8, height: VIEW_H - 8, fill: '#f1efe8' }),
    svg('path', {
      d: 'M 588,0 L 1040,0 L 1040,348 L 952,338 L 878,360 L 822,356 L 774,414 L 724,382 L 674,342 L 664,290 L 652,240 L 636,192 L 600,115 L 584,56 Z',
      fill: '#cfe4f8', stroke: '#84add3', 'stroke-width': 1.4,
    }),
    txt(954, 330, 'Houston Ship Channel', { anchor: 'middle', size: 8.6, weight: 600, fill: '#3b6a99' }),
  );

  // Header & compass
  add(
    txt(14, 17, 'BOSTCO · SITE MAP', { size: 10.2, weight: 700, fill: '#26303d', spacing: 0.4 }),
    txt(14, 29, 'West to east · schematic site layout', { size: 8, fill: '#6b7482' }),
    svg('g', { transform: 'translate(556, 26)' },
      svg('circle', { cx: 0, cy: 0, r: 12, fill: '#ffffff', stroke: '#c5cdd8', 'stroke-width': 1, opacity: 0.9 }),
      svg('polygon', { points: '0,-8 3,3 0,1 -3,3', fill: '#26303d' }),
      txt(0, -14, 'N', { anchor: 'middle', size: 7.5, weight: 700, fill: '#4a5563' })),
  );

  // Area 6 & 7 (southwest — ULSD & main entrance, muted context)
  add(
    svg('path', {
      d: 'M 24,462 L 204,452 L 236,542 L 284,548 L 292,598 L 194,592 L 166,562 L 106,560 L 24,492 Z',
      fill: '#e7e4db', stroke: '#c2bdb0', 'stroke-width': 1.1,
    }),
    svg('path', {
      d: 'M 36,469 L 196,460 L 226,548 L 278,554 L 283,590 L 200,584 L 170,556 L 114,554 L 36,488 Z',
      fill: '#f5f4f0', stroke: '#cfd4dc', 'stroke-width': 0.9,
    }),
    txt(244, 534, 'AREA 6 · ULSD', { size: 7.6, weight: 700, fill: '#88909c', spacing: 0.4 }),
    txt(66, 540, 'AREA 7 · Gate', { size: 7.4, weight: 600, fill: '#949ba6' }),
    svg('rect', { x: 206, y: 492, width: 28, height: 13, rx: 3, fill: '#e5e9ef', stroke: '#c5cdd8', 'stroke-width': 0.8 }),
    txt(220, 501, 'M12', { anchor: 'middle', size: 7, weight: 700, fill: '#6c7685' }),
  );
  // Future ULSD pads
  for (const fx of [214, 240, 266]) {
    add(svg('circle', { cx: fx, cy: 572, r: 9, fill: 'none', stroke: '#cfd4dc', 'stroke-width': 0.9, 'stroke-dasharray': '2,2' }));
  }

  // Area 5 & Area 4 tank yard (west & west-center)
  add(
    svg('path', {
      d: 'M 16,356 L 92,276 L 434,284 L 408,414 L 22,438 L 16,414 Z',
      fill: '#e3e0d6', stroke: '#a9b2be', 'stroke-width': 1.2,
    }),
    svg('path', {
      d: 'M 26,358 L 96,286 L 420,293 L 398,404 L 30,428 L 26,408 Z',
      fill: '#f8fafc', stroke: '#bac3cf', 'stroke-width': 1.1,
    }),
    svg('line', { x1: 208, y1: 290, x2: 208, y2: 418, stroke: '#d8dee7', 'stroke-width': 1, 'stroke-dasharray': '3,3' }),
    txt(22, 294, 'AREA 5', { size: 8.2, weight: 700, fill: '#5f6b7a', spacing: 0.5 }),
    txt(384, 276, 'AREA 4', { size: 8.2, weight: 700, fill: '#5f6b7a', spacing: 0.5 }),
  );

  // Area 3 (blend yard, center)
  add(
    svg('path', {
      d: 'M 454,322 L 502,214 L 548,194 L 638,218 L 642,294 L 548,400 L 456,336 Z',
      fill: '#e3e0d6', stroke: '#a9b2be', 'stroke-width': 1.2,
    }),
    svg('path', {
      d: 'M 464,322 L 508,224 L 548,206 L 628,226 L 631,290 L 546,388 L 466,330 Z',
      fill: '#f8fafc', stroke: '#bac3cf', 'stroke-width': 1.1,
    }),
    txt(466, 392, 'AREA 3', { size: 8.2, weight: 700, fill: '#5f6b7a', spacing: 0.5 }),
  );

  // Area 2 (Main Office & Boilers, southeast of Area 3 — muted context)
  add(
    svg('path', {
      d: 'M 578,402 L 648,324 L 722,394 L 694,436 L 638,452 L 578,416 Z',
      fill: '#e7e4db', stroke: '#c2bdb0', 'stroke-width': 1,
    }),
    svg('polygon', { points: '616,374 646,342 694,388 664,420', fill: '#f3f4f6', stroke: '#c5cdd8', 'stroke-width': 0.9 }),
    txt(660, 444, 'AREA 2 · Office / Boilers', { anchor: 'middle', size: 7.4, weight: 600, fill: '#88909c' }),
  );

  // Area 1 Island (in the water, upper-right)
  add(
    svg('path', {
      d: 'M 656,222 L 682,180 L 716,156 L 800,140 L 882,130 L 948,150 L 998,192 L 1024,224 L 1012,256 L 942,278 L 835,288 L 732,292 L 686,294 L 660,264 Z',
      fill: '#e6e3d9', stroke: '#8796a8', 'stroke-width': 1.3,
    }),
    svg('path', {
      d: 'M 672,226 L 708,184 L 798,166 L 886,156 L 938,170 L 980,202 L 972,248 L 932,264 L 832,272 L 736,274 L 690,276 L 674,254 Z',
      fill: '#f8fafc', stroke: '#bac3cf', 'stroke-width': 1.1,
    }),
    txt(836, 286, 'AREA 1 · ISLAND', { anchor: 'middle', size: 8.2, weight: 700, fill: '#5f6b7a', spacing: 0.6 }),
  );
  // Area 1 future tank pads on the east tip
  for (const [fx, fy] of [[938, 196], [962, 206], [928, 224], [948, 244], [968, 240]]) {
    add(svg('circle', { cx: fx, cy: fy, r: 9.5, fill: 'none', stroke: '#d0d7e0', 'stroke-width': 0.9, 'stroke-dasharray': '2,2' }));
  }

  // ---- 2. Idle pipe spine (multi-line rack like Slide 9), trestles, and rail tracks
  const fullSpine = SPINE_NODES.map((n) => [n.x, n.y]);
  add(
    svg('path', { d: pathD(offsetPolyline(fullSpine, -3.5)), fill: 'none', stroke: '#bcc7d6', 'stroke-width': 1.4, 'stroke-linejoin': 'round' }),
    svg('path', { d: pathD(fullSpine), fill: 'none', stroke: '#9aaac0', 'stroke-width': 1.8, 'stroke-linejoin': 'round' }),
    svg('path', { d: pathD(offsetPolyline(fullSpine, 3.5)), fill: 'none', stroke: '#dcc588', 'stroke-width': 1.3, 'stroke-linejoin': 'round' }),
  );
  // Idle dock trestles
  for (const card of DOCK_CARDS) {
    add(svg('path', { d: pathD(card.trestle), fill: 'none', stroke: '#9aaac0', 'stroke-width': 2.2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', opacity: dim ? 0.45 : 0.85 }));
  }
  // Idle rail tracks + drop pipe into M8
  for (const ty of RAIL_TRACK_Y) {
    add(svg('line', { x1: 88, y1: ty, x2: 332, y2: ty, stroke: '#98a3b2', 'stroke-width': 1.2 }));
  }
  for (let tx = 96; tx <= 326; tx += 12) {
    add(svg('line', { x1: tx, y1: RAIL_TRACK_Y[0] - 2, x2: tx, y2: RAIL_TRACK_Y[2] + 2, stroke: '#b8c1cd', 'stroke-width': 0.8 }));
  }
  add(svg('path', {
    d: pathD([[RAIL_DROP_X, RAIL_CARD.y + RAIL_CARD.h], [RAIL_DROP_X, SPINE_PT.RAIL_J[1]]]),
    fill: 'none', stroke: '#b3bdc9', 'stroke-width': 1.6, 'stroke-dasharray': '3,2', opacity: dim ? 0.45 : 0.9,
  }));

  // ---- 3. Selected tank reach OR selected line highlight
  if (selTank) {
    const tk = TANK_BY_ID[selTank.id];
    const stub = tankToSpine(selTank.id);
    if (tk && stub) {
      const toEnd = cleanPts([...stub.slice(0, -1), ...spineSlice(tk.mf, 'B1_J')]);
      add(svg('path', { d: pathD(toEnd), fill: 'none', stroke: COLOR.explore, 'stroke-width': 3, 'stroke-dasharray': '6,4', opacity: 0.85 }));
      // Transfer line west reach
      if (SPINE_IDX[tk.mf] > SPINE_IDX.M10) {
        add(svg('path', { d: pathD(spineSlice('M10', tk.mf)), fill: 'none', stroke: COLOR.explore, 'stroke-width': 2.2, 'stroke-dasharray': '5,4', opacity: 0.55 }));
      }
      for (const card of DOCK_CARDS) {
        if (card.lines.some((l) => reachLanes.has(l))) {
          add(svg('path', { d: pathD(card.trestle), fill: 'none', stroke: COLOR.explore, 'stroke-width': 2.6, 'stroke-dasharray': '5,3', opacity: 0.85 }));
        }
      }
      if (reachLanes.has('RAIL_RC')) {
        const railReach = cleanPts([[RAIL_DROP_X, RAIL_CARD.y + RAIL_CARD.h], [RAIL_DROP_X, SPINE_PT.RAIL_J[1]], ...spineSlice('RAIL_J', tk.mf)]);
        add(svg('path', { d: pathD(railReach), fill: 'none', stroke: COLOR.explore, 'stroke-width': 2.6, 'stroke-dasharray': '5,3', opacity: 0.85 }));
      }
    }
  } else if (selLane) {
    if (selLane.id === 'RAIL_RC') {
      const rp = cleanPts([[RAIL_DROP_X, RAIL_CARD.y + RAIL_CARD.h], [RAIL_DROP_X, SPINE_PT.RAIL_J[1]], ...spineSlice('RAIL_J', 'M5')]);
      add(svg('path', { d: pathD(rp), fill: 'none', stroke: COLOR.explore, 'stroke-width': 3.4, 'stroke-dasharray': '6,3' }));
    } else if (selLane.id === 'SPINE_XFER') {
      add(svg('path', { d: pathD(spineSlice('M10', 'M1')), fill: 'none', stroke: COLOR.explore, 'stroke-width': 3.4, 'stroke-dasharray': '6,3' }));
    } else {
      const targetCards = DOCK_CARDS.filter((c) => c.lines.includes(selLane.id));
      const startNode = selLane.id === 'SD12_20' ? 'M3' : 'M10';
      const farJ = targetCards.reduce((best, c) => (SPINE_IDX[c.junction] > SPINE_IDX[best] ? c.junction : best), startNode);
      add(svg('path', { d: pathD(spineSlice(startNode, farJ)), fill: 'none', stroke: COLOR.explore, 'stroke-width': 3.2, 'stroke-dasharray': '6,3' }));
      for (const c of targetCards) add(svg('path', { d: pathD(c.trestle), fill: 'none', stroke: COLOR.explore, 'stroke-width': 3.2, 'stroke-dasharray': '6,3' }));
    }
  }

  // ---- 4. Active oil flows along the real pipe spine
  // Group parallel flows by (line, color) and cap total bundle width so ribbons always stay inside the pipeway.
  const routed = shown.filter((fl) => fl.lane && fl.lane !== 'NO_LINE');
  const slotKeys = [...new Set(routed.map((fl) => `${fl.lane}|${fl.color}`))];
  const slotStep = slotKeys.length <= 1 ? 0 : Math.min(3.8, 10 / (slotKeys.length - 1));
  const offsetOf = (fl) => {
    const idx = slotKeys.indexOf(`${fl.lane}|${fl.color}`);
    if (idx < 0 || slotKeys.length <= 1) return 0;
    return (idx - (slotKeys.length - 1) / 2) * slotStep;
  };

  const arrows = [];
  const railStopMarks = [];
  for (const fl of shown) {
    const geom = siteFlowPaths(fl, tankManifold, offsetOf(fl));
    if (exploring) {
      for (const pts of geom.paths) {
        add(svg('path', { d: pathD(pts), fill: 'none', stroke: fl.color, 'stroke-width': 3, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', opacity: 0.18 }));
      }
      continue;
    }
    const g = svg('g', {}, tip(`${fl.move.move_code} · ${fl.chipLabel}\nClick to focus this movement`));
    for (const pts of geom.paths) {
      const d = pathD(pts);
      g.append(
        svg('path', { d, fill: 'none', stroke: '#ffffff', 'stroke-width': 5.2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', opacity: 0.7 }),
        svg('path', { d, fill: 'none', stroke: fl.color, 'stroke-width': 3.4, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }),
        svg('path', { d, fill: 'none', stroke: '#ffffff', 'stroke-width': 1.25, 'stroke-linecap': 'round', opacity: 0.85, class: 'tm-flow-pulse' }),
      );
      for (const a of arrowPoints(pts)) {
        arrows.push(svg('polygon', {
          points: '5.4,0 -4,-3.8 -2.5,0 -4,3.8', fill: fl.color, stroke: '#ffffff', 'stroke-width': 0.8,
          transform: `translate(${a.x.toFixed(1)},${a.y.toFixed(1)}) rotate(${a.deg.toFixed(1)})`,
        }));
      }
    }
    for (const [dx, dy] of geom.dots) {
      g.append(svg('circle', { cx: dx, cy: dy, r: 3, fill: fl.color, stroke: '#ffffff', 'stroke-width': 1 }));
    }
    if (geom.jumper) {
      const a = TANK_BY_ID[geom.jumper.from];
      const b = TANK_BY_ID[geom.jumper.to];
      if (a && b) {
        g.append(svg('line', { x1: a.x, y1: a.y, x2: b.x, y2: b.y, stroke: fl.color, 'stroke-width': 3.6 }));
        const deg = (Math.atan2(b.y - a.y, b.x - a.x) * 180) / Math.PI;
        arrows.push(svg('polygon', {
          points: '5,0 -3.6,-3.6 -3.6,3.6', fill: fl.color, stroke: '#ffffff', 'stroke-width': 0.8,
          transform: `translate(${((a.x + b.x) / 2).toFixed(1)},${((a.y + b.y) / 2).toFixed(1)}) rotate(${deg.toFixed(1)})`,
        }));
      }
    }
    if (geom.railBlocked) railStopMarks.push(SPINE_PT.M5);
    add(clickable(g, () => onStateChange({ highlightMoveId: highlightMoveId === fl.move.id ? null : fl.move.id, selectedTankId: '', selectedCorridor: '' })));
  }
  add(arrows);
  for (const [rx, ry] of railStopMarks) {
    add(svg('g', { transform: `translate(${rx},${ry})` },
      svg('circle', { cx: 0, cy: 0, r: 8, fill: COLOR.danger, stroke: '#ffffff', 'stroke-width': 1.4 }),
      txt(0, 3, '✕', { anchor: 'middle', size: 9, weight: 800, fill: '#ffffff' })));
  }

  // ---- 5. Manifold & bridge badges along the spine
  const MF_BADGES = [
    { id: 'M10', x: 68,  y: 458 }, { id: 'M9', x: 164, y: 452 },
    { id: 'M8',  x: 244, y: 447 }, { id: 'M7', x: 312, y: 443 }, { id: 'M6', x: 380, y: 439 },
    { id: 'M5',  x: 590, y: 398 }, { id: 'M4', x: 636, y: 344 },
    { id: 'M3',  x: 686, y: 155 }, { id: 'M2', x: 778, y: 138 }, { id: 'M1', x: 866, y: 127 },
  ];
  for (const b of MF_BADGES) {
    add(
      svg('rect', { x: b.x - 13, y: b.y - 7, width: 26, height: 13, rx: 3, fill: '#ffffff', stroke: '#b4c0cf', 'stroke-width': 0.9, opacity: 0.92 }),
      txt(b.x, b.y + 2.5, b.id, { anchor: 'middle', size: 7.4, weight: 700, fill: '#374454' }),
    );
  }
  const BR_BADGES = [
    { label: 'Bridge 6', x: 438, y: 356 },
    { label: 'Bridge 5', x: 668, y: 298 },
    { label: 'Bridge 4', x: 648, y: 246 },
    { label: 'Bridge 3', x: 678, y: 118 },
    { label: 'Bridge 2', x: 806, y: 124 },
    { label: 'Bridge 1', x: 924, y: 124 },
  ];
  for (const br of BR_BADGES) {
    add(
      svg('rect', { x: br.x - 21, y: br.y - 7, width: 42, height: 13, rx: 3, fill: '#eef3f9', stroke: '#8da9c8', 'stroke-width': 0.9 }),
      txt(br.x, br.y + 2.4, br.label, { anchor: 'middle', size: 7.2, weight: 700, fill: '#254c77' }),
    );
  }

  // ---- 6. All 62 circular tanks (non-Gunvor first, then Gunvor on top so they always pop)
  const nonGunvor = SITE_TANKS.filter((t) => !gunvorIds.has(t.id));
  const gunvorTanks = SITE_TANKS.filter((t) => gunvorIds.has(t.id));

  for (const t of nonGunvor) {
    const peerFlow = !exploring ? peerState[t.id] : null;
    const isSelPartner = selTank && pairs[selTank.id] === t.id;
    const isGunvorPartner = partnerIds.has(t.id);
    const stroke = peerFlow ? peerFlow.color : isSelPartner ? COLOR.explore : isGunvorPartner ? '#9aa6b5' : (t.ulsd ? '#d1d5dc' : '#c3cbd6');
    const fill = peerFlow ? '#f0fdfa' : isSelPartner ? '#eff6ff' : (t.ulsd ? '#faf9f6' : '#ffffff');
    const g = svg('g', { opacity: dim && !peerFlow && !isSelPartner ? 0.55 : 1 },
      tip(`Tank ${t.id} · ${t.mf}${t.ulsd ? ' · Area 6 (ULSD)' : isGunvorPartner ? ' · paired with a Gunvor tank (shared pumps)' : ' · third-party tank'}`),
      svg('circle', {
        cx: t.x, cy: t.y, r: t.r, fill, stroke,
        'stroke-width': peerFlow || isSelPartner ? 2.1 : 1,
        ...(peerFlow || isSelPartner ? { 'stroke-dasharray': '4,2' } : {}),
      }),
      (peerFlow || isSelPartner || (isGunvorPartner && t.r >= 13) || t.r >= 16)
        ? txt(t.x, t.y + 2.8, t.id, {
            anchor: 'middle',
            size: peerFlow || isSelPartner ? 7.6 : 6.7,
            weight: peerFlow || isSelPartner ? 800 : 500,
            fill: peerFlow ? '#115e59' : isSelPartner ? COLOR.explore : '#7b8594',
          })
        : null);
    add(g);
  }

  for (const t of gunvorTanks) {
    const tk = gunvorMap[t.id];
    const states = exploring ? [] : (tankState[t.id] || []);
    const primary = states[0];
    const isSel = selTank?.id === t.id;
    const highSulfur = String(tk?.grade || '').toUpperCase().startsWith('HS');
    const gradeColor = highSulfur ? COLOR.hsfo : COLOR.lsfo;
    const partner = pairs[t.id];
    const glyph = primary ? (primary.st === 'out' ? '▲' : primary.st === 'in' ? '▼' : '●') : '';
    const ringColor = isSel ? COLOR.explore : primary ? primary.color : gradeColor;

    const g = svg('g', { opacity: dim && !primary && !isSel ? 0.45 : 1 },
      tip(`Gunvor Tank ${t.id} · ${tk?.grade || ''} · ${t.mf}${partner ? `\nPaired with ${partner}: two cargo pumps and one strip pump between them` : ''}\nClick to see which lines and docks it can use`),
      // Outer selection / active glow halo
      (isSel || primary)
        ? svg('circle', { cx: t.x, cy: t.y, r: t.r + 3.5, fill: 'none', stroke: ringColor, 'stroke-width': 2, opacity: 0.38 })
        : null,
      // Tank shell
      svg('circle', { cx: t.x, cy: t.y, r: t.r, fill: isSel ? '#eff6ff' : '#ffffff', stroke: ringColor, 'stroke-width': isSel || primary ? 2.6 : 2.1 }),
      // Subtle grade tint ring inside the shell
      svg('circle', { cx: t.x, cy: t.y, r: t.r - 3, fill: 'none', stroke: gradeColor, 'stroke-width': 1.2, opacity: 0.4 }),
      txt(t.x, t.y + 1, t.id, { anchor: 'middle', size: t.r >= 17 ? 9.2 : 8.2, weight: 800, fill: '#15191f' }),
      txt(t.x, t.y + 9.2, tk?.grade || '', { anchor: 'middle', size: 6.4, weight: 700, fill: highSulfur ? '#075985' : '#8a5a00' }),
      // Direction badge on rim when active
      glyph ? svg('circle', { cx: t.x + t.r - 2, cy: t.y - t.r + 2, r: 6.5, fill: primary.color, stroke: '#ffffff', 'stroke-width': 1.2 }) : null,
      glyph ? txt(t.x + t.r - 2, t.y - t.r + 5, glyph, { anchor: 'middle', size: 7.4, weight: 800, fill: '#ffffff' }) : null,
    );
    add(clickable(g, () => onStateChange({ highlightMoveId: null, selectedCorridor: '', selectedTankId: selectedTankId === t.id ? '' : t.id })));
  }

  // ---- 7. Rail Rack box
  {
    const rFlows = exploring ? [] : (dockFlows.RAIL || []);
    const first = rFlows[0];
    const isSel = selLane?.id === 'RAIL_RC';
    const rail = docksMeta.RAIL || {};
    const reach = selTank && reachLanes.has('RAIL_RC');
    const g = svg('g', { opacity: dim && !first && !isSel && !reach ? 0.5 : 1 },
      tip(`${rail.name || 'Rail rack'}\n${rail.notes || ''}\nRail lines drop into M8 and run east to M5 only: they cannot reach Area 1.`),
      svg('rect', {
        x: RAIL_CARD.x, y: RAIL_CARD.y, width: RAIL_CARD.w, height: RAIL_CARD.h, rx: 5,
        fill: first ? '#f5f0ff' : '#ffffff',
        stroke: first ? first.color : isSel || reach ? COLOR.explore : '#8f9cab',
        'stroke-width': first || isSel || reach ? 2.1 : 1.2,
      }),
      txt(RAIL_CARD.x + 8, RAIL_CARD.y + 15, 'Rail rack', { size: 9.8, weight: 700 }),
      txt(RAIL_CARD.x + RAIL_CARD.w - 8, RAIL_CARD.y + 15, `${rail.capacity || 24} spots · Mon–Fri`, { anchor: 'end', size: 7.6, fill: '#5d6673' }),
      txt(RAIL_CARD.x + 8, RAIL_CARD.y + 31, first
        ? `${clipTxt(first.move.transport && first.move.transport !== 'TBN' ? first.move.transport : (first.move.description || first.move.move_code), 20)}${rFlows.length > 1 ? ` +${rFlows.length - 1}` : ''}`
        : selTank ? (reach ? `can unload into ${selTank.id}` : 'reaches M8 to M5 only') : 'reaches M8 to M5 only', {
        size: 8.4, weight: first || reach ? 700 : 500, fill: first ? '#4c1d95' : reach ? '#1e40af' : '#7a8493',
      }));
    add(clickable(g, () => (first
      ? onStateChange({ highlightMoveId: highlightMoveId === first.move.id ? null : first.move.id, selectedTankId: '', selectedCorridor: '' })
      : onStateChange({ highlightMoveId: null, selectedTankId: '', selectedCorridor: selectedCorridor === 'RAIL_RC' ? '' : 'RAIL_RC' }))));
  }

  // ---- 8. Dock cards along the Houston Ship Channel
  for (const box of DOCK_CARDS) {
    const meta = docksMeta[box.id] || {};
    const flows = exploring ? [] : (dockFlows[box.id] || []);
    const first = flows[0];
    const isSel = selLane && box.lines.includes(selLane.id);
    const visits = dockVisits[box.id] || 0;
    const reach = selTank && box.lines.some((l) => reachLanes.has(l));
    const stroke = first ? first.color : isSel || reach ? COLOR.explore : '#7da0c4';
    const sub = meta.kind === 'ship'
      ? `${meta.max_loa_ft || ''}' × ${meta.max_beam_ft || ''}'`
      : `${meta.capacity || 4} barges`;
    let line3 = '';
    let line3Fill = '#7a8493';
    let line3Weight = 500;
    if (first) {
      const nm = clipTxt(first.move.transport && first.move.transport !== 'TBN' ? first.move.transport : (first.move.counterparty || first.move.move_code), 17);
      line3 = `${nm}${flows.length > 1 ? ` +${flows.length - 1}` : ''}`;
      line3Fill = '#0c2d4f';
      line3Weight = 700;
    } else if (selTank) {
      line3 = visits ? `${visits} visit${visits > 1 ? 's' : ''} from ${selTank.id}` : (reach ? 'no visits logged' : 'LSFO-only line');
      line3Fill = visits ? '#1e40af' : '#7a8493';
      line3Weight = visits ? 700 : 500;
    }
    const names = flows.map((f) => `${f.move.move_code} ${f.move.transport || ''}${f.move.execution?.berth ? ` (berth ${f.move.execution.berth})` : ''}`).join('\n');
    const g = svg('g', { opacity: dim && !first && !isSel && !reach ? 0.5 : 1 },
      tip(`${meta.name || box.id}\n${meta.notes || ''}${names ? `\n\n${names}` : ''}`),
      svg('rect', {
        x: box.x, y: box.y, width: box.w, height: box.h, rx: 5,
        fill: '#ffffff', stroke, 'stroke-width': first || isSel || reach ? 2.2 : 1.2,
      }),
      txt(box.x + 8, box.y + 14, meta.name || box.id, { size: 9.6, weight: 700 }),
      txt(box.x + box.w - 7, box.y + 14, sub, { anchor: 'end', size: 7.4, fill: '#5d6673' }),
      txt(box.x + 8, box.y + 33, line3 || (meta.kind === 'ship' ? 'idle · 36" / 20" / 12"' : 'idle · 2 × 16" lines'), {
        size: 8.4, weight: line3Weight, fill: line3 ? line3Fill : '#94a0b0',
      }));
    add(clickable(g, () => (first
      ? onStateChange({ highlightMoveId: highlightMoveId === first.move.id ? null : first.move.id, selectedTankId: '', selectedCorridor: '' })
      : onStateChange({ highlightMoveId: null, selectedTankId: '', selectedCorridor: selectedCorridor === box.lines[0] ? '' : box.lines[0] }))));
  }

  // ---- 9. Line strips card (single-day view) in the open upper-left above Area 5 / Rail Rack
  if (mapScope === 'day') {
    const strips = activeMoves
      .filter((m) => m.execution?.stripper && m.execution?.pump_end && (m.execution.gross_bbl || 0) > 0)
      .filter((m) => m.execution.pump_end.slice(0, 10) <= mapDate && mapDate <= m.execution.strip_end.slice(0, 10))
      .sort((a, b) => a.execution.pump_end.localeCompare(b.execution.pump_end));
    const sx = 18;
    const sy = 48;
    const sw = 516;
    const rowsShown = Math.min(4, strips.length);
    const sh = 30 + Math.max(1, rowsShown) * 14 + (strips.length > 4 ? 12 : 0);
    add(
      svg('rect', { x: sx, y: sy, width: sw, height: sh, rx: 6, fill: '#ffffff', stroke: '#d6dce5', 'stroke-width': 1, opacity: 0.92 }),
      txt(sx + 10, sy + 14, `LINE STRIPS · ${fmtDay(mapDate).toUpperCase()}`, { size: 8.2, weight: 700, fill: '#3d4755', spacing: 0.5 }),
      txt(sx + sw - 10, sy + 14, `A/B common ×${topo.strippers?.common ?? 2} · C LSFO ×${topo.strippers?.lsfo ?? 1}`, { anchor: 'end', size: 7.6, fill: '#7a8493' }),
    );
    if (!strips.length) {
      add(txt(sx + 10, sy + 32, 'No line strip falls on this day.', { size: 8.4, fill: '#7a8493' }));
    }
    strips.slice(0, 4).forEach((m, i) => {
      const ex = m.execution;
      const wait = ex.strip_wait_hours > 0 ? ` · waits ${ex.strip_wait_hours}h behind ${ex.strip_behind || 'another'}` : '';
      const who = clipTxt(m.transport && m.transport !== 'TBN' ? m.transport : m.move_code, 16);
      const line = `${ex.stripper === 'C' ? 'C' : 'A/B'}  ${ex.line_name} after ${who}: ${clock(ex.pump_end, mapDate)} to ${clock(ex.strip_end, mapDate)}${ex.strip_is_actual ? ' (actual)' : ''}${wait}`;
      const row = svg('g', {}, tip(`${m.move_code} · click to show this movement`),
        svg('circle', { cx: sx + 14, cy: sy + 28 + i * 14, r: 2.6, fill: ex.strip_wait_hours > 0 ? '#d97706' : '#64748b' }),
        txt(sx + 22, sy + 31 + i * 14, clipTxt(line, 88), { size: 8.4, weight: highlightMoveId === m.id ? 700 : 500, fill: ex.strip_wait_hours > 0 ? '#92400e' : '#2b333e' }));
      add(clickable(row, () => onStateChange({ highlightMoveId: highlightMoveId === m.id ? null : m.id, selectedTankId: '', selectedCorridor: '' })));
    });
    if (strips.length > 4) add(txt(sx + 22, sy + 31 + 4 * 14, `+${strips.length - 4} more`, { size: 8, fill: '#7a8493' }));
  }

  // ---- 10. Subtle key in the open lower-right land area explaining the circles
  add(
    svg('g', { transform: 'translate(744, 558)' },
      svg('rect', { x: 0, y: 0, width: 280, height: 38, rx: 5, fill: '#ffffff', stroke: '#d6dce5', 'stroke-width': 1, opacity: 0.88 }),
      svg('circle', { cx: 16, cy: 19, r: 7, fill: '#ffffff', stroke: COLOR.lsfo, 'stroke-width': 2 }),
      txt(28, 22, 'Gunvor LSFO', { size: 8, weight: 600, fill: '#3d4755' }),
      svg('circle', { cx: 102, cy: 19, r: 7, fill: '#ffffff', stroke: COLOR.hsfo, 'stroke-width': 2 }),
      txt(114, 22, 'Gunvor HSFO', { size: 8, weight: 600, fill: '#3d4755' }),
      svg('circle', { cx: 190, cy: 19, r: 6.5, fill: '#ffffff', stroke: '#bcc5d1', 'stroke-width': 1 }),
      txt(202, 22, 'Other BOSTCO', { size: 8, fill: '#6b7482' }),
    ),
  );

  return svg('svg', { viewBox: `0 0 ${VIEW_W} ${VIEW_H}`, preserveAspectRatio: 'xMidYMid meet' },
    els[0],
    svg('g', { 'clip-path': 'url(#tm-site-clip)' }, ...mapEls, ...els.slice(1)),
    svg('rect', { x: 4, y: 4, width: VIEW_W - 8, height: VIEW_H - 8, rx: 8, fill: 'none', stroke: '#d4dae3', 'stroke-width': 1.2 }));
}
