// The Adjustments tab: unit conversion by API gravity, and the API and viscosity price adjustments.
// A calculator: what is typed stays in this window until HELM is closed. Nothing is saved or sent to HELM.
import { h, setChildren, parseNumber, options } from './util.js';
import {
  API_MIN, API_MAX, sgFromApi, apiFromSg, lbPerGal, bblPerMt, convertQty, apiAdjustment,
  startingSlider, sliderProblem, viscAdjustment,
} from './convert.js';

const root = () => document.getElementById('view-adjust');

const nf = (max, min = max) => new Intl.NumberFormat('en-US', { minimumFractionDigits: min, maximumFractionDigits: max });
const f2 = nf(2);
const f4 = nf(4);
const f6 = nf(6);
const upTo2 = nf(2, 0);
const upTo4 = nf(4, 0);
const sign = (v) => (v > 0 ? '+' : v < 0 ? '−' : '');
const money = (v) => `${v < 0 ? '−' : ''}$${f2.format(Math.abs(v))}`;
const moneySigned = (v) => `${sign(v)}$${f2.format(Math.abs(v))}`;
const price = (v) => `${v < 0 ? '−' : ''}$${f4.format(Math.abs(v))}`;
const priceSigned = (v) => `${sign(v)}$${f4.format(Math.abs(v))}`;

const read = (text) => parseNumber(text); // null when blank, NaN when not a number
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);

// ---------------------------------------------------------------- building blocks

/** A number box bound to store[key]. `name` is how the box is found again (data-adj). */
function box(store, key, name, changed, attrs = {}) {
  const el = h('input', { class: 'num', inputmode: 'decimal', autocomplete: 'off', value: store[key], dataset: { adj: name }, ...attrs });
  el.addEventListener('input', () => {
    store[key] = el.value;
    el.classList.toggle('bad', Number.isNaN(read(el.value)));
    changed(el);
  });
  return el;
}

const row = (label, ...controls) => h('div', { class: 'adj-row' }, h('label', {}, label), h('div', { class: 'adj-in' }, controls));
const line = (label, value, name, cls = '') => h('div', { class: `adj-line ${cls}`, dataset: { out: name } }, h('span', {}, label), h('b', {}, value));
const note = (text, cls = '') => h('div', { class: `adj-note ${cls}` }, text);

/** An API box and an SG box for one gravity. Typing the API fills the SG from the table. A typed SG is used as
 *  it is; with `twoWay` the API is filled from it too. */
function gravityBoxes(store, prefix, name, changed, twoWay) {
  const keys = { api: `${prefix}Api`, sg: `${prefix}Sg`, src: `${prefix}Src` };
  const api = box(store, keys.api, `${name}.api`, () => {
    const v = read(store[keys.api]);
    store[keys.src] = 'api';
    store[keys.sg] = isNum(v) && v > -131.5 ? sgFromApi(v).toFixed(6) : '';
    sg.value = store[keys.sg];
    sg.classList.remove('bad');
    changed();
  }, { placeholder: '°API', title: 'API gravity. The SG beside it is filled in from the conversion table.' });
  const sg = box(store, keys.sg, `${name}.sg`, () => {
    const v = read(store[keys.sg]);
    store[keys.src] = 'sg';
    if (twoWay) {
      store[keys.api] = isNum(v) && v > 0 ? String(Number(apiFromSg(v).toFixed(2))) : '';
      api.value = store[keys.api];
      api.classList.remove('bad');
    }
    changed();
  }, { placeholder: 'SG', title: 'Specific gravity 60/60 °F. Filled in from the API; type over it to use another figure.' });
  return [api, sg];
}

/** The gravity a pair of boxes stands for, at full precision: { sg, api, typedSg }, or null. */
function gravity(store, prefix) {
  const api = read(store[`${prefix}Api`]);
  if (store[`${prefix}Src`] === 'sg') {
    const sg = read(store[`${prefix}Sg`]);
    return isNum(sg) && sg > 0 ? { sg, api: isNum(api) ? api : apiFromSg(sg), typedSg: true } : null;
  }
  return isNum(api) && api > -131.5 ? { sg: sgFromApi(api), api } : null;
}

const outsideTable = (api) => (api < API_MIN - 1e-9 || api > API_MAX + 1e-9
  ? note(`${upTo2.format(api)} °API is outside the conversion table (${API_MIN} to ${API_MAX}); the same formula is used.`, 'warn') : null);

// ---------------------------------------------------------------- converter

const conv = { gApi: '', gSg: '', gSrc: 'api', qty: '', unit: 'MT' };

function converterPanel() {
  const out = h('div', { class: 'adj-out' });
  const update = () => {
    const g = gravity(conv, 'g');
    if (!g) { setChildren(out, note('Type an API gravity or a specific gravity.')); return; }
    const qty = read(conv.qty);
    const q = isNum(qty) ? convertQty(qty, conv.unit, g.sg) : null;
    setChildren(out,
      line('API gravity', upTo2.format(g.api), 'conv.api'),
      line('Specific gravity 60/60 °F', f6.format(g.sg), 'conv.sg'),
      line('Pounds per gallon', f4.format(lbPerGal(g.sg)), 'conv.lbgal'),
      line('Barrels per metric ton', f4.format(bblPerMt(g.sg)), 'conv.bblmt'),
      q ? [
        line('Barrels', upTo2.format(q.bbl), 'conv.bbl', 'total'),
        line('Metric tons', upTo2.format(q.mt), 'conv.mt', 'total'),
      ] : note('Add a quantity to convert it.'),
      outsideTable(g.api));
  };
  const unit = h('select', { dataset: { adj: 'conv.unit' }, title: 'The unit the quantity is in' },
    options([['MT', 'mt'], ['BBL', 'bbl'], ['KB', 'kb']], conv.unit));
  unit.addEventListener('change', () => { conv.unit = unit.value; update(); });
  refreshFns.push(update);
  update();
  return h('div', { class: 'panel adj-panel' },
    h('h3', {}, 'Convert by API', h('span', { class: 'small muted' }, 'the API conversion table, at any gravity')),
    h('div', { class: 'adj-body' },
      row('API gravity / SG', gravityBoxes(conv, 'g', 'conv', update, true)),
      row('Quantity', box(conv, 'qty', 'conv.qty', update, { placeholder: 'e.g. 7,000' }), unit),
      out));
}

// ---------------------------------------------------------------- API adjustment

const grav = { average: '', premium: '', qty: '', cApi: '', cSg: '', cSrc: 'api', aApi: '', aSg: '', aSrc: 'api' };

function typedSgNote(g, which) {
  if (!g?.typedSg || !isNum(g.api)) return null;
  const table = sgFromApi(g.api);
  return Math.abs(table - g.sg) > 5e-7
    ? note(`${which} SG ${upTo4.format(g.sg)} was typed in; the table gives ${f4.format(table)} at ${upTo2.format(g.api)} °API.`, 'warn') : null;
}

function apiPanel() {
  const out = h('div', { class: 'adj-out' });
  const update = () => {
    const average = read(grav.average);
    const premium = read(grav.premium) ?? 0;
    const qty = read(grav.qty);
    const contract = gravity(grav, 'c');
    const actual = gravity(grav, 'a');
    if (![average, premium, qty].every(isNum) || !contract || !actual) {
      setChildren(out, note('Type the average price, the quantity, and the contract and actual API.'));
      return;
    }
    const r = apiAdjustment({ price: average + premium, qty, contractSg: contract.sg, actualSg: actual.sg });
    setChildren(out,
      line('Average + premium', price(average + premium), 'api.price'),
      line('Before adjustment', money(r.before), 'api.before'),
      line('Multiple (actual SG ÷ contract SG)', f6.format(r.multiple), 'api.multiple'),
      line('Adjusted price', price(r.adjusted), 'api.adjusted'),
      line('Adjusted difference', price(r.difference), 'api.difference'),
      line('Total settlement', money(r.total), 'api.total', 'total'),
      line('Adjustment', moneySigned(r.total - r.before), 'api.change'),
      typedSgNote(contract, 'Contract'), typedSgNote(actual, 'Actual'),
      outsideTable(contract.api), outsideTable(actual.api));
  };
  refreshFns.push(update);
  update();
  return h('div', { class: 'panel adj-panel' },
    h('h3', {}, 'API adjustment', h('span', { class: 'small muted' }, 'the price moves with actual SG over contract SG')),
    h('div', { class: 'adj-body' },
      row('Average $/bbl', box(grav, 'average', 'api.average', update)),
      row('Premium $/bbl', box(grav, 'premium', 'api.premium', update, { placeholder: '0', title: 'A discount is a minus figure' })),
      row('Quantity bbl', box(grav, 'qty', 'api.qty', update)),
      row('Contract API / SG', gravityBoxes(grav, 'c', 'api.contract', update, false)),
      row('Actual API / SG', gravityBoxes(grav, 'a', 'api.actual', update, false)),
      note('Take the actual API from the final inspection figures.'),
      out));
}

// ---------------------------------------------------------------- viscosity adjustment

const asText = (slider) => ({
  base: String(slider.base),
  below: slider.below.map((b) => ({ to: b.to == null ? '' : String(b.to), rate: String(b.rate) })),
  above: slider.above.map((b) => ({ to: b.to == null ? '' : String(b.to), rate: String(b.rate) })),
});
const visc = { average: '', premium: '', qty: '', actual: '', ...asText(startingSlider()) };

/** The slider as typed: numbers, with a blank `to` (and always the last band's) meaning "and beyond". */
function typedSlider() {
  const bands = (list) => list.map((b, i) => ({ to: i === list.length - 1 ? null : read(b.to), rate: read(b.rate) }));
  return { base: read(visc.base), below: bands(visc.below), above: bands(visc.above) };
}

function viscPanel() {
  const out = h('div', { class: 'adj-out' });
  const bandsEl = h('div', { class: 'adj-bands' });

  const update = () => {
    const slider = typedSlider();
    // each band starts where the one before it ends; after a band with no end, the rest are not used
    for (const side of ['below', 'above']) {
      let from = slider.base;
      let ended = false;
      slider[side].forEach((b, i) => {
        const el = bandsEl.querySelector(`[data-from="${side}.${i}"]`);
        if (el) el.textContent = ended ? 'not used' : isNum(from) ? `${side === 'below' ? 'under' : 'over'} ${upTo4.format(from)}` : '';
        from = b.to;
        ended = ended || b.to == null;
      });
    }
    const average = read(visc.average);
    const premium = read(visc.premium) ?? 0;
    const qty = read(visc.qty);
    const actual = read(visc.actual);
    if (![average, premium, qty, actual].every(isNum)) {
      setChildren(out, note('Type the average price, the quantity and the actual viscosity.'));
      return;
    }
    // only the side of the slider the actual viscosity falls on has to make sense
    const side = actual < slider.base ? slider.below : actual > slider.base ? slider.above : [];
    const used = side.slice(0, side.findIndex((b) => b.to == null) + 1);
    const numbers = [slider.base, ...used.flatMap((b) => [b.to ?? 0, b.rate])];
    const problem = numbers.some((v) => !isNum(v)) ? 'A figure in the slider is not a number' : sliderProblem(slider, actual);
    if (problem) { setChildren(out, note(problem, 'warn')); return; }
    const r = viscAdjustment({ price: average + premium, qty, actual, slider });
    if (!isNum(r.perBbl)) { setChildren(out, note('The slider has no band for that viscosity.', 'warn')); return; }
    setChildren(out,
      line('Contract − actual', `${sign(r.difference)}${upTo4.format(Math.abs(r.difference))} cSt`, 'visc.difference'),
      r.parts.map((p) => h('div', { class: 'adj-part' },
        `${upTo4.format(p.from)} to ${upTo4.format(p.to)} cSt: ${upTo4.format(p.cst)} × ${upTo4.format(p.rate)} = ${priceSigned(p.amount)}`)),
      line('Slider, per bbl', priceSigned(r.perBbl), 'visc.perbbl'),
      line('Average + premium', price(average + premium), 'visc.price'),
      line('Adjusted price', price(r.adjusted), 'visc.adjusted'),
      line('Before adjustment', money(r.before), 'visc.before'),
      line('Total settlement', money(r.total), 'visc.total', 'total'),
      line('Adjustment', moneySigned(r.total - r.before), 'visc.change'));
  };

  const bandRows = (side, label) => {
    const list = visc[side];
    return h('div', { class: 'adj-side' },
      h('div', { class: 'col-title' }, label),
      list.map((b, i) => {
        const last = i === list.length - 1;
        return h('div', { class: 'adj-band' },
          h('span', { class: 'from', dataset: { from: `${side}.${i}` } }),
          last ? h('span', { class: 'to muted' }, 'and beyond')
            : h('span', { class: 'to' }, 'to ', box(b, 'to', `visc.${side}.${i}.to`, update, { title: 'Where this band ends, in cSt. Left empty, the band runs on and the ones after it are not used.' })),
          box(b, 'rate', `visc.${side}.${i}.rate`, update, { title: '$ per barrel for each cSt inside this band' }));
      }));
  };
  const drawBands = () => setChildren(bandsEl,
    bandRows('below', 'Below the contract viscosity: added, $/bbl per cSt'),
    bandRows('above', 'Above it: deducted, $/bbl per cSt'));

  const base = box(visc, 'base', 'visc.base', update, { title: 'The contract viscosity the slider is measured from' });
  const reset = h('button', {
    class: 'btn xs', title: 'Put the contract viscosity, the bands and the rates back to the starting slider',
    onclick: () => { Object.assign(visc, asText(startingSlider())); base.value = visc.base; base.classList.remove('bad'); drawBands(); update(); },
  }, 'Reset slider');
  drawBands();
  refreshFns.push(update);
  update();
  return h('div', { class: 'panel adj-panel' },
    h('h3', {}, 'Viscosity adjustment', h('span', { class: 'small muted' }, 'a slider on average + premium, at the exact reading')),
    h('div', { class: 'adj-body' },
      row('Average $/bbl', box(visc, 'average', 'visc.average', update)),
      row('Premium $/bbl', box(visc, 'premium', 'visc.premium', update, { placeholder: '0', title: 'A discount is a minus figure' })),
      row('Quantity bbl', box(visc, 'qty', 'visc.qty', update)),
      row('Actual viscosity cSt', box(visc, 'actual', 'visc.actual', update)),
      row('Contract viscosity cSt', base, reset),
      bandsEl,
      note('Change the contract viscosity, the bands or the rates to the deal\'s own. For one flat rate, empty the first "to" box.'),
      out));
}

// ---------------------------------------------------------------- the tab

let refreshFns = [];
let bannerEl = null;

function setBoxValue(name, val) {
  const el = root()?.querySelector(`[data-adj="${name}"]`);
  if (el) {
    el.value = val;
    el.classList.remove('bad');
  }
}

/** Pre-populate the converter, API adjustment and viscosity adjustment calculators from a cargo COA / deal leg. */
export function applyToAdjust(detail = {}) {
  const { api, sg, visc: viscVal, qtyBbl, qty, unit, label } = detail || {};
  const hasApi = typeof api === 'number' && Number.isFinite(api);
  const hasSg = typeof sg === 'number' && Number.isFinite(sg) && sg > 0;
  const hasVisc = typeof viscVal === 'number' && Number.isFinite(viscVal);
  const hasQtyBbl = typeof qtyBbl === 'number' && Number.isFinite(qtyBbl) && qtyBbl > 0;
  const hasQty = typeof qty === 'number' && Number.isFinite(qty) && qty > 0;

  if (hasApi || hasSg) {
    if (hasApi) {
      conv.gApi = String(api);
      conv.gSrc = 'api';
      conv.gSg = hasSg ? sg.toFixed(4) : sgFromApi(api).toFixed(6);
      grav.aApi = String(api);
      grav.aSrc = 'api';
      grav.aSg = hasSg ? sg.toFixed(4) : sgFromApi(api).toFixed(6);
    } else {
      conv.gSg = sg.toFixed(4);
      conv.gSrc = 'sg';
      conv.gApi = String(Number(apiFromSg(sg).toFixed(2)));
      grav.aSg = sg.toFixed(4);
      grav.aSrc = 'sg';
      grav.aApi = String(Number(apiFromSg(sg).toFixed(2)));
    }
    setBoxValue('conv.api', conv.gApi);
    setBoxValue('conv.sg', conv.gSg);
    setBoxValue('api.actual.api', grav.aApi);
    setBoxValue('api.actual.sg', grav.aSg);
  }

  if (hasQty && unit && ['MT', 'BBL', 'KB'].includes(unit)) {
    conv.qty = String(qty);
    conv.unit = unit;
    setBoxValue('conv.qty', conv.qty);
    setBoxValue('conv.unit', conv.unit);
  } else if (hasQtyBbl) {
    conv.qty = String(Math.round(qtyBbl * 100) / 100);
    conv.unit = 'BBL';
    setBoxValue('conv.qty', conv.qty);
    setBoxValue('conv.unit', conv.unit);
  }

  if (hasQtyBbl) {
    const qStr = String(Math.round(qtyBbl * 100) / 100);
    grav.qty = qStr;
    visc.qty = qStr;
    setBoxValue('api.qty', qStr);
    setBoxValue('visc.qty', qStr);
  }

  if (hasVisc) {
    visc.actual = String(viscVal);
    setBoxValue('visc.actual', visc.actual);
  }

  refreshFns.forEach((fn) => fn());

  if (bannerEl && label) {
    const bits = [];
    if (hasApi) bits.push(`API ${upTo2.format(api)}°`);
    if (hasSg) bits.push(`SG ${f4.format(sg)}`);
    if (hasVisc) bits.push(`Visc ${upTo2.format(viscVal)} cSt`);
    if (hasQtyBbl) bits.push(`${upTo2.format(qtyBbl)} bbl`);
    bannerEl.classList.remove('hidden');
    setChildren(bannerEl,
      h('span', {}, 'Loaded from ', h('b', {}, label), bits.length ? ` (${bits.join(' · ')})` : '',
        ' — enter price / contract terms below to work out the settlement.'),
      h('button', { class: 'btn xs', onclick: () => bannerEl.classList.add('hidden') }, 'Dismiss'));
  }
}

export function initAdjust() {
  refreshFns = [];
  bannerEl = h('div', { class: 'adj-banner hidden' });
  const cPanel = converterPanel();
  const aPanel = apiPanel();
  const vPanel = viscPanel();
  root().append(
    bannerEl,
    h('div', { class: 'adj-layout' }, cPanel, aPanel, vPanel),
    h('div', { class: 'adj-foot small muted' }, 'A calculator: nothing typed here is saved, backed up or shared. To mark a deal as having a slider, tick ',
      h('b', {}, 'API slider'), ', ', h('b', {}, 'Viscosity slider'), ' or ', h('b', {}, 'Flash slider'), ' on its deal leg.'));
}
