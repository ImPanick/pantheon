// SPDX-License-Identifier: AGPL-3.0-or-later
// P6-02. The queue belongs to chat.js. This is the only boundary between
// that live queue and recovery in this browser, including across tabs.
import Storage from './storage.js';
import { getAuthStatus } from './appConfig.js';
import { fetchChatLabels } from './chatLabels.js';

const KEY = 'pantheon-queued-requests';
const USER = 'pantheon-auth-user';
const RECHECK = 'pantheon-queue-recheck';
const LIMIT = 20;
const MAX_AGE = 24 * 60 * 60 * 1000;

function rows() {
  const value = Storage.getJSON(KEY, []);
  return Array.isArray(value) ? value : [];
}

function write(next) {
  if (next.length) Storage.setJSON(KEY, next.slice(0, LIMIT));
  else Storage.remove(KEY);
}

function usable(row) {
  const age = Date.now() - row?.createdAt;
  return typeof row?.sessionId === 'string' && !!row.sessionId && age >= 0 && age <= MAX_AGE
    && typeof row.message === 'string' && (row.message.trim() || row.attachmentIds?.length)
    && (!row.steerTicket || (typeof row.steerTicket.run_id === 'string' && row.steerTicket.run_id
      && typeof row.steerTicket.steer_id === 'string' && row.steerTicket.steer_id));
}

// Copy only durable fields, never the element, pending upload or blob preview.
function record(item, accountId) {
  const ticket = item.steerTicket;
  return {
    sessionId: item.sessionId, accountId, message: item.message, createdAt: item.createdAt,
    ...(ticket ? { steerTicket: { run_id: ticket.run_id, steer_id: ticket.steer_id } } : {}),
    mode: item.mode === 'agent' || item.mode === 'chat' ? item.mode : '',
    model: String(item.model || ''), endpointUrl: String(item.endpointUrl || ''),
    endpointId: String(item.endpointId || ''),
    attachmentIds: Array.isArray(item.attachmentIds) ? item.attachmentIds.filter(Boolean) : [],
    attachments: (Array.isArray(item.attachments) ? item.attachments : []).filter(Boolean).map(a => ({
      name: a.name || '', size: a.size || 0, mime: a.mime || '',
      id: a.id || '', width: a.width || 0, height: a.height || 0,
    })),
  };
}

export function createQueueStorage({ items, restricted, restoreItem, refresh, forget, reset }) {
  const versions = new Map();
  const restoring = new Set();
  const writes = new Map();
  const previousUser = Storage.get(USER);
  const allowed = new WeakSet();
  let account;
  let stopped = false;
  let channel;
  const advance = sid => versions.set(sid, (versions.get(sid) || 0) + 1);
  const mine = sid => items.filter(it => it.sessionId === sid);

  function stop() {
    if (stopped) return;
    stopped = true;
    channel?.close();
    reset();
    refresh();
  }

  function active() {
    if (!stopped && account && Storage.get(USER) !== account.username) stop();
    return !stopped;
  }

  function discard(match) {
    if (!active()) return;
    const before = rows();
    const keep = before.filter(row => row && !match(row));
    if (keep.length !== before.length) write(keep);
  }

  function restrict(sid) {
    if (!sid || !active()) return;
    advance(sid);
    restoring.delete(sid);
    for (const item of mine(sid)) item.memoryOnly = true;
    discard(row => row.sessionId === sid);
    forget(sid);
    refresh();
  }

  // Policy replies are single-use. An edit, raise or account change while a
  // request is in flight takes precedence over even a successful reply.
  async function policy(sid) {
    if (!active() || !sid || restricted(sid)) return null;
    try {
      const auth = await getAuthStatus();
      if (!auth?.authenticated || !auth.id || !auth.username || Storage.get(USER) !== auth.username) return null;
      if (account && account.id !== auth.id) { stop(); return null; }
      account = auth;
      if (!active()) return null;
      const signal = globalThis.AbortSignal?.timeout?.(2500);
      const data = await fetchChatLabels(sid, signal);
      const p = data?.queue_recovery;
      if (p?.account_id && p.account_id !== auth.id) { stop(); return null; }
      if (p?.allowed === true && p.session_id === sid && p.account_id === auth.id
          && data.label_set === null && Array.isArray(data.labels) && !data.labels.length) return auth.id;
    } catch (_) { /* the live queue still works without recovery */ }
    return null;
  }

  function shareable(item) {
    return active() && allowed.has(item) && !item.memoryOnly && !restricted(item.sessionId);
  }

  async function authorize(sid) {
    const version = versions.get(sid);
    const id = await policy(sid);
    if (!active() || version !== versions.get(sid)) return null;
    if (!id || restricted(sid)) {
      restrict(sid);
      return null;
    }
    return id;
  }

  // Restore a room just once, inside the first successful save or restore
  // for it. A new draft during startup cannot replace an older live ticket.
  function hydrate(sid, id) {
    if (!restoring.delete(sid)) return;
    let slot = items.findIndex(it => it.sessionId === sid);
    if (slot < 0) slot = items.length;
    for (const row of rows().filter(usable).slice(0, LIMIT)) {
      if (row.sessionId !== sid) continue;
      // Legacy rows predate accountId. Require continuity of the signed-in
      // browser user AND the server's exact original session owner ID.
      if (row.accountId === undefined ? previousUser !== account.username : row.accountId !== id) continue;
      items.splice(slot++, 0, restoreItem(record(row, id)));
    }
  }

  async function persist(sid) {
    const version = versions.get(sid);
    const id = await authorize(sid);
    if (!id || !active() || versions.get(sid) !== version || restricted(sid)) return;
    hydrate(sid, id);
    const current = mine(sid).filter(it => !it.memoryOnly && !it.pendingUpload && usable(it));
    current.forEach(it => allowed.add(it));
    const others = rows().filter(row => usable(row) && row.sessionId !== sid);
    write([...others, ...current.map(it => record(it, id))]);
    refresh();
  }

  async function save(sid, retire) {
    if (!active() || !sid) return;
    advance(sid);
    // Retire a sendable draft before steering. The next durable state for
    // these words is a ticket for one run, never a second outgoing message.
    if (retire) {
      allowed.delete(retire);
      discard(row => row.sessionId === sid && row.createdAt === retire.createdAt);
    }
    refresh();
    if (!restoring.has(sid) && !mine(sid).length) return;
    if (restricted(sid)) return restrict(sid);
    // Each new change supersedes the preceding write. A steer must wait for
    // the writer that actually carries its ticket, even after several edits.
    let pending = persist(sid);
    writes.set(sid, pending);
    while (pending) {
      await pending;
      if (writes.get(sid) === pending) writes.delete(sid);
      pending = writes.get(sid);
    }
  }

  async function restore() {
    const stored = rows();
    if (!stored.length) return;
    for (const row of stored.filter(usable).slice(0, LIMIT)) restoring.add(row.sessionId);
    if (!restoring.size) return discard(() => true);
    await Promise.all([...restoring].map(sid => save(sid)));
  }

  async function transfer(item, destination) {
    const source = item.sessionId;
    const rooms = destination ? [source, destination] : [source];
    const before = rooms.map(sid => versions.get(sid));
    const grants = await Promise.all(rooms.map(authorize));
    return () => grants.every(Boolean) && item.sessionId === source && shareable(item)
      && rooms.every((sid, i) => versions.get(sid) === before[i] && !restricted(sid));
  }

  function invalidate(sid) {
    if (!sid || !active()) return;
    restrict(sid);
    if (channel && active()) channel.postMessage(sid);
    else {
      // A storage event conveys only an instruction to recheck. Even the
      // raising tab with an empty queue wakes other tabs' pending writes.
      Storage.set(RECHECK, '1');
      Storage.remove(RECHECK);
    }
  }

  try {
    channel = new BroadcastChannel(RECHECK);
    channel.onmessage = event => restrict(event.data);
  } catch (_) { /* storage event fallback */ }
  window.addEventListener('pantheon:queue-restricted', event => invalidate(event.detail?.sessionId));
  window.addEventListener('storage', event => {
    if (event.key === null || (event.key === USER && (!event.newValue
        || (event.oldValue && event.oldValue !== event.newValue)
        || (account && event.newValue !== account.username)))) {
      stop();
    } else if (event.key === RECHECK && event.newValue && active()) {
      for (const sid of new Set([...restoring, ...items.map(it => it.sessionId)])) {
        mine(sid).forEach(it => allowed.delete(it));
        save(sid);
      }
    }
  });

  return { active, save, restore, shareable, transfer, invalidate };
}
