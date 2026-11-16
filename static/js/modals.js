import { get, post, put } from './api.js';
import { state, refreshBoard, emit } from './state.js';
import { h, options, toast, fmtDateTime, fmtNum } from './util.js';

let openStack = [];

export function openModal({ title, body, actions = [], wide = false, onClose }) {
  const root = document.getElementById('modal-root');
  const close = () => {
    backdrop.remove();
    openStack = openStack.filter((m) => m !== close);
    onClose?.();
  };
  const footer = h('footer', {}, actions.map((a) =>
    h('button', {
      class: `btn ${a.primary ? 'primary' : ''} ${a.danger ? 'danger' : ''}`,
      onclick: async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
          const keep = await a.run?.(close);
          if (keep !== true && !a.keepOpen) close();
        } catch (err) {
          toast(err.message, { kind: 'error' });
        } finally {
          btn.disabled = false;
        }
      },
    }, a.label)));
  const modal = h('div', { class: `modal ${wide ? 'wide' : ''}` },
    h('header', {}, title, h('button', { class: 'x', onclick: close, title: 'Close (Esc)' }, '×')),
    h('div', { class: 'body' }, body),
    actions.length ? footer : null);
  const backdrop = h('div', { class: 'modal-backdrop', onmousedown: (e) => { if (e.target === backdrop) close(); } }, modal);
  root.append(backdrop);
  openStack.push(close);
  setTimeout(() => modal.querySelector('input:not([type=hidden]), select, textarea, button.primary')?.focus(), 0);
  return close;
}

export function closeTopModal() {
  const close = openStack[openStack.length - 1];
  if (close) { close(); return true; }
  return false;
}

export function confirmDialog(message, { okLabel = 'OK', danger = false } = {}) {
  return new Promise((resolve) => {
    let answered = false;
    openModal({
      title: 'Please confirm',
      body: h('div', {}, message),
      actions: [
        { label: 'Cancel', run: () => { answered = true; resolve(false); } },
        { label: okLabel, primary: !danger, danger, run: () => { answered = true; resolve(true); } },
      ],
      onClose: () => { if (!answered) resolve(false); },
    });
  });
}

// ---------------------------------------------------------------- new movement

export function newMovementModal(onCreated) {
  const m = state.meta;
  const f = {
    move_date: h('input', { type: 'date', value: m.today, required: true }),
    movement_type: h('select', {}, options(m.movement_types, 'BARGE')),
    location: h('select', {}, options(m.locations, 'BOSTCO')),
    description: h('input', { type: 'text', placeholder: 'e.g. Valero to Centalion 45kb LSFO Nov 14-16' }),
    is_potential: h('input', { type: 'checkbox' }),
  };
  const body = h('div', { class: 'form-grid' },
    h('div', { class: 'f' }, h('label', {}, 'Date'), f.move_date),
    h('div', { class: 'f' }, h('label', {}, 'Type'), f.movement_type),
    h('div', { class: 'f' }, h('label', {}, 'Location'), f.location),
    h('div', { class: 'f' }, h('label', {}, 'Potential'), h('div', {}, f.is_potential, ' not yet firm')),
    h('div', { class: 'f span4' }, h('label', {}, 'Description'), f.description),
  );
  const create = async () => {
    const created = await post('/movements', {
      move_date: f.move_date.value,
      movement_type: f.movement_type.value,
      location: f.location.value,
      description: f.description.value,
      is_potential: f.is_potential.checked,
    });
    await refreshBoard();
    onCreated?.(created);
  };
  body.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target.tagName !== 'TEXTAREA') { e.preventDefault(); create().then(close); }
  });
  const close = openModal({
    title: 'New Movement',
    body,
    actions: [{ label: 'Cancel' }, { label: 'Create & open', primary: true, run: create }],
  });
}

// ---------------------------------------------------------------- help

export function helpModal() {
  const key = (k, text) => h('div', { class: 'help-row' }, h('span', { class: 'keys' }, k.split(' ').map((x) => h('kbd', {}, x))), h('span', {}, text));
  const swatch = (cls, text) => h('div', { class: 'help-row' }, h('span', { class: `help-sw ${cls}` }), h('span', {}, text));
  openModal({
    title: 'How to read the tracker',
    wide: true,
    body: h('div', { class: 'help-grid' },
      h('div', {},
        h('h4', {}, 'Colours'),
        swatch('planned', 'Yellow — planned volume, or still to fill in (TBN, T4 #, linkage)'),
        swatch('actual', 'Green — actual volume recorded'),
        swatch('lsfo', 'Orange — LSFO tank or product'),
        swatch('hsfo', 'Blue — HSFO tank or product'),
        swatch('eod', 'Grey day row — tank balance at the end of that day'),
        swatch('over', 'Red — over net safe fill'),
        swatch('under', 'Amber — under min circulation'),
        h('div', { class: 'help-text small muted' }, 'Movement type, location and stage colours: see "Colour key" above the schedule.'),
        h('h4', {}, 'Stages'),
        h('div', { class: 'help-text' },
          h('b', {}, 'Booked'), ' deal logged → ', h('b', {}, 'Planned'), ' tank assigned → ', h('b', {}, 'Nominated'), ' transport, inspector and T4 in → ',
          h('b', {}, 'Gauged'), ' shore actuals entered → ', h('b', {}, 'Actualized'), ' linkage confirmed and the inspector\'s final report on file. ',
          'Open a movement to see exactly what the next stage still needs.'),
        h('h4', {}, 'Emails'),
        h('div', { class: 'help-text' }, 'Save the email from Outlook (drag it to the desktop) and drop it on the board, or use ', h('b', {}, 'Read email…'), '. ',
          'A deal recap opens a pre-filled Booked movement, or shows what differs from the one already scheduled. ',
          'A T4 nomination fills the T4 #, tank legs and inspector and moves the stage to Nominated. ',
          'An inspector update or final report offers to move the movement to the day the transfer finished. ',
          'Nothing changes until you confirm.'),
        h('h4', {}, 'Editing'),
        h('div', { class: 'help-text' }, 'Click a row to open it. Every field saves as soon as you leave it — there is no Save button. ',
          'Double-click Transport, T4 # or Linkage on the board to edit in place. Numbers accept shorthand such as ', h('span', { class: 'mono' }, '45k'), '.')),
      h('div', {},
        h('h4', {}, 'Keyboard'),
        key('/', 'Search'),
        key('N', 'New movement'),
        key('↑ ↓', 'Move between rows (also J / K)'),
        key('Enter', 'Open the selected row'),
        key('Esc', 'Close the panel or dialog'),
        key('A', 'Show only movements that need action'),
        key('T', 'Jump to today'),
        key('1 2 3', 'Switch between the three views'),
        key('Ctrl S', 'Back up to OneDrive now'),
        key('?', 'This help'),
        h('h4', {}, 'Backups'),
        h('div', { class: 'help-text' }, 'The database lives on this PC. A copy goes to OneDrive about a minute after your last edit and when you close the window; ',
          'the pill in the top bar shows the last successful backup.'))),
    actions: [{ label: 'Close', primary: true }],
  });
}

// ---------------------------------------------------------------- restore

export async function restoreModal() {
  const snaps = await get('/backup/snapshots');
  let chosen = snaps[0]?.name || null;
  const list = h('div', {},
    snaps.length === 0 ? h('div', { class: 'empty' }, 'No cloud backups found yet.') :
      h('table', { class: 'sub' },
        h('thead', {}, h('tr', {}, h('th', {}), h('th', {}, 'Snapshot'), h('th', {}, 'Saved'), h('th', { class: 'num' }, 'Size'))),
        h('tbody', {}, snaps.map((s, i) => h('tr', {},
          h('td', {}, h('input', { type: 'radio', name: 'snap', checked: i === 0, onchange: () => { chosen = s.name; } })),
          h('td', { class: 'mono' }, s.name, s.kind === 'latest' ? h('span', { class: 'pill ok', style: { marginLeft: '6px' } }, 'latest') : null),
          h('td', {}, fmtDateTime(s.modified)),
          h('td', { class: 'num' }, `${fmtNum(s.size / 1024)} KB`))))));
  openModal({
    title: 'Restore from Cloud Backup',
    body: h('div', {},
      h('div', { class: 'note warn' }, 'Restoring replaces the live local database. The current database is backed up to ',
        h('span', { class: 'mono' }, 'Backups\\PreRestore'), ' first, so this can be undone.'),
      list),
    actions: [
      { label: 'Cancel' },
      {
        label: 'Restore selected', danger: true, run: async () => {
          if (!chosen) return;
          const r = await post('/backup/restore', { name: chosen });
          toast(`Restored ${r.restored}. Safety copy saved.`, { kind: '' });
          await refreshBoard();
          emit('restored');
        },
      },
    ],
  });
}

// ---------------------------------------------------------------- settings

export async function settingsModal() {
  const s = await get('/settings');
  const f = {
    db_path: h('input', { type: 'text', value: s.db_path }),
    cloud_root: h('input', { type: 'text', value: s.cloud_root }),
    backup_debounce_s: h('input', { type: 'number', min: 10, max: 3600, value: s.backup_debounce_s }),
    backup_retention_days: h('input', { type: 'number', min: 1, max: 365, value: s.backup_retention_days }),
    paperwork_since: h('input', { type: 'date', value: s.paperwork_since }),
  };
  const body = h('div', {},
    s.restart_required ? h('div', { class: 'note warn' }, `Database path changed — restart the app to switch. Running on ${s.active_db_path}`) : null,
    h('div', { class: 'form-grid' },
      h('div', { class: 'f span4' }, h('label', {}, 'Live database (local disk only)'), f.db_path),
      h('div', { class: 'f span4' }, h('label', {}, 'Cloud sync root (OneDrive)'), f.cloud_root,
        h('span', { class: 'small muted' }, 'Auto-detected: ', s.detected_cloud_root)),
      h('div', { class: 'f' }, h('label', {}, 'Auto-backup after idle (s)'), f.backup_debounce_s),
      h('div', { class: 'f' }, h('label', {}, 'Keep daily backups (days)'), f.backup_retention_days),
      h('div', { class: 'f span2' }, h('label', {}, 'Track open paperwork from'), f.paperwork_since),
    ),
    h('div', { class: 'small muted', style: { marginTop: '10px' } }, 'Settings file: ', s.app_home, '\\settings.json'));
  openModal({
    title: 'Settings',
    body,
    wide: true,
    actions: [
      { label: 'Cancel' },
      {
        label: 'Save', primary: true, run: async () => {
          const r = await put('/settings', {
            db_path: f.db_path.value,
            cloud_root: f.cloud_root.value,
            backup_debounce_s: Number(f.backup_debounce_s.value),
            backup_retention_days: Number(f.backup_retention_days.value),
            paperwork_since: f.paperwork_since.value,
          });
          toast(r.restart_required ? 'Saved. Restart the app to use the new database path.' : 'Settings saved');
          await refreshBoard();
        },
      },
    ],
  });
}
