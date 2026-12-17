import { h, setChildren, options, fmtNum, parseNumber, toast } from './util.js';
import { openModal } from './modals.js';
import { openCustomLimitsDialog, openEditStreamSpecsModal } from './charybdis_modals.js';
import { renderBulletGauge } from './charybdis_visuals.js';
import { assay, cash, grades, handoff, parcel, pct, pricing, quantity, tank, transfers } from './charybdis_staged_plan.js';

export const btn = (text, onclick, cls = '', extra = {}) =>
  h('button', { type: 'button', class: `btn ${cls}`, onclick, ...extra }, text);
export const sub = text => h('small', { class: 'sp-sub' }, text);
export const pill = (text, tone = '') => h('span', { class: `pill ${tone}` }, text);
export const risk = level => pill(`Compatibility: ${level || 'unassessed'}`,
  ({ high: 'danger', low: 'ok', watch: 'warn' })[level]);
export const table = (headers, rows, cls = '', foot = null) =>
  h('div', { class: 'sp-scroll' }, h('table', { class: `sp-table ${cls}` },
    h('thead', {}, h('tr', {}, headers.map(text => h('th', { scope: 'col' }, text)))),
    h('tbody', {}, rows), foot));
export const tr = (...values) => h('tr', {}, values.map(v => h('td', {}, v)));

function field(label, control) {
  return h('label', { class: 'sp-field' }, label, control);
}
const grid = (...fields) => h('div', { class: 'sp-fields' }, fields);
const check = (text, checked, change) => h('label', { class: 'sp-check' },
  h('input', { type: 'checkbox', checked, onchange: e => change(e.target.checked) }), text);
const select = (label, values, value, change) => field(label, h('select', {
  onchange: e => change(e.target.value),
}, options(values, value)));

// Modal edits, including nested assay and limit dialogs, are transactional until Update.
function fields(obj) {
  const name = (label, key) => field(label, h('input', {
    value: obj[key] || '', maxlength: 80, required: true, oninput: e => { obj[key] = e.target.value.trim(); },
  }));
  const number = (label, key, placeholder = '', nullable = true) => field(label, h('input', {
    type: 'text', inputmode: 'decimal', placeholder, value: obj[key] ?? '', required: !nullable,
    oninput: e => {
      const v = parseNumber(e.target.value);
      const ok = (v == null && nullable) || (Number.isFinite(v) && (v >= 0 || key.includes('cost') || key.includes('price')));
      e.target.setCustomValidity(ok ? '' : 'Enter a valid amount.');
      if (ok) obj[key] = v;
    },
  }));
  return { name, number };
}

function validate(body) {
  for (const input of body.querySelectorAll('input')) if (!input.reportValidity()) return false;
  return true;
}

export function editSettings(plan, onUpdate) {
  const draft = structuredClone(plan);
  const cfg = draft.model_config;
  const { name, number } = fields(draft);
  const note = h('div', { class: 'small muted' });
  const body = h('div', { class: 'sp-dialog' },
    grid(name('Plan name', 'name'), field('Load date', h('input', {
      type: 'date', required: true, value: draft.target_date, onchange: e => {
        draft.target_date = e.target.value;
        note.textContent = draft.target_date !== plan.target_date && plan.pools.some(p => p.live)
          ? 'Changing date reloads opening volumes, assays and limits for linked tanks. Your routes stay in place.' : '';
      },
    })), name('Location', 'location'),
    select('Keep in each tank', [['critical_heel', 'Critical heel'], ['min_circ', 'Minimum circulation']],
      cfg.drain_floor_mode, v => { cfg.drain_floor_mode = v; }),
    select('Viscosity calculation', [['vol', 'Refutas · volume'], ['mass', 'D7152 · mass'], ['linear', 'Linear · volume']],
      cfg.visc_basis, v => { cfg.visc_basis = v; }),
    number('Optimizer headroom (%)', 'headroom_pct', '0–25', false)),
    check('Penalize high compatibility risk in tanks', draft.avoid_high_compat_risk, v => { draft.avoid_high_compat_risk = v; }),
    note);
  openModal({ title: 'Plan settings', body, actions: [{ label: 'Cancel' }, {
    label: 'Update plan', primary: true, run: async () => {
      if (!validate(body)) return true;
      if (!draft.name || !draft.location) throw Error('Set a plan name and location.');
      if (draft.headroom_pct > 25) throw Error('Headroom cannot exceed 25%.');
      await onUpdate(draft);
    },
  }] });
}

export function chooseTanks(ctx, plan, onAdd) {
  const existing = new Set(plan.pools.map(p => p.tank_id));
  const selected = new Set();
  const available = (ctx.tanks || []).filter(t => !existing.has(t.id));
  const rows = available.map(t => tr(check(`Tank ${t.id}`, false, on => on ? selected.add(t) : selected.delete(t)),
    t.grade || '—', quantity(t.projected_bbl), quantity(t.gross_safe_fill), quantity(t.critical_heel),
    assay(t.coa?.specs, 'sulfur') ?? '—', assay(t.coa?.specs, 'visc50') ?? '—'));
  openModal({
    title: `Add shore tanks · ${plan.target_date}`, wide: true,
    body: h('div', { class: 'sp-dialog' }, sub('Projected opening stock and latest assays. Check the opening quantities before optimizing.'),
      rows.length ? table(['Tank', 'Grade', 'Opening bbl', 'Safe fill', 'Heel', 'S wt%', 'V50 cSt'], rows)
        : 'No additional tanks available. You can add a custom tank instead.'),
    actions: [{ label: 'Cancel' }, { label: 'Add selected', primary: true, run: () => {
      if (!selected.size) throw Error('Choose one or more tanks.');
      if (selected.size + existing.size > 8) throw Error('Choose up to eight tanks total.');
      onAdd(Array.from(selected, tank));
    } }],
  });
}

function profilesFor(ctx) {
  const profiles = new Map(Object.entries(grades).map(([k, [label]]) => [k, label]));
  for (const item of ctx.profiles || []) profiles.set(item.code, item.short_name || item.name || item.code);
  return [...profiles];
}

export function chooseOutgoing(ctx, plan, onAdd) {
  const used = new Set(plan.parcels.map(p => p.sale_id));
  const profiles = profilesFor(ctx);
  const sales = (ctx.allocatable_movements || []).flatMap(m => m.deals
    .filter(d => d.side === 'SELL' && !used.has(d.id))
    .map(d => ({ m, d })));
  const picked = new Set();
  const rows = sales.map(({ m, d }) => {
    const code = profiles.some(([k]) => k === d.platts_spec) ? d.platts_spec : '';
    const name = `${m.move_code} · ${d.counterparty || m.transport || d.grade || 'Sale'} · ${d.id}`;
    const choice = h('select', { 'aria-label': `${name} spec`, style: { maxWidth: '235px' } },
      options(profiles, code, { blank: true, blankLabel: 'Select spec…' }));
    const item = { d, name, choice };
    return tr([check(name, false, on => on ? picked.add(item) : picked.delete(item)),
      sub(`${m.move_date} · ${m.location}${m.is_potential ? ' · Potential' : ''}`)],
      d.grade || '—', quantity(d.contract_bbl), choice);
  });
  openModal({
    title: 'Outgoing parcels from scheduled sales', wide: true,
    body: h('div', { class: 'sp-dialog' },
      sub('Copies each sale’s target into this study. Check the spec and opening stock: projected balances can already include scheduled transfers.'),
      rows.length ? table(['Sale', 'Grade', 'Target bbl', 'Spec profile'], rows)
        : 'No other open sales. Use a grade or custom parcel instead.'),
    actions: [{ label: 'Cancel' }, { label: 'Add sales', primary: true, run: () => {
      if (!picked.size) throw Error('Select an outgoing sale.');
      if (plan.parcels.length + picked.size > 6) throw Error('Choose up to six outgoing parcels total.');
      onAdd(Array.from(picked, ({ d, name, choice }, i) => {
        if (!choice.value) throw Error(`Choose a spec for ${name}.`);
        const profile = choice.value;
        return { ...parcel(grades[profile] ? profile : 'CUSTOM', plan.parcels.length + i + 1, d.contract_bbl ?? null),
          sale_id: d.id, name, spec_profile: profile, target_grade: d.grade, custom_limits: {} };
      }));
    } }],
  });
}

function parcelFields(p, ctx) {
  const { name, number } = fields(p);
  const amounts = h('div');
  const limits = h('div');
  function renderAmounts() {
    setChildren(amounts, p.volume_mode === 'range' ? grid(number('Minimum bbl', 'min_total_bbl'), number('Maximum bbl', 'max_total_bbl'))
      : p.volume_mode === 'exact' ? grid(number('Target bbl', 'target_total_bbl', 'e.g. 25k', false))
        : sub('The optimizer chooses the parcel volume.'));
  }
  function renderLimits() {
    const profile = ctx.profiles?.find(pr => pr.code === p.spec_profile);
    const s = h('input', {
      type: 'number', min: '0', step: 'any', value: p.custom_limits?.sulfur?.max ?? '',
      placeholder: profile?.envelope?.sulfur_max ?? 'Profile',
      oninput: e => {
        const custom = p.custom_limits ??= {};
        if (e.target.value !== '') custom.sulfur = { ...custom.sulfur, max: Number(e.target.value) };
        else if (custom.sulfur) {
          delete custom.sulfur.max;
          if (custom.sulfur.min == null) delete custom.sulfur;
        }
      },
    });
    setChildren(limits, grid(field('Max sulfur override (wt%)', s),
      btn('All contract limits…', () => openCustomLimitsDialog({ ctx, draft: p, onLimitsUpdated: renderLimits }))),
      sub(`Overrides: ${Object.keys(p.custom_limits || {}).join(', ') || 'none'}. Switching profiles clears overrides.`));
  }
  renderAmounts();
  renderLimits();
  return [
    grid(name('Parcel name', 'name'), select('Spec profile', profilesFor(ctx), p.spec_profile, v => {
      p.spec_profile = v;
      p.target_grade = grades[v]?.[1] ?? null;
      p.custom_limits = {};
      renderLimits();
    }), select('Volume', [['exact', 'Exact'], ['range', 'Range'], ['free', 'Free']], p.volume_mode, v => {
      p.volume_mode = v;
      renderAmounts();
    })),
    amounts, grid(number('Sell $/bbl', 'sell_price_per_bbl'), number('Delivery °F', 'delivery_temp_f')), limits,
  ];
}

function inventoryFields(draft, ctx, isTank) {
  const { name, number } = fields(draft);
  const specs = h('div', { class: 'sp-actions' });
  function refresh() {
    const values = isTank ? draft.opening_specs : draft.specs;
    setChildren(specs, btn(isTank ? 'Opening assay…' : 'Edit assay…', () => {
      const proxy = isTank ? { label: draft.label, specs: values, solvency_role: draft.opening_solvency_role } : draft;
      openEditStreamSpecsModal(proxy, { ctx, onSpecsUpdated: () => {
        if (isTank) {
          draft.opening_specs = proxy.specs;
          draft.opening_solvency_role = proxy.solvency_role;
        }
        refresh();
      } });
    }), sub(`S ${assay(values, 'sulfur') ?? '—'} wt% · V50 ${assay(values, 'visc50') ?? '—'} cSt · API ${assay(values, 'api') ?? '—'}`));
  }
  refresh();
  if (!isTank) return [
    grid(name('Supply name', 'label'), number('Available bbl', 'avail_bbl', '', false), number('Cost $/bbl', 'cost_per_bbl'),
      number('Minimum to use (bbl)', 'min_use_bbl')),
    check('Allow shore loop · send directly to outgoing parcels without a tank', draft.allow_bypass, v => { draft.allow_bypass = v; }),
    specs,
  ];
  return [
    grid(name('Tank name', 'label'), number('Opening bbl', 'opening_bbl', '', false), number('Opening cost $/bbl', 'opening_cost_per_bbl'),
      number('Safe fill (bbl)', 'gross_safe_fill', 'No cap'), number('Critical heel (bbl)', 'critical_heel', '', false),
      number('Min circulation (bbl)', 'min_circ', 'Use heel'), number('Minimum draw (bbl)', 'min_draw_bbl', '0'),
      number('Maximum draw (bbl)', 'max_draw_bbl', 'Drawable'), number('Transfer $/bbl', 'transfer_cost_per_bbl')), specs,
    draft.live && sub(`Linked to ${draft.tank_id}. Edits only affect this study.`),
  ];
}

export function editItem(ctx, kind, item, onUpdate, onRemove) {
  const draft = structuredClone(item);
  const label = { pools: 'tank', feeds: 'supply', parcels: 'parcel' }[kind];
  const body = h('div', { class: 'sp-dialog' }, kind === 'parcels' ? parcelFields(draft, ctx) : inventoryFields(draft, ctx, kind === 'pools'));
  openModal({
    title: `${onRemove ? 'Edit' : 'Add'} ${label}`, body, actions: [
      ...(onRemove ? [{ label: `Remove ${label}`, danger: true, run: onRemove }] : []),
      { label: 'Cancel' }, { label: onRemove ? `Update ${label}` : `Add ${label}`, primary: true, run: () => {
        if (!validate(body)) return true;
        if (!(draft.label || draft.name)) throw Error('Enter a name.');
        if (draft.gross_safe_fill != null && draft.opening_bbl > draft.gross_safe_fill) throw Error('Opening volume exceeds safe fill.');
        if (draft.min_use_bbl > draft.avail_bbl) throw Error('Minimum use exceeds supply.');
        if (draft.max_draw_bbl != null && draft.min_draw_bbl > draft.max_draw_bbl) throw Error('Minimum draw exceeds maximum.');
        if (draft.volume_mode === 'range' && draft.max_total_bbl != null && draft.min_total_bbl > draft.max_total_bbl) throw Error('Minimum exceeds maximum.');
        if (draft.volume_mode === 'exact' && !draft.target_total_bbl) throw Error('Enter a positive target.');
        if (draft.spec_profile === 'CUSTOM' && !Object.keys(draft.custom_limits || {}).length) throw Error('Set at least one contract limit.');
        onUpdate(draft);
      } },
    ],
  });
}

export function reviewParcel(plan, result, j, edit) {
  const p = result.parcels[j];
  const ev = p.prediction?.evaluation;
  const rank = { fail: 0, unverified: 1, warn: 2 };
  const rows = [...(ev?.rows || [])].sort((a, b) => (rank[a.status] ?? 3) - (rank[b.status] ?? 3));
  const sources = [...p.draws_from_pools_bbl.map((v, i) => [plan.pools[i].label, v]),
    ...p.bypass_from_feeds_bbl.map((v, i) => [`${plan.feeds[i].label} · shore loop`, v])].filter(([, v]) => v > 0);
  const prices = pricing(plan);
  openModal({
    title: p.name, wide: true, body: h('div', { class: 'sp-dialog' },
      h('div', { class: 'sp-actions' }, pill(p.spec_profile), risk(p.compatibility_risk),
        `${quantity(p.gross_bbl)} bbl gross · ${quantity(p.net_bbl)} net`,
        prices.costs && `Cost ${cash(p.avg_cost_per_bbl, 2)}/bbl`, prices.margin && `Margin ${cash(p.total_margin)}`),
      p.issues.map(m => h('div', { class: 'neg' }, m)),
      sources.length ? table(['Source', 'Draw bbl', 'Recipe'], sources.map(([label, value]) =>
        tr(label, quantity(value), `${fmtNum(100 * value / p.gross_bbl, 1)}%`))) : sub('No draws allocated.'),
      rows.length ? table(['Quality check', 'Prediction', 'Limit', 'Position', 'Result'], rows.map(r =>
        tr([r.label, r.note && sub(r.note)], r.reading || '—', r.limit || '—',
          h('div', { class: 'sp-gauge' }, renderBulletGauge(r)), pill(r.status, r.status === 'fail' ? 'danger' : r.status === 'ok' ? 'ok' : 'warn'))))
        : sub('No quality checks available.'),
      (ev?.alerts || []).map(a => sub(a.text)),
      sub('Model estimates only. Missing tests are not a contract pass.')),
    actions: [{ label: 'Close' }, ...(edit ? [{ label: 'Edit parcel', primary: true, run: edit }] : [])],
  });
}

export function compare(plan, res) {
  const direct = res.direct_benchmark;
  const cols = [res.desk, res.optimized, direct];
  const row = (label, getter) => tr(label, ...cols.map(d => d ? getter(d, d.summary || d) : '—'));
  const prices = pricing(plan);
  const changes = transfers(plan, res.optimized.flows).filter(x => x.before !== x.value);
  openModal({ title: 'Compare routes', wide: true, body: h('div', { class: 'sp-dialog' },
    table(['Portfolio', 'Current', 'Proposed', 'Direct only'], [
      row('Feasible', d => d.feasible ? 'Yes' : 'No'),
      row('Delivered bbl', (_, s) => quantity(s.parcel_gross_bbl)),
      row('Cost / bbl', (_, s) => prices.costs ? cash(s.avg_cost_per_bbl, 2) : '—'),
      row('Margin / bbl', (_, s) => prices.margin ? cash(s.margin_per_bbl, 2) : '—'),
      row('Total margin', (_, s) => prices.margin ? cash(s.total_margin) : '—'),
      row('Transfers', (_, s) => cash(s.total_transfer_cost)),
      row('Ending stock', (_, s) => quantity(s.total_ending_bbl)),
      ...plan.parcels.map((p, j) => row(p.name, d => {
        const pe = d.parcels?.[j];
        return pe ? [pe.feasible ? 'Feasible' : 'Check', ` · ${quantity(pe.gross_bbl)} bbl`,
          sub(`${pct(pe.headline.sulfur)} S · ${fmtNum(pe.headline.visc50, 1) || '—'} cSt`)] : '—';
      })),
    ], 'chy-staged-compare-tbl'),
    sub('Direct only is a hypothetical benchmark without tank mixing or shore-loop restrictions. Feasibility uses available measurements.'),
    changes.length ? table(['From', 'To', 'Current bbl', 'Proposed bbl'], changes.map(c =>
      tr(c.key === 'bypass' ? `${c.from} · shore loop` : c.from, c.to, quantity(c.before), quantity(c.value)))) : sub('No transfer changes.'),
    res.optimized.feasible && sub(res.certificate)), actions: [{ label: 'Close' }] });
}

export async function copyPlan(plan, result) {
  const { title, tabs } = handoff(plan, result);
  const rows = [title, ...tabs.slice(0, 3).flatMap(([, headers, data]) => [[], headers, ...data]),
    ...result.ledger_issues.map(s => ['Review', s])];
  const cell = v => typeof v === 'number' ? v : String(v ?? '').replace(/[\t\r\n]/g, ' ').replace(/^(\s*[=+@-])/, "'$1");
  try {
    await navigator.clipboard.writeText(rows.map(row => row.map(cell).join('\t')).join('\n'));
    toast('Transfer sheet copied. Paste into Excel.');
  } catch {
    toast('Could not copy. Allow clipboard access and try again.', { kind: 'error' });
  }
}
