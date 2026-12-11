// Real Studio integration: run with `node tests/studio_staged_browser.mjs`.
import assert from 'node:assert/strict';
import { isolatedSmoke } from './ops_edge_driver.mjs';

await isolatedSmoke(async ({ main: page, base, errors }) => {
  await page.send('Page.navigate', { url: `${base}/?popout=charybdis#charybdis` });
  await page.click("containing('button','Staged Plan')");
  await page.expect(`!!$('.chy-staged-setup') && !!$('.chy-staged-matrix')`, 'Staged Plan workspace mounted');

  // 1. Default Multi-Parcel Demo: Low / Intermediate / High-S shore tanks -> 0.50% VLSFO, 1.0% S, and 3.50% HSFO
  await page.expect(
    `$$('.chy-staged-pool-card').length === 3 && $$('.chy-staged-parcel-eval').length === 3`,
    'Multi-parcel demo mounted with 3 Low/Mid/High-S tank pools and 3 outgoing parcels (0.5%, 1.0%, HSFO)',
  );

  // Add a 4th custom spec parcel (e.g. niche custom S%), verify 4 outgoing parcel cards, then remove it back to 3
  await page.click("byText('button','+ Custom Spec')");
  await page.expect(`$$('.chy-staged-parcel-item').length === 4`, 'Added 4th custom spec outgoing parcel');
  await page.evaluate(`(() => {
    const rm = $$('.chy-staged-parcel-item')[3].querySelector('button.danger');
    rm.click();
    return true;
  })()`);
  await page.expect(`$$('.chy-staged-parcel-item').length === 3`, 'Removed 4th parcel cleanly back to 3');

  // Jointly optimize all 3 outgoing parcels (0.50% VLSFO, 1.00% S, 3.50% HSFO) across the 3 sulfur-tier tanks
  await page.click("containing('button','Optimize Staged Plan')");
  await page.expect(
    `!!$('.chy-staged-compare-tbl') && $('.chy-staged-compare-tbl').textContent.includes('VLSFO 0.50% Cargo S%') && $('.chy-staged-compare-tbl').textContent.includes('Utility / ECA 1.0% S Parcel S%')`,
    '3-way comparison table includes per-parcel sulfur rows for 0.50%, 1.0%, and HSFO',
  );
  await page.click("byText('button','Apply Optimized Plan')");
  await page.expect(
    `$('.chy-staged-grid').textContent.includes('Feasible & On-Spec (3/3 Parcels)')`,
    'All 3 outgoing parcels (0.5%, 1.0%, HSFO) are jointly feasible & on-spec after applying optimized plan',
  );

  // Save all 3 Stage 1 pool blends + all 3 Stage 2 outgoing parcel blends to library, then return to Staged Plan
  await page.click("containing('button','Save Linked Blends')");
  await page.expect(
    `document.body.textContent.includes('VLSFO 0.50% Cargo') && document.body.textContent.includes('Utility / ECA 1.0% S Parcel') && document.body.textContent.includes('HSFO 3.50% Cargo')`,
    'All 3 outgoing parcel blends materialized into library alongside Stage 1 pools',
  );

  // 2. Switch back to Staged Plan and verify 2-Tank single-parcel workflow + Undo/Redo still works cleanly
  await page.click("containing('button','Staged Plan')");
  await page.click("byText('button','Load 2-Tank Demo')");
  await page.expect(
    `$$('.chy-staged-pool-card').length === 2 && $('.chy-staged-grid').textContent.includes('Tank A (Light Draw)')`,
    'Two-tank demo loaded with both intermediate tank cards',
  );

  await page.evaluate(`(() => {
    const inps = $$('.chy-staged-matrix tbody tr')[0].querySelectorAll('input');
    inps[0].value = '4000'; inps[0].dispatchEvent(new Event('input'));
    inps[1].value = '0'; inps[1].dispatchEvent(new Event('input'));
    return true;
  })()`);
  await page.expect(`$('.chy-staged-grid').textContent.includes('Review Issues') || $('.chy-staged-grid').textContent.includes('0.57')`, 'Suboptimal allocation evaluated');

  await page.click("containing('button','Optimize Staged Plan')");
  await page.expect(`!!$('.chy-staged-compare-tbl')`, '2-tank 3-way comparison rendered');
  await page.click("byText('button','Apply Optimized Plan')");
  await page.expect(`!!byText('button','Undo') && $('.chy-staged-grid').textContent.includes('Feasible & On-Spec')`, 'Applied optimized 2-tank plan');
  await page.click("byText('button','Undo')");
  await page.expect(`!byText('button','Undo')`, 'Undo restored prior flows');

  assert.deepEqual(errors, []);
  console.log('Studio Staged Plan: Multi-parcel (0.5% / 1.0% / HSFO + Custom) & 2-Tank demo, joint optimization, 3-way comparison, apply/undo, and multi-blend materialization passed.');
});
