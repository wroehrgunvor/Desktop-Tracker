import { get, post, upload, CLIENT } from './api.js';
import { initBus, onBus } from './bus.js';
import { state, loadMeta, refreshBoard, on } from './state.js';
import { toast, isTyping, fmtDateTime } from './util.js';
import { initBoard, boardKey, focusSearch, scrollToToday, showOnBoard, filterToDate, addMovement, boardContext, restoreBoard } from './board.js';
import { clearSelection, selection } from './cells.js';
import { initDrawer, openDrawer, closeDrawer, isDrawerOpen, drawerContext, summarizeUpload } from './drawer.js';
import { initMonthEnd, openMonthEndDrawer, monthEndDraft } from './monthend.js';
import { readUploaded, readDocument, wireAreaDrop } from './intake.js';
import { initProjection, showProjection, projectionKey, checkTermParcel } from './projection.js';
import { closeTank, openTank, openTankId, openTankContext } from './tankdetail.js';
import { initTerms, showTerms, focusTerm, termsContext, restoreTerms } from './terms.js';
import { initCoas, showCoas, focusCoaTracker, coaContext, restoreCoas } from './coas.js';
import { initAdjust, openAdjustModal } from './adjust.js';
import { initCharybdis, showCharybdis, openOrRouteCharybdis, isCharybdisPopout, exportCharybdisXlsx } from './charybdis.js';
import {
  initTerminal, showTerminal, openOrRouteTerminal, isTerminalPopout, terminalContext, restoreTerminal,
  exportTerminalXlsx, uploadLineSegmentCsvFiles, isBostcoDockSchedulerText, importDockSchedulerText,
} from './terminal.js';
import { settingsModal, helpModal, closeTopModal } from './modals.js';
import { startSession, startLive, isRemote, downloadSnapshot } from './share.js';

const VIEWS = ['board', 'tanks', 'terms', 'coas', 'charybdis', 'terminal'];
const names = { board: 'Operations Board', tanks: 'Tank Projection', terms: 'Term Contracts', coas: 'COAs', charybdis: 'Charybdis', terminal: 'Terminal' };
const trail = [];
let routeRevision = 0;
function updateBack() {
  const prev = trail.at(-1);
  document.getElementById('route-bar').classList.toggle('hidden', !prev);
  if (prev) document.getElementById('route-back').textContent = `← Back to ${prev.month || (prev.id ? 'movement' : names[prev.view])}`;
}
function handoff(view, skipLoad = false) {
  const holder = document.getElementById(`view-${state.view}`);
  const scrolls = [holder, ...holder.querySelectorAll('*')].filter(e => e.scrollTop || e.scrollLeft)
    .map(e => {
      const selector = e === holder ? null : e.tagName + [...e.classList].map(c => `.${CSS.escape(c)}`).join('');
      return { e, selector, index: selector ? [...holder.querySelectorAll(selector)].indexOf(e) : 0,
        y: e.scrollTop, x: e.scrollLeft };
    });
  trail.push({ view: state.view, id: state.drawerId, month: state.drawerMonth, scrolls,
    draft: state.drawerMonth ? monthEndDraft() : null,
    drawer: state.drawerId ? drawerContext() : null,
    board: state.view === 'board' ? boardContext() : null,
    term: state.view === 'terms' ? termsContext() : null, coa: state.view === 'coas' ? coaContext() : null,
    terminal: state.view === 'terminal' ? terminalContext() : null,
    tank: state.view === 'tanks' ? openTankId() : null, tankContext: state.view === 'tanks' ? openTankContext() : null,
    top: document.querySelector('#drawer .drawer-body')?.scrollTop || 0 });
  setView(view, true, skipLoad);
}
async function back() {
  const prev = trail.pop();
  if (!prev) return;
  // Views stay mounted; returning doesn't reset their filters, selection or scroll.
  setView(prev.view, true, true);
  const revision = routeRevision;
  if (prev.board && JSON.stringify(prev.board) !== JSON.stringify(boardContext())) restoreBoard(prev.board);
  if (prev.term && JSON.stringify(prev.term) !== JSON.stringify(termsContext())) await restoreTerms(prev.term);
  if (prev.coa && JSON.stringify(prev.coa) !== JSON.stringify(coaContext())) await restoreCoas(prev.coa);
  if (prev.terminal && JSON.stringify(prev.terminal) !== JSON.stringify(terminalContext())) await restoreTerminal(prev.terminal);
  if (prev.view === 'tanks') {
    if (!prev.tank) closeTank();
    else if (openTankId() !== prev.tank || JSON.stringify(prev.tankContext) !== JSON.stringify(openTankContext()))
      await openTank(prev.tank, prev.tankContext);
  }
  if (revision !== routeRevision) return;
  if (prev.id) await openDrawer(prev.id, null, prev.drawer);
  if (prev.month) await openMonthEndDrawer(prev.month, prev.draft);
  if (revision !== routeRevision) return;
  const body = document.querySelector('#drawer .drawer-body');
  if (body) body.scrollTop = prev.top;
  const holder = document.getElementById(`view-${prev.view}`);
  prev.scrolls.forEach(({ e, selector, index, y, x }) => {
    const node = e.isConnected ? e : selector && holder.querySelectorAll(selector)[index];
    if (node) { node.scrollTop = y; node.scrollLeft = x; }
  });
}

function setView(view, nested = false, skipLoad = false) {
  routeRevision++;
  if (!nested) trail.length = 0;
  updateBack();
  closeDrawer();
  state.view = view;
  for (const v of VIEWS) {
    document.getElementById(`view-${v}`).classList.toggle('active', v === view);
  }
  for (const b of document.querySelectorAll('#tabs button')) {
    const current = b.dataset.view === view;
    b.classList.toggle('active', current);
    if (current) {
      b.setAttribute('aria-current', 'page');
      if (b.parentElement.scrollWidth > b.parentElement.clientWidth) b.scrollIntoView({ inline: 'nearest', block: 'nearest' });
    } else b.removeAttribute('aria-current');
  }
  const expBtn = document.getElementById('btn-export');
  if (expBtn) {
    const inChy = isCharybdisPopout() || view === 'charybdis';
    const inTerm = isTerminalPopout() || view === 'terminal';
    const label = inChy ? 'Export Blend .xlsx' : inTerm ? 'Export Delay .xlsx' : 'Export .xlsx';
    expBtn.querySelector('span').textContent = label;
    expBtn.setAttribute('aria-label', label);
    expBtn.title = inChy
      ? 'Download an Excel Blend Sheet (.xlsx) for this Charybdis blend'
      : inTerm
        ? 'Download an unlocked Delay, Milestone, Portal Audit & Throughput Evidence workbook (.xlsx)'
        : 'Write the read-only Excel snapshot for the team';
  }
  if (skipLoad) return;
  if (view === 'tanks') showProjection();
  if (view === 'terms') showTerms();
  if (view === 'coas') showCoas();
  if (view === 'charybdis') showCharybdis();
  if (view === 'terminal') showTerminal();
}

// ---------------------------------------------------------------- backup status (the button that also backs up)

async function refreshBackup() {
  const btn = document.getElementById('btn-backup');
  const pill = document.getElementById('backup-pill');
  try {
    const s = await get('/backup/status');
    const serverMode = !!(s.server_mode || state.session.server_mode);
    let cls = 'ok';
    let text;
    if (s.last_error) { cls = 'danger'; text = '✕ Backup failed'; }
    else if (s.dirty) { cls = 'warn'; text = s.auto_due_in_s > 0 ? `● Unsaved · ${s.auto_due_in_s}s` : '● Backing up…'; }
    else if (s.last_success_at) {
      const stamp = fmtDateTime(s.last_success_at);
      const sameDay = state.meta?.today && s.last_success_at.slice(0, 10) === state.meta.today;
      text = `✓ Saved ${sameDay ? stamp.slice(-5) : stamp.split(' ')[0]}`;
    } else { cls = ''; text = 'Not backed up'; }
    if (!serverMode && !s.cloud_in_onedrive && !s.last_error) { cls = 'warn'; text += ' · local'; }
    btn.className = `sync-btn ${cls}`;
    pill.textContent = text;
    btn.title = [
      serverMode ? 'Click to save a backup snapshot now (Ctrl+S)' : 'Click to back up to OneDrive now (Ctrl+S)',
      `${serverMode ? 'Storage root' : 'Cloud root'}: ${s.cloud_root}`,
      s.last_success_at ? `Last success: ${fmtDateTime(s.last_success_at)} (${s.last_reason})` : null,
      s.last_error ? `Error: ${s.last_error}` : null,
      s.last_export_error ? `Excel snapshot: ${s.last_export_error}` : null,
    ].filter(Boolean).join('\n');
  } catch {
    btn.className = 'sync-btn danger';
    pill.textContent = 'Server offline';
  }
}

async function backupNow() {
  const btn = document.getElementById('btn-backup');
  btn.disabled = true;
  try {
    const s = await post('/backup/now');
    const where = (s.server_mode || state.session.server_mode) ? 'Backup snapshot saved' : 'Backed up to OneDrive';
    toast(`${where}${s.last_export_error ? ' (Excel snapshot skipped: ' + s.last_export_error + ')' : ''}`,
      { kind: s.last_export_error ? 'warn' : '' });
  } catch (err) {
    toast(err.message, { kind: 'error', timeout: 9000 });
  } finally {
    btn.disabled = false;
    refreshBackup();
  }
}

async function exportNow() {
  if (isCharybdisPopout() || state.view === 'charybdis') {
    try {
      await exportCharybdisXlsx();
    } catch (err) {
      toast(err.message, { kind: 'error', timeout: 9000 });
    }
    return;
  }
  if (isTerminalPopout() || state.view === 'terminal') {
    try {
      await exportTerminalXlsx();
    } catch (err) {
      toast(err.message, { kind: 'error', timeout: 9000 });
    }
    return;
  }
  if (isRemote()) {
    // On another PC the snapshot comes to this browser as a download (the host's copy is refreshed too).
    try { await downloadSnapshot(); } catch (err) { toast(err.message, { kind: 'error', timeout: 9000 }); }
    return;
  }
  try {
    const r = await post('/export');
    toast(`Snapshot written: ${r.path}`, { action: { label: 'Open', run: () => post('/export/open').catch((e) => toast(e.message, { kind: 'error' })) }, timeout: 8000 });
  } catch (err) {
    toast(err.message, { kind: 'error', timeout: 9000 });
  }
}

// ---------------------------------------------------------------- reading emails and PDFs

/** Files dropped on the board or picked with "Read email / PDF / CSV…": file them, then read what they say. */
async function readFiles(files) {
  if (document.querySelector('.modal-backdrop')) return;
  const csvFiles = files.filter((f) => /\.csv$/i.test(f.name || ''));
  const nonCsv = files.filter((f) => !/\.csv$/i.test(f.name || ''));
  if (csvFiles.length) {
    await uploadLineSegmentCsvFiles(csvFiles, { switchToTab: state.view === 'terminal', setView });
  }
  const docFiles = [];
  for (const f of nonCsv) {
    if (/\.(txt|tsv)$/i.test(f.name || '')) {
      try {
        const txt = await f.text();
        if (isBostcoDockSchedulerText(txt)) {
          await importDockSchedulerText(txt, { switchToTab: state.view === 'terminal', setView });
          continue;
        }
      } catch (err) {
        toast(err.message, { kind: 'error' });
        continue;
      }
    }
    docFiles.push(f);
  }
  if (!docFiles.length) return;
  try {
    const r = await upload(docFiles);
    await refreshBoard();
    const reviewed = await readUploaded(r.results, { quiet: false });
    const rest = r.results.length - reviewed;
    if (rest > 0) {
      const waiting = r.results.some((x) => x.status === 'added');
      toast(reviewed
        ? `${rest} other file${rest > 1 ? 's' : ''}: ${summarizeUpload(r.results)}`
        : `${summarizeUpload(r.results)} — nothing to read into the schedule${waiting ? '; saved as an unassigned document' : ''}`,
      { kind: reviewed ? '' : 'warn', timeout: 7000 });
    }
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

// ---------------------------------------------------------------- keyboard

function newRow() {
  setView('board');
  addMovement();
}

function onKey(e) {
  if (e.key === 'Escape') {
    if (closeTopModal()) { e.preventDefault(); return; }
    if (isDrawerOpen()) { closeDrawer(); e.preventDefault(); return; }
    if (trail.length) { back(); e.preventDefault(); return; }
    if (isTyping(e)) { e.target.blur(); return; }
    if (state.view === 'tanks' && projectionKey(e)) { e.preventDefault(); return; } // one tank -> all tanks
    if (state.view === 'board' && selection()) clearSelection(); // back to the app shortcuts
    return;
  }
  if (e.ctrlKey && e.key.toLowerCase() === 's') { e.preventDefault(); document.activeElement?.blur(); backupNow(); return; }
  if (isTyping(e) || document.querySelector('.modal-backdrop')) return;
  // The schedule gets the key first: arrows, Enter, typing into the cell under the cursor, Ctrl+Z.
  // Enter and Space on a focused button still press that button.
  const onButton = (e.key === 'Enter' || e.key === ' ') && e.target.closest?.('button, a, summary');
  if (state.view === 'board' && !isDrawerOpen() && !onButton && boardKey(e)) { e.preventDefault(); return; }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === '?') { e.preventDefault(); helpModal(); return; }
  if (e.key === 'c' || e.key === 'C') { e.preventDefault(); openAdjustModal(); return; }
  if (isCharybdisPopout() || isTerminalPopout()) return;
  if (e.key === '1') return setView('board');
  if (e.key === '2') return setView('tanks');
  if (e.key === '3') return setView('terms');
  if (e.key === '4') return setView('coas');
  if (e.key === '5') return setView('charybdis');
  if (e.key === '6') return setView('terminal');
  if (e.key === 'n' || e.key === 'N') { e.preventDefault(); newRow(); return; }
  if (state.view === 'board') {
    if (e.key === '/') { e.preventDefault(); focusSearch(); return; }
    if (e.key === 't') { scrollToToday(); return; }
  }
}

// ---------------------------------------------------------------- boot

async function boot() {
  try {
    await startSession(); // on another PC this waits at the sign-in screen
    await loadMeta();
  } catch (err) {
    document.body.innerHTML = `<div class="empty">Cannot reach the Scylla server: ${err.message}</div>`;
    return;
  }
  const chyPop = isCharybdisPopout();
  const termPop = isTerminalPopout();
  const popout = chyPop || termPop;
  if (chyPop) document.body.classList.add('charybdis-popout');
  if (termPop) document.body.classList.add('terminal-popout');
  initBus(CLIENT, chyPop ? 'charybdis' : termPop ? 'terminal' : 'main');

  initBoard();
  initDrawer();
  initMonthEnd();
  initProjection();
  initTerms();
  initCoas();
  initAdjust();
  initCharybdis();
  initTerminal();

  onBus('mutated', ({ path }) => {
    if (path?.startsWith('/tanks') || path?.startsWith('/lists')) loadMeta().catch(() => {});
    if (!document.querySelector('.cell-editing')) refreshBoard().catch(() => {});
  });
  onBus('open-movement-main', ({ movementId, target }) => {
    if (!popout && movementId) {
      window.focus();
      openDrawer(movementId, target);
    }
  });
  onBus('open-adjust-main', (payload) => {
    if (!popout && payload) {
      window.focus();
      openAdjustModal(payload);
    }
  });

  document.getElementById('tabs').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-view]');
    if (b) setView(b.dataset.view);
  });
  document.getElementById('btn-new').onclick = (e) => { e.currentTarget.blur(); newRow(); };
  document.getElementById('btn-calc').onclick = (e) => { e.currentTarget.blur(); openAdjustModal(); };
  document.getElementById('btn-backup').onclick = backupNow;
  document.getElementById('btn-export').onclick = exportNow;
  document.getElementById('btn-settings').onclick = () => settingsModal().catch((e) => toast(e.message, { kind: 'error' }));
  document.getElementById('btn-help').onclick = helpModal;
  document.getElementById('route-back').onclick = back;
  const picker = document.getElementById('read-files');
  document.getElementById('btn-read').onclick = () => picker.click();
  picker.onchange = () => { const files = [...picker.files]; picker.value = ''; if (files.length) readFiles(files); };
  wireAreaDrop(document.querySelector('main'), (files) => {
    if (state.view === 'charybdis') return; // Charybdis handles its own spot COA drops
    readFiles(files);
  });
  document.addEventListener('keydown', onKey);
  document.addEventListener('paste', (e) => {
    if (isTyping(e) || document.querySelector('.modal-backdrop')) return;
    const clipText = e.clipboardData?.getData('text/plain') || '';
    if (!isBostcoDockSchedulerText(clipText)) return;
    e.preventDefault();
    importDockSchedulerText(clipText, { switchToTab: state.view === 'terminal', setView })
      .catch((err) => toast(err.message, { kind: 'error' }));
  });
  document.addEventListener('open-movement', ({ detail }) => {
    const id = typeof detail === 'object' ? detail?.movementId ?? detail?.id : detail;
    if (id) openDrawer(id, detail?.target);
  });
  document.addEventListener('open-month-end', (e) => openMonthEndDrawer(e.detail));
  document.addEventListener('open-projection', ({ detail }) => {
    if (!detail?.tankId) return;
    handoff('tanks', true);
    openTank(detail.tankId, detail);
  });
  document.addEventListener('open-term', (e) => { handoff('terms', true); focusTerm(e.detail); });
  document.addEventListener('check-term-parcel', (e) => { handoff('tanks', true); checkTermParcel(e.detail); });
  document.addEventListener('open-adjust', (e) => openAdjustModal(e.detail));
  document.addEventListener('open-coa-tracker', (e) => { handoff('coas', true); focusCoaTracker(e.detail); });
  document.addEventListener('open-charybdis', (e) => openOrRouteCharybdis(e.detail, handoff));
  document.addEventListener('open-terminal', (e) => openOrRouteTerminal(e.detail, handoff));
  document.addEventListener('show-date', (e) => { handoff('board'); filterToDate(e.detail); });
  // Dropping a file outside a dropzone must not navigate the app window away.
  window.addEventListener('dragover', (e) => e.preventDefault());
  window.addEventListener('drop', (e) => e.preventDefault());

  on('board', (b) => {
    const tc = document.getElementById('terminal-alert-count');
    if (tc) {
      const alertCnt = typeof b.terminal_alerts_count === 'number'
        ? b.terminal_alerts_count
        : (b.movements || []).reduce(
            (n, m) => n + (m.warnings || []).filter((w) => w.code === 'bostco_lockout' || w.code === 'bostco_tsa').length,
            0,
          );
      tc.textContent = alertCnt ? String(alertCnt) : '';
    }
    refreshBackup();
  });

  await refreshBoard();
  scrollToToday();
  // If the window is still settling to its final size just after launch, keep today in view.
  const bootedAt = performance.now();
  window.addEventListener('resize', () => {
    if (performance.now() - bootedAt < 4000 && state.view === 'board' && !isDrawerOpen()) scrollToToday();
  });
  const deep = location.hash.slice(1);
  if (chyPop) setView('charybdis');
  else if (termPop) setView('terminal');
  else if (deep === 'adjust') openAdjustModal();
  else if (VIEWS.includes(deep)) setView(deep);
  else if (/^m\d+$/.test(deep)) { const id = Number(deep.slice(1)); showOnBoard(id); openDrawer(id); }
  else if (/^read\d+$/.test(deep)) readDocument(Number(deep.slice(4)));
  else if (deep === 'help') helpModal();
  refreshBackup();
  setInterval(refreshBackup, 5000);
  startLive(); // while Scylla is shared: the other person's changes, and who is online
  if (!isRemote()) {
    // Tells the launcher this PC's window is still open (and whether a detached pop-out is live).
    const hbPath = popout ? '/heartbeat?popout=1' : '/heartbeat';
    setInterval(() => post(hbPath).catch(() => {}), 15000);
    post(hbPath).catch(() => {});
    window.addEventListener('pagehide', () => {
      if (navigator.sendBeacon) navigator.sendBeacon(`/api/heartbeat/bye?client=${encodeURIComponent(CLIENT)}`, CLIENT);
    });
  }
  setInterval(() => { if (document.visibilityState === 'visible' && !document.querySelector('.modal-backdrop') && !isDrawerOpen()) refreshBoard().catch(() => {}); }, 60000);
}

boot();
