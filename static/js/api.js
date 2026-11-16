export async function api(path, { method = 'GET', body, form } = {}) {
  const opts = { method, headers: {} };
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
    throw err;
  }
  return data;
}

export const get = (p) => api(p);
export const post = (p, body) => api(p, { method: 'POST', body: body ?? {} });
export const put = (p, body) => api(p, { method: 'PUT', body });
export const del = (p) => api(p, { method: 'DELETE' });

export function upload(files, { movementId = null, docType = null } = {}) {
  const form = new FormData();
  for (const f of files) form.append('files', f, f.name);
  if (movementId) form.append('movement_id', movementId);
  if (docType) form.append('doc_type', docType);
  return api('/documents/upload', { method: 'POST', form });
}
