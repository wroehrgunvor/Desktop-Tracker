// Spreadsheet behaviour for the schedule: a cell cursor, typing straight into cells, and undo.
// sheet.js draws the cells; this module moves the cursor, opens an editor inside a cell and saves what was typed.
import { post, put, del } from './api.js';
import { state, refreshBoard, movementById } from './state.js';
import { h, toast, parseNumber, fmtSigned, fmtDate, options, stageName } from './util.js';
import { slug } from './colorkey.js';
import { confirmDialog } from './modals.js';
import { isConflict, resolveConflict, withWas } from './share.js';

let ctx = null;      // { host, col(key), navCols(), rowIds(), open(id), close(), changed(), afterEdit(), copyText(m, col, td, line) } — from sheet.js
let sel = null;      // { id, col, line }: the cell the cursor is on, and the line in it that was clicked (if it has several)
let editor = null;   // the open editor, if any
const undoStack = [];
const FEEDS_STAGE = new Set(['transport', 'inspector', 't4_number', 'linkage']);
const LEG_FIELDS = ['tank_id', 'planned_bbl', 'bol_bbl', 'actual_bbl', 'measured_sg', 'notes'];

export function initCells(context) {
  ctx = context;
  const cellAt = (e) => (e.target.closest('.cell-editor, button') ? null : e.target.closest('td[data-col]'));
  ctx.host.addEventListener('mousedown', (e) => {
    const cell = e.button === 0 && cellAt(e);
    if (!cell) return;
    const on = e.target.closest('.t'); // in a cell with several lines: the line that was clicked
    select(Number(cell.parentElement.dataset.id), cell.dataset.col, { scroll: false, line: on ? [...cell.querySelectorAll('.t')].indexOf(on) : null });
  });
  // Ctrl+C with the cursor on a cell copies what the cell holds, as in the spreadsheet. Text picked out with the
  // mouse, and anything being typed in a box, is left to the browser.
  document.addEventListener('copy', (e) => {
    const at = !editor && state.view === 'board' && current();
    if (!at || !getSelection().isCollapsed || document.activeElement?.matches('input, textarea, select') || document.querySelector('.modal-backdrop')) return;
    const text = ctx.copyText(at.m, at.col, at.cell, sel.line);
    if (!text) return;
    e.clipboardData.setData('text/plain', text);
    e.preventDefault();
    const shown = text.replace(/\n/g, ' · ');
    toast(`Copied ${shown.length > 70 ? `${shown.slice(0, 70)}…` : shown}`);
  });
  ctx.host.addEventListener('dblclick', (e) => {
    const cell = cellAt(e);
    if (!cell) return;
    select(Number(cell.parentElement.dataset.id), cell.dataset.col, { scroll: false });
    edit();
  });
}

export const selection = () => sel;
export const isEditing = () => !!editor;
export const undoLabel = () => undoStack[undoStack.length - 1]?.label || null;

function td(id, col) {
  return ctx.host.querySelector(`tr[data-id="${id}"] td[data-col="${CSS.escape(col)}"]`);
}

function current() {
  const m = sel && movementById(sel.id);
  const col = sel && ctx.col(sel.col);
  const cell = sel && td(sel.id, sel.col);
  return m && col && cell ? { m, col, cell } : null;
}

/** Show the cursor where it is (called after every redraw of the table). */
export function paint() {
  for (const el of ctx.host.querySelectorAll('.cell-sel')) el.classList.remove('cell-sel');
  for (const el of ctx.host.querySelectorAll('tr.row-sel')) el.classList.remove('row-sel');
  const cell = sel && td(sel.id, sel.col);
  if (cell) {
    cell.classList.add('cell-sel');
    cell.parentElement.classList.add('row-sel');
  }
  ctx.changed();
}

export function select(id, col, { scroll = true, line = null } = {}) {
  const moved = !sel || sel.id !== id;
  sel = { id, col: col || sel?.col || 'description', line };
  state.selectedId = id;
  paint();
  if (scroll) td(id, sel.col)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  if (moved && state.drawerId && state.drawerId !== id) ctx.open(id); // the open panel follows the cursor
}

export function clearSelection() {
  sel = null;
  paint();
}

function move(dRow, dCol) {
  const rows = ctx.rowIds();
  const cols = ctx.navCols();
  if (!rows.length) return;
  if (!sel || !rows.includes(sel.id)) {
    select(rows[0], cols.includes(sel?.col) ? sel.col : 'description');
    return;
  }
  const clamp = (v, n) => Math.max(0, Math.min(n - 1, v));
  select(rows[clamp(rows.indexOf(sel.id) + dRow, rows.length)], cols[clamp(cols.indexOf(sel.col) + dCol, cols.length)]);
}

/** Redraw after a change made in the grid; an open movement panel is brought up to date as well. */
async function refresh() {
  await refreshBoard();
  if (state.drawerId) {
    if (movementById(state.drawerId)) ctx.open(state.drawerId);
    else ctx.close();
  }
}

// ---------------------------------------------------------------- undo

export function pushUndo(label, fn) {
  undoStack.push({ label, fn });
  if (undoStack.length > 30) undoStack.shift();
}

export async function undo() {
  const last = undoStack.pop();
  if (!last) return;
  try {
    await last.fn();
    await refresh();
    toast(`Undone: ${last.label}`);
  } catch (err) {
    toast(`Could not undo: ${err.message}`, { kind: 'error' });
  }
  ctx.changed();
}

// ---------------------------------------------------------------- saving

/** A save that stops if the other person changed the same field first, and asks which value to keep. */
async function guardedPut(path, body, source) {
  try {
    return await put(path, withWas(body, source));
  } catch (err) {
    if (!isConflict(err)) throw err;
    return (await resolveConflict(err)) === 'mine' ? put(path, body) : null;
  }
}

/** After an edit that completes what the next stage needs, offer the step — one click, never automatic. */
function offerNextStage(detail) {
  if (detail.next_action || (detail.bostco_check?.gates || []).some(g => g.status !== 'ok')) return;
  const i = detail.checklist.findIndex((s) => s.stage === detail.stage);
  const next = detail.checklist[i + 1];
  if (!next || !detail.checklist.slice(0, i + 2).every((s) => s.items.every((it) => it.ok))) return;
  toast(`${detail.move_code}: ${stageName(next.stage)} checklist filled in`, {
    timeout: 9000,
    action: {
      label: `Mark ${stageName(next.stage)}`,
      run: async () => {
        try {
          await put(`/movements/${detail.id}`, { stage: next.stage });
          await refresh();
        } catch (err) { toast(err.message, { kind: 'error' }); }
      },
    },
  });
}

async function saveField(m, col, raw) {
  const value = col.list ? col.list(raw).join(' / ') : String(raw || '').trim();
  const old = m[col.key] ?? '';
  if (value === old || (!value && !col.blank && col.kind !== 'text')) return;
  const detail = await guardedPut(`/movements/${m.id}`, { [col.key]: value }, m);
  if (detail) pushUndo(`${col.label} on ${m.move_code}`, () => put(`/movements/${m.id}`, { [col.key]: old }));
  await refresh();
  if (!detail) return;
  if (col.key === 'move_date' && !ctx.rowIds().includes(m.id)) {
    toast(`${m.move_code} moved to ${fmtDate(detail.move_date, true)}, outside the dates shown`);
  }
  if (FEEDS_STAGE.has(col.key)) offerNextStage(detail);
}

const legsOf = (m, tank) => m.tank_legs.filter((l) => l.tank_id === tank);

async function saveTank(m, tank, raw, asActual) {
  const leg = legsOf(m, tank)[0];
  const v = parseNumber(raw);
  if (Number.isNaN(v)) throw new Error(`"${raw}" is not a number — type barrels, e.g. -45000 or 45k`);
  const what = `${tank} on ${m.move_code}`;
  let detail = null;
  if (v == null || v === 0) {
    if (!leg) return;
    if (leg.is_actual && !(await confirmDialog(`Remove the actual ${fmtSigned(leg.actual_bbl)} bbl in ${tank} from ${m.move_code}?`, { okLabel: 'Remove', danger: true }))) return;
    await del(`/tank-legs/${leg.id}`);
    const copy = Object.fromEntries(LEG_FIELDS.map((k) => [k, leg[k]]));
    pushUndo(what, () => post(`/movements/${m.id}/tank-legs`, copy));
  } else if (!leg) {
    detail = await post(`/movements/${m.id}/tank-legs`, { tank_id: tank, planned_bbl: v, ...(asActual ? { actual_bbl: v } : {}) });
    const made = legsOf(detail, tank).pop();
    pushUndo(what, () => del(`/tank-legs/${made.id}`));
  } else {
    const field = leg.is_actual || asActual ? 'actual_bbl' : 'planned_bbl';
    if (leg[field] === v) return;
    detail = await guardedPut(`/tank-legs/${leg.id}`, { [field]: v }, leg);
    if (detail) pushUndo(what, () => put(`/tank-legs/${leg.id}`, { [field]: leg[field] }));
  }
  await refresh();
  if (detail) offerNextStage(detail);
}

/** Planned (yellow) <-> actual (green) for the tank cell under the cursor. */
export async function toggleActual() {
  const at = current();
  if (!at || at.col.kind !== 'tank') return;
  const legs = legsOf(at.m, at.col.tank);
  if (legs.length !== 1) return;
  const leg = legs[0];
  const body = { actual_bbl: leg.is_actual ? null : leg.planned_bbl };
  try {
    const detail = await guardedPut(`/tank-legs/${leg.id}`, body, leg);
    if (detail) pushUndo(`${leg.tank_id} on ${at.m.move_code}`, () => put(`/tank-legs/${leg.id}`, { actual_bbl: leg.actual_bbl }));
    await refresh();
    if (detail && !leg.is_actual) offerNextStage(detail);
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

async function clearCell() {
  const at = current();
  if (!at) return;
  try {
    if (at.col.kind === 'tank') {
      if (legsOf(at.m, at.col.tank).length > 1) { ctx.open(at.m.id); return; }
      await saveTank(at.m, at.col.tank, '', false);
    } else if (at.col.kind === 'text' || at.col.blank) {
      await saveField(at.m, at.col, '');
    }
  } catch (err) {
    toast(err.message, { kind: 'error' });
  }
}

// ---------------------------------------------------------------- the editor

/** Open an inline multi-select popover for Location or Inspector (one or more values, kept in chosen order). */
function openMultiEditor(m, col, cell, typed) {
  let selected = col.list(m[col.key]);
  const opts = col.options();
  const mine = { closed: false, busy: false };
  editor = mine;

  const preview = h('span', { class: 'cm-preview' });
  const doneBtn = h('button', { type: 'button', class: 'btn xs primary', onclick: () => finish(true) }, 'Done');
  const clearBtn = col.blank
    ? h('button', { type: 'button', class: 'btn xs', onclick: () => { selected = []; finish(true); } }, 'Clear')
    : null;

  const syncUi = () => {
    preview.textContent = selected.length ? selected.join(' / ') : (col.blank ? 'None' : 'Pick at least one');
    preview.classList.toggle('empty', !selected.length);
    doneBtn.disabled = !col.blank && !selected.length;
  };

  const boxes = [];
  const list = h('div', { class: 'cm-list' }, opts.map((opt) => {
    const cb = h('input', {
      type: 'checkbox',
      value: opt,
      checked: selected.includes(opt),
      onchange: () => {
        if (cb.checked) {
          if (!selected.includes(opt)) selected.push(opt);
        } else {
          selected = selected.filter((x) => x !== opt);
        }
        syncUi();
      },
    });
    boxes.push(cb);
    return h('label', { class: 'cm-opt' },
      cb,
      h('span', { class: `cm-chip ${col.classFor ? col.classFor(opt) : `${col.prefix}-${slug(opt)}`}` }, opt));
  }));

  const el = h('div', { class: 'cell-editor cell-multi-editor', role: 'dialog', 'aria-label': `Select ${col.label}` },
    h('div', { class: 'cm-head' },
      h('span', { class: 'cm-title' }, col.label),
      h('span', { class: 'cm-hint' }, 'Check one or more')),
    list,
    h('div', { class: 'cm-foot' },
      preview,
      h('div', { class: 'cm-actions' }, clearBtn, doneBtn)));

  syncUi();
  cell.classList.add('cell-editing');
  document.body.append(el);

  const rect = cell.getBoundingClientRect();
  const pop = el.getBoundingClientRect();
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - pop.width - 8));
  const top = rect.bottom + pop.height + 10 <= window.innerHeight
    ? rect.bottom + 2
    : Math.max(8, rect.top - pop.height - 2);
  el.style.left = `${Math.round(left)}px`;
  el.style.top = `${Math.round(top)}px`;

  const onDocDown = (e) => {
    if (!el.contains(e.target)) finish(true, 0, 0, { fromBlur: true });
  };
  const close = () => {
    if (mine.closed) return;
    mine.closed = true;
    document.removeEventListener('mousedown', onDocDown, true);
    el.remove();
    cell.classList.remove('cell-editing');
    if (editor === mine) editor = null;
    ctx.afterEdit();
  };
  const finish = async (save, dRow = 0, dCol = 0, { fromBlur = false } = {}) => {
    if (mine.closed || mine.busy) return;
    if (save) {
      if (!col.blank && !selected.length) {
        if (fromBlur) { close(); return; }
        toast(`Pick at least one ${col.label.toLowerCase()}`, { kind: 'warn' });
        return;
      }
      mine.busy = true;
      try {
        await saveField(m, col, selected);
      } catch (err) {
        toast(err.message, { kind: 'error' });
        mine.busy = false;
        if (!fromBlur && el.isConnected) return;
        close();
        return;
      }
      mine.busy = false;
    }
    close();
    if (dRow || dCol) move(dRow, dCol);
  };

  el.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      e.preventDefault(); e.stopPropagation();
      finish(false);
    } else if (e.key === 'Tab') {
      e.preventDefault(); e.stopPropagation();
      finish(col.blank || selected.length > 0, 0, e.shiftKey ? -1 : 1);
    } else if (e.key === 'Enter') {
      e.preventDefault(); e.stopPropagation();
      finish(true, e.shiftKey ? -1 : 1, 0);
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault(); e.stopPropagation();
      const idx = boxes.indexOf(document.activeElement);
      const next = idx < 0 ? 0 : (idx + (e.key === 'ArrowDown' ? 1 : -1) + boxes.length) % boxes.length;
      boxes[next]?.focus();
    } else if (e.key.length === 1 && e.key !== ' ' && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault(); e.stopPropagation();
      const ch = e.key.toUpperCase();
      const idx = boxes.indexOf(document.activeElement);
      const rotated = [...boxes.slice(idx + 1), ...boxes.slice(0, idx + 1)];
      const match = rotated.find((b) => b.value.startsWith(ch)) || rotated.find((b) => b.value.includes(ch));
      match?.focus();
    }
  });

  setTimeout(() => { if (!mine.closed) document.addEventListener('mousedown', onDocDown, true); }, 0);
  const initial = (typed && boxes.find((b) => b.value.startsWith(String(typed).toUpperCase())))
    || boxes.find((b) => b.checked)
    || boxes[0];
  initial?.focus();
}

/** Open the editor in the cell under the cursor. `typed` is the key that started it (it replaces the content). */
export function edit(typed) {
  const at = current();
  if (editor || !at) return;
  const { m, col, cell } = at;
  if (col.kind === 'open') { ctx.open(m.id); return; }
  if (col.kind === 'multiselect') { openMultiEditor(m, col, cell, typed); return; }
  let el;
  if (col.kind === 'select') {
    el = h('select', {}, options(col.options(), m[col.key], { blank: !!col.blank }));
  } else if (col.kind === 'date') {
    el = h('input', { type: 'date', value: m[col.key] || '' });
  } else if (col.kind === 'tank') {
    const legs = legsOf(m, col.tank);
    if (legs.length > 1) {
      toast(`${col.tank} has ${legs.length} legs on this movement — change them in the movement panel`, { kind: 'warn' });
      ctx.open(m.id);
      return;
    }
    el = h('input', { type: 'text', class: 'num', value: typed ?? (legs[0] ? String(legs[0].effective_bbl) : '') });
  } else if (col.multiline || col.list) {
    // a list (T4 or linkage numbers) is typed one per line: Alt+Enter starts the next one
    const text = typed ?? (col.list ? col.list(m[col.key]).join('\n') : (m[col.key] || ''));
    el = h('textarea', { rows: text.split('\n').length, value: text });
  } else {
    el = h('input', { type: 'text', value: typed ?? (m[col.key] || '') });
  }
  el.classList.add('cell-editor');
  cell.classList.add('cell-editing');
  cell.append(el);
  const mine = { closed: false, busy: false };
  editor = mine;

  const close = () => {
    if (mine.closed) return;
    mine.closed = true;
    el.remove();
    cell.classList.remove('cell-editing');
    if (editor === mine) editor = null;
    ctx.afterEdit();
  };
  const finish = async (save, dRow = 0, dCol = 0, { actual = false, fromBlur = false } = {}) => {
    if (mine.closed || mine.busy) return;
    if (save) {
      mine.busy = true;
      try {
        if (col.kind === 'tank') await saveTank(m, col.tank, el.value, actual);
        else await saveField(m, col, el.value);
      } catch (err) {
        toast(err.message, { kind: 'error' });
        mine.busy = false;
        if (!fromBlur && el.isConnected) { el.focus(); return; } // let the user correct it
        close();
        return;
      }
      mine.busy = false;
    }
    close();
    if (dRow || dCol) move(dRow, dCol);
  };

  el.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      e.preventDefault(); e.stopPropagation();
      finish(false);
    } else if (e.key === 'Tab') {
      e.preventDefault(); e.stopPropagation();
      finish(true, 0, e.shiftKey ? -1 : 1);
    } else if (e.key === 'Enter' && el.tagName !== 'SELECT') {
      e.preventDefault(); e.stopPropagation();
      if (e.altKey && el.tagName === 'TEXTAREA') { // Alt+Enter: a new line inside the cell, as in Excel
        el.setRangeText('\n', el.selectionStart, el.selectionEnd, 'end');
        el.rows = el.value.split('\n').length;
      } else {
        finish(true, e.shiftKey ? -1 : 1, 0, { actual: e.ctrlKey });
      }
    }
  });
  el.addEventListener('blur', () => setTimeout(() => finish(true, 0, 0, { fromBlur: true }), 0));
  if (el.tagName === 'SELECT') el.addEventListener('change', () => finish(true));
  el.focus();
  if (typed == null && el.select) el.select();
  else if (el.setSelectionRange && el.type !== 'date') el.setSelectionRange(el.value.length, el.value.length);
  if (el.tagName === 'SELECT') { try { el.showPicker(); } catch { /* opens on the next key or click */ } }
}

// ---------------------------------------------------------------- keyboard

/** Keys for the grid while nothing is being typed elsewhere. Returns true when the key was used. */
export function gridKey(e) {
  if (editor) return false;
  const k = e.key;
  if (e.ctrlKey || e.metaKey) {
    if (k.toLowerCase() === 'z' && undoStack.length) { undo(); return true; }
    return false;
  }
  if (e.altKey) return false;
  if (k === 'ArrowDown') { move(1, 0); return true; }
  if (k === 'ArrowUp') { move(-1, 0); return true; }
  const at = current();
  if (!at) return false;
  if (k === 'ArrowRight') { move(0, 1); return true; }
  if (k === 'ArrowLeft') { move(0, -1); return true; }
  if (k === 'Tab') { move(0, e.shiftKey ? -1 : 1); return true; }
  if (k === 'Enter' || k === 'F2') { edit(); return true; }
  if (k === 'Delete' || k === 'Backspace') { clearCell(); return true; }
  if (k.length !== 1 || k === ' ') return false;
  const kind = at.col.kind;
  if (kind === 'tank') {
    if (k.toLowerCase() === 'a') toggleActual();
    else if (/[0-9.+\-−]/.test(k)) edit(k);
    return true; // other letters mean nothing in a volume cell
  }
  if (kind === 'text') { edit(k); return true; }
  if (kind === 'multiselect') { edit(k); return true; }
  if (kind === 'select' || kind === 'date') { edit(); return true; }
  return false;
}
