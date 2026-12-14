import { fmtNum, h } from './util.js';
import { coverage, currentCoverage, sideSummary } from './term_coverage.js';

export function statusText(c) {
  switch (c.state) {
    case 'short': return `${fmtNum(c.remaining)} short`;
    case 'over': return `${fmtNum(-c.remaining)} over`;
    case 'missing': return `${c.missing} missing qty`;
    case 'unset': return 'No target';
    case 'skip': return 'Zero target';
    case 'covered': return Math.abs(c.remaining) > .5 ? 'In tolerance' : c.scheduled ? 'Covered' : 'Lifted';
    default: return '—';
  }
}

export function meter(c) {
  if (!(c.target > 0)) return null;
  const width = n => `${100 * Math.min(1, n / c.target)}%`;
  return h('div', { class: 'term-bar', 'aria-hidden': 'true' },
    h('i', { class: 'done', style: { width: width(c.lifted) } }),
    h('i', { class: 'plan', style: { width: width(Math.max(0, Math.min(c.scheduled, c.target - c.lifted))) } }));
}

export function portfolio(terms, monthName, view, select) {
  const sides = ['BUY', 'SELL'];
  for (const t of terms) if (t.period_status === 'active' && !sides.includes(t.side)) sides.push(t.side);
  return h('section', { class: 'tc-book', 'aria-label': `All active contracts in ${monthName}` },
    h('div', { class: 'tc-book-label' }, h('b', {}, 'Active book'), h('small', {}, `${monthName} · bbl`)),
    sides.map(side => {
      const totals = sideSummary(terms, side);
      const name = { BUY: 'Purchases', SELL: 'Sales' }[side] || side;
      const metric = (key, label, value, count = false) => h('button', {
        class: `tc-book-figure ${key}`, disabled: !value, title: `Show ${name.toLowerCase()} · ${label.toLowerCase()}`,
        'aria-pressed': String(view.side === side && view.status === key),
        onclick: () => select(side, key),
      }, h('small', {}, label), h('b', {}, value ? fmtNum(value) : count ? '0' : '—'));
      const field = (label, value) => h('div', {
        title: 'Known barrels on all active contracts. Review deals with a missing nomination or missing target before comparing totals.',
      }, h('small', {}, label), h('b', {}, fmtNum(value)));
      return h('div', { class: 'tc-book-line', dataset: { side } },
        h('button', { class: 'tc-book-side', 'aria-pressed': String(view.side === side),
          onclick: () => select(side, '') }, name, h('small', {}, `${totals.count} active`)),
        field('Target', totals.target), field('Lifted', totals.lifted), field('Scheduled', totals.scheduled),
        metric('short', 'Short', totals.short), metric('over', 'Over', totals.over),
        metric('review', 'Review · deals', totals.review, true));
    }));
}

export function bucket(t) {
  if (t.period_status !== 'active') return t.period_status;
  const c = currentCoverage(t);
  if (['missing', 'unset'].includes(c.state)) return 'review';
  return c.state;
}

export function monthGrid(terms, months, label, jump) {
  return h('table', { class: 'grid tc-matrix', 'aria-label': 'Monthly nominations against targets in barrels' },
    h('thead', {}, h('tr', {}, h('th', {}, 'Contract · bbl'),
      months.map((m, i) => h('th', { class: `num ${i === 2 ? 'selected' : ''}` }, label(m))))),
    h('tbody', {}, terms.map(t => h('tr', {},
      h('td', {}, h('b', {}, t.counterparty || t.display_stem || t.term_stem),
        h('small', {}, [t.side, t.grade, t.display_stem].filter(Boolean).join(' · '))),
      months.map((m, i) => {
        const x = t.months_overview.find(v => v.month === m);
        const c = coverage(x);
        const caption = c.state === 'outside' ? '—' :
          `${fmtNum(c.nominated)} / ${c.target == null ? '—' : fmtNum(c.target)}${x.is_override ? ' *' : ''}`;
        return h('td', { class: `num ${i === 2 ? 'selected' : ''}` },
          c.state === 'outside' ? '—' : h('button', {
            class: `tc-month-cell ${c.state}`, title: `${t.title} · ${label(m)} · ${caption} bbl nominated / target${x.notes ? `\n${x.notes}` : ''}`,
            onclick: () => jump(m, t.term_stem),
          }, h('b', {}, statusText(c)), h('small', {}, caption), meter(c)));
      })))));
}
