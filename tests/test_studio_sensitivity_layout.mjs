// Isolated headless layout check; serves only the renderer and its static assets (no app server/DB).
import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';

const edge = [process.env.EDGE_PATH, ...['ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'].filter(k => process.env[k])
  .map(k => path.join(process.env[k], 'Microsoft/Edge/Application/msedge.exe'))].find(p => p && existsSync(p));
const assets = new Set(['/static/js/util.js', '/static/js/charybdis_visuals.js', '/static/js/charybdis_sensitivity.js',
  '/static/css/app.css', '/static/css/charybdis.css']);
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/css/app.css">
<link rel="stylesheet" href="/static/css/charybdis.css"><main id="box"></main><output id="result"></output>
<script type="module">
import { renderSensitivitySweepPanel } from '/static/js/charybdis_visuals.js';
const fixture = {components: [{label:'Long-stream-identification-with-a-long-lot-name-1234567'}, {label:'Cutter'}, {label:'Heel', source_kind:'HEEL'}],
  onChangeSettings(){}, onRequestPct(){}, onApplyPoint(){}, sensitivity:{mode:'pair', comp_a_idx:0, comp_b_idx:1, adjustable_indices:[0,1],
    current_pct:50,pool_bbl:1000,total_bbl:1100, points:[0,50,100].map(pct=>({pct,volumes_bbl:[10*pct,1000-10*pct,100],
      values:{visc50:100+pct,sulfur:pct/100,api:20-pct/10,cost_per_bbl:10},by_key:{},status:'pending',issues:[]}))}};
fixture.sensitivity.current = fixture.sensitivity.points[1];
const root=renderSensitivitySweepPanel(fixture);
box.append(root);
const failures=[];
for(const [width, cols] of [[288,1],[440,2],[760,3]]) {
  box.style.width=width+'px';
  const grid=root.querySelector('.chy-sens-metrics');
  if(getComputedStyle(grid).gridTemplateColumns.split(' ').length!==cols) failures.push('columns at '+width);
  for(const el of root.querySelectorAll('button,input,select,table,svg,h4,h5,td,th')) {
    const r=el.getBoundingClientRect();
    if(r.right>root.getBoundingClientRect().right+1 || r.width<=0) failures.push(el.tagName+' at '+width);
  }
}
const exact=root.querySelector('[aria-label="Exact pool percentage"]');
exact.value='33.333'; exact.dispatchEvent(new Event('input'));
if (!root.querySelector('button.primary').disabled || root.querySelector('[aria-label="Exchange with"]').value!=='1') failures.push('native controls');
document.getElementById('result').textContent=failures.join(',')||'PASS';
</script>`;

test('real browser: narrow, split-column and wide charts fit; native percentage and option controls agree', { skip: !edge }, async t => {
  const server = createServer(async (req, res) => {
    if (req.url === '/') { res.writeHead(200, { 'Content-Type': 'text/html;charset=UTF-8' }); return res.end(html); }
    if (!assets.has(req.url)) { res.writeHead(404); return res.end(); }
    try {
      const body = await readFile(new URL(`..${req.url}`, import.meta.url));
      res.writeHead(200, { 'Content-Type': req.url.endsWith('.js') ? 'text/javascript' : 'text/css' }); res.end(body);
    } catch { res.writeHead(500); res.end(); }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const profile = await mkdtemp(path.join(tmpdir(), 'sensitivity-layout-'));
  t.after(() => rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 }));
  const { stdout } = await promisify(execFile)(edge, ['--headless=new', '--dump-dom', '--disable-gpu', '--no-first-run',
    '--disable-sync', '--disable-background-networking', '--no-proxy-server', `--user-data-dir=${profile}`,
    `http://127.0.0.1:${server.address().port}/`], { windowsHide: true, timeout: 35000 });
  assert.equal(stdout.match(/<output id="result">([^<]*)<\/output>/)?.[1], 'PASS');
});
