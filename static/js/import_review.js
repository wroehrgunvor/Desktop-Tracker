// One receipt for document, dock and line evidence; decisions are checked against the live source.
import { get, post } from './api.js';
import { state, refreshBoard } from './state.js';
import { h, toast, hasLocation } from './util.js';
import { openModal } from './modals.js';

const same = (a, b) => a.source === b.source && a.source_id === b.source_id;
const pathFor = (r) => `/import-review/${r.source}/${r.source_id}`;

export async function reviewSource(source, id) {
  try {
    const r = await get(`/import-review/${source}/${id}`);
    return showImportResult('Source review', r.integration);
  } catch (err) { toast(err.message, { kind: 'error' }); }
}

export function showImportResult(title, result, note = '') {
  if (!result) return Promise.resolve();
  return new Promise((resolve) => {
    let { linked, changed, review, delays } = result;
    let busy = false;
    const body = h('div', { class: 'intake' });
    const unique = (rows, key) => [...new Map(rows.map((x) => [key(x), x])).values()];
    const mergeSource = (r, next) => {
      linked = [...linked.filter((e) => !same(r, e)), ...next.linked.map((e) => ({
        ...e, new: e.new || linked.some((old) => same(e, old) && old.new),
      }))];
      changed = unique([...changed, ...next.changed], (x) => x.token);
      review = [...review.filter((e) => !same(r, e)), ...next.review];
      delays = unique([...delays, ...next.delays], (d) => d.id);
    };
    async function act(r, url, payload) {
      if (busy) return;
      busy = true;
      render();
      try {
        const answer = await post(url, payload);
        mergeSource(r, answer.integration);
        await refreshBoard();
      } catch (err) {
        toast(err.message, { kind: 'error' });
        try {
          const current = await get(`${pathFor(r)}${r.kind ? `?kind=${encodeURIComponent(r.kind)}` : ''}`);
          mergeSource(r, current.integration);
        } catch { /* Leave the comparison visible if the source cannot be re-read. */ }
      } finally { busy = false; render(); }
    }
    function render() {
      const box = (summary, rows, expanded = false) => rows.length ? h('details', { open: expanded },
        h('summary', {}, summary), ...rows) : null;
      const btn = (label, run) => h('button', { type: 'button', class: 'btn xs', disabled: busy, onclick: run }, label);
      const reviewRows = review.map((r) => {
        if (r.field) {
          const choose = (decision) => act(r, pathFor(r), { decision, kind: r.kind, token: r.token });
          return h('div', { class: 'note' }, h('b', {}, `${r.move_code} · ${r.label}`),
            h('div', { class: 'small' }, `${r.source_label} · Current: ${r.current ?? 'blank'} · Source: ${r.incoming}`),
            btn('Keep current', () => choose('keep')), ' ', btn('Use source', () => choose('use')));
        }
        const candidates = r.candidates || [];
        const ids = new Set(candidates.map((c) => c.movement_id));
        const sel = h('select', { 'aria-label': `Choose movement for ${r.source_label}` },
          h('option', { value: '' }, 'Choose movement…'),
          candidates.map((c) => h('option', { value: c.movement_id }, `${c.move_code} · ${c.reason}`)),
          (state.board?.movements || []).filter((m) => hasLocation(m, 'BOSTCO') && !ids.has(m.id)).map((m) =>
            h('option', { value: m.id }, `${m.move_code} · ${m.move_date} · ${m.transport || m.description || ''}`)));
        const link = () => {
          if (!sel.value) { sel.focus(); return; }
          act(r, r.source === 'dock' ? `/bostco/dock-log/${r.source_id}/link` : `/bostco/orders/${r.source_id}/link`,
            { movement_id: Number(sel.value) });
        };
        return h('div', { class: 'note' }, h('b', {}, r.source_label),
          h('div', { class: 'small' }, candidates.length ? 'Match needs confirmation.' : 'No reliable automatic match.'),
          sel, ' ', btn('Link movement', link));
      });
      body.replaceChildren(...[
        h('div', {}, `${linked.length} linked (${linked.filter((r) => r.new).length} new) · ${changed.length} fields changed · ${review.length} to review`),
        note ? h('div', { class: 'small muted' }, note) : null,
        box('Linked evidence', linked.map((r) => h('div', { class: 'small' }, `${r.source_label} → ${r.move_code}`))),
        box('Changes', changed.map((r) => h('div', { class: 'small' }, `${r.move_code} · ${r.label}: ${r.incoming}`)), changed.length <= 5),
        box('Requires review', reviewRows, true),
        box(`Already logged delays (${delays.length})`, delays.map((d) =>
          h('div', { class: 'small' }, `${linked.find((e) => e.movement_id === d.movement_id)?.move_code || ''} · ${d.summary} · ${d.lost_hours} h`))),
      ].filter(Boolean));
    }
    render();
    openModal({ title, body, wide: true, actions: [{ label: 'Done', primary: true }], onClose: resolve });
  });
}
