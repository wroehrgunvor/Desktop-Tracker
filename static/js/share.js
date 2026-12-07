// Sharing Scylla with a second PC: sign-in for the other PC, who else is online,
// picking up the other person's changes within a few seconds, and "you both changed this" dialogs.
// Scylla itself (and its database) stays on the host PC; the other PC is only a window onto it.

import { get, post, del, download, CLIENT } from './api.js';
import { state, emit, refreshBoard, loadMeta } from './state.js';
import { h, toast, fmtDateTime, fmtNum } from './util.js';
import { openModal, confirmDialog } from './modals.js';

const POLL_MS = 4000;
const POLL_HIDDEN_MS = 10000;

// ---------------------------------------------------------------- who is this?

function gate(...children) {
  document.querySelector('.gate')?.remove();
  const el = h('div', { class: 'gate' }, h('div', { class: 'gate-card' }, h('div', { class: 'gate-brand' }, 'SCYLLA'),
    h('div', { class: 'small muted', style: { marginBottom: '12px' } }, 'Fuel Oil Operations Tracker'), children));
  document.body.append(el);
  return el;
}

function remembered() {
  try { return localStorage.getItem('fot_name') || ''; } catch { return ''; }
}

function signInScreen(s) {
  return new Promise((resolve) => {
    const name = h('input', { type: 'text', maxlength: 40, autocomplete: 'name', placeholder: 'e.g. Will', value: remembered() });
    const pass = h('input', { type: 'password', autocomplete: 'current-password' });
    const msg = h('div', { class: 'gate-error' });
    const btn = h('button', { class: 'btn primary', type: 'submit' }, 'Sign in');
    const subText = s.server_mode
      ? 'Sign in to continue'
      : `Shared from ${s.host_pc}${s.host_user ? ` by ${s.host_user}` : ''}`;
    const passHint = s.server_mode
      ? (s.admin_passcode_set ? 'Team passcode (or admin passcode for Settings)' : 'Enter the Scylla team passcode')
      : `Ask ${s.host_user || 'the person who shares Scylla'} for it`;
    const form = h('form', {
      onsubmit: async (e) => {
        e.preventDefault();
        btn.disabled = true;
        msg.textContent = '';
        try {
          const r = await post('/session', { name: name.value, passcode: pass.value });
          try { localStorage.setItem('fot_name', r.name); } catch { /* private window */ }
          el.remove();
          resolve(r);
        } catch (err) {
          msg.textContent = err.message;
          pass.select();
        } finally {
          btn.disabled = false;
        }
      },
    },
    h('div', { class: 'gate-sub' }, subText),
    h('div', { class: 'f' }, h('label', {}, 'Your name'), name,
      h('span', { class: 'small muted' }, 'Shown next to the changes you make')),
    h('div', { class: 'f' }, h('label', {}, 'Passcode'), pass,
      h('span', { class: 'small muted' }, passHint)),
    msg, btn);
    const el = gate(form);
    setTimeout(() => (name.value ? pass : name).focus(), 0);
  });
}

function setupRequiredScreen() {
  return new Promise((resolve) => {
    const btn = h('button', {
      class: 'btn primary',
      onclick: async () => {
        btn.disabled = true;
        try { resolve(await get('/session')); el.remove(); } catch { btn.disabled = false; }
      },
    }, 'Try again');
    const el = gate(
      h('div', { class: 'gate-sub' }, 'Server passcode not set yet'),
      h('div', { class: 'gate-text' },
        'Set the ', h('code', {}, 'FOT_PASSCODE'), ' environment variable on the server (or run ',
        h('code', {}, 'python run_server.py --set-passcode ...'), ') and restart Scylla.'),
      btn);
  });
}

function sharingOffScreen(s) {
  return new Promise((resolve) => {
    const btn = h('button', {
      class: 'btn primary',
      onclick: async () => {
        btn.disabled = true;
        try { resolve(await get('/session')); el.remove(); } catch { btn.disabled = false; }
      },
    }, 'Try again');
    const el = gate(
      h('div', { class: 'gate-sub' }, `Sharing is switched off on ${s.host_pc || 'the host PC'}`),
      h('div', { class: 'gate-text' }, `Ask ${s.host_user || 'the person who shares Scylla'} to switch it on (Settings → Share with another PC) and restart Scylla.`),
      btn);
  });
}

export function applySessionState(s) {
  Object.assign(state.session, s, { legacy: false, is_admin: s.is_admin ?? s.is_host });
  document.body.classList.toggle('remote', !state.session.is_host);
  document.body.classList.toggle('not-admin', !state.session.is_admin);
  document.body.classList.toggle('sharing', !!state.session.sharing);
  document.body.classList.toggle('server-mode', !!state.session.server_mode);
  if (!state.session.is_host) { // opened in a browser tab (server or second PC): give the tab a name and icon
    document.title = state.session.server_mode ? 'Scylla' : `Scylla — ${state.session.host_pc}`;
    for (const l of document.querySelectorAll('link[rel~=icon]')) l.href = l.href.replace('/blank', '/scylla');
  }
}

/** Runs before anything else loads. On the host PC it returns at once; on a server or second PC it signs in first. */
export async function startSession() {
  let s;
  try {
    s = await get('/session');
  } catch (err) {
    if (err.status === 404) return state.session; // Scylla has not been restarted since sharing was added
    throw err;
  }
  while (!s.is_host && !(s.sharing && s.signed_in)) {
    if (s.server_mode && s.setup_required) s = await setupRequiredScreen();
    else s = s.sharing ? await signInScreen(s) : await sharingOffScreen(s);
  }
  applySessionState(s);
  return state.session;
}

/** True when this window is on another PC than Scylla (files must travel to it as downloads). */
export const isRemote = () => !state.session.is_host;

// ---------------------------------------------------------------- files, from another PC

/** Open a filed document here: PDFs and pictures in a new tab, emails and the rest as a download. */
export function openDocumentHere(id) {
  window.open(`/api/documents/${id}/file`, '_blank', 'noopener');
}

export async function downloadSnapshot() {
  const name = await download('/export/download', 'Fuel Oil Schedule.xlsx');
  toast(`Downloaded ${name}`);
}

// ---------------------------------------------------------------- who else is here

let pill = null;

function renderPill(others) {
  if (!pill) return;
  const s = state.session;
  const names = others.map((o) => o.name || (o.is_host ? s.host_user || 'Host' : 'Someone'));
  const here = names.length ? `${names.join(', ')} online` : null;
  pill.className = `pill share-pill ${names.length ? 'ok' : ''}`;
  if (s.server_mode) {
    const me = `${s.name}${s.is_admin && s.admin_passcode_set ? ' · Admin' : ''}`;
    pill.textContent = [me, here].filter(Boolean).join(' · ');
    pill.title = s.admin_passcode_set && !s.is_admin
      ? `Signed in as ${s.name}. Click to unlock Admin settings or sign out.`
      : `Signed in as ${s.name}${s.is_admin ? ' (Admin)' : ''}. Click to sign out.`;
    return;
  }
  pill.textContent = s.is_host ? (here ? `Shared · ${here}` : 'Shared') : [`${s.name}`, here].filter(Boolean).join(' · ');
  pill.title = s.is_host
    ? `Sharing is on (${here || 'no one else online'}). The other PC opens http://${s.host_pc}:${location.port}/ and signs in with the passcode.\nScylla keeps running when this window is closed (Settings → Quit Scylla stops it).`
    : `Signed in as ${s.name} on Scylla shared from ${s.host_pc}. Click to sign out.`;
}

async function signOut() {
  const s = state.session;
  if (s.server_mode && s.admin_passcode_set && !s.is_admin) {
    const pass = h('input', { type: 'password', autocomplete: 'current-password', placeholder: 'Admin passcode' });
    openModal({
      title: `Signed in as ${s.name}`,
      body: h('div', { class: 'form-grid' },
        h('div', { class: 'f span4' },
          h('label', {}, 'Unlock Admin access (Tanks, Lists, Passcodes & Restore)'),
          pass)),
      actions: [
        { label: 'Cancel' },
        {
          label: 'Sign out', danger: true, run: async () => {
            try { await del('/session'); } catch { /* signing out anyway */ }
            location.reload();
          },
        },
        {
          label: 'Unlock Admin', primary: true, run: async () => {
            if (!pass.value.trim()) throw new Error('Enter the admin passcode');
            const updated = await post('/session', { name: s.name, passcode: pass.value });
            if (!updated.is_admin) throw new Error('That is the team passcode — enter the admin passcode');
            applySessionState(updated);
            renderPill([]);
            toast('Admin settings unlocked');
          },
        },
      ],
    });
    return;
  }
  if (!await confirmDialog(`Sign out ${s.name} on this browser?`, { okLabel: 'Sign out' })) return;
  try { await del('/session'); } catch { /* signing out anyway */ }
  location.reload();
}

// ---------------------------------------------------------------- connection banner

let banner = null;

function setOnline(ok) {
  if (ok) { banner?.remove(); banner = null; return; }
  if (banner) return;
  const detail = state.session.is_host
    ? 'Scylla on this PC is not answering — changes are not being saved. Retrying…'
    : state.session.server_mode
      ? 'Cannot reach the Scylla server — changes are not being saved. Retrying…'
      : `Cannot reach Scylla on ${state.session.host_pc} (is that PC on, awake and on the network / VPN?). Changes are not being saved — retrying…`;
  banner = h('div', { class: 'offline-banner' }, h('b', {}, 'Connection lost. '), detail);
  document.body.append(banner);
}

// ---------------------------------------------------------------- live changes

let boot = '';
let loadedVersion = '';
let pendingReload = false;
let rev = -1;
let misses = 0;
let stale = false;
const changedIds = new Set();
const deletedIds = new Set();
let changedBy = null;

function absorb(changes) {
  for (const c of changes) {
    for (const id of c.movements || []) {
      changedIds.add(id);
      if (c.kind === 'delete') deletedIds.add(id);
    }
    changedBy = c.by || changedBy;
  }
  stale = true;
}

function flash(ids) {
  const rows = [...document.querySelectorAll('#view-board tr[data-id]')].filter((tr) => ids.has(Number(tr.dataset.id)));
  for (const tr of rows) tr.classList.add('changed-flash');
  setTimeout(() => rows.forEach((tr) => tr.classList.remove('changed-flash')), 3200);
}

/** Bring the screen up to date, unless that would pull an input out from under the user's cursor. */
async function flush() {
  if (!stale || document.querySelector('.cell-editing')) return;
  stale = false;
  const ids = new Set(changedIds);
  const deleted = new Set(deletedIds);
  const by = changedBy;
  changedIds.clear();
  deletedIds.clear();
  changedBy = null;
  try {
    await refreshBoard();
  } catch {
    ids.forEach((id) => changedIds.add(id));
    deleted.forEach((id) => deletedIds.add(id));
    stale = true;
    return;
  }
  flash(ids);
  emit('remote-change', { ids, deleted, by });
}

async function everythingChanged(message) {
  stale = false;
  changedIds.clear();
  deletedIds.clear();
  if (message) toast(message, { kind: 'warn', timeout: 9000 });
  await refreshBoard();
  emit('restored');
}

async function tick() {
  try {
    const r = await get(`/changes?since=${rev}&boot=${encodeURIComponent(boot)}`);
    misses = 0;
    setOnline(true);
    const first = rev < 0;
    boot = r.boot;
    rev = r.rev;
    if (!loadedVersion && r.version) loadedVersion = r.version;
    else if (r.version && loadedVersion && r.version !== loadedVersion) pendingReload = true;
    renderPill(r.others || []);
    if (pendingReload && !document.querySelector('.cell-editing') && !document.querySelector('.modal-backdrop')) {
      pendingReload = false;
      toast('Scylla was updated — refreshing…', { timeout: 2500 });
      setTimeout(() => location.reload(), 600);
      return;
    }
    if (!first) {
      const theirs = (r.changes || []).filter((c) => c.client !== CLIENT);
      const restore = theirs.find((c) => c.kind === 'restore');
      if (restore) await everythingChanged(`${restore.by || 'An admin'} restored an earlier backup — the schedule has been reloaded`);
      else if (r.reset) await everythingChanged(null);
      else if (theirs.length) {
        // Tank grades or limits were changed in Settings: the tank list itself is out of date too.
        if (theirs.some((c) => c.kind === 'tanks')) await loadMeta().catch(() => {});
        if (theirs.some((c) => c.kind === 'blend')) emit('blend-change', theirs);
        if (theirs.some((c) => c.kind === 'settings') && state.session.server_mode) {
          get('/session').then(applySessionState).catch(() => {});
        }
        absorb(theirs);
      }
    }
    await flush();
  } catch (err) {
    if (err.status === 403 && isRemote() && !state.session.server_mode) { location.reload(); return; } // sharing was switched off
    if (!err.status || err.status >= 500) { misses += 1; if (misses >= 2) setOnline(false); }
  }
  setTimeout(tick, document.hidden ? POLL_HIDDEN_MS : POLL_MS);
}

/** Start following the other person's changes. Does nothing unless Scylla is being shared. */
export function startLive() {
  const s = state.session;
  if (s.legacy || !s.sharing) return;
  pill = document.getElementById('share-pill');
  if (pill) {
    pill.classList.remove('hidden');
    if (!s.is_host) { pill.classList.add('clickable'); pill.onclick = signOut; }
    renderPill([]);
  }
  tick();
}

// ---------------------------------------------------------------- both changed the same thing

function shown(v) {
  if (v == null || v === '') return h('span', { class: 'muted' }, '(blank)');
  if (typeof v === 'boolean') return v ? 'Yes' : 'No';
  if (typeof v === 'number') return Number.isInteger(v) ? fmtNum(v) : String(v);
  return String(v);
}

export const isConflict = (err) => err?.status === 409 && !!err.data?.conflict;

/**
 * The save was stopped because the field was changed by somebody else in the meantime.
 * Shows both values; resolves 'mine' (save again, overwriting) or 'theirs' (leave it, reload).
 */
export function resolveConflict(err) {
  const c = err.data.conflict;
  const who = c.by || null;
  return new Promise((resolve) => {
    let answer = 'theirs';
    openModal({
      title: 'This was changed while you had it open',
      body: h('div', { class: 'conflict' },
        h('div', { class: 'conflict-lead' },
          who ? h('b', {}, who) : 'Another window', ` changed ${c.label}`, c.at ? ` at ${fmtDateTime(c.at).slice(-5)}` : '',
          ', after this screen was last refreshed. Which one should be kept?'),
        h('div', { class: 'conflict-row' }, h('label', {}, who ? `${who}'s (saved now)` : 'Saved now'), h('div', { class: 'val' }, shown(c.current))),
        h('div', { class: 'conflict-row mine' }, h('label', {}, 'Yours (not saved yet)'), h('div', { class: 'val' }, shown(c.yours)))),
      actions: [
        { label: who ? `Keep ${who}'s` : 'Keep the saved one', run: () => { answer = 'theirs'; } },
        { label: 'Use mine', primary: true, run: () => { answer = 'mine'; } },
      ],
      onClose: () => resolve(answer),
    });
  });
}

/** What this window believed the fields held before the edit; the server compares it with what is stored. */
export function withWas(body, source) {
  if (state.session.legacy || !body || !source) return body;
  const was = {};
  for (const key of Object.keys(body)) if (key in source) was[key] = source[key];
  return Object.keys(was).length ? { ...body, _was: was } : body;
}
