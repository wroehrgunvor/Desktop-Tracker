import { get, post, put } from './api.js';
import { state, refreshBoard, emit, loadMeta } from './state.js';
import { h, setChildren, options, toast, fmtDateTime, fmtNum, parseNumber } from './util.js';

let openStack = [];

export function openModal({ title, body, actions = [], wide = false, xwide = false, onClose }) {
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
  const modal = h('div', { class: `modal ${xwide ? 'xwide' : wide ? 'wide' : ''}` },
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

// ---------------------------------------------------------------- help

export function helpModal() {
  const key = (k, text) => h('div', { class: 'help-row' }, h('span', { class: 'keys' }, k.split(' ').map((x) => h('kbd', {}, x))), h('span', {}, text));
  const swatch = (cls, text) => h('div', { class: 'help-row' }, h('span', { class: `help-sw ${cls}` }), h('span', {}, text));
  openModal({
    title: 'How to use HELM — Hub for Logistics, Execution, and Movements',
    wide: true,
    body: h('div', { class: 'help-grid' },
      h('div', {},
        h('h4', {}, 'Editing the schedule'),
        h('div', { class: 'help-text' }, 'It works like the spreadsheet: click a cell and type. ',
          h('b', {}, 'Enter'), ' saves and moves down, ', h('b', {}, 'Tab'), ' saves and moves across, ', h('b', {}, 'Esc'), ' cancels. There is no Save button. ',
          'In a tank column type the barrels, ', h('span', { class: 'mono' }, '+'), ' into the tank and ', h('span', { class: 'mono' }, '−'), ' out of it (',
          h('span', { class: 'mono' }, '-45k'), ' works). A new volume is planned (yellow); press ', h('b', {}, 'A'), ' or ', h('b', {}, 'Mark actual'),
          ' under the grid to turn it green. ', h('b', {}, 'Delete'), ' empties a cell and ', h('b', {}, 'Ctrl Z'), ' undoes your last change. ',
          h('b', {}, '+ New Movement'), ' or ', h('b', {}, '+ Add row'), ' on a day adds a line; the ', h('b', {}, '›'), ' at the start of a row opens the movement ',
          'for deal legs, incoterm, location, laycan, notes, documents and its checklist. ',
          'To show the order a day\'s operations happen in, drag a row up or down by the ', h('b', {}, '›'), ' at its start; it stays within its day. ',
          'The tank limits are checked after each row in that order, so a tank that goes over during a day is flagged on the row that takes it over, ',
          'even when the day closes within limits. ',
          'A movement\'s deal legs are listed buys first; drag a leg up or down in the Deal cell to put them in your own order. ',
          'Quantities in MT are metric tons (KB is thousand barrels): 7,000 mt of LSFO counts as 47,237 bbl, the API table\'s figure at 20 °API ',
          '(HSFO is taken at 11 °API). Type the cargo\'s API on the deal leg to use the table\'s figure for that API instead. ',
          'A small ', h('b', {}, '≠'), ' flag with the barrels in between shows when what comes in (bought, or out of a tank) and what goes out ',
          '(sold, or into a tank) are more than 5% apart. It goes away once the movement is Actualized.'),
        h('div', { class: 'help-text' }, 'Until a movement has its linkage number, the ', h('b', {}, 'Linkage'), ' column shows the trade number of each deal leg in grey, ',
          'without ZS/ZP and the year-month (ZS261133177410 shows as 33177410). Hover for the full numbers; click one and press ', h('b', {}, 'Ctrl C'), ' to copy it in full. Type the linkage in the cell as usual and it takes over.'),
        h('h4', {}, 'Colours'),
        swatch('planned', 'Yellow — planned volume, or still to fill in (TBN, T4 #, linkage)'),
        swatch('actual', 'Green — actual volume recorded'),
        swatch('lsfo', 'Orange — LSFO tank or product'),
        swatch('hsfo', 'Blue — HSFO tank or product'),
        swatch('eod', 'Grey day row — tank balance at the end of that day'),
        swatch('over', 'Red — over gross safe fill'),
        swatch('under', 'Amber — under min circulation'),
        h('div', { class: 'help-text small muted' }, 'Movement type, location and stage colours: see "Colour key" above the schedule.'),
        h('h4', {}, 'Your own lists'),
        h('div', { class: 'help-text' }, 'To add a location, inspection company, movement type, grade, incoterm or document type of your own, open ',
          h('b', {}, 'Settings → Lists'), ' on the PC that holds the database. It is in the drop-downs straight away, shown in slate grey.'),
        h('h4', {}, 'Stages'),
        h('div', { class: 'help-text' },
          h('b', {}, 'New Deal'), ' deal logged → ', h('b', {}, 'Confirmed'), ' tank assigned → ', h('b', {}, 'Nominated'), ' transport, inspector and T4 in → ',
          h('b', {}, 'In Progress'), ' shore actuals entered → ', h('b', {}, 'Actualized'), ' linkage confirmed and the inspector\'s final report on file. ',
          'You set the stage yourself. A complete commercial checklist is not terminal clearance. ',
          'The movement header shows the next action, its owner and due date.'),
        h('h4', {}, 'To Do'),
        h('div', { class: 'help-text' }, 'The ', h('b', {}, 'To Do'), ' tab lists every open action in the order it is needed: before a move the transport, T4 #, inspector, tank, COA, cargo insurance and import duties, ',
          'with the Incoterm 2020 rule on the leg (', h('b', {}, 'FOB'), ', ', h('b', {}, 'FAS'), ', ', h('b', {}, 'FCA'), ', ', h('b', {}, 'EXW'), '; ',
          h('b', {}, 'CFR'), ', ', h('b', {}, 'CIF'), ', ', h('b', {}, 'CPT'), ', ', h('b', {}, 'CIP'), '; ',
          h('b', {}, 'DAP'), ', ', h('b', {}, 'DPU'), ', ', h('b', {}, 'DDP'),
          ') deciding whether each action is ours or we are waiting on the counterparty; after it the actuals, final report and linkage. ',
          'Select an action to open its field or deal leg, then close the movement to return to the same list. A delayed BOSTCO move stays in execution until there is evidence it moved. ',
          'A line goes by itself when its data is in. For what HELM cannot see, such as a COA you have sent, click the ', h('b', {}, '✓'),
          ' at the start of the line to tick it off; ', h('b', {}, 'Done'), ' at the top shows the ticked-off lines, and clicking a ✓ there puts its line back. ',
          'Unlinked documents also wait here until linked to a movement. Open the ', h('b', {}, 'Term Contracts'),
          ' tab to manage monthly contract targets, shift volume between deals, split a barge across two deals, or schedule the next lifting.'),
        h('h4', {}, 'Emails and PDFs'),
        h('div', { class: 'help-text' }, 'Save the email from Outlook (drag it to the desktop), or take the PDF itself, and drop it on the board — or use ', h('b', {}, 'Read email / PDF…'), '. ',
          'A deal recap opens a pre-filled New Deal movement, or shows what differs from the one already scheduled. ',
          'A T4 nomination fills the T4 #, tank legs and inspector and moves the stage to Nominated. ',
          'An inspector update or final report offers to move the movement to the day the transfer finished; ',
          'a final report PDF (NMK, AmSpec, Camin) also offers the gauged barrels for each tank as the actuals. ',
          'A scanned PDF has no text and cannot be read. Nothing changes until you confirm.'),
        h('h4', {}, 'COAs & Cargo / Parcel Quality'),
        h('div', { class: 'help-text' },
          'Track both ', h('b', {}, 'Shore Tanks'), ' (latest certificate per tank & barrels received since sample) and ',
          h('b', {}, 'Cargo & Parcel Quality'), ' (vessels, barges, rail cuts, trucks & tank transfers per movement, synced with Transport). ',
          'Drop a COA PDF/email or enter API, viscosity, sulfur, MCR and metals manually without a file. ',
          'Filter by counterparty (e.g. Marathon), grade, carrier type or dates and click ', h('b', {}, 'Export Quality Sheet (.xlsx)'), ' for an analyst-ready tracking workbook.'),
        h('h4', {}, 'Calculator & price sliders'),
        h('div', { class: 'help-text' }, 'Click ', h('b', {}, 'Calculator'), ' in the top bar (or press ', h('b', {}, 'C'), ') from anywhere in HELM to convert between barrels and metric tons at any API gravity, or work out an API adjustment ',
          '(price × actual SG ÷ contract SG) or viscosity adjustment (a slider in $/bbl per cSt on average + premium). Nothing typed there is saved. ',
          'Tick ', h('b', {}, 'Platts'), ', ', h('b', {}, 'API slider'), ', ', h('b', {}, 'Viscosity slider'), ' or ', h('b', {}, 'Flash slider'), ' on a deal leg to show an indicator on the right side of the Movement column; clicking ', h('b', {}, 'Work out slider →'), ' opens the calculator right over the open movement.')),
      h('div', {},
        h('h4', {}, 'Keys in the schedule'),
        key('↑ ↓ ← →', 'Move the cell cursor'),
        key('Enter', 'Edit the cell; again to save and move down'),
        key('Tab', 'Save and move across'),
        key('Alt Enter', 'New line inside Movement; the next linkage number inside Linkage'),
        key('Esc', 'Cancel; close the panel; clear the cursor'),
        key('Delete', 'Empty the cell'),
        key('A', 'Tank cell: planned ↔ actual'),
        key('Ctrl Enter', 'Tank cell: save as actual'),
        key('Ctrl C', 'Copy the cell; in Linkage, the number you clicked'),
        key('Ctrl Z', 'Undo your last change'),
        h('h4', {}, 'Shortcuts (when no cell is selected)'),
        key('N', 'New row'),
        key('/', 'Search'),
        key('T', 'Jump to today'),
        key('A', 'Show only movements that need action'),
        key('C', 'Open unit & price-slider Calculator'),
        key('1 2 3 4 5 6 7', 'Switch between the seven views (6 = Charybdis, 7 = Terminal)'),
        key('?', 'This help'),
        key('Ctrl S', 'Back up to OneDrive now (always)'),
        h('h4', {}, 'Backups'),
        h('div', { class: 'help-text' }, 'The database lives on this PC. A copy goes to OneDrive about a minute after your last edit and when you close the window; ',
          'the status in the top bar shows the last successful backup, and clicking it backs up straight away.'),
        h('h4', {}, 'Two operators'),
        h('div', { class: 'help-text' }, 'Settings → ', h('b', {}, 'Share with another PC'), ' lets a second operator open HELM from their own PC with a passcode. ',
          'Their changes appear here within a few seconds and the row flashes blue; an open movement shows who changed it last. ',
          'If you both change the same field, the second save shows both values and asks which to keep. ',
          'Restore and Settings stay on the PC that holds the database.'))),
    actions: [{ label: 'Close', primary: true }],
  });
}

// ---------------------------------------------------------------- restore

export async function restoreModal() {
  const snaps = await get('/backup/snapshots');
  const serverMode = !!state.session.server_mode;
  let chosen = snaps[0]?.name || null;
  const list = h('div', {},
    snaps.length === 0 ? h('div', { class: 'empty' }, serverMode ? 'No backup snapshots found yet.' : 'No cloud backups found yet.') :
      h('table', { class: 'sub' },
        h('thead', {}, h('tr', {}, h('th', {}), h('th', {}, 'Snapshot'), h('th', {}, 'Saved'), h('th', { class: 'num' }, 'Size'))),
        h('tbody', {}, snaps.map((s, i) => h('tr', {},
          h('td', {}, h('input', { type: 'radio', name: 'snap', checked: i === 0, onchange: () => { chosen = s.name; } })),
          h('td', { class: 'mono' }, s.name, s.kind === 'latest' ? h('span', { class: 'pill ok', style: { marginLeft: '6px' } }, 'latest') : null),
          h('td', {}, fmtDateTime(s.modified)),
          h('td', { class: 'num' }, `${fmtNum(s.size / 1024)} KB`))))));
  openModal({
    title: serverMode ? 'Restore from Backup' : 'Restore from Cloud Backup',
    body: h('div', {},
      h('div', { class: 'note warn' }, 'Restoring replaces the live database. The current database is backed up to ',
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

/** How to restart, which differs while sharing: closing the window alone leaves HELM running. */
function restartHow(s) {
  return s.sharing_now
    ? 'use "Quit HELM" below, then open HELM again'
    : 'close this window and open HELM again';
}

async function quitTracker() {
  const ok = await confirmDialog(
    'Quit HELM on this PC? The other PC is disconnected until you open HELM again. A backup is written to OneDrive on the way out.',
    { okLabel: 'Quit HELM', danger: true });
  if (!ok) return;
  await post('/host/stop');
  document.body.replaceChildren(h('div', { class: 'empty' },
    h('div', { style: { fontSize: '17px', fontWeight: '700', marginBottom: '6px' } }, 'HELM has stopped'),
    'You can close this window. Open HELM again from its shortcut when you need it.'));
}

/** Settings → "Share with another PC". Only the host PC ever sees this. */
function sharingSection(s) {
  const f = {
    host_enabled: h('input', { type: 'checkbox', checked: s.host_enabled }),
    host_user_name: h('input', { type: 'text', maxlength: 40, value: s.host_user_name, placeholder: 'e.g. Will' }),
    host_passcode: h('input', {
      type: 'text', autocomplete: 'off', spellcheck: 'false',
      placeholder: s.host_passcode_set ? 'already set — type a new one to change it' : `at least ${s.passcode_min} characters`,
    }),
    host_port: h('input', { type: 'number', min: 1024, max: 65535, value: s.host_port }),
  };
  const address = s.host_addresses.by_name;
  const copy = h('button', {
    class: 'btn xs',
    onclick: async () => {
      try { await navigator.clipboard.writeText(address); toast('Address copied'); } catch { toast(`Copy it by hand: ${address}`, { kind: 'warn' }); }
    },
  }, 'Copy');
  const status = s.share_error
    ? h('div', { class: 'note warn' }, h('b', {}, 'Sharing did not start. '), s.share_error, ' Choose another port, save, and restart.')
    : s.sharing_now
      ? h('div', { class: 'note ok' },
          h('b', {}, 'Sharing is on. '), 'On the other PC, open this address in Edge or Chrome and sign in with the passcode:',
          h('div', { class: 'address' }, h('span', { class: 'mono' }, address), copy),
          s.host_addresses.by_ip.length
            ? h('div', { class: 'small', style: { marginTop: '4px' } }, 'If the name is not found (for example over VPN), try ', s.host_addresses.by_ip.join(' or '))
            : null)
      : s.host_enabled
        ? h('div', { class: 'note' }, 'Once HELM has been restarted, the other PC opens ',
            h('span', { class: 'mono', style: { fontWeight: '700' } }, address), ' in Edge or Chrome and signs in with the passcode.')
        : null;
  const el = h('div', { class: 'share-box' },
    h('h4', {}, 'Share with another PC'),
    h('div', { class: 'lead' },
      'Lets a second operator open HELM from their own PC and edit at the same time. The database stays on this PC; ',
      'their PC only shows it. This PC has to be on, awake and on the company network (or VPN) for them to connect. ',
      'While sharing is on, HELM keeps running after you close the window, so they stay connected.'),
    h('label', { class: 'check-label' }, f.host_enabled, 'Share HELM on the company network'),
    h('div', { class: 'form-grid' },
      h('div', { class: 'f' }, h('label', {}, 'Your name'), f.host_user_name),
      h('div', { class: 'f span2' }, h('label', {}, 'Passcode for the other PC'), f.host_passcode),
      h('div', { class: 'f' }, h('label', { title: 'Only change this if sharing reports the port is already in use' }, 'Port'), f.host_port)),
    h('div', { class: 'small muted', style: { marginTop: '6px' } },
      'Names are shown next to changes ("changed 14:05 by …"). Give the passcode to the other operator by phone or in person. ',
      'Changing it signs the other PC out. The connection is protected by the passcode but is not encrypted, so keep it to the company network or VPN.'),
    status,
    s.sharing_now
      ? h('div', { class: 'quit-row' },
          h('button', { class: 'btn danger', onclick: () => quitTracker().catch((e) => toast(e.message, { kind: 'error' })) }, 'Quit HELM'),
          h('span', { class: 'small muted' }, 'Stops HELM on this PC and disconnects the other PC. Closing the window does not.'))
      : null);
  const values = () => {
    const out = {
      host_enabled: f.host_enabled.checked,
      host_user_name: f.host_user_name.value,
      host_port: Number(f.host_port.value),
    };
    if (f.host_passcode.value.trim()) out.host_passcode = f.host_passcode.value.trim();
    return out;
  };
  return { el, values };
}

/** Settings → "Server Access & Passcodes" (shown in server mode instead of desktop "Share with another PC"). */
function serverAccessSection(s) {
  const teamPass = h('input', {
    type: 'password', autocomplete: 'new-password',
    placeholder: s.host_passcode_set ? 'already set — type a new one to rotate (signs out team)' : `at least ${s.passcode_min} characters`,
  });
  const adminPass = h('input', {
    type: 'password', autocomplete: 'new-password',
    placeholder: s.admin_passcode_set
      ? 'already set — type a new one to rotate'
      : `optional — set (min ${s.passcode_min} chars) to restrict Settings, Tanks & Restore to admins`,
  });
  const clearAdmin = s.admin_passcode_set ? h('input', { type: 'checkbox' }) : null;
  const el = h('div', { class: 'share-box' },
    h('h4', {}, 'Server Access & Passcodes'),
    h('div', { class: 'lead' },
      'Team members sign in with their name and the Team passcode. ',
      'Set an optional separate Admin passcode to restrict Settings, Tank limits, Lists, and Backup Restore to admins only.'),
    h('div', { class: 'form-grid' },
      h('div', { class: 'f span2' }, h('label', {}, 'Team passcode'), teamPass),
      h('div', { class: 'f span2' }, h('label', {}, 'Admin passcode (optional)'), adminPass)),
    clearAdmin
      ? h('label', { class: 'check-label', style: { marginTop: '8px', marginBottom: '0' } },
          clearAdmin, 'Remove separate admin passcode (let all signed-in team members open Settings)')
      : null);
  const values = () => {
    const out = {};
    if (teamPass.value.trim()) out.host_passcode = teamPass.value.trim();
    if (clearAdmin?.checked) out.clear_admin_passcode = true;
    else if (adminPass.value.trim()) out.admin_passcode = adminPass.value.trim();
    return out;
  };
  return { el, values };
}

const TANK_FIELDS = [
  ['gross_safe_fill', 'Gross safe fill', 'The limit HELM warns against (red when a balance goes over it)'],
  ['net_safe_fill', 'Net safe fill', 'Working fill ceiling (IFR / <10 API); BOSTCO guardrails warn above this'],
  ['nominal_shell_bbl', 'Shell (1× turn)', 'Nominal contract shell capacity (bbl) for BOSTCO 1× monthly prepaid throughput before $0.24/bbl excess'],
  ['min_circ', 'Min circulation', 'Amber when a balance drops below it'],
  ['critical_heel', 'Critical heel', 'Unpumpable critical-zone floor (1–3 kb); Charybdis drains down to this level'],
  ['rate_in', 'Rate in /hr', ''],
  ['rate_out', 'Rate out /hr', ''],
  ['rate_strip', 'Strip /hr', ''],
];

/** Settings → "Tanks": what each tank holds and its limits. Returns the rows that were changed. */
function tanksSection() {
  const rows = state.meta.tanks.map((t) => {
    const grade = h('select', {}, options(['LSFO', 'HSFO'], t.grade));
    const inputs = Object.fromEntries(TANK_FIELDS.map(([key]) =>
      [key, h('input', { type: 'text', class: 'num', value: t[key] == null ? '' : fmtNum(t[key], Number.isInteger(t[key]) ? 0 : 2) })]));
    return { t, grade, inputs };
  });
  const el = h('div', { class: 'share-box' },
    h('h4', {}, 'Tanks'),
    h('div', { class: 'lead' },
      'Change what a tank holds or its limits. A new grade or limit applies to the whole schedule, past days included. ',
      'To correct how much is ', h('b', {}, 'in'), ' a tank, enter a gauge on the Tank Projection tab instead.'),
    h('table', { class: 'sub tank-settings' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Tank'), h('th', {}, 'Holds'),
        TANK_FIELDS.map(([, label, tip]) => h('th', { class: 'num', title: tip }, label)))),
      h('tbody', {}, rows.map((r) => h('tr', {},
        h('td', {}, h('b', {}, r.t.id)), h('td', {}, r.grade),
        TANK_FIELDS.map(([key]) => h('td', {}, r.inputs[key])))))));
  /** [{ id, body }] for the tanks that differ from what is stored; throws on something that is not a number. */
  const changes = () => rows.map((r) => {
    const body = {};
    if (r.grade.value !== r.t.grade) body.grade = r.grade.value;
    for (const [key, label] of TANK_FIELDS) {
      const n = parseNumber(r.inputs[key].value);
      if (Number.isNaN(n)) throw new Error(`Tank ${r.t.id}: ${label} is not a number`);
      if (n !== (r.t[key] ?? null)) body[key] = n;
    }
    return { id: r.t.id, body };
  }).filter((c) => Object.keys(c.body).length);
  return { el, changes };
}

const LISTS = [ // key in /api/meta, heading, what one entry is called
  ['locations', 'Locations', 'location'],
  ['inspectors', 'Inspection companies', 'inspection company'],
  ['movement_types', 'Movement types', 'movement type'],
  ['grades', 'Grades', 'grade'],
  ['incoterms', 'Incoterms', 'incoterm'],
  ['doc_types', 'Document types', 'document type'],
];

/** Settings → "Lists": the desk's own entries for the drop-downs. Each one is saved as it is added or removed. */
function listsSection() {
  const el = h('div', { class: 'share-box' });
  const change = async (path, value, message, focus) => {
    try {
      const r = await post(path, { value });
      await loadMeta();
      draw(focus);
      toast(message(r));
      await refreshBoard();
    } catch (err) {
      toast(err.message, { kind: 'error' });
    }
  };
  const row = ([name, heading, word]) => {
    const input = h('input', {
      type: 'text', maxlength: 30, placeholder: `New ${word}`, dataset: { list: name },
      onkeydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); add(); } },
    });
    const add = () => {
      if (!input.value.trim()) { input.focus(); return; }
      change(`/lists/${name}`, input.value, (r) => `${r.value} added to ${heading.toLowerCase()}`, name);
    };
    const mine = state.meta.added[name];
    return h('tr', {},
      h('th', {}, heading),
      h('td', {}, h('div', { class: 'list-chips' }, state.meta[name].map((v) => (mine.includes(v)
        ? h('span', { class: 'list-chip added' }, v, h('button', {
            title: `Remove ${v} (only while nothing uses it)`,
            onclick: () => change(`/lists/${name}/remove`, v, () => `${v} removed`),
          }, '✕'))
        : h('span', { class: 'list-chip' }, v))))),
      h('td', { class: 'add' }, input, h('button', { class: 'btn xs', onclick: add }, 'Add')));
  };
  function draw(focus) {
    setChildren(el,
      h('h4', {}, 'Lists'),
      h('div', { class: 'lead' },
        'Add your own entries to the drop-downs. An entry is saved as soon as you add it — no need to press Save — and shows in slate grey. ',
        'One you added can be removed (✕) while nothing uses it; the built-in ones stay. ',
        'A new movement type is treated like a vessel or barge: it needs a transport name and the inspector\'s final report. ',
        'A new grade counts as low sulphur. Tanks and T4 numbers stay with BOSTCO.'),
      state.meta.added
        ? h('table', { class: 'list-settings' }, h('tbody', {}, LISTS.map(row)))
        : h('div', { class: 'note warn' }, 'Restart HELM once to be able to add to the lists.'));
    if (focus) el.querySelector(`input[data-list="${focus}"]`)?.focus();
  }
  draw();
  return { el };
}

export async function settingsModal() {
  const s = await get('/settings');
  const serverMode = !!s.server_mode;
  const tanks = tanksSection();
  const lists = listsSection();
  const f = {
    db_path: h('input', { type: 'text', value: s.db_path, readOnly: serverMode, disabled: serverMode }),
    cloud_root: h('input', { type: 'text', value: s.cloud_root, readOnly: serverMode, disabled: serverMode }),
    backup_debounce_s: h('input', { type: 'number', min: 10, max: 3600, value: s.backup_debounce_s }),
    backup_retention_days: h('input', { type: 'number', min: 1, max: 365, value: s.backup_retention_days }),
    paperwork_since: h('input', { type: 'date', value: s.paperwork_since }),
  };
  // Server mode shows team/admin passcodes; desktop mode shows "Share with another PC".
  const share = serverMode ? serverAccessSection(s) : (s.host_addresses ? sharingSection(s) : null);
  const reasons = s.restart_reasons || (s.restart_required ? ['use the new database path'] : []);
  let closeSettings = null;
  const restoreBtn = h('button', {
    class: 'btn',
    title: serverMode
      ? 'Replace the live server database with an earlier backup snapshot (saves a PreRestore safety copy first)'
      : 'Replace the local database with an earlier backup from OneDrive (saves a PreRestore safety copy first)',
    onclick: () => { closeSettings?.(); restoreModal().catch((e) => toast(e.message, { kind: 'error' })); },
  }, serverMode ? 'Restore from Backup…' : 'Restore from Cloud Backup…');
  const body = h('div', {},
    reasons.length
      ? h('div', { class: 'note warn' }, h('b', {}, `Restart needed to ${reasons.join(' and ')}: `), `${restartHow(s)}.`,
          reasons.includes('use the new database path') ? ` Running on ${s.active_db_path}` : '')
      : null,
    h('div', { class: 'form-grid' },
      h('div', { class: 'f span4' },
        h('label', {}, serverMode ? 'Live database (managed by server)' : 'Live database (local disk only)'),
        f.db_path),
      h('div', { class: 'f span4' },
        h('label', {}, serverMode ? 'Document vault & backup root (managed by server)' : 'Cloud sync root (OneDrive)'),
        f.cloud_root,
        serverMode ? null : h('span', { class: 'small muted' }, 'Auto-detected: ', s.detected_cloud_root)),
      h('div', { class: 'f' }, h('label', {}, 'Auto-backup after idle (s)'), f.backup_debounce_s),
      h('div', { class: 'f' }, h('label', {}, 'Keep daily backups (days)'), f.backup_retention_days),
      h('div', { class: 'f' }, h('label', {}, 'Track open paperwork from'), f.paperwork_since),
      h('div', { class: 'f', style: { justifyContent: 'flex-end' } }, restoreBtn),
    ),
    tanks.el,
    lists.el,
    share?.el,
    h('div', { class: 'small muted', style: { marginTop: '10px' } }, 'Settings file: ', s.app_home, serverMode ? '/settings.json' : '\\settings.json'));
  closeSettings = openModal({
    title: 'Settings',
    body,
    wide: true,
    actions: [
      { label: 'Cancel' },
      {
        label: 'Save', primary: true, run: async () => {
          const tankChanges = tanks.changes(); // checked before anything is saved
          const regraded = tankChanges.filter((c) => c.body.grade);
          if (regraded.length) {
            const ok = await confirmDialog(
              `Change ${regraded.map((c) => `${c.id} to ${c.body.grade}`).join(' and ')}? `
              + 'The tank shows under the new grade on every day of the schedule, including past movements. What is in the tank is not changed.',
              { okLabel: 'Change grade' });
            if (!ok) return true; // stay in Settings
          }
          for (const c of tankChanges) await put(`/tanks/${encodeURIComponent(c.id)}`, c.body);
          if (tankChanges.length) await loadMeta();
          const settingsPayload = {
            backup_debounce_s: Number(f.backup_debounce_s.value),
            backup_retention_days: Number(f.backup_retention_days.value),
            paperwork_since: f.paperwork_since.value,
            ...(serverMode ? {} : { db_path: f.db_path.value, cloud_root: f.cloud_root.value }),
            ...(share ? share.values() : {}),
          };
          const r = await put('/settings', settingsPayload);
          if (serverMode) {
            state.session.admin_passcode_set = !!r.admin_passcode_set;
          }
          const todo = r.restart_reasons || (r.restart_required ? ['use the new database path'] : []);
          toast(todo.length ? `Saved. To ${todo.join(' and ')}, ${restartHow(r)}.` : 'Settings saved',
            { timeout: todo.length ? 12000 : 4500 });
          await refreshBoard();
        },
      },
    ],
  });
}
