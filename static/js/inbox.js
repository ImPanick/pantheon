// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/inbox.js — `B2555`. The bell beside Settings, and the inbox it opens.
//
// What has happened to a person in Pantheon while they were elsewhere: they
// were named in a card comment or a design note, or something was shared with
// them or their group. Each row says who did what, opens what it is about,
// and is marked read once opened; "Mark all read" clears the rest. The rows
// are the person's own (`GET /api/notifications`, `routes/notification_routes.py`);
// how they also reach a phone or a mailbox, and when they stay quiet, is
// Settings > Notifications. The bell asks for its count once a minute and
// whenever the page comes back into view.

const $ = (id) => document.getElementById(id);
const ASK_EVERY_MS = 60 * 1000;
let _timer = null;
let _open = false;

/** What the bell's badge shows for *n* unread. */
export function countLabel(n) {
  const k = Math.max(0, Number(n) || 0);
  return k === 0 ? '' : k > 99 ? '99+' : String(k);
}

/** "just now", "5 min ago", "3 h ago", or the day. */
export function whenLabel(iso, now = Date.now()) {
  const t = Date.parse(iso || '');
  if (!Number.isFinite(t)) return '';
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(t).toLocaleDateString();
}

/** Only a route of this app is followed; anything else opens nothing. */
export function safeLink(link) {
  const s = typeof link === 'string' ? link : '';
  return /^#\/[\w\-./%:?=&]*$/.test(s) ? s : '';
}

async function _ask(method, url, body) {
  try {
    const res = await fetch(url, {
      method, credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!res.ok) return null;
    return await res.json().catch(() => null);
  } catch (_) {
    return null;
  }
}

function _badge(unread) {
  const bell = $('inbox-bell');
  const badge = $('inbox-bell-count');
  if (!bell || !badge) return;
  const label = countLabel(unread);
  badge.textContent = label;
  badge.hidden = !label;
  bell.title = label ? `Inbox: ${unread} unread` : 'Inbox';
  bell.setAttribute('aria-label', bell.title);
}

function _row(n) {
  const li = document.createElement('li');
  li.className = `inbox-item${n.read ? '' : ' is-unread'}`;
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'inbox-item-btn';
  const title = document.createElement('span');
  title.className = 'inbox-item-title';
  title.textContent = n.title || 'Pantheon';
  b.appendChild(title);
  if (n.body) {
    const body = document.createElement('span');
    body.className = 'inbox-item-body';
    body.textContent = n.body;
    b.appendChild(body);
  }
  const when = document.createElement('time');
  when.className = 'inbox-item-when';
  when.dateTime = n.at || '';
  when.textContent = whenLabel(n.at);
  b.appendChild(when);
  b.addEventListener('click', async () => {
    if (!n.read) {
      const got = await _ask('POST', '/api/notifications/read', { ids: [n.id] });
      if (got) _badge(got.unread);
    }
    const link = safeLink(n.link);
    close();
    if (link) location.hash = link.slice(1);
  });
  li.appendChild(b);
  return li;
}

async function _draw() {
  const list = $('inbox-list');
  const all = $('inbox-mark-all');
  if (!list) return;
  const data = await _ask('GET', '/api/notifications');
  list.replaceChildren();
  if (!data) {
    list.appendChild(Object.assign(document.createElement('li'), { className: 'inbox-empty', textContent: 'The inbox could not be read just now.' }));
    return;
  }
  _badge(data.unread);
  const rows = Array.isArray(data.items) ? data.items : [];
  if (!rows.length) {
    list.appendChild(Object.assign(document.createElement('li'), {
      className: 'inbox-empty',
      textContent: 'Nothing yet. You hear here when someone names you with @ or shares something with you.',
    }));
  }
  for (const n of rows) list.appendChild(_row(n));
  if (all) all.disabled = !data.unread;
}

export async function refresh() {
  const data = await _ask('GET', '/api/notifications?unread=true');
  const bell = $('inbox-bell');
  if (bell) bell.hidden = !data;   // signed out, or no account: no bell
  if (data) _badge(data.unread);
}

export function close() {
  const panel = $('inbox-panel');
  const bell = $('inbox-bell');
  _open = false;
  if (panel) panel.hidden = true;
  if (bell) bell.setAttribute('aria-expanded', 'false');
}

export async function open() {
  const panel = $('inbox-panel');
  const bell = $('inbox-bell');
  if (!panel) return;
  _open = true;
  panel.hidden = false;
  if (bell) bell.setAttribute('aria-expanded', 'true');
  await _draw();
}

export function init() {
  const bell = $('inbox-bell');
  if (!bell || bell.dataset.ready) return;
  bell.dataset.ready = '1';
  bell.addEventListener('click', (e) => {
    e.stopPropagation();
    if (_open) close(); else open();
  });
  const all = $('inbox-mark-all');
  if (all) {
    all.addEventListener('click', async () => {
      const got = await _ask('POST', '/api/notifications/read', { all: true });
      if (got) _draw();
    });
  }
  const prefs = $('inbox-settings');
  if (prefs) {
    prefs.addEventListener('click', () => {
      close();
      import('./settings.js?v=20261009census')
        .then((m) => m.default.open('notifications'))
        .catch((err) => console.error('Settings failed to load', err));
    });
  }
  document.addEventListener('click', (e) => {
    const panel = $('inbox-panel');
    if (_open && panel && !panel.contains(e.target)) close();
  });
  document.addEventListener('keydown', (e) => { if (_open && e.key === 'Escape') close(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  refresh();
  clearInterval(_timer);
  _timer = setInterval(() => { if (!document.hidden) refresh(); }, ASK_EVERY_MS);
}

if (typeof document !== 'undefined' && document.getElementById) init();
