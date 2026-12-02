import { get } from './api.js';
import { addDays } from './util.js';

export const state = {
  meta: null,
  board: null,
  view: 'board',
  selectedId: null,
  drawerId: null,
  drawerMonth: null,
  filters: {
    q: '',
    stages: new Set(),
    location: '',
    tank: '',
    period: 'recent', // recent | upcoming | month | all | custom
    from: null,
    to: '',
    issue: '', // '' | 'action' (anything needing action) | a warning code
  },
  // Who is using this window (share.js fills it in). `legacy` = the running tracker predates sharing.
  session: {
    legacy: true,
    sharing: false,
    server_mode: false,
    setup_required: false,
    admin_passcode_set: false,
    is_host: true,
    is_admin: true,
    signed_in: true,
    name: null,
    host_pc: null,
    host_user: null,
    version: null,
  },
};

const listeners = {};

export function on(evt, fn) {
  (listeners[evt] ||= new Set()).add(fn);
}

export function emit(evt, payload) {
  for (const fn of listeners[evt] || []) fn(payload);
}

export async function loadMeta() {
  state.meta = await get('/meta');
  if (state.filters.from === null) state.filters.from = addDays(state.meta.today, -21);
  emit('meta', state.meta); // the tanks or the drop-down lists may have changed (Settings)
  return state.meta;
}

export async function refreshBoard() {
  state.board = await get('/board');
  emit('board', state.board);
  return state.board;
}

export function movementById(id) {
  return state.board?.movements.find((m) => m.id === id) || null;
}

export function tankById(id) {
  return state.meta?.tanks.find((t) => t.id === id) || null;
}

export function monthEndByMonth(ym) {
  return state.board?.month_ends?.[ym] || null;
}
