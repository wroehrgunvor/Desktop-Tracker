// Colour coding helpers. The colours themselves live in static/css/colors.css (one palette for every view);
// this module only hands out the class names and builds the "Colour key" pop-up.
import { h, sentenceCase, stageName, hasLocation } from './util.js';
import { state } from './state.js';

/** "TANK TRANSFER" -> "TANK-TRANSFER", "N/A" -> "N-A": the tail of a colour class name. */
export const slug = (s) => String(s || '').trim().toUpperCase().replace(/[^A-Z0-9]+/g, '-');
const PRE_GAUGE = ['Booked', 'Planned', 'Nominated'];
// Everything is carried by something except a tank transfer and a bookout — a movement type added in Settings included.
const needsTransport = (type) => !!type && !['TANK TRANSFER', 'BOOKOUT'].includes(type);
/** True for an entry the desk added to a drop-down list in Settings (it has no colour of its own). */
export const isAdded = (list, value) => (state.meta?.added?.[list] || []).includes(value);
/** Class that fills a Type or Transport cell in the movement type's colour (slate for a type added in Settings). */
export const typeClass = (movementType) => (isAdded('movement_types', movementType) ? 'ty-added' : `ty-${slug(movementType)}`);

/** Movement type as a chip in the Excel schedule's colour for that type. */
export function typeChip(movementType, extraClass = '') {
  return h('span', { class: `mtype mtype-${slug(movementType)} ${extraClass}`.trim() }, sentenceCase(movementType));
}

const BUILT_IN_LOCATIONS = new Set(['BOSTCO', 'HOFTI', 'MT AIRY', 'FREEPORT', 'ROCKY POINT', 'BOOKOUT']);
const BUILT_IN_INSPECTORS = new Set(['AMSPEC', 'NMK', 'CAMIN', 'INTERTEK', 'INSPECTORATE', 'SGS', 'N/A']);
const CUSTOM_PALETTE_SIZE = 12;

function customSlot(listName, value) {
  const added = state.meta?.added?.[listName] || [];
  const idx = added.indexOf(value);
  if (idx >= 0) return idx % CUSTOM_PALETTE_SIZE;
  let hash = 0;
  for (const ch of String(value || '')) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return hash % CUSTOM_PALETTE_SIZE;
}

/** Class that gives a location tag or cell its colour (Excel schedule colour for built-ins, assigned colour for added). */
export function locClass(location) {
  const v = String(location || '').trim().toUpperCase();
  if (!v || BUILT_IN_LOCATIONS.has(v)) return `loc-${slug(v)}`;
  return `loc-custom-${customSlot('locations', v)}`;
}

/** Class that gives an inspector cell or chip its colour (Excel schedule colour for built-ins, assigned colour for added). */
export function inspClass(inspector) {
  const v = String(inspector || '').trim().toUpperCase();
  if (!v || BUILT_IN_INSPECTORS.has(v)) return `insp-${slug(v)}`;
  return `insp-custom-${customSlot('inspectors', v)}`;
}

/** Grade with its colour swatch (LSFO orange, HSFO blue, as on the tank columns). */
export function gradeWord(grade) {
  return grade ? h('span', { class: `grade-word grade-word-${slug(grade)}` }, grade) : null;
}

/**
 * Which blanks on a movement are still to be filled in (shown yellow, like an open cell in the sheet).
 * Display only: mirrors the stage checklist, changes nothing.
 */
export function openFields(m, today) {
  const pre = PRE_GAUGE.includes(m.stage);
  const transport = (m.transport || '').trim().toUpperCase();
  return {
    transport: pre && needsTransport(m.movement_type) && (!transport || transport === 'TBN'),
    t4: pre && hasLocation(m, 'BOSTCO') && m.movement_type !== 'BOOKOUT' && !(m.t4_number || '').trim(),
    linkage: !!today && m.move_date <= today && !(m.linkage || '').trim(),
  };
}

/** Full title and division of risk, freight and insurance for a built-in Incoterm. */
export function incotermTip(code) {
  if (!code) return '';
  const info = state.meta?.incoterm_info?.[code];
  if (!info) return '';
  const mode = info.mode === 'sea' ? ' (sea & inland waterway)' : '';
  return `${code} — ${info.name}${mode}: ${info.rule}`;
}

const sw = (cls, text) => h('div', { class: 'ck-row' }, h('span', { class: `ck-sw ${cls}` }), h('span', {}, text));
const group = (title, ...rows) => h('div', { class: 'ck-group' }, h('div', { class: 'ck-title' }, title), rows);
// One chip per entry of a drop-down list, in its colour; entries added in Settings follow the built-in ones.
const fills = (prefix, list) => h('div', { class: 'ck-chips' }, state.meta[list].map((v) => {
  const cls = list === 'locations' ? `ck-fill ${locClass(v)}`
    : list === 'inspectors' ? `ck-fill ${inspClass(v)}`
    : isAdded(list, v) ? 'ck-fill added' : `ck-fill ${prefix}-${slug(v)}`;
  return h('span', {
    class: cls,
    title: list === 'incoterms' ? incotermTip(v) || null : null,
  }, v);
}));

/** The same key is used on the board and in the help dialog. */
export function colorKeyBody() {
  return h('div', { class: 'ck-body' },
    h('div', { class: 'ck-col' },
      group('Volumes and blanks',
        sw('open', 'Yellow — planned volume, or still to fill in (TBN, T4 #, linkage)'),
        sw('actual', 'Green — actual volume from the shore tank'),
        sw('linked', 'Orange linkage — linkage number is in')),
      group('Grade',
        sw('lsfo', 'Orange — LSFO tank or product (VLSFO sits with LSFO)'),
        sw('hsfo', 'Blue — HSFO tank or product')),
      group('Tank limits',
        sw('over', 'Red — over gross safe fill'),
        sw('under', 'Amber — under min circulation'),
        sw('monthend', 'Orange band — month-end gauge (Tank Projection)'))),
    h('div', { class: 'ck-col' },
      group('Movement type (Type and Transport cells)', fills('ty', 'movement_types')),
      group('Location', fills('loc', 'locations')),
      group('Incoterm', fills('inco', 'incoterms')),
      group('Inspector', fills('insp', 'inspectors')),
      group('Stage',
        h('div', { class: 'ck-chips' }, PRE_GAUGE.concat(['Gauged', 'Actualized']).map((s) => h('span', { class: `pill stage stage-${s}` }, stageName(s))))),
      group('Deal side',
        h('div', { class: 'ck-chips' }, h('span', { class: 'side side-BUY' }, 'BUY'), h('span', { class: 'side side-SELL' }, 'SELL'), h('span', { class: 'side side-INTERNAL' }, 'INT'))),
      group('Deal indicators (right of Movement)',
        h('div', { class: 'ck-chips' },
          h('span', { class: 'ind-tag platts-tag', title: 'Platts window deal' }, 'Platts'),
          h('span', { class: 'ind-tag platts-tag warn', title: 'Matching assay has not verified the cargo; this is not a confirmed breach' }, 'Platts · TSP unverified'),
          h('span', { class: 'ind-tag platts-tag fail', title: 'Upcoming Platts outbound deal marked to go out of an off-spec tank or barge' }, 'Platts !'),
          h('span', { class: 'ind-tag adj-tag', title: 'API gravity price slider' }, 'A'),
          h('span', { class: 'ind-tag adj-tag', title: 'Viscosity price slider' }, 'V'),
          h('span', { class: 'ind-tag adj-tag', title: 'Flash point price slider' }, 'F'))),
      h('div', { class: 'ck-note' }, 'Yellow, green, orange linkage, and the grade, type, location, incoterm and inspector colours follow the Excel schedule. Stage and deal side are Scylla\'s own. ',
        (state.meta.added?.locations?.length || state.meta.added?.inspectors?.length)
          ? 'Added locations and inspectors are each assigned a colour automatically. ' : null,
        ['movement_types', 'grades', 'incoterms', 'doc_types'].some((k) => state.meta.added?.[k]?.length)
          ? 'Other entries added in Settings are slate grey.' : null)));
}

/** "Colour key" button with a pop-up panel, for the bar above the schedule. */
export function colorKey() {
  const details = h('details', { class: 'ckey' },
    h('summary', { title: 'What the colours mean' },
      h('span', { class: 'ck-sw open' }), h('span', { class: 'ck-mini' }, 'planned'),
      h('span', { class: 'ck-sw actual' }), h('span', { class: 'ck-mini' }, 'actual'),
      h('span', { class: 'ck-more' }, 'Colour key ▾')),
    h('div', { class: 'ck-pop' }, colorKeyBody()));
  details.addEventListener('click', (e) => e.stopPropagation());
  if (location.hash === '#key') details.open = true; // deep link, like #help
  if (!colorKey.wired) {
    colorKey.wired = true;
    document.addEventListener('click', () => {
      for (const d of document.querySelectorAll('details.ckey[open]')) d.removeAttribute('open');
    });
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      for (const d of document.querySelectorAll('details.ckey[open]')) d.removeAttribute('open');
    });
  }
  return details;
}
