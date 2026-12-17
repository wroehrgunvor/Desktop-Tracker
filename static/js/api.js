import { postBus } from './bus.js';

/** One id per window, so the change feed can tell this window's own saves from everybody else's. */
export const CLIENT = Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(16).padStart(2, '0')).join('');

const QUIET_MUTATION_PREFIXES = [
  '/heartbeat', '/backup', '/export', '/session', '/charybdis/calc/',
  '/charybdis/staged/evaluate', '/charybdis/staged/optimize',
];

let reloading = false;

export async function api(path, { method = 'GET', body, form } = {}) {
  const opts = { method, headers: { 'X-FOT-Client': CLIENT } };
  if (form) opts.body = form;
  else if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch('/api' + path, opts);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    let msg = res.statusText;
    if (data && data.detail) {
      msg = typeof data.detail === 'string'
        ? data.detail
        : data.detail.map?.((d) => `${(d.loc || []).slice(-1)[0]}: ${d.msg}`).join('; ') || JSON.stringify(data.detail);
    }
    const err = new Error(msg);
    err.status = res.status;
    err.data = data;
    // Signed out on the host (passcode changed, or the sign-in ran out): back to the sign-in screen.
    if (res.status === 401 && data?.sign_in && !reloading) {
      reloading = true;
      setTimeout(() => location.reload(), 50);
    }
    throw err;
  }
  if (method !== 'GET' && !QUIET_MUTATION_PREFIXES.some((p) => path.startsWith(p))) {
    postBus('mutated', { path, method }, CLIENT);
  }
  return data;
}

export const get = (p) => api(p);
export const post = (p, body) => api(p, { method: 'POST', body: body ?? {} });
export const put = (p, body) => api(p, { method: 'PUT', body });
export const del = (p) => api(p, { method: 'DELETE' });

export function upload(files, { movementId = null, docType = null, monthEnd = null } = {}) {
  const form = new FormData();
  for (const f of files) form.append('files', f, f.name);
  if (movementId) form.append('movement_id', movementId);
  if (docType) form.append('doc_type', docType);
  if (monthEnd) form.append('month_end', monthEnd);
  return api('/documents/upload', { method: 'POST', form });
}

/** Fetch a file from Scylla and hand it to the browser as a download (used from another PC). */
export async function download(path, fallbackName) {
  const res = await fetch('/api' + path, { headers: { 'X-FOT-Client': CLIENT } });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch { /* not JSON */ }
    throw new Error(msg);
  }
  const named = /filename\*?=(?:utf-8'')?"?([^";]+)"?/i.exec(res.headers.get('Content-Disposition') || '');
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement('a');
  a.href = url;
  a.download = named ? decodeURIComponent(named[1]) : fallbackName;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
  return a.download;
}
