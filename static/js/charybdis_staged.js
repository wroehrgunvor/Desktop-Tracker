// One desk sheet. A proposed route never replaces the editable ledger until Apply.
import { post } from './api.js';
import { h, setChildren, options, fmtNum, fmtSigned, toast } from './util.js';
import { openModal, confirmDialog } from './modals.js';
import { openCarrierPickerModal, openSpotStreamModal } from './charybdis_modals.js';
import {
  assay, barrels, blankPlan, cap, cash, column, example, fillVolume, grades, handoff, localId, missingInputs, parcel, pct,
  pricing, quantity, removeRow, resizeFlows, sum, supply, tank, transfers,
} from './charybdis_staged_plan.js';
import {
  btn, chooseOutgoing, chooseTanks, compare, copyPlan, editItem, editSettings, pill, reviewParcel, sub, table, tr,
} from './charybdis_staged_dialogs.js';

const objectives = [
  ['max_margin', 'Maximize margin'], ['min_cost', 'Minimize cost'], ['min_giveaway', 'Minimize sulfur giveaway'],
  ['max_volume', 'Maximize volume'], ['min_change', 'Minimize changes'],
];
const actions = (...kids) => h('div', { class: 'sp-actions' }, kids);
const link = (text, onclick, title) => btn(text, onclick, 'sp-link', { title });
const section = (title, tools, body, badge) => h('section', { class: 'sp-panel' },
  h('div', { class: 'sp-head' }, badge && h('span', { class: 'sp-step' }, badge), h('h3', {}, title), tools), body);
const dim = text => h('span', { class: 'muted' }, text);
const bad = text => h('strong', { class: 'neg' }, text);
const round = n => Math.round(n * 100) / 100;
const gradeColor = i => ['#16877b', '#bc7924', '#305d99', '#8567a0', '#9c5663', '#55858d', '#566d36', '#637184'][i % 8];
const dot = i => h('i', { class: 'sp-dot', style: { background: gradeColor(i) } });

function status(pe) {
  if (!pe) return dim('—');
  if (!pe.gross_bbl) return pill('Unallocated');
  if (pe.issues.length) return pill('Volume gap', 'danger');
  if (pe.off_spec_count) return pill(`${pe.off_spec_count} off spec`, 'danger');
  if (pe.unverified_count) return pill(`${pe.unverified_count} unverified`, 'warn');
  if (pe.compatibility_risk === 'high') return pill('High risk', 'danger');
  const check = pe.prediction?.evaluation;
  if (!check?.rows?.length) return pill('No checks', 'warn');
  if (check.status === 'warn') return pill('Review', 'warn');
  return pill('Within limits', 'ok');
}

function recipe(plan, pe) {
  if (!pe?.gross_bbl) return '—';
  const parts = [
    ...pe.draws_from_pools_bbl.map((v, l) => [v, plan.pools[l].label, gradeColor(l)]),
    ...pe.bypass_from_feeds_bbl.map((v, i) => [v, `${plan.feeds[i].label} · shore loop`, '#73539c']),
  ].filter(([v]) => v > 0);
  const label = parts.map(([v, name]) => `${name}: ${quantity(v)} bbl`).join(' · ');
  return h('div', { class: 'sp-mix', title: label, 'aria-label': label, role: 'img' },
    parts.map(([v, , color]) => h('i', { style: { flex: v, background: color } })));
}

export function createStagedPlanController({ getCtx, getBlends, onMaterialized, onRefreshContext, onPickFile }) {
  let host, ctx, plan, current, proposal, timer, error;
  let revision = 0;
  let busy = '';
  let preview = false;
  let autoOptimize = true;
  let solveTimer, job;
  let solverRunning = false;
  const history = [];
  let watchers = [];
  let objective = 'max_margin';
  const result = () => preview ? proposal.optimized : current;
  const flows = () => preview ? proposal.optimized.flows : plan.flows;
  const invalid = () => host.querySelector('input:invalid');
  const refresh = () => watchers.forEach(fn => fn());

  // Only replace computed cells on a quote. Never move focus or reset a partially typed amount.
  function live(draw, cls = '') {
    const node = h('div', { class: cls });
    watchers.push(() => node.replaceChildren(...[draw()].flat(Infinity).filter(x => x != null && x !== false)));
    return node;
  }

  function remember() {
    history.push({ plan: structuredClone(plan), ctx, objective });
    if (history.length > 30) history.shift();
  }

  function invalidate() {
    clearTimeout(timer);
    cancelSolve();
    revision++;
    current = proposal = error = null;
    preview = false;
  }

  async function evaluate() {
    const seq = revision;
    if (!plan.parcels.length) return;
    try {
      const res = await post('/charybdis/staged/evaluate', plan);
      if (seq === revision) current = res;
    } catch (err) {
      if (seq === revision) error = err.message;
    }
    if (seq === revision) refresh();
  }

  function resetView(suggest = false) {
    invalidate();
    resizeFlows(plan);
    render();
    evaluate();
    if (suggest) requestSolve();
  }

  function change(fn, suggest = true) {
    if (busy || preview) return;
    remember();
    fn();
    resetView(suggest);
  }

  function undo() {
    if (busy || preview || !history.length) return;
    ({ plan, ctx, objective } = history.pop());
    resetView();
  }

  function start(next, context = ctx) {
    change(() => {
      ctx = context;
      plan = next;
      objective = next.example ? 'max_margin' : 'min_giveaway';
    }, false);
  }

  async function contextFor(date) {
    const next = await onRefreshContext(date);
    if (next?.target_date !== date || next.excluded_movement_id != null) throw Error('Could not load the selected date.');
    return next;
  }

  function newPlan() {
    const date = h('input', { type: 'date', value: plan.target_date, required: true });
    const close = openModal({
      title: 'Start a plan',
      body: h('div', { class: 'sp-dialog' },
        actions('Load date', date),
        btn('Choose live tanks', async () => {
          if (!date.reportValidity()) return;
          try {
            const snapshot = await contextFor(date.value);
            if (!date.isConnected) return;
            const next = blankPlan(date.value);
            chooseTanks(snapshot, next, tanks => {
              next.pools = tanks;
              close();
              start(next, snapshot);
            });
          } catch (err) { toast(err.message, { kind: 'error' }); }
        }, 'primary'),
        btn('Start empty', async () => {
          if (!date.reportValidity()) return;
          let snapshot;
          try { snapshot = await contextFor(date.value); }
          catch (err) { return toast(err.message, { kind: 'error' }); }
          if (!date.isConnected) return;
          close();
          start(blankPlan(date.value), snapshot);
        }),
        sub('Examples use sample quantities, assays and prices.'),
        actions(...['Three grades · 0.5%, 1% & HSFO', 'Two tanks · cutter study'].map((text, i) =>
          btn(text, () => {
            if (!date.reportValidity()) return;
            close();
            start(example(date.value, i === 1));
          }))),
        sub('Undo restores the prior plan in this window.')),
      actions: [{ label: 'Cancel' }],
    });
  }

  async function settingsChanged(next) {
    const snapshot = next.target_date === plan.target_date ? ctx : await contextFor(next.target_date);
    if (next.target_date !== plan.target_date) {
      for (const p of next.pools.filter(t => t.live)) {
        const match = snapshot.tanks.find(t => t.id === p.tank_id);
        if (!match) throw Error(`Tank ${p.tank_id} is unavailable for this date.`);
        const { label, transfer_cost_per_bbl } = p;
        Object.assign(p, tank(match), { label, transfer_cost_per_bbl });
      }
    }
    change(() => { ctx = snapshot; plan = next; });
  }

  function edit(kind, index, item = plan[kind][index]) {
    if (preview || busy) return;
    editItem(ctx, kind, item, draft => change(() => {
      plan[kind][index] = draft;
      if (kind === 'feeds' && !draft.allow_bypass) plan.flows.bypass[index]?.fill(0);
    }), index < plan[kind].length ? () => change(() => removeRow(plan, kind, index)) : null);
  }

  function addFeed(comp) {
    if (busy || preview) return toast('Return to the editable plan before adding a supply.', { kind: 'warn' });
    if (plan.feeds.some(f => (comp.delivery_unit_id && comp.delivery_unit_id === f.delivery_unit_id)
        || (comp.scheduled_movement_id && comp.scheduled_movement_id === f.scheduled_movement_id)
        || (comp.source_blend_id && comp.source_blend_id === f.source_blend_id))) {
      return toast('Already in this plan. Split the supply across tanks or outgoing parcels.', { kind: 'warn' });
    }
    const next = supply(comp);
    if ((comp.delivery_unit_id || comp.scheduled_movement_id) && comp.max_bbl == null) next.avail_bbl = 0;
    if (!next.avail_bbl) edit('feeds', plan.feeds.length, next);
    else change(() => plan.feeds.push(next));
  }

  function chooseIncoming() {
    // Keep undirected and buy/sell movements available, but never offer
    // a sale-only outgoing as its own supply.
    const incoming = item => {
      const sides = (item.side || '').split('/');
      return !sides.includes('SELL') || sides.includes('BUY');
    };
    const units = (ctx.delivery_units || []).filter(incoming);
    const moves = (ctx.ununitized_movements || []).filter(incoming);
    openCarrierPickerModal({
      ctx: { ...ctx, delivery_units: units, ununitized_movements: moves },
      initialTab: !units.length && moves.length ? 'moves' : 'units',
      blends: getBlends(), onAddStream: addFeed,
    });
  }

  async function addFromSchedule(kind) {
    const choose = kind === 'pools' ? chooseTanks : chooseOutgoing;
    try {
      const seq = revision;
      const snapshot = await contextFor(plan.target_date);
      if (seq !== revision || busy || preview) return;
      choose(snapshot, plan, items => change(() => { ctx = snapshot; plan[kind].push(...items); }));
    } catch (err) { toast(err.message, { kind: 'error' }); }
  }

  function solveBlocker() {
    const prices = pricing(plan);
    return missingInputs(plan)[0] || invalid()?.validationMessage ||
      ((objective === 'max_margin' && !prices.margin) || (objective === 'min_cost' && !prices.costs)
        ? 'Complete prices or choose a non-price goal.' : '');
  }

  function cancelSolve() {
    clearTimeout(solveTimer);
    job = null;
  }

  // One solver request in flight. A new selection supersedes any previous job,
  // but the operator can keep adding cargoes or typing while the solver runs.
  function requestSolve(manual = false) {
    if (busy || preview || (!manual && !autoOptimize) || solveBlocker()) return;
    if (proposal) {
      if (manual) { preview = true; render(); }
      return;
    }
    clearTimeout(solveTimer);
    job ??= { ready: false };
    job.show = manual;
    const launch = () => { job.ready = true; runSolver(); };
    if (manual) launch();
    else solveTimer = setTimeout(launch, 500);
    refresh();
  }

  async function runSolver() {
    if (solverRunning || !job?.ready) return;
    const active = job;
    const snapshot = structuredClone(plan);
    solverRunning = true;
    error = null;
    try {
      const res = await post('/charybdis/staged/optimize', { ...snapshot, objective });
      if (job !== active) return;
      current = res.desk;
      if (!res.optimized?.flows) throw Error('No route found. Check quantities, tank space and parcel limits.');
      // The server evaluates the exact, rounded routes that Apply will use.
      proposal = res;
      preview = active.show;
    } catch (err) {
      if (job === active) error = err.message;
    } finally {
      solverRunning = false;
      if (job === active) {
        job = null;
        if (preview) render();
        else refresh();
      } else if (job?.ready) {
        runSolver();
      }
    }
  }

  function apply() {
    if (busy || !proposal?.optimized.feasible) return;
    remember();
    current = proposal.optimized;
    plan.flows = structuredClone(current.flows);
    proposal = null;
    preview = false;
    revision++;
    render();
    toast('Routes applied. Undo restores your prior allocations.');
  }

  async function save() {
    if (busy || preview || !current?.feasible || invalid() || missingInputs(plan, false).length) return;
    const seq = revision;
    const pools = current.pools.filter(p => p.receipts_bbl > 0 || p.draw_bbl > 0).length;
    const n = current.parcels.length;
    const confirmed = await confirmDialog(h('div', { class: 'sp-dialog' },
      h('b', {}, `${plan.example ? 'Example · ' : ''}${plan.name} · ${plan.target_date}`),
      `Create ${pools} tank and ${n} outgoing blend${n === 1 ? '' : 's'} as linked Potential studies? This does not schedule movements.`,
      plan.example && bad('This plan contains example data.'),
      current.unverified_count > 0 && bad(`${current.unverified_count} quality checks remain unverified.`),
      current.high_compat_pools.length > 0 && bad(`High compatibility risk: ${current.high_compat_pools.join(', ')}.`)),
    { okLabel: 'Create linked blends' });
    if (!confirmed || busy || seq !== revision) return;
    busy = 'saving';
    render();
    try {
      const saved = await post('/charybdis/staged/materialize', {
        ...plan, name: plan.example ? `Example · ${plan.name}` : plan.name, status: 'potential',
      });
      toast(`Saved ${saved.intermediates.length} tank and ${saved.parcel_blends.length} outgoing blends.`);
      await onMaterialized(saved);
    } catch (err) { toast(err.message, { kind: 'error' }); }
    finally { busy = ''; render(); }
  }

  function pasteGrid(event, key, i, j) {
    const text = event.clipboardData.getData('text/plain').replace(/\r/g, '').replace(/\n+$/, '');
    if (!/[\n\t]/.test(text)) return;
    event.preventDefault();
    const block = text.split('\n').map(row => row.split('\t').map(barrels));
    const matrix = plan.flows[key];
    const indexes = matrix.map((_, idx) => idx).filter(idx => idx >= i && (key !== 'bypass' || plan.feeds[idx].allow_bypass));
    if (block.length > indexes.length || block.some(row => row.length !== block[0].length || row.includes(null)
      || j + row.length > matrix[i].length)) {
      return toast('Paste a rectangle of nonnegative barrels that fits this grid.', { kind: 'error' });
    }
    change(() => block.forEach((row, r) => row.forEach((v, c) => { matrix[indexes[r]][j + c] = v; })), false);
  }

  function amount(obj, key, label, { flow, price, required, zeroBlank } = {}) {
    const format = v => price ? fmtNum(v, 2) : zeroBlank && v === 0 ? '' : quantity(v);
    if (preview || busy) return h('b', {}, format(obj[key]) || '—');
    let original, remembered;
    const input = h('input', {
      class: `sp-number${flow ? ' chy-staged-cell-inp' : ''}`, inputmode: 'decimal', 'aria-label': label,
      value: format(obj[key]), placeholder: zeroBlank ? '·' : '—', autocomplete: 'off',
      title: `${label} · ${price ? '$/bbl' : 'bbl, e.g. 25k'}${flow ? ' · Press = to fill remaining volume within limits' : ''}`,
      onfocus: () => { original = obj[key]; remembered = false; input.select(); },
      oninput: () => {
        const text = input.value.trim();
        const next = price && !text ? null : barrels(text);
        const valid = (next != null || (price && !text)) && (!required || next > 0);
        input.setCustomValidity(valid ? '' : required ? 'Enter a positive volume.' : 'Enter a nonnegative amount.');
        if (!valid && remembered) obj[key] = original;
        if (valid && obj[key] !== next) {
          if (!remembered) { remember(); remembered = true; }
          obj[key] = next;
        }
        invalidate();
        refresh();
        if (!invalid()) timer = setTimeout(evaluate, 220);
        if (!flow) requestSolve();
      },
      onblur: () => {
        if (input.validity.valid) input.value = format(obj[key]);
      },
      onkeydown: e => {
        if (flow && e.key === '=') {
          e.preventDefault();
          if (!current || missingInputs(plan, false).length) {
            toast('Set your parcel targets and wait for the current balance before filling.', { kind: 'warn' });
            return;
          }
          input.value = String(fillVolume(plan, current, ...flow));
          input.dispatchEvent(new Event('input'));
          input.select();
        } else if (e.key === 'Escape') {
          e.stopPropagation();
          obj[key] = original;
          input.setCustomValidity('');
          invalidate();
          refresh();
          if (!invalid()) evaluate();
          input.blur();
        } else if (e.key === 'Enter') {
          e.preventDefault();
          if (!input.reportValidity()) return;
          const td = input.closest('td');
          const below = td.parentElement.nextElementSibling?.cells[td.cellIndex]?.querySelector('input');
          if (below) below.focus();
          else input.blur();
        }
      },
      onpaste: flow ? e => pasteGrid(e, ...flow) : null,
    });
    return input;
  }

  function flowCell(key, i, j, label) {
    const original = plan.flows[key][i][j];
    const value = flows()[key][i][j];
    if (!preview) return amount(plan.flows[key][i], j, label, { flow: [key, i, j], zeroBlank: true });
    return h('div', { class: value !== original ? 'sp-change' : '', title: `Current: ${quantity(original)} bbl` },
      quantity(value), value !== original && sub(fmtSigned(value - original, 3)));
  }

  function toolbar() {
    return h('div', { class: 'sp-tools' },
      actions(btn('New plan', newPlan, '', { disabled: preview || busy }),
        plan.example && pill('Example', 'warn'),
        btn(plan.name, () => editSettings(plan, settingsChanged), 'sp-name', { disabled: preview || busy, title: 'Edit plan name, date and assumptions' }),
        dim(`${plan.location} · ${plan.target_date}`),
        btn('Settings', () => editSettings(plan, settingsChanged), 'xs', { disabled: preview || busy })),
      live(() => {
        if (preview) return [
          btn('Back to current', () => { preview = false; render(); }),
          btn('Compare', () => compare(plan, proposal)),
          btn('Apply routes', apply, 'primary', { disabled: !proposal.optimized.feasible }),
        ];
        const problem = solveBlocker();
        return [
          history.length > 0 && btn('Undo', undo, '', { disabled: busy }),
          h('label', { class: 'sp-check', title: 'Suggest routes when supplies, tanks, targets or prices change. Manual allocations stay untouched.' },
            h('input', { type: 'checkbox', checked: autoOptimize, disabled: busy, onchange: e => {
              autoOptimize = e.target.checked;
              if (autoOptimize) requestSolve();
              else { cancelSolve(); refresh(); }
            } }), 'Auto-optimize'),
          h('select', {
            'aria-label': 'Optimization goal', disabled: busy,
            onchange: e => {
              objective = e.target.value;
              cancelSolve();
              proposal = error = null;
              refresh();
              requestSolve();
            },
          }, options(objectives, objective)),
          btn(proposal ? 'View proposal' : job?.show ? 'Optimizing…' : 'Optimize', () => requestSolve(true), 'primary', {
            disabled: busy || problem || job?.show,
            title: problem || 'Preview a joint route for every parcel',
          }),
          btn('Copy sheet', () => copyPlan(plan, current), '', { disabled: busy || !current, title: 'Copy transfers, stock and quality for Excel' }),
          btn(busy === 'saving' ? 'Saving…' : 'Save linked blends', save, '', {
            disabled: busy || !current?.feasible || invalid() || missingInputs(plan, false).length > 0,
            title: 'Save the current feasible plan as linked Potential blends',
          }),
        ];
      }, 'sp-actions'));
  }

  function suggestion() {
    if (preview) return null;
    if (job) return h('div', { class: 'sp-preview', role: 'status' }, 'Optimizing tank draws and shore loops…');
    if (!proposal) return null;
    const best = proposal.optimized;
    const loop = sum(best.flows.bypass.map(sum));
    const drawn = sum(best.flows.draws.map(sum));
    return h('div', { class: 'sp-preview', role: 'status' },
      h('b', {}, best.feasible ? 'Suggested route · not applied' : 'No feasible route found'),
      best.feasible ? `${best.parcels.length} of ${plan.parcels.length} feasible · ${quantity(loop)} bbl shore loop · ${quantity(drawn)} bbl from tanks`
        : 'Review available volumes, source qualities and parcel limits.',
      best.unverified_count > 0 && `${best.unverified_count} unverified checks`,
      best.feasible && btn('Apply routes', apply, 'xs primary', { disabled: busy }));
  }

  function summary() {
    const ev = result();
    const sm = ev?.summary;
    const prices = pricing(plan);
    const problems = missingInputs(plan);
    const gaps = [...problems, ...(ev?.ledger_issues || [])];
    if (invalid()) gaps.unshift(`${invalid().getAttribute('aria-label')}: ${invalid().validationMessage}`);
    if (error) gaps.unshift(error);
    for (const p of ev?.parcels || []) {
      for (const r of p.prediction?.evaluation?.breaches || []) gaps.push(`${p.name} · ${r.label}: ${r.reading} (${r.limit})`);
      if (!p.gross_bbl && !p.issues.length) gaps.push(`${p.name}: allocate some barrels.`);
      if (p.compatibility_risk === 'high') gaps.push(`${p.name}: high compatibility risk.`);
    }
    if (ev?.high_compat_pools.length) gaps.push(`High compatibility risk: ${ev.high_compat_pools.join(', ')}.`);
    if (ev?.unverified_count) gaps.push(`${ev.unverified_count} quality checks unverified. Open a parcel’s result to inspect.`);
    if ((objective === 'max_margin' && !prices.margin) || (objective === 'min_cost' && !prices.costs)) {
      gaps.push(prices.costs ? 'Enter each parcel’s sell price to optimize margin.' : 'Enter supply and opening costs, or choose a non-price goal.');
    }
    const metric = (label, value, note) => h('div', { class: 'sp-stat' }, sub(label), h('strong', {}, value), note);
    const target = plan.parcels.length && plan.parcels.every(p => p.volume_mode === 'exact' && p.target_total_bbl)
      ? sum(plan.parcels.map(p => p.target_total_bbl)) : null;
    const delta = preview && current.summary.total_margin != null && sm.total_margin != null && prices.margin
      ? round(sm.total_margin - current.summary.total_margin) : null;
    return [
      suggestion(),
      preview && h('div', { class: 'sp-preview' }, h('b', {}, 'Proposal · not applied'),
        `${transfers(plan, flows()).filter(x => x.before !== x.value).length} transfers changed`,
        delta != null && `${delta > 0 ? '+' : ''}${cash(delta)} margin vs current`,
        !ev.feasible && 'No feasible route found. Review the gaps before trying again.'),
      h('div', { class: 'sp-stats' },
        metric(proposal && !preview ? 'Current · feasible parcels' : 'Feasible parcels', sm ? `${sm.feasible_parcel_count} / ${sm.parcel_count}` : '—',
          ev ? pill(ev.feasible ? 'Model feasible' : 'Review', ev.feasible ? 'ok' : 'danger') : null),
        metric('Allocated bbl', quantity(sm?.parcel_gross_bbl), target && dim(`/ ${quantity(target)}`)),
        metric('Ending stock · bbl', quantity(sm?.total_ending_bbl)),
        metric('Cost / bbl', prices.costs ? cash(sm?.avg_cost_per_bbl, 2) : '—'),
        metric('Total margin', prices.margin ? cash(sm?.total_margin) : '—',
          prices.margin && sm?.margin_per_bbl != null && dim(`${cash(sm.margin_per_bbl, 2)}/bbl`))),
      notice(gaps, error || ev?.off_spec_count || ev?.ledger_issues.length || invalid(), !ev),
    ];
  }

  function notice(gaps, danger, pending) {
    const cls = `sp-alert ${danger ? 'is-error' : ''}`;
    if (!gaps.length) return pending && h('div', { class: cls }, busy ? 'Finding routes…' : 'Checking plan…');
    if (gaps.length === 1) return h('div', { class: cls }, gaps[0]);
    return h('details', { class: cls },
      h('summary', {}, gaps[0], h('b', {}, `  +${gaps.length - 1} more`)),
      gaps.slice(1).map(text => h('div', {}, text)));
  }

  function parcels() {
    const tools = !preview && actions(
      btn('+ Scheduled sales', () => addFromSchedule('parcels'), 'xs', { disabled: plan.parcels.length >= 6 }),
      ...Object.entries(grades).map(([code, [label]]) =>
      btn(`+ ${label}`, () => {
        change(() => {
          let n = plan.parcels.length + 1;
          while (plan.parcels.some(p => p.name === `${label} · ${n}`)) n++;
          plan.parcels.push(parcel(code, n));
        });
        host.querySelector('.sp-parcels tbody tr:last-child input')?.focus();
      }, 'xs', { disabled: plan.parcels.length >= 6 })));
    const rows = plan.parcels.map((p, j) => {
      const pe = () => result()?.parcels[j];
      const limit = ctx.profiles?.find(pr => pr.code === p.spec_profile)?.envelope?.sulfur_max;
      return h('tr', { class: 'chy-staged-parcel-item' },
        h('td', {}, preview ? p.name : link(p.name, () => edit('parcels', j), 'Edit parcel, limits and volume mode'),
          sub(`${p.spec_profile}${Object.keys(p.custom_limits || {}).length ? ' · overrides' : ''}`)),
        h('td', {}, p.volume_mode === 'exact' ? amount(p, 'target_total_bbl', `${p.name} target`, { required: true })
          : p.volume_mode === 'free' ? 'Free' : `${quantity(p.min_total_bbl || 0)} – ${p.max_total_bbl == null ? '∞' : quantity(p.max_total_bbl)}`),
        h('td', {}, live(() => {
          const actual = column(flows().draws, j) + column(flows().bypass, j);
          const diff = p.volume_mode === 'exact' && p.target_total_bbl ? round(actual - p.target_total_bbl) : 0;
          return [quantity(actual), diff !== 0 && sub(bad(`${fmtSigned(diff, 3)} bbl`))];
        })),
        h('td', {}, live(() => recipe(plan, pe()))),
        h('td', {}, live(() => {
          const row = pe()?.prediction?.evaluation?.by_key?.sulfur;
          const max = row?.hi ?? p.custom_limits?.sulfur?.max ?? limit;
          const s = pct(pe()?.headline.sulfur);
          return [row?.status === 'fail' ? bad(s) : h('b', {}, s), max != null && dim(` / ${fmtNum(max, 2)}%`)];
        })),
        h('td', {}, live(() => fmtNum(pe()?.headline.visc50, 1) || '—')),
        h('td', {}, amount(p, 'sell_price_per_bbl', `${p.name} sell price`, { price: true })),
        h('td', {}, live(() => pricing(plan).costs ? cash(pe()?.margin_per_bbl, 2) : '—')),
        h('td', {}, live(() => pe() ? link([status(pe()), ' ›'], () => reviewParcel(plan, result(), j,
          preview ? null : () => edit('parcels', j)), 'View recipe, limits and test results') : '—')),
        !preview && h('td', {}, btn('Edit', () => edit('parcels', j), 'xs')));
    });
    return section('Outgoing parcels', tools, rows.length ? table([
      'Parcel / profile', 'Target bbl', 'Allocated', 'Source mix', 'Sulfur / max', 'V50 cSt', 'Sell $/bbl', 'Margin / bbl', 'Checks', ...(!preview ? [''] : []),
    ], rows, 'sp-parcels') : h('div', { class: 'sp-empty' }, 'Select scheduled sales or choose a grade and enter a target volume.'));
  }

  function poolName(p, l) {
    const name = [dot(l), p.label];
    return preview ? h('span', {}, name) : link(name, () => edit('pools', l), `${p.label} · edit tank and opening assay`);
  }

  function receipts() {
    const tools = !preview && actions(
      btn('+ Cargo / blend', chooseIncoming, 'xs'),
      btn('+ Spot / COA', () => openSpotStreamModal({ onAddStream: addFeed, onPickFile }), 'xs'));
    const rows = plan.feeds.map((f, i) => tr([
      preview ? f.label : link(f.label, () => edit('feeds', i), `${f.label} · edit assay, quantity and shore-loop permission`),
      sub(`${assay(f.specs, 'sulfur') ?? '—'}% S · ${quantity(f.avail_bbl)} bbl${f.predicted ? ' · predicted' : ''}`)],
    amount(f, 'cost_per_bbl', `${f.label} cost`, { price: true }),
    ...plan.pools.map((p, l) => flowCell('receipts', i, l, `${f.label} to ${p.label}`)),
    live(() => {
      const left = round(f.avail_bbl - sum(flows().receipts[i]) - sum(flows().bypass[i]));
      return left < 0 ? bad(quantity(left)) : quantity(left);
    })));
    const foot = h('tfoot', {}, tr('Received', '', ...plan.pools.map((_, l) => live(() => quantity(column(flows().receipts, l)))), ''));
    return section(plan.pools.length ? 'Supplies → tanks' : 'Incoming parcels', tools, rows.length
      ? table(['Supply / available', '$/bbl', ...plan.pools.map(poolName), 'Left'], rows, 'chy-staged-matrix', foot)
      : h('div', { class: 'sp-empty' }, 'Add a supply from the schedule, a saved blend or a spot assay.'), '1');
  }

  function draws() {
    const full = plan.pools.length >= 8;
    const tools = !preview && actions(btn('+ Live tanks', () => addFromSchedule('pools'), 'xs', { disabled: full }),
      btn('+ Custom tank', () => {
        const id = `POOL-${localId()}`;
        edit('pools', plan.pools.length, {
          id, tank_id: id, label: `Pool ${plan.pools.length + 1}`, opening_bbl: 0,
          critical_heel: 0, opening_specs: [], transfer_cost_per_bbl: 0,
        });
      }, 'xs', { disabled: full }));
    const pools = plan.pools.map((p, l) => tr([poolName(p, l), live(() => sub(`${pct(result()?.pools[l].headline.sulfur)} S`))],
      ...plan.parcels.map((pr, j) => flowCell('draws', l, j, `${p.label} to ${pr.name}`)),
      live(() => {
        const t = result()?.pools[l];
        const drawn = sum(flows().draws[l]);
        const over = t && drawn > cap(p, t) + 0.01;
        return [over ? bad(quantity(drawn)) : quantity(drawn), dim(` / ${t ? quantity(cap(p, t)) : '—'}`)];
      })));
    const direct = plan.feeds.flatMap((f, i) => f.allow_bypass ? [tr([
      h('i', { class: 'sp-dot', style: { background: '#73539c' } }), f.label, sub('Shore loop')],
      ...plan.parcels.map((p, j) => flowCell('bypass', i, j, `${f.label} shore loop to ${p.name}`)),
      live(() => {
        const used = sum(flows().bypass[i]);
        const available = Math.max(0, f.avail_bbl - sum(flows().receipts[i]));
        return [used > available + 0.001 ? bad(quantity(used)) : quantity(used), dim(` / ${quantity(available)}`)];
      }))] : []);
    const foot = h('tfoot', {}, tr('Allocated', ...plan.parcels.map((_, j) =>
      live(() => quantity(column(flows().draws, j) + column(flows().bypass, j)))), ''));
    return section('Tanks & shore loops → parcels', tools, pools.length || direct.length
      ? table(['Source / mixed S', ...plan.parcels.map(p => p.name), 'Drawn / max'], [...pools, ...direct],
        'chy-staged-matrix chy-staged-draw-matrix', foot)
      : h('div', { class: 'sp-empty' }, 'Add an incoming parcel to shore loop directly, or select tanks.'), '2');
  }

  function balances() {
    if (!plan.pools.length) return null;
    const rows = plan.pools.map((p, l) => {
      const t = () => result()?.pools[l];
      return tr(poolName(p, l), amount(p, 'opening_cost_per_bbl', `${p.label} opening cost`, { price: true }),
        quantity(p.opening_bbl), live(() => {
          const post = p.opening_bbl + column(flows().receipts, l);
          const over = p.gross_safe_fill != null && post > p.gross_safe_fill;
          return [over ? bad(quantity(post)) : quantity(post), dim(` / ${quantity(p.gross_safe_fill)}`),
            p.gross_safe_fill > 0 && h('div', { class: 'sp-level' },
              h('i', { style: { width: `${Math.min(100, 100 * post / p.gross_safe_fill)}%`, background: over ? 'var(--danger)' : gradeColor(l) } }))];
        }), live(() => quantity(t()?.draw_bbl)),
        live(() => t() && t().ending_bbl < t().drain_floor_bbl ? bad(quantity(t().ending_bbl)) : h('b', {}, quantity(t()?.ending_bbl))),
        live(() => quantity(t()?.drain_floor_bbl)),
        live(() => pct(t()?.headline.sulfur)), live(() => fmtNum(t()?.headline.visc50, 1) || '—'),
        live(() => fmtNum(t()?.headline.api, 2) || '—'),
        live(() => {
          const r = t()?.compatibility_risk;
          return !r ? '—' : pill(r, r === 'high' ? 'danger' : r === 'watch' ? 'warn' : '');
        }), live(() => t() && link('Mix ›', () => mixDetail(t()), 'View source shares in draws and ending stock')));
    });
    return section('Tank balances', sub(`Barrels · ${plan.model_config.drain_floor_mode === 'min_circ' ? 'Min circulation' : 'Critical heel'} protected`),
      table(['Tank', 'Open $/bbl', 'Opening', 'After receipts / safe fill', 'Drawn', 'Ending', 'Floor', 'Sulfur', 'V50 cSt', 'API', 'Compatibility', ''], rows));
  }

  function mixDetail(t) {
    openModal({ title: `${t.label} · post-receipt mix`, wide: true, body: h('div', { class: 'sp-dialog' },
      sub('Each draw and the ending stock have the same composition. Quantities in barrels.'),
      table(['Source', 'Share', 'In tank', ...plan.parcels.map(p => p.name), 'Ending'],
        t.source_shares.map(s => tr(s.label, `${s.share_pct}%`, quantity(s.in_tank_bbl), ...s.in_draws_by_parcel_bbl.map(quantity), quantity(s.in_ending_bbl)))),
      sub(`Transfer ${cash(t.transfer_cost_per_bbl, 2)}/bbl · Net stock before draws ${quantity(t.post_receipt_net_bbl)} bbl`)),
    actions: [{ label: 'Close' }] });
  }

  function render() {
    if (!host) return;
    watchers = [];
    const sheet = h('div', { class: 'sp-sheet', inert: !!busy },
      parcels(), h('div', { class: 'sp-pair' }, receipts(), draws()),
      balances(),
      h('div', { class: 'sp-help' }, preview ? 'Blue cells show proposed changes in bbl. Return to current to edit.'
        : 'Volumes in bbl · Type 25k for 25,000 · Press = to fill remaining volume · Enter moves down · Paste cells from Excel · Select a name to edit limits or assays.'));
    setChildren(host, toolbar(), live(summary, 'sp-summary'), sheet);
    refresh();
  }

  return {
    mount(el) {
      host = el;
      host.classList.add('sp-board');
      if (plan) return render();
      ctx = getCtx() || {};
      const date = ctx.target_date || ctx.today || new Date().toISOString().slice(0, 10);
      const liveTanks = (ctx.tanks || []).filter(t => t.coa?.specs?.length && t.projected_bbl > 0);
      // Never pick arbitrary cargoes, or fill a live plan with sample stock.
      if (liveTanks.length || ctx.allocatable_movements?.length || ctx.delivery_units?.length) {
        plan = blankPlan(date, liveTanks.length <= 8 && ctx.excluded_movement_id == null ? liveTanks : []);
        objective = 'min_giveaway';
      } else {
        plan = example(date);
      }
      resetView();
    },
    exportSheet() {
      if (busy || !result() || invalid()) throw Error('Wait for a valid staged evaluation before exporting.');
      return { ...handoff(plan, result(), preview), date: plan.target_date, preview };
    },
    render, addFeed, getPlan: () => plan,
  };
}
