// Real Studio integration: run with `node tests/studio_staged_browser.mjs`.
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { isolatedSmoke } from './ops_edge_driver.mjs';

await isolatedSmoke(async ({ main: page, base, errors, api }) => {
  const click = text => page.click(`byText('button',${JSON.stringify(text)})`);
  const expect = (condition, label) => page.expect(condition, label);
  const resize = width => page.send('Emulation.setDeviceMetricsOverride', { width, height: 900, deviceScaleFactor: 1, mobile: false });
  const quote = `$('.sp-stat strong')?.textContent`;
  const values = `$$('.chy-staged-cell-inp').map(e=>e.value)`;
  const paste = text => page.evaluate(`(() => {
    const data = new DataTransfer();
    data.setData('text/plain', ${JSON.stringify(text)});
    $('.chy-staged-cell-inp').dispatchEvent(new ClipboardEvent('paste', {clipboardData:data, cancelable:true}));
    return true;
  })()`);
  await page.send('Page.navigate', { url: `${base}/?popout=charybdis#charybdis` });
  await click('Staged Plan');
  await expect(`${quote} === '2 / 3' && $('.sp-alert').innerText.includes('Sulfur')`, 'example shows actual blocker');
  await expect(`$('.sp-tools').innerText.includes('Example') && byText('button','Save linked blends').disabled`, 'example labelled, invalid save blocked');
  const desk = await page.evaluate(values);
  assert.equal(desk.length, 27);
  const auto = `$('.sp-tools input[type=checkbox]')`;
  assert(await page.evaluate(`${auto}.checked`));
  await page.click(auto);
  await page.click(`$('.chy-staged-draw-matrix input')`);
  await page.type('22k');
  await expect(`$('.sp-alert')?.textContent.includes('exact target')`, 'quantity gap visible on sheet');
  await page.key('=', 187);
  await expect(`${values}[9] === '26000' && ${quote} === '2 / 3'`, 'fill only outstanding parcel demand');
  await page.key('Enter', 13);
  assert.deepEqual(await page.evaluate(values), desk);
  for (const width of [1366, 960, 460, 1600]) {
    await resize(width);
    assert(await page.evaluate(`$('#view-charybdis').scrollWidth <= $('#view-charybdis').clientWidth + 1`), `page fits ${width}`);
    if (width >= 1366) assert(await page.evaluate(`$$('.sp-scroll').every(e=>e.scrollWidth <= e.clientWidth + 1)`), 'desktop tables fit');
  }
  await page.click(`$('.sp-parcels tbody tr:nth-child(2) td:nth-child(9) button')`);
  await expect(`$('.modal').innerText.includes('Sulfur') && $('.modal').innerText.includes('Recipe')`, 'labelled parcel recipe and checks');
  await click('Close');
  await click('+ Custom');
  await expect(`document.activeElement === $('.sp-parcels tr:last-child input')`, 'new parcel ready to type');
  await page.type('8k');
  await expect(`${quote}?.endsWith('/ 4') && document.activeElement.value === '8k'`, 'typing and focus survive quote');
  await page.click(`$('.sp-parcels tbody tr:last-child .sp-link')`);
  await page.click(`$('.modal input[type=number]')`);
  await page.evaluate(`$('.modal input[type=number]').select()`);
  await page.type('0.8');
  await click('Update parcel');
  await expect(`$('.sp-parcels tbody tr:last-child').innerText.includes('0.80%')`, 'custom sulfur target applied');
  await page.click(`$('.sp-parcels tbody tr:last-child .sp-link')`);
  await click('Remove parcel');
  assert.deepEqual(await page.evaluate(values), desk);

  await click('Optimize');
  await expect(`${quote} === '3 / 3' && $('.sp-preview')?.innerText.includes('margin vs current') && !!$('.sp-change')`, 'priced, feasible preview');
  assert.equal(await page.evaluate(`!!byText('button','Save linked blends')`), false);
  // Read the actual download in the isolated browser rather than creating files on the desk.
  await page.evaluate(`(() => {
    document.addEventListener('click', function record(e) {
      if (!e.target.download) return;
      e.preventDefault();
      document.removeEventListener('click', record, true);
      window.exportName = e.target.download;
      fetch(e.target.href).then(r => r.text()).then(text => {window.exportText = text;});
    }, true);
    return true;
  })()`);
  await page.click(`$('#btn-export')`);
  await expect(`window.exportName?.includes('Proposal') && ['Parcels','Transfers','Tanks','Checks','Proposed bbl','USGC_NO6_10','1.0% No. 6','unverified'].every(x=>window.exportText?.includes(x))`, 'proposal workbook, not the hidden Studio draft');
  await click('Compare');
  await expect(`$('.chy-staged-compare-tbl').innerText.includes('Direct only') && $('.modal').innerText.includes('Proposed bbl')`, 'three-way comparison and transfer deltas');
  await click('Close');
  await click('Back to current');
  assert.deepEqual(await page.evaluate(values), desk);
  await click('View proposal');
  await click('Apply routes');
  assert.notDeepEqual(await page.evaluate(values), desk);
  if (process.env.STAGED_SCREENSHOT) {
    await page.send('Emulation.setDeviceMetricsOverride', { width: 1450, height: 965, deviceScaleFactor: 1, mobile: false });
    await page.evaluate(`(() => { $$('.toast-x').forEach(b=>b.click()); $('#view-charybdis').scrollTop = 0; return true; })()`);
    const { data } = await page.send('Page.captureScreenshot', { format: 'png' });
    await writeFile(process.env.STAGED_SCREENSHOT, Buffer.from(data, 'base64'));
  }
  const usedTanks = await page.evaluate(`(() => {
    const cells = ${values};
    return [0,1,2].filter(i => [0,1,2].some(j => cells[3*j+i] || cells[9+3*i+j])).length;
  })()`);
  await click('Save linked blends');
  await expect(`$('.modal').innerText.includes('example data')`, 'save confirms sample provenance');
  await click('Create linked blends');
  await expect(`$$('.chy-track-name').filter(visible).length === ${3 + usedTanks}`, 'only active tanks and outgoing records');
  assert.equal((await api('/blends')).blends.filter(b => b.blend_mode === 'inline_out').length, 3);
  await click('Staged Plan');
  await click('Undo');
  assert.deepEqual(await page.evaluate(values), desk);

  await click('New plan');
  await click('Two tanks · cutter study');
  await expect(`$$('.chy-staged-cell-inp').length === 8`, 'two-tank sheet with shore loops');
  const small = await page.evaluate(values);
  await paste('4k\t0\r\n11k\t15k');
  await expect(`$('.sp-alert')?.innerText.includes('Sulfur')`, 'paste triggers off-spec result');
  assert.deepEqual((await page.evaluate(values)).slice(0, 4), ['4,000', '', '11,000', '15,000']);
  await paste('100\tbad');
  assert.equal((await page.evaluate(values))[0], '4,000');
  await click('Undo');
  assert.deepEqual(await page.evaluate(values), small);
  await click('Optimize');
  await click('Apply routes');
  await expect(`${quote} === '1 / 1'`, 'single-parcel optimization');

  await click('New plan');
  await click('Start empty');
  await page.click(auto);
  await expect(`!$('.sp-parcels') && byText('button','Optimize').disabled && !$('.sp-tools').innerText.includes('Example')`, 'no sample cargo in a blank study');
  await click('+ Live tanks');
  await expect(`$('.modal')?.innerText.includes('Add shore tanks')`, 'live selection for plan date');
  await click('Cancel');
  await click('+ 1.0% No. 6');
  await page.type('25k');
  await expect(`${quote} === '0 / 1' && $('.sp-parcels').innerText.includes('USGC_NO6_10')`, 'fresh 1% order without demo amounts');
  await click('+ Spot / COA');
  await page.click(`$('.modal textarea')`);
  await page.type('API 15, Visc 50C 150, S 0.80, Flash 180F, Pour 40F');
  await click('+ Add to Blend');
  await expect(`$('.sp-preview')?.innerText.includes('25,000 bbl shore loop') && ${quote} === '0 / 1'`, 'auto suggests direct route without changing the ledger');
  assert.deepEqual(await page.evaluate(values), ['']);
  await click('Apply routes');
  await expect(`${quote} === '1 / 1' && ${values}[0] === '25,000'`, 'direct allocation applied without any tank');
  await page.click(`$('.chy-staged-matrix tbody .sp-link')`);
  await page.click(`$('.modal input[type=checkbox]')`);
  await click('Update supply');
  await expect(`!$('.chy-staged-draw-matrix') && byText('button','Optimize').disabled`, 'opt-out removes direct path');
  await click('+ Custom tank');
  await click('Add tank');
  await expect(`$('.sp-preview')?.innerText.includes('25,000 bbl from tanks')`, 'auto routes a restricted supply through the selected tank');
  await click('Apply routes');
  assert.deepEqual(await page.evaluate(values), ['25,000', '25,000']);

  const move = await api('/movements', 'POST', { move_date:'2026-12-22', movement_type:'BARGE', location:'BOSTCO' });
  await api(`/movements/${move.id}/deals`, 'POST', { side:'SELL', counterparty:'Test Buyer', grade:'LSFO', contract_unit:'BBL', contract_qty:14000 });
  const lot = await api('/movements', 'POST', { move_date:'2026-12-21', movement_type:'BARGE', location:'BOSTCO' });
  await api(`/movements/${lot.id}/deals`, 'POST', { side:'BUY', counterparty:'Test Supplier', grade:'LSFO', contract_unit:'BBL', contract_qty:8000 });
  await page.click(`$('.sp-parcels tbody .sp-link')`);
  await click('Remove parcel');
  await click('+ Scheduled sales');
  await page.click(`$('.modal tbody input[type=checkbox]')`);
  await page.evaluate(`$('.modal tbody select').value = 'USGC_NO6_10'`);
  await click('Add sales');
  await expect(`$('.sp-parcels tbody input')?.value === '14,000' && $('.sp-preview')?.innerText.includes('14,000 bbl from tanks')`, 'scheduled sale supplies volume and triggers automatic proposal');
  await page.click(`$('.chy-staged-draw-matrix input')`);
  await page.type('12k');
  await expect(`!$('.sp-preview') && $('.sp-alert')?.textContent.includes('exact target')`, 'manual routing invalidates suggestion');
  await click('+ Cargo / blend');
  await expect(`$('.modal').innerText.includes('Test Supplier') && !$('.modal').innerText.includes('Test Buyer')`, 'incoming list excludes sale-only cargoes');
  await click('+ Add Parcel');
  await expect(`$('.chy-staged-draw-matrix').innerText.includes('Shore loop') && !!byText('button','View proposal')`, 'scheduled purchase is shore-loop eligible and re-optimizes with a tank and a sale selected');
  assert.deepEqual(errors, []);
  console.log('Staged Plan: sheet, preview, save, undo, automatic shore loops, tank routing and scheduled sales passed.');
});
