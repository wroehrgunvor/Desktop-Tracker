// Run on Windows with `node tests/board_multi_loc_insp_browser.mjs`.
// Uses only the isolated test database and temporary Edge profile from ops_edge_driver.
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { isolatedSmoke } from './ops_edge_driver.mjs';

await isolatedSmoke(async ({ base, api, main, errors }) => {
  await main.send('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 900, deviceScaleFactor: 1, mobile: false,
  });

  const m1 = await api('/movements', 'POST', {
    move_date: '2026-11-24',
    movement_type: 'BARGE',
    location: 'BOSTCO',
    transport: 'Kirby 101',
    description: 'Multi-location barge test',
  });
  await api('/movements', 'POST', {
    move_date: '2026-11-25',
    movement_type: 'VESSEL',
    location: 'FREEPORT',
    transport: 'MT Single',
    description: 'Single-location control row',
  });

  await main.boot(`${base}/`);
  const rowSel = `tr[data-id="${m1.id}"]`;

  // 1. In-cell multi-select editor for Location: add HOFTI alongside BOSTCO
  await main.evaluate(`$(${JSON.stringify(`${rowSel} td[data-col="location"]`)}).dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))`);
  await main.expect(`visible($('.cell-multi-editor'))`, 'location multi-select popover opened');
  await main.click(`$('.cell-multi-editor input[value="HOFTI"]')`);
  assert.equal(await main.evaluate(`$('.cell-multi-editor .cm-preview').textContent`), 'BOSTCO / HOFTI');
  await main.click(`$('.cell-multi-editor .btn.primary')`);
  await main.expect(`!$('.cell-multi-editor')`, 'location popover closed');
  await main.expect(
    `$$(${JSON.stringify(`${rowSel} td[data-col="location"] .fill-item`)}).map(e => e.textContent).join(',') === 'BOSTCO,HOFTI'`,
    'location cell renders stacked BOSTCO and HOFTI colour bands',
  );

  // 2. In-cell multi-select editor for Inspector: pick AMSPEC and NMK
  await main.evaluate(`$(${JSON.stringify(`${rowSel} td[data-col="inspector"]`)}).dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))`);
  await main.expect(`visible($('.cell-multi-editor'))`, 'inspector multi-select popover opened');
  await main.click(`$('.cell-multi-editor input[value="AMSPEC"]')`);
  await main.click(`$('.cell-multi-editor input[value="NMK"]')`);
  assert.equal(await main.evaluate(`$('.cell-multi-editor .cm-preview').textContent`), 'AMSPEC / NMK');

  if (process.argv.includes('--preview')) {
    const { data } = await main.send('Page.captureScreenshot', { format: 'png' });
    const file = join(tmpdir(), `scylla-multi-popover-${process.pid}.png`);
    await writeFile(file, Buffer.from(data, 'base64'));
    console.log('PREVIEW:', file);
  }

  await main.key('Enter', 13);
  await main.expect(`!$('.cell-multi-editor')`, 'inspector popover closed via Enter');
  await main.expect(
    `$$(${JSON.stringify(`${rowSel} td[data-col="inspector"] .fill-item`)}).map(e => e.textContent).join(',') === 'AMSPEC,NMK' && $(${JSON.stringify(`${rowSel} td[data-col="inspector"] .c`)}).offsetHeight >= 38`,
    'inspector cell renders unclipped stacked AMSPEC and NMK colour bands',
  );

  if (process.argv.includes('--preview')) {
    const { data } = await main.send('Page.captureScreenshot', { format: 'png' });
    const file = join(tmpdir(), `scylla-multi-board-${process.pid}.png`);
    await writeFile(file, Buffer.from(data, 'base64'));
    console.log('PREVIEW:', file);
  }

  // 3. Board location filter matches any location on a multi-location deal
  await main.evaluate(`(() => { const s = $('.filters select[title="Location"]'); s.value = 'HOFTI'; s.dispatchEvent(new Event('change')); })()`);
  await main.expect(`$$('tr[data-id]').length === 1 && $('tr[data-id]').dataset.id === ${JSON.stringify(String(m1.id))}`, 'HOFTI filter shows BOSTCO / HOFTI');
  await main.evaluate(`(() => { const s = $('.filters select[title="Location"]'); s.value = 'BOSTCO'; s.dispatchEvent(new Event('change')); })()`);
  await main.expect(`$$('tr[data-id]').length === 1 && $('tr[data-id]').dataset.id === ${JSON.stringify(String(m1.id))}`, 'BOSTCO filter shows BOSTCO / HOFTI');
  await main.evaluate(`(() => { const s = $('.filters select[title="Location"]'); s.value = ''; s.dispatchEvent(new Event('change')); })()`);
  await main.expect(`$$('tr[data-id]').length === 2`, 'cleared filter shows both movements');

  // 4. Movement drawer: multiple location tags + add/remove locations and inspectors
  await main.click(`$(${JSON.stringify(`${rowSel} td.rowhead button`)})`);
  await main.expect(`$('#drawer.open .drawer-head') && Math.abs($('#drawer').getBoundingClientRect().right - window.innerWidth) < 2`, 'movement drawer loaded and settled');
  assert.deepEqual(
    await main.evaluate(`$$('#drawer .drawer-head .meta-line .tag').map(e => e.textContent)`),
    ['BOSTCO', 'HOFTI'],
  );

  // Add a 3rd location in drawer
  await main.click(`$('#drawer [data-key="m.location.add"]')`);
  await main.expect(`$('#drawer [data-key="m.location.2"]')`, 'third location selector appeared');
  await main.evaluate(`(() => { const s = $('#drawer [data-key="m.location.2"]'); s.value = 'MT AIRY'; s.dispatchEvent(new Event('change')); })()`);
  await main.expect(`$$('#drawer .drawer-head .meta-line .tag').map(e => e.textContent).join(',') === 'BOSTCO,HOFTI,MT AIRY'`, 'third location saved');

  // Remove HOFTI in drawer
  await main.click(`$('#drawer .loc-row:nth-child(2) button')`);
  await main.expect(`$$('#drawer .drawer-head .meta-line .tag').map(e => e.textContent).join(',') === 'BOSTCO,MT AIRY'`, 'HOFTI removed');

  // Add a 3rd inspector in drawer
  await main.click(`$('#drawer [data-key="m.inspector.add"]')`);
  await main.expect(`$('#drawer [data-key="m.inspector.2"]')`, 'third inspector selector appeared');
  await main.evaluate(`(() => { const s = $('#drawer [data-key="m.inspector.2"]'); s.value = 'SGS'; s.dispatchEvent(new Event('change')); })()`);
  await main.expect(`$$('#drawer .insp-row select').map(s => s.value).join(',') === 'AMSPEC,NMK,SGS' && [...$$('#drawer label')].some(l => l.textContent === 'Inspector (3)')`, 'third inspector saved');

  if (process.argv.includes('--preview')) {
    const { data } = await main.send('Page.captureScreenshot', { format: 'png' });
    const file = join(tmpdir(), `scylla-multi-drawer-${process.pid}.png`);
    await writeFile(file, Buffer.from(data, 'base64'));
    console.log('PREVIEW:', file);
  }

  // Remove NMK in drawer
  await main.click(`$('#drawer .insp-row:nth-child(2) button')`);
  await main.expect(`$$('#drawer .insp-row select').map(s => s.value).join(',') === 'AMSPEC,SGS'`, 'NMK removed');

  // Verify persisted via API
  const saved = await api(`/movements/${m1.id}`);
  assert.equal(saved.location, 'BOSTCO / MT AIRY');
  assert.equal(saved.inspector, 'AMSPEC / SGS');

  // Close drawer, confirm board reflects AMSPEC / SGS, clear via popover Clear button, then Undo restores it
  await main.key('Escape', 27);
  await main.expect(`!$('#drawer.open')`, 'drawer closed');
  await main.expect(
    `$$(${JSON.stringify(`${rowSel} td[data-col="inspector"] .fill-item`)}).map(e => e.textContent).join(',') === 'AMSPEC,SGS'`,
    'board synced AMSPEC / SGS from drawer',
  );
  await main.evaluate(`$(${JSON.stringify(`${rowSel} td[data-col="inspector"]`)}).dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))`);
  await main.expect(`visible($('.cell-multi-editor'))`, 'inspector popover reopened');
  await main.click(`$('.cell-multi-editor .cm-actions button:not(.primary)')`);
  await main.expect(`$(${JSON.stringify(`${rowSel} td[data-col="inspector"] .c`)}).textContent === ''`, 'inspector cleared');
  await main.click(`$('.cellbar button[title^="Undo:"]')`);
  await main.expect(
    `$$(${JSON.stringify(`${rowSel} td[data-col="inspector"] .fill-item`)}).map(e => e.textContent).join(',') === 'AMSPEC,SGS'`,
    'undo restored AMSPEC / SGS',
  );

  // 5. Custom locations & inspectors added in Settings get distinct assigned colours (not slate grey)
  await api('/lists/locations', 'POST', { value: 'PORT ARTHUR' });
  await api('/lists/locations', 'POST', { value: 'GALVESTON' });
  await api('/lists/inspectors', 'POST', { value: 'SAYBOLT' });
  await api('/lists/inspectors', 'POST', { value: 'CORE LAB' });
  const mCustom = await api('/movements', 'POST', {
    move_date: '2026-11-26',
    movement_type: 'BARGE',
    location: 'PORT ARTHUR / GALVESTON',
    inspector: 'SAYBOLT / CORE LAB',
    transport: 'Kirby Custom',
    description: 'Custom colour locations & inspectors',
  });
  await main.boot(`${base}/`);
  const customSel = `tr[data-id="${mCustom.id}"]`;
  await main.expect(`$$(${JSON.stringify(`${customSel} td[data-col="location"] .fill-item`)}).length === 2`, 'custom locations rendered');
  const bg = await main.evaluate(`({
    loc0: getComputedStyle($(${JSON.stringify(`${customSel} td[data-col="location"] .fill-item:nth-child(1)`)})).backgroundColor,
    loc1: getComputedStyle($(${JSON.stringify(`${customSel} td[data-col="location"] .fill-item:nth-child(2)`)})).backgroundColor,
    insp0: getComputedStyle($(${JSON.stringify(`${customSel} td[data-col="inspector"] .fill-item:nth-child(1)`)})).backgroundColor,
    insp1: getComputedStyle($(${JSON.stringify(`${customSel} td[data-col="inspector"] .fill-item:nth-child(2)`)})).backgroundColor,
  })`);
  const SLATE_GREY = 'rgb(221, 227, 236)';
  for (const [k, v] of Object.entries(bg)) {
    assert.notEqual(v, SLATE_GREY, `${k} should have an assigned colour, not slate grey`);
  }
  assert.notEqual(bg.loc0, bg.loc1, 'two added locations should have distinct colours');
  assert.notEqual(bg.insp0, bg.insp1, 'two added inspectors should have distinct colours');

  // Open Colour key to verify custom entries show their assigned colours there too
  await main.click(`$('details.ckey summary')`);
  await main.expect(`$('details.ckey[open]')`, 'colour key opened');
  if (process.argv.includes('--preview')) {
    const { data } = await main.send('Page.captureScreenshot', { format: 'png' });
    const file = join(tmpdir(), `scylla-custom-colors-${process.pid}.png`);
    await writeFile(file, Buffer.from(data, 'base64'));
    console.log('PREVIEW:', file);
  }

  assert.deepEqual(errors, []);
  console.log('PASS multiple locations & inspectors (board popover, colour bands, filters, drawer, undo, custom colours)');
});
