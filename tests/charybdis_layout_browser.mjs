// node tests/charybdis_layout_browser.mjs [--preview] — disposable Edge profile and database.
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { isolatedSmoke } from './ops_edge_driver.mjs';

await isolatedSmoke(async ({ base, api, main, errors }) => {
  const date = '2026-11-25';
  const tanks = ['30-1', '30-2', '100-14', '100-16', '200-3', '200-7'];
  const resize = width => main.send('Emulation.setDeviceMetricsOverride', {
    width, height: 900, deviceScaleFactor: 1, mobile: false,
  });
  async function preview(name) {
    if (!process.argv.includes('--preview')) return;
    const { data } = await main.send('Page.captureScreenshot', { format: 'png' });
    const path = join(tmpdir(), `chy-${name}-${process.pid}.png`);
    await writeFile(path, Buffer.from(data, 'base64'), { flag: 'wx' });
    console.log(path);
  }
  await api('/gauges/batch', 'POST', { gauge_date: '2026-10-31',
    entries: tanks.map((tank_id, i) => ({ tank_id, gauged_bbl: [21000, 16000, 71500, 58900, 141000, 0][i] })) });
  for (const [i, tank_id] of tanks.slice(0, 5).entries()) {
    const files = new FormData();
    files.append('files', new Blob([`Synthetic tank ${tank_id}`]), `tank-${tank_id}.txt`);
    files.append('doc_type', 'COA');
    const upload = await api('/documents/upload', 'POST', files);
    await api('/coas', 'POST', { document_id: upload.results[0].document_id, tank_id, sample_date: `2026-11-${11 + i}`, lab: 'Synthetic',
      specs: [{ key: 'api', value: String(12 + i), unit: '°API' },
        { key: 'flash', value: String(161 + i), unit: '°F' },
        { key: 'alsi', value: String(16 + i * 5), unit: 'ppm' },
        { key: 'visc50', value: ['95', '190', '415', '337', '238'][i], unit: 'cSt' },
        { key: 'sulfur', value: ['0.22', '0.38', '2.65', '0.49', '0.58'][i], unit: 'wt%' }] });
  }
  for (const [index, name] of ['Harbor delivery', 'December parcel'].entries()) {
    await api('/blends', 'POST', { name, blend_mode: 'inline_out', target_date: date,
      target_total_bbl: 35000, spec_profile: 'CUSTOM', custom_limits: { sulfur: { max: 0.5 } },
      components: ['30-1', '100-16'].map((tank_id, i) => ({
        source_kind: 'TANK', tank_id, label: tank_id, volume_bbl: i ? 22000 : 13000,
        specs: [{ key: 'sulfur', value: String(0.22 + index + i * 0.27), unit: 'wt%' },
          { key: 'visc50', value: String(i ? 337 : 95), unit: 'cSt' }],
      })) });
  }
  await resize(1440);
  await main.boot(`${base}/#charybdis`);
  await main.expect(`visible($('.chy-track-name'))`, 'saved studies on overview');
  const checkWidth = async width => {
    await resize(width);
    const excess = await main.evaluate(`$('#view-charybdis').scrollWidth - $('#view-charybdis').clientWidth`);
    assert.ok(excess <= 1, `${width}px wide: ${excess}px horizontal overflow`);
  };
  assert.equal(await main.evaluate(`$$('.chy-inventory tbody tr').length`), 6);
  assert.equal(await main.evaluate(`$$('.chy-qmap-svg circle').length`), 5);
  assert.equal(await main.evaluate(`$$('.chy-qmap-svg polygon').length`), 2);
  assert.ok(await main.evaluate(`$$('.chy-track-card').some(row =>
    row.querySelector('.chy-track-target .ok') && row.querySelector('.chy-track-profile .unverified'))`));
  await preview('overview');
  await main.evaluate(`$('.chy-inventory button').focus()`);
  await main.expect(`!!$('.chy-qmap-svg [data-source="tank-30-1"].chy-highlight')`, 'focus links tank to map');
  for (const width of [1280, 1024, 800, 1440]) await checkWidth(width);
  const search = `$('.chy-library input[type="search"]')`;
  await main.click(search);
  for (const part of ['Har', 'bo', 'r']) await main.type(part);
  assert.ok(await main.evaluate(`document.activeElement === ${search} && ${search}.value === 'Harbor'
    && $$('.chy-track-name').length === 1 && $('.chy-track-name').textContent === 'Harbor delivery'`));
  await main.click(`byText('button','Recipe & actions')`);
  await main.expect(`visible($('.chy-bullet-strip')) && visible(byText('button','Backcast'))`, 'recipe actions');
  await main.click(`byText('button','Hide details')`);
  await main.click(search);
  await main.type('zzz');
  await main.click(`byText('button','Clear filters')`);
  await main.click(`$('.chy-track-head input')`);
  await main.click(`$$('.chy-track-head input')[1]`);
  assert.ok(await main.evaluate(`!containing('button','Compare Selected').disabled`));
  await main.send('Page.navigate', { url: `${base}/?popout=charybdis#charybdis` });
  await main.expect(`visible($('.chy-qtable'))`, 'studio results');
  assert.ok(await main.evaluate(`$$('.chy-qty-inp').length === 2 && $$('.chy-qty-inp')[1].getBoundingClientRect().bottom < innerHeight`));
  await preview('studio');
  for (const width of [1280, 1024, 800, 1440]) await checkWidth(width);
  await main.click(`byText('button','Show flow diagram')`);
  await main.expect(`visible($('.chy-flow-svg'))`, 'flow diagram');
  await main.click(`byText('button','Hide flow diagram')`);
  await main.click(`containing('button','Edit limits')`);
  await main.expect(`visible($('.chy-tspec-grid'))`, 'limits');
  await main.evaluate(`(() => {
    const sel = $('[aria-label="Load target preset"]');
    sel.selectedIndex = 2;
    sel.dispatchEvent(new Event('change'));
  })()`);
  await main.expect(`Number($('.chy-tspec-cell input').value) === 3.5`, 'HSFO preset applied');
  await main.click(`byText('button','Hide limits')`);
  await main.click(`containing('button','Saved Blends & Templates')`);
  await main.expect(`visible($('.chy-track-name')) && !containing('button','Push to Scylla')`, 'only relevant library actions');
  assert.deepEqual(errors, []);
  console.log('Charybdis layouts, search, disclosure, comparison selection and target presets passed.');
});
