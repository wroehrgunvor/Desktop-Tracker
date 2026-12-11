// Run on Windows with `node tests/board_layout_browser.mjs`. Only the isolated
// test database and temporary Edge profile from ops_edge_driver are used.
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { isolatedSmoke } from './ops_edge_driver.mjs';

await isolatedSmoke(async ({ base, api, main, errors }) => {
  const resize = width => main.send('Emulation.setDeviceMetricsOverride', {
    width, height: width < 1500 ? 768 : 980, deviceScaleFactor: 1, mobile: false,
  });
  async function preview(name) {
    if (!process.argv.includes('--preview')) return;
    const { data } = await main.send('Page.captureScreenshot', { format: 'png' });
    const file = join(tmpdir(), `scylla-${name}-${process.pid}.png`);
    await writeFile(file, Buffer.from(data, 'base64'), { flag: 'wx' });
    console.log(file);
  }
  await main.boot(`${base}/`);
  assert(await main.evaluate(`visible($('.first-movement'))`));
  await preview('empty');
  await api('/gauges/batch', 'POST', {
    gauge_date: '2026-10-31',
    entries: [21000, 19000, 66000, 67000, 106000, 132000].map((gauged_bbl, i) => ({
      tank_id: ['30-1', '30-2', '100-14', '100-16', '200-3', '200-7'][i], gauged_bbl,
    })),
  });
  for (const [move_date, description, tank_id, planned_bbl, movement_type, transport] of [
    ['2026-11-24', 'Shore transfer', '100-16', -12000, 'TANK TRANSFER', 'Line 6'],
    ['2026-11-25', 'Barge receipt', '30-1', 9000, 'BARGE', 'Test barge A'],
    ['2026-11-25', 'Dock delivery', '30-2', -16000, 'BARGE', 'Test barge B'],
    ['2026-11-26', 'Vessel discharge', '200-7', 28000, 'VESSEL', 'Test vessel'],
  ]) {
    const movement = await api('/movements', 'POST', { move_date, description, movement_type, transport, location: 'BOSTCO' });
    await api(`/movements/${movement.id}/tank-legs`, 'POST', { tank_id, planned_bbl });
  }
  await main.boot(`${base}/`);
  assert.equal(await main.evaluate(`$$('.tank-card .tank-gauge .min-mark').length`), 6);
  assert.equal(await main.evaluate(`$('.tank-card.over .pct').textContent`), '105%');
  assert.equal(await main.evaluate(`$('.tank-card.under .pct').textContent`), '11%');
  assert.equal(await main.evaluate(`$('.first-movement')`), null);
  for (const width of [1920, 1600, 1440, 1366, 1280, 1120, 980, 768, 420]) {
    await resize(width);
    if (width === 1440) await preview('board');
    const clipped = await main.evaluate(`$$('.topbar, .tank-card, .tank-strip, .filters, .issue-bar, #view-board, .me-date .c, .me-type .c').filter(
      e => e.scrollWidth > e.clientWidth + 1).map(e => [e.className,e.clientWidth,e.scrollWidth])`);
    assert.deepEqual(clipped, [], `overflow outside schedule at ${width}: ${JSON.stringify(clipped)}`);
    if (width >= 1280) {
      assert(await main.evaluate(`$('#tabs').scrollWidth <= $('#tabs').clientWidth`), `navigation at ${width}`);
      assert(await main.evaluate(`$('.filters').offsetHeight < 60`), `filters wrap at ${width}`);
    }
  }
  await resize(1366);
  await main.click(`$('.tank-card.over')`);
  assert(await main.evaluate(`$('.tank-card.over').ariaPressed === 'true' && $$('tr[data-id]').length === 1`));
  assert(await main.evaluate(`document.activeElement === $('.tank-card.over')`), 'filter retained focus');
  // Native button activation needs a keypress, not just a raw keydown.
  await main.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, text: '\r' });
  await main.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
  await main.expect(`$$('tr[data-id]').length === 4`, 'Enter clears focused tank filter');
  await main.click(`$('.action-filter')`);
  assert(await main.evaluate(`$('.action-filter').ariaPressed === 'true' &&
    Number($('.action-filter b').textContent) === $$('tr[data-id]').length`));
  await main.click(`$('.action-filter')`);
  for (const view of ['tanks', 'terms', 'coas', 'charybdis', 'terminal', 'board']) {
    await main.click(`$('#tabs [data-view=${view}]')`);
    assert(await main.evaluate(`$('#tabs [aria-current]').dataset.view === '${view}' &&
      visible($('#view-${view}')) && visible($('#btn-export svg'))`), `navigation to ${view}`);
    if (view === 'tanks') {
      await main.expect(`visible($('.usage-table'))`, 'tank utilization');
      const turns = `$('.usage-table [data-tank="30-2"] .usage-turns span').textContent`;
      assert.equal(await main.evaluate(turns), '0.87×'); // 16,000 / ((25 × 19,000 + 3,000) / 26)
      assert.equal(await main.evaluate(`$('.usage-table tfoot small').textContent`), '5 tanks');
      assert.equal(await main.evaluate(`$$('.usage-delta').length`), 0, 'no comparisons with incomplete history');
      await main.click(`byText('.usage-heading button', '7d')`);
      assert.equal(await main.evaluate(turns), '0.96×');
      assert.equal(await main.evaluate(`$('[data-tank="30-2"] .usage-turns .usage-delta').textContent`), '+0.96×');
      await preview('utilization');
      for (const width of [1920, 1366, 1024, 768, 420]) {
        await resize(width);
        assert(await main.evaluate(`$('#view-tanks').scrollWidth <= $('#view-tanks').clientWidth`), `projection at ${width}`);
      }
      await resize(1366);
      await main.click(`$('.usage-trend')`);
      await main.expect(`visible($('.usage-basis.forecast'))`, 'trend pinned a future date');
      await main.click(`byText('.usage-heading button', 'Today')`);
      await main.click(`$('.ledger-days input')`);
      assert.equal(await main.evaluate(turns), '0.96×', 'ledger filters do not remove quiet days from averages');
      await main.click(`byText('.projection-tools button', 'Limits')`);
      await main.expect(`visible($('.mini-chart'))`, 'original tank limits view');
      await main.click(`byText('.projection-tools button', 'Utilization')`);
      await main.click(`$('.usage-table tbody button')`);
      await main.expect(`visible($('.tank-history'))`, 'tank history drilldown');
      await main.key('Escape', 27);
      await main.expect(`visible($('.usage-table'))`, 'back to utilization');
    }
  }
  assert.deepEqual(errors, []);
  console.log('PASS board layout, gauge limits, filters and navigation');
});
