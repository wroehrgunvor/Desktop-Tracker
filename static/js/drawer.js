import { api, post, put, del, upload, download } from './api.js';
import { state, on, refreshBoard } from './state.js';
import { h, fmtNum, fmtSigned, fmtDate, fmtDateTime, fmtDay, fmtWindow, fmtQty, sentenceCase, options, toast, debounce, parseNumber, stageName, linkageList } from './util.js';
import { confirmDialog } from './modals.js';
import { readUploaded, readDocument, canRead } from './intake.js';
import { typeChip, locClass, incotermTip } from './colorkey.js';
import { isConflict, resolveConflict, withWas, isRemote, openDocumentHere } from './share.js';
import { wireReorder } from './reorder.js';
import { unitCoaDialog, specChips } from './coas.js';

const drawerEl = () => document.getElementById('drawer');
let current = null;
let loadSeq = 0;
let saving = 0;      // saves on their way to HELM
let saveCount = 0;   // saves sent so far; a reload that started before one of them is out of date
let staleBy = null;  // who changed this movement while the user was typing in it
let checklistOpen = false;
let milestonesOpen = false;
let execOpen = null;        // null = auto-open when alerts/delays/timestamps exist
let delayFormOpen = false;
const termOpen = new Set(); // deal legs whose term-contract fields were opened by hand
let linkageBlank = false;   // "+ Add linkage" was clicked: an empty box for the next number is showing
const refreshBoardSoon = debounce(() => refreshBoard().catch((e) => toast(e.message, { kind: 'error' })), 200);

export function initDrawer() {
  on('restored', () => { if (state.drawerId) openDrawer(state.drawerId); });
  // The other person changed something (share.js follows HELM's change feed).
  on('remote-change', ({ ids, deleted, by }) => {
    if (!current || !ids.has(current.id)) return;
    if (deleted.has(current.id)) {
      const code = current.move_code;
      closeDrawer();
      toast(`${by || 'Someone else'} deleted ${code}`, { kind: 'warn', timeout: 8000 });
      return;
    }
    if (isTypingInDrawer()) {
      // Never replace a field under the cursor: say so, and catch up when the user leaves the field.
      staleBy = by || 'Someone else';
      showStaleNote();
    } else {
      reloadQuietly();
    }
  });
  drawerEl().addEventListener('focusout', () => setTimeout(() => {
    if (staleBy && !saving && !isTypingInDrawer()) reloadQuietly();
  }, 150));
}

function isTypingInDrawer() {
  const a = document.activeElement;
  return !!a && drawerEl().contains(a)
    && (a.tagName === 'TEXTAREA' || (a.tagName === 'INPUT' && !['checkbox', 'radio', 'file'].includes(a.type)));
}

function staleNote() {
  return h('div', { class: 'stale-note' },
    h('span', { class: 'grow' }, h('b', {}, staleBy), ' changed this movement while you were typing. It refreshes when you leave the field.'),
    h('button', { class: 'btn xs', onclick: reloadQuietly }, 'Refresh now'));
}

function showStaleNote() {
  const el = drawerEl();
  el.querySelector('.stale-note')?.remove();
  el.querySelector('.drawer-head')?.after(staleNote());
}

/** Fetch the open movement again without disturbing the scroll position or the focused field. */
async function reloadQuietly() {
  if (!current || saving) return;
  const id = current.id;
  const mark = saveCount;
  const mySeq = ++loadSeq;
  try {
    const detail = await api(`/movements/${id}`);
    if (mySeq !== loadSeq || mark !== saveCount || state.drawerId !== id) return;
    current = detail;
    staleBy = null;
    render();
  } catch (err) {
    if (err.status === 404 && state.drawerId === id) { closeDrawer(); toast('This movement was deleted', { kind: 'warn' }); }
  }
}

export async function openDrawer(id) {
  if (state.drawerId !== id) { linkageBlank = false; execOpen = null; delayFormOpen = false; }
  state.drawerId = id;
  const el = drawerEl();
  el.classList.add('open');
  el.setAttribute('aria-hidden', 'false');
  const mySeq = ++loadSeq;
  try {
    const detail = await api(`/movements/${id}`);
    if (mySeq !== loadSeq) return;
    current = detail;
    staleBy = null;
    render();
  } catch (err) {
    toast(err.message, { kind: 'error' });
    closeDrawer();
  }
}

export function closeDrawer() {
  linkageBlank = false;
  state.drawerId = null;
  current = null;
  staleBy = null;
  const el = drawerEl();
  el.classList.remove('open');
  el.setAttribute('aria-hidden', 'true');
}

export function isDrawerOpen() {
  return !!state.drawerId;
}

/** The record a PUT edits, as this window last saw it (sent along so HELM can spot a clash). */
function editedRecord(path) {
  const [, kind, id] = /^\/(movements|deals|tank-legs|delivery-units)\/(\d+)$/.exec(path) || [];
  if (!kind || !current) return null;
  if (kind === 'movements') return current.id === Number(id) ? current : null;
  if (kind === 'delivery-units') return (current.delivery_units || []).find((x) => x.id === Number(id)) || null;
  return (kind === 'deals' ? current.deals : current.tank_legs).find((x) => x.id === Number(id)) || null;
}

async function save(path, body, method = 'PUT') {
  const send = (b) => { saveCount += 1; return api(path, { method, body: b }); };
  let detail = null;
  saving += 1;
  try {
    try {
      detail = await send(method === 'PUT' ? withWas(body, editedRecord(path)) : body);
    } catch (err) {
      if (!isConflict(err)) throw err;
      // The other person changed the same field first: show both values and let the user pick.
      if (await resolveConflict(err) === 'mine') detail = await send(body);
    }
  } catch (err) {
    toast(err.message, { kind: 'error' });
    render();
    return false;
  } finally {
    saving -= 1;
  }
  if (!detail) { await reloadQuietly(); return false; } // kept the other person's value
  if (state.drawerId === detail.id) {
    current = detail;
    staleBy = null;
    render();
  }
  refreshBoardSoon();
  return true;
}

// ---------------------------------------------------------------- inputs

function textInput(key, value, onSave, { type = 'text', placeholder = '', cls = '' } = {}) {
  const input = h('input', { type, value: value ?? '', placeholder, class: cls, dataset: { key } });
  input.addEventListener('change', () => onSave(input.value));
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') input.blur(); });
  return input;
}

function numInput(key, value, onSave, { dp = 2, placeholder = '' } = {}) {
  const input = h('input', {
    type: 'text', class: 'num', placeholder, dataset: { key },
    value: value == null ? '' : fmtNum(value, dp),
  });
  input.addEventListener('focus', () => { if (value != null) input.value = String(value); input.select(); });
  input.addEventListener('blur', () => { if (input.value === String(value ?? '')) input.value = value == null ? '' : fmtNum(value, dp); });
  input.addEventListener('change', () => {
    const n = parseNumber(input.value);
    if (Number.isNaN(n)) { toast(`Not a number: ${input.value}`, { kind: 'error' }); input.value = value ?? ''; return; }
    onSave(n);
  });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') input.blur(); });
  return input;
}

function selectInput(key, values, value, onSave, opts = {}) {
  const sel = h('select', { dataset: { key } }, options(values, value, opts));
  sel.addEventListener('change', () => onSave(sel.value));
  return sel;
}

function areaInput(key, value, onSave, rows = 2) {
  const ta = h('textarea', { rows, dataset: { key } }, value ?? '');
  ta.addEventListener('change', () => onSave(ta.value));
  return ta;
}

const field = (label, input, cls = '') => h('div', { class: `f ${cls}` }, h('label', {}, label), input);

// ---------------------------------------------------------------- render

function render() {
  const el = drawerEl();
  if (!current) { el.replaceChildren(); return; }
  const active = document.activeElement;
  const focusKey = active && el.contains(active) ? active.dataset?.key : null;
  const scrollTop = el.querySelector('.drawer-body')?.scrollTop ?? 0;

  el.replaceChildren(...[renderHead(), staleBy ? staleNote() : null, h('div', { class: 'drawer-body' },
    renderWarnings(),
    renderFields(),
    renderDeliveryUnits(),
    renderDeals(),
    renderPlattsCheck(),
    renderTankLegs(),
    renderExecutionAndDelays(),
    renderChecklist(),
    renderDocuments())].filter(Boolean));

  const body = el.querySelector('.drawer-body');
  body.scrollTop = scrollTop;
  if (focusKey) {
    const target = el.querySelector(`[data-key="${CSS.escape(focusKey)}"]`);
    target?.focus();
  }
}

async function setStage(stage) {
  if (!current || stage === current.stage) return;
  const ok = await save(`/movements/${current.id}`, { stage });
  if (ok && current?.stage_gaps.length) {
    toast(`Marked ${stageName(stage)} — still to do: ${current.stage_gaps.map((g) => g.split(': ')[1]).join(', ')}`, { kind: 'warn', timeout: 7000 });
  }
}

/** Plain-language "what is left / what comes next" under the stage stepper. */
function nextStepHints(m) {
  const idx = m.checklist.findIndex((s) => s.stage === m.stage);
  const next = m.checklist[idx + 1];
  const open = m.stage_gaps.map((g) => g.split(': ')[1]);
  const out = [];
  if (open.length) out.push(h('div', { class: 'hint gaps' }, h('b', {}, 'Still to do: '), open.join(' · ')));
  if (next) {
    const need = next.items.filter((i) => !i.ok).map((i) => i.label);
    out.push(h('div', { class: `hint ${need.length ? 'next' : 'ready'}` },
      need.length
        ? h('span', {}, h('b', {}, `Next — ${stageName(next.stage)}: `), `needs ${need.join(' · ')}`)
        : h('span', {}, h('b', {}, `Ready for ${stageName(next.stage)}`), ' — everything it needs is in place'),
      h('button', { class: `btn xs ${need.length ? '' : 'primary'}`, onclick: () => setStage(next.stage) }, `Mark ${stageName(next.stage)} →`)));
  } else if (!open.length) {
    out.push(h('div', { class: 'hint ready' }, h('b', {}, '✓ Complete'), ' — actualised, with linkage and the inspector\'s final report on file'));
  }
  return out;
}

function renderHead() {
  const m = current;
  const lines = (m.description || '').split('\n').map((s) => s.trim()).filter(Boolean);
  const stepper = h('div', { class: 'stepper' }, m.checklist.map((step, i) => {
    const isCurrent = step.stage === m.stage;
    const gaps = step.items.filter((it) => !it.ok);
    const mark = step.reached ? (gaps.length ? '!' : '✓') : String(i + 1);
    return h('button', {
      class: `step ${step.reached ? 'reached' : ''} ${isCurrent ? 'current' : ''} ${step.reached && gaps.length ? 'has-gaps' : ''}`,
      title: step.items.map((it) => `${it.ok ? '✓' : '○'} ${it.label}`).join('\n') + '\n\nClick to set the stage',
      onclick: () => setStage(step.stage),
    }, h('span', { class: 'mark' }, mark), stageName(step.stage));
  }));
  const year = m.move_date.slice(0, 4);
  return h('div', { class: 'drawer-head' },
    h('div', { class: 'row1' },
      h('div', { class: 'headline' }, lines[0] || h('span', { class: 'muted' }, 'Untitled movement')),
      h('button', { class: 'btn xs', title: 'Copy as a New Deal movement (trade numbers cleared)', onclick: duplicate }, 'Duplicate'),
      h('button', { class: 'btn xs danger', onclick: remove }, 'Delete'),
      h('button', { class: 'btn xs close', title: 'Close (Esc)', onclick: closeDrawer }, '✕ Close')),
    h('div', { class: 'meta-line' },
      h('span', { class: 'code' }, m.move_code),
      h('span', {}, `${fmtDay(m.move_date)} ${year}`),
      m.window_start ? h('span', {}, `window ${fmtWindow(m.window_start, m.window_end)}`) : null,
      typeChip(m.movement_type),
      h('span', { class: `tag ${locClass(m.location)}` }, m.location),
      m.is_potential ? h('span', { class: 'pill potential' }, 'potential — not yet firm') : null,
      m.updated_by
        ? h('span', { class: 'changed-by', title: 'Who last changed this movement, its deal legs or its tank legs' }, `changed ${fmtDateTime(m.updated_at)} by ${m.updated_by}`)
        : null),
    lines.length > 1 ? h('div', { class: 'more-lines' }, lines.slice(1).join('\n')) : null,
    stepper,
    nextStepHints(m));
}

async function duplicate() {
  const copy = await post(`/movements/${current.id}/duplicate`);
  await refreshBoard();
  openDrawer(copy.id);
  toast(`Created ${copy.move_code} (trade numbers cleared)`);
}

async function remove() {
  const ok = await confirmDialog(`Delete ${current.move_code}? Its deal and tank legs are removed; linked documents wait on the To Do tab to be linked again.`, { okLabel: 'Delete', danger: true });
  if (!ok) return;
  const id = current.id;
  await del(`/movements/${id}`);
  closeDrawer();
  await refreshBoard();
  toast('Movement deleted');
}

function renderWarnings() {
  const ws = current.warnings;
  if (!ws.length) return null;
  const icon = { danger: '▲', warning: '!', info: 'i' };
  return h('div', { class: 'warn-list' }, ws.map((w) => h('div', { class: `warn-item ${w.severity}` },
    h('span', { class: 'ico' }, icon[w.severity] || '!'),
    h('div', { class: 'txt' }, h('div', { class: 't' }, w.code === 'unallocated' ? 'No tank assigned' : w.title), h('div', {}, w.detail)),
    w.action?.type === 'provisional_leg'
      ? h('button', {
          class: 'btn primary',
          title: 'Adds a planned tank leg from contract quantity × bbl per unit. You can change the tank or volume afterwards.',
          onclick: () => save(`/movements/${current.id}/provisional-leg`, { tank_id: w.action.tank_id }, 'POST'),
        }, `Assign ${fmtSigned(w.action.planned_bbl)} bbl to ${w.action.tank_id}`)
      : null)));
}

/** The movement's linkage numbers, a box each: as many as it needs (one per grade, one for product in transit).
 *  They are saved together in the movement's linkage text as "A / B / C". */
function linkageField(m) {
  const numbers = linkageList(m.linkage);
  const rows = numbers.length ? [...numbers] : [''];
  if (linkageBlank && numbers.length) rows.push('');
  const keyOf = (i) => `m.linkage.${i}`;
  const typed = () => [...drawerEl().querySelectorAll('.linkage-row input')].map((x) => x.value); // what the boxes hold now
  const saveAll = (values) => {
    linkageBlank = false;
    const text = linkageList(values.join('\n')).join(' / ');
    if (text === numbers.join(' / ')) { render(); return; } // an empty box taken away again: nothing to save
    save(`/movements/${m.id}`, { linkage: text });
  };
  const addBox = () => {
    linkageBlank = true;
    render();
    drawerEl().querySelector(`[data-key="${keyOf(numbers.length)}"]`)?.focus();
  };
  return h('div', { class: 'f' },
    h('label', {}, numbers.length > 1 ? `Linkage (${numbers.length})` : 'Linkage'),
    h('div', { class: 'linkages' },
      rows.map((v, i) => h('div', { class: 'linkage-row' },
        textInput(keyOf(i), v, () => saveAll(typed()), { cls: 'mono', placeholder: '000000FUO' }),
        rows.length > 1 ? h('button', {
          class: 'btn xs', tabindex: -1, title: v ? `Remove linkage ${v} from this movement` : 'Take this empty box away',
          onclick: () => saveAll(typed().filter((_, j) => j !== i)),
        }, '✕') : null)),
      h('button', {
        class: 'linkbtn small', dataset: { key: 'm.linkage.add' },
        title: 'Add another linkage number to this movement, for example one per grade or one for product in transit',
        onclick: addBox,
      }, '+ Add linkage')));
}

function renderFields() {
  const m = current;
  const meta = state.meta;
  const saveField = (f) => (v) => save(`/movements/${m.id}`, { [f]: v });
  const rowsFor = (v) => ((v || '').includes('\n') || (v || '').length > 52 ? 2 : 1);
  return h('div', { class: 'section' },
    h('header', {}, 'Movement'),
    h('div', { class: 'content form-grid' },
      field('Date', textInput('m.move_date', m.move_date, saveField('move_date'), { type: 'date' })),
      field('Window from', textInput('m.window_start', m.window_start, saveField('window_start'), { type: 'date' })),
      field('Window to', textInput('m.window_end', m.window_end, saveField('window_end'), { type: 'date' })),
      field('Potential', h('label', { class: 'check-label', title: 'Potential deals can be switched off in the Tank Projection' },
        h('input', { type: 'checkbox', checked: m.is_potential, dataset: { key: 'm.is_potential' }, onchange: (e) => save(`/movements/${m.id}`, { is_potential: e.target.checked }) }),
        'Not yet firm')),
      field('Type', selectInput('m.movement_type', meta.movement_types, m.movement_type, saveField('movement_type'))),
      field('Location', selectInput('m.location', meta.locations, m.location, saveField('location'))),
      field('Transport (vessel / barge / cars)', textInput('m.transport', m.transport, saveField('transport'), { placeholder: 'TBN' }), 'span2'),
      field('Inspector', selectInput('m.inspector', meta.inspectors, m.inspector, saveField('inspector'), { blank: true })),
      field('T4 #', textInput('m.t4_number', m.t4_number, saveField('t4_number'), { cls: 'mono', placeholder: 'KME-GUN-FUELOIL-000-XXX' }), 'span2'),
      linkageField(m),
      field('Description', areaInput('m.description', m.description, saveField('description'), rowsFor(m.description)), 'span2'),
      field('Notes', areaInput('m.notes', m.notes, saveField('notes'), rowsFor(m.notes)), 'span2'),
    ));
}

/** "Sell 20 kb LSFO to Shell · DAP" — one readable line per deal leg. */
function dealSentence(d) {
  const verb = d.side === 'INTERNAL' ? 'Internal' : sentenceCase(d.side);
  const what = [fmtQty(d.contract_qty, d.contract_unit), d.grade].filter(Boolean).join(' ');
  const who = d.counterparty ? `${d.side === 'BUY' ? 'from' : d.side === 'SELL' ? 'to' : '·'} ${d.counterparty}` : '';
  const inco = d.incoterm && d.incoterm !== 'N/A' ? `· ${d.incoterm}` : '';
  return [verb, what, who, inco].filter(Boolean).join(' ');
}

function movementQtyBbl(m, deal = null) {
  const actualLegs = (m.tank_legs || []).filter((l) => l.actual_bbl != null);
  if (actualLegs.length) return Math.abs(actualLegs.reduce((s, l) => s + l.actual_bbl, 0));
  if (deal?.bbl_equiv != null && deal.bbl_equiv > 0) return deal.bbl_equiv;
  const effTotal = Math.abs((m.tank_legs || []).reduce((s, l) => s + l.effective_bbl, 0));
  return effTotal > 0 ? effTotal : null;
}

function sendUnitToAdjust(m, source, deal = null) {
  const qtyBbl = source.volume_bbl ?? source.total_bbl ?? movementQtyBbl(m, deal);
  document.dispatchEvent(new CustomEvent('open-adjust', {
    detail: {
      api: source.api,
      sg: source.sg,
      visc: source.visc ?? source.visc50 ?? null,
      qtyBbl,
      qty: deal?.contract_qty ?? null,
      unit: deal?.contract_unit ?? null,
      label: `${m.move_code} · ${source.name || 'Composite'}`,
    },
  }));
}

async function uploadCoaForUnit(m, files, targetUnit = null) {
  if (!files.length) return;
  for (const f of files) {
    try {
      const r = await upload([f], {
        movementId: m.id,
        docType: /\bcoq\b|quality/i.test(f.name) ? 'COQ' : 'COA',
      });
      const res = r.results[0];
      if (!res) continue;
      if (state.drawerId === m.id) await openDrawer(m.id);
      refreshBoardSoon();
      const updated = await unitCoaDialog({
        movement: current || m,
        unit: targetUnit,
        documentId: res.document_id,
      });
      if (updated && state.drawerId === m.id) {
        current = updated;
        render();
      }
    } catch (err) {
      toast(`${f.name}: ${err.message}`, { kind: 'error' });
    }
  }
}

function defaultCarrierForMove(mtype) {
  const mt = (mtype || '').toUpperCase();
  if (mt === 'VESSEL') return 'VESSEL';
  if (mt === 'RAIL') return 'RAIL';
  if (mt === 'TRUCK') return 'TRUCK';
  if (mt === 'TANK TRANSFER') return 'TRANSFER';
  return 'BARGE';
}

function renderDeliveryUnits() {
  const m = current;
  const units = m.delivery_units || [];
  const cands = m.transport_unit_candidates || [];
  const isPhysical = m.movement_type !== 'BOOKOUT';
  const defaultCarrier = defaultCarrierForMove(m.movement_type);
  const addLabel = {
    VESSEL: '+ Add vessel',
    BARGE: '+ Add barge',
    RAIL: '+ Add rail cut',
    TRUCK: '+ Add truck',
    TRANSFER: '+ Add transfer COA',
  }[defaultCarrier] || '+ Add parcel';
  const defaultNoun = {
    VESSEL: 'vessel',
    BARGE: 'barge',
    RAIL: 'rail cut',
    TRUCK: 'truck',
    TRANSFER: 'tank transfer parcel',
  }[defaultCarrier] || 'cargo / parcel';
  const primaryCp = (m.deals || []).find((d) => d.counterparty)?.counterparty || '';

  const sectionPicker = h('input', {
    type: 'file', multiple: true, class: 'hidden', accept: '.pdf,.msg,.eml,.xlsx,.xls,.csv,.txt',
    onchange: (e) => { const files = [...e.target.files]; e.target.value = ''; uploadCoaForUnit(m, files, null); },
  });

  const openEditor = async (unit = null, extra = {}) => {
    const updated = await unitCoaDialog({ movement: m, unit, ...extra });
    if (updated && state.drawerId === m.id) {
      current = updated;
      render();
    }
  };

  const cards = units.map((u) => {
    const unitPicker = h('input', {
      type: 'file', class: 'hidden', accept: '.pdf,.msg,.eml,.xlsx,.xls,.csv,.txt',
      onchange: (e) => { const files = [...e.target.files]; e.target.value = ''; uploadCoaForUnit(m, files, u); },
    });
    const hasSpecs = (u.specs || []).length > 0;
    const card = h('div', { class: 'unit-card', dataset: { id: u.id } },
      unitPicker,
      h('div', { class: 'unit-head' },
        units.length > 1 ? h('span', { class: 'leg-grip', title: 'Drag up or down to reorder cargo / parcel units' }, '⋮⋮') : null,
        h('span', { class: `unit-badge unit-${u.unit_type.toLowerCase()}` }, u.unit_type),
        h('b', { class: 'unit-name' }, u.name),
        u.volume_bbl != null ? h('span', { class: 'unit-vol num' }, `${fmtNum(u.volume_bbl)} bbl`) : null,
        u.sample_date ? h('span', { class: 'small muted' }, `sampled ${fmtDate(u.sample_date)}`) : null,
        u.lab ? h('span', { class: 'small muted' }, `· ${u.lab}`) : null,
        h('span', { class: 'spacer' }),
        h('button', {
          class: `btn xs ${hasSpecs ? '' : 'primary'}`,
          title: 'Enter or edit API, viscosity, sulfur, MCR, metals and other specs',
          onclick: () => openEditor(u),
        }, hasSpecs ? 'Edit specs' : '+ Enter specs'),
        u.document_id
          ? [
              h('button', {
                class: 'btn xs',
                title: `Open ${u.filename || 'linked COA'}`,
                onclick: () => openDoc(u.document_id),
              }, 'Open COA'),
              h('button', {
                class: 'btn xs',
                title: `Copy ${u.filename || 'COA file'} to clipboard — press Ctrl+V in Outlook to attach`,
                onclick: () => copyDoc(u.document_id, u.filename),
              }, 'Copy'),
            ]
          : h('button', {
              class: 'btn xs',
              title: 'Attach & read a COA / COQ PDF or email onto this cargo / parcel',
              onclick: () => unitPicker.click(),
            }, 'Read PDF…'),
        (u.api != null || u.visc != null)
          ? h('button', {
              class: 'btn xs',
              title: 'Send API / SG / Viscosity and volume to the Adjustments calculator',
              onclick: () => sendUnitToAdjust(m, u, m.deals?.[0] || null),
            }, 'Adjust →')
          : null,
        h('button', {
          class: 'btn xs danger',
          title: `Remove ${u.name} from this movement`,
          onclick: async () => {
            if (await confirmDialog(`Remove ${u.unit_type.toLowerCase()} ${u.name}${hasSpecs ? ' and its entered COA specs' : ''}?`, { okLabel: 'Remove', danger: true })) {
              save(`/delivery-units/${u.id}`, undefined, 'DELETE');
            }
          },
        }, '✕')),
      hasSpecs
        ? h('div', { class: 'unit-specs', title: 'Click to view or edit full COA specs', onclick: () => openEditor(u) },
            specChips(u.specs, 8),
            u.metals_total != null
              ? h('span', { class: 'spec-chip metals-sum', title: 'Sum of measured metals (V, Ni, Na, Fe, Al+Si, Ca, Zn, P) in mg/kg (ppm)' },
                  h('span', { class: 'k' }, 'Metals Σ'), ' ', h('b', {}, fmtNum(u.metals_total, 1)), ' ppm')
              : null)
        : h('div', { class: 'unit-empty small muted' },
            'No specs recorded yet — click ', h('b', {}, '+ Enter specs'), ' to type figures, or drop a COA PDF onto this card.'),
      u.notes ? h('div', { class: 'unit-notes small muted' }, u.notes) : null);
    wireDrop(card, (files) => uploadCoaForUnit(m, files, u));
    return card;
  });

  const comp = m.unit_composite;
  const compBar = (units.length >= 2 && comp && comp.with_specs >= 1)
    ? h('div', { class: 'unit-composite' },
        h('span', { class: 'unit-comp-title' },
          `Composite (${comp.with_specs}/${comp.count}${comp.total_bbl ? ` · ${fmtNum(comp.total_bbl)} bbl` : ''}):`),
        comp.api != null ? h('span', { class: 'spec-chip' }, h('span', { class: 'k' }, 'API'), ' ', h('b', {}, comp.api.toFixed(2))) : null,
        comp.sg != null ? h('span', { class: 'spec-chip' }, h('span', { class: 'k' }, 'SG'), ' ', h('b', {}, comp.sg.toFixed(4))) : null,
        comp.visc50 != null ? h('span', { class: 'spec-chip' }, h('span', { class: 'k' }, 'Visc 50°C'), ' ', h('b', {}, fmtNum(comp.visc50, 1)), ' cSt') : null,
        comp.sulfur != null ? h('span', { class: 'spec-chip' }, h('span', { class: 'k' }, 'S'), ' ', h('b', {}, comp.sulfur.toFixed(3)), ' wt%') : null,
        comp.carbon != null ? h('span', { class: 'spec-chip' }, h('span', { class: 'k' }, 'MCR'), ' ', h('b', {}, comp.carbon.toFixed(2)), ' wt%') : null,
        comp.metals_total ? h('span', { class: 'spec-chip metals-sum' }, h('span', { class: 'k' }, 'Metals Σ'), ' ', h('b', {}, fmtNum(comp.metals_total.avg, 1)), ' ppm') : null,
        (comp.api != null || comp.visc50 != null)
          ? h('button', {
              class: 'btn xs',
              style: { marginLeft: 'auto' },
              title: 'Send composite API / SG / Viscosity and total volume to Adjustments',
              onclick: () => sendUnitToAdjust(m, { ...comp, name: `Composite (${comp.with_specs})` }, m.deals?.[0] || null),
            }, 'Adjust composite →')
          : null)
    : null;

  let emptyEl = null;
  if (!units.length) {
    if (isPhysical) {
      emptyEl = h('div', { class: 'dropzone compact unit-drop-empty', onclick: () => sectionPicker.click() },
        h('span', {},
          h('b', {}, 'Drop a COA / COQ file here'),
          ` to add a ${defaultNoun} COA & read its specs — or use `,
          h('b', {}, addLabel),
          ' above to enter specs manually',
          cands.length ? ` (or seed ${cands.join(' / ')} from Transport)` : '',
          '.'));
      wireDrop(emptyEl, (files) => uploadCoaForUnit(m, files, null));
    } else {
      emptyEl = h('div', { class: 'muted small' }, 'Add a cargo / parcel unit above if you need to track COA quality on this movement.');
    }
  }

  const content = h('div', { class: 'content' }, sectionPicker, units.length ? cards : emptyEl, compBar);
  if (units.length > 1) {
    wireReorder(content, {
      item: '.unit-card',
      handle: '.leg-grip',
      order: (ids) => save(`/movements/${m.id}/units/order`, { order: ids.map(Number) }, 'POST'),
    });
  }

  return h('div', { class: 'section' },
    h('header', {},
      `Cargo / Parcel COAs (${units.length})`,
      units.length ? h('span', { class: 'small muted' }, 'vessel · barge · rail · truck · transfer specs') : null,
      h('div', { class: 'right' },
        cands.length
          ? h('button', {
              class: 'btn xs primary',
              title: `Create cargo / parcel ${cands.length > 1 ? 'units' : 'unit'} from the Transport field (${cands.join(', ')})`,
              onclick: () => save(`/movements/${m.id}/units/from-transport`, {}, 'POST'),
            }, `+ From Transport (${cands.join(', ')})`)
          : null,
        primaryCp
          ? h('button', {
              class: 'linkbtn small',
              title: `Open Cargo & Parcel Quality filtered to ${primaryCp}`,
              onclick: () => document.dispatchEvent(new CustomEvent('open-coa-tracker', { detail: { counterparty: primaryCp } })),
            }, `${primaryCp} quality log →`)
          : null,
        units.length
          ? h('button', { class: 'btn xs', title: 'Drop or pick a COA / COQ file to read onto a new cargo / parcel unit', onclick: () => sectionPicker.click() }, 'Read COA file…')
          : null,
        h('button', {
          class: `btn xs ${!units.length && !cands.length && isPhysical ? 'primary' : ''}`,
          onclick: () => openEditor(null, { defaultType: defaultCarrier }),
        }, addLabel))),
    content);
}

function renderDeals() {
  const m = current;
  const meta = state.meta;
  const saveDeal = (d, f) => (v) => save(`/deals/${d.id}`, { [f]: v });
  const cards = m.deals.map((d) => {
    const k = (f) => `d.${d.id}.${f}`;
    const isTerm = !!d.term_stem || d.term_lifting_no != null || termOpen.has(d.id);
    const unitWord = { KB: 'kb', MT: 'mt', CARS: 'car' }[d.contract_unit];
    const isMt = d.contract_unit === 'MT';
    const offers = m.coa_api || [];
    const unitOffers = m.unit_coa_api || [];
    const adjSource = (m.unit_composite && (m.unit_composite.api != null || m.unit_composite.visc50 != null))
      ? { ...m.unit_composite, name: `Composite (${m.unit_composite.with_specs})` }
      : (m.delivery_units || []).find((u) => u.api != null || u.visc != null) || null;
    const sliderBox = (f, label, what, hasCalc = true) => h('label', {
      class: 'check-label',
      title: `${what}. The board shows a tag on the leg, and once it has moved the To Do tab asks for the adjustment to be worked out${hasCalc ? ' (Adjustments tab)' : ''}.`,
    },
      h('input', { type: 'checkbox', checked: !!d[f], dataset: { key: k(f) }, onchange: (e) => save(`/deals/${d.id}`, { [f]: e.target.checked }) }),
      label);
    return h('div', { class: 'leg-card', dataset: { id: d.id } },
      h('div', { class: 'leg-title' },
        m.deals.length > 1 ? h('span', { class: 'leg-grip', title: 'Drag up or down to change the order of the legs' }, '⋮⋮') : null,
        h('span', { class: `side side-${d.side}` }, d.side === 'INTERNAL' ? 'INT' : d.side),
        h('span', { class: 'leg-summary' }, dealSentence(d)),
        d.bbl_equiv == null
          ? h('span', { class: 'leg-bbl missing' }, 'enter qty')
          : h('span', { class: 'leg-bbl', title: 'Contract quantity × bbl per unit' }, `≈ ${fmtNum(d.bbl_equiv)} bbl`),
        !isTerm ? h('button', { class: 'linkbtn small', title: 'Link to a term contract', onclick: () => { termOpen.add(d.id); render(); } }, '+ Term') : null,
        h('button', {
          class: 'btn xs danger', title: 'Remove this deal leg',
          onclick: async () => { if (await confirmDialog(`Remove the ${d.side} ${d.trade_number || ''} leg?`, { okLabel: 'Remove', danger: true })) save(`/deals/${d.id}`, undefined, 'DELETE'); },
        }, 'Remove')),
      h('div', { class: 'leg-grid g1' },
        field('Side', selectInput(k('side'), meta.sides, d.side, saveDeal(d, 'side'))),
        field('Counterparty', (() => {
          const inp = textInput(k('counterparty'), d.counterparty, saveDeal(d, 'counterparty'));
          inp.setAttribute('list', 'drawer-cp-list');
          return inp;
        })()),
        field('Trade #', textInput(k('trade_number'), d.trade_number, saveDeal(d, 'trade_number'), { cls: 'mono', placeholder: 'ZP… / ZS…' })),
        field('Grade', selectInput(k('grade'), meta.grades, d.grade, saveDeal(d, 'grade'), { blank: true })),
        h('div', { class: 'f', title: incotermTip(d.incoterm) || 'Set the Incoterm 2020 rule for this leg' },
          h('label', {}, 'Incoterm'),
          selectInput(k('incoterm'), meta.incoterms, d.incoterm, saveDeal(d, 'incoterm'), { blank: true }))),
      h('div', { class: `leg-grid g2 ${isMt ? 'mt' : ''}` },
        field('Quantity', numInput(k('contract_qty'), d.contract_qty, saveDeal(d, 'contract_qty'), { dp: 2 })),
        field('Unit', selectInput(k('contract_unit'), meta.units, d.contract_unit, saveDeal(d, 'contract_unit'))),
        isMt ? h('div', { class: 'f', title: 'The API gravity of this cargo. With it, the barrels per metric ton come from the API conversion table instead of the default. Empty it to go back to the default.' },
          h('label', {}, 'API'),
          numInput(k('api_gravity'), d.api_gravity, saveDeal(d, 'api_gravity'), { dp: 1, placeholder: '°API' })) : null,
        h('div', {
          class: 'f',
          title: d.api_gravity != null
            ? `From the API conversion table at ${d.api_gravity} °API. Type a figure here to use your own instead.`
            : `Used to estimate barrels. Default for this unit and grade: ${d.default_bbl_per_unit}.${isMt ? ' Type the API beside it to take the figure from the conversion table.' : ''}`,
        },
          h('label', {}, unitWord ? `bbl/${unitWord}` : 'Conv.'),
          numInput(k('est_bbl_per_unit'), d.est_bbl_per_unit, saveDeal(d, 'est_bbl_per_unit'), { dp: isMt ? 4 : 2 })),
        field('Pricing', h('label', { class: 'check-label', title: 'Loadport sales (FOB, FAS, FCA, CFR, CIF, CPT, CIP) in the Platts window need the terminal nomination 72 h before laycan' },
          h('input', { type: 'checkbox', checked: !!d.is_platts_window, dataset: { key: k('platts') }, onchange: (e) => save(`/deals/${d.id}`, { is_platts_window: e.target.checked }) }),
          'Platts')),
        field('Notes', textInput(k('notes'), d.notes, saveDeal(d, 'notes')))),
      h('div', { class: 'leg-extra' },
        d.is_platts_window && d.side === 'SELL' ? h('div', {
          class: 'f',
          title: 'Platts specification profile checked against outbound shore tank and loaded cargo / parcel COAs',
        },
          h('label', {}, 'Platts spec'),
          (() => {
            const autoName = d.grade === 'HSFO' ? 'USGC HSFO'
              : d.grade === 'CUTTERSTOCK' ? 'USGC LCO'
              : 'USGC 0.5% MF';
            const specOpts = (meta.platts_specs || []).map((p) => [p.code, `${p.name} (${p.symbols})`]);
            const sel = h('select', { dataset: { key: k('platts_spec') }, class: 'platts-spec-sel' },
              options(specOpts, d.platts_spec || '', { blank: true, blankLabel: `Auto (${autoName})` }));
            sel.addEventListener('change', () => save(`/deals/${d.id}`, { platts_spec: sel.value || null }));
            return sel;
          })()) : null,
        h('div', { class: 'f' },
          h('label', {}, 'Price adjustment'),
          h('div', { class: 'leg-checks' },
            sliderBox('api_slider', 'API slider', 'This deal has an API (gravity) price adjustment'),
            sliderBox('visc_slider', 'Viscosity slider', 'This deal has a viscosity price adjustment'),
            sliderBox('flash_slider', 'Flash slider', 'This deal has a flash point price adjustment', false),
            (d.api_slider || d.visc_slider) && adjSource
              ? h('button', {
                  class: 'btn xs',
                  title: `Open the Adjustments calculator pre-filled with ${adjSource.name}'s COA figures`,
                  onclick: () => sendUnitToAdjust(m, adjSource, d),
                }, 'Work out slider →')
              : null)),
        isMt && unitOffers.length ? h('div', { class: 'f' },
          h('label', {}, 'API on cargo / parcel COA'),
          h('div', { class: 'coa-api' }, unitOffers.map((c) => h('button', {
            class: `btn xs ${d.api_gravity === c.api ? 'primary' : ''}`,
            title: `${c.label}, sampled ${fmtDate(c.sample_date, true)}${c.from !== 'API' ? ` (${c.from})` : ''}. Click to use ${c.api} °API for this leg.`,
            onclick: () => save(`/deals/${d.id}`, { api_gravity: c.api }),
          }, `${c.label} · ${c.api}`)))) : null,
        isMt && offers.length ? h('div', { class: 'f' },
          h('label', {}, 'API on the tank\'s latest COA'),
          h('div', { class: 'coa-api' }, offers.map((c) => h('button', {
            class: `btn xs ${d.api_gravity === c.api ? 'primary' : ''}`,
            title: `Tank ${c.tank_id}, sampled ${fmtDate(c.sample_date, true)}${c.from === 'SG' ? ' (worked out from its specific gravity)' : ''}. Click to use ${c.api} °API for this leg.`,
            onclick: () => save(`/deals/${d.id}`, { api_gravity: c.api }),
          }, `${c.tank_id} · ${c.api}`)))) : null),
      isTerm
        ? h('div', { class: 'leg-grid g3' },
            field('Term contract', (() => {
              const choices = (state.board?.term_choices || []).filter(
                (tc) => tc.period_status === 'active' || tc.period_status === 'upcoming' || tc.term_stem === d.term_stem,
              );
              const opts = choices.map((tc) => [
                tc.term_stem,
                `${tc.title} (${tc.side}${tc.monthly_qty != null ? ` · ${fmtQty(tc.monthly_qty, tc.monthly_unit)}/mo` : ''})`,
              ]);
              if (d.term_stem && !opts.some(([v]) => v === d.term_stem)) {
                const fallbackTitle = [d.counterparty, d.grade].filter(Boolean).join(' · ') || d.term_stem;
                opts.push([d.term_stem, fallbackTitle]);
              }
              const sel = h('select', { dataset: { key: k('term_stem') } },
                options(opts, d.term_stem || '', { blank: true, blankLabel: '— Choose term contract —' }));
              sel.addEventListener('change', () => {
                const chosen = sel.value || null;
                if (!chosen) {
                  save(`/deals/${d.id}`, { term_stem: null, term_lifting_no: null, term_month: null });
                  return;
                }
                const tc = choices.find((x) => x.term_stem === chosen);
                const patch = { term_stem: chosen };
                if (tc) {
                  if (d.term_lifting_no == null && tc.next_lifting_no != null) patch.term_lifting_no = tc.next_lifting_no;
                  if (!d.counterparty && tc.counterparty) patch.counterparty = tc.counterparty;
                  if (!d.grade && tc.grade && meta.grades.includes(tc.grade)) patch.grade = tc.grade;
                  if (!d.incoterm && tc.incoterm) patch.incoterm = tc.incoterm;
                  if (!d.trade_number && tc.next_trade_number) patch.trade_number = tc.next_trade_number;
                }
                save(`/deals/${d.id}`, patch);
              });
              return sel;
            })()),
            field('Lifting #', numInput(k('term_lifting_no'), d.term_lifting_no, saveDeal(d, 'term_lifting_no'), { dp: 0 })),
            field('Quota month', textInput(k('term_month'), d.term_month, (v) => saveDeal(d, 'term_month')(v || null), {
              type: 'month', placeholder: m.move_date.slice(0, 7),
            })),
            h('div', { class: 'f', style: { flexDirection: 'row', alignItems: 'center', gap: '6px' } },
              d.term_stem
                ? h('button', {
                    class: 'btn xs',
                    onclick: () => document.dispatchEvent(new CustomEvent('open-term', {
                      detail: { month: d.term_month || m.move_date.slice(0, 7), stem: d.term_stem },
                    })),
                  }, 'Manage term →')
                : h('button', {
                    class: 'linkbtn small',
                    onclick: () => document.dispatchEvent(new CustomEvent('open-term', {
                      detail: { month: m.move_date.slice(0, 7) },
                    })),
                  }, 'Open terms →'),
              d.term_stem
                ? h('button', {
                    class: 'linkbtn small',
                    title: 'Detach this deal leg from the term contract',
                    onclick: () => save(`/deals/${d.id}`, { term_stem: null, term_lifting_no: null, term_month: null }),
                  }, 'Detach')
                : null))
        : null);
  });
  const p = m.position;
  const summary = p.commercial
    ? h('div', { class: 'position-line' },
        h('span', {}, 'Buys ', h('b', {}, fmtNum(p.buys) || '0')),
        h('span', {}, 'Sells ', h('b', {}, fmtNum(p.sells) || '0')),
        h('span', {}, 'Net ', h('b', {}, `${fmtSigned(p.net) || '0'} bbl`)),
        p.pass_through ? h('span', { class: 'pill', title: 'Buy and sell offset each other, so no tank allocation is expected' }, 'pass-through') : null,
        !p.known ? h('span', { class: 'pill warn' }, 'a quantity is missing') : null)
    : null;
  const add = (side) => save(`/movements/${m.id}/deals`, {
    side,
    contract_unit: 'KB',
    incoterm: side === 'INTERNAL' ? 'N/A' : null,
    grade: m.deals[0]?.grade || null,
  }, 'POST');
  const cpList = h('datalist', { id: 'drawer-cp-list' }, (state.board?.counterparties || []).map((c) => h('option', { value: c })));
  const content = h('div', { class: 'content' },
    cpList,
    m.deals.length ? cards : h('div', { class: 'muted' }, 'No deal legs yet — add the buy and/or sell this movement fulfils.'),
    summary);
  // Buys are listed before sells by themselves; dragging a leg by its grip sets an order of your own.
  wireReorder(content, {
    item: '.leg-card', handle: '.leg-grip',
    order: (ids) => save(`/movements/${m.id}/deals/order`, { order: ids.map(Number) }, 'POST'),
  });
  return h('div', { class: 'section' },
    h('header', {}, `Deal legs (${m.deals.length})`,
      h('div', { class: 'right' },
        h('button', { class: 'btn xs', onclick: () => add('BUY') }, '+ Buy'),
        h('button', { class: 'btn xs', onclick: () => add('SELL') }, '+ Sell'),
        h('button', { class: 'btn xs', title: 'Tank-to-tank transfer or other non-commercial leg', onclick: () => add('INTERNAL') }, '+ Internal'))),
    content);
}

function renderPlattsCheck() {
  const pc = current?.platts_check;
  if (!pc || !pc.legs?.length) return null;

  const badgeInfo = {
    fail: ['danger', '✗ Off-spec'],
    warn: ['warn', '⚠ Check specs'],
    ok: ['ok', '✓ Within Platts limits'],
    pending: ['', 'Waiting on COA'],
  }[pc.status] || ['', pc.status];

  const statusLabel = {
    ok: 'OK',
    warn: 'Near limit',
    slider: 'Slider',
    fail: 'OFF-SPEC',
  };

  const blocks = pc.legs.map((lc) => {
    const hasShore = lc.rows.some((r) => r.shore_reading != null);
    const hasLoaded = lc.rows.some((r) => r.loaded_reading != null);
    const cpTag = lc.counterparty ? ` → ${lc.counterparty}` : '';
    const srcText = [
      lc.shore_label ? `Shore: ${lc.shore_label}` : null,
      lc.loaded_label ? `Loaded: ${lc.loaded_label}` : null,
    ].filter(Boolean).join(' · ');

    return h('div', { class: 'platts-card-block' },
      h('div', { class: 'platts-card-head' },
        h('div', {},
          h('div', { class: 'platts-card-title' }, `${lc.profile_name} (${lc.profile_symbols})${cpTag}`),
          h('div', { class: 'platts-card-basis' }, srcText || lc.profile_basis)),
        lc.is_override ? h('span', { class: 'pill', title: 'Explicit Platts assessment selected on deal leg' }, 'Override') : null),
      lc.alerts?.length
        ? h('div', { class: 'platts-alerts' }, lc.alerts.map((a) => h('div', { class: `platts-alert ${a.severity}` }, a.text)))
        : null,
      lc.rows.length
        ? h('table', { class: 'sub platts-table' },
            h('thead', {}, h('tr', {},
              h('th', {}, 'Parameter'),
              h('th', {}, 'Platts limit'),
              hasShore ? h('th', { title: lc.shore_label || 'Outbound shore tank / blend COA' }, 'Shore / Blend') : null,
              hasLoaded ? h('th', { title: lc.loaded_label || 'Loaded cargo / parcel COA' }, 'Cargo / Parcel') : null,
              h('th', {}, 'Status'))),
            h('tbody', {}, lc.rows.map((r) => h('tr', {
              class: r.status === 'fail' ? 'row-fail' : r.status === 'warn' ? 'row-warn' : '',
              title: r.note || null,
            },
              h('td', {}, r.label),
              h('td', { class: 'muted' }, r.limit),
              hasShore ? h('td', { class: 'val' }, r.shore_reading || '—') : null,
              hasLoaded ? h('td', { class: 'val' }, r.loaded_reading || '—') : null,
              h('td', {}, h('span', { class: `platts-st ${r.status}`, title: r.note || null }, statusLabel[r.status] || r.status))))))
        : (!lc.alerts?.length
            ? h('div', { class: 'muted small' }, 'Assign an outbound shore tank with a filed COA (or add a cargo / parcel COA) to verify Platts specs.')
            : null));
  });

  return h('div', { class: 'section' },
    h('header', {},
      'Platts spec check',
      h('div', { class: 'right' },
        h('span', { class: `pill ${badgeInfo[0]}` }, badgeInfo[1]))),
    h('div', { class: 'content' }, blocks));
}

function renderTankLegs() {
  const m = current;
  const meta = state.meta;
  const tankIds = meta.tanks.map((t) => t.id);
  const saveLeg = (l, f) => (v) => save(`/tank-legs/${l.id}`, { [f]: v });
  const rows = m.tank_legs.map((l) => {
    const k = (f) => `t.${l.id}.${f}`;
    const ctx = m.tank_context[l.tank_id] || {};
    return h('tr', {},
      h('td', { style: { width: '84px' } }, selectInput(k('tank_id'), tankIds, l.tank_id, saveLeg(l, 'tank_id'))),
      h('td', {}, numInput(k('planned_bbl'), l.planned_bbl, saveLeg(l, 'planned_bbl'))),
      h('td', {}, numInput(k('bol_bbl'), l.bol_bbl, saveLeg(l, 'bol_bbl'))),
      h('td', {}, numInput(k('actual_bbl'), l.actual_bbl, saveLeg(l, 'actual_bbl'), { placeholder: 'shore actual' })),
      h('td', { style: { width: '62px' } }, numInput(k('measured_sg'), l.measured_sg, saveLeg(l, 'measured_sg'), { dp: 4 })),
      h('td', { class: 'computed num', title: 'Actual − Planned' }, l.delta_vs_planned == null ? '' : fmtSigned(l.delta_vs_planned)),
      h('td', { class: 'computed num', title: 'Outturn gain/loss vs BOL' },
        l.outturn_pct == null ? '' : h('span', { style: { color: l.outturn_pct < 0 ? 'var(--danger)' : 'var(--ok)' } }, `${l.outturn_pct > 0 ? '+' : ''}${l.outturn_pct.toFixed(2)}%`)),
      h('td', {
        class: `computed num bal ${ctx.state || ''}`,
        title: ctx.state === 'danger' ? 'Over gross safe fill at the end of the movement date'
          : ctx.state === 'warning' ? 'Below min circulation at the end of the movement date'
          : 'Tank balance at the end of the movement date',
      }, fmtNum(ctx.eod_bbl)),
      h('td', { class: 'leg-actions' },
        l.actual_bbl == null && l.planned_bbl != null
          ? h('button', { class: 'btn xs', title: 'Copy the planned volume into Actual', onclick: () => save(`/tank-legs/${l.id}`, { actual_bbl: l.planned_bbl }) }, 'Actual = planned')
          : null,
        h('button', {
          class: 'btn xs danger', title: 'Remove this tank leg',
          onclick: async () => { if (await confirmDialog(`Remove the ${l.tank_id} leg?`, { okLabel: 'Remove', danger: true })) save(`/tank-legs/${l.id}`, undefined, 'DELETE'); },
        }, '✕')));
  });
  const total = m.tank_legs.reduce((s, l) => s + l.effective_bbl, 0);
  const defaultTank = m.provisional?.tank_id || tankIds[0];
  return h('div', { class: 'section' },
    h('header', {}, `Tank allocation (${m.tank_legs.length})`,
      h('span', { class: 'small muted' }, '+ into the tank · − out of the tank'),
      h('div', { class: 'right' },
        m.provisional && !m.tank_legs.length ? h('button', {
          class: 'btn xs primary', title: 'Adds a planned leg from contract quantity × bbl per unit',
          onclick: () => save(`/movements/${m.id}/provisional-leg`, {}, 'POST'),
        }, `Assign ${fmtSigned(m.provisional.planned_bbl)} to ${m.provisional.tank_id}`) : null,
        m.movement_type !== 'BOOKOUT' ? h('button', {
          class: 'btn xs',
          title: 'Model or optimize tank / barge / rail blending for this movement in Charybdis',
          onclick: () => document.dispatchEvent(new CustomEvent('open-charybdis', { detail: { kind: 'movement', movementId: m.id } })),
        }, 'Charybdis blend →') : null,
        h('button', { class: 'btn xs', onclick: () => save(`/movements/${m.id}/tank-legs`, { tank_id: defaultTank }, 'POST') }, '+ Tank leg'))),
    h('div', { class: 'content' },
      m.tank_legs.length
        ? h('table', { class: 'sub legs' },
            h('thead', {}, h('tr', {},
              h('th', {}, 'Tank'),
              h('th', { class: 'num', title: 'Shows yellow on the board until an Actual is entered' }, 'Planned'),
              h('th', { class: 'num', title: 'Bill of lading volume' }, 'BOL'),
              h('th', { class: 'num', title: 'Shore tank actual. Once entered it replaces Planned in every balance.' }, 'Actual'),
              h('th', { class: 'num', title: 'Measured specific gravity' }, 'SG'),
              h('th', { class: 'num', title: 'Actual − Planned' }, 'vs plan'),
              h('th', { class: 'num', title: 'Outturn gain / loss: Actual vs BOL' }, 'Outturn'),
              h('th', { class: 'num', title: 'Tank balance at the end of the movement date' }, 'Tank EOD'),
              h('th', {}))),
            h('tbody', {}, rows))
        : h('div', { class: 'muted' }, m.location !== 'BOSTCO' ? 'No tank impact — this movement is not at BOSTCO.'
          : m.position.has_buy && m.position.has_sell ? 'No tank assigned — none is needed: this movement has a buy and a sell.'
          : 'No tank assigned yet.'),
      m.tank_legs.length ? h('div', { class: 'position-line' },
        h('span', {}, 'Net tank movement ', h('b', {}, `${fmtSigned(total, 2)} bbl`)),
        h('span', { class: 'muted' }, 'uses Actual where entered, otherwise Planned')) : null));
}

const BOSTCO_CLAUSES = [
  ['Sch. A-1 §1.1(b) H2S', 'Sch. A-1 §1.1(b) (>10.0 ppm H2S trigger) + Sec. 2.8 Written Policy'],
  ['Sec. 1.3 Prompt Notice', 'TSA Sec. 1.3 (Prompt Notice of safety / operational delays)'],
  ['Sec. 4.1 Berth Queue', 'TSA Sec. 4.1 (First-Come-First-Served berth sequencing)'],
  ['Sch. A-1 Net Ullage', 'TSA Sch. A-1 Working Tank Capacity (IFR / <10 API)'],
  ['Am. 9 §1.5 Rail >3d', 'Amendment No. 9 §1.5 (3d free UP rail, then $100/car/day)'],
];

async function runSubMovementAction(promise) {
  saving += 1;
  saveCount += 1;
  try {
    const res = await promise;
    if (res?.movement && state.drawerId === res.movement.id) {
      current = res.movement;
      staleBy = null;
      render();
    } else {
      await reloadQuietly();
    }
    refreshBoardSoon();
    return res;
  } catch (err) {
    toast(err.message, { kind: 'error' });
    return null;
  } finally {
    saving -= 1;
  }
}

function renderExecutionAndDelays() {
  const m = current;
  if (!m || m.movement_type === 'BOOKOUT') return null;
  const isBostco = m.location === 'BOSTCO';
  const bc = m.bostco_check || {};
  const ex = bc.execution || {};
  const lockouts = bc.lockouts || [];
  const tsaItems = bc.tsa || [];
  const delays = m.delays || [];
  const portalEvents = m.portal_events || [];
  const corridors = state.meta?.bostco_corridors || [];
  const delayCats = state.meta?.delay_categories || [
    ['terminal_qa', 'Terminal Queue / QA Hold'],
    ['corridor', 'Line, Dock or Stripper Wait'],
    ['ullage', 'Tank Working-Ullage Domino'],
    ['physics', 'Strip / Verify / Backload Physics'],
    ['counterparty', 'Counterparty / Carrier Timing'],
    ['weather', 'Weather / Fog / Channel Closure'],
    ['other', 'Other Operational Delay'],
  ];
  const catLabel = Object.fromEntries(delayCats);

  const saveMove = (f) => (v) => save(`/movements/${m.id}`, { [f]: v });

  // KPI Turnaround Pills
  const kpiPills = [];
  if (ex.notice_lag_hours != null) {
    kpiPills.push(h('span', {
      class: `pill ${ex.notice_lag_hours >= 36 ? 'warn' : ''}`,
      title: 'Hours from T4 / terminal nomination to terminal clearance',
    }, `Notice lag ${fmtNum(ex.notice_lag_hours, 1)}h`));
  }
  if (ex.berth_wait_hours != null) {
    kpiPills.push(h('span', {
      class: `pill ${ex.berth_wait_hours >= 24 ? 'warn' : ''}`,
      title: 'Hours from arrival / NOR tendered to all fast / berthed',
    }, `Berth wait ${fmtNum(ex.berth_wait_hours, 1)}h`));
  }
  if (ex.active_pump_hours != null) {
    kpiPills.push(h('span', {
      class: 'pill',
      title: 'Active pumping hours (excluding mid-operation pauses)',
    }, `Pump ${fmtNum(ex.active_pump_hours, 1)}h${ex.achieved_rate_bbl_hr ? ` · ${fmtNum(ex.achieved_rate_bbl_hr)} bbl/h` : ''}`));
  }
  if (ex.pause_hours) {
    kpiPills.push(h('span', {
      class: 'pill warn',
      title: m.pause_reason || 'Mid-operation stop / verification pause',
    }, `Pause ${fmtNum(ex.pause_hours, 1)}h`));
  }
  const hasLine = isBostco && ex.corridor_id && ex.corridor_id !== 'NO_LINE';
  const stripDeck = 'BOSTCO\'s figure is 3–4 h on 12" to 20" lines and 4–6 h on 36" lines once a stripper is free. '
    + 'Lines are stripped in the order movements finish, so other customers ahead in the queue add to it.';
  if (ex.strip_is_actual && ex.strip_hours != null) {
    kpiPills.push(h('span', {
      class: `pill ${ex.strip_hours > 8 ? 'warn' : ''}`,
      title: `Pump finish to line cleared. ${stripDeck}`,
    }, `Strip ${fmtNum(ex.strip_hours, 1)}h`));
  } else if (hasLine && ex.stripper) {
    kpiPills.push(h('span', {
      class: `pill ${ex.strip_wait_hours ? 'warn' : ''}`,
      title: `Planned line strip${ex.strip_wait_hours ? `, after waiting ${ex.strip_wait_hours}h behind ${ex.strip_behind || 'another movement'} for a stripper` : ''}. ${stripDeck}`,
    }, `Strip plan ${fmtNum(ex.strip_nominal_hours, 1)}h${ex.strip_wait_hours ? ` + ${fmtNum(ex.strip_wait_hours, 1)}h wait` : ''}`));
  }
  if (hasLine && ex.active_pump_hours == null && ex.est_rate_bbl_hr) {
    kpiPills.push(h('span', {
      class: 'pill',
      title: `Planning rate: ${ex.rate_basis || ''}. Line-fill on this route ${fmtNum(ex.linefill_bbl)} bbl.`,
    }, `Plan ${fmtNum(ex.est_rate_bbl_hr)} bbl/h`));
  }
  if (ex.tank_ready && !m.line_cleared_at) {
    kpiPills.push(h('span', {
      class: 'pill',
      title: 'A receiving tank settles 4 h after the line strip before close-out, unless BOSTCO waives it in writing. It cannot ship before then.',
    }, `Tank ready ${ex.tank_ready.slice(5).replace('T', ' ')}`));
  }
  if (ex.rail_dwell_days != null) {
    kpiPills.push(h('span', {
      class: `pill ${ex.rail_storage_usd > 0 ? 'danger' : ''}`,
      title: 'Railcar dwell from constructive placement (3d free window at BOSTCO, then $100/car/day)',
    }, `Rail dwell ${fmtNum(ex.rail_dwell_days, 1)}d${ex.rail_storage_usd > 0 ? ` · ~$${fmtNum(ex.rail_storage_usd)}` : ''}`));
  }
  if (delays.length) {
    const totLost = delays.reduce((s, d) => s + (Number(d.lost_hours) || 0), 0);
    kpiPills.push(h('span', {
      class: `pill ${totLost >= 48 ? 'danger' : 'warn'}`,
    }, `${delays.length} delay${delays.length > 1 ? 's' : ''} · ${fmtNum(totLost, 1)}h lost`));
  }

  // Schedule alerts, TSA clauses (including the green <=10 ppm H2S line), then context that is not an alert
  const alertRows = [
    ...lockouts.map((lk) => h('div', { class: `term-drawer-alert ${lk.severity}` },
      h('b', {}, `${lk.title}: `), lk.detail)),
    ...tsaItems.map((ts) => h('div', { class: `term-drawer-alert ${ts.severity}` },
      ts.clause ? h('span', { class: 'term-clause-chip' }, ts.clause) : null,
      h('b', {}, `${ts.title}: `), ts.detail)),
    ...(bc.advisories || []).map((a) => h('div', { class: 'term-drawer-alert note' },
      h('b', {}, `${a.title}: `), a.detail)),
  ];

  // What BOSTCO needs before it calls a barge in, berths a ship or unloads railcars
  const gateIcon = { ok: '✓', todo: '○', warn: '!', danger: '✕' };
  const gateRow = (bc.gates || []).length ? h('div', { class: 'tm-gates', style: { marginBottom: '7px' } },
    h('span', { class: 'muted' }, 'Before arrival:'),
    bc.gates.map((g) => h('span', { class: `tm-gate ${g.status}`, title: g.detail }, `${gateIcon[g.status] || '·'} ${g.label}`))) : null;

  // Predecessor candidates: nearby movements within +/-25 days at same location (or BOSTCO)
  const mDay = m.move_date;
  const predChoices = [['', 'None (independent)']];
  const nearMoves = [...(state.board?.movements || [])]
    .filter((x) => x.id !== m.id && x.movement_type !== 'BOOKOUT' && x.location === m.location
      && Math.abs((new Date(x.move_date) - new Date(mDay)) / 86400000) <= 28)
    .sort((a, b) => a.move_date.localeCompare(b.move_date));
  for (const x of nearMoves) {
    predChoices.push([
      String(x.id),
      `${x.move_code} (${fmtDay(x.move_date)}) · ${(x.transport || x.description || x.movement_type).slice(0, 38)}`,
    ]);
  }
  if (m.depends_on_id && !predChoices.some(([id]) => Number(id) === m.depends_on_id)) {
    const p = (state.board?.movements || []).find((x) => x.id === m.depends_on_id);
    if (p) predChoices.push([String(p.id), `${p.move_code} (${fmtDay(p.move_date)})`]);
  }

  const corridorChoices = [
    ['', ex.corridor_name ? `Auto (${ex.corridor_name})` : 'Auto-detect'],
    ...corridors.map((c) => [c.id, c.name]),
  ];

  const hasAnyTs = Boolean(
    m.nominated_at || m.terminal_cleared_at || m.tendered_at || m.berthed_at
    || m.commenced_at || m.completed_at || m.line_cleared_at || m.pause_hours
  );

  const dtField = (label, col, tip = '') => {
    const inp = h('input', {
      type: 'datetime-local',
      value: (m[col] || '').slice(0, 16),
      title: tip,
      dataset: { key: `m.${col}` },
    });
    inp.addEventListener('change', () => saveMove(col)(inp.value || null));
    return field(label, inp);
  };

  const tsDetails = h('details', { class: 'term-ts-details', open: milestonesOpen || hasAnyTs },
    h('summary', {},
      h('span', {}, 'Operational timestamps & mid-op pauses'),
      h('span', { class: 'small muted' }, hasAnyTs ? 'recorded' : 'click to enter or extract from docs')),
    h('div', { class: 'form-grid three', style: { marginTop: '8px' } },
      dtField('Nominated (T4)', 'nominated_at', 'When T4 or terminal nomination was sent'),
      dtField('Terminal cleared', 'terminal_cleared_at', 'When terminal confirmed or flagged nomination (tracks TSA Sec. 1.3 lag)'),
      dtField('Arrived / NOR', 'tendered_at', 'Vessel/barge arrival / NOR tendered, or railcars constructively placed'),
      dtField('Berthed / spotted', 'berthed_at', 'All fast on dock or railcars spotted on unloading rack'),
      dtField('Commenced pump', 'commenced_at', 'Cargo transfer / pumping started'),
      dtField('Completed pump', 'completed_at', 'Cargo transfer / pumping finished'),
      dtField('Line / gauge cleared', 'line_cleared_at', 'Shoreline strip completed & closing shore gauge taken'),
      field('Mid-op pause (hrs)', numInput('m.pause_hours', m.pause_hours, saveMove('pause_hours'), { dp: 1, placeholder: '0' })),
      field('Pause reason', textInput('m.pause_reason', m.pause_reason, saveMove('pause_reason'), { placeholder: 'e.g. tank-full stop, line verify' }))));
  tsDetails.addEventListener('toggle', () => { milestonesOpen = tsDetails.open; });

  // Delay quick-add inline form
  let newDelayEl = null;
  if (delayFormOpen) {
    const dCat = h('select', {}, options(delayCats, 'terminal_qa'));
    const dHrs = h('input', {
      type: 'text', class: 'num',
      value: ex.berth_wait_hours ? String(ex.berth_wait_hours) : (ex.pause_hours ? String(ex.pause_hours) : ''),
      placeholder: 'e.g. 24',
    });
    const dH2s = h('input', {
      type: 'text', class: 'num',
      value: bc.h2s?.h2s_vapor_ppm != null ? String(bc.h2s.h2s_vapor_ppm) : '',
      placeholder: 'ppm',
    });
    const dCost = h('input', {
      type: 'text', class: 'num',
      value: ex.rail_storage_usd > 0 ? String(Math.round(ex.rail_storage_usd)) : '',
      placeholder: 'optional $',
    });
    const dClause = h('input', {
      type: 'text',
      placeholder: isBostco ? 'e.g. TSA Sec. 1.3 Prompt Notice / Sch. A-1 §1.1(b)' : 'Contract / terminal SLA reference',
    });
    const dSummary = h('textarea', { rows: 2, placeholder: 'What caused the hold or delay? (e.g. 5-day post-nomination H2S hold, BD1 queue, waiting on 200-3 out-transfer…)' });
    const dRule = h('input', { type: 'text', placeholder: 'Optional forward planning takeaway' });

    const submitDelay = async () => {
      const summaryText = dSummary.value.trim();
      if (!summaryText) { toast('Describe what caused the delay', { kind: 'warn' }); dSummary.focus(); return; }
      const hrs = parseNumber(dHrs.value);
      if (Number.isNaN(hrs)) { toast('Lost hours must be a number', { kind: 'error' }); return; }
      const h2sVal = parseNumber(dH2s.value);
      const costVal = parseNumber(dCost.value);
      const res = await runSubMovementAction(post(`/movements/${m.id}/delays`, {
        category: dCat.value,
        lost_hours: hrs ?? 0,
        h2s_ppm: Number.isNaN(h2sVal) ? null : h2sVal,
        cost_exposure_usd: Number.isNaN(costVal) ? null : costVal,
        tsa_clause: dClause.value.trim() || null,
        summary: summaryText,
        planning_rule: dRule.value.trim() || null,
      }));
      if (res) {
        delayFormOpen = false;
        toast('Delay logged on movement');
        render();
      }
    };

    newDelayEl = h('div', { class: 'term-delay-form' },
      h('div', { class: 'form-grid four' },
        field('Root cause', dCat, 'span2'),
        field('Lost hours', dHrs),
        field(isBostco ? 'Vapor H₂S (ppm)' : 'Cost / exposure ($)', isBostco ? dH2s : dCost)),
      isBostco ? h('div', { class: 'form-grid three', style: { marginTop: '6px' } },
        field('Applicable TSA clause', dClause, 'span2'),
        field('Fee credit / exposure ($)', dCost)) : h('div', { class: 'form-grid', style: { marginTop: '6px' } },
        field('Contract / SLA clause', dClause, 'span4')),
      isBostco ? h('div', { class: 'term-clause-presets' },
        BOSTCO_CLAUSES.map(([shortLbl, fullText]) => h('button', {
          type: 'button',
          class: 'btn xs',
          onclick: () => { dClause.value = fullText; },
        }, `+ ${shortLbl}`))) : null,
      h('div', { class: 'form-grid', style: { marginTop: '6px' } },
        field('Delay & sequence summary', dSummary, 'span4'),
        field('Forward planning rule (optional)', dRule, 'span4')),
      h('div', { class: 'row-actions', style: { display: 'flex', justifyContent: 'flex-end', gap: '6px', marginTop: '8px' } },
        h('button', { class: 'btn xs', onclick: () => { delayFormOpen = false; render(); } }, 'Cancel'),
        h('button', { class: 'btn xs primary', onclick: submitDelay }, 'Save delay')));
  }

  const delayCards = delays.map((d) => h('div', { class: 'term-delay-card' },
    h('div', { class: 'term-delay-card-head' },
      h('span', { class: `term-cat-badge cat-${d.category}` }, catLabel[d.category] || d.category),
      h('b', {}, `${fmtNum(d.lost_hours, 1)} h lost`),
      d.h2s_ppm != null ? h('span', { class: 'pill' }, `H₂S ${d.h2s_ppm} ppm`) : null,
      d.cost_exposure_usd != null ? h('span', { class: 'pill warn' }, `$${fmtNum(d.cost_exposure_usd)}`) : null,
      d.tsa_clause ? h('span', { class: 'term-clause-chip' }, d.tsa_clause) : null,
      h('div', { class: 'spacer' }),
      h('button', {
        class: 'btn xs danger',
        title: 'Delete this delay record',
        onclick: async () => {
          if (await confirmDialog('Delete this delay entry?', { okLabel: 'Delete', danger: true })) {
            await runSubMovementAction(del(`/delays/${d.id}`));
          }
        },
      }, '✕')),
    h('div', { class: 'term-delay-summary' }, d.summary),
    d.planning_rule ? h('div', { class: 'small muted' }, `Rule: ${d.planning_rule}`) : null));

  const statusTone = bc.status === 'danger' ? 'danger' : bc.status === 'warning' ? 'warn' : (tsaItems.length ? 'ok' : '');
  const statusText = bc.status === 'danger' ? '✗ Blocked as planned'
    : bc.status === 'warning' ? '⚠ Check schedule'
    : tsaItems.length ? '✓ TSA clear' : null;

  const totLost = delays.reduce((s, d) => s + (Number(d.lost_hours) || 0), 0);
  const autoOpen = bc.status === 'danger' || bc.status === 'warning' || delays.length > 0 || delayFormOpen;
  const isOpen = execOpen === null ? autoOpen : execOpen;

  const actionRow = h('div', { class: 'term-exec-toolbar' },
    kpiPills,
    h('div', { class: 'spacer' }),
    m.documents?.length ? h('button', {
      class: 'btn xs',
      title: 'Scan filed T4 nominations and inspector reports on this movement to fill blank timestamps',
      onclick: async () => {
        const r = await runSubMovementAction(post(`/movements/${m.id}/extract-milestones`, {}));
        if (r) {
          const keys = Object.keys(r.applied || {});
          toast(keys.length ? `Extracted ${keys.length} timestamp(s): ${keys.join(', ')}` : 'No new blank timestamps found in filed docs',
            { kind: keys.length ? '' : 'warn' });
        }
      },
    }, 'Read timestamps') : null,
    h('button', {
      class: 'btn xs',
      title: 'Show this movement on the BOSTCO site map and dock schedule (Terminal tab)',
      onclick: () => document.dispatchEvent(new CustomEvent('open-terminal', { detail: { movementId: m.id, location: m.location } })),
    }, 'On map →'),
    h('button', {
      class: `btn xs ${delayFormOpen ? '' : 'primary'}`,
      onclick: () => { delayFormOpen = !delayFormOpen; execOpen = true; render(); },
    }, delayFormOpen ? 'Close form' : '+ Log delay'));

  const secDetails = h('details', { class: 'section checklist-sec term-exec-sec', open: isOpen },
    h('summary', {},
      h('span', {}, isBostco ? 'Terminal, line & delays' : 'Execution & delays'),
      isBostco && ex.corridor_name ? h('span', {
        class: 'pill',
        title: `${ex.route_text || ''}\n${ex.corridor_inferred ? 'Dock and line worked out from the tanks, cargo and dock log (expand to change)' : 'Dock and line set on this movement'}`,
      }, ex.corridor_name) : null,
      statusText ? h('span', { class: `pill ${statusTone}` }, statusText) : null,
      delays.length ? h('span', { class: `pill ${totLost >= 48 ? 'danger' : 'warn'}` },
        `${delays.length} delay${delays.length > 1 ? 's' : ''} · ${fmtNum(totLost, 1)}h`) : null,
      !delays.length && ex.berth_wait_hours >= 12 ? h('span', { class: 'pill warn' }, `Wait ${fmtNum(ex.berth_wait_hours, 1)}h`) : null,
      h('span', { class: 'small muted sec-caret' }, 'expand')),
    h('div', { class: 'content' },
      actionRow,
      gateRow,
      alertRows.length ? h('div', { class: 'term-alert-list' }, alertRows) : null,
      h('div', { class: `form-grid ${isBostco ? 'three' : 'two'}` },
        isBostco ? field('BOSTCO dock and line', selectInput('m.corridor_id', corridorChoices, m.corridor_id || '', (v) => saveMove('corridor_id')(v || null))) : null,
        field('Predecessor (ullage / berth dependency)', selectInput('m.depends_on_id', predChoices, m.depends_on_id ? String(m.depends_on_id) : '', (v) => saveMove('depends_on_id')(v ? Number(v) : null))),
        isBostco ? field('BOSTCO Portal Order #', numInput('m.bostco_order_nbr', m.bostco_order_nbr, saveMove('bostco_order_nbr'), { dp: 0, placeholder: 'e.g. 153200' })) : null),
      isBostco && m.movement_type === 'VESSEL' ? h('div', { class: 'form-grid three', style: { marginTop: '6px' } },
        field('Ship length overall (ft)', numInput('m.vessel_loa_ft', m.vessel_loa_ft, saveMove('vessel_loa_ft'), { dp: 0, placeholder: 'e.g. 820' })),
        field('Ship beam (ft)', numInput('m.vessel_beam_ft', m.vessel_beam_ft, saveMove('vessel_beam_ft'), { dp: 0, placeholder: 'e.g. 138' })),
        h('div', { class: 'small muted', style: { alignSelf: 'end', paddingBottom: '5px' } },
          'Checked against the dock: Ship Dock 1 870\' × 140\', Ship Dock 2 900\' × 165\', minimum length 460\'.')) : null,
      isBostco ? h('div', { class: 'term-flags-row' },
        h('label', { class: 'check-inline', title: 'Barge/vessel must discharge prior cargo first before loading (+18h berth occupancy)' },
          (() => {
            const cb = h('input', { type: 'checkbox', checked: !!m.backload_first });
            cb.addEventListener('change', () => saveMove('backload_first')(cb.checked));
            return cb;
          })(),
          ' Backload pre-discharge (+18h)'),
        h('label', { class: 'check-inline', title: 'Multi-grade parcel requiring shore-to-ship line-fill & manifold verification stops (+8h)' },
          (() => {
            const cb = h('input', { type: 'checkbox', checked: !!m.multi_grade });
            cb.addEventListener('change', () => saveMove('multi_grade')(cb.checked));
            return cb;
          })(),
          ' Multi-grade verification stops (+8h)'),
        portalEvents.length ? h('span', { class: 'small muted' },
          `Portal verified: ${portalEvents.length} segment(s) closed ${(portalEvents[0].event_iso || '').replace('T', ' ')}`) : null) : null,
      tsDetails,
      newDelayEl,
      delayCards.length ? h('div', { class: 'term-delay-list' }, delayCards) : null));
  secDetails.addEventListener('toggle', () => { execOpen = secDetails.open; });
  return secDetails;
}

function renderChecklist() {
  const m = current;
  const today = state.board?.today || state.meta.today;
  const allItems = [...m.checklist.flatMap((s) => s.items), ...m.reminders.flatMap((r) => r.items)];
  const done = allItems.filter((i) => i.ok).length;
  const overdue = m.reminders.flatMap((r) => r.items).filter((i) => !i.ok && i.due && i.due < today).length;
  const groups = m.checklist.map((step) => h('div', { class: 'check-group' },
    h('h4', { style: { color: step.reached ? 'inherit' : 'var(--muted)' } }, stageName(step.stage)),
    step.items.map((it) => h('div', { class: `check-item ${it.ok ? 'ok' : 'no'}` },
      h('span', { class: 'mark' }, it.ok ? '✓' : '○'), it.label))));
  const reminders = m.reminders.map((r) => h('div', { class: 'check-group' },
    h('h4', {}, `${r.incoterm} ${r.side === 'BUY' ? 'purchase' : 'sale'}${r.counterparty ? ` · ${r.counterparty}` : ''}`),
    r.summary ? h('div', { class: 'check-rule' }, `${r.name ? `${r.name} — ` : ''}${r.summary}`) : null,
    r.mode_note ? h('div', { class: 'check-mode-note' }, r.mode_note) : null,
    r.items.map((it) => h('div', { class: `check-item ${it.ok ? 'ok' : 'no'}` },
      h('span', { class: 'mark' }, it.ok ? '✓' : '○'), it.text,
      it.due ? h('span', { class: `due ${!it.ok && it.due < today ? 'overdue' : ''}` }, `due ${fmtDate(it.due)}`) : null))));
  const details = h('details', { class: 'section checklist-sec', open: checklistOpen },
    h('summary', {},
      h('span', {}, 'Checklist'),
      h('span', { class: `pill ${done === allItems.length ? 'ok' : ''}` },
        done === allItems.length ? `✓ ${done}/${allItems.length} complete` : `${done}/${allItems.length} · ${allItems.length - done} open`),
      overdue ? h('span', { class: 'pill danger' }, `${overdue} overdue`) : null,
      h('span', { class: 'small muted sec-caret' }, 'expand')),
    h('div', { class: 'content checklist' },
      h('div', {}, h('div', { class: 'col-title' }, 'By stage'), groups),
      h('div', {}, h('div', { class: 'col-title' }, 'Who nominates what (Incoterm)'),
        reminders.length ? reminders : h('div', { class: 'muted small' }, 'Set an Incoterm on a deal leg to see nomination, freight, insurance and risk reminders.'))));
  details.addEventListener('toggle', () => { checklistOpen = details.open; });
  return details;
}

function renderDocuments() {
  const m = current;
  const meta = state.meta;
  const fileInput = h('input', { type: 'file', multiple: true, class: 'hidden', onchange: (e) => doUpload([...e.target.files]) });
  const zone = h('div', { class: 'dropzone compact', onclick: () => fileInput.click() },
    h('span', {}, h('b', {}, 'Drop files here'), ' (.msg, .eml, PDF, report, COA) — or click to browse · recaps, T4 & reports auto-read'));
  wireDrop(zone, doUpload);
  const list = h('div', { class: 'doc-list' }, m.documents.map((d) => h('div', { class: 'doc-row' },
    selectInput(`doc.${d.id}.type`, meta.doc_types, d.doc_type, async (v) => {
      try { await put(`/documents/${d.id}`, { doc_type: v }); await openDrawer(m.id); refreshBoardSoon(); } catch (err) { toast(err.message, { kind: 'error' }); }
    }),
    h('span', { class: 'fname', title: d.rel_path }, d.filename),
    h('span', { class: 'small muted' }, fmtDate(d.added_at.slice(0, 10))),
    canRead(d.filename)
      ? h('button', { class: 'btn xs', title: 'Read this email or PDF again and choose what to apply to the movement', onclick: () => readDocument(d.id) }, 'Read')
      : null,
    h('button', { class: 'btn xs primary', onclick: () => openDoc(d.id) }, 'Open'),
    h('button', { class: 'btn xs', title: `Copy ${d.filename} to clipboard — press Ctrl+V in Outlook to attach`, onclick: () => copyDoc(d.id, d.filename) }, 'Copy'),
    h('button', { class: 'btn xs host-only', title: 'Show in Explorer', onclick: () => post(`/documents/${d.id}/reveal`).catch((e) => toast(e.message, { kind: 'error' })) }, 'Folder'),
    h('button', {
      class: 'btn xs', title: 'Take it off this movement; it then waits on the To Do tab to be linked',
      onclick: async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          await put(`/documents/${d.id}`, { movement_id: null });
          await openDrawer(m.id);
          refreshBoardSoon();
          toast(`Unlinked ${d.filename}`, {
            action: {
              label: 'Undo',
              run: async () => {
                try {
                  await put(`/documents/${d.id}`, { movement_id: m.id });
                  if (state.drawerId === m.id) await openDrawer(m.id);
                  refreshBoardSoon();
                } catch (err) {
                  toast(err.message, { kind: 'error' });
                }
              },
            },
          });
        } catch (err) {
          btn.disabled = false;
          toast(err.message, { kind: 'error' });
        }
      },
    }, 'Unlink'))));
  return h('div', { class: 'section' },
    h('header', {}, `Documents (${m.documents.length})`,
      h('span', { class: 'small muted' }, m.doc_types.length ? m.doc_types.join(' · ') : '')),
    h('div', { class: 'content' }, zone, fileInput, m.documents.length ? list : null));
}

export async function openDoc(id) {
  if (isRemote()) { openDocumentHere(id); return; } // on another PC the file comes to that PC's browser
  try { await post(`/documents/${id}/open`); } catch (err) { toast(err.message, { kind: 'error' }); }
}

export async function copyDoc(id, filename = '') {
  if (isRemote()) {
    try {
      const name = await download(`/documents/${id}/file`, filename || 'COA.pdf');
      const hint = state.session.server_mode
        ? `Downloaded ${name} — drag from Downloads into Outlook`
        : `Downloaded ${name} — drag from Downloads into Outlook (direct clipboard copy runs on the host PC)`;
      toast(hint, { timeout: 7000 });
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
    return;
  }
  try {
    const r = await post(`/documents/${id}/copy`);
    toast(`Copied ${r?.filename || filename || 'file'} — press Ctrl+V in Outlook to attach`);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

export function wireDrop(zone, onFiles) {
  zone.addEventListener('dragover', (e) => { e.preventDefault(); zone.classList.add('over'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('over'));
  zone.addEventListener('drop', (e) => {
    e.preventDefault();
    zone.classList.remove('over');
    const files = [...(e.dataTransfer?.files || [])];
    if (files.length) onFiles(files);
    else toast('Nothing to attach — drag files from Explorer (save Outlook emails as .msg first)', { kind: 'warn' });
  });
}

export function summarizeUpload(results) {
  const added = results.filter((r) => r.status === 'added').length;
  const linked = results.filter((r) => r.status === 'linked').length;
  const dups = results.filter((r) => r.status === 'duplicate');
  const parts = [];
  if (added) parts.push(`${added} added`);
  if (linked) parts.push(`${linked} linked from dropzone`);
  if (dups.length) parts.push(`${dups.length} duplicate${dups.length > 1 ? 's' : ''} skipped` +
    (dups[0].linked_to ? ` (already on ${dups[0].linked_to})` : ' (already in dropzone)'));
  return parts.join(', ') || 'No files processed';
}

async function doUpload(files) {
  if (!current) return;
  const id = current.id;
  try {
    const r = await upload(files, { movementId: id });
    toast(summarizeUpload(r.results), { kind: r.results.some((x) => x.status === 'duplicate') ? 'warn' : '' });
    await openDrawer(id);
    refreshBoardSoon();
    // Recaps, T4 nominations and inspector reports are read; anything they would change is offered for review.
    await readUploaded(r.results);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}