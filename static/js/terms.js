// Dedicated Term Contracts tab: contracts identified by Counterparty & Grade first, Active & Upcoming shown by
// default (past/archived hidden), unified monthly volume & overrides, month-to-month balance rollover, deal-to-deal
// volume shifts, movement splitting across deals/months, and pre-filled lifting scheduling.
import { get, post, put, del, upload } from './api.js';
import { readDocument } from './intake.js';
import { state, on, refreshBoard } from './state.js';
import { h, setChildren, fmtNum, fmtQty, fmtDate, options, toast, stageName, parseNumber, parseISO, addDays } from './util.js';
import { coverage, currentCoverage } from './term_coverage.js';
import { bucket, meter, monthGrid, portfolio, statusText } from './term_book.js';
import { openModal, confirmDialog } from './modals.js';
import { slug, typeChip, gradeWord, incotermTip, isAdded } from './colorkey.js';

const root = () => document.getElementById('view-terms');
let els = null;
let termsData = [];
let month = null;          // YYYY-MM; null = current month
let filter = 'current';    // current (active + upcoming) | active | past (past + archived)
let query = '';
const book = { side: '', status: '', mode: 'contracts', sort: 'name' };
let requestId = 0, loadedMonth = null;
const expanded = new Set();
const liftScope = new Map(); // term_stem -> 'all' | 'month'

const today = () => state.board?.today || state.meta?.today || new Date().toISOString().slice(0, 10);
export const shownTermMonth = () => month || today().slice(0, 7);
const monthName = (m) => parseISO(`${m}-01`).toLocaleString('en-US', { month: 'short', year: 'numeric' });
const shortMonthName = (m) => parseISO(`${m}-01`).toLocaleString('en-US', { month: 'short', year: '2-digit' });

function shiftMonthStr(ym, delta) {
  const d = parseISO(`${ym}-01`);
  d.setMonth(d.getMonth() + delta);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
}

const termTitle = (t) => t?.title || [t?.counterparty, t?.grade].filter(Boolean).join(' · ') || t?.display_stem || t?.term_stem || 'Term contract';
const openMovement = (movementId, dealId) => document.dispatchEvent(new CustomEvent('open-movement', {
  detail: { movementId, target: dealId ? { key: 'term', dealId } : null },
}));
export const termsContext = () => ({ month, filter, query, book: { ...book }, expanded: [...expanded], scope: [...liftScope] });
export async function restoreTerms(ctx) {
  month = ctx.month; filter = ctx.filter; query = ctx.query;
  Object.assign(book, ctx.book);
  expanded.clear(); ctx.expanded.forEach(x => expanded.add(x));
  liftScope.clear(); ctx.scope.forEach(([k,v]) => liftScope.set(k,v));
  await showTerms();
}

function closeAllMenus() {
  for (const d of document.querySelectorAll('details.tc-more[open]')) d.removeAttribute('open');
}

export function initTerms() {
  els = {
    bar: h('div', { class: 'terms-bar' }),
    totals: h('div', { class: 'tc-totals' }),
    tools: h('div', { class: 'tc-tools' }),
    panel: h('div', { class: 'panel terms-panel' }),
  };
  root().append(els.bar, els.totals, els.tools, els.panel);
  on('board', () => { if (state.view === 'terms') showTerms(true); });
  document.addEventListener('click', () => closeAllMenus());
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeAllMenus(); });
}

export async function focusTerm(detail = {}) {
  if (detail?.month) month = detail.month;
  if (!await showTerms()) return;
  if (detail?.stem) {
    query = '';
    Object.assign(book, { side: '', status: '', mode: 'contracts' });
    expanded.add(detail.stem);
    const found = termsData.find((t) => t.term_stem === detail.stem);
    filter = ['past', 'archived'].includes(found?.period_status) ? 'past' : 'current';
    liftScope.set(detail.stem, detail.dealId && found?.liftings.some(l => l.deal_id === detail.dealId &&
      l.effective_month !== shownTermMonth()) ? 'all' : 'month');
    render();
    const row = (detail.dealId && root().querySelector(`tr[data-lifting="${Number(detail.dealId)}"]`))
      || root().querySelector(`tr[data-stem="${CSS.escape(detail.stem)}"]`);
    row?.scrollIntoView({ block: 'center' });
  }
}

export async function showTerms(background = false) {
  const seq = ++requestId, m = shownTermMonth();
  const changed = loadedMonth !== m;
  if (changed) {
    root().setAttribute('aria-busy', 'true');
    els.panel.inert = els.tools.inert = els.totals.inert = true;
  }
  try {
    const data = await get(`/terms?month=${encodeURIComponent(m)}&include_archived=true`);
    if (seq !== requestId) return false;
    // A live board update shouldn't discard an unfinished inline quantity.
    const editor = document.activeElement;
    if (!changed && background && editor?.matches('.terms-panel input, .terms-panel select')) {
      editor.addEventListener('blur', () => {
        if (seq === requestId && state.view === 'terms') showTerms(true);
      }, { once: true });
      return false;
    }
    loadedMonth = m;
    termsData = data;
    if (changed || !editor?.matches('.terms-search')) render();
    else { renderPortfolio(m); renderTable(); }
    if (changed) els.panel.querySelector('.scroll').scrollTop = 0;
    return true;
  } catch (err) {
    if (seq !== requestId) return false;
    month = loadedMonth;
    toast(err.message, { kind: 'error' });
    if (loadedMonth && changed) renderBar();
    if (!loadedMonth) setChildren(els.panel, h('div', { class: 'empty' }, 'Contracts unavailable. ',
      h('button', { class: 'linkbtn', onclick: () => showTerms() }, 'Retry')));
    return false;
  } finally {
    if (seq === requestId) {
      root().removeAttribute('aria-busy');
      els.panel.inert = els.tools.inert = els.totals.inert = false;
    }
  }
}

function stepMonth(n) {
  month = shiftMonthStr(shownTermMonth(), n);
  showTerms();
}

function jumpToMonth(ym, stemToKeep = null) {
  if (stemToKeep) return focusTerm({ month: ym, stem: stemToKeep });
  month = ym;
  showTerms();
}

function nearbyMonths(centerMonth, extra = []) {
  const base = parseISO(`${centerMonth}-01`);
  const seen = new Set();
  const out = [];
  for (let i = -5; i <= 5; i += 1) {
    const d = new Date(base.getFullYear(), base.getMonth() + i, 1);
    const m = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
    seen.add(m);
    out.push(m);
  }
  for (const m of extra) {
    if (m && !seen.has(m)) { seen.add(m); out.push(m); }
  }
  return out.sort();
}

/** [1,2,3,5] -> "1–3, 5" */
function ranges(nums) {
  const out = [];
  let start = null, prev = null;
  for (const n of [...nums, null]) {
    if (n !== null && prev !== null && n === prev + 1) { prev = n; continue; }
    if (start !== null) out.push(start === prev ? `${start}` : `${start}–${prev}`);
    start = prev = n;
  }
  return out.join(', ');
}

function matchesSearch(t, q) {
  if (!q) return true;
  const hay = [
    t.counterparty, t.grade, t.side, t.incoterm, t.display_stem, t.notes, t.month_detail.notes,
    ...t.liftings.flatMap(l => [l.trade_number, l.move_code, l.description, l.transport, l.notes]),
  ].join(' ').toLowerCase();
  return q.split(/\s+/).every((w) => hay.includes(w));
}

function visibleTerms() {
  const q = query.trim().toLowerCase();
  return termsData.filter((t) => {
    const st = t.period_status;
    if (filter === 'current') {
      if (st !== 'active' && st !== 'upcoming') return false;
    } else if (filter === 'active') {
      if (st !== 'active') return false;
    } else if (filter === 'past') {
      if (st !== 'past' && st !== 'archived') return false;
    }
    return (!book.side || t.side === book.side) && matchesSearch(t, q);
  });
}

function knownCounterparties() {
  const s = new Set(state.board?.counterparties || []);
  for (const t of termsData) if (t.counterparty) s.add(t.counterparty);
  for (const m of state.board?.movements || []) {
    for (const d of m.deals || []) if (d.counterparty) s.add(d.counterparty);
  }
  return [...s].sort((a, b) => a.localeCompare(b));
}

function bblToUnitQty(bbl, unit, grade) {
  if (bbl == null) return null;
  if (unit === 'BBL') return Math.round(bbl);
  if (unit === 'KB') return Math.round((bbl / 1000) * 100) / 100;
  if (unit === 'CARS') return Math.max(1, Math.round(bbl / 550));
  const factor = grade === 'HSFO' ? 6.3473 : 6.7482;
  return Math.round((bbl / factor) * 10) / 10;
}

// ---------------------------------------------------------------- rendering

function render() {
  renderBar();
  renderTable();
}

function renderPortfolio(m) {
  setChildren(els.totals, portfolio(termsData, monthName(m), book, (side, status) => {
    const clear = side === book.side && status === book.status;
    filter = clear ? 'current' : 'active'; query = '';
    Object.assign(book, { side: clear ? '' : side, status: clear ? '' : status, mode: 'contracts' });
    render();
  }));
}

function renderBar() {
  const m = shownTermMonth();
  const curMonth = today().slice(0, 7);
  const activeList = termsData.filter((t) => t.period_status === 'active');
  const upcomingList = termsData.filter((t) => t.period_status === 'upcoming');
  const pastList = termsData.filter((t) => t.period_status === 'past' || t.period_status === 'archived');
  renderPortfolio(m);
  const searchInput = h('input', {
    type: 'search',
    class: 'terms-search', 'aria-label': 'Search contracts and liftings',
    placeholder: 'Counterparty, grade, trade, vessel…',
    value: query,
    oninput: (e) => { query = e.target.value; renderTable(); },
  });

  setChildren(els.bar,
    h('span', { class: 'month-step' },
      h('button', { class: 'btn', title: 'Previous month', onclick: () => stepMonth(-1) }, '‹'),
      h('input', { type: 'month', value: m, 'aria-label': 'Quota month', onchange: e => {
        if (e.target.value) jumpToMonth(e.target.value); else e.target.value = m;
      } }),
      h('button', { class: 'btn', title: 'Next month', onclick: () => stepMonth(1) }, '›'),
      m !== curMonth ? h('button', { class: 'btn xs', onclick: () => { month = null; showTerms(); } }, 'This month') : null),
    h('div', { class: 'tc-views' }, [['contracts', 'Contracts'], ['matrix', '6 months']].map(([key, text]) =>
      h('button', { 'aria-pressed': String(book.mode === key), onclick: () => { book.mode = key; render(); } }, text))),
    h('select', { 'aria-label': 'Contract period', onchange: e => {
      filter = e.target.value; book.status = ''; render();
    } }, options([['current', `Active & upcoming (${activeList.length + upcomingList.length})`],
      ['active', `Active (${activeList.length})`], ['past', `Past & archived (${pastList.length})`],
      ['all', `All periods (${termsData.length})`]], filter)),
    h('select', { 'aria-label': 'Contract side', onchange: e => { book.side = e.target.value; render(); } },
      options([['', 'All sides'], ...[...new Set(['BUY', 'SELL', ...termsData.map(t => t.side)])].map(s => [s, s])], book.side)),
    searchInput,
    h('div', { class: 'right-actions' },
      h('button', {
        class: 'btn primary',
        title: 'Add a new term contract by Counterparty & Grade (Deal # optional)',
        onclick: () => termContractModal(null),
      }, '+ New Term Contract')));
}

function periodBadge(t) {
  const st = t.period_status;
  if (!t.start_month && !t.end_month) {
    if (st === 'upcoming' && t.liftings.length) {
      return h('span', { class: 'tc-period upcoming' }, `starts ${shortMonthName(t.liftings[0].effective_month)}`);
    }
    return null;
  }
  const txt = t.start_month && t.end_month
    ? (t.start_month === t.end_month ? shortMonthName(t.start_month) : `${shortMonthName(t.start_month)}–${shortMonthName(t.end_month)}`)
    : t.start_month ? `from ${shortMonthName(t.start_month)}` : `until ${shortMonthName(t.end_month)}`;
  const cls = st === 'upcoming' ? 'upcoming' : st === 'past' ? 'inactive' : '';
  return h('span', {
    class: `tc-period ${cls}`,
    title: st === 'upcoming' ? 'Upcoming term contract' : st === 'past' ? 'Ended before this month' : 'Contract period',
  }, txt);
}

function incoBadge(inco) {
  if (!inco) return null;
  const cls = isAdded('incoterms', inco) ? 'inco added' : `inco inco-${slug(inco)}`;
  return h('span', { class: cls, title: incotermTip(inco) || null }, inco);
}

function statusLeftCell(t) {
  const m = shownTermMonth();
  const mo = t.month;
  const md = t.month_detail;
  const st = t.period_status;
  const stop = (e) => e.stopPropagation();

  if (st === 'upcoming') {
    const startYm = t.start_month || t.liftings[0]?.effective_month;
    return h('td', { class: 'num left upcoming-cell', onclick: stop },
      h('div', { class: 'upcoming-status' },
        h('span', { class: 'pill upcoming-pill' }, startYm ? `Starts ${shortMonthName(startYm)}` : 'Upcoming'),
        startYm ? h('button', {
          class: 'btn xs',
          title: `View ${monthName(startYm)}`,
          onclick: () => jumpToMonth(startYm, t.term_stem),
        }, `${shortMonthName(startYm)} →`) : null));
  }

  if (st === 'past' && mo.monthly_bbl == null && !mo.liftings) {
    const endYm = t.end_month || (t.last_date ? t.last_date.slice(0, 7) : null);
    return h('td', { class: 'num left muted', onclick: stop },
      h('div', { class: 'upcoming-status' },
        h('span', {}, endYm ? `Ended ${shortMonthName(endYm)}` : 'Past'),
        endYm ? h('button', {
          class: 'btn xs',
          title: `View ${monthName(endYm)}`,
          onclick: () => jumpToMonth(endYm, t.term_stem),
        }, `${shortMonthName(endYm)} →`) : null));
  }

  const c = currentCoverage(t);
  const tipParts = [
    `${fmtNum(c.lifted)} lifted + ${fmtNum(c.scheduled)} scheduled = ${fmtNum(c.nominated)} nominated in ${monthName(m)}`,
    md.tolerance_bbl != null
      ? `±${t.tolerance_pct}% tolerance (±${fmtNum(md.tolerance_bbl)} bbl)${md.within_tolerance && !c.missing ? ' — within tolerance' : ''}`
      : null,
    md.actual_bbl ? `Shore actuals recorded so far: ${fmtNum(md.actual_bbl)} bbl` : null,
  ].filter(Boolean);

  return h('td', { class: `num left ${c.state}`, title: tipParts.join('\n') },
    statusText(c), meter(c));
}

async function saveBaseVolume(t, qtyEl, unitEl) {
  const qty = parseNumber(qtyEl.value);
  if (Number.isNaN(qty)) {
    toast(`${qtyEl.value} is not a number`, { kind: 'error' });
    qtyEl.value = t.monthly_qty ?? '';
    return;
  }
  if (qty == null && t.monthly_qty == null) return;
  try {
    await put(`/terms/${encodeURIComponent(t.term_stem)}`, { monthly_qty: qty, monthly_unit: unitEl.value });
    await refreshBoard();
    await showTerms();
  } catch (err) {
    toast(err.message, { kind: 'error' });
    qtyEl.value = t.monthly_qty ?? '';
  }
}

async function saveOverrideInline(t, m, qtyEl, unitEl) {
  const raw = qtyEl.value.trim();
  const md = t.month_detail;
  if (raw === '') {
    await resetMonthOverride(t, m);
    return;
  }
  const qty = parseNumber(raw);
  if (Number.isNaN(qty) || qty < 0) {
    toast(`Enter 0 or a positive volume for ${monthName(m)}`, { kind: 'error' });
    qtyEl.value = md.effective_qty ?? '';
    return;
  }
  try {
    await put(`/terms/${encodeURIComponent(t.term_stem)}/months/${m}`, {
      target_qty: qty,
      target_unit: unitEl.value,
      notes: md.notes,
    });
    await showTerms();
  } catch (err) {
    toast(err.message, { kind: 'error' });
    qtyEl.value = md.effective_qty ?? '';
  }
}

async function resetMonthOverride(t, m) {
  try {
    await put(`/terms/${encodeURIComponent(t.term_stem)}/months/${m}`, {
      target_qty: null,
      notes: t.month_detail.notes,
    });
    toast(`Reset ${monthName(m)} on ${termTitle(t)} to contract rate`);
    await showTerms();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

async function toggleArchive(t) {
  try {
    await put(`/terms/${encodeURIComponent(t.term_stem)}`, { archived: !t.archived });
    toast(t.archived ? `Restored ${termTitle(t)}` : `Archived ${termTitle(t)}`);
    await refreshBoard();
    await showTerms();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

async function removeContract(t) {
  const name = termTitle(t);
  const msg = t.lifting_count
    ? `Remove term contract "${name}"? Its ${t.lifting_count} lifting deal leg${t.lifting_count === 1 ? '' : 's'} will stay on the schedule, detached from Term Contracts. (Tip: use Archive if you only want to hide a finished contract.)`
    : `Delete term contract "${name}"?`;
  if (!(await confirmDialog(msg, { okLabel: 'Remove contract', danger: true }))) return;
  try {
    await del(`/terms/${encodeURIComponent(t.term_stem)}`);
    expanded.delete(t.term_stem);
    toast(`Removed ${name}`);
    await refreshBoard();
    await showTerms();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function volumeEditor(t) {
  const m = shownTermMonth();
  const md = t.month_detail;
  const st = t.period_status;
  const stop = (e) => e.stopPropagation();

  if (md.is_override) {
    const unitEl = h('select', { class: 'term-unit', title: `Unit for ${monthName(m)} target`, onclick: stop },
      options(state.meta.units.map((u) => [u, u.toLowerCase()]), md.effective_unit || t.monthly_unit || 'KB'));
    const qtyEl = h('input', {
      class: 'term-qty is-override',
      value: md.effective_qty ?? '',
      inputmode: 'decimal',
      onclick: stop,
      title: `Custom target for ${monthName(m)} only. Empty or click ↺ to revert to ${t.monthly_qty != null ? fmtQty(t.monthly_qty, t.monthly_unit) : 'contract default'}.`,
      onkeydown: (e) => {
        if (e.key === 'Enter') qtyEl.blur();
        if (e.key === 'Escape') qtyEl.value = md.effective_qty ?? '';
      },
    });
    qtyEl.addEventListener('change', () => saveOverrideInline(t, m, qtyEl, unitEl));
    unitEl.addEventListener('change', () => saveOverrideInline(t, m, qtyEl, unitEl));
    return h('div', { class: 'tc-vol-stack' },
        h('div', { class: 'tc-vol-box' },
          qtyEl,
          unitEl,
          h('button', {
            class: 'btn xs tc-reset-btn',
            title: `Clear ${monthName(m)} override and revert to ${t.monthly_qty != null ? fmtQty(t.monthly_qty, t.monthly_unit) + '/mo' : 'default'}`,
            onclick: () => resetMonthOverride(t, m),
          }, '↺')),
        h('span', { class: 'tc-ovr-hint' },
          `${shortMonthName(m)} only${t.monthly_qty != null ? ` · base ${fmtQty(t.monthly_qty, t.monthly_unit)}` : ''}`));
  }

  const baseUnit = h('select', { class: 'term-unit', title: 'Standard monthly volume unit', onclick: stop },
    options(state.meta.units.map((u) => [u, u.toLowerCase()]), t.monthly_unit || 'KB'));
  const baseQty = h('input', {
    class: 'term-qty',
    value: t.monthly_qty ?? '',
    placeholder: 'set',
    inputmode: 'decimal',
    onclick: stop,
    title: 'Standard monthly volume for this contract. Enter saves; empty clears.',
    onkeydown: (e) => {
      if (e.key === 'Enter') baseQty.blur();
      if (e.key === 'Escape') baseQty.value = t.monthly_qty ?? '';
    },
  });
  baseQty.addEventListener('change', () => saveBaseVolume(t, baseQty, baseUnit));
  baseUnit.addEventListener('change', () => saveBaseVolume(t, baseQty, baseUnit));

  return h('div', { class: 'tc-vol-box' },
      baseQty,
      baseUnit,
      st === 'active' ? h('button', {
        class: 'btn xs tc-adj-btn',
        title: `Adjust ${monthName(m)} target only (e.g. carryover, partial month, or 0 to skip) without changing other months`,
        onclick: () => adjustMonthModal(t, m),
      }, `${shortMonthName(m).split(' ')[0]} ±`) : h('span', { class: 'muted small' }, '/mo'));
}

function moreActionsMenu(t) {
  const m = shownTermMonth();
  const nextM = shiftMonthStr(m, 1);
  const canRoll = ['over', 'short'].includes(bucket(t));

  const menu = h('details', { class: 'tc-more' },
    h('summary', { class: 'btn xs', title: 'More contract actions' }, '⋯'),
    h('div', { class: 'tc-more-pop' },
      h('button', {
        type: 'button',
        onclick: () => { closeAllMenus(); termContractModal(t); },
      }, 'Edit contract details…'),
      h('button', {
        type: 'button',
        onclick: () => { closeAllMenus(); attachMovementModal(t); },
      }, '+ Link existing movement…'),
      t.period_status !== 'upcoming' ? h('button', {
        type: 'button',
        onclick: () => { closeAllMenus(); adjustMonthModal(t, m); },
      }, `Adjust ${monthName(m)} target / note…`) : null,
      canRoll ? h('button', {
        type: 'button',
        onclick: () => { closeAllMenus(); rollBalanceModal(t, m, nextM); },
      }, `↪ Roll ${shortMonthName(m)} balance to ${shortMonthName(nextM)}…`) : null,
      h('hr'),
      h('button', {
        type: 'button',
        onclick: () => { closeAllMenus(); toggleArchive(t); },
      }, t.archived ? 'Restore to active contracts' : 'Archive finished contract'),
      h('button', {
        type: 'button',
        class: 'danger-item',
        onclick: () => { closeAllMenus(); removeContract(t); },
      }, 'Remove contract…')));

  menu.addEventListener('click', (e) => {
    e.stopPropagation();
    for (const other of document.querySelectorAll('details.tc-more[open]')) {
      if (other !== menu) other.removeAttribute('open');
    }
  });
  menu.addEventListener('toggle', () => {
    if (menu.open) {
      const pane = els.panel.querySelector('.scroll').getBoundingClientRect();
      const rect = menu.getBoundingClientRect();
      const pop = menu.querySelector('.tc-more-pop');
      const above = rect.top - pane.top - 42, below = pane.bottom - rect.bottom - 6;
      menu.classList.toggle('above', below < pop.scrollHeight && above > below);
      pop.style.maxHeight = `${Math.max(80, above, below)}px`;
    }
  });
  return menu;
}

function contractRowPair(t) {
  const mo = t.month;
  const c = currentCoverage(t);
  const at = shownTermMonth();
  const lifts = t.liftings.filter(l => l.effective_month === at);
  const moved = l => ['Gauged', 'Actualized'].includes(l.stage);
  const next = lifts.filter(l => !moved(l))
    .sort((a, b) => a.move_date.localeCompare(b.move_date))[0];
  function volume(value, done) {
    const missing = lifts.some(l => moved(l) === done && l.bbl_equiv == null);
    return h('td', { class: 'num', title: missing ? 'Incomplete: one or more nominated quantities are missing' : null },
      missing ? h('span', { class: 'tc-incomplete' }, value ? `${fmtNum(value)} + ?` : 'Unknown') :
        mo.liftings ? fmtNum(value) : '—');
  }
  const open = expanded.has(t.term_stem);
  const st = t.period_status;
  const stop = (e) => e.stopPropagation();

  const subBits = [
    t.display_stem ? h('span', { class: 'mono', title: 'Deal / contract stem' }, `#${t.display_stem}`) : null,
    t.tolerance_pct != null ? h('span', { class: 'tc-tol' }, `±${t.tolerance_pct}% tol.`) : null,
    st === 'upcoming' && t.lifting_count > 0 ? h('span', {}, `${t.lifting_count} pre-scheduled`) : null,
    periodBadge(t),
    t.month_detail.notes ? h('span', { title: t.month_detail.notes }, 'Month note') : null,
  ].filter(Boolean);

  const toggle = () => {
    open ? expanded.delete(t.term_stem) : expanded.add(t.term_stem);
    renderTable();
    const row = els.panel.querySelector(`tr[data-stem="${CSS.escape(t.term_stem)}"]`);
    if (row && open === false) {
      const pane = els.panel.querySelector('.scroll');
      const bottom = row.nextElementSibling.getBoundingClientRect().bottom;
      const top = row.getBoundingClientRect().top - pane.getBoundingClientRect().top - 40;
      pane.scrollTop += Math.min(Math.max(0, top), Math.max(0, bottom - pane.getBoundingClientRect().bottom));
    }
  };
  const mainRow = h('tr', {
    class: `contract-row ${open ? 'open' : ''} st-${st}`,
    dataset: { stem: t.term_stem },
    onclick: toggle,
  },
    h('td', {},
      h('div', { class: 'tc-title' },
        h('button', { class: 'tc-cp', 'aria-expanded': String(open), title: 'Show contract and liftings' },
          h('span', { class: 'caret' }, open ? '▾' : '▸'), t.counterparty || t.display_stem || 'Unnamed contract'),
        gradeWord(t.grade),
        h('span', { class: `side side-${t.side}` }, t.side),
        incoBadge(t.incoterm),
        t.archived ? h('span', { class: 'pill muted' }, 'archived') : null),
      subBits.length ? h('div', { class: 'tc-sub' }, subBits.flatMap((el, idx) => (idx ? [h('span', { class: 'dot' }, '·'), el] : [el]))) : null),
    h('td', { class: 'num tc-target', onclick: stop },
      h('button', { class: 'linkbtn', title: st === 'active' ? `Adjust ${monthName(at)} only` : 'Edit contract',
        onclick: () => st === 'active' ? adjustMonthModal(t, at) : termContractModal(t) },
        mo.monthly_bbl == null ? (st === 'active' ? 'Set target' : fmtQty(t.monthly_qty, t.monthly_unit) || '—') : fmtNum(mo.monthly_bbl)),
      h('small', {}, t.month_detail.is_override ? 'Override' : st !== 'active' ? 'Base / mo' :
        t.monthly_unit !== 'BBL' ? fmtQty(t.monthly_qty, t.monthly_unit) : '')),
    volume(mo.lifted_bbl, true), volume(mo.scheduled_bbl, false),
    statusLeftCell(t),
    h('td', { class: 'tc-next' }, next ? h('button', {
      class: `linkbtn ${next.move_date < today() ? 'late' : ''}`, title: `Open ${next.trade_number || next.move_code} · ${next.stage}`,
      onclick: e => { stop(e); openMovement(next.movement_id, next.deal_id); },
    }, `${fmtDate(next.move_date)}${next.move_date < today() ? ' · past due' : ''}`) : '—',
    mo.liftings ? h('small', {}, `${mo.liftings} ${mo.liftings === 1 ? 'lifting' : 'liftings'}`) : null),
    h('td', { class: 'num', onclick: stop },
      h('div', { class: 'tc-actions' },
        bucket(t) === 'short' && ['BUY', 'SELL'].includes(t.side) && at >= today().slice(0, 7)
          ? h('button', { class: 'btn xs tc-check', title: 'Test the remaining nomination against tank limits for 30 days. Does not book a movement.',
            onclick: () => {
              const date = at === today().slice(0, 7) ? today() : `${at}-01`;
              document.dispatchEvent(new CustomEvent('check-term-parcel', { detail: {
                direction: t.side === 'BUY' ? 'in' : 'out', parcel: Math.round(c.remaining * 100) / 100,
                grade: t.grade === 'HSFO' ? 'HSFO' : t.grade === 'LSFO' ? 'LSFO' : '', date, end: addDays(date, 29),
              } }));
            } }, 'Check tanks') : null,
        h('button', {
          class: `btn xs ${c.state === 'short' ? 'primary' : ''}`,
          title: st === 'upcoming'
            ? `Pre-schedule a lifting for ${termTitle(t)} (defaults to ${t.start_month ? monthName(t.start_month) : 'start month'})`
            : `Schedule a new lifting on ${termTitle(t)}`,
          onclick: () => scheduleLiftingModal(t),
        }, st === 'upcoming' ? '+ Pre-schedule' : '+ Schedule'),
        moreActionsMenu(t))));

  if (!open) return [mainRow];
  return [mainRow, expandedRow(t)];
}

function monthTimelineStrip(t, curM) {
  const items = (t.months_overview || []).filter(x => x.in_period || x.is_override || x.liftings || x.month === curM);
  if (items.length <= 1) return null;
  const unit = t.monthly_unit || 'KB';
  return h('div', { class: 'tc-timeline' },
    items.map((x) => {
      const isCur = x.month === curM;
      const nom = x.nominated_bbl || 0;
      const tgt = x.monthly_bbl;
      const rem = x.remaining_bbl;
      let stCls = '';
      if (tgt != null && tgt > 0) {
        if (Math.abs(rem) <= 0.5 || x.within_tolerance) stCls = nom > 0 ? 'ok' : '';
        else if (rem < -0.5) stCls = 'over';
        else if (nom > 0) stCls = 'partial';
      } else if (x.liftings > 0) {
        stCls = 'partial';
      }
      const nomShort = unit === 'KB' ? `${Math.round(nom / 100) / 10}` : fmtNum(nom);
      const tgtShort = tgt != null ? (unit === 'KB' ? `${Math.round(tgt / 100) / 10}k` : fmtNum(tgt)) : '—';
      if (x.missing_qty) stCls = 'partial';
      if (tgt === 0 && nom > 0) stCls = 'over';
      const valTxt = x.missing_qty ? 'Missing qty' : tgt === 0 && x.is_override && !nom ? 'skip'
        : tgt != null ? `${nomShort}/${tgtShort}`
        : x.liftings ? `${nomShort}${unit === 'KB' ? 'k' : ''}` : '—';
      return h('button', {
        type: 'button',
        class: `tc-mo-pill ${isCur ? 'current' : ''} ${stCls} ${x.is_override ? 'ovr' : ''}`,
        title: [
          `${monthName(x.month)}: ${fmtNum(nom)} bbl nominated${tgt != null ? ` of ${fmtNum(tgt)} bbl target` : ''}`,
          x.is_override ? '(custom target for this month)' : null,
          x.notes ? `Note: ${x.notes}` : null,
        ].filter(Boolean).join('\n'),
        onclick: () => jumpToMonth(x.month, t.term_stem),
      },
        h('span', { class: 'ym' }, shortMonthName(x.month)),
        h('span', { class: 'val' }, valTxt));
    }));
}

function expandedRow(t) {
  const m = shownTermMonth();
  const nextM = shiftMonthStr(m, 1);
  const scope = liftScope.get(t.term_stem) || (t.period_status === 'active' && !query ? 'month' : 'all');
  const shownLifts = scope === 'month' ? t.liftings.filter((l) => l.effective_month === m) : t.liftings;
  const inMonthCount = t.liftings.filter((l) => l.effective_month === m).length;
  const mo = t.month;
  const md = t.month_detail;
  const canRoll = ['over', 'short'].includes(bucket(t));

  const setScope = (s) => { liftScope.set(t.term_stem, s); renderTable(); };

  return h('tr', { class: 'tc-expand-row' },
    h('td', { colspan: 7 },
      h('div', { class: 'tc-rate' },
        h('b', {}, md.is_override ? `${monthName(m)} override` : 'Base per month'), volumeEditor(t),
        h('button', { class: 'linkbtn', onclick: () => termContractModal(t) }, 'Edit contract'),
        md.tolerance_bbl != null ? h('span', {}, `Acceptable ${fmtNum(mo.monthly_bbl - md.tolerance_bbl)}–${fmtNum(mo.monthly_bbl + md.tolerance_bbl)} bbl`) : null,
        h('span', {}, t.notes || '')),
      monthTimelineStrip(t, m),
      h('div', { class: 'tc-detail-head' },
        h('div', { class: 'tc-detail-meta' },
          h('span', {}, h('b', {}, String(t.lifting_count)), ` lifting${t.lifting_count === 1 ? '' : 's'} total · `, h('b', {}, fmtNum(t.total_bbl)), ' bbl nominated'),
          t.missing_numbers.length ? h('span', { class: 'pill warn' }, `Missing #: ${ranges(t.missing_numbers)}`) : null,
          t.next_trade_number ? h('span', {}, 'Next trade #: ', h('span', { class: 'mono' }, t.next_trade_number)) : null),
        h('div', { class: 'tc-detail-tools' },
          t.lifting_count > 0 ? h('div', { class: 'group' },
            h('button', { class: `btn xs ${scope === 'all' ? 'primary' : ''}`, onclick: () => setScope('all') }, `All liftings (${t.lifting_count})`),
            h('button', { class: `btn xs ${scope === 'month' ? 'primary' : ''}`, onclick: () => setScope('month') }, `${shortMonthName(m)} (${inMonthCount})`)) : null,
          canRoll ? h('button', {
            class: 'btn xs',
            title: `Carry ${monthName(m)}'s ${mo.remaining_bbl > 0 ? 'unlifted remainder' : 'overlift'} forward into ${monthName(nextM)}`,
            onclick: () => rollBalanceModal(t, m, nextM),
          }, `↪ Roll ${mo.remaining_bbl > 0 ? fmtNum(mo.remaining_bbl) : fmtNum(-mo.remaining_bbl)} bbl to ${shortMonthName(nextM).split(' ')[0]}`) : null,
          h('button', { class: 'btn xs', onclick: () => attachMovementModal(t) }, '+ Link movement'),
          t.lifting_count > 0 ? h('button', { class: 'btn xs', onclick: () => shiftVolumeModal(t, null) }, 'Shift volume…') : null)),
      md.notes ? h('div', { class: 'tc-notes-bar' },
        h('b', {}, `${monthName(m)} note:`),
        h('span', {}, md.notes),
        h('button', { class: 'btn xs', style: { marginLeft: 'auto' }, onclick: () => adjustMonthModal(t, m) }, 'Edit')) : null,
      shownLifts.length
        ? h('div', { class: 'tc-lift-scroll' }, h('table', { class: 'term-lifts-grid' },
            h('thead', {}, h('tr', {},
              h('th', { title: 'Lifting number in the term sequence' }, '#'),
              h('th', {}, 'Trade #'),
              h('th', {}, 'Move Date'),
              h('th', { title: 'Which month\'s contract quota this lifting counts toward (defaults to Move Date\'s month)' }, 'Quota Month'),
              h('th', {}, 'Stage'),
              h('th', {}, 'Movement'),
              h('th', { title: 'Nominated / deal quantity on this lifting (counts toward the contract)' }, 'Nominated Qty'),
              h('th', { class: 'num', title: 'Nominated barrels counted against the term contract' }, '≈ Nom. bbl'),
              h('th', { class: 'num', title: 'Shore gauged barrels on the movement\'s tank legs (for reference)' }, 'Actual bbl'),
              h('th', {}, 'Notes'),
              h('th', { class: 'num' }, 'Actions'))),
            h('tbody', {}, shownLifts.map((l) => liftingRow(t, l, m)))))
        : h('div', { class: 'empty', style: { padding: '14px' } },
            t.lifting_count
              ? `No liftings counted toward ${monthName(m)}. Switch to “All liftings” for other months.`
              : `No liftings yet. Schedule one above or link an existing movement.`)));
}

async function saveDealPatch(t, dealId, body, msg) {
  try {
    const oldStem = t?.term_stem;
    const updatedMov = await put(`/deals/${dealId}`, body);
    const updatedDeal = updatedMov?.deals?.find((d) => d.id === dealId);
    if (oldStem && updatedDeal?.term_stem && updatedDeal.term_stem !== oldStem && expanded.has(oldStem)) {
      expanded.delete(oldStem);
      expanded.add(updatedDeal.term_stem);
    }
    if (msg) toast(msg);
    await refreshBoard();
    await showTerms();
  } catch (err) {
    toast(err.message, { kind: 'error' });
    await showTerms();
  }
}

function liftingRow(t, l, shownM) {
  const recapPicker = h('input', { type: 'file', class: 'hidden', accept: '.pdf,.msg,.eml,.txt',
    onchange: async () => {
      const file = recapPicker.files[0];
      recapPicker.value = '';
      if (!file) return;
      try {
        const { results } = await upload([file], { movementId: l.movement_id, docType: 'Recap' });
        const r = results[0];
        if (r?.status === 'duplicate' && r.linked_to !== l.move_code) {
          toast(`This file is already on ${r.linked_to || 'another record'}; it was not moved to ${l.move_code}.`, { kind: 'warn' });
          return;
        }
        if (r?.document_id) await readDocument(r.document_id);
        await refreshBoard();
      } catch (e) { toast(e.message, { kind: 'error' }); }
    } });
  const moveMonth = l.move_date.slice(0, 7);
  const shiftedMonth = !!l.term_month && l.term_month !== moveMonth;
  const inMonth = l.effective_month === shownM;
  const isScheduledStage = !['Gauged', 'Actualized'].includes(l.stage);

  const liftNoInput = h('input', {
    type: 'text',
    class: 'lift-no',
    value: l.lifting_no ?? '',
    placeholder: '#',
    title: 'Lifting # in the term sequence',
    onkeydown: (e) => { if (e.key === 'Enter') liftNoInput.blur(); if (e.key === 'Escape') liftNoInput.value = l.lifting_no ?? ''; },
  });
  liftNoInput.addEventListener('change', () => {
    const raw = liftNoInput.value.trim();
    const n = raw === '' ? null : Number(raw);
    if (raw !== '' && (!Number.isInteger(n) || n < 0)) {
      toast('Lifting # must be a whole number', { kind: 'error' });
      liftNoInput.value = l.lifting_no ?? '';
      return;
    }
    if (n === (l.lifting_no ?? null)) return;
    saveDealPatch(t, l.deal_id, { term_lifting_no: n });
  });

  const tradeInput = h('input', {
    type: 'text',
    class: 'lift-trade mono',
    value: l.trade_number || '',
    placeholder: t.display_stem ? `${t.display_stem}.NNN` : 'Trade # (optional)',
    onkeydown: (e) => { if (e.key === 'Enter') tradeInput.blur(); if (e.key === 'Escape') tradeInput.value = l.trade_number || ''; },
  });
  tradeInput.addEventListener('change', () => {
    const val = tradeInput.value.trim().toUpperCase();
    if (val === (l.trade_number || '')) return;
    saveDealPatch(t, l.deal_id, { trade_number: val || null, term_stem: t.term_stem });
  });

  const qMonths = nearbyMonths(moveMonth, [shownM, l.effective_month]);
  const qOpts = [
    ['', `${shortMonthName(moveMonth)} (move)`],
    ...qMonths.filter((x) => x !== moveMonth).map((x) => [x, `→ ${shortMonthName(x)}`]),
  ];
  const qSelect = h('select', {
    class: `lift-qmonth ${shiftedMonth ? 'shifted' : ''}`,
    title: shiftedMonth
      ? `Physically moves ${fmtDate(l.move_date, true)}, but counts toward ${monthName(l.effective_month)}'s quota`
      : `Counts toward ${monthName(moveMonth)} (from move date). Pick another month to shift which monthly quota this lifting counts against.`,
    onchange: () => saveDealPatch(
      t,
      l.deal_id,
      { term_month: qSelect.value || null },
      qSelect.value ? `Counting ${l.trade_number || l.move_code} toward ${monthName(qSelect.value)}` : `Reset ${l.trade_number || l.move_code} to ${monthName(moveMonth)}`,
    ),
  }, options(qOpts, shiftedMonth ? l.term_month : ''));

  const qtyInput = h('input', {
    type: 'text',
    class: 'lift-qty',
    value: l.contract_qty ?? '',
    placeholder: 'qty',
    inputmode: 'decimal',
    title: 'Nominated / deal quantity on this lifting. Also keeps single un-gauged planned tank legs in sync.',
    onkeydown: (e) => { if (e.key === 'Enter') qtyInput.blur(); if (e.key === 'Escape') qtyInput.value = l.contract_qty ?? ''; },
  });
  const unitSelect = h('select', { class: 'lift-unit' },
    options(state.meta.units.map((u) => [u, u.toLowerCase()]), l.contract_unit || 'KB'));

  qtyInput.addEventListener('change', () => {
    const n = parseNumber(qtyInput.value);
    if (Number.isNaN(n) || (n != null && n < 0)) {
      toast('Enter a valid quantity', { kind: 'error' });
      qtyInput.value = l.contract_qty ?? '';
      return;
    }
    if (n === (l.contract_qty ?? null)) return;
    saveDealPatch(t, l.deal_id, { contract_qty: n, contract_unit: unitSelect.value, adjust_planned_tank: true });
  });
  unitSelect.addEventListener('change', () => {
    if (l.contract_unit === unitSelect.value) return;
    saveDealPatch(t, l.deal_id, { contract_unit: unitSelect.value, adjust_planned_tank: true });
  });

  const fallbackTankBbl = l.contract_qty == null ? (l.actual_bbl ?? l.planned_tank_bbl) : null;

  // Quick 1-click "Match month" helper on scheduled liftings when the month has an out-of-tolerance gap/overage
  let matchMonthBtn = null;
  const remBbl = t.month?.remaining_bbl;
  if (inMonth && isScheduledStage && ['short', 'over'].includes(bucket(t))) {
    const factor = l.est_bbl_per_unit || t.parcel_factors?.[l.contract_unit] || 1;
    const rawTargetQty = (l.contract_qty || 0) + (remBbl / factor);
    const roundedTarget = l.contract_unit === 'BBL' ? Math.round(rawTargetQty) : Math.round(rawTargetQty * 100) / 100;
    if (roundedTarget > 0 && Math.abs(roundedTarget - (l.contract_qty || 0)) > 0.005) {
      matchMonthBtn = h('button', {
        class: 'btn xs',
        style: { marginLeft: '4px' },
        title: `Adjust this scheduled lifting from ${fmtQty(l.contract_qty || 0, l.contract_unit)} to ${fmtQty(roundedTarget, l.contract_unit)} so ${monthName(shownM)} matches target with 0 left`,
        onclick: () => saveDealPatch(
          t,
          l.deal_id,
          { contract_qty: roundedTarget, adjust_planned_tank: true },
          `Adjusted ${l.trade_number || l.move_code} to ${fmtQty(roundedTarget, l.contract_unit)} to balance ${monthName(shownM)}`,
        ),
      }, `= ${fmtQty(roundedTarget, l.contract_unit)}`);
    }
  }

  const actualDiff = l.actual_bbl != null && l.bbl_equiv != null ? l.actual_bbl - l.bbl_equiv : null;
  const actualTip = l.actual_bbl != null
    ? [
        `Shore actual: ${fmtNum(l.actual_bbl)} bbl${l.tank_shared ? ' (pro-rated across legs on movement)' : ''}`,
        actualDiff != null ? `vs nominated: ${actualDiff >= 0 ? '+' : '−'}${fmtNum(Math.abs(actualDiff))} bbl` : null,
      ].filter(Boolean).join('\n')
    : 'No shore actual recorded yet';

  return h('tr', { class: inMonth ? 'in-month' : 'other-month', dataset: { lifting: l.deal_id } },
    h('td', {}, liftNoInput),
    h('td', {}, tradeInput),
    h('td', { style: { whiteSpace: 'nowrap', cursor: 'pointer' }, title: 'Open lifting', onclick: () => openMovement(l.movement_id, l.deal_id) },
      fmtDate(l.move_date, true)),
    h('td', {}, qSelect),
    h('td', {}, h('span', { class: `pill stage stage-${l.stage}` }, stageName(l.stage))),
    h('td', {},
      h('button', { class: 'lift-mv-link linkbtn', title: `${l.move_code} — open this deal leg`, onclick: () => openMovement(l.movement_id, l.deal_id) },
        typeChip(l.movement_type),
        h('span', { class: 'mv-txt' }, (l.description || l.move_code).split('\n')[0]),
        l.transport ? h('span', { class: 'muted small' }, `· ${l.transport}`) : null)),
    h('td', { style: { whiteSpace: 'nowrap' } },
      qtyInput,
      unitSelect,
      fallbackTankBbl != null ? h('button', {
        class: 'btn xs',
        style: { marginLeft: '4px' },
        title: `Set nominated quantity from tank volume (${fmtNum(fallbackTankBbl)} bbl)`,
        onclick: () => saveDealPatch(t, l.deal_id, { contract_qty: Math.round(fallbackTankBbl), contract_unit: 'BBL' }),
      }, `Use ${fmtNum(fallbackTankBbl)}`) : matchMonthBtn),
    h('td', { class: 'num', style: { fontWeight: '600' } }, l.bbl_equiv != null ? fmtNum(l.bbl_equiv) : h('span', { class: 'muted' }, '—')),
    h('td', { class: 'num muted', title: actualTip }, l.actual_bbl != null ? `${fmtNum(l.actual_bbl)}${l.tank_shared ? '*' : ''}` : '—'),
    h('td', {}, h('div', { class: 'lift-note', title: l.notes || '' }, (l.notes || '').replace(/\n/g, ' · '))),
    h('td', { class: 'num' },
      h('div', { class: 'lift-row-actions' },
        recapPicker, h('button', { class: 'btn xs', title: `File and review a recap on existing movement ${l.move_code}`,
          onclick: () => recapPicker.click() }, 'File recap'),
        h('button', {
          class: 'btn xs',
          title: 'Shift volume from or onto another deal in this term',
          onclick: () => shiftVolumeModal(t, l),
        }, '⇄ Shift'),
        l.contract_qty > 0 ? h('button', {
          class: 'btn xs',
          title: 'Split this movement\'s deal leg across two deals / months in the term (e.g. finish #' + (l.lifting_no ?? '') + ' and put the rest on #' + t.next_lifting_no + ')',
          onclick: () => splitDealModal(t, l),
        }, '÷ Split') : null,
        h('button', {
          class: 'btn xs danger',
          title: `Detach this deal leg from ${termTitle(t)} (keeps the movement on the schedule)`,
          onclick: async () => {
            if (!(await confirmDialog(`Detach ${l.trade_number || l.move_code} from ${termTitle(t)}? The movement stays on the schedule.`, { okLabel: 'Detach', danger: true }))) return;
            await saveDealPatch(t, l.deal_id, { term_stem: null, term_lifting_no: null, term_month: null }, `Detached from ${termTitle(t)}`);
          },
        }, 'Unlink'))));
}

function sectionDividerRow(label, sub = null) {
  return h('tr', { class: 'tc-section-row' },
    h('td', { colspan: 7 },
      h('b', {}, label),
      sub ? h('span', { class: 'muted small', style: { marginLeft: '8px' } }, sub) : null));
}

function renderTable() {
  const all = visibleTerms();
  const m = shownTermMonth();
  const scroll = els.panel.querySelector('.scroll');
  const list = all.filter(t => !book.status || bucket(t) === book.status);
  if (book.sort === 'gap') {
    const gap = t => ['short', 'over'].includes(bucket(t)) ? Math.abs(t.month.remaining_bbl) : 0;
    list.sort((a, b) => gap(b) - gap(a));
  } else if (book.sort === 'target') list.sort((a, b) => b.month.monthly_bbl - a.month.monthly_bbl);
  const reset = () => {
    query = ''; filter = 'current';
    Object.assign(book, { side: '', status: '', sort: 'name' }); render();
  };
  const matrix = book.mode === 'matrix';
  const monthKeys = [-2, -1, 0, 1, 2, 3].map(n => shiftMonthStr(m, n));
  setChildren(els.tools,
    h('div', { class: 'tc-filters' }, [['', 'All'], ['short', 'Short'], ['over', 'Over'], ['covered', 'Covered'], ['review', 'Review'], ['skip', 'Zero target']]
      .map(([key, label]) => {
        const count = key ? all.filter(t => bucket(t) === key).length : all.length;
        if (key === 'skip' && !count && book.status !== key) return null;
        return h('button', { class: key, 'aria-pressed': String(book.status === key),
          disabled: !count && key !== '', title: key === 'review' ? 'Missing target or nominated quantity' :
            `Active ${monthName(m)} contracts · ${label}`,
          onclick: () => { book.status = key; render(); } }, label, ' ', h('b', {}, String(count)));
      })),
    h('span', { class: 'tc-key' }, matrix ? 'Nominated / target · * override · select a month' :
      [h('i', { class: 'done' }), 'Lifted', h('i', { class: 'plan' }), 'Scheduled', ' · nominated bbl']),
    (query || book.status || book.side || filter !== 'current') ? h('button', { class: 'linkbtn', onclick: reset }, 'Clear filters') : null,
    !matrix && expanded.size ? h('button', { class: 'linkbtn', onclick: () => { expanded.clear(); renderTable(); } }, 'Collapse all') : null,
    h('select', { 'aria-label': 'Contract order', onchange: e => { book.sort = e.target.value; renderTable(); } },
      options([['name', 'Counterparty A–Z'], ['gap', 'Largest gap first'], ['target', 'Largest target first']], book.sort)));

  let tbodyRows = [];
  if (!matrix && filter === 'current') {
    const act = list.filter((t) => t.period_status === 'active');
    const upc = list.filter((t) => t.period_status === 'upcoming');
    tbodyRows.push(...act.flatMap(contractRowPair));
    if (upc.length) {
      tbodyRows.push(sectionDividerRow(
        `Upcoming Term Contracts (${upc.length})`,
        `Starting after ${monthName(m)} — pre-schedule liftings anytime or click a contract's start month`,
      ));
      tbodyRows.push(...upc.flatMap(contractRowPair));
    }
  } else if (!matrix) {
    tbodyRows = list.flatMap(contractRowPair);
  }

  setChildren(els.panel,
    h('div', { class: 'scroll' }, list.length
      ? matrix ? monthGrid(list, monthKeys, monthName, jumpToMonth) : h('table', { class: 'grid terms-main' },
          h('thead', {}, h('tr', {},
            h('th', {}, 'Counterparty & grade'),
            h('th', { class: 'num', title: 'Select the target to adjust this month only' }, 'Target · bbl'),
            h('th', { class: 'num', title: 'Nominations on gauged and actualized liftings, not shore actuals' }, 'Lifted'),
            h('th', { class: 'num', title: `Nominated barrels in ${monthName(m)} still to move` }, 'Scheduled'),
            h('th', { class: 'num', title: 'Distance to target, evaluated per contract against tolerance' }, 'Coverage'),
            h('th', { title: 'First outstanding physical date against this quota month' }, 'Next move'),
            h('th', { class: 'num' }, 'Actions'))),
          h('tbody', {}, tbodyRows))
      : h('div', { class: 'empty' },
          termsData.length ? ['No contracts match this view. ', h('button', { class: 'linkbtn', onclick: reset }, 'Clear filters')]
            : 'No term contracts yet. Select “+ New Term Contract” to start.')));
  if (scroll) {
    const pane = els.panel.querySelector('.scroll');
    pane.scrollTop = scroll.scrollTop;
    pane.scrollLeft = scroll.scrollLeft;
  }
}

// ---------------------------------------------------------------- modals

export function termContractModal(existing = null) {
  const isEdit = !!existing;
  const cpListId = 'term-modal-cp-list';
  const cpDatalist = h('datalist', { id: cpListId }, knownCounterparties().map((c) => h('option', { value: c })));

  const f = {
    counterparty: h('input', {
      type: 'text',
      list: cpListId,
      value: existing?.explicit_counterparty ?? existing?.counterparty ?? '',
      placeholder: 'e.g. Bunker One',
    }),
    grade: h('select', {}, options(state.meta.grades, existing?.explicit_grade || (existing?.grade?.split(', ')[0] || 'LSFO'), { blank: true })),
    side: h('select', {}, options(['SELL', 'BUY'], existing?.explicit_side || (existing?.side === 'BUY' ? 'BUY' : 'SELL'))),
    incoterm: h('select', {}, options(state.meta.incoterms, existing?.explicit_incoterm || existing?.incoterm || '', { blank: true })),
    monthly_qty: h('input', { type: 'text', class: 'num', value: existing?.monthly_qty ?? '', placeholder: 'e.g. 90', inputmode: 'decimal' }),
    monthly_unit: h('select', {}, options(state.meta.units, existing?.monthly_unit || 'KB')),
    tolerance_pct: h('input', { type: 'text', class: 'num', value: existing?.tolerance_pct ?? '', placeholder: 'e.g. 5', inputmode: 'decimal' }),
    start_month: h('input', { type: 'month', value: existing?.start_month || '' }),
    end_month: h('input', { type: 'month', value: existing?.end_month || '' }),
    stem: h('input', {
      type: 'text',
      class: 'mono',
      value: existing ? (existing.display_stem || '') : '',
      placeholder: 'Optional — e.g. ZS261190000 (auto-detected if added later)',
    }),
    notes: h('textarea', { rows: 2, placeholder: 'Optional parcel structure (e.g. 2x 45kb barges/mo), pricing or delivery terms…' }, existing?.notes || ''),
  };

  const body = h('div', {},
    cpDatalist,
    h('div', { class: 'form-grid' },
      h('div', { class: 'f span2' }, h('label', {}, 'Counterparty'), f.counterparty),
      h('div', { class: 'f' }, h('label', {}, 'Grade'), f.grade),
      h('div', { class: 'f' }, h('label', {}, 'Side'), f.side),
      h('div', { class: 'f' }, h('label', {}, 'Monthly volume'), f.monthly_qty),
      h('div', { class: 'f' }, h('label', {}, 'Unit'), f.monthly_unit),
      h('div', { class: 'f' }, h('label', {}, 'Incoterm'), f.incoterm),
      h('div', { class: 'f' }, h('label', { title: 'Optional operational tolerance (±%) around the monthly target' }, 'Tolerance ±%'), f.tolerance_pct),
      h('div', { class: 'f' }, h('label', {}, 'Start month (optional)'), f.start_month),
      h('div', { class: 'f' }, h('label', {}, 'End month (optional)'), f.end_month),
      h('div', { class: 'f span2' }, h('label', {}, 'Deal / Contract # (optional)'), f.stem),
      h('div', { class: 'f span4' }, h('label', {}, 'Notes'), f.notes)));

  openModal({
    title: isEdit ? `Edit Term Contract — ${termTitle(existing)}` : 'New Term Contract',
    body,
    actions: [
      { label: 'Cancel' },
      {
        label: isEdit ? 'Save changes' : 'Add contract',
        primary: true,
        run: async () => {
          const cp = f.counterparty.value.trim();
          const stemRaw = f.stem.value.trim().toUpperCase();
          if (!cp && !stemRaw) throw new Error('Enter a Counterparty (or a Deal / Contract #)');
          const qty = parseNumber(f.monthly_qty.value);
          if (Number.isNaN(qty)) throw new Error('Monthly volume is not a number');
          const tol = parseNumber(f.tolerance_pct.value);
          if (Number.isNaN(tol)) throw new Error('Tolerance % is not a number');
          const payload = {
            side: f.side.value,
            counterparty: cp,
            grade: f.grade.value || null,
            incoterm: f.incoterm.value || null,
            monthly_qty: qty,
            monthly_unit: f.monthly_unit.value,
            tolerance_pct: tol,
            start_month: f.start_month.value || null,
            end_month: f.end_month.value || null,
            notes: f.notes.value.trim(),
          };
          if (isEdit) {
            const prevDisplay = existing.display_stem || '';
            if (stemRaw !== prevDisplay) payload.new_stem = stemRaw;
            const res = await put(`/terms/${encodeURIComponent(existing.term_stem)}`, payload);
            if (res.term_stem !== existing.term_stem && expanded.has(existing.term_stem)) {
              expanded.delete(existing.term_stem);
              expanded.add(res.term_stem);
            }
            toast(`Updated ${[cp, f.grade.value].filter(Boolean).join(' · ') || res.term_stem}`);
          } else {
            if (stemRaw) payload.term_stem = stemRaw;
            const created = await post('/terms', { ...payload, month: shownTermMonth() });
            filter = created.period_status === 'past' ? 'past' : 'current';
            query = '';
            Object.assign(book, { side: '', status: '', mode: 'contracts' });
            expanded.add(created.term_stem);
            toast(`Added ${termTitle(created)}`);
          }
          await refreshBoard();
          await showTerms();
        },
      },
    ],
  });
}

/** Focused modal to override one month's target volume (or skip a month with 0) and/or save a month note. */
function adjustMonthModal(t, m) {
  const md = t.month_detail;
  const unitDefault = md.override_unit || md.effective_unit || t.monthly_unit || 'KB';
  const qtyInput = h('input', {
    type: 'text',
    class: 'num',
    value: md.is_override ? (md.override_qty ?? '') : (t.monthly_qty ?? ''),
    placeholder: t.monthly_qty != null ? `Default: ${t.monthly_qty}` : 'target qty',
    inputmode: 'decimal',
  });
  const unitSel = h('select', {}, options(state.meta.units, unitDefault));
  const noteEl = h('textarea', {
    rows: 2,
    placeholder: `Optional note for ${monthName(m)} (e.g. agreed carryover, maintenance, tolerance close-out)…`,
  }, md.notes || '');

  const chips = [];
  if (t.monthly_qty != null) {
    chips.push(h('button', {
      type: 'button',
      class: 'btn xs',
      onclick: () => { qtyInput.value = String(t.monthly_qty); unitSel.value = t.monthly_unit || 'KB'; },
    }, `Contract default (${fmtQty(t.monthly_qty, t.monthly_unit)})`));
  }
  if (md.nominated_bbl > 0) {
    const nomInUnit = bblToUnitQty(md.nominated_bbl, unitSel.value, t.grade);
    chips.push(h('button', {
      type: 'button',
      class: 'btn xs',
      onclick: () => { qtyInput.value = String(bblToUnitQty(md.nominated_bbl, unitSel.value, t.grade)); },
    }, `Close at nominated (${fmtQty(nomInUnit, unitSel.value)})`));
  }
  chips.push(h('button', {
    type: 'button',
    class: 'btn xs',
    onclick: () => { qtyInput.value = '0'; },
  }, 'Skip month (0)'));

  const actions = [{ label: 'Cancel' }];
  if (md.is_override) {
    actions.push({
      label: 'Reset to contract default',
      run: async () => {
        await put(`/terms/${encodeURIComponent(t.term_stem)}/months/${m}`, {
          target_qty: null,
          notes: noteEl.value.trim() || null,
        });
        toast(`Reset ${monthName(m)} target on ${termTitle(t)}`);
        await showTerms();
      },
    });
  }
  actions.push({
    label: `Save ${shortMonthName(m)}`,
    primary: true,
    run: async () => {
      const raw = qtyInput.value.trim();
      let qty = null;
      if (raw !== '') {
        qty = parseNumber(raw);
        if (Number.isNaN(qty) || qty < 0) throw new Error('Enter 0 or a positive target volume');
      }
      // If same as contract default and not previously overridden, store only the note (don't create a redundant override)
      const sameAsBase = !md.is_override && qty != null && qty === t.monthly_qty && unitSel.value === (t.monthly_unit || 'KB');
      await put(`/terms/${encodeURIComponent(t.term_stem)}/months/${m}`, {
        target_qty: sameAsBase ? null : qty,
        target_unit: unitSel.value,
        notes: noteEl.value.trim() || null,
      });
      toast(`Updated ${monthName(m)} for ${termTitle(t)}`);
      await showTerms();
    },
  });

  openModal({
    title: `${termTitle(t)} — Adjust ${monthName(m)}`,
    body: h('div', {},
      h('div', { class: 'note' },
        `Override the target volume for ${monthName(m)} only without changing other months${t.monthly_qty != null ? ` (standard contract rate is ${fmtQty(t.monthly_qty, t.monthly_unit)}/mo)` : ''}.`),
      h('div', { class: 'form-grid' },
        h('div', { class: 'f span2' }, h('label', {}, `${monthName(m)} target`), qtyInput),
        h('div', { class: 'f' }, h('label', {}, 'Unit'), unitSel),
        h('div', { class: 'f span4' }, h('div', { class: 'term-quick-chips' }, chips)),
        h('div', { class: 'f span4' }, h('label', {}, `Note for ${monthName(m)}`), noteEl))),
    actions,
  });
}

/** 1-click month-to-month carryover / rollover: close `fromM` at nominated and carry the difference into `toM`. */
function rollBalanceModal(t, fromM, toM) {
  const unit = t.month_detail.effective_unit || t.monthly_unit || 'KB';
  const remBbl = t.month.remaining_bbl || 0;
  const nomBbl = t.month_detail.nominated_bbl || 0;

  const toEntry = (t.months_overview || []).find((x) => x.month === toM);
  const toCurrentBbl = toEntry?.monthly_bbl ?? 0;
  const newFromQty = bblToUnitQty(nomBbl, unit, t.grade);
  const newToQty = Math.max(0, bblToUnitQty(toCurrentBbl + remBbl, unit, t.grade));
  const deltaQty = bblToUnitQty(Math.abs(remBbl), unit, t.grade);

  const fromInput = h('input', { type: 'text', class: 'num', value: String(newFromQty), inputmode: 'decimal' });
  const toInput = h('input', { type: 'text', class: 'num', value: String(newToQty), inputmode: 'decimal' });
  const noteInput = h('input', {
    type: 'text',
    value: remBbl > 0
      ? `Rolled ${fmtQty(deltaQty, unit)} underlift from ${shortMonthName(fromM)} to ${shortMonthName(toM)}`
      : `Applied ${fmtQty(deltaQty, unit)} ${shortMonthName(fromM)} overlift against ${shortMonthName(toM)}`,
  });

  openModal({
    title: `Roll Balance to ${monthName(toM)} — ${termTitle(t)}`,
    body: h('div', {},
      h('div', { class: 'note' },
        remBbl > 0
          ? `${monthName(fromM)} has ${fmtNum(remBbl)} bbl (${fmtQty(deltaQty, unit)}) unlifted. Close ${shortMonthName(fromM)} at its nominated volume and carry that balance onto ${monthName(toM)}'s target.`
          : `${monthName(fromM)} is ${fmtNum(-remBbl)} bbl (${fmtQty(deltaQty, unit)}) over target. Close ${shortMonthName(fromM)} at its nominated volume and deduct that overlift from ${monthName(toM)}'s target.`),
      h('div', { class: 'form-grid' },
        h('div', { class: 'f span2' }, h('label', {}, `New ${monthName(fromM)} target (${unit.toLowerCase()})`), fromInput),
        h('div', { class: 'f span2' }, h('label', {}, `New ${monthName(toM)} target (${unit.toLowerCase()})`), toInput),
        h('div', { class: 'f span4' }, h('label', {}, 'Note (recorded on both months)'), noteInput))),
    actions: [
      { label: 'Cancel' },
      {
        label: `Roll to ${shortMonthName(toM)}`,
        primary: true,
        run: async () => {
          const qFrom = parseNumber(fromInput.value);
          const qTo = parseNumber(toInput.value);
          if (qFrom == null || Number.isNaN(qFrom) || qFrom < 0) throw new Error(`Invalid ${monthName(fromM)} target`);
          if (qTo == null || Number.isNaN(qTo) || qTo < 0) throw new Error(`Invalid ${monthName(toM)} target`);
          const note = noteInput.value.trim() || null;
          const mergeNote = (prev, add) => (prev && add ? `${prev} · ${add}` : (add || prev || null));
          await put(`/terms/${encodeURIComponent(t.term_stem)}/months/${fromM}`, {
            target_qty: qFrom,
            target_unit: unit,
            notes: mergeNote(t.month_detail.notes, note),
          });
          await put(`/terms/${encodeURIComponent(t.term_stem)}/months/${toM}`, {
            target_qty: qTo,
            target_unit: unit,
            notes: mergeNote(toEntry?.notes, note),
          });
          toast(`Rolled balance on ${termTitle(t)} into ${monthName(toM)}`);
          await showTerms();
        },
      },
    ],
  });
}

/** Shift volume from one deal in the term onto another deal (or spin up a new scheduled lifting for the balance). */
function shiftVolumeModal(t, preselectedLift = null) {
  const lifts = t.liftings;
  if (!lifts.length) return;

  const dealLabel = (l) => [
    l.lifting_no != null ? `#${l.lifting_no}` : null,
    l.trade_number || l.move_code,
    fmtDate(l.move_date, true),
    l.contract_qty != null ? fmtQty(l.contract_qty, l.contract_unit) : 'no qty',
    l.term_month && l.term_month !== l.move_date.slice(0, 7) ? `(→ ${shortMonthName(l.term_month)})` : null,
  ].filter(Boolean).join(' · ');

  const initialFrom = preselectedLift || lifts[0];
  const initialTo = lifts.find((x) => x.deal_id !== initialFrom.deal_id) || null;

  const fromSel = h('select', {}, options(lifts.map((l) => [String(l.deal_id), dealLabel(l)]), String(initialFrom.deal_id)));
  const toOpts = () => [
    ...lifts.map((l) => [String(l.deal_id), dealLabel(l)]),
    ['new', `+ Create new scheduled lifting (#${t.next_lifting_no})`],
  ];
  const toSel = h('select', {}, options(toOpts(), initialTo ? String(initialTo.deal_id) : 'new'));

  const qtyInput = h('input', { type: 'text', class: 'num', placeholder: 'e.g. 5', inputmode: 'decimal' });
  const unitSel = h('select', {}, options(state.meta.units, initialFrom.contract_unit || t.monthly_unit || 'KB'));
  const newDateInput = h('input', {
    type: 'date',
    value: today().slice(0, 7) === shownTermMonth() ? today() : `${shownTermMonth()}-15`,
  });
  const newDateWrap = h('div', { class: 'f span2' }, h('label', {}, 'New lifting date'), newDateInput);
  const tankCheck = h('input', { type: 'checkbox', checked: true });
  const noteInput = h('input', { type: 'text', placeholder: 'Optional note (auto-stamped on both deals if left blank)' });
  const chipsWrap = h('div', { class: 'term-quick-chips' });
  const preview = h('div', { class: 'term-modal-preview' });

  const byId = (id) => lifts.find((x) => String(x.deal_id) === String(id));

  function syncUI() {
    const src = byId(fromSel.value);
    const isNew = toSel.value === 'new';
    newDateWrap.classList.toggle('hidden', !isNew);

    const chips = [];
    if (src && src.bbl_equiv != null && src.actual_bbl != null && src.bbl_equiv - src.actual_bbl > 1) {
      const unusedBbl = src.bbl_equiv - src.actual_bbl;
      const factor = src.est_bbl_per_unit || 1;
      const inUnit = Math.round((unusedBbl / factor) * 100) / 100;
      chips.push(h('button', {
        class: 'btn xs',
        type: 'button',
        onclick: () => { unitSel.value = src.contract_unit; qtyInput.value = String(inUnit); updatePreview(); },
      }, `Unused vs actual: ${fmtQty(inUnit, src.contract_unit)}`));
    }
    if (src && src.contract_qty > 0) {
      chips.push(h('button', {
        class: 'btn xs',
        type: 'button',
        onclick: () => { unitSel.value = src.contract_unit; qtyInput.value = String(src.contract_qty); updatePreview(); },
      }, `Full deal: ${fmtQty(src.contract_qty, src.contract_unit)}`));
    }
    setChildren(chipsWrap, chips);
    updatePreview();
  }

  function updatePreview() {
    const src = byId(fromSel.value);
    const dst = toSel.value === 'new' ? null : byId(toSel.value);
    const q = parseNumber(qtyInput.value);
    if (!src || !q || Number.isNaN(q) || q <= 0) {
      setChildren(preview, h('span', { class: 'muted' }, 'Enter an amount above to preview the adjusted deal quantities.'));
      return;
    }
    const u = unitSel.value;
    const sameSrcUnit = u === src.contract_unit;
    const approxShiftBbl = sameSrcUnit ? q * (src.est_bbl_per_unit || 1) : (u === 'KB' ? q * 1000 : u === 'BBL' ? q : q * 6.5);
    const dSrc = sameSrcUnit ? q : approxShiftBbl / (src.est_bbl_per_unit || 1);
    const afterSrc = (src.contract_qty || 0) - dSrc;

    let dstLine;
    if (!dst) {
      dstLine = h('div', { class: 'pv-row' },
        h('span', {}, `New lifting #${t.next_lifting_no} (${fmtDate(newDateInput.value, true)})`),
        h('b', { style: { color: 'var(--accent)' } }, `0 → ${fmtQty(q, u)}`));
    } else if (dst.deal_id === src.deal_id) {
      dstLine = h('div', { class: 'pv-row', style: { color: 'var(--danger)' } }, 'Pick two different deals to shift between.');
    } else {
      const dDst = u === dst.contract_unit ? q : approxShiftBbl / (dst.est_bbl_per_unit || 1);
      const afterDst = (dst.contract_qty || 0) + dDst;
      dstLine = h('div', { class: 'pv-row' },
        h('span', {}, `To ${dst.lifting_no != null ? `#${dst.lifting_no}` : ''} ${dst.trade_number || dst.move_code}`),
        h('b', { style: { color: 'var(--ok)' } }, `${fmtQty(dst.contract_qty || 0, dst.contract_unit)} → ${fmtQty(Math.round(afterDst * 100) / 100, dst.contract_unit)}`));
    }

    setChildren(preview,
      h('div', { class: 'pv-row' },
        h('span', {}, `From ${src.lifting_no != null ? `#${src.lifting_no}` : ''} ${src.trade_number || src.move_code}`),
        h('b', { style: { color: afterSrc < 0 ? 'var(--danger)' : 'var(--text)' } },
          `${fmtQty(src.contract_qty || 0, src.contract_unit)} → ${fmtQty(Math.round(afterSrc * 100) / 100, src.contract_unit)}`)),
      dstLine);
  }

  fromSel.addEventListener('change', () => {
    const src = byId(fromSel.value);
    if (src) unitSel.value = src.contract_unit;
    if (toSel.value === fromSel.value) {
      const alt = lifts.find((x) => String(x.deal_id) !== fromSel.value);
      toSel.value = alt ? String(alt.deal_id) : 'new';
    }
    syncUI();
  });
  toSel.addEventListener('change', syncUI);
  qtyInput.addEventListener('input', updatePreview);
  unitSel.addEventListener('change', updatePreview);
  newDateInput.addEventListener('change', updatePreview);

  const swapBtn = h('button', {
    class: 'btn xs',
    type: 'button',
    title: 'Swap From and To deals',
    onclick: () => {
      if (toSel.value === 'new') return;
      const a = fromSel.value;
      fromSel.value = toSel.value;
      toSel.value = a;
      syncUI();
    },
  }, '⇅ Swap');

  syncUI();

  openModal({
    title: `Shift Volume — ${termTitle(t)}`,
    body: h('div', {},
      h('div', { class: 'note' },
        'Reallocate nominated volume from one deal in this term to another deal (or onto a newly created lifting). Both deal legs are updated together.'),
      h('div', { class: 'form-grid' },
        h('div', { class: 'f span4' },
          h('label', { style: { display: 'flex', justifyContent: 'space-between' } }, 'Reduce volume on (From)', swapBtn),
          fromSel),
        h('div', { class: 'f span4' }, h('label', {}, 'Add volume to (To)'), toSel),
        newDateWrap,
        h('div', { class: 'f span2' }, h('label', {}, 'Volume to shift'), qtyInput, chipsWrap),
        h('div', { class: 'f' }, h('label', {}, 'Unit'), unitSel),
        h('div', { class: 'f span4' },
          h('label', { class: 'check-label' }, tankCheck, 'Also update planned tank volume on un-gauged movements so they stay balanced')),
        h('div', { class: 'f span4' }, h('label', {}, 'Note'), noteInput)),
      preview),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Shift volume',
        primary: true,
        run: async () => {
          const q = parseNumber(qtyInput.value);
          if (!q || Number.isNaN(q) || q <= 0) throw new Error('Enter a positive volume to shift');
          const createTo = toSel.value === 'new';
          if (!createTo && fromSel.value === toSel.value) throw new Error('Choose two different deals');
          await post(`/terms/${encodeURIComponent(t.term_stem)}/shift`, {
            from_deal_id: Number(fromSel.value),
            to_deal_id: createTo ? null : Number(toSel.value),
            create_to: createTo,
            new_move_date: createTo ? newDateInput.value : null,
            new_term_month: createTo ? shownTermMonth() : null,
            qty: q,
            unit: unitSel.value,
            adjust_planned_tank: tankCheck.checked,
            note: noteInput.value.trim() || null,
          });
          expanded.add(t.term_stem);
          toast(`Shifted ${fmtQty(q, unitSel.value)} on ${termTitle(t)}`);
          await refreshBoard();
          await showTerms();
        },
      },
    ],
  });
}

/** Split a single movement's deal leg across two term deals (and optionally two quota months). */
function splitDealModal(t, l) {
  const total = Number(l.contract_qty || 0);
  const unit = l.contract_unit || 'KB';
  const moveMonth = l.move_date.slice(0, 7);
  const qMonths = nearbyMonths(moveMonth, [shownTermMonth(), l.effective_month]);
  const monthOpts = qMonths.map((m) => [m, m === moveMonth ? `${monthName(m)} (move month)` : monthName(m)]);

  const firstQty = h('input', { type: 'text', class: 'num', value: String(Math.round(total / 2 * 100) / 100), inputmode: 'decimal' });
  const firstMonth = h('select', {}, options(monthOpts, l.effective_month));
  const secondLiftNo = h('input', { type: 'text', class: 'num', value: t.next_lifting_no ?? '' });
  const secondTrade = h('input', { type: 'text', class: 'mono', value: t.next_trade_number || '' });
  const secondMonth = h('select', {}, options(monthOpts, l.effective_month));
  const noteInput = h('input', { type: 'text', placeholder: 'Optional split note' });
  const preview = h('div', { class: 'term-modal-preview' });

  secondLiftNo.addEventListener('change', () => {
    const n = Number(secondLiftNo.value.trim());
    if (Number.isInteger(n) && n > 0 && t.display_stem && /^Z[PS]\d+$/.test(t.display_stem)) {
      const cur = secondTrade.value.trim();
      if (!cur || cur.startsWith(`${t.display_stem}.`)) {
        secondTrade.value = `${t.display_stem}.${String(n).padStart(3, '0')}`;
      }
    }
  });

  function updatePreview() {
    const q1 = parseNumber(firstQty.value);
    if (!q1 || Number.isNaN(q1) || q1 <= 0 || q1 >= total) {
      setChildren(preview, h('span', { style: { color: 'var(--danger)' } }, `Enter an amount between 0 and ${fmtQty(total, unit)} for the first leg.`));
      return;
    }
    const q2 = Math.round((total - q1) * 10000) / 10000;
    setChildren(preview,
      h('div', { class: 'pv-row' },
        h('span', {}, `Keep on ${l.trade_number || `#${l.lifting_no ?? '1'}`} (${shortMonthName(firstMonth.value)})`),
        h('b', {}, fmtQty(q1, unit))),
      h('div', { class: 'pv-row' },
        h('span', {}, `Split onto ${secondTrade.value || `#${secondLiftNo.value || '2'}`} (${shortMonthName(secondMonth.value)})`),
        h('b', { style: { color: 'var(--accent)' } }, fmtQty(q2, unit))),
      h('div', { class: 'pv-row muted' },
        h('span', {}, `Total on movement ${l.move_code}`),
        h('span', {}, `${fmtQty(total, unit)} (unchanged)`)));
  }

  firstQty.addEventListener('input', updatePreview);
  firstMonth.addEventListener('change', updatePreview);
  secondLiftNo.addEventListener('input', updatePreview);
  secondTrade.addEventListener('input', updatePreview);
  secondMonth.addEventListener('change', updatePreview);
  updatePreview();

  openModal({
    title: `Split Lifting — ${termTitle(t)} (${l.move_code})`,
    body: h('div', {},
      h('div', { class: 'note' },
        `Splits ${fmtQty(total, unit)} on ${l.move_code} (${fmtDate(l.move_date, true)}) into two deal legs on the same physical movement — e.g. finishing one deal/month and putting the remainder on the next.`),
      h('div', { class: 'form-grid' },
        h('div', { class: 'f span2' }, h('label', {}, `Keep on ${l.trade_number || 'first leg'} (${unit.toLowerCase()})`), firstQty),
        h('div', { class: 'f span2' }, h('label', {}, 'First leg quota month'), firstMonth),
        h('div', { class: 'f' }, h('label', {}, 'Second leg lifting #'), secondLiftNo),
        h('div', { class: 'f span2' }, h('label', {}, 'Second leg trade #'), secondTrade),
        h('div', { class: 'f' }, h('label', {}, 'Second quota month'), secondMonth),
        h('div', { class: 'f span4' }, h('label', {}, 'Note'), noteInput)),
      preview),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Split deal leg',
        primary: true,
        run: async () => {
          const q1 = parseNumber(firstQty.value);
          if (!q1 || Number.isNaN(q1) || q1 <= 0 || q1 >= total) {
            throw new Error(`First leg must be between 0 and ${total}`);
          }
          const liftNoRaw = secondLiftNo.value.trim();
          await post(`/deals/${l.deal_id}/split-term`, {
            term_stem: t.term_stem,
            first_qty: q1,
            first_term_month: firstMonth.value,
            second_lifting_no: liftNoRaw === '' ? null : Number(liftNoRaw),
            second_trade_number: secondTrade.value.trim() || null,
            second_term_month: secondMonth.value,
            note: noteInput.value.trim() || null,
          });
          expanded.add(t.term_stem);
          toast(`Split ${l.move_code} into ${fmtQty(q1, unit)} + ${fmtQty(Math.round((total - q1) * 10000) / 10000, unit)}`);
          await refreshBoard();
          await showTerms();
        },
      },
    ],
  });
}

/** Schedule a brand-new movement pre-populated from the term contract. */
function scheduleLiftingModal(t) {
  const targetM = (t.period_status === 'upcoming' && t.start_month) ? t.start_month : shownTermMonth();
  const targetMoEntry = (t.months_overview || []).find((x) => x.month === targetM);
  const unit = targetMoEntry?.effective_unit || t.month_detail.effective_unit || t.monthly_unit || 'KB';
  const remBbl = targetMoEntry?.missing_qty ? null : targetMoEntry?.remaining_bbl;

  let defaultQty = '';
  if (t.last_lifting_qty > 0 && t.last_lifting_unit === unit && remBbl > t.last_lifting_qty * t.parcel_factors?.[unit]) {
    defaultQty = String(t.last_lifting_qty);
  } else if (remBbl != null && remBbl > 0.5) {
    defaultQty = String(bblToUnitQty(remBbl, unit, t.grade));
  } else if (!targetMoEntry && t.monthly_qty != null && t.period_status === 'upcoming') {
    defaultQty = String(t.monthly_qty);
  }

  const defaultDate = today().slice(0, 7) === targetM ? today() : `${targetM}-01`;
  const qMonths = nearbyMonths(targetM, [shownTermMonth()]);

  const f = {
    move_date: h('input', { type: 'date', value: defaultDate }),
    term_month: h('select', {}, options(qMonths.map((x) => [x, monthName(x)]), targetM)),
    lifting_no: h('input', { type: 'text', class: 'num', value: t.next_lifting_no ?? '' }),
    trade_number: h('input', { type: 'text', class: 'mono', value: t.next_trade_number || '', placeholder: 'Optional' }),
    contract_qty: h('input', { type: 'text', class: 'num', value: defaultQty, placeholder: 'nominated qty', inputmode: 'decimal' }),
    contract_unit: h('select', {}, options(state.meta.units, unit)),
    movement_type: h('select', {}, options(state.meta.movement_types, t.default_movement_type || 'BARGE')),
    location: h('select', {}, options(state.meta.locations, t.default_location || 'BOSTCO')),
    incoterm: h('select', {}, options(state.meta.incoterms, t.incoterm || '', { blank: true })),
    transport: h('input', { type: 'text', placeholder: 'TBN' }),
    description: h('input', { type: 'text', placeholder: 'Auto-filled if left blank' }),
  };

  const parcelChips = h('div', { class: 'term-quick-chips' });
  const balance = h('div', { class: 'tc-modal-balance', role: 'status' });
  function previewParcel() {
    const quota = f.term_month.value;
    const x = t.months_overview.find(entry => entry.month === quota);
    const u = f.contract_unit.value, n = parseNumber(f.contract_qty.value);
    const factor = t.parcel_factors?.[u];
    const chip = (label, qty, kind = u) => h('button', { type: 'button', class: 'btn xs',
      onclick: () => { f.contract_qty.value = String(qty); f.contract_unit.value = kind; previewParcel(); } },
      `${label} (${fmtQty(qty, kind)})`);
    const convert = bbl => bblToUnitQty(bbl, u, t.grade?.split(', ')[0]);
    setChildren(parcelChips,
      x?.remaining_bbl > .5 && !x.missing_qty ? chip('Remaining', convert(x.remaining_bbl)) : null,
      x?.monthly_bbl > 0 ? [chip('½ month', convert(x.monthly_bbl / 2)), chip('⅓ month', convert(x.monthly_bbl / 3))] : null,
      t.last_lifting_qty > 0 && t.last_lifting_unit ? chip('Last lifting', t.last_lifting_qty, t.last_lifting_unit) : null);
    const after = n > 0 && factor && x ? coverage(x, n * factor, t.tolerance_pct) : null;
    setChildren(balance, h('b', {}, monthName(quota)),
      !x ? 'Open this quota month to see its balance.' :
        x.monthly_bbl == null ? 'No monthly target.' :
        [`${fmtNum(x.nominated_bbl)} nominated / ${fmtNum(x.monthly_bbl)} target · `,
          after ? h('strong', { class: after.state === 'over' ? 'neg' : '' },
            `After lifting: ${fmtNum(after.nominated)} bbl · ${statusText(after)}`) : statusText(coverage(x))],
      ['MT', 'CARS'].includes(u) && factor ? ` · est. ${factor} bbl/${u}` : null);
  }
  f.contract_qty.addEventListener('input', previewParcel);
  f.contract_unit.addEventListener('change', previewParcel);
  let manualQuota = false;
  f.term_month.addEventListener('change', () => { manualQuota = true; previewParcel(); });
  previewParcel();

  f.move_date.addEventListener('change', () => {
    const ym = f.move_date.value?.slice(0, 7);
    if (ym && !manualQuota) {
      if (![...f.term_month.options].some(o => o.value === ym))
        f.term_month.append(h('option', { value: ym }, monthName(ym)));
      f.term_month.value = ym;
    }
    previewParcel();
  });

  f.lifting_no.addEventListener('change', () => {
    const n = Number(f.lifting_no.value.trim());
    if (Number.isInteger(n) && n > 0 && t.display_stem && /^Z[PS]\d+$/.test(t.display_stem)) {
      if (!f.trade_number.value || f.trade_number.value.startsWith(`${t.display_stem}.`)) {
        f.trade_number.value = `${t.display_stem}.${String(n).padStart(3, '0')}`;
      }
    }
  });

  const submit = async (openAfter) => {
    const qty = parseNumber(f.contract_qty.value);
    if (Number.isNaN(qty) || (qty != null && qty < 0)) throw new Error('Quantity is not a valid number');
    const liftRaw = f.lifting_no.value.trim();
    let created;
    try { created = await post(`/terms/${encodeURIComponent(t.term_stem)}/schedule`, {
      move_date: f.move_date.value,
      term_month: f.term_month.value,
      term_lifting_no: liftRaw === '' ? null : Number(liftRaw),
      trade_number: f.trade_number.value.trim() || null,
      contract_qty: qty,
      contract_unit: f.contract_unit.value,
      movement_type: f.movement_type.value,
      location: f.location.value,
      incoterm: f.incoterm.value || null,
      transport: f.transport.value.trim() || null,
      description: f.description.value.trim() || null,
    }); } catch (err) {
      const match = err.data?.detail;
      if (!match?.movement_id) throw err;
      toast(match.message, { kind: 'warn', action: { label: `Open ${match.move_code}`, run: () => { close(); openMovement(match.movement_id, match.deal_id); } } });
      return true;
    }
    const newStem = created.deals?.[0]?.term_stem || t.term_stem;
    expanded.delete(t.term_stem);
    expanded.add(newStem);
    toast(`Scheduled ${created.move_code} on ${termTitle(t)}`);
    await refreshBoard();
    if (openAfter) openMovement(created.id);
    else await showTerms();
  };

  const matches = h('div', { class: 'term-modal-preview' });
  function showMatches() {
    const trade = f.trade_number.value.trim().toUpperCase();
    const no = f.lifting_no.value.trim();
    const candidates = [];
    for (const m of state.board?.movements || []) for (const d of m.deals || []) {
      const exact = (trade && d.trade_number?.toUpperCase() === trade)
        || (no && d.term_stem === t.term_stem && d.term_lifting_no === Number(no));
      const related = (!d.term_stem || d.term_stem === t.term_stem) && m.move_date === f.move_date.value
        && d.side === t.side && d.counterparty?.toLowerCase() === t.counterparty?.toLowerCase()
        && d.grade && (t.grade || '').split(', ').includes(d.grade);
      if (exact || related) candidates.push({ m, d, exact });
    }
    candidates.sort((a, b) => Number(!!b.exact) - Number(!!a.exact));
    matches.hidden = !candidates.length;
    setChildren(matches, candidates.map(({ m, d, exact }) => h('div', { class: 'pv-row' },
      h('span', {}, `${exact ? 'Existing lifting' : 'Possible match'}: ${m.move_code} · ${fmtDate(m.move_date)} · ${d.trade_number || fmtQty(d.contract_qty, d.contract_unit)}`),
      h('button', { class: 'btn xs', onclick: () => { close(); openMovement(m.id, d.id); } }, 'Open'),
      !d.term_stem ? h('button', { class: 'btn xs', onclick: () => { close(); attachMovementModal(t, d.id); } }, 'Link this leg') : null)));
  }
  for (const el of [f.trade_number, f.lifting_no, f.move_date]) el.addEventListener('input', showMatches);
  f.lifting_no.addEventListener('change', showMatches);
  showMatches();
  const close = openModal({
    title: `Schedule Lifting — ${termTitle(t)}`,
    body: h('div', {},
      balance, matches,
      h('div', { class: 'form-grid' },
        h('div', { class: 'f' }, h('label', {}, 'Move date'), f.move_date),
        h('div', { class: 'f' }, h('label', {}, 'Quota month'), f.term_month),
        h('div', { class: 'f' }, h('label', {}, 'Lifting #'), f.lifting_no),
        h('div', { class: 'f' }, h('label', {}, 'Trade #'), f.trade_number),
        h('div', { class: 'f span2' }, h('label', {}, 'Nominated qty'), f.contract_qty, parcelChips),
        h('div', { class: 'f' }, h('label', {}, 'Unit'), f.contract_unit),
        h('div', { class: 'f' }, h('label', {}, 'Incoterm'), f.incoterm),
        h('div', { class: 'f' }, h('label', {}, 'Type'), f.movement_type),
        h('div', { class: 'f' }, h('label', {}, 'Location'), f.location),
        h('div', { class: 'f span2' }, h('label', {}, 'Transport'), f.transport),
        h('div', { class: 'f span4' }, h('label', {}, 'Description'), f.description))),
    actions: [
      { label: 'Cancel' },
      { label: 'Schedule & open →', run: () => submit(true) },
      { label: 'Schedule lifting', primary: true, run: () => submit(false) },
    ],
  });
}

/** Attach an already-scheduled movement or unlinked deal leg on the board to this term contract. */
function attachMovementModal(t, selectedDealId = null) {
  const movements = [...(state.board?.movements || [])].sort((a, b) => b.move_date.localeCompare(a.move_date));
  const candidates = [];
  const cpFirst = (t.counterparty || '').toLowerCase().split(/\s+/)[0];

  for (const m of movements) {
    if (!m.deals.length) {
      candidates.push({
        key: `m:${m.id}`,
        movement_id: m.id,
        deal_id: null,
        move_date: m.move_date,
        matched: false,
        score: (m.move_date.slice(0, 7) === shownTermMonth() ? 2 : 0),
        label: `${m.move_code} · ${fmtDate(m.move_date, true)} · ${(m.description || 'Untitled').split('\n')[0]} (no deal leg yet)`,
      });
    } else {
      for (const d of m.deals) {
        if (d.term_stem === t.term_stem) continue;
        let score = 0;
        const cpHit = !!(cpFirst && d.counterparty && d.counterparty.toLowerCase().includes(cpFirst));
        const gradeHit = !!(t.grade && d.grade && t.grade.includes(d.grade));
        if (m.move_date.slice(0, 7) === shownTermMonth()) score += 2;
        if (!d.term_stem) score += 2;
        if (cpHit) score += 6;
        if (gradeHit) score += 3;
        if (t.side && d.side === t.side) score += 2;
        candidates.push({
          key: `d:${d.id}`,
          movement_id: m.id,
          deal_id: d.id,
          expected_term_stem: d.term_stem || null,
          move_date: m.move_date,
          matched: !d.term_stem && (cpHit || (gradeHit && d.side === t.side)),
          score,
          label: [
            d.counterparty || '—',
            d.grade || null,
            d.side,
            d.contract_qty != null ? fmtQty(d.contract_qty, d.contract_unit) : 'no qty',
            `${fmtDate(m.move_date, true)} (${m.move_code})`,
            d.trade_number ? `#${d.trade_number}` : null,
            d.term_stem ? `relink from ${d.term_stem}` : null,
          ].filter(Boolean).join(' · '),
        });
      }
    }
  }
  candidates.sort((a, b) => b.score - a.score || b.move_date.localeCompare(a.move_date));

  if (!candidates.length) {
    toast('No unlinked movements found on the schedule', { kind: 'warn' });
    return;
  }

  const m = shownTermMonth();
  const qMonths = nearbyMonths(m);
  const pickSel = h('select', {});
  const onlyMatchingCheck = h('input', {
    type: 'checkbox',
    checked: !selectedDealId && candidates.some((c) => c.matched),
  });

  function populateCandidates() {
    const subset = onlyMatchingCheck.checked ? candidates.filter((c) => c.matched) : candidates;
    const shown = subset.length ? subset : candidates;
    const chosen = shown.find((c) => c.deal_id === selectedDealId && selectedDealId != null);
    setChildren(pickSel, options(shown.map((c) => [c.key, c.label]), chosen?.key || shown[0]?.key));
  }
  onlyMatchingCheck.addEventListener('change', populateCandidates);
  populateCandidates();

  const liftNo = h('input', { type: 'text', class: 'num', value: t.next_lifting_no ?? '' });
  const qMonth = h('select', {}, options([['', 'Use movement date\'s month'], ...qMonths.map((x) => [x, monthName(x)])], ''));
  const assignTrade = h('input', { type: 'checkbox', checked: !!t.next_trade_number });

  openModal({
    title: `Link Existing Movement — ${termTitle(t)}`,
    body: h('div', { class: 'form-grid' },
      candidates.some((c) => c.matched) ? h('div', { class: 'f span4' },
        h('label', { class: 'check-label' }, onlyMatchingCheck, `Show matching ${termTitle(t)} movements first`)) : null,
      h('div', { class: 'f span4' }, h('label', {}, 'Movement / Deal leg'), pickSel),
      h('div', { class: 'f' }, h('label', {}, 'Lifting #'), liftNo),
      h('div', { class: 'f span2' }, h('label', {}, 'Quota month'), qMonth),
      t.next_trade_number && t.display_stem ? h('div', { class: 'f span4' },
        h('label', { class: 'check-label' }, assignTrade, `Fill trade # as ${t.display_stem}.NNN if currently blank`)) : null),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Link to contract',
        primary: true,
        run: async () => {
          const chosen = candidates.find((c) => c.key === pickSel.value);
          if (!chosen) return;
          const liftRaw = liftNo.value.trim();
          const updatedMov = await post(`/terms/${encodeURIComponent(t.term_stem)}/attach`, {
            deal_id: chosen.deal_id,
            expected_term_stem: chosen.expected_term_stem || null,
            movement_id: chosen.deal_id ? null : chosen.movement_id,
            term_lifting_no: liftRaw === '' ? null : Number(liftRaw),
            term_month: qMonth.value || null,
            assign_trade_number: assignTrade.checked,
          });
          const newStem = updatedMov?.deals?.find((d) => (chosen.deal_id ? d.id === chosen.deal_id : true))?.term_stem || t.term_stem;
          expanded.delete(t.term_stem);
          expanded.add(newStem);
          toast(`Linked movement to ${termTitle(t)}`);
          await refreshBoard();
          await showTerms();
        },
      },
    ],
  });
}
