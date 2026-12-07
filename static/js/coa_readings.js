// Shared by tank and cargo certificate review. The visible result is always the
// reported string (including a bound, Pending or ND), never a fabricated number.
import { h } from './util.js';

const fields = [
  ['reported_label', 'Reported label', 120], ['method', 'Lab method', 100],
  ['procedure', 'Procedure', 100], ['sample_id', 'Sample ID', 100], ['coa_revision', 'COA revision', 60],
  ['replicate_id', 'Replicate ID', 100],
];
const viscTraceFields = ['visc_basis', 'coverage_volume_pct', 'visc_note', 'viscosity_sources', 'visc_trace_for'];
const isViscosity = key => ['visc', 'visc40', 'visc50', 'visc100'].includes(key);

function viscosityNotes(s) {
  const basis = { vol: 'volume-weighted Refutas', mass: 'mass-weighted D7152', linear: 'linear volume' }[s.visc_basis];
  return [basis && `Viscosity basis: ${basis}`,
    'coverage_volume_pct' in s && `Volume coverage: ${s.coverage_volume_pct == null ? 'unknown' : `${s.coverage_volume_pct}%`}`,
    s.visc_note].filter(Boolean).join(' · ');
}

function viscResult(v) {
  const raw = String(v ?? '').trim();
  const m = /^(<=|>=|[<>≤≥=])?\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[-+]?\d+)?)$/i.exec(raw.replaceAll(',', ''));
  if (!m || !Number.isFinite(Number(m[2]))) return raw;
  return `${({ '<=': '≤', '>=': '≥', '=': '' })[m[1]] ?? m[1] ?? ''}${Number(m[2])}`;
}

function viscosityInputs(s) {
  if (!Array.isArray(s.viscosity_sources)) return null;
  return h('ul', {}, s.viscosity_sources.map(src => {
    const readings = (src.source_temps_c || []).map((t, i) => `${src.source_values_cst?.[i] ?? '—'} cSt @ ${t}°C`);
    return h('li', {}, [src.source, src.method, src.evidence, ...readings,
      src.walther_slope == null ? null : `B=${src.walther_slope}`].filter(Boolean).join(' · '));
  }));
}

export function readingIdentity(s) {
  const norm = (v) => String(v ?? '').trim().toLowerCase().replace(/\s+/g, '');
  const k = (s.key || s.label || '').trim().toLowerCase();
  return JSON.stringify([k, norm(s.method), norm(s.procedure), String(s.sample_id ?? '').trim(), String(s.replicate_id ?? '').trim()]);
}

function compareRevisions(a, b) {
  const parse = v => /^([rv]?)(\d+(?:\.\d+)*)([a-z]?)$/i.exec(v);
  const x = parse(a), y = parse(b);
  if (x && y) {
    const ax = x[2].split('.').map(Number), ay = y[2].split('.').map(Number);
    for (let i = 0; i < Math.max(ax.length, ay.length); ++i) {
      const n = (ax[i] || 0) - (ay[i] || 0);
      if (n) return n;
    }
    return x[3].toUpperCase().localeCompare(y[3].toUpperCase());
  }
  return /^[a-z]$/i.test(a) && /^[a-z]$/i.test(b) ? a.toUpperCase().localeCompare(b.toUpperCase()) : null;
}

export function mergeReadings(existing, incoming) {
  const rows = [...existing];
  const indices = new Map(rows.map((s, i) => [readingIdentity(s), i]));
  for (const s of incoming) {
    const id = readingIdentity(s);
    if (!indices.has(id)) {
      indices.set(id, rows.length);
      rows.push(s);
      continue;
    }
    const i = indices.get(id);
    const old = rows[i];
    if (old.user_override || compareRevisions(old.coa_revision, s.coa_revision) > 0) continue;
    rows[i] = s;
  }
  return rows;
}

export function fileReadings(specs, documentId) {
  return (specs || []).map(s => ({ ...s, ...(documentId ? { source_document_id: s.source_document_id ?? documentId } : {}) }));
}

// Never infer a revision chain from a tank or a date alone. Fold older, explicitly
// ordered revisions of the same lab sample, retaining each row's own document.
export function earlierTankReadings(history, tank, lab, incoming) {
  const labName = lab.trim().toLowerCase();
  if (!tank || !labName) return [];
  const revisions = new Map(incoming.filter(s => s.sample_id && s.coa_revision)
    .map(s => [s.sample_id, s.coa_revision]));
  const prior = history.filter(c => c.tank_id === tank && c.lab?.trim().toLowerCase() === labName)
    .flatMap(c => fileReadings(c.specs, c.document_id)).filter(s => revisions.has(s.sample_id)
      && compareRevisions(s.coa_revision, revisions.get(s.sample_id)) < 0)
    .sort((a, b) => compareRevisions(a.coa_revision, b.coa_revision) || 0);
  return mergeReadings([], prior);
}

export function readingNotes(s) {
  return [...fields.filter(([f]) => s[f]).map(([f, label]) => `${label}: ${s[f]}`),
    ...(s.evidence ? [`Evidence: ${s.evidence}`] : []),
    ...(s.coverage_mass_pct != null ? [`Mass coverage: ${s.coverage_mass_pct}%`] : []),
    ...(isViscosity(s.key) && viscosityNotes(s) ? [viscosityNotes(s)] : []),
    ...(s.user_override ? ['User override'] : [])].join(' · ');
}

export function readingRow(s, byLabel, isTemp, parseTemp, remove, openSource) {
  const name = h('input', { type: 'text', value: s.label || '', maxlength: 60, list: 'coa-spec-names', placeholder: 'Spec' });
  const value = h('input', { type: 'text', class: 'num', value: s.value ?? '', maxlength: 40, placeholder: 'result / Pending / ND' });
  const unit = h('input', { type: 'text', value: s.unit ?? '', maxlength: 20 });
  const temp = h('div', { class: 'coa-temp-preview hidden' });
  const keep = h('input', { type: 'checkbox', checked: Boolean(s.user_override) });
  const inputs = {};
  const details = h('details', { class: 'coa-reading-details' },
    h('summary', { title: readingNotes(s) || 'Review or enter the lab’s original wording and sample identifiers' },
      ['method', 'sample_id', 'coa_revision'].map((k) => s[k]).filter(Boolean).join(' · ') || 'Reading details'),
    fields.map(([field, label, max]) => {
      inputs[field] = h('input', { type: 'text', maxlength: max, value: s[field] ?? '' });
      return h('label', {}, label, inputs[field]);
    }),
    h('label', {}, keep, ' Keep this reading on file re-read'),
    openSource && s.source_document_id ? h('button', { type: 'button', class: 'linkbtn',
      onclick: () => openSource(s.source_document_id) }, `Open source document #${s.source_document_id}`) : null,
    isViscosity(s.key) && viscosityNotes(s) ? h('small', {}, viscosityNotes(s)) : null,
    isViscosity(s.key) ? viscosityInputs(s) : null,
    s.evidence || s.coverage_mass_pct != null ? h('small', {}, [s.evidence,
      s.coverage_mass_pct != null ? `${s.coverage_mass_pct}% mass coverage` : ''].filter(Boolean).join(' · ')) : null);
  const sync = () => {
    unit.placeholder = isTemp(name.value) ? '°F or °C' : 'unit';
    const tp = parseTemp(value.value, unit.value);
    temp.textContent = tp ? `= ${tp.altText}` : '';
    temp.classList.toggle('hidden', !tp);
  };
  const aliases = { mcr: 'carbon residue', ccr: 'carbon residue', 'al+si': 'aluminium + silicon',
    v: 'vanadium', ni: 'nickel', na: 'sodium', fe: 'iron' };
  const known = () => {
    const low = name.value.trim().toLowerCase();
    return byLabel.get(low) || byLabel.get(aliases[low]) || [...byLabel.values()].find(c => c.key === low);
  };
  name.addEventListener('change', () => { if (!unit.value && known()) unit.value = known().unit; sync(); });
  for (const inp of [name, value, unit, ...Object.values(inputs)]) {
    inp.addEventListener('input', () => { keep.checked = true; sync(); });
  }
  sync();
  const row = {
    name,
    read: () => {
      const label = name.value.trim();
      const reading = { ...s, label, value: value.value.trim(), unit: unit.value.trim() };
      if (!s.key || label !== s.label) reading.key = known()?.key;
      if (reading.value !== String(s.value ?? '')) {
        delete reading.status;
        delete reading.qualifier; // derived from the edited value, not the previous result
      }
      for (const [field] of fields) {
        if (inputs[field].value.trim()) reading[field] = inputs[field].value.trim();
        else delete reading[field];
      }
      if (isViscosity(s.key) && (viscTraceFields.some(f => f in s) || ['predicted', 'estimated'].includes(s.evidence))
        && (viscResult(reading.value) !== viscResult(s.value) || reading.unit.toLowerCase() !== (s.unit ?? '').toLowerCase()
          || reading.key !== s.key || (reading.reported_label ?? '').toLowerCase() !== (s.reported_label ?? '').toLowerCase())) {
        for (const f of viscTraceFields) delete reading[f];
        reading.evidence = 'assumed';
        reading._override = true;
        if (isViscosity(reading.key)) reading.coverage_volume_pct = 0;
        if ('coverage_mass_pct' in reading) reading.coverage_mass_pct = 0;
      }
      if (keep.checked) reading.user_override = true;
      else delete reading.user_override;
      return reading;
    },
    tr: h('tr', {}, h('td', {}, name, details), h('td', {}, value), h('td', {}, unit, temp),
      h('td', {}, h('button', { type: 'button', class: 'btn xs', title: 'Remove this row', onclick: () => remove(row) }, '×'))),
  };
  return row;
}
