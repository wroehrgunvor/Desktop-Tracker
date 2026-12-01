const COLORS = {
  bd1: "#ef4444",
  bd2_3: "#10b981",
  sd_main: "#3b82f6",
  sd_seg: "#06b6d4",
  spine: "#f97316",
  rail: "#a855f7",
  noline: "#94a3b8",
};

let STATE = null;
let selectedCorridor = "ALL";
let selectedMoveId = null;
let selectedOrderNbr = null;
let selectedIncidentCause = "all";

function fmtNum(n, dec = 0) {
  const num = Number(n || 0);
  return num.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec });
}

function fmtIsoShort(iso) {
  if (!iso) return "—";
  return iso.replace("T", " ").slice(5, 16);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function apiGetState() {
  const res = await fetch("/api/state");
  STATE = await res.json();
  if (!selectedOrderNbr && STATE.portal_orders.length > 0) {
    selectedOrderNbr = STATE.portal_orders[STATE.portal_orders.length - 1].order_nbr;
  }
  renderAll();
}

async function apiPost(url, payload) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const json = await res.json();
  if (!json.ok) {
    alert("Error: " + (json.error || "Request failed"));
    return null;
  }
  if (json.state) {
    STATE = json.state;
    renderAll();
  }
  return json;
}

function renderAll() {
  if (!STATE) return;
  renderKpiStrip();
  renderCorridorPills();
  renderSchematic();
  renderAlerts();
  renderGanttAndMovements();
  renderCongestionChart();
  renderThroughputTable();
  populateOrderFilters();
  renderOrdersExplorer();
  renderTankCalibration();
  renderImportHistory();
  renderLedger();
}

function renderKpiStrip() {
  const dangerAlerts = STATE.alerts.filter((a) => a.severity === "danger").length;
  const warnAlerts = STATE.alerts.filter((a) => a.severity === "warning").length;
  const activeMoves = STATE.movements.filter((m) => m.status !== "completed").length;
  const cong = STATE.congestion;
  const bd1Nov =
    (STATE.corridor_stats.BD1A?.nov_orders || 0) + (STATE.corridor_stats.BD1B?.nov_orders || 0);
  const totalLeaseWorking = STATE.tanks
    .filter((t) => t.is_active_lease)
    .reduce((acc, t) => acc + Math.max(0, t.working_capacity_bbl - t.current_stock_bbl), 0);

  document.getElementById("kpiStrip").innerHTML = `
    <div class="kpi-box">
      <div class="kpi-val ${dangerAlerts > 0 ? "tone-danger" : warnAlerts > 0 ? "tone-warning" : "tone-success"}">
        ${dangerAlerts} Critical · ${warnAlerts} Warn
      </div>
      <div class="kpi-lbl">Active Schedule Lockout &amp; TSA Alerts (${activeMoves} moves)</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-val tone-info">${fmtNum(totalLeaseWorking)} BBL</div>
      <div class="kpi-lbl">Available Working Headroom (5 Leased Tanks)</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-val">${cong.gunvor_orders || 0} / ${fmtNum(cong.total_terminal_orders || 0)}</div>
      <div class="kpi-lbl">Portal Orders Logged (${cong.gunvor_share_pct || 0}% of BOSTCO · ${cong.overall_orders_per_day || 0}/d)</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-val tone-danger">${bd1Nov} on BD1A/1B</div>
      <div class="kpi-lbl">Nov Gunvor Barge Orders (0 on BD2/BD3 post-Nov 7)</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-val tone-warning">$347,576 / mo</div>
      <div class="kpi-lbl">Base MWC · Tank 100-14 MTM (25d) · Term Notice May 3, 2027</div>
    </div>
  `;
}

function renderCorridorPills() {
  const pills = [
    ["ALL", "All Corridors"],
    ["BD1A", "BD1A (1,886 BBL)"],
    ["BD1B", "BD1B (1,900 BBL)"],
    ["BD2A", "BD2 / BD3 Relief"],
    ["SD1B_MAIN", 'SD1B/SD2A 30" Ship'],
    ["SD12_SEG", "SD1/2 LSFO Jumper"],
    ["SPINE_XFER", "M10↔M1 Spine"],
    ["RAIL_RC", "Rail (RC → Spine)"],
  ];
  const el = document.getElementById("corridorFilterPills");
  el.innerHTML = pills
    .map(
      ([id, label]) =>
        `<button class="pill ${selectedCorridor === id ? "active" : ""}" data-cid="${id}">${escapeHtml(label)}</button>`
    )
    .join("");

  el.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedCorridor = btn.dataset.cid;
      selectedMoveId = null;
      renderCorridorPills();
      renderSchematic();
    });
  });
}

function isGroupHighlighted(groupKey, cidList) {
  if (selectedMoveId) {
    const mv = STATE.movements.find((m) => m.id === selectedMoveId);
    if (mv) return cidList.includes(mv.corridor_id);
  }
  if (selectedCorridor === "ALL") return true;
  if (selectedCorridor === "BD2A" && groupKey === "bd2_3") return true;
  if (selectedCorridor === "SD1B_MAIN" && groupKey === "sd_main") return true;
  return cidList.includes(selectedCorridor);
}

function renderSchematic() {
  const activeByCorridor = {};
  for (const m of STATE.movements) {
    if (m.status !== "completed") {
      activeByCorridor[m.corridor_id] = (activeByCorridor[m.corridor_id] || 0) + 1;
    }
  }

  const tankMap = Object.fromEntries(STATE.tanks.map((t) => [t.tank_id, t]));
  const tankCards = ["30-1", "30-2", "100-16", "200-3", "100-14", "200-7"].map((tid, idx) => {
    const t = tankMap[tid] || { current_stock_bbl: 0, working_capacity_bbl: 100000, shell_capacity_bbl: 100000 };
    const y = 96 + idx * 52;
    const pct = t.working_capacity_bbl > 0 ? Math.min(100, Math.round((t.current_stock_bbl / t.working_capacity_bbl) * 100)) : 0;
    const fillW = Math.round((pct / 100) * 144);
    const barColor = pct > 90 ? "#ef4444" : pct > 78 ? "#f59e0b" : "#3b82f6";
    return `
      <g class="svg-node" data-tank="${tid}" style="cursor:pointer">
        <rect x="16" y="${y}" width="152" height="44" rx="4" fill="#161b22" stroke="${t.is_active_lease ? "#3a4658" : "#28313e"}" />
        <rect x="20" y="${y + 34}" width="144" height="5" rx="2" fill="#0f1216" />
        <rect x="20" y="${y + 34}" width="${fillW}" height="5" rx="2" fill="${barColor}" />
        <text x="22" y="${y + 16}" fill="#ebeff5" font-size="11" font-weight="600">Tank ${tid} (${Math.round(t.shell_capacity_bbl / 1000)}k)</text>
        <text x="162" y="${y + 16}" text-anchor="end" fill="#a6b2c2" font-size="10">${t.is_active_lease ? pct + "%" : "Exited"}</text>
        <text x="22" y="${y + 29}" fill="#6e7b8d" font-size="9.5">${fmtNum(t.current_stock_bbl)} / ${fmtNum(t.working_capacity_bbl)} wkg</text>
      </g>
    `;
  });

  const op = (grp, cids) => (isGroupHighlighted(grp, cids) ? "1" : "0.22");
  const st = STATE.corridor_stats;

  const svg = `
    <svg viewBox="0 0 960 420" width="100%" style="display:block">
      <text x="92" y="20" text-anchor="middle" fill="#6e7b8d" font-size="10" font-weight="600">RAIL &amp; SHORE TANKS</text>
      <text x="295" y="20" text-anchor="middle" fill="#6e7b8d" font-size="10" font-weight="600">MANIFOLD SPINE (M10 ↔ M1)</text>
      <text x="535" y="20" text-anchor="middle" fill="#6e7b8d" font-size="10" font-weight="600">PIPE BRIDGES (B6 → B5 → B4)</text>
      <text x="820" y="20" text-anchor="middle" fill="#6e7b8d" font-size="10" font-weight="600">SHIP &amp; BARGE DOCKS (HSC)</text>

      <line x1="184" y1="28" x2="184" y2="404" stroke="#28313e" stroke-dasharray="3 3" />
      <line x1="405" y1="28" x2="405" y2="404" stroke="#28313e" stroke-dasharray="3 3" />
      <line x1="668" y1="28" x2="668" y2="404" stroke="#28313e" stroke-dasharray="3 3" />

      <!-- Rail Rack -->
      <g class="svg-corridor" data-cid="RAIL_RC" style="cursor:pointer;opacity:${op("rail", ["RAIL_RC"])}">
        <rect x="16" y="36" width="152" height="48" rx="4" fill="#1d242e" stroke="${COLORS.rail}" stroke-width="1.6" />
        <text x="24" y="54" fill="#ebeff5" font-size="11" font-weight="600">Rail Rack (RC Header)</text>
        <text x="24" y="70" fill="#a6b2c2" font-size="9.5">768 BBL · M–F · ${st.RAIL_RC?.total_orders || 0} hist / ${activeByCorridor.RAIL_RC || 0} plan</text>
      </g>

      ${tankCards.join("")}

      <!-- Manifold Spine -->
      <g class="svg-corridor" data-cid="SPINE_XFER" style="cursor:pointer;opacity:${op("spine", ["SPINE_XFER"])}">
        <rect x="206" y="42" width="176" height="352" rx="5" fill="#161b22" stroke="${COLORS.spine}" stroke-width="1.5" />
        <text x="294" y="62" text-anchor="middle" fill="#ebeff5" font-size="11" font-weight="600">Manifold Spine</text>
        <text x="294" y="77" text-anchor="middle" fill="#a6b2c2" font-size="9.5">1,811 BBL full run · ${st.SPINE_XFER?.total_orders || 0} hist / ${activeByCorridor.SPINE_XFER || 0} plan</text>

        <rect x="220" y="92" width="148" height="44" rx="3" fill="#1d242e" stroke="#3a4658" />
        <text x="294" y="110" text-anchor="middle" fill="#ebeff5" font-size="10.5" font-weight="600">Manifold 10</text>
        <text x="294" y="125" text-anchor="middle" fill="#a6b2c2" font-size="9">Rail + BD/SD entry hub</text>

        <rect x="220" y="148" width="148" height="44" rx="3" fill="#1d242e" stroke="#28313e" />
        <text x="294" y="166" text-anchor="middle" fill="#ebeff5" font-size="10.5" font-weight="600">Manifolds 9 → 6</text>
        <text x="294" y="181" text-anchor="middle" fill="#6e7b8d" font-size="9">153 + 160 + 104 + 106 BBL</text>

        <rect x="220" y="204" width="148" height="48" rx="3" fill="#1d242e" stroke="#3a4658" />
        <text x="294" y="223" text-anchor="middle" fill="#ebeff5" font-size="10.5" font-weight="600">Manifolds 5 &amp; 4</text>
        <text x="294" y="238" text-anchor="middle" fill="#a6b2c2" font-size="9">LSFO Segregated &amp; Rail exit</text>

        <rect x="220" y="264" width="148" height="48" rx="3" fill="#1d242e" stroke="#28313e" />
        <text x="294" y="283" text-anchor="middle" fill="#ebeff5" font-size="10.5" font-weight="600">Manifolds 3 → 2</text>
        <text x="294" y="298" text-anchor="middle" fill="#6e7b8d" font-size="9">274 (B5→M3) + 163 BBL</text>

        <rect x="220" y="324" width="148" height="50" rx="3" fill="#1d242e" stroke="#3a4658" />
        <text x="294" y="343" text-anchor="middle" fill="#ebeff5" font-size="10.5" font-weight="600">Manifold 1 → Spine</text>
        <text x="294" y="359" text-anchor="middle" fill="#a6b2c2" font-size="9">410–412 BBL (30" Ship feed)</text>
      </g>

      <!-- Pipe Bridges -->
      <rect x="428" y="68" width="215" height="295" rx="5" fill="#161b22" stroke="#3a4658" />
      <text x="535" y="90" text-anchor="middle" fill="#ebeff5" font-size="11" font-weight="600">Shared Pipe Bridges</text>
      <text x="535" y="105" text-anchor="middle" fill="#6e7b8d" font-size="9.5">Single corridor linking tanks to docks</text>

      <rect x="444" y="122" width="183" height="56" rx="4" fill="#1d242e" stroke="#3a4658" />
      <text x="535" y="143" text-anchor="middle" fill="#ebeff5" font-size="10.5" font-weight="600">Pipe Bridge 6</text>
      <text x="535" y="160" text-anchor="middle" fill="#a6b2c2" font-size="9">M10→B6: 487 / 780 / 3,665 BBL</text>

      <rect x="444" y="196" width="183" height="58" rx="4" fill="#1d242e" stroke="#3a4658" />
      <text x="535" y="218" text-anchor="middle" fill="#ebeff5" font-size="10.5" font-weight="600">Pipe Bridge 5 (Hub)</text>
      <text x="535" y="235" text-anchor="middle" fill="#a6b2c2" font-size="9">B6→B5: 415 (BD) / 2,099 (SD) BBL</text>

      <rect x="444" y="272" width="183" height="66" rx="4" fill="#1d242e" stroke="#3a4658" />
      <text x="535" y="294" text-anchor="middle" fill="#ebeff5" font-size="10.5" font-weight="600">Bridge 4 → End → USCG Valve</text>
      <text x="535" y="311" text-anchor="middle" fill="#a6b2c2" font-size="9">B5→End: 361–2,702 BBL + USCG risers</text>
      <text x="535" y="326" text-anchor="middle" fill="#6e7b8d" font-size="8.5">212 BBL SD1/2 jumper · 58–60 BBL BD1</text>

      <!-- Berths Right -->
      <g class="svg-corridor" data-cid="SD1B_MAIN" style="cursor:pointer;opacity:${op("sd_main", ["SD1B_MAIN", "SD2A_MAIN"])}">
        <rect x="692" y="36" width="250" height="72" rx="4" fill="#1d242e" stroke="${COLORS.sd_main}" stroke-width="1.8" />
        <text x="704" y="56" fill="#ebeff5" font-size="11" font-weight="600">Ship Docks SD1B &amp; SD2A (30" Main)</text>
        <text x="704" y="72" fill="#a6b2c2" font-size="9.5">10,616 / 10,587 BBL · ${(st.SD1B_MAIN?.total_orders || 0) + (st.SD2A_MAIN?.total_orders || 0)} hist / ${(activeByCorridor.SD1B_MAIN || 0) + (activeByCorridor.SD2A_MAIN || 0)} plan</text>
        <text x="704" y="89" fill="#38bdf8" font-size="9">36–53h post-pump shoreline strip lock (DAIQUIRI)</text>
      </g>

      <g class="svg-corridor" data-cid="SD12_SEG" style="cursor:pointer;opacity:${op("sd_seg", ["SD12_SEG"])}">
        <rect x="692" y="120" width="250" height="70" rx="4" fill="#1d242e" stroke="${COLORS.sd_seg}" stroke-width="1.8" />
        <text x="704" y="140" fill="#ebeff5" font-size="11" font-weight="600">SD1/2 Segregated LSFO Dock Jumper</text>
        <text x="704" y="156" fill="#a6b2c2" font-size="9.5">492–1,338 BBL (212 BBL riser) · ${st.SD12_SEG?.total_orders || 0} hist / ${activeByCorridor.SD12_SEG || 0} plan</text>
        <text x="704" y="173" fill="#6e7b8d" font-size="9">TSA Sch. A-1 Note (5) &lt;=0.50% S · +6–12h verify</text>
      </g>

      <g class="svg-corridor" data-cid="BD1A" style="cursor:pointer;opacity:${op("bd1", ["BD1A"])}">
        <rect x="692" y="202" width="250" height="58" rx="4" fill="#1d242e" stroke="${COLORS.bd1}" stroke-width="1.8" />
        <text x="704" y="221" fill="#ebeff5" font-size="11" font-weight="600">Barge Dock 1A (BD1A Header)</text>
        <text x="704" y="237" fill="#a6b2c2" font-size="9.5">1,886 BBL · ${st.BD1A?.total_orders || 0} hist (7 Nov) · ${activeByCorridor.BD1A || 0} active/plan</text>
        <text x="704" y="251" fill="#ef4444" font-size="9" font-weight="600">Primary chokepoint for 200-3, 100-16, 30-1</text>
      </g>

      <g class="svg-corridor" data-cid="BD1B" style="cursor:pointer;opacity:${op("bd1", ["BD1B"])}">
        <rect x="692" y="268" width="250" height="54" rx="4" fill="#1d242e" stroke="${COLORS.bd1}" stroke-width="1.6" />
        <text x="704" y="287" fill="#ebeff5" font-size="11" font-weight="600">Barge Dock 1B (BD1B Header)</text>
        <text x="704" y="303" fill="#a6b2c2" font-size="9.5">1,900 BBL · ${st.BD1B?.total_orders || 0} hist · ${activeByCorridor.BD1B || 0} active/plan · Shares BD1</text>
      </g>

      <g class="svg-corridor" data-cid="BD2A" style="cursor:pointer;opacity:${op("bd2_3", ["BD2A", "BD3A", "BD3B"])}">
        <rect x="692" y="332" width="250" height="66" rx="4" fill="#161b22" stroke="${COLORS.bd2_3}" stroke-width="1.5" />
        <text x="704" y="352" fill="#ebeff5" font-size="11" font-weight="600">Barge Docks 2 &amp; 3 (BD2A, BD3A/3B)</text>
        <text x="704" y="368" fill="#a6b2c2" font-size="9.5">813–2,006 BBL · ${(st.BD2A?.total_orders || 0) + (st.BD3A?.total_orders || 0) + (st.BD3B?.total_orders || 0)} hist (0 post-Nov 7) · ${(activeByCorridor.BD2A || 0) + (activeByCorridor.BD3A || 0)} plan</text>
        <text x="704" y="384" fill="#10b981" font-size="9">Relief candidate: verify 200-3 / 100-16 jumper w/ BOSTCO</text>
      </g>

      <!-- Connector Pipes -->
      <path d="M 168 60 L 220 110 M 368 110 L 444 142" stroke="${COLORS.rail}" stroke-width="2.4" fill="none" opacity="${op("rail", ["RAIL_RC"])}" />
      <path d="M 368 348 L 444 152 M 627 152 L 692 72" stroke="${COLORS.sd_main}" stroke-width="3" fill="none" opacity="${op("sd_main", ["SD1B_MAIN", "SD2A_MAIN"])}" />
      <path d="M 368 228 L 444 224 M 627 298 L 692 155" stroke="${COLORS.sd_seg}" stroke-width="2.3" fill="none" opacity="${op("sd_seg", ["SD12_SEG"])}" />
      <path d="M 368 116 L 444 156 M 627 224 L 692 230" stroke="${COLORS.bd1}" stroke-width="2.8" fill="none" opacity="${op("bd1", ["BD1A"])}" />
      <path d="M 368 122 L 444 162 M 627 232 L 692 294" stroke="${COLORS.bd1}" stroke-width="2.3" fill="none" opacity="${op("bd1", ["BD1B"])}" />
      <path d="M 368 130 L 444 168 M 627 240 L 692 364" stroke="${COLORS.bd2_3}" stroke-width="2" fill="none" opacity="${op("bd2_3", ["BD2A", "BD3A", "BD3B"])}" />
    </svg>
  `;

  const container = document.getElementById("schematicContainer");
  container.innerHTML = svg;

  container.querySelectorAll(".svg-corridor").forEach((g) => {
    g.addEventListener("click", () => {
      const cid = g.dataset.cid;
      selectedMoveId = null;
      selectedCorridor = selectedCorridor === cid ? "ALL" : cid;
      renderCorridorPills();
      renderSchematic();
    });
  });

  container.querySelectorAll(".svg-node").forEach((g) => {
    g.addEventListener("click", () => {
      const tid = g.dataset.tank;
      const t = STATE.tanks.find((x) => x.tank_id === tid);
      if (t) {
        document.getElementById("schematicInspector").innerHTML = `
          <strong>Tank ${escapeHtml(t.tank_id)}</strong> · ${escapeHtml(t.commodity_spec)} ·
          Current Stock: <code>${fmtNum(t.current_stock_bbl)} BBL</code> / Working Cap: <code>${fmtNum(t.working_capacity_bbl)} BBL</code>
          (Headroom: <code>${fmtNum(Math.max(0, t.working_capacity_bbl - t.current_stock_bbl))} BBL</code>) ·
          Allowed Corridors: <code>${t.allowed_corridors.join(", ")}</code> · ${escapeHtml(t.notes)}
        `;
      }
    });
  });

  // Update inspector bar
  const inspector = document.getElementById("schematicInspector");
  if (selectedMoveId) {
    const mv = STATE.movements.find((m) => m.id === selectedMoveId);
    if (mv) {
      inspector.innerHTML = `
        <strong>Selected Move: ${escapeHtml(mv.conveyance_name)}</strong> (${escapeHtml(mv.direction.toUpperCase())} · Tank <code>${escapeHtml(mv.tank_id)}</code>${mv.target_tank_id ? " → <code>" + escapeHtml(mv.target_tank_id) + "</code>" : ""}) ·
        Corridor: <code>${escapeHtml(mv.corridor_id)}</code> (${fmtNum(mv.line_fill_bbl)} BBL line fill) ·
        Start: <code>${fmtIsoShort(mv.planned_start_iso)}</code> → Strip Release: <code>${fmtIsoShort(mv.lock_end_iso)}</code> (${mv.total_lock_hrs}h total lock) ·
        Shared Nodes: <code>${mv.shared_nodes.join(" → ") || "None"}</code>
      `;
      return;
    }
  }

  if (selectedCorridor !== "ALL") {
    const c = STATE.corridors.find((x) => x.corridor_id === selectedCorridor);
    if (c) {
      const cs = STATE.corridor_stats[c.corridor_id] || { total_orders: 0, oct_orders: 0, nov_orders: 0 };
      inspector.innerHTML = `
        <strong>${escapeHtml(c.name)}</strong> · Line Fill: <code>${fmtNum(c.default_line_fill_bbl)} BBL</code> ·
        Default Pump: <code>${fmtNum(c.default_pump_rate_bbl_hr)} bbl/h</code> · Strip Lock: <code>${c.default_strip_hrs}h</code> ·
        Shared Nodes: <code>${c.shared_nodes.join(" → ")}</code> · Portal History: <code>${cs.oct_orders} Oct / ${cs.nov_orders} Nov</code> ·
        ${escapeHtml(c.notes)}
      `;
      return;
    }
  }

  inspector.innerHTML = `
    <strong>Interactive Topology View:</strong> Showing all 6 BOSTCO fuel oil corridors reconstructed from <code>${STATE.raw_event_count}</code> portal segment records. Click any dock, header, tank, or scheduled row below to isolate its path and contention points.
  `;
}

function renderAlerts() {
  const badge = document.getElementById("alertCountBadge");
  badge.textContent = `${STATE.alerts.length} alerts`;
  const list = document.getElementById("alertsList");

  if (STATE.alerts.length === 0) {
    list.innerHTML = `<div class="muted small">No corridor lockouts, ullage overflows, or H2S violations detected across active movements.</div>`;
    return;
  }

  list.innerHTML = STATE.alerts
    .map(
      (a, idx) => `
      <div class="alert-item ${escapeHtml(a.severity)}" data-idx="${idx}">
        <div class="alert-item-title">${escapeHtml(a.title)}</div>
        <div class="alert-item-detail">${escapeHtml(a.detail)}</div>
      </div>
    `
    )
    .join("");

  list.querySelectorAll(".alert-item").forEach((el) => {
    el.addEventListener("click", () => {
      const a = STATE.alerts[Number(el.dataset.idx)];
      if (a && a.move_ids && a.move_ids.length > 0) {
        selectedMoveId = a.move_ids[0];
        renderSchematic();
        renderGanttAndMovements();
      }
    });
  });
}

function renderGanttAndMovements() {
  const moves = STATE.movements;
  const ganttEl = document.getElementById("ganttContainer");
  const tableEl = document.getElementById("movementsTableWrap");

  if (moves.length === 0) {
    ganttEl.innerHTML = `<div class="muted small">No scheduled movements yet. Click "+ Add Move" or import a Gunvor Nominations CSV.</div>`;
    tableEl.innerHTML = "";
    return;
  }

  // Timeline SVG across min start to max lock_end
  const times = moves.flatMap((m) => [new Date(m.tender_iso).getTime(), new Date(m.planned_start_iso).getTime(), new Date(m.lock_end_iso).getTime()]).filter((n) => !Number.isNaN(n));
  const minT = Math.min(...times) - 3 * 3600 * 1000;
  const maxT = Math.max(...times) + 6 * 3600 * 1000;
  const spanMs = Math.max(24 * 3600 * 1000, maxT - minT);

  const labelW = 245;
  const chartW = 680;
  const rowH = 34;
  const headerH = 28;
  const svgH = headerH + moves.length * rowH + 10;

  const xOf = (iso) => {
    const t = new Date(iso).getTime();
    return labelW + Math.max(0, Math.min(chartW, ((t - minT) / spanMs) * chartW));
  };

  // Generate 6 tick marks
  let ticksHtml = "";
  for (let i = 0; i <= 6; i++) {
    const tx = labelW + (i / 6) * chartW;
    const d = new Date(minT + (i / 6) * spanMs);
    const lbl = `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:00`;
    ticksHtml += `
      <line x1="${tx}" y1="${headerH - 4}" x2="${tx}" y2="${svgH}" stroke="#28313e" stroke-dasharray="2 2" />
      <text x="${tx}" y="18" text-anchor="middle" fill="#6e7b8d" font-size="10">${lbl}</text>
    `;
  }

  const barsHtml = moves
    .map((m, idx) => {
      const y = headerH + idx * rowH;
      const xTender = xOf(m.tender_iso);
      const xStart = xOf(m.planned_start_iso);
      const xPumpEnd = xOf(m.pump_end_iso);
      const xLockEnd = xOf(m.lock_end_iso);
      const cKey = STATE.corridors.find((c) => c.corridor_id === m.corridor_id)?.color_key || "sd_main";
      const col = COLORS[cKey] || "#3b82f6";
      const isSel = selectedMoveId === m.id;

      return `
        <g class="gantt-row" data-mid="${m.id}" style="cursor:pointer">
          ${isSel ? `<rect x="0" y="${y}" width="${labelW + chartW + 20}" height="${rowH}" fill="rgba(59,130,246,0.12)" />` : ""}
          <text x="8" y="${y + 15}" fill="#ebeff5" font-size="11" font-weight="600">${escapeHtml(m.conveyance_name.slice(0, 28))}</text>
          <text x="8" y="${y + 27}" fill="#6e7b8d" font-size="9.5">${escapeHtml(m.corridor_id)} · Tank ${escapeHtml(m.tank_id)}${m.target_tank_id ? "→" + escapeHtml(m.target_tank_id) : ""}</text>
          ${xStart > xTender + 2 ? `<line x1="${xTender}" y1="${y + 16}" x2="${xStart}" y2="${y + 16}" stroke="#f59e0b" stroke-width="2" stroke-dasharray="3 2" />` : ""}
          <circle cx="${xTender}" cy="${y + 16}" r="3" fill="#f59e0b" />
          <rect x="${xStart}" y="${y + 8}" width="${Math.max(4, xPumpEnd - xStart)}" height="16" rx="3" fill="${col}" />
          <rect x="${xPumpEnd}" y="${y + 8}" width="${Math.max(3, xLockEnd - xPumpEnd)}" height="16" rx="2" fill="none" stroke="${col}" stroke-width="1.5" stroke-dasharray="3 2" />
        </g>
      `;
    })
    .join("");

  ganttEl.innerHTML = `
    <svg viewBox="0 0 ${labelW + chartW + 25} ${svgH}" width="100%" style="min-width:760px;display:block">
      ${ticksHtml}
      ${barsHtml}
    </svg>
  `;

  ganttEl.querySelectorAll(".gantt-row").forEach((g) => {
    g.addEventListener("click", () => {
      const id = Number(g.dataset.mid);
      selectedMoveId = selectedMoveId === id ? null : id;
      renderSchematic();
      renderGanttAndMovements();
    });
  });

  const rowsHtml = moves
    .map((m) => {
      const moveAlerts = STATE.alerts.filter((a) => (a.move_ids || []).includes(m.id));
      const worst = moveAlerts.some((a) => a.severity === "danger")
        ? "danger"
        : moveAlerts.some((a) => a.severity === "warning")
          ? "warning"
          : "success";

      return `
        <tr class="clickable ${selectedMoveId === m.id ? "selected-row" : ""}" data-mid="${m.id}">
          <td><span class="status-dot dot-${worst}"></span><strong>${escapeHtml(m.conveyance_name)}</strong><div class="muted small">${escapeHtml(m.counterparty || m.mode)} · ${escapeHtml(m.status)}</div></td>
          <td><code>${escapeHtml(m.direction)}</code> · <strong>${escapeHtml(m.tank_id)}</strong>${m.target_tank_id ? " → <strong>" + escapeHtml(m.target_tank_id) + "</strong>" : ""}</td>
          <td><code>${escapeHtml(m.corridor_id)}</code><div class="muted small">${fmtNum(m.line_fill_bbl)} BBL line</div></td>
          <td class="num">${fmtNum(m.volume_bbl)} BBL<div class="muted small">${escapeHtml(m.grade)}</div></td>
          <td class="num">${m.h2s_vapor_ppm} ppm</td>
          <td><code>${fmtIsoShort(m.tender_iso)}</code> → <code>${fmtIsoShort(m.planned_start_iso)}</code></td>
          <td><code>${fmtIsoShort(m.lock_end_iso)}</code><div class="muted small">${m.est_pump_hrs}h pump + ${m.effective_verify_hrs}h ver + ${m.est_strip_hrs}h strip</div></td>
          <td><button class="btn btn-xs btn-edit-move" data-edit="${m.id}">Edit</button></td>
        </tr>
      `;
    })
    .join("");

  tableEl.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Conveyance / Status</th>
          <th>Tank Route</th>
          <th>Corridor</th>
          <th class="num">Parcel</th>
          <th class="num">H2S</th>
          <th>Tender → Start</th>
          <th>Strip Release (Total Lock)</th>
          <th>Action</th>
        </tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>
  `;

  tableEl.querySelectorAll("tbody tr").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      if (e.target.closest(".btn-edit-move")) return;
      const id = Number(tr.dataset.mid);
      selectedMoveId = selectedMoveId === id ? null : id;
      renderSchematic();
      renderGanttAndMovements();
    });
  });

  tableEl.querySelectorAll(".btn-edit-move").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const mv = STATE.movements.find((x) => x.id === Number(btn.dataset.edit));
      if (mv) openMoveModal(mv);
    });
  });
}

function renderCongestionChart() {
  const cong = STATE.congestion;
  document.getElementById("congestionHeadline").textContent = `Mean ${cong.overall_orders_per_day || 0} BOSTCO orders/day`;
  const container = document.getElementById("congestionChart");
  const wins = cong.windows || [];

  if (wins.length === 0) {
    container.innerHTML = `<div class="muted small">Upload at least 2 portal orders to compute ORDER_NBR velocity.</div>`;
    return;
  }

  const w = 560;
  const h = 195;
  const padL = 38;
  const padR = 16;
  const padT = 18;
  const padB = 42;
  const maxRate = Math.max(40, ...wins.map((x) => x.terminal_orders_per_day));

  const xAt = (i) => padL + (wins.length === 1 ? (w - padL - padR) / 2 : (i / (wins.length - 1)) * (w - padL - padR));
  const yAt = (val) => padT + (1 - val / maxRate) * (h - padT - padB);
  const meanY = yAt(cong.overall_orders_per_day || 28.4);

  const pts = wins.map((win, i) => `${xAt(i)},${yAt(win.terminal_orders_per_day)}`).join(" ");
  const dots = wins
    .map(
      (win, i) => `
      <circle cx="${xAt(i)}" cy="${yAt(win.terminal_orders_per_day)}" r="4" fill="#38bdf8" />
      <text x="${xAt(i)}" y="${yAt(win.terminal_orders_per_day) - 7}" text-anchor="middle" fill="#ebeff5" font-size="9.5">${win.terminal_orders_per_day}</text>
      <text x="${xAt(i)}" y="${h - 16}" text-anchor="middle" fill="#6e7b8d" font-size="8.5">${escapeHtml(win.label)}</text>
    `
    )
    .join("");

  container.innerHTML = `
    <svg viewBox="0 0 ${w} ${h}" width="100%" style="display:block;margin-top:8px">
      <line x1="${padL}" y1="${meanY}" x2="${w - padR}" y2="${meanY}" stroke="#f59e0b" stroke-dasharray="4 3" />
      <text x="${w - padR}" y="${meanY - 4}" text-anchor="end" fill="#f59e0b" font-size="9">Mean ${cong.overall_orders_per_day}/d</text>
      <polyline fill="none" stroke="#38bdf8" stroke-width="2" points="${pts}" />
      ${dots}
    </svg>
  `;
}

function renderThroughputTable() {
  const rows = STATE.throughput
    .map((t) => {
      const pct = Math.min(100, t.utilization_pct);
      const col = t.excess_bbl > 0 ? "var(--danger)" : pct > 80 ? "var(--warning)" : "var(--accent)";
      return `
        <tr>
          <td><strong>Tank ${escapeHtml(t.tank_id)}</strong><div class="muted small">${escapeHtml(t.notice_deadline)}</div></td>
          <td class="num">${fmtNum(t.current_stock_bbl)} → <strong>${fmtNum(t.projected_ending_stock_bbl)}</strong><div class="muted small">of ${fmtNum(t.working_capacity_bbl)} wkg</div></td>
          <td class="num">${fmtNum(t.scheduled_inbound_bbl)} / ${fmtNum(t.shell_prepaid_bbl)} BBL
            <div class="bar-meter"><div class="bar-fill" style="width:${pct}%;background:${col}"></div></div>
          </td>
          <td class="num ${t.excess_bbl > 0 ? "tone-danger" : "tone-success"}">
            ${t.excess_bbl > 0 ? `+$${fmtNum(t.excess_fee_usd, 2)}` : `${fmtNum(t.remaining_free_turn_bbl)} free`}
          </td>
        </tr>
      `;
    })
    .join("");

  document.getElementById("throughputTableWrap").innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Tank &amp; Notice</th>
          <th class="num">Stock → Projected</th>
          <th class="num">Inbound vs 1x Shell Turn</th>
          <th class="num">Excess ($0.24/bbl)</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>
  `;
}

function populateOrderFilters() {
  const monthSel = document.getElementById("filterOrderMonth");
  const curMonth = monthSel.value || "all";
  const months = [...new Set(STATE.portal_orders.map((o) => o.month_key))].sort();
  monthSel.innerHTML = `<option value="all">All Months (${STATE.portal_orders.length})</option>` +
    months.map((m) => `<option value="${m}">${m}</option>`).join("");
  monthSel.value = months.includes(curMonth) ? curMonth : "all";

  const corSel = document.getElementById("filterOrderCorridor");
  const curCor = corSel.value || "all";
  corSel.innerHTML = `<option value="all">All Corridors</option>` +
    STATE.corridors.map((c) => `<option value="${c.corridor_id}">${escapeHtml(c.corridor_id)} — ${escapeHtml(c.name)}</option>`).join("");
  corSel.value = curCor;
}

function renderOrdersExplorer() {
  const mFilter = document.getElementById("filterOrderMonth").value;
  const cFilter = document.getElementById("filterOrderCorridor").value;
  const fFilter = document.getElementById("filterOrderFlag").value;
  const q = (document.getElementById("searchOrdersInput").value || "").trim().toLowerCase();

  const filtered = STATE.portal_orders.filter((o) => {
    if (mFilter !== "all" && o.month_key !== mFilter) return false;
    if (cFilter !== "all" && o.corridor_id !== cFilter) return false;
    if (fFilter === "gap48" && o.gap_hours_from_prev < 48) return false;
    if (fFilter === "ooseq" && o.jumped_ahead_of.length === 0 && !o.was_delayed_behind_newer) return false;
    if (fFilter === "tagged" && o.containers.length === 0) return false;
    if (q) {
      const hay = `${o.order_nbr} ${o.corridor_id} ${o.corridor_name} ${o.containers.join(" ")} ${o.segments.map((s) => s.line_segment).join(" ")}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const rowsHtml = filtered
    .slice()
    .reverse()
    .map((o) => {
      const flag = o.gap_hours_from_prev >= 48
        ? `<span class="tone-danger">+${o.gap_hours_from_prev}h idle</span>`
        : o.jumped_ahead_of.length > 0
          ? `<span class="tone-warning">Jumped ${o.jumped_ahead_of.length} ord</span>`
          : `<span class="muted">+${o.gap_hours_from_prev}h</span>`;

      return `
        <tr class="clickable ${selectedOrderNbr === o.order_nbr ? "selected-row" : ""}" data-ord="${o.order_nbr}">
          <td><code>${o.order_nbr}</code></td>
          <td>${escapeHtml(o.closeout_ts)}</td>
          <td><strong>${escapeHtml(o.corridor_id)}</strong></td>
          <td>${o.containers.length ? `<code>${escapeHtml(o.containers.join(", "))}</code>` : `<span class="muted">Masked</span>`}</td>
          <td class="num">${fmtNum(o.line_fill_bbl)} BBL (${o.tracked_segment_count})</td>
          <td>${flag}</td>
        </tr>
      `;
    })
    .join("");

  document.getElementById("ordersTableWrap").innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Order #</th>
          <th>Closeout Timestamp</th>
          <th>Corridor</th>
          <th>Tank Tag</th>
          <th class="num">Line Cap (Segs)</th>
          <th>Gap / Seq Flag</th>
        </tr>
      </thead>
      <tbody>${rowsHtml || `<tr><td colspan="6" class="muted">No matching portal orders.</td></tr>`}</tbody>
    </table>
  `;

  document.querySelectorAll("#ordersTableWrap tbody tr[data-ord]").forEach((tr) => {
    tr.addEventListener("click", () => {
      selectedOrderNbr = Number(tr.dataset.ord);
      renderOrdersExplorer();
    });
  });

  renderSelectedOrderDetail();
}

function renderSelectedOrderDetail() {
  const detailEl = document.getElementById("orderDetailCard");
  const ord = STATE.portal_orders.find((o) => o.order_nbr === selectedOrderNbr) || STATE.portal_orders[STATE.portal_orders.length - 1];
  if (!ord) {
    detailEl.innerHTML = `<div class="card-body muted">Select an order to inspect segments.</div>`;
    return;
  }

  const nomOptions =
    `<option value="">— Unlinked —</option>` +
    STATE.movements
      .map(
        (m) =>
          `<option value="${m.id}" ${ord.matched_nomination?.id === m.id ? "selected" : ""}>${escapeHtml(m.conveyance_name)} (${escapeHtml(m.tank_id)})</option>`
      )
      .join("");

  const segRows = ord.segments
    .map(
      (s) => `
      <tr>
        <td><code>${escapeHtml(s.order_full)}</code></td>
        <td>${escapeHtml(s.line_segment)}</td>
        <td class="num">${fmtNum(s.volume_bbl)} BBL</td>
        <td>${escapeHtml(s.container || "—")}</td>
        <td><code>${escapeHtml(s.before_status)} → ${escapeHtml(s.after_status)}</code></td>
      </tr>
    `
    )
    .join("");

  detailEl.innerHTML = `
    <div class="card-header">
      <span>Order #<code>${ord.order_nbr}</code> · ${escapeHtml(ord.corridor_name)}</span>
      <span class="pill-sm">${fmtNum(ord.line_fill_bbl)} BBL Line Cap</span>
    </div>
    <div class="card-body">
      <div class="small muted" style="margin-bottom:10px">
        Closeout: <strong>${escapeHtml(ord.closeout_ts)}</strong> · Prior Gunvor Gap: <strong>${ord.gap_hours_from_prev} hrs</strong>
        ${ord.jumped_ahead_of.length ? ` · <span class="tone-warning">Executed ahead of earlier Order(s): ${ord.jumped_ahead_of.join(", ")}</span>` : ""}
      </div>
      <label class="small muted" style="display:block;margin-bottom:10px">
        Link to Gunvor Nomination:
        <select id="linkOrderNomSelect" class="input-select" style="margin-top:4px">${nomOptions}</select>
      </label>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>Seq</th><th>Physical Segment</th><th class="num">Pipe Cap</th><th>Tank</th><th>Before → After</th></tr>
          </thead>
          <tbody>${segRows}</tbody>
        </table>
      </div>
    </div>
  `;

  document.getElementById("linkOrderNomSelect").addEventListener("change", async (e) => {
    await apiPost("/api/orders/match", { order_nbr: ord.order_nbr, movement_id: e.target.value });
  });
}

function renderTankCalibration() {
  const rows = STATE.tanks
    .filter((t) => t.is_active_lease)
    .map(
      (t) => `
      <tr>
        <td><strong>Tank ${escapeHtml(t.tank_id)}</strong><div class="muted small">${fmtNum(t.shell_capacity_bbl)} shell · $${fmtNum(t.mwc_usd)}/mo</div></td>
        <td><input type="number" step="100" class="input-text tank-stock-in" data-tid="${t.tank_id}" value="${t.current_stock_bbl}" /></td>
        <td><input type="number" step="100" class="input-text tank-work-in" data-tid="${t.tank_id}" value="${t.working_capacity_bbl}" /></td>
        <td><button class="btn btn-xs btn-primary btn-save-tank" data-tid="${t.tank_id}">Save</button></td>
      </tr>
    `
    )
    .join("");

  const wrap = document.getElementById("tankCalibrationWrap");
  wrap.innerHTML = `
    <div class="table-wrap" style="margin-top:8px">
      <table>
        <thead><tr><th>Leased Tank</th><th>Current Stock (BBL)</th><th>Working Cap (BBL)</th><th>Update</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;

  wrap.querySelectorAll(".btn-save-tank").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tid = btn.dataset.tid;
      const stock = wrap.querySelector(`.tank-stock-in[data-tid="${tid}"]`).value;
      const work = wrap.querySelector(`.tank-work-in[data-tid="${tid}"]`).value;
      await apiPost("/api/tanks/update", { tank_id: tid, current_stock_bbl: stock, working_capacity_bbl: work });
    });
  });
}

function renderImportHistory() {
  const rows = STATE.imports
    .map(
      (b) => `
      <tr>
        <td><strong>${escapeHtml(b.filename)}</strong><div class="muted small">${escapeHtml(b.import_type)}</div></td>
        <td class="num">+${b.rows_inserted} new / ${b.rows_skipped} dup</td>
        <td><code>${escapeHtml(b.date_min.slice(0, 10) || "—")}</code> → <code>${escapeHtml(b.date_max.slice(0, 10) || "—")}</code></td>
        <td class="muted small">${escapeHtml(b.imported_at)}</td>
      </tr>
    `
    )
    .join("");

  document.getElementById("importHistoryWrap").innerHTML = `
    <div class="table-wrap">
      <table>
        <thead><tr><th>Source File</th><th class="num">Rows</th><th>Span</th><th>Imported UTC</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="4" class="muted">No CSV batches imported yet.</td></tr>`}</tbody>
      </table>
    </div>
  `;
}

function renderLedger() {
  const causes = [
    ["all", "All Incidents"],
    ["ullage", "Ullage Dominoes"],
    ["corridor", "Line / Rail Lockout"],
    ["terminal_qa", "BOSTCO Queue / QA"],
    ["physics", "Strip & Verify Physics"],
    ["counterparty", "Counterparty"],
  ];

  const pillBar = document.getElementById("ledgerFilterPills");
  pillBar.innerHTML = causes
    .map(([id, lbl]) => `<button class="pill ${selectedIncidentCause === id ? "active" : ""}" data-cause="${id}">${escapeHtml(lbl)}</button>`)
    .join("");

  pillBar.querySelectorAll("button").forEach((b) => {
    b.addEventListener("click", () => {
      selectedIncidentCause = b.dataset.cause;
      renderLedger();
    });
  });

  const visible = STATE.incidents.filter((i) => selectedIncidentCause === "all" || i.primary_cause === selectedIncidentCause);
  const rows = visible
    .map(
      (i) => `
      <tr>
        <td><strong>${escapeHtml(i.movement_title)}</strong><div class="muted small">${escapeHtml(i.date_window)} · ${i.wait_days}d span</div></td>
        <td><code>${escapeHtml(i.matched_orders || "—")}</code></td>
        <td><strong>${escapeHtml(i.tanks_involved || "—")}</strong><div class="muted small">${escapeHtml(i.corridor_id || "")}</div></td>
        <td><code>${escapeHtml(i.primary_cause)}</code></td>
        <td>${escapeHtml(i.summary)}</td>
        <td class="muted">${escapeHtml(i.planning_rule)}</td>
      </tr>
    `
    )
    .join("");

  document.getElementById("incidentsTableWrap").innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Movement &amp; Dates</th>
          <th>Portal Order #</th>
          <th>Tanks &amp; Corridor</th>
          <th>Driver</th>
          <th>What Held It Up</th>
          <th>Forward Rule / TSA Pushback</th>
        </tr>
      </thead>
      <tbody>${rows}</tbody>
    </table>
  `;
}

function openMoveModal(existing = null) {
  const modal = document.getElementById("moveModal");
  const form = document.getElementById("moveForm");
  form.reset();

  const tankOpts = STATE.tanks
    .filter((t) => t.is_active_lease)
    .map((t) => `<option value="${t.tank_id}">Tank ${t.tank_id} (${fmtNum(t.current_stock_bbl)} / ${fmtNum(t.working_capacity_bbl)} wkg)</option>`)
    .join("");
  document.getElementById("formTankId").innerHTML = tankOpts;
  document.getElementById("formTargetTankId").innerHTML = `<option value="">— None —</option>` + tankOpts;

  document.getElementById("formCorridorId").innerHTML = STATE.corridors
    .map((c) => `<option value="${c.corridor_id}">${escapeHtml(c.corridor_id)} — ${escapeHtml(c.name)} (${fmtNum(c.default_line_fill_bbl)} BBL)</option>`)
    .join("");

  const predOpts =
    `<option value="">— None —</option>` +
    STATE.movements
      .filter((m) => !existing || m.id !== existing.id)
      .map((m) => `<option value="${m.id}">#${m.id} ${escapeHtml(m.conveyance_name)} (${escapeHtml(m.tank_id)})</option>`)
      .join("");
  document.getElementById("formPredecessorId").innerHTML = predOpts;

  const delBtn = document.getElementById("btnDeleteMove");

  if (existing) {
    document.getElementById("moveModalTitle").textContent = `Edit Movement #${existing.id}`;
    form.elements.id.value = existing.id;
    form.elements.conveyance_name.value = existing.conveyance_name;
    form.elements.counterparty.value = existing.counterparty || "";
    form.elements.status.value = existing.status || "planned";
    form.elements.direction.value = existing.direction || "inbound";
    form.elements.tank_id.value = existing.tank_id;
    form.elements.target_tank_id.value = existing.target_tank_id || "";
    form.elements.corridor_id.value = existing.corridor_id;
    form.elements.volume_bbl.value = existing.volume_bbl;
    form.elements.grade.value = existing.grade || "VLSFO";
    form.elements.h2s_vapor_ppm.value = existing.h2s_vapor_ppm ?? 0;
    form.elements.railcar_count.value = existing.railcar_count ?? 0;
    form.elements.tender_iso.value = (existing.tender_iso || "").slice(0, 16);
    form.elements.planned_start_iso.value = (existing.planned_start_iso || "").slice(0, 16);
    form.elements.est_pump_hrs.value = existing.est_pump_hrs ?? "";
    form.elements.est_verify_hrs.value = existing.est_verify_hrs ?? "";
    form.elements.est_strip_hrs.value = existing.est_strip_hrs ?? "";
    form.elements.predecessor_id.value = existing.predecessor_id || "";
    form.elements.backload_first.checked = Boolean(existing.backload_first);
    form.elements.multi_grade.checked = Boolean(existing.multi_grade);
    form.elements.notes.value = existing.notes || "";
    delBtn.classList.remove("hidden");
    delBtn.onclick = async () => {
      await apiPost("/api/movements/delete", { id: existing.id });
      modal.classList.add("hidden");
    };
  } else {
    document.getElementById("moveModalTitle").textContent = "Schedule New BOSTCO Movement";
    form.elements.id.value = "";
    form.elements.tender_iso.value = "2026-12-03T08:00";
    form.elements.planned_start_iso.value = "2026-12-03T10:00";
    delBtn.classList.add("hidden");
  }

  modal.classList.remove("hidden");
}

function wireDropzone(labelId, inputId, endpoint, feedbackId) {
  const label = document.getElementById(labelId);
  const input = document.getElementById(inputId);
  const fb = document.getElementById(feedbackId);

  async function handleFile(file) {
    if (!file) return;
    fb.innerHTML = `<span class="tone-info">Importing ${escapeHtml(file.name)}...</span>`;
    const text = await file.text();
    const res = await apiPost(endpoint, { filename: file.name, csv_text: text });
    if (res && res.import_result) {
      const r = res.import_result;
      fb.innerHTML = `<span class="tone-success">Imported <strong>${escapeHtml(r.filename)}</strong>: +${r.rows_inserted} new rows inserted, ${r.rows_skipped} duplicates skipped (${escapeHtml(r.date_min)} → ${escapeHtml(r.date_max)}).</span>`;
    }
  }

  input.addEventListener("change", () => handleFile(input.files[0]));
  label.addEventListener("dragover", (e) => {
    e.preventDefault();
    label.classList.add("dragover");
  });
  label.addEventListener("dragleave", () => label.classList.remove("dragover"));
  label.addEventListener("drop", (e) => {
    e.preventDefault();
    label.classList.remove("dragover");
    if (e.dataTransfer.files.length > 0) handleFile(e.dataTransfer.files[0]);
  });
}

function initEvents() {
  // Tabs
  document.querySelectorAll(".tabbar .tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tabbar .tab").forEach((t) => t.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      tab.classList.add("active");
      document.getElementById(`tab-${tab.dataset.tab}`).classList.add("active");
    });
  });

  document.getElementById("btnQuickAdd").addEventListener("click", () => openMoveModal(null));
  document.getElementById("btnAddMoveInline").addEventListener("click", () => openMoveModal(null));
  document.getElementById("btnOpenImport").addEventListener("click", () => {
    document.querySelector('.tabbar .tab[data-tab="import"]').click();
  });

  document.getElementById("btnCloseModal").addEventListener("click", () => document.getElementById("moveModal").classList.add("hidden"));
  document.getElementById("btnCancelModal").addEventListener("click", () => document.getElementById("moveModal").classList.add("hidden"));

  document.getElementById("moveForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target.elements;
    const payload = {
      id: f.id.value || null,
      conveyance_name: f.conveyance_name.value,
      counterparty: f.counterparty.value,
      status: f.status.value,
      direction: f.direction.value,
      tank_id: f.tank_id.value,
      target_tank_id: f.target_tank_id.value,
      corridor_id: f.corridor_id.value,
      volume_bbl: Number(f.volume_bbl.value || 0),
      grade: f.grade.value,
      h2s_vapor_ppm: Number(f.h2s_vapor_ppm.value || 0),
      railcar_count: Number(f.railcar_count.value || 0),
      tender_iso: f.tender_iso.value,
      planned_start_iso: f.planned_start_iso.value,
      est_pump_hrs: f.est_pump_hrs.value,
      est_verify_hrs: f.est_verify_hrs.value,
      est_strip_hrs: f.est_strip_hrs.value,
      predecessor_id: f.predecessor_id.value,
      backload_first: f.backload_first.checked,
      multi_grade: f.multi_grade.checked,
      notes: f.notes.value,
    };
    const res = await apiPost("/api/movements", payload);
    if (res) document.getElementById("moveModal").classList.add("hidden");
  });

  document.getElementById("incidentForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target.elements;
    const res = await apiPost("/api/incidents", {
      date_window: f.date_window.value,
      movement_title: f.movement_title.value,
      wait_days: f.wait_days.value,
      tanks_involved: f.tanks_involved.value,
      corridor_id: f.corridor_id.value,
      matched_orders: f.matched_orders.value,
      primary_cause: f.primary_cause.value,
      summary: f.summary.value,
    });
    if (res) e.target.reset();
  });

  ["filterOrderMonth", "filterOrderCorridor", "filterOrderFlag"].forEach((id) => {
    document.getElementById(id).addEventListener("change", renderOrdersExplorer);
  });
  document.getElementById("searchOrdersInput").addEventListener("input", renderOrdersExplorer);

  wireDropzone("dropLineSegments", "fileLineSegments", "/api/import/line-segments", "lineImportResult");
  wireDropzone("dropNominations", "fileNominations", "/api/import/nominations", "nomImportResult");
}

initEvents();
apiGetState();
