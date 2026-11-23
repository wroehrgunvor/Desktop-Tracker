// The To Do tab: every open action in the order it is needed, the month's liftings against each term
// contract's monthly volume, and documents still waiting to be linked to a movement.
import { get, post, put, del } from './api.js';
import { state, on, refreshBoard } from './state.js';
import { h, fmtNum, fmtDate, fmtDateTime, fmtDay, daysBetween, options, toast, stageName, parseNumber, parseISO } from './util.js';
import { confirmDialog } from './modals.js';
import { openDoc } from './drawer.js';
import { readDocument, canRead } from './intake.js';
import { typeChip, gradeWord } from './colorkey.js';

const root = () => document.getElementById('view-todo');
let els = null;
let data = null;       // { todo, terms, docs } as last loaded
let who = 'all';       // whose actions the list shows: all | us | them — or 'done', the lines ticked off by hand
let ticks = 0;         // counts lines being ticked off or put back, so a reload that started earlier does not undo one on screen
let month = null;      // the month Term contracts shows, YYYY-MM; null = this month
const expanded = new Set();
let matches = null;

export function initTodo() {
  els = {
    list: h('div', { class: 'panel' }),
    terms: h('div', { class: 'panel fit' }),
    docs: h('div', { class: 'panel' }),
  };
  root().append(h('div', { class: 'todo-layout' },
    h('div', { class: 'col' }, els.list),
    h('div', { class: 'col' }, els.terms, els.docs)));
  on('board', () => { if (state.view === 'todo') showTodo(); });
}

export async function showTodo() {
  try {
    const at = ticks;
    const [todo, terms, docs] = await Promise.all([get('/todo'), get(termsUrl()), get('/documents?unassigned=true')]);
    // a line ticked while this was loading: the list the tick came back with is the newer one
    data = { todo: at === ticks ? todo : data.todo, terms, docs };
    renderList();
    // the list reloads by itself now and then: not while a monthly volume is being typed
    if (!document.activeElement?.closest?.('.term-vol')) renderTerms();
    renderDocs();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

const openMovement = (id) => document.dispatchEvent(new CustomEvent('open-movement', { detail: id }));
const openTermTab = (stem = null) => document.dispatchEvent(new CustomEvent('open-term', { detail: { month: shownMonth(), stem } }));
const today = () => data?.todo.today || state.meta.today;

// ---------------------------------------------------------------- the list

const GROUPS = [
  ['overdue', 'Overdue'], ['today', 'Today'], ['tomorrow', 'Tomorrow'], ['week', 'This week'], ['later', 'Later'],
  ['closeout', 'To close out', 'already moved — still open'],
];

/** Tick a line off by hand (HELM cannot know a COA was sent), or put a ticked-off line back. */
async function setDone(x, done) {
  try {
    ticks += 1;
    const todo = await post(done ? '/todo/done' : '/todo/reopen', { movement_id: x.movement_id, line: x.line });
    ticks += 1;
    data.todo = todo;
    if (who === 'done' && !data.todo.done.length) who = 'all';
    renderList();
    if (done) toast(`Done: ${x.text}`, { action: { label: 'Undo', run: () => setDone(x, false) } });
  } catch (err) {
    toast(err.message, { kind: 'error' });
    showTodo();
  }
}

function todoRow(x, same) {
  const late = x.group === 'overdue' ? daysBetween(x.due, today()) : 0;
  const age = x.group === 'closeout' ? daysBetween(x.move_date, today()) : 0;
  const stamp = x.done ? `${fmtDateTime(x.done.at)}${x.done.by ? ` · ${x.done.by}` : ''}` : '';
  return h('tr', {
    class: `${same ? 'same' : ''} ${x.is_potential ? 'tentative' : ''} ${x.done ? 'done' : ''}`,
    title: `${x.move_code} — click to open it`,
    onclick: () => openMovement(x.movement_id),
  },
    h('td', { class: 'tick' }, h('button', {
      class: 'todo-check',
      title: x.done ? `Ticked off ${stamp} — click to put it back on the list` : 'Mark done: takes this line off the list',
      'aria-label': x.done ? 'Put back on the list' : 'Mark done',
      onclick: (e) => { e.stopPropagation(); e.currentTarget.blur(); setDone(x, !x.done); },
    }, '✓')),
    h('td', { class: 'date-cell' }, fmtDay(x.due),
      late ? h('span', { class: 'age-badge warn', title: `Needed ${late} day${late > 1 ? 's' : ''} ago` }, `${late}d late`) : null,
      age ? h('span', { class: `age-badge ${age >= 14 ? 'warn' : ''}`, title: `${age} day${age > 1 ? 's' : ''} since it moved` }, `${age}d`) : null),
    h('td', {}, h('span', { class: `who ${x.by}`, title: x.by === 'us' ? 'Ours to do' : 'Waiting on the counterparty' }, x.by === 'us' ? 'Us' : 'Waiting')),
    h('td', { class: 'what', title: x.detail || null },
      x.severity ? h('span', { class: `status ${x.severity}` }, x.text) : h('span', { class: 'txt' }, x.text),
      x.done ? h('span', { class: 'done-by' }, stamp) : null),
    // a movement with several lines is named once
    h('td', { class: 'mv' }, same ? null : h('div', { class: 'mv-line', title: [x.move_code, x.description, x.transport].filter(Boolean).join(' · ') },
      h('span', { class: 'mv-date' }, fmtDate(x.move_date)),
      h('span', { class: 't' }, x.description || x.move_code),
      typeChip(x.movement_type),
      x.transport ? h('span', { class: 'tr muted small' }, x.transport) : null)),
    h('td', { class: 'pw-cp', title: same ? null : x.counterparties.join(', ') }, same ? null : x.counterparties.join(', ')));
}

function renderList() {
  const items = data.todo.items;
  const ticked = data.todo.done;
  const shown = who === 'done' ? ticked : items.filter((x) => who === 'all' || x.by === who);
  const rows = [];
  for (const [group, label, note] of GROUPS) {
    const part = shown.filter((x) => x.group === group);
    if (!part.length) continue;
    rows.push(h('tr', { class: `todo-group g-${group}` }, h('td', { colspan: 6 },
      h('b', {}, label), h('span', { class: 'n' }, part.length),
      note ? h('span', { class: 'small muted' }, note) : null)));
    let prev = null;
    for (const x of part) {
      rows.push(todoRow(x, x.movement_id === prev));
      prev = x.movement_id;
    }
  }
  const count = (by) => (by === 'done' ? ticked : items.filter((x) => by === 'all' || x.by === by)).length;
  const pick = (key, label, title) => h('button', {
    class: `btn xs ${who === key ? 'primary' : ''} ${key === 'done' ? 'done-pick' : ''}`, title,
    onclick: () => { who = key; renderList(); },
  }, `${label} ${count(key)}`);
  els.list.replaceChildren(
    h('h3', {}, `To do (${items.length})`,
      h('span', { class: 'small muted' }, 'in the order it is needed · a line goes when its data is in, or tick it off with ✓ · click a line to open its movement'),
      h('span', { class: 'todo-filter' },
        pick('all', 'All', 'Every open action'),
        pick('us', 'Ours', 'What we have to do'),
        pick('them', 'Waiting', 'What we are waiting on a counterparty for'),
        pick('done', 'Done', 'Lines ticked off by hand that would otherwise still be on the list — click a ✓ to put its line back'))),
    h('div', { class: 'scroll' }, rows.length
      ? h('table', { class: 'grid todo-grid' },
          h('thead', {}, h('tr', {}, ['', 'Needed by', 'Who', 'What', 'Movement', 'Counterparty'].map((x) => h('th', {}, x)))),
          h('tbody', {}, rows))
      : h('div', { class: 'empty' }, who === 'done' ? 'Nothing is ticked off.'
        : items.length ? 'Nothing here.' : '✓ Nothing to do. (Movements before the date set in Settings are not tracked.)')));
}

// ---------------------------------------------------------------- term contracts

const shownMonth = () => month || today().slice(0, 7);
const termsUrl = () => `/terms?month=${shownMonth()}`;
const monthName = (m) => parseISO(`${m}-01`).toLocaleString('en-US', { month: 'short', year: 'numeric' });

function stepMonth(n) {
  const d = parseISO(`${shownMonth()}-01`);
  d.setMonth(d.getMonth() + n);
  month = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
  loadTerms();
}

async function loadTerms() {
  try {
    data.terms = await get(termsUrl());
    renderTerms();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

async function saveVolume(t, qtyEl, unitEl) {
  const md = t.month_detail || {};
  const fallback = md.effective_qty ?? t.monthly_qty ?? '';
  const qty = parseNumber(qtyEl.value);
  if (Number.isNaN(qty)) { toast(`${qtyEl.value} is not a number`, { kind: 'error' }); qtyEl.value = fallback; return; }
  if (qty == null && fallback === '') return; // only the unit was changed, on a contract with no volume yet
  try {
    if (md.is_override) {
      await put(`/terms/${encodeURIComponent(t.term_stem)}/months/${shownMonth()}`, {
        target_qty: qty, target_unit: unitEl.value, notes: md.notes,
      });
    } else {
      await put(`/terms/${encodeURIComponent(t.term_stem)}`, { monthly_qty: qty, monthly_unit: unitEl.value });
    }
    await loadTerms();
  } catch (err) {
    toast(err.message, { kind: 'error' });
    qtyEl.value = fallback;
  }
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

/** What is left of the monthly volume once the month's liftings, done and scheduled, are taken off.
 *  Months within the contract's specified ±% tolerance are satisfied (never flagged over or under). */
function leftCell(t) {
  const mo = t.month;
  const md = t.month_detail || {};
  if (mo.monthly_bbl == null) return h('td', { class: 'num' });
  const share = (v) => `${Math.min(100, Math.max(0, mo.monthly_bbl > 0 ? (v / mo.monthly_bbl * 100) : 0))}%`;
  const zero = Math.abs(mo.remaining_bbl) <= 0.5;
  const satisfied = zero || !!md.within_tolerance;
  const over = !satisfied && mo.remaining_bbl < -0.5;
  const allLifted = satisfied && mo.lifted_bbl > 0 && mo.scheduled_bbl === 0;
  const label = allLifted ? '✓ Complete'
    : satisfied ? '✓ Scheduled'
    : over ? `${fmtNum(-mo.remaining_bbl)} over`
    : fmtNum(mo.remaining_bbl);
  const tip = [
    `${fmtNum(mo.lifted_bbl)} lifted + ${fmtNum(mo.scheduled_bbl)} scheduled, of ${fmtNum(mo.monthly_bbl)} bbl for the month`,
    md.tolerance_bbl != null
      ? `±${t.tolerance_pct}% tolerance (±${fmtNum(md.tolerance_bbl)} bbl)${md.within_tolerance && !zero ? ' — satisfied within tolerance' : ''}`
      : null,
  ].filter(Boolean).join('\n');
  return h('td', {
    class: `num left ${over ? 'over' : satisfied ? 'done-zero' : ''}`,
    title: tip,
  },
    label,
    h('div', { class: 'term-bar' },
      h('i', { class: 'done', style: { width: share(mo.lifted_bbl) } }),
      h('i', { class: 'plan', style: { width: share(mo.scheduled_bbl) } })));
}

function termRows(t) {
  const open = expanded.has(t.term_stem);
  const mo = t.month;
  const md = t.month_detail || {};
  const effQty = md.effective_qty ?? t.monthly_qty;
  const effUnit = md.effective_unit || t.monthly_unit || 'KB';
  const stop = (e) => e.stopPropagation();
  const unit = h('select', { class: 'term-unit', title: 'Unit of the monthly volume', onclick: stop },
    options(state.meta.units.map((u) => [u, u.toLowerCase()]), effUnit));
  const qty = h('input', {
    class: 'term-qty', value: effQty ?? '', placeholder: 'set', inputmode: 'decimal', onclick: stop,
    title: md.is_override
      ? `Custom target for ${monthName(mo.month)} (manage overrides & shifts on the Term Contracts tab)`
      : 'What the contract commits to each month. Enter saves it; emptied, it is cleared.',
    onkeydown: (e) => {
      if (e.key === 'Enter') qty.blur();
      if (e.key === 'Escape') qty.value = effQty ?? '';
    },
  });
  qty.addEventListener('change', () => saveVolume(t, qty, unit));
  unit.addEventListener('change', () => saveVolume(t, qty, unit));
  const subParts = [
    t.display_stem ? h('span', { class: 'mono' }, `#${t.display_stem}`) : null,
    t.tolerance_pct != null ? h('span', {}, `±${t.tolerance_pct}%`) : null,
  ].filter(Boolean);
  const rows = [h('tr', {
    class: open ? 'open' : '',
    title: open ? 'Click to collapse' : 'Click to list the liftings',
    onclick: () => { open ? expanded.delete(t.term_stem) : expanded.add(t.term_stem); renderTerms(); },
  },
    h('td', { class: 'term-name' },
      h('div', { style: { display: 'flex', alignItems: 'center', gap: '5px', flexWrap: 'wrap' } },
        h('span', { class: 'caret' }, open ? '▾' : '▸'),
        h('b', { style: { marginLeft: 0 } }, t.counterparty || t.display_stem || '—'),
        gradeWord(t.grade),
        h('span', { class: `side side-${t.side}` }, t.side)),
      subParts.length ? h('div', { class: 'term-sub' }, subParts) : null),
    h('td', { class: 'term-vol' }, qty, unit),
    h('td', { class: 'num' }, mo.liftings ? fmtNum(mo.lifted_bbl) : ''),
    h('td', { class: 'num' }, mo.liftings ? fmtNum(mo.scheduled_bbl) : ''),
    leftCell(t))];
  if (open) {
    rows.push(h('tr', { class: 'lifts' }, h('td', { colspan: 5 },
      h('div', { class: 'small muted', style: { display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '4px' } },
        h('span', {},
          `${t.lifting_count} lifting${t.lifting_count === 1 ? '' : 's'} in HELM, ${fmtNum(t.total_bbl)} bbl in all`,
          t.missing_numbers.length ? ` · not in HELM: #${ranges(t.missing_numbers)}` : ''),
        h('button', {
          class: 'btn xs',
          style: { marginLeft: 'auto' },
          onclick: (e) => { e.stopPropagation(); openTermTab(t.term_stem); },
        }, 'Shift / schedule →')),
      t.liftings.length ? h('table', { class: 'sub' },
        h('thead', {}, h('tr', {}, ['Lifting', 'Trade #', 'Date', 'Stage', '≈ bbl', 'Movement'].map((x) => h('th', {}, x)))),
        h('tbody', {}, t.liftings.map((l) => h('tr', {
          class: (l.effective_month || l.move_date.slice(0, 7)) === mo.month ? 'in-month' : '',
          style: { cursor: 'pointer' }, title: 'Open this movement',
          onclick: (e) => { e.stopPropagation(); openMovement(l.movement_id); },
        },
          h('td', {}, l.lifting_no == null ? '' : `#${l.lifting_no}`),
          h('td', { class: 'mono' }, l.trade_number || ''),
          h('td', {}, fmtDate(l.move_date, true)),
          h('td', {}, h('span', { class: `pill stage stage-${l.stage}` }, stageName(l.stage))),
          h('td', { class: 'num' }, fmtNum(l.bbl_equiv)),
          h('td', {}, (l.description || l.move_code).split('\n')[0]))))) : null)));
  }
  return rows;
}

function renderTerms() {
  const terms = (data.terms || []).filter((t) => !t.archived && (t.period_status || 'active') === 'active');
  const name = monthName(shownMonth());
  els.terms.replaceChildren(
    h('h3', {}, 'Term contracts',
      h('span', { class: 'month-step' },
        h('button', { class: 'btn xs', title: 'The month before', onclick: () => stepMonth(-1) }, '‹'),
        h('b', {}, name),
        h('button', { class: 'btn xs', title: 'The month after', onclick: () => stepMonth(1) }, '›')),
      h('button', {
        class: 'btn xs',
        style: { marginLeft: 'auto' },
        title: 'Open the Term Contracts tab to see upcoming contracts, add new ones, shift volume, or schedule liftings (press 4)',
        onclick: () => openTermTab(),
      }, 'Manage terms →')),
    h('div', { class: 'scroll' }, terms.length
      ? h('table', { class: 'grid term-grid' },
          h('thead', {}, h('tr', {},
            h('th', {}, 'Counterparty & Grade'),
            h('th', {}, 'Monthly volume'),
            h('th', { class: 'num', title: `Liftings counting toward ${name} that have moved (In Progress or Actualized), at their nominated quantity` }, 'Lifted ≈ bbl'),
            h('th', { class: 'num', title: `Liftings counting toward ${name} still to move, at their nominated quantity` }, 'Scheduled'),
            h('th', { class: 'num', title: 'The monthly target less what is lifted and scheduled (satisfied when within ±% tolerance)' }, 'Status / Left'))),
          h('tbody', {}, terms.map(termRows)))
      : h('div', { class: 'empty' }, 'No active term contracts for this month. Click "Manage terms →" to view upcoming contracts or add a new one.')));
}

// ---------------------------------------------------------------- documents waiting for a movement

function movementOptions() {
  const ms = [...(state.board?.movements || [])].sort((a, b) => b.move_date.localeCompare(a.move_date));
  return ms.map((m) => [m.id, `${m.move_code} · ${fmtDate(m.move_date)} · ${(m.description || '').split('\n')[0].slice(0, 50)}`]);
}

function renderDocs() {
  const docs = data.docs;
  els.docs.classList.toggle('hidden', !docs.length); // nothing waiting: the panel is not there
  if (!docs.length) return;
  const movOpts = movementOptions();
  const list = docs.map((d) => {
    const match = matches?.find((m) => m.document_id === d.id);
    return h('div', { class: 'match-card' },
      h('div', { class: 'doc-row', style: { borderTop: 0 } },
        h('select', {
          onchange: async (e) => {
            try { await put(`/documents/${d.id}`, { doc_type: e.target.value }); } catch (err) { toast(err.message, { kind: 'error' }); }
          },
        }, options(state.meta.doc_types, d.doc_type)),
        h('span', { class: 'fname', title: d.rel_path }, d.filename),
        canRead(d.filename)
          ? h('button', { class: 'btn xs', title: 'Read this email or PDF: find its movement and what it would change', onclick: () => readDocument(d.id) }, 'Read')
          : null,
        h('button', { class: 'btn xs primary', onclick: () => openDoc(d.id) }, 'Open'),
        h('button', {
          class: 'btn xs danger', title: 'Delete file from vault',
          onclick: async () => {
            if (!(await confirmDialog(`Delete ${d.filename} from the document vault?`, { okLabel: 'Delete', danger: true }))) return;
            try { await del(`/documents/${d.id}`); await refreshAll(); } catch (err) { toast(err.message, { kind: 'error' }); }
          },
        }, '×')),
      h('div', { class: 'doc-row', style: { borderTop: 0 } },
        h('span', { class: 'small muted' }, 'Link to'),
        h('select', {
          style: { flex: 1, width: 'auto' },
          onchange: async (e) => { if (e.target.value) await assign(d.id, Number(e.target.value)); },
        }, options(movOpts, '', { blank: true, blankLabel: 'choose movement…' }))),
      match ? renderMatch(match) : null);
  });
  els.docs.replaceChildren(
    h('h3', {}, `Documents with no movement (${docs.length})`,
      h('div', { style: { marginLeft: 'auto', display: 'flex', gap: '6px' } },
        matches?.some((m) => m.candidates.length) ? h('button', { class: 'btn xs', onclick: applyAllMatches }, 'Link best') : null,
        h('button', { class: 'btn xs primary', title: 'Look in each file for a linkage, T4 # or trade # and suggest its movement', onclick: runAutoMatch }, 'Auto-Match'))),
    h('div', { class: 'scroll', style: { padding: '2px 10px 8px' } }, list));
}

function renderMatch(match) {
  const keys = Object.entries(match.keys).filter(([, v]) => v.length).map(([k, v]) => `${k}: ${v.join(', ')}`).join(' · ');
  return h('div', { style: { marginTop: '4px' } },
    h('div', { class: 'keys' }, keys ? `Found in ${match.source} — ${keys}` : `No Linkage / T4 / Trade # found in ${match.source}`),
    match.candidates.map((c) => h('div', { class: 'cand' },
      h('span', { class: 'score', title: 'match score' }, c.score),
      h('span', { class: 'mono' }, c.move_code),
      h('span', {}, fmtDate(c.move_date)),
      h('span', { class: 'small muted', style: { flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, `${c.hits.join(', ')} — ${(c.description || '').split('\n')[0]}`),
      h('button', { class: 'btn xs primary', onclick: () => assign(match.document_id, c.movement_id, match.suggested_doc_type) }, 'Link'))));
}

async function assign(docId, movementId, docType) {
  try {
    const body = { movement_id: movementId };
    if (docType && docType !== 'Other') body.doc_type = docType;
    await put(`/documents/${docId}`, body);
    if (matches) matches = matches.filter((m) => m.document_id !== docId);
    toast('Document linked');
    await refreshAll();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

async function runAutoMatch() {
  try {
    const r = await post('/documents/auto-match');
    matches = r.results;
    const hits = matches.filter((m) => m.candidates.length).length;
    toast(`Auto-Match: ${hits} of ${matches.length} documents have a suggested movement`);
    renderDocs();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

async function applyAllMatches() {
  const best = (matches || []).filter((m) => m.candidates.length);
  for (const m of best) {
    const body = { movement_id: m.candidates[0].movement_id };
    if (m.suggested_doc_type !== 'Other') body.doc_type = m.suggested_doc_type;
    await put(`/documents/${m.document_id}`, body);
  }
  matches = (matches || []).filter((m) => !m.candidates.length);
  toast(`Linked ${best.length} documents`);
  await refreshAll();
}

async function refreshAll() {
  await refreshBoard(); // the 'board' listener re-renders this view
}
