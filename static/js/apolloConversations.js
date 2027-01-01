// SPDX-License-Identifier: AGPL-3.0-or-later
//
// apolloConversations.js — start a new conversation with Apollo, and open an
// earlier one.
//
// The owner's test on a fresh deploy (2026-11-24): Apollo was "another generic
// Chat page that can't be cleared". Apollo's chat was one session for life and
// the generic delete refuses a chat with messages. `POST
// /api/apollo/conversations/new` starts a fresh chat and keeps the work
// (tasks, notebook, what Apollo knows, Spaces); the old chat is filed as an
// earlier conversation, listed by `GET /api/apollo/conversations/earlier`.
//
// Both controls sit in Apollo's bar (`apolloView.js`, `extraButtons`). The
// Earlier list opens in the page's flow under the bar, not over it.

import uiModule from './ui.js';
import { getSessionNavigationToken, selectSession } from './sessions.js';

const EARLIER_ID = 'apollo-earlier';

const NEW = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>';
const CLOCK = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></svg>';

let _onFresh = null;
let _opening = false;
let _earlierBtn = null;  // the bar's Earlier button, marked open while the list shows

function _say(msg) {
  try { uiModule.showToast(msg); } catch (_) { /* no toast host */ }
}

async function _api(path, { method = 'GET', body } = {}) {
  const opts = { method, credentials: 'same-origin', headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok) {
    const why = data && typeof data.detail === 'string' ? data.detail : `Apollo could not do that (${res.status}).`;
    throw new Error(why);
  }
  return data;
}

async function _space() {
  try {
    const Sp = await import('./apolloSpaces.js');
    return Sp.currentSpace();
  } catch (_) {
    return null;
  }
}

function _button(id, label, svg, onClick) {
  const b = document.createElement('button');
  b.type = 'button';
  b.id = id;
  b.className = 'apo-bar-btn apo-bar-btn-text';
  b.title = label;
  b.setAttribute('aria-label', label);
  b.innerHTML = svg;
  const words = document.createElement('span');
  words.className = 'apo-bar-btn-words';
  words.textContent = label;
  b.appendChild(words);
  b.addEventListener('click', onClick);
  return b;
}

/** Start a new conversation in the space Apollo is in. Resolves to the
 *  response, or null when it was refused (the reason is said in a toast). */
export async function startNewConversation() {
  closeEarlier();
  const token = getSessionNavigationToken();
  let out;
  const space = await _space();
  try {
    if (getSessionNavigationToken() !== token) return null;
    out = await _api('/api/apollo/conversations/new', { method: 'POST', body: { space_id: space } });
  } catch (e) {
    _say(e.message);
    return null;
  }
  if (out.unchanged) {
    _say('This chat is already empty.');
    return out;
  }
  try { await _onFresh?.(out.session_id); } catch (_) { /* the caller's own trouble */ }
  // A space's chat is found from the spaces list, which still names the old
  // chat: read it again so the new one is recognised as that space's.
  try { await (await import('./apolloSpaces.js')).loadSpaces(); } catch (_) { /* spaces off */ }
  // The rotation committed, but a more recent navigation wins.
  if (getSessionNavigationToken() === token) await selectSession(out.session_id, { pinnedAssistant: !space });
  return out;
}

export function closeEarlier() {
  document.getElementById(EARLIER_ID)?.remove();
  _earlierBtn?.setAttribute('aria-expanded', 'false');
}

function _when(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

/** Show the earlier conversations under the bar; pressing one opens it. */
export async function toggleEarlier() {
  if (document.getElementById(EARLIER_ID)) { closeEarlier(); return; }
  const history = document.getElementById('chat-history');
  if (!history || !history.parentNode) return;
  const box = document.createElement('section');
  box.id = EARLIER_ID;
  box.className = 'apo-earlier';
  box.setAttribute('aria-label', 'Earlier chats');
  function dismiss(e) {
    if (e.key !== 'Escape') return;
    e.preventDefault();
    e.stopPropagation();
    closeEarlier();
    _earlierBtn?.focus();
  }
  box.addEventListener('keydown', dismiss);
  const head = document.createElement('div');
  head.className = 'apo-earlier-t';
  head.textContent = 'Earlier chats';
  box.appendChild(head);
  history.parentNode.insertBefore(box, history);
  _earlierBtn?.setAttribute('aria-expanded', 'true');

  const pending = document.createElement('p');
  pending.className = 'apo-earlier-none';
  pending.setAttribute('role', 'status');
  pending.textContent = 'Reading earlier chats…';
  box.appendChild(pending);
  let rows = [];
  try {
    rows = (await _api('/api/apollo/conversations/earlier')).conversations || [];
  } catch (e) {
    rows = null;
    const p = document.createElement('p');
    p.className = 'apo-earlier-none';
    p.textContent = e.message;
    box.appendChild(p);
  }
  pending.remove();
  if (document.getElementById(EARLIER_ID) !== box) return;
  if (rows && !rows.length) {
    const p = document.createElement('p');
    p.className = 'apo-earlier-none';
    p.textContent = 'No earlier chats yet. Start a new one and this one moves here.';
    box.appendChild(p);
  }
  for (const r of rows || []) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'apo-earlier-row';
    b.dataset.session = r.session_id;
    const name = document.createElement('span');
    name.className = 'apo-earlier-name';
    name.textContent = r.name;
    const when = document.createElement('span');
    when.className = 'apo-earlier-when';
    when.textContent = _when(r.last_message_at);
    b.appendChild(name);
    b.appendChild(when);
    b.addEventListener('click', () => { closeEarlier(); selectSession(r.session_id); });
    box.appendChild(b);
  }
}

/** The two bar buttons, as factories for `enterApolloView({ extraButtons })`.
 *  `onFresh(sessionId)` runs once Apollo has moved to a new chat, before it
 *  is opened, so the caller can drop what it cached about the old one. */
export function barButtons({ onFresh } = {}) {
  _onFresh = onFresh || null;
  return [
    () => {
      const b = _button('apollo-new-btn', 'New chat', NEW, async () => {
        if (_opening) return;
        _opening = true;
        const words = b.querySelector('.apo-bar-btn-words');
        b.setAttribute('aria-busy', 'true');
        b.setAttribute('aria-disabled', 'true');
        b.setAttribute('aria-label', 'Starting a new chat');
        words.textContent = 'Starting…';
        try {
          await startNewConversation();
        } catch (_) {
          _say('Could not open the new chat. Reopen Apollo to check which chat is active.');
        } finally {
          _opening = false;
          words.textContent = 'New chat';
          b.setAttribute('aria-label', 'New chat');
          b.setAttribute('aria-disabled', 'false');
          b.setAttribute('aria-busy', 'false');
        }
      });
      return b;
    },
    () => {
      const b = _button('apollo-earlier-btn', 'Earlier', CLOCK, () => { toggleEarlier(); });
      b.setAttribute('aria-expanded', 'false');
      b.setAttribute('aria-controls', EARLIER_ID);
      b.addEventListener('keydown', (e) => {
        if (!document.getElementById(EARLIER_ID)) return;
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          closeEarlier();
        } else if (e.key === 'ArrowDown') {
          e.preventDefault();
          document.querySelector('#apollo-earlier .apo-earlier-row')?.focus();
        }
      });
      _earlierBtn = b;
      return b;
    },
  ];
}
