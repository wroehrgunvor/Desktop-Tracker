// Minimal Windows Edge driver for ops_browser_smoke. No WebDriver, npm or live browser profile.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as pause } from 'node:timers/promises';

const root = fileURLToPath(new URL('../', import.meta.url));
const python = path.join(root, '.venv', 'Scripts', 'python.exe');
const edge = [process.env.EDGE_PATH, ...['ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA']
  .filter(k => process.env[k]).map(k => path.join(process.env[k], 'Microsoft/Edge/Application/msedge.exe'))]
  .find(p => p && existsSync(p));

export async function until(label, probe, ms = 10000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const result = await probe();
    if (result) return result;
    await pause(75);
  }
  throw Error(`Timed out: ${label}`);
}

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.next = 0;
    this.calls = new Map();
    this.errors = [];
    ws.onmessage = ({ data }) => {
      const m = JSON.parse(data);
      if (m.method === 'Runtime.exceptionThrown') {
        const d = m.params.exceptionDetails;
        this.errors.push(d.exception?.description || d.text);
      }
      this.calls.get(m.id)?.(m);
    };
  }
  send(method, params = {}, sessionId) {
    return new Promise((resolve, reject) => {
      const id = ++this.next;
      const timer = setTimeout(() => { this.calls.delete(id); reject(Error(`CDP timeout: ${method}`)); }, 10000);
      this.calls.set(id, m => {
        this.calls.delete(id); clearTimeout(timer);
        if (m.error) reject(Error(`${method}: ${m.error.message}`)); else resolve(m.result);
      });
      this.ws.send(JSON.stringify({ id, method, params, sessionId }));
    });
  }
}

// All locator snippets use the rendered DOM only, never application modules or event-bus shortcuts.
const locatorHelpers = `const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)],
  visible=e=>!!e?.getClientRects().length && getComputedStyle(e).visibility!=='hidden',
  byText=(s,t)=>$$(s).find(e=>visible(e)&&e.textContent.trim()===t),
  containing=(s,t)=>$$(s).find(e=>visible(e)&&e.textContent.includes(t));`;
class Page {
  constructor(cdp, session, id) { this.cdp = cdp; this.session = session; this.id = id; }
  send(method, params) { return this.cdp.send(method, params, this.session); }
  async evaluate(expression) {
    const r = await this.send('Runtime.evaluate', {
      expression: `(()=>{${locatorHelpers}return (${expression});})()`, returnByValue: true,
    });
    if (r.exceptionDetails) throw Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  }
  expect(expr, label) { return until(label, () => this.evaluate(expr)); }
  async click(expr, label = expr) {
    const point = await until(`click ${label}`, () => this.evaluate(`(()=>{
      const e=${expr}; if (!visible(e) || e.disabled) return false;
      e.scrollIntoView({block:'center',inline:'center',behavior:'instant'});
      const r=e.getBoundingClientRect(), x=r.x+r.width/2,y=r.y+r.height/2;
      return e.contains(document.elementFromPoint(x,y)) ? {x,y}:false;
    })()`));
    for (const type of ['mousePressed', 'mouseReleased']) {
      await this.send('Input.dispatchMouseEvent', { type, ...point, button: 'left', clickCount: 1 });
    }
  }
  type(text) { return this.send('Input.insertText', { text }); }
  async file(selector, filename) {
    const {root} = await this.send('DOM.getDocument');
    const {nodeId} = await this.send('DOM.querySelector', {nodeId: root.nodeId, selector});
    assert(nodeId, `No file input: ${selector}`);
    await this.send('DOM.setFileInputFiles', {nodeId, files: [filename]});
  }
  async key(key, code) {
    for (const type of ['rawKeyDown', 'keyUp']) {
      await this.send('Input.dispatchKeyEvent', { type, key, code: key, windowsVirtualKeyCode: code });
    }
  }
  async boot(url) {
    // Navigate via about:blank first: a previous view with the same hash must not satisfy this wait.
    await this.send('Page.navigate', { url: 'about:blank' });
    await this.expect(`location.href==='about:blank'`, 'reset page');
    await this.send('Page.navigate', { url });
    await this.expect(`location.href===${JSON.stringify(url)} && $('.month-end-row') && $('.sync-btn')`, 'boot Scylla');
  }
  async describe() {
    return this.evaluate(`({url:location.href, view:$('.view.active')?.id, focus:document.activeElement?.outerHTML.slice(0,200),
      drawer:$('#drawer.open .headline')?.textContent, modal:$$('.modal header').at(-1)?.textContent,
      toasts:$$('.toast').map(e=>e.innerText), modalBody:$('.modal .body')?.innerText.slice(0,500)})`);
  }
}

// Only the two child roots created in this process can ever be stopped.
function stop(child) {
  if (child?.pid && child.exitCode === null && child.signalCode === null) {
    const r = spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true, encoding: 'utf8' });
    if (r.status !== 0) {
      // Some children may exit between tree enumeration and termination during Browser.close.
      try { process.kill(child.pid, 0); } catch (e) { if (e.code === 'ESRCH') return; throw e; }
      throw Error(r.stderr || r.error || 'taskkill failed');
    }
  }
}

export async function isolatedSmoke(run) {
  assert.equal(process.platform, 'win32', 'This runner uses the local Windows project .venv and Edge');
  assert(edge && existsSync(python) && typeof WebSocket === 'function', 'Requires Edge, .venv, and Node 22+');
  const tmp = await mkdtemp(path.join(tmpdir(), 'scylla-ops-smoke-'));
  const home = path.join(tmp, 'home'), cloud = path.join(tmp, 'cloud'), db = path.join(home, 'smoke.db');
  const profile = path.join(tmp, 'edge');
  const children = [];
  function launch(exe, args, extra) {
    const child = spawn(exe, args, { cwd: root, windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'], ...extra });
    children.push(child);
    child.log = '';
    child.stderr.on('data', chunk => { child.log = (child.log + chunk.toString()).slice(-8000); });
    return child;
  }
  const emergency = () => {
    const errors = [];
    for (const c of children) { try { stop(c); } catch (e) { errors.push(e); } }
    if (errors.length) throw new AggregateError(errors, 'Could not stop owned smoke processes');
  };
  const interrupt = () => process.exit(130);
  process.once('exit', emergency);
  process.once('SIGINT', interrupt); process.once('SIGTERM', interrupt);
  let cdp;
  try {
    const server = launch(python, ['-B', '-m', 'uvicorn', 'app.api:app', '--host', '127.0.0.1',
      '--port', '0', '--no-access-log', '--no-use-colors'], { env: { ...process.env,
      FOT_HOME: home, FOT_CLOUD_ROOT: cloud, FOT_DB_PATH: db, FOT_NO_AUTO_BACKUP: '1',
      FOT_TODAY: '2026-11-25', FOT_SERVER_MODE: '0', OneDrive: '', OneDriveCommercial: '', OneDriveConsumer: '' } });
    function live(child) {
      if (child.exitCode !== null) throw Error(`Child exited ${child.exitCode}: ${child.log}`);
    }
    // Uvicorn owns the port from allocation onwards; never probe a well-known/user Scylla port.
    const base = await until('isolated uvicorn startup', () => {
      live(server); return server.log.match(/Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/)?.[1];
    }, 35000);
    const api = async (endpoint, method = 'GET', body) => {
      const r = await fetch(`${base}/api${endpoint}`, { method, redirect: 'error', signal: AbortSignal.timeout(10000),
        ...(body instanceof FormData ? {body} : { headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) }) });
      if (!r.ok) throw Error(`${method} ${endpoint}: ${r.status} ${(await r.text()).slice(0,500)}`);
      return r.json();
    };
    const settings = await api('/settings');
    assert.deepEqual([settings.app_home, settings.active_db_path, settings.cloud_root].map(v=>path.resolve(v)),
      [home, db, cloud], 'refusing to seed a different Scylla installation');
    assert.equal((await api('/board')).movements.length, 0, 'expected a new, empty operational database');
    const browser = launch(edge, ['--headless=new', '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
      `--user-data-dir=${profile}`, '--window-size=1600,1000', '--no-first-run', '--disable-extensions',
      '--disable-sync', '--disable-background-networking', '--no-proxy-server', '--disable-popup-blocking', 'about:blank']);
    const socket = await until('isolated Edge CDP startup', async () => {
      live(browser);
      try {
        const [port, endpoint] = (await readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).trim().split(/\r?\n/);
        return /^\d+$/.test(port) && endpoint?.startsWith('/devtools/browser/') && `ws://127.0.0.1:${port}${endpoint}`;
      } catch (e) { if (e.code !== 'ENOENT' && e.code !== 'EBUSY') throw e; }
    }, 30000);
    const ws = new WebSocket(socket); await once(ws, 'open'); cdp = new Cdp(ws);
    async function pageFor(test, label) {
      const target = await until(label, async () => (await cdp.send('Target.getTargets')).targetInfos
        .find(t => t.type === 'page' && test(t)));
      const { sessionId } = await cdp.send('Target.attachToTarget', { targetId: target.targetId, flatten: true });
      const page = new Page(cdp, sessionId, target.targetId);
      await page.send('Runtime.enable'); await page.send('Page.bringToFront');
      return page;
    }
    const main = await pageFor(t => t.url === 'about:blank', 'isolated main page');
    const pop = kind => pageFor(t => t.openerId === main.id && t.url.startsWith(`${base}/?popout=${kind}`), `${kind} popup from main`);
    const close = p => cdp.send('Target.closeTarget', { targetId: p.id });
    const fixtureFile = async (basename, contents) => {
      assert.equal(path.basename(basename), basename);
      const filename = path.join(tmp,basename);
      await writeFile(filename,contents,{ flag:'wx' });
      return filename;
    };
    await run({ base, api, main, pop, close, fixtureFile, errors: cdp.errors });
  } finally {
    try {
      if (cdp) {
        await cdp.send('Browser.close').catch(() => {});
        await until('Edge exit', () => children.at(-1).exitCode !== null, 4000).catch(() => {});
      }
    }
    finally {
      try { emergency(); } finally {
        process.removeListener('exit', emergency);
        process.removeListener('SIGINT', interrupt); process.removeListener('SIGTERM', interrupt);
        await rm(tmp, { recursive: true, force: true, maxRetries: 15, retryDelay: 150 });
      }
    }
  }
}
