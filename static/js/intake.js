// Reading emails and PDFs into the schedule: deal recaps, T4 nominations and inspector reports.
// The server works out what the file says and what it would change; nothing is written until the
// user confirms in the review dialog below.
import { get, post } from './api.js';
import { state, refreshBoard } from './state.js';
import { h, setChildren, options, toast, fmtDate, fmtDateTime, stageName } from './util.js';
import { openModal } from './modals.js';
import { showImportResult } from './import_review.js';

const READABLE = /\.(msg|eml|pdf|txt)$/i;

export const canRead = (filename) => READABLE.test(filename || '');

/**
 * After an upload: read each email or PDF and, where it has something to say about the schedule, ask
 * what to apply. Dialogs open one after another. Returns how many files were reviewed.
 */
export async function readUploaded(results, { quiet = true } = {}) {
  let reviewed = 0;
  const seen = new Set();
  for (const r of results || []) {
    if (!r.document_id || seen.has(r.document_id) || !canRead(r.filename)) continue;
    seen.add(r.document_id);
    let p;
    try {
      p = await get(`/documents/${r.document_id}/read`);
    } catch (err) {
      toast(err.message, { kind: 'error' });
      continue;
    }
    if (!p.readable) {
      if (!quiet) toast(`${r.filename}: ${p.reason}`, { kind: 'warn' });
      continue;
    }
    if (p.kind === 'unknown') continue;
    if (p.nothing_to_do) {
      await showImportResult('Document already filed', p.integration, `${p.document.filename} · ${p.target.move_code}`);
      reviewed += 1;
      continue;
    }
    reviewed += 1;
    await reviewDialog(r.document_id, p);
  }
  return reviewed;
}

/** Read one filed document on request (the "Read" button), saying so when there is nothing in it. */
export async function readDocument(docId) {
  try {
    const p = await get(`/documents/${docId}/read`);
    if (!p.readable) { toast(p.reason, { kind: 'warn' }); return; }
    await reviewDialog(docId, p);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

function movementSelect(p, value, onChange) {
  const sel = h('select', { class: 'intake-movement' });
  sel.append(h('option', { value: '' }, 'choose a movement…'));
  if (p.allow_new) sel.append(h('option', { value: 'new' }, '＋ New movement from this recap'));
  const suggested = new Set(p.candidates.map((c) => c.movement_id));
  if (p.candidates.length) {
    sel.append(h('optgroup', { label: 'Suggested' },
      p.candidates.map((c) => h('option', { value: c.movement_id, title: c.reason }, c.label))));
  }
  const all = [...(state.board?.movements || [])]
    .filter((m) => !suggested.has(m.id))
    .sort((a, b) => b.move_date.localeCompare(a.move_date));
  sel.append(h('optgroup', { label: 'All movements' }, all.map((m) =>
    h('option', { value: m.id }, `${m.move_code} · ${fmtDate(m.move_date)} · ${(m.description || '').split('\n')[0].slice(0, 60)}`))));
  sel.value = String(value ?? '');
  sel.addEventListener('change', () => onChange(sel.value));
  return sel;
}

function reviewDialog(docId, first) {
  return new Promise((resolve) => {
    let p = first;
    let ticked = new Set();
    let declined = new Set();
    let applyMilestones = true;
    let newFields = {};
    let docType = null;
    let busy = false;
    const body = h('div', { class: 'intake' });

    const choiceOf = (x) => (x.target.mode === 'new' ? 'new' : x.target.movement_id ?? '');
    const adopt = (next, keepDocType) => {
      p = next;
      applyMilestones = true;
      declined = new Set();
      ticked = new Set(p.changes.filter((c) => c.checked || c.fixed).map((c) => c.id));
      newFields = { ...(p.new_movement || {}) };
      if (!keepDocType || !docType) docType = p.doc_type;
    };

    const reload = async (choice, kind) => {
      const q = new URLSearchParams();
      if (choice !== '' && choice != null) q.set('movement_id', choice);
      if (kind) q.set('kind', kind);
      try {
        const next = await get(`/documents/${docId}/read?${q}`);
        if (!next.readable) { toast(next.reason, { kind: 'warn' }); return; }
        // An explicit "choose…" keeps the dialog on the picker instead of jumping back to the suggestion.
        if (choice === '') {
          next.target = { ...next.target, mode: 'choose', movement_id: null, reason: '' };
          next.changes = [];
        }
        adopt(next, kind === p.kind);
        render();
      } catch (err) {
        toast(err.message, { kind: 'error' });
      }
    };

    const apply = async () => {
      if (busy) return;
      const mode = p.target.mode;
      const payload = { kind: p.kind, doc_type: docType, changes: [...ticked], apply_milestones: applyMilestones };
      payload.expected_link = p.document.movement_id;
      payload.expected = Object.fromEntries(p.changes.filter((c) => c.token).map((c) => [c.id, c.token]));
      payload.keep_tokens = [...declined];
      if (!applyMilestones) payload.keep_tokens.push(...(p.milestone_fills || []).map((r) => r.token));
      if (mode === 'new') {
        if (!newFields.movement_type) { toast('Choose the movement type (vessel, barge, rail…)', { kind: 'warn' }); return; }
        if (!newFields.move_date) { toast('Set the movement date', { kind: 'warn' }); return; }
        payload.movement_id = 'new';
        payload.new_movement = {
          move_date: newFields.move_date, movement_type: newFields.movement_type,
          location: newFields.location, description: newFields.description,
        };
      } else {
        payload.movement_id = p.target.movement_id;
      }
      busy = true;
      render();
      try {
        const r = await post(`/documents/${docId}/apply`, payload);
        await refreshBoard();
        await showImportResult(r.created ? `Created ${r.move_code}` : `Filed on ${r.move_code}`, r.integration);
        close();
        document.dispatchEvent(new CustomEvent('open-movement', { detail: {
          movementId: r.movement_id, target: { key: 'documents', documentId: docId },
        } }));
      } catch (err) {
        busy = false;
        toast(err.message, { kind: 'error', timeout: 8000 });
        if (mode === 'new' && err.status === 409) await reload(null, p.kind);
        render();
      }
    };

    function render() {
      const mode = p.target.mode;
      const meta = state.meta;
      const mail = p.mail;
      const noun = mail.is_mail ? 'email' : 'document'; // a PDF dropped on its own is not an email
      const kindSel = h('select', {}, options(p.kinds, p.kind, p.kind === 'unknown' ? { blank: true, blankLabel: 'not recognised' } : {}));
      kindSel.addEventListener('change', () => { if (kindSel.value) reload(choiceOf(p), kindSel.value); });
      const typeSel = h('select', {}, options(meta.doc_types, docType));
      typeSel.addEventListener('change', () => { docType = typeSel.value; renderActions(); });

      const facts = p.facts.length
        ? h('table', { class: 'sub intake-facts' }, h('tbody', {}, p.facts.map((f) =>
            h('tr', {}, h('th', {}, f.label), h('td', {}, f.value)))))
        : h('div', { class: 'muted small' }, `Nothing was read from this ${noun}.`);

      const filedHere = mode === 'existing' && p.document.movement_id === p.target.movement_id;
      const target = h('div', { class: 'intake-target' },
        h('label', {}, mode === 'new' ? 'Creates' : 'Movement'),
        movementSelect(p, choiceOf(p), (v) => reload(v, p.kind)),
        p.target.reason ? h('div', { class: 'small muted' }, p.target.reason) : null,
        mode === 'existing' ? h('div', { class: 'small muted' },
          filedHere ? `This ${noun} is already filed on this movement.` : `The ${noun} will be filed on this movement.`) : null);

      let newForm = null;
      if (mode === 'new') {
        const set = (k) => (e) => { newFields[k] = e.target.value; };
        newForm = h('div', { class: 'form-grid intake-new' },
          h('div', { class: 'f' }, h('label', {}, 'Date'), h('input', { type: 'date', value: newFields.move_date || '', onchange: set('move_date') })),
          h('div', { class: 'f' }, h('label', {}, 'Type'),
            h('select', { class: newFields.movement_type ? '' : 'needs', onchange: (e) => { newFields.movement_type = e.target.value; e.target.classList.toggle('needs', !e.target.value); } },
              options(meta.movement_types, newFields.movement_type, { blank: true, blankLabel: 'choose…' }))),
          h('div', { class: 'f' }, h('label', {}, newFields.location_assumed ? 'Location (assumed)' : 'Location'),
            h('select', { onchange: set('location') }, options(meta.locations, newFields.location))),
          h('div', { class: 'f' }, h('label', {}, 'Stage'), h('input', { type: 'text', value: stageName('Booked'), disabled: true })),
          h('div', { class: 'f span4' }, h('label', {}, 'Description'),
            h('input', { type: 'text', value: newFields.description || '', onchange: set('description') })));
      }

      const changes = p.changes.length ? h('div', { class: 'intake-changes' },
        h('div', { class: 'intake-h' }, mode === 'new' ? 'It will carry' : 'Apply selected changes · conflicting values are not preselected'),
        p.changes.map((c) => {
          const said = (v) => (c.id.endsWith('.stage') ? stageName(v) : v);
          const box = h('input', { type: 'checkbox', checked: ticked.has(c.id), disabled: c.fixed });
          box.addEventListener('change', () => {
            if (box.checked) { ticked.add(c.id); declined.delete(c.token); }
            else { ticked.delete(c.id); if (c.token) declined.add(c.token); }
            renderActions();
          });
          return h('label', { class: 'intake-change' }, box,
            h('span', { class: 'lbl' }, c.label),
            c.from != null ? h('span', { class: 'was' }, said(c.from)) : null,
            c.from != null ? h('span', { class: 'arrow' }, '→') : null,
            h('span', { class: 'now' }, said(c.to)));
        })) : null;

      const msEntries = Object.entries(p.milestones || {});
      const milestoneBox = msEntries.length ? h('div', { class: 'intake-changes' },
        h('div', { class: 'intake-h' }, 'Operational timestamps (fills blank fields on movement)'),
        h('label', { class: 'intake-change' },
          (() => {
            const box = h('input', { type: 'checkbox', checked: applyMilestones });
            box.addEventListener('change', () => { applyMilestones = box.checked; renderActions(); });
            return box;
          })(),
          h('span', { class: 'lbl' }, 'Save extracted timestamps'),
          h('span', { class: 'now' }, msEntries.map(([k, v]) => `${k.replace(/_at$/, '').replace('_', ' ')}: ${String(v).replace('T', ' ')}`).join(' · '))))
        : null;

      const notes = p.notes.map((n) => h('div', { class: 'note' }, n));
      const needsReview = (p.milestone_review || []).length || p.changes.some((c) => c.conflict && !ticked.has(c.id));
      const actions = h('div', { class: 'intake-actions' });

      setChildren(body,
        h('div', { class: 'intake-mail' },
          h('div', { class: 'subject' }, mail.subject || p.document.filename),
          h('div', { class: 'small muted' },
            [mail.from, mail.sent ? fmtDateTime(mail.sent) : null,
              mail.attachments.length ? `${mail.attachments.length} attachment${mail.attachments.length > 1 ? 's' : ''} read` : null,
              mail.pages ? `PDF · ${mail.pages} page${mail.pages > 1 ? 's' : ''} read` : null]
              .filter(Boolean).join(' · '))),
        h('div', { class: 'intake-cols' },
          h('div', {},
            h('div', { class: 'intake-h' }, `What the ${noun} says`),
            facts),
          h('div', {},
            h('div', { class: 'form-grid two' },
              h('div', { class: 'f' }, h('label', {}, 'Read as'), kindSel),
              h('div', { class: 'f' }, h('label', {}, 'File as'), typeSel)),
            target)),
        newForm, changes, milestoneBox,
        ...(p.milestone_review || []).map((r) => h('div', { class: 'note' },
          `${r.label}: current ${r.current} · source ${r.incoming}. Choose which to keep in the import result.`)),
        notes, actions);

      function renderActions() {
        const n = p.changes.filter((c) => !c.fixed && ticked.has(c.id)).length;
        const msCount = applyMilestones && msEntries.length ? 1 : 0;
        const keeps = declined.size || (!applyMilestones && msEntries.length);
        let label;
        let disabled = busy;
        if (mode === 'new') label = 'Create movement';
        else if (mode === 'existing') {
          const typeChanges = docType !== p.document.doc_type;
          label = n ? `Apply ${n} change${n > 1 ? 's' : ''} to ${p.target.move_code}`
            : msCount ? `File & save timestamps on ${p.target.move_code}`
            : !filedHere ? `File on ${p.target.move_code}${p.changes.length ? ' without changes' : ''}`
            : typeChanges ? 'Save document type' : keeps ? 'Save keep choices' : needsReview ? 'Review differences' : 'Nothing to change';
          if (!n && !msCount && !keeps && filedHere && !typeChanges && !needsReview) disabled = true;
        } else { label = 'Pick a movement first'; disabled = true; }
        actions.replaceChildren(
          h('button', { class: 'btn', onclick: close }, mode === 'choose' && p.document.movement_id == null ? 'Leave in Unassigned' : 'Cancel'),
          h('button', { class: 'btn primary', disabled, onclick: apply }, busy ? 'Working…' : label));
      }
      renderActions();
    }

    adopt(first, false);
    const close = openModal({
      title: p.kind === 'recap' ? 'Deal recap' : p.kind === 't4' ? 'T4 nomination' : p.kind === 'inspector' ? 'Inspector report'
        : p.mail.is_mail ? 'Read email' : 'Read document',
      body, wide: true, actions: [], onClose: resolve,
    });
    render();
  });
}

/** Lets files be dropped anywhere on an area (the board), with a visible "drop here" state. */
export function wireAreaDrop(area, onFiles) {
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
  area.addEventListener('dragover', (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    area.classList.add('drop-target');
  });
  area.addEventListener('dragleave', (e) => {
    if (!area.contains(e.relatedTarget)) area.classList.remove('drop-target');
  });
  area.addEventListener('drop', (e) => {
    area.classList.remove('drop-target');
    if (e.defaultPrevented) return; // a dropzone inside the area already took the files
    const files = [...(e.dataTransfer?.files || [])];
    if (!files.length) return;
    e.preventDefault();
    onFiles(files);
  });
}
