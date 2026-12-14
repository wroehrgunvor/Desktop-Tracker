// Optional --preview writes screenshots of synthetic contracts and inventory only.
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { isolatedSmoke } from './ops_edge_driver.mjs';

await isolatedSmoke(async ({ base, api, main, errors }) => {
  const resize = width => main.send('Emulation.setDeviceMetricsOverride',
    { width, height: 900, deviceScaleFactor: 1, mobile: false });
  async function preview(name) {
    if (!process.argv.includes('--preview')) return;
    const { data } = await main.send('Page.captureScreenshot', { format: 'png' });
    const path = join(tmpdir(), `planning-${name}-${process.pid}.png`);
    await writeFile(path, Buffer.from(data, 'base64'), { flag: 'wx' });
    console.log(path);
  }
  async function widths(view) {
    for (const width of [1440, 1280, 1024, 768, 420, 1440]) {
      await resize(width);
      const excess = await main.evaluate(`$('#view-${view}').scrollWidth - $('#view-${view}').clientWidth`);
      assert.ok(excess < 2, `${view} overflow ${excess}px at ${width}`);
    }
  }
  const change = (selector, value, event = 'change') => main.evaluate(`(() => {
    const el = $(${JSON.stringify(selector)});
    el.value = ${JSON.stringify(value)}; el.dispatchEvent(new Event('${event}'));
  })()`);
  const post = (path, body) => api(path, 'POST', body);
  const ids = ['30-1', '30-2', '100-14', '100-16', '200-3', '200-7'];
  await post('/gauges/batch', { gauge_date: '2026-09-30',
    entries: [19000, 11000, 60000, 32000, 84000, 123000].map((gauged_bbl, i) => ({ tank_id: ids[i], gauged_bbl })) });
  for (const [move_date, tank_id, planned_bbl, description] of [
    ['2026-11-07', '200-3', 32000, 'Shore receipt'], ['2026-11-14', '100-14', -28000, 'Export parcel'],
    ['2026-11-18', '100-16', 11000, 'Barge receipt'], ['2026-11-21', '100-16', -18000, 'West dock delivery'],
    ['2026-11-25', '30-2', -6500, 'Dock delivery'], ['2026-11-26', '100-16', 17000, 'Line receipt'],
    ['2026-11-28', '200-3', -30000, 'Harbor transfer'], ['2026-12-01', '100-16', -22000, 'Barge loading'],
    ['2026-12-05', '100-16', 60000, 'Vessel discharge'], ['2026-12-05', '100-16', -60000, 'Evening delivery'],
    ['2026-12-07', '30-1', 12000, 'Morning transfer'], ['2026-12-07', '30-1', -12000, 'Return transfer'],
    ['2026-12-10', '200-3', 68000, 'Shore replenishment'],
  ]) {
    const m = await post('/movements', { move_date, description, movement_type: 'BARGE', location: 'BOSTCO' });
    await post(`/movements/${m.id}/tank-legs`, { tank_id, planned_bbl });
  }
  for (const [i, [counterparty, side, grade, monthly_qty, lifted, plan, start_month]] of [
    ['Atlas Marine', 'BUY', 'LSFO', 90, 25, 20], ['Beacon Shipping', 'SELL', 'LSFO', 60, 35, 25],
    ['Coastal Fuels', 'BUY', 'HSFO', 75, 45, 75], ['Delta Refining', 'SELL', 'HSFO', 100, 60, 36],
    ['Eastport', 'BUY', 'LSFO', null, 0, 22], ['Fairway Supply', 'SELL', 'LSFO', 45, 0, 0],
    ['Gateway Marine', 'SELL', 'HSFO', 70, 15, null], ['North Quay', 'BUY', 'LSFO', 65, 0, 0, '2027-01'],
  ].entries()) {
    const stem = `ZS26119000${i}`;
    await post('/terms', { term_stem: stem, counterparty, side, grade, monthly_qty, monthly_unit: 'KB',
      start_month: start_month || '2026-10', end_month: '2027-02', tolerance_pct: 5, incoterm: 'FOB' });
    const lift = (date, qty) => post(`/terms/${stem}/schedule`, { move_date: date, contract_qty: qty, contract_unit: 'KB' });
    if (lifted) {
      const m = await lift('2026-11-09', lifted);
      await api(`/movements/${m.id}`, 'PUT', { stage: 'Actualized' });
    }
    if (plan !== 0) await lift('2026-11-28', plan);
    if (i < 5) await lift('2026-12-06', 45);
  }
  await resize(1440);
  await main.boot(`${base}/#terms`);
  await main.expect(`visible($('.contract-row')) || visible($('.toast.error')) || visible($('.terms-panel .empty'))`, 'contracts loaded');
  assert.equal(await main.evaluate(`$$('.contract-row').length`), 8,
    JSON.stringify([await main.describe(), errors, await main.evaluate(`$('#view-terms').innerText.slice(0,700)`)]));
  for (const status of ['short', 'over']) assert.equal(
    await main.evaluate(`$('.tc-book-line[data-side=BUY] .${status} b').textContent`), '45,000');
  await preview('terms');
  await widths('terms');
  await main.click(`$('.tc-book-line[data-side=BUY] .short')`);
  assert.equal(await main.evaluate(`$$('.contract-row').length`), 1);
  await main.click(`$('.tc-check')`);
  await main.expect(`visible($('.pc-table')) && $('.pc-qty').value === '45,000'`, 'shortfall routed into parcel check');
  assert.equal(await main.evaluate(`$('[aria-label="Tank grade"]').value`), 'LSFO');
  await main.click(`$('.pc-splits button')`);
  assert.equal(await main.evaluate(`$$('.pc-draw').length`), 2);
  assert.equal(await main.evaluate(`$$('.pc-draw').reduce((total, el) => total + parseFloat(el.textContent.replaceAll(',','')), 0)`), 45000);
  assert.equal(await main.evaluate(`$$('.pc-ribbon .over, .pc-ribbon .under').length`), 0);
  await main.click(`$('.pc-splits button')`);
  await main.click(`$('#route-back')`);
  await main.expect(`visible($('.tc-check')) && $$('.contract-row').length === 1`, 'retained book scope');
  await main.click(`byText('.tc-tools button','Clear filters')`);
  await main.click(`$('.contract-row.st-upcoming .tc-more summary')`);
  await main.expect(`visible($('.tc-more[open] button.danger-item')) && $('.tc-more[open] button.danger-item').getBoundingClientRect().bottom <= innerHeight`,
    'menu accessible at lower edge');
  await main.key('Escape', 27);
  await main.click(`$('.tc-cp')`);
  await main.expect(`$$('.term-lifts-grid tbody tr').length === 2`, 'selected quota only');
  await preview('lifting');
  await widths('terms');
  await main.click(`$('.contract-row .tc-actions .primary')`);
  await main.expect(`visible($('.tc-modal-balance'))`, 'quota preview');
  await main.click(`containing('.term-quick-chips button','Remaining')`);
  assert.ok(await main.evaluate(`$('.tc-modal-balance').textContent.includes('90,000 bbl · Covered')`));
  await change('.modal .form-grid select', '2026-12');
  assert.ok(await main.evaluate(`$('.tc-modal-balance').textContent.includes('Dec 2026')`));
  await change('.modal .form-grid input[type=date]', '2027-01-02');
  assert.ok(await main.evaluate(`$('.tc-modal-balance').textContent.includes('Dec 2026')`));
  await main.click(`byText('.modal button','Cancel')`);
  await main.click(`byText('.tc-views button','6 months')`);
  await preview('months');
  await widths('terms');
  await main.click(`$('.tc-matrix tbody tr:first-child td:nth-child(5) button')`);
  await main.expect(`$('.month-step input')?.value === '2026-12' && visible($('.term-lifts-grid')) &&
    $$('.term-lifts-grid tbody tr').length === 1`, 'month to lifting detail');
  await main.click(`$('.terms-search')`);
  for (const text of ['Coa', 'stal']) await main.type(text);
  assert.ok(await main.evaluate(`document.activeElement === $('.terms-search') && $$('.contract-row').length === 1`));
  await main.click(`$('#tabs [data-view=tanks]')`);
  await main.expect(`visible($('.pc-table')) && !$('.chart-panel').inert`, 'parcel check reopened');
  await change('[aria-label="Tank grade"]', '');
  assert.equal(await main.evaluate(`$$('.pc-ribbon').length`), 6);
  await preview('capacity');
  await widths('tanks');
  await main.click(`$('.pc-table [data-tank="100-16"] .pc-verdict button')`);
  await main.expect(`$('[aria-label="Ledger tank"]').value === '100-16' &&
    $('.ledger .pinned').dataset.day === '2026-12-05' && $('.ledger .pinned .inspected')?.innerText.includes('Vessel discharge')`, 'inspect limiting movement');
  await main.click(`$('.pc-table [data-tank="100-16"] td:last-child button')`);
  assert.equal(await main.evaluate(`$('.parcel-check input[type=date]').value`), '2026-12-05');
  assert.equal(await main.evaluate(`$('.pc-table [data-tank="100-16"] .pc-verdict').textContent`), 'Fits full period');
  await change('.parcel-check input[type=date]', '2026-11-25');
  await change('.pc-qty', 'bad', 'input');
  assert.equal(await main.evaluate(`$$('.pc-ribbon').length`), 0);
  await change('.pc-qty', '12k', 'input');
  await change('[aria-label="Parcel direction"]', 'out');
  await main.click(`byText('.projection-tools button', 'Utilization')`);
  await main.click(`byText('.projection-ledger button', 'Show all tanks')`);
  await change('[aria-label="Order utilization"]', 'breach');
  assert.equal(await main.evaluate(`$('.usage-table tbody tr').dataset.tank`), '30-2');
  await main.click(`$('.usage-limit .linkbtn')`);
  assert.equal(await main.evaluate(`$('[aria-label="Ledger tank"]').value`), '30-2');
  await main.click(`byText('.projection-ledger button', 'Show all tanks')`);
  await change('[aria-label="Ledger measure"]', 'room');
  await main.click(`$$('.ledger-days input')[1]`);
  assert.ok(await main.evaluate(`$$('.ledger tbody tr').length && $$('.ledger tbody tr').every(row => row.querySelector('.danger, .warning, .intraday-flag'))`));
  assert.ok(await main.evaluate(`visible($('.ledger [data-day="2026-12-07"] .intraday-flag'))`));
  assert.deepEqual(errors, []);
  console.log('PASS coverage, shortfall handoff and back, month comparison, lifting preview, capacity and ledger drilldown');
});
