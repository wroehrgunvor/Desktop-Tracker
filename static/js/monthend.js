// Month-End Reconciliation Drawer: BOSTCO ending gauges, book vs physical gain/loss,
// reconciliation notes, and month-end reconciliation paperwork.
import { get, post, put, upload } from './api.js';
import { state, on, refreshBoard } from './state.js';
import { h, fmtNum, fmtSigned, fmtDate, fmtDateTime, options, toast, parseNumber, linkageList } from './util.js';
import { closeDrawer, openDoc, copyDoc, wireDrop, summarizeUpload } from './drawer.js';
import { locClass } from './colorkey.js';

const drawerEl = () => document.getElementById('drawer');
const MONTHS_LONG = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];
const MONTHS_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

let current = null;
let unassigned = [];
let loadSeq = 0;
let gaugeForm = null;
let restoringDraft = null; // survive a same-month refresh while Back's first GET is in flight

// Keep the raw text (including blanks, shorthand and invalid input) only where
// the operator changed a field. Other fields must come from the next GET.
function changedFields({ t, input, notes }) {
  const fields = {};
  if (parseNumber(input.value) !== (t.gauged_bbl ?? null)) fields.gauge = input.value;
  if (notes.value.trim() !== (t.gauge_notes || '').trim()) fields.notes = notes.value;
  return fields;
}

export function monthEndDraft() {
  if (!gaugeForm || state.drawerMonth !== gaugeForm.month) return null;
  const entries = {};
  for (const row of gaugeForm.rows) {
    const fields = changedFields(row);
    if (Object.keys(fields).length) entries[row.t.tank_id] = fields;
  }
  return Object.keys(entries).length ? { month: gaugeForm.month, entries } : null;
}

export function fmtMonthLong(ym) {
  if (!ym || ym.length < 7) return ym || '';
  const y = ym.slice(0, 4);
  const m = Number(ym.slice(5, 7));
  return `${MONTHS_LONG[m - 1] || ym} ${y}`;
}

export function fmtMonthShort(ym) {
  if (!ym || ym.length < 7) return ym || '';
  const y = ym.slice(0, 4);
  const m = Number(ym.slice(5, 7));
  return `${MONTHS_SHORT[m - 1] || ym} ${y}`;
}

export function initMonthEnd() {
  on('restored', () => {
    if (state.drawerMonth) openMonthEndDrawer(state.drawerMonth);
  });
  on('remote-change', () => {
    if (!state.drawerMonth) return;
    const a = document.activeElement;
    const typing = !!a && drawerEl().contains(a) && (a.tagName === 'TEXTAREA' || a.tagName === 'INPUT');
    if (!typing) openMonthEndDrawer(state.drawerMonth);
  });
}

export async function openMonthEndDrawer(ym, draft = null) {
  const sameMonth = state.drawerMonth === ym;
  if (!sameMonth) { closeDrawer(); gaugeForm = null; restoringDraft = null; }
  if (draft?.month === ym) restoringDraft = draft;
  state.drawerId = null;
  state.drawerMonth = ym;
  const el = drawerEl();
  el.classList.add('open');
  el.setAttribute('aria-hidden', 'false');
  const mySeq = ++loadSeq;
  try {
    const [detail, waiting] = await Promise.all([
      get(`/month-ends/${ym}`),
      state.board?.unassigned_docs ? get('/documents?unassigned=true') : Promise.resolve([]),
    ]);
    if (mySeq !== loadSeq || state.drawerMonth !== ym) return;
    current = detail;
    unassigned = waiting || [];
    render(restoringDraft || monthEndDraft());
    restoringDraft = null;
  } catch (err) {
    if (mySeq !== loadSeq || state.drawerMonth !== ym) return;
    toast(err.message, { kind: 'error' });
    closeDrawer();
  }
}

export async function reloadMonthEndIfOpen(ym) {
  if (state.drawerMonth && (!ym || state.drawerMonth === ym)) {
    await openMonthEndDrawer(state.drawerMonth);
  }
}

function render(draft = monthEndDraft()) {
  const el = drawerEl();
  if (!current || state.drawerMonth !== current.month) return;
  const scrollTop = el.querySelector('.drawer-body')?.scrollTop ?? 0;
  el.replaceChildren(
    renderHead(),
    h('div', { class: 'drawer-body' },
      renderGaugesSection(draft?.month === current.month ? draft.entries : {}),
      renderLinkagesSection(),
      renderNotesSection(),
      renderDocumentsSection(),
    ),
  );
  const body = el.querySelector('.drawer-body');
  if (body) body.scrollTop = scrollTop;
}

function renderHead() {
  const me = current;
  const isRec = !!me.reconciled;
  const toggleBtn = h('button', {
    class: `btn xs ${isRec ? 'me-rec-done' : 'primary'}`,
    title: isRec ? 'Click to reopen this month-end reconciliation' : 'Mark this month-end as reconciled',
    onclick: async (e) => {
      e.currentTarget.disabled = true;
      try {
        current = await put(`/month-ends/${me.month}`, { reconciled: !isRec });
        render();
        await refreshBoard();
        toast(!isRec ? `${fmtMonthShort(me.month)} marked reconciled` : `${fmtMonthShort(me.month)} reopened`);
      } catch (err) {
        toast(err.message, { kind: 'error' });
        e.currentTarget.disabled = false;
      }
    },
  }, isRec ? '✓ Reconciled' : 'Mark reconciled');

  const metaBits = [
    h('span', { class: 'code' }, `ME-${me.month}`),
    h('span', {}, fmtDate(me.end_date, true)),
    h('span', { class: `tag ${locClass('BOSTCO')}` }, 'BOSTCO'),
    h('span', {}, `${me.gauged_count}/${me.total_tanks} tanks gauged`),
    h('span', {}, `LSFO ${fmtNum(me.lsfo_bbl)} · HSFO ${fmtNum(me.hsfo_bbl)} bbl`),
  ];
  if (me.net_variance_bbl != null) {
    metaBits.push(h('span', {
      class: `pill ${Math.abs(me.net_variance_bbl) < 0.5 ? 'ok' : me.net_variance_bbl < 0 ? 'warn' : 'ok'}`,
      title: 'Net gain / loss across all gauged tanks (BOSTCO gauge − book)',
    }, `Net ${fmtSigned(me.net_variance_bbl, 2)} bbl`));
  }
  if (me.lsfo_linkage || me.hsfo_linkage) {
    const bits = [
      me.lsfo_linkage ? `LS ${me.lsfo_linkage}` : null,
      me.hsfo_linkage ? `HS ${me.hsfo_linkage}` : null,
    ].filter(Boolean);
    metaBits.push(h('span', { class: 'code', title: 'Month-end adjustment linkage numbers' }, bits.join(' · ')));
  }
  if (isRec && me.reconciled_at) {
    metaBits.push(h('span', { class: 'changed-by' }, `reconciled ${fmtDateTime(me.reconciled_at)}${me.updated_by ? ` by ${me.updated_by}` : ''}`));
  } else if (me.updated_at && me.updated_by) {
    metaBits.push(h('span', { class: 'changed-by' }, `updated ${fmtDateTime(me.updated_at)} by ${me.updated_by}`));
  }

  return h('div', { class: 'drawer-head me-drawer-head' },
    h('div', { class: 'row1' },
      h('div', { class: 'headline' }, `BOSTCO Month End — ${fmtMonthLong(me.month)}`),
      toggleBtn,
      h('button', { class: 'btn xs close', title: 'Close (Esc)', onclick: closeDrawer }, '✕ Close')),
    h('div', { class: 'meta-line' }, metaBits));
}

function renderGaugesSection(draft) {
  const me = current;
  const rows = [];
  gaugeForm = { month: me.month, rows };
  const totalBookEl = h('td', { class: 'num' });
  const totalGaugeEl = h('td', { class: 'num' });
  const totalVarEl = h('td', { class: 'num' });
  const saveBtn = h('button', { class: 'btn primary' }, 'Save BOSTCO gauges');
  const dirtyHint = h('span', { class: 'small muted' });

  const recalcTotals = () => {
    let sumBook = 0;
    let hasAnyBook = false;
    let sumGauge = 0;
    let countGauge = 0;
    let sumVar = 0;
    let hasAnyVar = false;
    let dirty = false;
    for (const r of rows) {
      if (r.t.book_bbl != null) { sumBook += r.t.book_bbl; hasAnyBook = true; }
      const v = parseNumber(r.input.value);
      const validNum = v != null && !Number.isNaN(v);
      if (validNum) {
        sumGauge += v;
        countGauge += 1;
        if (r.t.book_bbl != null) {
          sumVar += v - r.t.book_bbl;
          hasAnyVar = true;
        }
      }
      if (Object.keys(changedFields(r)).length) dirty = true;
    }
    totalBookEl.textContent = hasAnyBook ? fmtNum(sumBook, 2) : '—';
    totalGaugeEl.textContent = countGauge ? fmtNum(sumGauge, 2) : '—';
    totalVarEl.textContent = hasAnyVar ? fmtSigned(sumVar, 2) : '—';
    totalVarEl.style.color = !hasAnyVar ? '' : sumVar < 0 ? 'var(--danger)' : 'var(--ok)';
    dirtyHint.textContent = dirty ? 'Unsaved changes' : '';
  };

  const doSave = async () => {
    const entries = [];
    for (const r of rows) {
      const fields = changedFields(r);
      if (!Object.keys(fields).length) continue;
      const v = parseNumber(r.input.value);
      if (Number.isNaN(v)) {
        toast(`${r.t.tank_id}: "${r.input.value}" is not a number`, { kind: 'error' });
        r.input.focus();
        return;
      }
      if (v == null && fields.notes?.trim() && r.t.gauged_bbl == null) {
        toast(`${r.t.tank_id}: enter a gauge to save its note`, { kind: 'error' });
        r.input.focus();
        return;
      }
      const entry = { tank_id: r.t.tank_id };
      if ('gauge' in fields) entry.gauged_bbl = v;
      if ('notes' in fields) entry.notes = fields.notes.trim() || null;
      entries.push(entry);
    }
    if (!entries.length) return;
    saveBtn.disabled = true;
    try {
      const saved = await post(`/month-ends/${me.month}/gauges`, { partial: true, entries });
      if (state.drawerMonth === me.month) { current = saved; render(null); }
      await refreshBoard();
      toast(`BOSTCO ending gauges saved for ${fmtDate(me.end_date, true)}`);
    } catch (err) {
      toast(err.message, { kind: 'error' });
      saveBtn.disabled = false;
    }
  };
  saveBtn.onclick = doSave;

  for (let idx = 0; idx < me.tanks_list.length; idx++) {
    const t = me.tanks_list[idx];
    const input = h('input', {
      type: 'text',
      class: 'num',
      placeholder: t.book_bbl != null ? fmtNum(t.book_bbl, 2) : 'gauged bbl',
      value: draft[t.tank_id]?.gauge ?? (t.gauged_bbl != null ? String(t.gauged_bbl) : ''),
    });
    const notes = h('input', {
      type: 'text',
      placeholder: 'notes',
      value: draft[t.tank_id]?.notes ?? (t.gauge_notes || ''),
    });
    const varCell = h('td', { class: 'num' });

    const updateRow = () => {
      const v = parseNumber(input.value);
      if (v == null || Number.isNaN(v) || t.book_bbl == null) {
        varCell.textContent = t.book_bbl == null && v != null && !Number.isNaN(v) ? 'opening' : '';
        varCell.style.color = 'var(--muted)';
      } else {
        const diff = v - t.book_bbl;
        varCell.textContent = fmtSigned(diff, 2);
        varCell.style.color = diff < 0 ? 'var(--danger)' : 'var(--ok)';
      }
      recalcTotals();
    };
    input.addEventListener('input', updateRow);
    notes.addEventListener('input', recalcTotals);
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        if (idx + 1 < rows.length) rows[idx + 1].input.focus();
        else doSave();
      }
    });
    notes.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); doSave(); }
    });

    rows.push({
      t, input, notes,
      tr: h('tr', {},
        h('td', {}, h('b', {}, t.tank_id), ' ', h('span', { class: `grade-tag grade-${t.grade}` }, t.grade)),
        h('td', { class: 'num muted' }, t.book_bbl == null ? '—' : fmtNum(t.book_bbl, 2)),
        h('td', { style: { width: '132px' } }, input),
        varCell,
        h('td', {}, notes),
        h('td', {}, h('button', {
          class: 'btn xs', title: `Trace ${t.tank_id} movements and balances through ${fmtDate(me.end_date, true)}`,
          onclick: () => document.dispatchEvent(new CustomEvent('open-projection', {
            detail: { tankId: t.tank_id, date: me.end_date, month: me.month },
          })),
        }, 'Trace ›'))),
    });
    updateRow();
  }
  recalcTotals();

  return h('div', { class: 'section' },
    h('header', {}, `BOSTCO Ending Gauges (${fmtDate(me.end_date, true)})`,
      h('span', { class: 'small muted' }, `${me.gauged_count}/${me.total_tanks} entered`)),
    h('div', { class: 'content' },
      h('div', { class: 'note', style: { marginBottom: '8px' } },
        'Enter the physical BOSTCO month-end gauge for each tank. From ', fmtDate(me.end_date, true),
        ' forward the schedule and projections start from these gauged balances; movement history stays intact and gain / loss (gauge − book) is tracked. Leave a tank blank to fall back to book balance.'),
      h('table', { class: 'sub me-gauge-table' },
        h('thead', {}, h('tr', {},
          h('th', {}, 'Tank'),
          h('th', { class: 'num' }, 'Book EOD'),
          h('th', {}, 'BOSTCO Gauge'),
          h('th', { class: 'num', title: 'BOSTCO gauge − book closing balance' }, 'Gain / loss'),
          h('th', {}, 'Notes'), h('th', {}, 'Projection'))),
        h('tbody', {}, rows.map((r) => r.tr)),
        h('tfoot', {}, h('tr', { class: 'me-gauge-total' },
          h('td', {}, h('b', {}, 'Total')),
          totalBookEl,
          totalGaugeEl,
          totalVarEl,
          h('td', { colspan: 2 })))),
      h('div', { class: 'me-gauge-actions' },
        saveBtn,
        dirtyHint)));
}

function renderLinkagesSection() {
  const me = current;
  const saveLinkage = (fieldKey, label) => async (raw) => {
    const normalized = linkageList(raw).join(' / ') || null;
    if (normalized === (me[fieldKey] || null)) return;
    try {
      current = await put(`/month-ends/${me.month}`, { [fieldKey]: normalized });
      await refreshBoard();
      render();
      toast(normalized ? `${label} linkage saved: ${normalized}` : `${label} linkage cleared`);
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  };

  const makeInput = (fieldKey, label, placeholder) => {
    const inp = h('input', {
      type: 'text',
      class: 'mono',
      placeholder,
      value: me[fieldKey] || '',
    });
    const commit = () => saveLinkage(fieldKey, label)(inp.value);
    inp.addEventListener('change', commit);
    inp.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); inp.blur(); }
    });
    return inp;
  };

  const varBadge = (v) => (v == null ? null : h('span', {
    class: `me-var-tag ${Math.abs(v) < 0.5 ? 'even' : v < 0 ? 'neg' : 'pos'}`,
    title: 'Gain / loss vs book across gauged tanks of this grade',
  }, `${fmtSigned(v, 2)} bbl`));

  return h('div', { class: 'section' },
    h('header', {}, 'Adjustment Linkages',
      h('span', { class: 'small muted' }, 'Low Sulfur (LSFO) & High Sulfur (HSFO) gain/loss adjustment')),
    h('div', { class: 'content' },
      h('div', { class: 'form-grid two me-lk-grid' },
        h('div', { class: 'f' },
          h('label', { class: 'me-lk-lbl' },
            h('span', { class: 'grade-tag grade-LSFO' }, 'LSFO'),
            h('span', {}, 'Low Sulfur Linkage #'),
            varBadge(me.lsfo_variance_bbl)),
          makeInput('lsfo_linkage', 'LSFO', 'e.g. 048845FUO')),
        h('div', { class: 'f' },
          h('label', { class: 'me-lk-lbl' },
            h('span', { class: 'grade-tag grade-HSFO' }, 'HSFO'),
            h('span', {}, 'High Sulfur Linkage #'),
            varBadge(me.hsfo_variance_bbl)),
          makeInput('hsfo_linkage', 'HSFO', 'e.g. 048846FUO')))));
}

function renderNotesSection() {
  const me = current;
  const ta = h('textarea', {
    rows: 3,
    placeholder: 'Month-end reconciliation notes, gain/loss explanations, terminal statement references, accounting sign-off…',
    value: me.notes || '',
  });
  ta.addEventListener('change', async () => {
    try {
      current = await put(`/month-ends/${me.month}`, { notes: ta.value });
      await refreshBoard();
      toast('Reconciliation notes saved');
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  });
  return h('div', { class: 'section' },
    h('header', {}, 'Reconciliation Notes'),
    h('div', { class: 'content' }, ta));
}

function renderDocumentsSection() {
  const me = current;
  const meta = state.meta;
  const doUpload = async (files) => {
    if (!files.length) return;
    try {
      const r = await upload(files, { monthEnd: me.month });
      toast(summarizeUpload(r.results), { kind: r.results.some((x) => x.status === 'duplicate') ? 'warn' : '' });
      await refreshBoard();
      await openMonthEndDrawer(me.month);
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  };

  const fileInput = h('input', {
    type: 'file', multiple: true, class: 'hidden',
    onchange: (e) => { const f = [...e.target.files]; e.target.value = ''; doUpload(f); },
  });
  const zone = h('div', { class: 'dropzone compact', onclick: () => fileInput.click() },
    h('span', {}, h('b', {}, 'Drop month-end paperwork here'),
      ' (BOSTCO ending gauge sheet, inventory statement, reconciliation Excel/PDF/email) — or click to browse'));
  wireDrop(zone, doUpload);

  const attachWaiting = unassigned.length
    ? h('div', { class: 'me-attach-waiting' },
        h('span', { class: 'small muted' }, 'Or attach from unassigned dropzone:'),
        h('select', {
          onchange: async (e) => {
            const docId = Number(e.target.value);
            if (!docId) return;
            try {
              await put(`/documents/${docId}`, { month_end: me.month });
              toast(`Attached to ${fmtMonthShort(me.month)} Month End`);
              await refreshBoard();
              await openMonthEndDrawer(me.month);
            } catch (err) {
              toast(err.message, { kind: 'error' });
            }
          },
        }, options(unassigned.map((d) => [d.id, `${d.filename} (${d.doc_type})`]), '', { blank: true, blankLabel: `choose from ${unassigned.length} waiting…` })))
    : null;

  const list = h('div', { class: 'doc-list' }, me.documents.map((d) => h('div', { class: 'doc-row' },
    h('select', {
      onchange: async (e) => {
        try {
          await put(`/documents/${d.id}`, { doc_type: e.target.value });
          await refreshBoard();
          await openMonthEndDrawer(me.month);
        } catch (err) {
          toast(err.message, { kind: 'error' });
        }
      },
    }, options(meta.doc_types, d.doc_type)),
    h('span', { class: 'fname', title: d.rel_path }, d.filename),
    h('span', { class: 'small muted' }, fmtDate((d.added_at || '').slice(0, 10))),
    h('button', { class: 'btn xs primary', onclick: () => openDoc(d.id) }, 'Open'),
    h('button', { class: 'btn xs', title: `Copy ${d.filename} to clipboard — press Ctrl+V in Outlook to attach`, onclick: () => copyDoc(d.id, d.filename) }, 'Copy'),
    h('button', { class: 'btn xs host-only', title: 'Show in Explorer', onclick: () => post(`/documents/${d.id}/reveal`).catch((e) => toast(e.message, { kind: 'error' })) }, 'Folder'),
    h('button', {
      class: 'btn xs', title: 'Remove from this month-end; file stays unlinked in the document vault',
      onclick: async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          await put(`/documents/${d.id}`, { month_end: null });
          await refreshBoard();
          await openMonthEndDrawer(me.month);
          toast(`Unlinked ${d.filename}`, {
            action: {
              label: 'Undo',
              run: async () => {
                try {
                  await put(`/documents/${d.id}`, { month_end: me.month });
                  await refreshBoard();
                  await reloadMonthEndIfOpen(me.month);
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
    h('header', {}, `Reconciliation Paperwork (${me.documents.length})`,
      h('span', { class: 'small muted' }, me.doc_types.length ? me.doc_types.join(' · ') : `Documents/${me.month}/Month-End`)),
    h('div', { class: 'content' }, zone, fileInput, attachWaiting, me.documents.length ? list : null));
}
