// Run from the project: node tests/ops_browser_smoke.mjs
// Optional cases: node tests/ops_browser_smoke.mjs D E2
// Windows, local Edge (or EDGE_PATH), Node 22+, and the project's .venv. No installs.
// No server URL or DB override accepted. Fixtures are created only after the driver checks isolation.
import assert from 'node:assert/strict';
import { isolatedSmoke } from './ops_edge_driver.mjs';

const q = JSON.stringify;
const css = s => `$(${q(s)})`;
const text = (s, t) => `byText(${q(s)},${q(t)})`;
const contains = (s, t) => `containing(${q(s)},${q(t)})`;
const btn = t => text('button', t);
const closeDrawer = css('#drawer.open .close');
const view = v => css(`#view-${v}.active`);
const adj = k => css(`.modal [data-adj="${k}"]`);
const task = (m, label) => text(`.todo-grid tr[title^="${m.move_code} "] .what button`, label);
const cases = process.argv.slice(2);
for (const name of cases) assert(['A','B','C','D','E2','E3','CSV','EML','RECAP'].includes(name),`Unknown case: ${name}`);

async function seed(api) {
  const post = (p,b) => api(p,'POST',b);
  const move = (date, description, fields={}) => post('/movements', {
    move_date: date, location:'BOSTCO', movement_type:'BARGE', description:`Synthetic ${description}`, ...fields });
  const leg = (m, s) => post(`/movements/${m.id}/tank-legs`, s);
  const deal = (m, s) => post(`/movements/${m.id}/deals`, { grade:'LSFO', side:'SELL', contract_unit:'BBL', ...s });
  await api('/settings','PUT',{ paperwork_since:'2026-11-01' });
  await post('/gauges/batch', { gauge_date:'2026-10-31', entries:[
    {tank_id:'30-1',gauged_bbl:21000}, {tank_id:'30-2',gauged_bbl:19000}] });
  const bare = await move('2026-11-26','todo');
  const split = await move('2026-11-22','split settlement');
  await deal(split,{counterparty:'Synthetic Alpha',contract_qty:1350,api_slider:true});
  await deal(split,{counterparty:'Synthetic Beta',contract_qty:2.75,contract_unit:'KB',visc_slider:true});
  await deal(split,{counterparty:'Synthetic Blank',api_slider:true});
  // Real movement-wide shore actual must not leak into a split leg, even when its own quantity is absent.
  await leg(split,{tank_id:'30-2',planned_bbl:-4100,actual_bbl:-3950});
  const delayed = await move('2026-11-23','measured wait',{
    transport:'Synthetic Wait', tendered_at:'2026-11-23T01:00',berthed_at:'2026-11-23T10:00' });
  await post(`/movements/${split.id}/delays`,{category:'weather',summary:'Synthetic classified example',lost_hours:1});
  const receipt = await move('2026-11-26','receipt');
  await leg(receipt,{tank_id:'30-1',planned_bbl:4000});
  await leg(await move('2026-11-27','early same-day receipt'),{tank_id:'30-1',planned_bbl:650});
  let blend = await move('2026-11-27','allocation');
  await deal(blend,{counterparty:'Synthetic Draw',contract_qty:2900});
  blend = await leg(blend,{tank_id:'30-1',planned_bbl:-2900});
  await leg(await move('2026-11-27','later same-day receipt'),{tank_id:'30-1',planned_bbl:750});
  await post('/gauges/batch',{gauge_date:'2026-11-27', entries:[{tank_id:'30-1',gauged_bbl:22900}]});
  const form = new FormData();
  form.append('files',new Blob(['Synthetic lab sample 30-1: API 17.5']), 'synthetic-assay.txt');
  form.append('doc_type','COA');
  const upload = await post('/documents/upload',form);
  await post('/coas',{document_id:upload.results[0].document_id,tank_id:'30-1',sample_date:'2026-11-24',
    lab:'Synthetic lab',specs:[{key:'api',value:'17.5'}]});
  const dock = await move('2026-11-24','dock comparison',{transport:'SYN 99021',berthed_at:'2026-11-24T05:30'});
  await leg(dock,{tank_id:'30-2',planned_bbl:3200});
  const line = await move('2026-11-25','line order',{bostco_order_nbr:'992221',line_cleared_at:'2026-11-25T10:00'});
  const log = await move('2026-11-21','inspection log',{t4_number:'KME-GUN-FUELOIL-991-PTO',berthed_at:'2026-11-21T07:00'});
  return {bare,split,delayed,blend,dock,line,log};
}

await isolatedSmoke(async ({base, api, main, pop, close, fixtureFile, errors}) => {
  const f = await seed(api);
  let failures = 0, executed = 0, active = main;
  const onTab = v => main.click(css(`#tabs [data-view="${v}"]`));
  const setText = async (p, expr, val) => {
    await p.click(expr);
    await p.evaluate(`(${expr}).select()`); // select the existing text; real character and blur events below
    await p.type(val);
    await p.key('Tab',9);
  };
  const check = async (label, run) => {
    if (cases.length && !cases.includes(label.split(' ')[0])) return;
    executed++;
    const start = errors.length;
    try {
      await main.send('Page.bringToFront');
      await main.boot(`${base}/`);
      await run();
      assert.deepEqual(errors.slice(start), [], 'uncaught browser error');
      console.log(`PASS ${label}`);
    } catch (e) {
      failures++;
      console.error(`FAIL ${label}\n  ${e.message}\n  ${JSON.stringify(await active.describe().catch(() => null))}`);
      if (errors.length > start) console.error(errors.slice(start).join('\n'));
    } finally {
      if (active !== main) { await close(active); active = main; }
    }
  };
  await check('A · Ours → T4 field → blur saves and removes only that task', async () => {
    const t4 = task(f.bare,'Get the T4 #');
    await onTab('todo'); await main.click(contains('.todo-filter button','Ours'));
    await main.click(t4);
    await main.expect(`document.activeElement?.dataset.key==='m.t4_number' && ${view('todo')}`, 'T4 focus in To Do');
    await main.type('KME-GUN-FUELOIL-999-SYN'); await main.key('Tab',9);
    await main.expect(`!(${t4}) && ${task(f.bare,'Assign a tank')}`, 'target task cleared; sibling task remains');
    await main.click(closeDrawer);
    assert(await main.evaluate(`!!${view('todo')} && $('.todo-filter .primary')?.textContent.startsWith('Ours')`));
    assert.equal((await api(`/movements/${f.bare.id}`)).t4_number,'KME-GUN-FUELOIL-999-SYN');
    assert(!(await api('/todo')).done.some(x=>x.movement_id===f.bare.id && x.line==='t4'), 'must clear from data, not a tick');
  });
  await check('B · Terminal popup → unclassified wait → Log cause in same window', async () => {
    await onTab('terminal'); await main.click(contains('#view-terminal button','Pop out'));
    const p = active = await pop('terminal');
    await p.click(contains('#view-terminal .toggle-pill','Delays'));
    await p.click(contains('#view-terminal button','Log cause'));
    await p.expect(`visible($('#drawer.open .term-delay-form select')) && document.activeElement?.closest('.term-delay-form')
      && $('#drawer .code')?.textContent===${q(f.delayed.move_code)}`, 'correct movement and focused delay form in Terminal popup');
    assert(await p.evaluate(`!!${view('terminal')} && document.body.classList.contains('terminal-popout')`));
    assert(!await main.evaluate(`!!$('#drawer.open')`), 'must not open the main window drawer');
    await p.click(closeDrawer);
    assert(await p.evaluate(`!!${contains('#view-terminal button','Log cause')}`),'same delay list on return');
  });
  await check('C · three split settlement tasks → exact leg, no stale assay/price/volume', async () => {
    await onTab('todo');
    const open = async (label,party,qty,conv,unit) => {
      await main.click(task(f.split,`Work out the ${label} adjustment with Synthetic ${party}`));
      await main.expect(`$('.modal .adj-banner')?.innerText.includes(${q('Synthetic '+party)})`, `Calculator shows leg ${party}`);
      for (const [k,v] of Object.entries({'api.qty':qty,'visc.qty':qty,'conv.qty':conv})) {
        assert.equal(await main.evaluate(`${adj(k)}?.value`),v,`${party} ${k}`);
      }
      if (unit) assert.equal(await main.evaluate(`${adj('conv.unit')}?.value`),unit);
    };
    const back = async () => { await main.click(css('.modal .x')); await main.click(closeDrawer); };
    await open('API','Alpha','1350','1350','BBL');
    for (const [k,v] of [['api.average','63'],['api.actual.api','19.4'],['visc.actual','91']]) {
      await setText(main,adj(k),v);
      assert.equal(await main.evaluate(`${adj(k)}.value`),v);
    }
    await back(); await open('viscosity','Beta','2750','2.75','KB');
    for (const k of ['api.average','api.actual.api','api.actual.sg','visc.actual']) {
      assert.equal(await main.evaluate(`${adj(k)}.value`),'',`${k} must not inherit another leg`);
    }
    await back(); await open('API','Blank','','','');
  });
  await check('D · unsaved gauge/note → month-end trace → tank actual → back, no write', async () => {
    const before = await api('/month-ends/2026-11');
    await main.click(css('.month-end-row[data-month="2026-11"] .me-rowhead button'));
    const row = `$$('#drawer.open .me-gauge-table tbody tr').find(e=>e.querySelector('b')?.textContent==='30-1')`;
    const gauge = `(${row})?.querySelector('input.num')`, note = `(${row})?.querySelector('[placeholder="notes"]')`;
    await setText(main,gauge,'23567'); await setText(main,note,'Synthetic unsaved gauge');
    assert.deepEqual(await main.evaluate(`[${gauge}.value,${note}.value]`),['23567','Synthetic unsaved gauge'],'draft present before tracing');
    await main.click(`(${row})?.querySelector('button')`);
    await main.expect(`$('.tank-trace h3')?.textContent.includes('30-1 · 2026-11')`, 'right month and tank trace');
    await main.click(contains('.tank-trace button','Synthetic allocation'));
    await main.expect(`document.activeElement?.dataset.key===${q('t.'+f.blend.tank_legs[0].id+'.actual_bbl')}
      && !!${view('tanks')}`, 'selected tank actuals on trace');
    await main.click(closeDrawer);
    assert(await main.evaluate(`visible($('.tank-trace'))`));
    await main.click(css('#route-back'));
    await main.expect(`visible(${gauge}) && !!${view('board')}`, 'return to month-end drawer');
    assert.deepEqual(await api('/month-ends/2026-11'),before,'trace must not save any month-end fields');
    assert.deepEqual(await main.evaluate(`[${gauge}.value,${note}.value]`),['23567','Synthetic unsaved gauge'],'unsaved draft restored');
  });
  await check('E2 · linked blend date and stock → edited allocation preview → cancel', async () => {
    const before = await api(`/movements/${f.blend.id}`);
    await main.click(css(`.rowhead button[title^="Open ${f.blend.move_code} "]`));
    await main.click(contains('#drawer button','Charybdis blend'));
    const p = active = await pop('charybdis');
    await p.expect(`!!${contains('button','Linked: '+f.blend.move_code)} && $('input[title^="Shore tank balances"]')?.value==='2026-11-27'`,
      'movement-specific date in Charybdis popup');
    // Include 4,000 prior-day and 650 earlier same-day; exclude self, later receipt and EOD gauge.
    const palette = css('.chy-tank-chip[title^="Tank 30-1 "]');
    const stock = async (amount,quality) => p.expect(`${palette}?.title.includes(${q(`Book: ${amount} bbl`)})
      && ${palette}.title.includes(${q(`API ${quality}`)})`, `as-of stock ${amount}, assay ${quality}`);
    const setDate = async d => p.evaluate(`(()=>{
      const e=$('input[title^="Shore tank balances"]'); e.value=${q(d)}; e.dispatchEvent(new Event('change',{bubbles:true})); return e.value;
    })()`);
    await stock('25,650','17.5');
    await setDate('2026-11-21'); await stock('21,000','—'); // November 24 is a future assay here
    await setDate('2026-11-27'); await stock('25,650','17.5');
    const amount = css('input.chy-qty-inp');
    assert.equal(await p.evaluate(`${amount}.value`),'2900');
    await setText(p,amount,'1750');
    await p.click(contains('button','Push to Scylla Schedule'));
    await p.expect(`$('.modal .term-modal-preview')?.innerText.includes(${q(f.blend.move_code)}) &&
      $$('.modal .pv-row').some(e=>e.innerText.includes('30-1') && /[-−]2,900\\s*→\\s*[-−]1,750/.test(e.innerText))`,
      'correct movement and signed before/after draw');
    await p.click(btn('Cancel'));
    assert.deepEqual((await api(`/movements/${f.blend.id}`)).tank_legs,before.tank_legs,'preview cannot change the schedule');
  });
  await check('E3 · dock paste, conflict review, explicit keep and unchanged re-import', async () => {
    const visit = ['Synthetic Operator','SYN 99021','BARGEDOCK1','DEPARTED','Discharge','30-2','3200',
      '11/24/2026 01:00','990001','','','','11/24/2026 06:00','','','','','','11/24/2026 07:00',
      '11/24/2026 08:45','11/24/2026 09:00'].join('\t');
    await onTab('terminal');
    const paste = async () => {
      await main.click(btn('Paste Dock Log'));
      await main.click(css('.modal textarea')); await main.type(visit);
      await main.click(btn('Import & Auto-Link'));
      await main.expect(`!!${contains('.modal header','Dock log import')}`, 'shared import receipt');
    };
    await paste();
    const receipt = css('.modal .intake');
    await main.expect(`${receipt}?.innerText.includes('1 linked (1 new)') && ${receipt}.innerText.includes('1 to review')`,
      'auto-link plus non-destructive conflict');
    assert((await main.evaluate(`${receipt}.innerText`)).includes(f.dock.move_code));
    const movement = () => api(`/movements/${f.dock.id}`);
    const m = await movement();
    assert(m.berthed_at.startsWith('2026-11-24T05:30'), 'nonblank operator time must survive automatic import');
    assert(m.commenced_at.startsWith('2026-11-24T07:00'), 'blank observed milestone should fill');
    await main.click(btn('Keep current'));
    await main.expect(`${receipt}?.innerText.includes('0 to review')`, 'explicit choice recorded');
    await main.click(btn('Done')); await paste();
    await main.expect(`${receipt}?.innerText.includes('1 linked (0 new) · 0 fields changed · 0 to review')`, 'duplicate receipt and remembered decision');
    assert((await movement()).berthed_at.startsWith('2026-11-24T05:30'));
    await main.click(btn('Done'));
  });
  await check('CSV · Terminal line-file import → review → use observed clearance', async () => {
    const csv = await fixtureFile('Synthetic Line Segment.csv',[
      'Date,Line Segment,Volume,UOM,Container,Product,Alternative Product,Before Status,After Status,TERM_NBR,ORDER_NBR,ORDER_DTL_NBR,ORDER_SEQUENCE_NBR,Order,Tracked?,Gauge Link',
      '11/25/2026 11:35,BRIDGE 4 TO END,361,BBL,,FUEL OIL,,FULL,EMPTY,024,992221,1,10,992221-10,Y,',
    ].join('\r\n'));
    await onTab('terminal');
    await main.click(contains('#view-terminal button','Portal & Dock Log'));
    await main.click(contains('#view-terminal button','SCADA Line Segment CSV'));
    await main.file('.tm-csv-bar input[type=file]',csv);
    await main.expect(`!!${contains('.modal header','Line CSV import')} && !!${contains('.modal .note',f.line.move_code)}`,
      'line receipt identifies movement with differing clearance');
    const getMove = () => api(`/movements/${f.line.id}`);
    assert((await getMove()).line_cleared_at.startsWith('2026-11-25T10:00'));
    await main.click(btn('Use source'));
    await main.expect(`$('.modal .intake')?.innerText.includes('0 to review')`, 'accepted source resolves discrepancy');
    assert((await getMove()).line_cleared_at.startsWith('2026-11-25T11:35'));
    await main.click(btn('Done'));
  });
  await check('EML · Read inspector email → file → review conflicting berth and blank pump start', async () => {
    const eml = await fixtureFile('Synthetic inspection.eml',[
      'From: Synthetic Inspector <inspector@example.test>', 'To: Synthetic Operator <operator@example.test>',
      'Date: Sat, 21 Nov 2026 13:15:00 -0600', 'Subject: Final Inspection Report - KME-GUN-FUELOIL-991-PTO',
      'MIME-Version: 1.0','Content-Type: text/plain; charset=utf-8','',
      'TIME LOG', 'Nomination: KME-GUN-FUELOIL-991-PTO', '11/21/26 08:00 All fast at BD1A',
      '11/21/26 09:00 Commenced discharge into 30-1', '11/21/26 12:45 Completed discharge', '',
    ].join('\r\n'));
    await main.file('#read-files',eml);
    await main.expect(`visible($('.intake-movement'))`, 'email review dialog');
    if (await main.evaluate(`$('.intake-movement').value`) !== String(f.log.id)) {
      await main.evaluate(`(()=>{const e=$('.intake-movement'); e.value='${f.log.id}'; e.dispatchEvent(new Event('change')); return true;})()`);
    }
    await main.click(contains('.intake-actions .primary',f.log.move_code));
    await main.expect(`!!${contains('.modal header','Filed on '+f.log.move_code)} && !!${btn('Keep current')}`,
      'shared receipt with berth conflict');
    // The intake dialog remains behind its result; these assertions concern persisted data.
    const m = await api(`/movements/${f.log.id}`);
    assert(m.berthed_at.startsWith('2026-11-21T07:00'));
    assert(m.commenced_at.startsWith('2026-11-21T09:00'));
    assert(m.documents.some(d=>d.filename==='Synthetic inspection.eml'));
    await main.click(btn('Keep current'));
    await main.expect(`$$('.modal .intake').at(-1)?.innerText.includes('0 to review')`, 'email discrepancy resolved');
    await main.click(btn('Done'));
    await main.expect(`$('#drawer.open .code')?.textContent===${q(f.log.move_code)}`, 'intake returns to the correct movement');
  });
  await check('RECAP · another operator schedules the lifting while its recap is open', async () => {
    const trade = 'ZS261199888.006';
    const eml = await fixtureFile('Synthetic lifting recap.eml',[
      'From: Synthetic Broker <broker@example.test>', 'To: Operator <operator@example.test>',
      'Date: Sat, 21 Nov 2026 10:00:00 -0600', 'Subject: Deal recap - synthetic lifting',
      'MIME-Version: 1.0','Content-Type: text/plain; charset=utf-8','',
      trade,'','SELLER: Gunvor USA, LLC','BUYER: Synthetic Fuel Company','PRODUCT: LSFO','QUANTITY: 20,000 BBL','',
    ].join('\r\n'));
    await main.file('#read-files',eml);
    await main.expect(`$('.intake-movement')?.value==='new'`, 'unscheduled lifting offers creation');
    await main.evaluate(`(()=>{const e=$('.intake-new select'); e.value='BARGE'; e.dispatchEvent(new Event('change')); return true;})()`);
    const m = await api('/movements','POST',{movement_type:'BARGE',move_date:'2026-11-24',description:'Synthetic late booking'});
    await api(`/movements/${m.id}/deals`,'POST',{side:'SELL',trade_number:trade});
    const count = (await api('/board')).movements.length;
    await main.click(btn('Create movement'));
    await main.expect(`$('.intake-movement')?.value===${q(String(m.id))} && !$('.intake-movement option[value="new"]')
      && !$('.intake-new')`, 'stale create returns to review of the scheduled movement');
    assert.equal((await api('/board')).movements.length,count);
    assert.equal((await api(`/movements/${m.id}`)).documents.length,0,'no automatic filing after a conflict');
    await main.click(contains('.intake-actions .primary',m.move_code));
    await main.expect(`!!${contains('.modal header','Filed on '+m.move_code)}`, 'operator confirmed filing on the existing booking');
    assert((await api(`/movements/${m.id}`)).documents.some(d=>d.filename==='Synthetic lifting recap.eml'));
    await main.click(btn('Done'));
  });
  console.log(`${executed-failures}/${executed} browser workflows passed`);
  if (failures) process.exitCode = 1;
});
