// node tests/studio_quantity_browser.mjs — real Studio, HTTP API, disposable DB and Edge profile.
import assert from 'node:assert/strict';
import { isolatedSmoke, until } from './ops_edge_driver.mjs';

await isolatedSmoke(async ({ main: page, base, api, errors }) => {
  const date = '2026-11-25';
  const tanks = ['30-1', '100-16', '200-3'];
  await api('/gauges/batch', 'POST', { gauge_date: date, entries: tanks.map((tank_id, i) =>
    ({ tank_id, gauged_bbl: [29470, 95816, 194749][i] })) });
  const blend = await api('/blends', 'POST', {
    name: 'Synthetic mixed-unit recipe', blend_mode: 'inline_out', target_total_bbl: 45000,
    spec_profile: 'CUSTOM', custom_limits: { sulfur: { max: 1 } }, target_date: date,
    components: tanks.map((tank_id, i) => ({
      source_kind: 'TANK', tank_id, label: tank_id, source_lot: `synthetic-${i}`,
      specs: [{ key: 'sulfur', value: '.4', unit: 'wt%' }, { key: 'api', value: '18.452', unit: '°API' }],
      input_unit: ['PCT', 'PCT', 'BBL'][i], input_qty: [32.25, 12.75, 39230][i],
      max_bbl: [28470, 93816, 191749][i], cost_per_bbl: 20 + i,
    })),
  });
  const boot = async () => {
    await page.send('Page.navigate', { url: 'about:blank' });
    await page.expect(`location.href==='about:blank'`, 'old Studio closed');
    await page.send('Page.navigate', { url: `${base}/?popout=charybdis#charybdis` });
    await page.click("containing('button','Saved Blends & Templates')");
    await page.click("byText('button','Open in Studio')");
    await page.expect(`visible($('.chy-stream-name')) && $$('.chy-stream-card').length===3 && $('.chy-stream-name').value==='30-1'`, 'opened fixture');
  };
  const q = i => `$$('.chy-qty-inp')[${i}]`;
  const texts = () => page.evaluate(`$$('.chy-qty-inp').map(e=>Number(e.value))`);
  const select = u => page.evaluate(`(()=>{const e=$('.chy-unit-sel');e.value='${u}';e.dispatchEvent(new Event('change'));return e.value})()`);
  const edit = async (i, ...parts) => {
    await page.click(q(i)); await page.evaluate(`${q(i)}.select()`);
    for (const part of parts) await page.type(part);
  };
  const waitTotal = text => page.expect(`$('[data-role="alloc-badge"]').textContent.includes('${text}')`, text);
  await boot();
  assert.equal(await page.evaluate(`$('.chy-unit-sel').value`), 'PCT');
  for (const u of ['MT', 'KB', 'PCT', 'BBL', 'MT', 'BBL']) await select(u);
  assert.deepEqual(await texts(), [14512.5, 5737.5, 39230], 'switching does not repair or reinterpret historical draws');
  await select('PCT');
  await edit(0, '3', '2', '.');
  await waitTotal('Target Matched');
  assert.equal(await page.evaluate(`${q(0)}===document.activeElement && ${q(0)}.value==='32.'`), true);
  await page.type('25');
  await edit(1, '.', '1'); // intermediate 0.1%, then replace with final value
  await edit(1, '1', '2', '.', '7', '5');
  await waitTotal('Target Matched');
  assert.deepEqual(await texts(), [32.25, 12.75, 55]);
  await page.expect(`$$('[data-role="bbl"]')[2].textContent==='24,750 bbl'`, 'correct balance in derived bbl readout');
  const setCap = cap => page.evaluate(`(()=>{const e=$$('.chy-stream-card')[2].querySelector('input[placeholder="no cap"]');
    e.value=${cap};e.dispatchEvent(new Event('input'));return true})()`);
  await setCap(25000);
  await edit(1, '1');
  assert.ok((await texts())[0] > 32.25, 'intermediate digit temporarily exhausted the balance tank');
  await page.type('2.75');
  assert.deepEqual(await texts(), [32.25, 12.75, 55], 'intermediate capacity spill did not stick');
  await setCap(191749);
  // Hold a real server response until *after* input and *before* the 90ms debounce.
  await page.evaluate(`(()=>{const f=window.fetch;window.fetch=async(...a)=>{
    const r=await f(...a);if(String(a[0]).endsWith('/calc/evaluate')&&!window.releaseOld){
      await new Promise(resolve=>{window.releaseOld=resolve});}return r;
  };window.undoFetch=()=>{window.fetch=f};return true})()`);
  await edit(1, '20');
  await page.expect(`typeof window.releaseOld==='function'`, 'older evaluation pending');
  await page.evaluate(`(()=>{window.oldShown=false;new MutationObserver(()=>{
    if($$('[data-role="bbl"]')[1]?.textContent==='9,000 bbl')window.oldShown=true;
  }).observe($('.chy-stream-list'),{subtree:true,childList:true});
  const e=${q(1)};e.value='12.75';e.dispatchEvent(new Event('input'));window.releaseOld();window.undoFetch();return true})()`);
  await page.expect(`$$('[data-role="bbl"]')[2].textContent==='24,750 bbl'`, 'newer evaluation visible');
  await edit(1, '.');
  await page.key('Tab', 9);
  assert.deepEqual(await texts(), [32.25, 12.75, 55], 'incomplete number is not zero');
  assert.equal(await page.evaluate(`window.oldShown`), false, 'obsolete response never painted');
  await page.click("byText('button','Save Potential')");
  const saved = await until('saved snapshot', async () => {
    const b = await api(`/blends/${blend.id}`);
    return b.quantity_entry_unit === 'PCT' && b;
  });
  assert.deepEqual(saved.components.map(c => c.volume_bbl), [14512.5, 5737.5, 24750]);
  assert.deepEqual(saved.raw_components.map(c => c.source_lot), ['synthetic-0','synthetic-1','synthetic-2']);
  await boot();
  assert.deepEqual(await texts(), [32.25, 12.75, 55]);
  await page.click("byText('button','25% Tgt')");
  await page.evaluate(`(()=>{let s=$$('.chy-vol-slider')[1];s.value=9000;s.dispatchEvent(new Event('input'));return true})()`);
  assert.deepEqual(await texts(), [25, 20, 55], 'barrel presets and sliders are projected into shared entry units');
  await page.click("containing('button.chy-tank-chip','30-2')");
  assert.equal(await page.evaluate(`$$('.chy-qty-group').every(g=>g.textContent.trim()==='%') && $$('.chy-qty-inp').length===4`), true);
  await page.click(`$$('button[title="Remove stream"]')[3]`);
  await page.click("byText('button','⚡ Optimize')");
  await page.expect(`$$('button').some(b=>visible(b)&&b.textContent.includes('Undo'))`, 'optimization applied');
  assert.equal(await page.evaluate(`$$('.chy-qty-group').every(g=>g.textContent.trim()==='%')`), true);
  await page.click("containing('button','Undo')");
  assert.deepEqual(await texts(), [25, 20, 55]);
  // A rail count is not a suitable unit for a tank. It stays a secondary
  // rail-only input, including a non-default car size, across shared modes.
  const rail = await api('/blends', 'POST', { name: 'Synthetic rail lot', target_date: date,
    quantity_entry_unit: 'PCT', target_total_bbl: null, blend_mode: 'inline_out', components: [
      { label: 'Cars', source_kind: 'RAIL', input_unit: 'CARS', input_qty: 3, bbl_per_unit: 610 },
      { label: 'Tank', source_kind: 'TANK', tank_id: '30-1', input_unit: 'KB', input_qty: 4.5 },
  ] });
  await page.send('Page.navigate', { url: 'about:blank' });
  await page.expect(`location.href==='about:blank'`, 'close tank study');
  await page.send('Page.navigate', { url: `${base}/?popout=charybdis#charybdis` });
  await page.click("containing('button','Saved Blends & Templates')");
  await page.click(`$$('.chy-track-name').find(e=>e.textContent==='Synthetic rail lot')?.parentNode.querySelector('button.primary')`);
  await page.expect(`$$('.chy-qty-inp').length===2 && !!$('.chy-car-count')`, 'opened rail recipe');
  assert.deepEqual(await texts(), [3.66, 9]);
  assert.equal(await page.evaluate(`$('.chy-unit-sel').parentNode.parentNode.textContent.includes('50,000 bbl (no target)')`), true);
  assert.equal(await page.evaluate(`$$('.chy-car-count').length`), 1);
  await select('MT');
  await page.click(`$('.chy-car-count')`); await page.evaluate(`$('.chy-car-count').select()`); await page.type('4');
  await page.expect(`$('[data-role="bbl"]').textContent==='2,440 bbl'`, 'four 610-bbl cars');
  await select('PCT');
  assert.deepEqual(await texts(), [4.88, 9]);
  await edit(1, '12.3456789');
  await page.click("byText('button','Save Potential')");
  const r = await until('rail and percent saved', async () => {
    const b = await api(`/blends/${rail.id}`);
    return b.raw_components[1].input_qty === 12.3456789 && b;
  });
  assert.deepEqual([r.target_total_bbl, r.quantity_entry_unit, r.raw_components[0].input_qty,
    r.raw_components[0].input_unit, r.raw_components[0].bbl_per_unit, r.total_bbl],
    [null, 'PCT', 4, 'CARS', 610, 8612.84]);
  assert.deepEqual(errors, []);
  console.log('Studio: mixed recipe, unit switches, live typing, stale evaluation, locked balance, save/reopen, preset/slider, add/remove, optimize/undo, no-target basis and custom rail lots passed.');
});
