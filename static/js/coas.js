// Certificates of analysis: drop a COA, check what was read from it, and see each tank's current specs.
// The server reads the file and proposes tank, date and specs; nothing is saved until the dialog is confirmed.
import { get, post, del, upload } from './api.js';
import { state, on, refreshBoard } from './state.js';
import { h, fmtNum, fmtDate, options, toast } from './util.js';
import { openModal, confirmDialog } from './modals.js';
import { openDoc, wireDrop } from './drawer.js';

const root = () => document.getElementById('view-coas');
let els = null;
let data = null;

const CORE_SPECS = new Set(['api', 'density', 'visc_50', 'sulfur', 'flash', 'pour', 'water', 'al_si', 'vanadium', 'h2s', 'ccai']);
export const SPEC_PRIORITY = ['sulfur', 'api', 'visc_50', 'flash', 'pour', 'water', 'al_si', 'vanadium', 'h2s', 'ccai', 'density', 'sg'];
const SPEC_SHORT = {
  sulfur: 'S', api: 'API', visc_50: 'Visc 50°C', visc_100: 'Visc 100°C', density: 'Dens', sg: 'SG',
  flash: 'Flash', pour: 'Pour', water: 'Water', sediment: 'Sed', vanadium: 'V', al_si: 'Al+Si',
  sodium: 'Na', h2s: 'H2S', ash: 'Ash', mcr: 'MCR', asphaltenes: 'Asph', tan: 'TAN', ccai: 'CCAI',
};

export function initCoas() {
  const picker = h('input', {
    type: 'file', multiple: true, class: 'hidden',
    onchange: (e) => { const files = [...e.target.files]; e.target.value = ''; if (files.length) dropped(files); },
  });
  els = {
    zone: h('div', { class: 'dropzone coa-drop', onclick: () => picker.click() },
      h('span', { class: 'coa-drop-text' },
        h('b', {}, 'Drop a COA anywhere on this tab'),
        h('span', { class: 'muted' }, ' — PDF, saved email (.msg / .eml) or spreadsheet · you verify tank, date & specs before saving')),
      h('button', { class: 'btn xs primary', type: 'button' }, '+ Upload COA…')),
    tanks: h('div', { class: 'panel' }),
    waiting: h('div', { class: 'panel hidden' }),
    list: h('div', { class: 'panel' }),
  };
  root().append(els.zone, picker, els.tanks, els.waiting, els.list);
  // On this tab a dropped file is a certificate, wherever it lands (on the board a dropped email is read into the schedule).
  wireDrop(root(), dropped);
  on('board', () => { if (state.view === 'coas') showCoas(); });
}

export async function showCoas() {
  try {
    data = await get('/coas');
    renderTanks();
    renderWaiting();
    renderList();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

const openMovement = (id) => document.dispatchEvent(new CustomEvent('open-movement', { detail: id }));

export function ago(days) {
  if (days <= 0) return days === 0 ? 'sampled today' : 'dated ahead of today';
  return days === 1 ? '1 day ago' : `${days} days ago`;
}

/** Has product gone into the tank after the sample? That, more than age, is what makes a COA out of date. */
export function freshness(c) {
  const s = c.since;
  if (!s.count) {
    return h('span', {
      class: 'pill ok',
      title: 'No product has gone into this tank after the sample date, so the certificate still describes what is in it.',
    }, '✓ No receipts since');
  }
  const lines = s.movements.map((m) => `${fmtDate(m.move_date)}  +${fmtNum(m.bbl)} bbl  ${m.description || m.move_code}`);
  return h('span', {
    class: 'pill warn',
    title: [`Into the tank after the sample date (${s.count} movement${s.count > 1 ? 's' : ''}) — the tank is no longer just what was tested:`, ...lines].join('\n'),
  }, `+${fmtNum(s.bbl)} bbl since`);
}

function renderTanks() {
  const order = new Map(data.catalog.map((c, i) => [c.key, i]));
  const labels = new Map();
  for (const t of data.tanks) for (const s of t.latest?.specs || []) if (!labels.has(s.key)) labels.set(s.key, s.label);
  const keys = [...labels.keys()].sort((a, b) => (order.get(a) ?? 999) - (order.get(b) ?? 999));

  const head = data.tanks.map((t) => {
    const c = t.latest;
    return h('th', { class: `coa-tank coa-grade-${t.grade} ${c ? '' : 'none'}` },
      h('div', { class: 'coa-tank-top' },
        h('span', { class: 'coa-tank-name' }, t.id, h('span', { class: `grade-tag grade-${t.grade}` }, t.grade)),
        c ? h('span', { class: 'coa-actions' },
          h('button', { class: 'btn xs primary', title: c.filename, onclick: () => openDoc(c.document_id) }, 'Open'),
          h('button', { class: 'btn xs', onclick: () => coaDialog(c.document_id) }, 'Edit')) : null),
      c
        ? [
          h('div', { class: 'coa-meta' },
            h('span', { class: 'coa-date', title: 'Date the sample was taken' }, fmtDate(c.sample_date, true)),
            h('span', { class: 'coa-age' }, ` · ${ago(c.age_days)}${c.lab ? ` · ${c.lab}` : ''}`)),
          h('div', { class: 'coa-fresh-row' }, freshness(c)),
        ]
        : h('div', { class: 'coa-none' }, 'No COA yet'));
  });
  const body = keys.map((key) => h('tr', {},
    h('th', { class: `coa-spec ${CORE_SPECS.has(key) ? 'core' : ''}` }, labels.get(key)),
    data.tanks.map((t) => {
      const s = t.latest?.specs.find((x) => x.key === key);
      if (!t.latest) return h('td', { class: 'num none' });
      if (!s) return h('td', { class: 'num muted empty-spec', title: 'Not on this tank\'s certificate' }, '—');
      return h('td', { class: 'num val-cell' }, h('span', { class: 'val' }, s.value), s.unit ? [' ', h('span', { class: 'unit' }, s.unit)] : null);
    })));
  els.tanks.replaceChildren(
    h('h3', {}, 'Tank specs', h('span', { class: 'small muted' }, 'latest certificate per tank, by sample date')),
    h('div', { class: 'scroll' },
      h('table', { class: 'coa-matrix' },
        h('thead', {}, h('tr', {}, h('th', { class: 'coa-spec corner' }, 'Property'), head)),
        h('tbody', {}, body)),
      keys.length ? null : h('div', { class: 'empty' }, 'No certificates filed yet. Drop the first one above.')));
}

/** COA / COQ files that are in the tracker (often on a movement) but whose specs have not been filed against a tank. */
function renderWaiting() {
  const docs = data.waiting;
  els.waiting.classList.toggle('hidden', !docs.length);
  if (!docs.length) return;
  els.waiting.replaceChildren(
    h('h3', {}, `Not yet filed (${docs.length})`, h('span', { class: 'small muted' }, 'COA / COQ files in the tracker whose specs have not been put against a tank')),
    h('div', { class: 'coa-waiting' }, docs.map((d) => h('div', { class: 'doc-row' },
      h('span', { class: 'chip' }, d.doc_type),
      h('span', { class: 'fname', title: d.filename }, d.filename),
      d.movement_id
        ? h('button', { class: 'linkbtn small', title: 'Open the movement this file is on', onclick: () => openMovement(d.movement_id) }, `on ${d.move_code}`)
        : h('span', { class: 'small muted' }, 'not on a movement'),
      h('span', { class: 'small muted' }, `added ${fmtDate(d.added_at.slice(0, 10))}`),
      h('button', { class: 'btn xs primary', onclick: () => coaDialog(d.id) }, 'Add specs'),
      h('button', { class: 'btn xs', onclick: () => openDoc(d.id) }, 'Open'),
      // A file on a movement is removed from the movement, not from here.
      d.movement_id ? null : h('button', { class: 'btn xs danger', title: 'Delete this file from the document vault', onclick: () => discard(d) }, '×')))));
}

async function discard(d) {
  if (!(await confirmDialog(`Delete ${d.filename} from the document vault?`, { okLabel: 'Delete', danger: true }))) return;
  try {
    await del(`/documents/${d.id}`);
    await refreshBoard();
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function specChips(specs) {
  const rank = (s) => {
    const idx = SPEC_PRIORITY.indexOf(s.key);
    return idx >= 0 ? idx : 100;
  };
  const sorted = [...specs].sort((a, b) => rank(a) - rank(b));
  const shown = sorted.slice(0, 6).map((s) => {
    const lbl = SPEC_SHORT[s.key] || s.label;
    return h('span', { class: 'spec-chip', title: `${s.label}: ${s.value}${s.unit ? ' ' + s.unit : ''}` },
      h('span', { class: 'k' }, lbl), ' ', h('b', {}, s.value), s.unit && s.unit !== '°API' ? ` ${s.unit}` : '');
  });
  if (sorted.length > 6) {
    const rest = sorted.slice(6).map((s) => `${s.label}: ${s.value}${s.unit ? ' ' + s.unit : ''}`).join('\n');
    shown.push(h('span', { class: 'spec-chip more', title: rest }, `+${sorted.length - 6}`));
  }
  return shown;
}

function renderList() {
  const coas = data.coas;
  const stop = (fn) => (e) => { e.stopPropagation(); fn(); };
  els.list.replaceChildren(
    h('h3', {}, `All certificates (${coas.length})`, h('span', { class: 'small muted' }, 'newest sample first · click a row to edit')),
    coas.length
      ? h('table', { class: 'grid coa-list' },
          h('thead', {}, h('tr', {}, ['Sampled', 'Tank', 'Lab', 'Key specs', 'File', 'Filed', ''].map((x) => h('th', {}, x)))),
          h('tbody', {}, coas.map((c) => h('tr', { title: 'Check or change this certificate', onclick: () => coaDialog(c.document_id) },
            h('td', { class: 'nowrap' }, h('b', {}, fmtDate(c.sample_date, true)), h('span', { class: 'small muted' }, ` · ${ago(c.age_days)}`)),
            h('td', { class: 'nowrap' }, c.tank_id ? h('b', {}, c.tank_id) : h('span', { class: 'muted' }, 'no tank'), ' ',
              c.latest ? h('span', { class: 'pill ok coa-current', title: 'The most recent certificate for this tank — the one shown above' }, 'current') : null),
            h('td', { class: 'nowrap' }, c.lab || ''),
            h('td', { class: 'coa-spec-pills' }, c.specs.length ? specChips(c.specs) : h('span', { class: 'muted small' }, 'no specs entered')),
            h('td', { class: 'coa-file' }, h('div', { class: 'fname', title: c.filename }, c.filename),
              c.movement_id ? h('button', { class: 'linkbtn small', title: 'Open the movement this file is on', onclick: stop(() => openMovement(c.movement_id)) }, `on ${c.move_code}`) : null),
            h('td', { class: 'small nowrap' }, fmtDate(c.created_at.slice(0, 10)), c.updated_by ? h('span', { class: 'muted' }, ` · ${c.updated_by}`) : null),
            h('td', { class: 'nowrap' },
              h('button', { class: 'btn xs primary', onclick: stop(() => openDoc(c.document_id)) }, 'Open'), ' ',
              h('button', { class: 'btn xs danger', title: 'Remove this certificate', onclick: stop(() => remove(c)) }, '×'))))))
      : h('div', { class: 'empty' }, 'Nothing here yet.'));
}

async function remove(c) {
  const what = `${c.tank_id ? `the ${c.tank_id} certificate` : 'the certificate'} sampled ${fmtDate(c.sample_date, true)}`;
  const ok = await confirmDialog(c.movement_id
    ? `Remove ${what} from the COAs tab? The file itself stays on movement ${c.move_code}.`
    : `Remove ${what}? The file (${c.filename}) is deleted from the document vault too.`, { okLabel: 'Remove', danger: true });
  if (!ok) return;
  try {
    await del(`/coas/${c.id}`);
    await refreshBoard(); // the 'board' listener re-renders this view
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

// ---------------------------------------------------------------- new files

async function dropped(files) {
  if (document.querySelector('.modal-backdrop')) return;
  const results = [];
  for (const f of files) {
    try {
      const r = await upload([f], { docType: /\bcoq\b|quality/i.test(f.name) ? 'COQ' : 'COA' });
      results.push(...r.results);
    } catch (err) {
      toast(`${f.name}: ${err.message}`, { kind: 'error', timeout: 9000 });
    }
  }
  if (!results.length) return;
  await refreshBoard().catch(() => {});
  for (const x of results) {
    if (x.status === 'duplicate') {
      toast(`${x.filename} is already in the tracker${x.linked_to ? ` (on ${x.linked_to})` : ''} — showing it`, { kind: 'warn', timeout: 7000 });
    }
    const saved = await coaDialog(x.document_id);
    if (!saved && x.status === 'added') {
      toast(`${x.filename} was kept under "Not yet filed" — add its specs later, or delete it there`, { timeout: 9000 });
    }
  }
}

// ---------------------------------------------------------------- check and save one certificate

const USUAL = ['API gravity', 'Viscosity @ 50°C', 'Sulfur', 'Flash point', 'Pour point', 'Water'];

/** Opens the review dialog for a document. Resolves true when the certificate was saved. */
export async function coaDialog(documentId) {
  let r;
  try {
    r = await get(`/coas/read/${documentId}`);
  } catch (err) {
    toast(err.message, { kind: 'error' });
    return false;
  }
  return new Promise((resolve) => {
    let saved = false;
    const was = r.existing;
    const start = was || r;
    const byLabel = new Map(r.catalog.map((c) => [c.label.toLowerCase(), c]));

    const tank = h('select', {}, options(state.meta.tanks.map((t) => [t.id, `${t.id} · ${t.grade}`]), start.tank_id || '', { blank: true, blankLabel: 'choose tank…' }));
    const sampled = h('input', { type: 'date', value: start.sample_date || '' });
    const lab = h('input', { type: 'text', value: start.lab || '', maxlength: 60, list: 'coa-labs', placeholder: 'e.g. AMSPEC' });
    const notes = h('textarea', { rows: 2, maxlength: 2000, value: start.notes || '', placeholder: 'Optional — e.g. running sample after the Valero barge' });

    let rows = [];
    const tbody = h('tbody');
    const addRow = (s = {}) => {
      const name = h('input', { type: 'text', value: s.label || '', maxlength: 60, list: 'coa-spec-names', placeholder: 'Spec' });
      const value = h('input', { type: 'text', class: 'num', value: s.value ?? '', maxlength: 40, placeholder: 'result' });
      const unit = h('input', { type: 'text', value: s.unit || '', maxlength: 20, placeholder: 'unit' });
      name.addEventListener('change', () => {
        const known = byLabel.get(name.value.trim().toLowerCase());
        if (known && !unit.value) unit.value = known.unit;
      });
      const row = { read: () => ({ label: name.value.trim(), value: value.value.trim(), unit: unit.value.trim() }) };
      row.tr = h('tr', {}, h('td', {}, name), h('td', {}, value), h('td', {}, unit),
        h('td', {}, h('button', { class: 'btn xs', title: 'Remove this row', onclick: () => { row.tr.remove(); rows = rows.filter((x) => x !== row); } }, '×')));
      rows.push(row);
      tbody.append(row.tr);
      return name;
    };
    const fill = (specs) => {
      rows = [];
      tbody.replaceChildren();
      if (specs.length) specs.forEach(addRow);
      else USUAL.forEach((label) => addRow({ label, unit: byLabel.get(label.toLowerCase())?.unit }));
    };
    fill(start.specs);

    let lead;
    if (was) {
      lead = h('div', { class: 'note' }, `Filed ${fmtDate(was.created_at.slice(0, 10), true)}${was.updated_by ? ` · last saved by ${was.updated_by}` : ''}. Change anything below and save. `,
        r.specs.length ? h('button', {
          class: 'linkbtn', title: 'Replace the rows below with what the reader finds in the file now',
          onclick: () => { fill(r.specs); toast(`${r.specs.length} specs read from the file — check them before saving`); },
        }, 'Read the specs from the file again') : null);
    } else if (r.problem) {
      lead = h('div', { class: 'note warn' }, `${r.problem} Type the figures in below.`);
    } else if (!r.text_found) {
      lead = h('div', { class: 'note warn' }, 'No text could be read from this file — it is probably a scan or a picture. Open it and type the figures in below.');
    } else if (!r.specs.length) {
      lead = h('div', { class: 'note warn' }, 'The file has text, but no spec table was recognised in it. Open it and type the figures in below.');
    } else {
      lead = h('div', { class: 'note' }, h('b', {}, `${r.specs.length} specs were read from the file. `),
        'Check them against the certificate before saving: the reader takes the last number on each line, so on some layouts it picks up a limit or a typical value instead of the result.');
    }
    const hint = (text) => h('div', { class: 'small muted' }, text);
    const dateHint = was ? null
      : r.sample_date ? hint(r.date_source.startsWith('the ') ? `from ${r.date_source}` : `from the certificate's ${r.date_source}`)
        : hint('not found in the file — enter it');
    const tankHint = was ? null : hint(r.tank_id ? 'named in the file' : 'not found in the file — choose it');

    const body = h('div', { class: 'coa-dialog' },
      h('div', { class: 'coa-file-line' },
        h('span', { class: 'fname', title: r.document.filename }, r.document.filename),
        h('button', { class: 'btn xs primary', title: 'Open the certificate to compare', onclick: () => openDoc(r.document.id) }, 'Open')),
      lead,
      h('div', { class: 'form-grid' },
        h('div', { class: 'f' }, h('label', {}, 'Tank'), tank, tankHint),
        h('div', { class: 'f' }, h('label', {}, 'Sample date'), sampled, dateHint),
        h('div', { class: 'f span2' }, h('label', {}, 'Lab / inspector'), lab),
        h('div', { class: 'f span4' }, h('label', {}, 'Notes'), notes)),
      h('table', { class: 'sub coa-specs' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Spec'), h('th', { class: 'num' }, 'Result'), h('th', {}, 'Unit'), h('th', {}))),
        tbody),
      h('div', { class: 'coa-add' },
        h('button', { class: 'btn xs', onclick: () => addRow().focus() }, '+ Add spec'),
        h('span', { class: 'small muted' }, 'Rows without a result are left out. Results are kept as written (e.g. <0.50).')),
      h('datalist', { id: 'coa-spec-names' }, r.catalog.map((c) => h('option', { value: c.label }))),
      h('datalist', { id: 'coa-labs' }, state.meta.inspectors.filter((x) => x !== 'N/A').map((x) => h('option', { value: x }))));

    const save = async () => {
      if (!sampled.value) {
        toast('Enter the date the sample was taken', { kind: 'warn' });
        sampled.focus();
        return true;
      }
      if (!tank.value && !(await confirmDialog('No tank is chosen, so this certificate will be listed but will not show under any tank. Save it anyway?', { okLabel: 'Save without a tank' }))) return true;
      await post('/coas', {
        document_id: r.document.id, tank_id: tank.value || null, sample_date: sampled.value,
        lab: lab.value, notes: notes.value,
        specs: rows.map((x) => x.read()).filter((s) => s.value !== ''),
      });
      saved = true;
      toast(tank.value ? `Certificate saved for ${tank.value}` : 'Certificate saved');
      // The certificate is saved by now. If only the reload fails, close anyway and say so, rather than leave the
      // dialog open as if the save had failed. (The 'board' listener re-renders the COAs tab when it is showing.)
      try {
        await refreshBoard();
      } catch {
        toast('Saved, but the screen could not be refreshed just now — it catches up within a minute', { kind: 'warn', timeout: 9000 });
      }
      return false;
    };
    openModal({
      title: was ? 'Certificate of analysis' : 'New certificate of analysis',
      body, wide: true,
      actions: [{ label: 'Cancel' }, { label: was ? 'Save changes' : 'Save certificate', primary: true, run: save }],
      onClose: () => resolve(saved),
    });
  });
}
