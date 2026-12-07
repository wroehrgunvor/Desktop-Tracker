// The To Do tab: every open action in the order it is needed, plus any unlinked documents waiting for a movement.
import { get, post, put, del } from './api.js';
import { state, on, refreshBoard } from './state.js';
import { h, fmtDate, fmtDateTime, fmtDay, daysBetween, options, toast } from './util.js';
import { confirmDialog } from './modals.js';
import { openDoc } from './drawer.js';
import { fmtMonthShort } from './monthend.js';
import { readDocument, canRead } from './intake.js';
import { typeChip } from './colorkey.js';

const root = () => document.getElementById('view-todo');
let els = null;
let data = null;       // { todo, docs } as last loaded
let who = 'all';       // whose actions the list shows: all | us | them — or 'done', the lines ticked off by hand
let ticks = 0;         // counts lines being ticked off or put back, so a reload that started earlier does not undo one on screen
let matches = null;

export function initTodo() {
  els = {
    list: h('div', { class: 'panel' }),
    docsCol: h('div', { class: 'col hidden' }),
    docs: h('div', { class: 'panel' }),
  };
  els.docsCol.append(els.docs);
  els.layout = h('div', { class: 'todo-layout single' },
    h('div', { class: 'col' }, els.list),
    els.docsCol);
  root().append(els.layout);
  on('board', () => { if (state.view === 'todo') showTodo(); });
}

export async function showTodo() {
  try {
    const at = ticks;
    const [todo, docs] = await Promise.all([get('/todo'), get('/documents?unassigned=true')]);
    // a line ticked while this was loading: the list the tick came back with is the newer one
    data = { todo: at === ticks ? todo : data.todo, docs };
    renderList();
    renderDocs();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

const openMovement = (movementId, target) => document.dispatchEvent(new CustomEvent('open-movement', { detail: { movementId, target } }));
const today = () => data?.todo.today || state.meta.today;

// ---------------------------------------------------------------- the list

const GROUPS = [
  ['overdue', 'Overdue'], ['today', 'Today'], ['tomorrow', 'Tomorrow'], ['week', 'This week'], ['later', 'Later'],
  ['closeout', 'To close out', 'actuals, documents and settlement'],
];

/** Tick a line off by hand (Scylla cannot know a COA was sent), or put a ticked-off line back. */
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

export function todoRow(x, same) {
  const late = x.group === 'overdue' ? daysBetween(x.due, today()) : 0;
  const age = x.group === 'closeout' ? daysBetween(x.move_date, today()) : 0;
  const stamp = x.done ? `${fmtDateTime(x.done.at)}${x.done.by ? ` · ${x.done.by}` : ''}` : '';
  return h('tr', {
    class: `${same ? 'same' : ''} ${x.is_potential ? 'tentative' : ''} ${x.done ? 'done' : ''}`,
    title: `${x.move_code} — click to open it`,
    onclick: () => openMovement(x.movement_id, x.target),
  },
    h('td', { class: 'tick' }, h('button', {
      class: 'todo-check',
      title: x.done ? `Ticked off ${stamp} — click to put it back on the list` : 'Mark done: takes this line off the list',
      'aria-label': x.done ? 'Put back on the list' : 'Mark done',
      onclick: (e) => { e.stopPropagation(); e.currentTarget.blur(); setDone(x, !x.done); },
    }, '✓')),
    h('td', { class: 'date-cell' }, fmtDay(x.due),
      late ? h('span', { class: 'age-badge warn', title: `Needed ${late} day${late > 1 ? 's' : ''} ago` }, `${late}d late`) : null,
      age ? h('span', { class: `age-badge ${age >= 14 ? 'warn' : ''}`, title: `${age} day${age > 1 ? 's' : ''} since the movement date` }, `${age}d`) : null),
    h('td', {}, h('span', { class: `who ${x.by}`, title: x.by === 'us' ? 'Ours to do' : 'Waiting on the counterparty' }, x.by === 'us' ? 'Us' : 'Waiting')),
    h('td', { class: 'what', title: x.detail || null },
      h('button', { class: x.severity ? `status ${x.severity}` : 'linkbtn', onclick: (e) => {
        e.stopPropagation(); openMovement(x.movement_id, x.target);
      } }, x.text),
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
  const top = els.list.querySelector('.scroll')?.scrollTop || 0;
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
      h('span', { class: 'small muted' }, 'Select an action to work on it. Ticking a flag acknowledges it; the movement still shows the issue.'),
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
  els.list.querySelector('.scroll').scrollTop = top;
}

// ---------------------------------------------------------------- documents waiting for a movement

function movementOptions() {
  const ms = [...(state.board?.movements || [])].sort((a, b) => b.move_date.localeCompare(a.move_date));
  return ms.map((m) => [m.id, `${m.move_code} · ${fmtDate(m.move_date)} · ${(m.description || '').split('\n')[0].slice(0, 50)}`]);
}

function monthEndOptions() {
  const mes = Object.keys(state.board?.month_ends || {}).sort().reverse();
  return mes.map((ym) => [`me:${ym}`, `Month End · ${fmtMonthShort(ym)} (${state.board.month_ends[ym].end_date})`]);
}

function renderDocs() {
  const docs = data.docs;
  const hasDocs = docs.length > 0;
  els.docsCol.classList.toggle('hidden', !hasDocs);
  els.layout.classList.toggle('single', !hasDocs);
  if (!hasDocs) return;
  const movOpts = movementOptions();
  const meOpts = monthEndOptions();
  const list = docs.map((d) => {
    const match = matches?.find((m) => m.document_id === d.id);
    const linkSelect = h('select', {
      style: { flex: 1, width: 'auto' },
      onchange: async (e) => {
        const v = e.target.value;
        if (!v) return;
        if (v.startsWith('me:')) await assignMonthEnd(d.id, v.slice(3));
        else await assign(d.id, Number(v));
      },
    },
      h('option', { value: '' }, 'choose movement or month end…'),
      meOpts.length ? h('optgroup', { label: 'Month-End Reconciliation' }, options(meOpts, '')) : null,
      movOpts.length ? h('optgroup', { label: 'Movements' }, options(movOpts, '')) : null);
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
        linkSelect),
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

async function assignMonthEnd(docId, ym) {
  try {
    await put(`/documents/${docId}`, { month_end: ym });
    if (matches) matches = matches.filter((m) => m.document_id !== docId);
    toast(`Filed under ${fmtMonthShort(ym)} Month End`);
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
