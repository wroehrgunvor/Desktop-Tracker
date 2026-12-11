// Real Studio integration: run with `node tests/studio_sensitivity_browser.mjs`.
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { isolatedSmoke } from './ops_edge_driver.mjs';

await isolatedSmoke(async ({ main: page, api, base, errors }) => {
  const comps = ['Resid A', 'Cutter B', 'Cycle oil C', 'Fixed parcel'].map((label, i) => ({
    label, source_kind: 'ADHOC', input_unit: i === 3 ? 'KB' : 'BBL',
    input_qty: [3600, 3600, 1800, 1][i], source_lot: `demo-${i}`,
    is_fixed: i === 3, cost_per_bbl: [62, 70, 65, 66][i],
    specs: ['visc50', 'api', 'sulfur', 'flash'].map((key, j) => ({ key,
      value: String([[390, 40, 100, 220], [10, 25, 16, 15], [.65, .12, .40, .31], [170, 155, 181, 190]][j][i]),
      unit: ['cSt', '°API', 'wt%', '°F'][j] })),
  }));
  const b = await api('/blends', 'POST', { name: 'Four-stream sensitivity example', quantity_entry_unit: 'PCT',
    spec_profile: 'CUSTOM', custom_limits: { sulfur: { max: .5 }, tsp: { max: .1 }, visc50: { max: 380 } },
    target_total_bbl: 10000, blend_mode: 'what_if', target_date: '2026-11-25', components: comps });
  await page.send('Page.navigate', { url: `${base}/?popout=charybdis#charybdis` });
  await page.click("containing('button','Saved Blends & Templates')");
  await page.click("byText('button','Open in Studio')");
  const exact = `$('.chy-sensitivity [aria-label="Exact pool percentage"]')`;
  const apply = `byText('button','Apply preview')`;
  const mode = `$('.chy-sensitivity [aria-label="Vary by"]')`;
  const enter = (el, v, evt) => page.evaluate(`(()=>{const e=${el};e.value=${JSON.stringify(v)};e.dispatchEvent(new Event('${evt}'));return true})()`);
  const quantities = () => page.evaluate(`$$('.chy-qty-inp').map(e=>Number(e.value))`);
  await page.expect(`${exact} && Number(${exact}.value)===40 && $$('.chy-sens-volumes tbody tr').length===4`, 'modeled gross pool excludes fixed 1 kb');
  assert.equal(await page.evaluate(`${mode}.value`), 'rest');
  assert.ok(await page.evaluate(`['sulfur','visc50','api','cost_per_bbl'].every(k=>visible($('.chy-sens-metric[data-metric="'+k+'"]')))`));
  assert.deepEqual(await quantities(), [36,36,18,10]);
  // Model an exact split which is not on the 5%-point curve.
  await enter(exact, '46.25', 'input');
  assert.ok(await page.evaluate(`${apply}.disabled`));
  await page.click("byText('button','Model exact %')");
  await page.expect(`${exact}.value==='46.25' && !${apply}.disabled`, 'exact scenario returned');
  const preview = await page.evaluate(`$$('.chy-sens-volumes tbody tr td:last-child b').map(e=>e.textContent)`);
  assert.deepEqual(preview, ['4,162.5 bbl', '3,225 bbl', '1,612.5 bbl', '1,000 bbl']);
  assert.deepEqual(await quantities(), [36,36,18,10], 'preview is non-mutating');
  assert.deepEqual((await api(`/blends/${b.id}`)).raw_components.map(c=>c.input_qty), [3600,3600,1800,1]);
  if (process.env.SENSITIVITY_SCREENSHOT) {
    await page.send('Emulation.setDeviceMetricsOverride', { width: 1680, height: 1900, deviceScaleFactor: 1, mobile: false });
    await page.evaluate(`$('.chy-sensitivity').scrollIntoView({block:'center', inline:'nearest', behavior:'instant'})`);
    const clip = await page.evaluate(`(()=>{const e=$('.chy-sensitivity'); const r=e.getBoundingClientRect();
      return {x:r.x+scrollX,y:r.y+scrollY,width:r.width,height:r.height,scale:1}})()`);
    const snap = await page.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false, clip });
    await writeFile(process.env.SENSITIVITY_SCREENSHOT, Buffer.from(snap.data, 'base64'));
    await page.send('Emulation.clearDeviceMetricsOverride');
  }
  await page.click(apply);
  await page.expect(`$$('.chy-qty-inp')[0].value==='41.625'`, 'applied full-recipe vector');
  assert.deepEqual(await quantities(), [41.625,32.25,16.125,10]);
  assert.equal(await page.evaluate(`$('.chy-unit-sel').value`), 'PCT');
  await page.click("containing('button','Undo')");
  await page.expect(`${exact} && Number(${exact}.value)===40`, 'restored original recipe');
  assert.deepEqual(await quantities(), [36,36,18,10]);
  await enter(mode, 'pair', 'change');
  await page.expect(`!!$('.chy-sensitivity [aria-label="Exchange with"]') && Number(${exact}.value)===50`, 'pair uses just the two selected streams');
  await enter(exact, '75', 'input');
  assert.deepEqual(await quantities(), [36,36,18,10]);
  await page.click(apply);
  await page.expect(`$$('.chy-qty-inp')[0].value==='54'`, 'applied pair');
  assert.deepEqual(await quantities(), [54,18,18,10], 'all other streams held');
  // An old preview must not bypass a newly tightened maximum in the debounce window.
  await page.expect(`$('.chy-sens-compare').textContent.includes('Current 75%')`, 'pair recomputed');
  const cap = `$$('.chy-stream-card')[0].querySelector('input[placeholder="no cap"]')`;
  await page.evaluate(`(()=>{const e=${exact}; e.value='95';e.dispatchEvent(new Event('input'));
    const c=${cap};c.value='5500';c.dispatchEvent(new Event('input'));${apply}.click();return true})()`);
  assert.deepEqual(await quantities(), [54,18,18,10]);
  await page.expect(`${apply}.disabled && $('.chy-sens-feedback').textContent.includes('maximum')`, 'updated inventory constraint blocks apply');
  await page.click(`$$('.chy-stream-card')[0].querySelector('.chy-lock-btn')`);
  await page.expect(`!$$('.chy-sensitivity [aria-label="Vary stream"] option').some(o=>o.value==='0')`, 'pinned source excluded');

  // Heel + single incoming stream: included by default, previewable/applicable with Undo, and toggleable off.
  const heelBlend = await api('/blends', 'POST', {
    name: 'Heel plus single cutter', quantity_entry_unit: 'BBL',
    spec_profile: 'CUSTOM', custom_limits: { sulfur: { max: .5 }, visc50: { max: 380 } },
    target_total_bbl: 50000, blend_mode: 'what_if', target_date: '2026-11-25',
    components: [
      { label: 'Tank 200-7 Heel', source_kind: 'HEEL', input_unit: 'BBL', input_qty: 30000, is_fixed: true, min_bbl: 2000,
        specs: [{ key: 'visc50', value: '320', unit: 'cSt' }, { key: 'sulfur', value: '0.58', unit: 'wt%' }, { key: 'api', value: '12', unit: '°API' }] },
      { label: 'Cutter Stream', source_kind: 'ADHOC', input_unit: 'BBL', input_qty: 20000,
        specs: [{ key: 'visc50', value: '28', unit: 'cSt' }, { key: 'sulfur', value: '0.18', unit: 'wt%' }, { key: 'api', value: '24', unit: '°API' }] },
    ],
  });
  assert.ok(heelBlend.id);
  await page.click("containing('button','Saved Blends & Templates')");
  await page.expect(`$$('button').filter(b=>b.textContent.trim()==='Open in Studio').length>=2`, 'heel blend listed');
  await page.evaluate(`(()=>{
    const btn = $$('button').find(b => b.textContent.trim()==='Open in Studio' && (b.closest('.chy-saved-card, .chy-saved-item, tr, li, div')?.parentElement?.textContent || '').includes('Heel plus single cutter'));
    (btn || $$('button').filter(b=>b.textContent.trim()==='Open in Studio')[0]).click();
    return true;
  })()`);
  const heelCb = `$('.chy-sensitivity [aria-label="Include heel in sensitivity"]')`;
  await page.expect(`${heelCb} && ${heelCb}.checked && ${exact} && Number(${exact}.value)===60`, 'heel included in sensitivity by default');
  assert.ok(await page.evaluate(`$('.chy-sens-volumes tbody tr').textContent.includes('Heel · Varied')`));
  await enter(exact, '40', 'input');
  await page.expect(`!${apply}.disabled`, '40% heel scenario feasible');
  await page.click(apply);
  await page.expect(`$$('.chy-qty-inp')[0].value==='20000' && $$('.chy-qty-inp')[1].value==='30000'`, 'applied heel + cutter split');
  await page.click("containing('button','Undo')");
  await page.expect(`$$('.chy-qty-inp')[0].value==='30000' && $$('.chy-qty-inp')[1].value==='20000'`, 'undo restored heel volume');
  await page.evaluate(`(()=>{const c=${heelCb}; c.checked=false; c.dispatchEvent(new Event('change')); return true})()`);
  await page.expect(`!${heelCb}.checked && $('.chy-sensitivity').textContent.includes("Enable 'Include heel'")`, 'unchecking Include heel holds heel fixed');

  assert.deepEqual(errors, []);
  console.log('Studio: multi-stream preview, exact percentage, no mutation before Apply, undo, pair, pinned lot, heel sensitivity and stale scenario guards passed.');
});
