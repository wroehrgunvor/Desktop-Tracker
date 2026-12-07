// Instant (<5 ms) same-PC cross-window messaging between the main Scylla window and a detached Charybdis window.
// Uses BroadcastChannel when available, so two windows on the same PC stay in lockstep even when network sharing is off.

const CHANNEL_NAME = 'scylla-charybdis-sync-v1';
let chan = null;
const handlers = new Map();
const peerWindows = new Map(); // clientId -> { role: 'main' | 'charybdis', ts }

export function initBus(clientId, role = 'main') {
  if (typeof BroadcastChannel === 'undefined') return;
  try {
    chan = new BroadcastChannel(CHANNEL_NAME);
  } catch {
    chan = null;
    return;
  }

  const announce = () => postBus('hello', { role }, clientId);

  chan.onmessage = (ev) => {
    const msg = ev.data;
    if (!msg || !msg.type || msg.sender === clientId) return;
    if (msg.type === 'hello' || msg.type === 'here') {
      peerWindows.set(msg.sender, { role: msg.payload?.role || 'main', ts: Date.now() });
      if (msg.type === 'hello') postBus('here', { role }, clientId);
    } else if (msg.type === 'bye') {
      peerWindows.delete(msg.sender);
    }
    const set = handlers.get(msg.type);
    if (set) {
      for (const fn of set) {
        try { fn(msg.payload, msg); } catch { /* ignore listener errors */ }
      }
    }
  };

  announce();
  setInterval(() => {
    const now = Date.now();
    for (const [cid, info] of peerWindows.entries()) {
      if (now - info.ts > 40000) peerWindows.delete(cid);
    }
    postBus('here', { role }, clientId);
  }, 15000);

  window.addEventListener('pagehide', () => postBus('bye', { role }, clientId));
}

export function postBus(type, payload = {}, sender = '') {
  if (!chan) return false;
  try {
    chan.postMessage({ type, payload, sender, ts: Date.now() });
    return true;
  } catch {
    return false;
  }
}

export function onBus(type, fn) {
  let set = handlers.get(type);
  if (!set) {
    set = new Set();
    handlers.set(type, set);
  }
  set.add(fn);
  return () => set.delete(fn);
}

export function hasOpenPeer(role) {
  const now = Date.now();
  for (const info of peerWindows.values()) {
    if (info.role === role && now - info.ts < 40000) return true;
  }
  return false;
}
