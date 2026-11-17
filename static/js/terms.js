import { get, post, put, del, upload } from './api.js';
import { state, on, refreshBoard, movementById } from './state.js';
import { h, fmtNum, fmtDate, fmtDay, daysBetween, options, toast, stageName } from './util.js';
import { confirmDialog } from './modals.js';
import { openDoc, wireDrop, summarizeUpload } from './drawer.js';
import { readUploaded, readDocument, canRead } from './intake.js';
import { typeChip, gradeWord } from './colorkey.js';

const root = () => document.getElementById('view-terms');
let els = null;
const expanded = new Set();
let matches = null;

export function initTerms() {
  els = {
    terms: h('div', { class: 'panel fit' }),
    paperwork: h('div', { class: 'panel' }),
    dropzone: h('div', { class: 'panel' }),
  };
  els.layout = h('div', { class: 'terms-layout' },
    h('div', { class: 'col' }, els.terms, els.paperwork),
    h('div', { class: 'col' }, els.dropzone));
  root().append(els.layout);
  on('board', () => { if (state.view === 'terms') showTerms(); });
}

export async function showTerms() {
  try {
    const [terms, paperwork, docs] = await Promise.all([get('/terms'), get('/paperwork'), get('/documents?unassigned=true')]);
    renderTerms(terms);
    renderPaperwork(paperwork);
    renderDropzone(docs);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

const openMovement = (id) => document.dispatchEvent(new CustomEvent('open-movement', { detail: id }));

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

function renderTerms(terms) {
  const rows = [];
  for (const t of terms) {
    const open = expanded.has(t.term_stem);
    rows.push(h('tr', {
      class: open ? 'open' : '',
      title: open ? 'Click to collapse' : 'Click to list the liftings',
      onclick: () => { open ? expanded.delete(t.term_stem) : expanded.add(t.term_stem); renderTerms(terms); },
    },
      h('td', {}, h('span', { class: 'caret' }, open ? '▾' : '▸'),
        h('span', { class: `side side-${t.side}` }, t.side),
        h('b', {}, t.counterparty || '—')),
      h('td', { class: 'mono small' }, t.term_stem),
      h('td', {}, gradeWord(t.grade) || ''),
      h('td', { class: 'num' }, t.lifting_count,
        t.missing_numbers.length ? h('div', { class: 'small muted', title: 'Lifting numbers below the latest that are not in HELM — usually liftings from before HELM started' }, `not in HELM: #${ranges(t.missing_numbers)}`) : null),
      h('td', {}, t.latest_lifting_no == null ? '' : h('b', {}, `#${t.latest_lifting_no}`), ' ', h('span', { class: 'muted' }, fmtDate(t.last_date, true))),
      h('td', { class: 'num' }, fmtNum(t.total_bbl))));
    if (open) {
      rows.push(h('tr', { class: 'lifts' }, h('td', { colspan: 6 },
        h('table', { class: 'sub' },
          h('thead', {}, h('tr', {}, ['Lifting', 'Trade #', 'Date', 'Stage', '≈ bbl', 'Movement'].map((x) => h('th', {}, x)))),
          h('tbody', {}, t.liftings.map((l) => h('tr', { style: { cursor: 'pointer' }, title: 'Open this movement', onclick: (e) => { e.stopPropagation(); openMovement(l.movement_id); } },
            h('td', {}, l.lifting_no == null ? '' : `#${l.lifting_no}`),
            h('td', { class: 'mono' }, l.trade_number || ''),
            h('td', {}, fmtDate(l.move_date, true)),
            h('td', {}, h('span', { class: `pill stage stage-${l.stage}` }, stageName(l.stage))),
            h('td', { class: 'num' }, fmtNum(l.bbl_equiv)),
            h('td', {}, (l.description || l.move_code).split('\n')[0]))))))));
    }
  }
  els.terms.replaceChildren(
    h('h3', {}, `Term contracts (${terms.length})`, h('span', { class: 'small muted' }, 'grouped automatically from trade numbers like ZS260619454.006 · click a row for its liftings')),
    h('div', { class: 'scroll' }, terms.length
      ? h('table', { class: 'grid' },
          h('thead', {}, h('tr', {},
            h('th', {}, 'Counterparty'), h('th', {}, 'Contract #'), h('th', {}, 'Grade'),
            h('th', { class: 'num' }, 'Liftings'), h('th', {}, 'Latest lifting'), h('th', { class: 'num' }, 'Total ≈ bbl'))),
          h('tbody', {}, rows))
      : h('div', { class: 'empty' }, 'No term deals yet. Trade numbers with a .NNN lifting suffix are grouped here automatically.')));
}

function renderPaperwork(items) {
  const today = state.board?.today || state.meta.today;
  els.paperwork.replaceChildren(
    h('h3', {}, `Paperwork to chase (${items.length})`, h('span', { class: 'small muted' }, 'past-date movements with open items · click to open')),
    h('div', { class: 'scroll' }, items.length
      ? h('table', { class: 'grid paperwork-grid' },
          h('thead', {}, h('tr', {}, ['Date / Age', 'Movement', 'Counterparty / Transport', 'Stage', 'Still missing'].map((x) => h('th', {}, x)))),
          h('tbody', {}, items.map((p) => {
            const m = movementById(p.movement_id);
            const age = daysBetween(p.move_date, today);
            const cps = [...new Set((m?.deals || []).map((d) => d.counterparty).filter(Boolean))].join(', ');
            return h('tr', { onclick: () => openMovement(p.movement_id) },
              h('td', { class: 'date-cell' },
                fmtDay(p.move_date),
                age > 0 ? h('span', { class: `age-badge ${age >= 14 ? 'warn' : ''}`, title: `${age} day${age > 1 ? 's' : ''} past movement date` }, `${age}d`) : null),
              h('td', { class: 'desc' }, (p.description || p.move_code).split('\n')[0]),
              h('td', { class: 'pw-ctx' },
                cps ? h('span', { class: 'pw-cp' }, cps) : null,
                typeChip(p.movement_type),
                m?.transport ? h('span', { class: 'muted small' }, m.transport) : null),
              h('td', {}, h('span', { class: `pill stage stage-${p.stage}` }, stageName(p.stage))),
              h('td', {}, p.missing.map((x) => h('span', { class: 'chip' }, x))));
          })))
      : h('div', { class: 'empty' }, '✓ All caught up. (Tracking starts from the date set in Settings.)')));
}

function movementOptions() {
  const ms = [...(state.board?.movements || [])].sort((a, b) => b.move_date.localeCompare(a.move_date));
  return ms.map((m) => [m.id, `${m.move_code} · ${fmtDate(m.move_date)} · ${(m.description || '').split('\n')[0].slice(0, 50)}`]);
}

function renderDropzone(docs) {
  els.layout?.classList.toggle('drop-empty', !docs.length);
  const fileInput = h('input', { type: 'file', multiple: true, class: 'hidden', onchange: (e) => doUpload([...e.target.files]) });
  const zone = h('div', { class: `dropzone ${docs.length ? '' : 'slim-empty'}`, onclick: () => fileInput.click() },
    h('div', {}, h('b', {}, 'Drop files here')),
    h('div', { class: 'small' }, 'PDF, .msg / .eml, spreadsheet — click to browse.'),
    h('div', { class: 'small' }, 'Recaps, T4 noms & reports open for review; others stay here until linked.'));
  wireDrop(zone, doUpload);
  const movOpts = movementOptions();
  const list = docs.map((d) => {
    const match = matches?.find((m) => m.document_id === d.id);
    return h('div', { class: 'match-card' },
      h('div', { class: 'doc-row', style: { borderTop: 0 } },
        h('select', {
          onchange: async (e) => { await put(`/documents/${d.id}`, { doc_type: e.target.value }); },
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
            await del(`/documents/${d.id}`); await refreshAll();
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
  els.dropzone.replaceChildren(
    h('h3', {}, `Unassigned (${docs.length})`,
      docs.length ? h('div', { style: { marginLeft: 'auto', display: 'flex', gap: '6px' } },
        matches?.some((m) => m.candidates.length) ? h('button', { class: 'btn xs', onclick: applyAllMatches }, 'Link best') : null,
        h('button', { class: 'btn xs primary', onclick: runAutoMatch }, 'Auto-Match')) : null),
    h('div', { class: 'scroll', style: { padding: '8px 10px' } }, zone, fileInput, docs.length ? list : null));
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
    await showTerms();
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

async function doUpload(files) {
  try {
    const r = await upload(files);
    toast(summarizeUpload(r.results), { kind: r.results.some((x) => x.status === 'duplicate') ? 'warn' : '' });
    matches = null;
    await refreshAll();
    await readUploaded(r.results);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

async function refreshAll() {
  await refreshBoard(); // the 'board' listener re-renders this view
}
