// Colour coding helpers. The colours themselves live in static/css/colors.css (one palette for every view);
// this module only hands out the class names and builds the "Colour key" pop-up.
import { h, sentenceCase } from './util.js';

const slug = (s) => String(s || '').trim().toUpperCase().replace(/[^A-Z0-9]+/g, '-');
const PRE_GAUGE = ['Booked', 'Planned', 'Nominated'];
const NEEDS_TRANSPORT = ['VESSEL', 'BARGE', 'RAIL'];

/** Movement type as a chip in the Excel schedule's colour for that type. */
export function typeChip(movementType, extraClass = '') {
  return h('span', { class: `mtype mtype-${slug(movementType)} ${extraClass}`.trim() }, sentenceCase(movementType));
}

/** Class that gives a location tag the Excel schedule's colour for that location. */
export function locClass(location) {
  return `loc-${slug(location)}`;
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
    transport: pre && NEEDS_TRANSPORT.includes(m.movement_type) && (!transport || transport === 'TBN'),
    t4: pre && m.location === 'BOSTCO' && m.movement_type !== 'BOOKOUT' && !(m.t4_number || '').trim(),
    linkage: !!today && m.move_date <= today && !(m.linkage || '').trim(),
  };
}

const sw = (cls, text) => h('div', { class: 'ck-row' }, h('span', { class: `ck-sw ${cls}` }), h('span', {}, text));
const group = (title, ...rows) => h('div', { class: 'ck-group' }, h('div', { class: 'ck-title' }, title), rows);

/** The same key is used on the board and in the help dialog. */
export function colorKeyBody() {
  return h('div', { class: 'ck-body' },
    h('div', { class: 'ck-col' },
      group('Volumes and blanks',
        sw('open', 'Yellow — planned volume, or still to fill in (TBN, T4 #, linkage)'),
        sw('actual', 'Green — actual volume from the shore tank')),
      group('Grade',
        sw('lsfo', 'Orange — LSFO tank or product (VLSFO sits with LSFO)'),
        sw('hsfo', 'Blue — HSFO tank or product')),
      group('Tank limits',
        sw('over', 'Red — over gross safe fill'),
        sw('under', 'Amber — under min circulation'),
        sw('monthend', 'Orange band — month-end gauge (Tank Projection)'))),
    h('div', { class: 'ck-col' },
      group('Movement type',
        h('div', { class: 'ck-chips' }, ['VESSEL', 'BARGE', 'RAIL', 'TANK TRANSFER', 'BOOKOUT'].map((t) => typeChip(t)))),
      group('Location',
        h('div', { class: 'ck-chips' }, ['BOSTCO', 'HOFTI', 'MT AIRY', 'ROCKY POINT', 'FREEPORT', 'BOOKOUT'].map((l) => h('span', { class: `tag ${locClass(l)}` }, l))),
        h('div', { class: 'ck-note' }, 'BOSTCO is the default and is not tagged on the board.')),
      group('Stage',
        h('div', { class: 'ck-chips' }, PRE_GAUGE.concat(['Gauged', 'Actualized']).map((s) => h('span', { class: `pill stage stage-${s}` }, s)))),
      group('Deal side',
        h('div', { class: 'ck-chips' }, h('span', { class: 'side side-BUY' }, 'BUY'), h('span', { class: 'side side-SELL' }, 'SELL'), h('span', { class: 'side side-INTERNAL' }, 'INT'))),
      h('div', { class: 'ck-note' }, 'Yellow, green, the grade colours and the type and location colours are the ones the Excel schedule uses.')));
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
