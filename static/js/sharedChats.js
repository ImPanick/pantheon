// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/sharedChats.js — `B2562`. People take part in a chat live.
//
// Team collaboration plan, phase 7, part 2. A chat's menu offers *Share with
// people…*: the share dialog (`shareDialog.js`) gives a person or a group the
// chat to read, or to read and send to. The chat opens for them in a pane
// (`#/chats/live/<id>`, the inbox's link, *Shared with me* and the Library's
// Chats tab): every message with who said it, kept current by
// `GET /api/shared-chats/{id}/watch`, and for someone who may send, a box that
// sends through `POST /api/chat_stream` as the owner's composer does. Their
// own answer streams in as it comes; everyone else sees that an answer is
// coming, then the answer. The owner opens the same pane from the menu.

import markdownModule from './markdown.js';
import { openShareDialog } from './shareDialog.js';
import { sseEvents } from './apolloPaneModel.js';
import { cloudNoticeTitle, sendToProvider } from './chatLabels.js';   // `B2563`

export const ROUTE = /^#\/chats\/live\/([^/?#]+)$/;
export const ROLE_WORDS = { viewer: 'Can read', editor: 'Can read and send' };

async function _call(url, opts = {}) {
  const res = await fetch(url, { credentials: 'same-origin', ...opts });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = j.detail;
    const err = new Error(typeof d === 'string' ? d : (j.sentence || `That didn't work (${res.status}).`));
    err.status = res.status;
    throw err;
  }
  return j;
}

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function _esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/** Who said a message: a person by name ("You" for the reader), or the
 *  model by its short name. */
export function speaker(m) {
  if (m.role === 'user') return m.author || 'Former member';
  return m.model ? String(m.model).split('/').pop() : 'Assistant';
}

/** One message as the Library's chat preview draws it. */
export function messageHtml(m) {
  let body;
  try { body = markdownModule.mdToHtml(m.text || ''); } catch (_) { body = _esc(m.text || ''); }
  const side = m.role === 'user' ? (m.author === 'You' ? 'user' : 'user other') : 'assistant';
  return `<div class="doclib-chat-bubble-row ${side}"><div class="doclib-chat-bubble">`
    + `<span class="doclib-chat-msg-model">${_esc(speaker(m))}</span>`
    + `<div class="doclib-chat-bubble-body">${body}</div></div></div>`;
}

/** The line under the pane's title. */
export function chatLine(chat) {
  const whose = chat.role === 'owner' ? 'Your chat' : `${chat.owner}'s chat`;
  if (chat.running) return `${whose}. An answer is coming…`;
  if (chat.role === 'viewer') return `${whose}. You can read it as it goes.`;
  return `${whose}. Everyone in it sees what you send.`;
}

/** Share the chat *chat* (`{id, name, labeled}`) with people, to read or to
 *  send. `B2563`: a labeled chat goes to people by name, each with their own
 *  key to it. */
export function shareChat(chat) {
  return openShareDialog({
    url: `/api/session/${encodeURIComponent(chat.id)}/participants`,
    oneUrl: (id) => `/api/session/${encodeURIComponent(chat.id)}/participants/${encodeURIComponent(id)}`,
    title: `Share “${chat.name || 'this chat'}” with people`,
    lead: chat.labeled
      ? 'A labeled chat goes to people by name, each with their own key to it, and each time they open it is audited. They see the whole chat as it goes.'
      : 'They see the whole chat as it goes. Someone who can send runs their turns on the model the whole install shares, never on your own key.',
    roles: ['viewer', 'editor'],
    roleWords: ROLE_WORDS,
  });
}

async function _send(sid, text, onDelta) {
  const fd = new FormData();
  fd.append('message', text);
  fd.append('session', sid);
  fd.append('mode', 'chat');
  const res = await fetch('/api/chat_stream', { method: 'POST', credentials: 'same-origin', body: fd });
  if (!res.ok) {
    const j = await res.json().catch(() => ({}));
    const d = j.detail;
    const err = new Error(typeof d === 'string' ? d : (d && d.sentence) || `That didn't send (${res.status}).`);
    // `B2563`: a labeled chat names a cloud provider to each person first.
    err.notice = d && d.reason === 'cloud_notice' ? d.notice : null;
    throw err;
  }
  const reader = res.body && res.body.getReader ? res.body.getReader() : null;
  if (!reader) return;
  const dec = new TextDecoder();
  let buf = '';
  let said = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    const { events, rest } = sseEvents(buf);
    buf = rest;
    for (const ev of events) {
      if (typeof ev.error === 'string' && ev.error) throw new Error(ev.error);
      if (typeof ev.delta === 'string') { said += ev.delta; onDelta(said); }
    }
  }
}

function _clearRoute() {
  if (ROUTE.test(window.location?.hash || '')) {
    try { history.replaceState(null, '', window.location.pathname + window.location.search); } catch (_) { /* no history */ }
  }
}

/** Open the chat *sid* live. Answers the dialog, or null when it can't be
 *  opened (gone, or not shared with the reader). */
export async function openSharedChat(sid) {
  const dlg = _el('dialog', 'share-dlg chat-snap-dlg chat-live-dlg');
  const head = _el('header', 'share-dlg-h');
  const title = _el('h3', 'share-dlg-t', 'Shared chat');
  head.appendChild(title);
  const close = _el('button', 'share-dlg-x', '×');
  close.type = 'button';
  close.setAttribute('aria-label', 'Close');
  close.addEventListener('click', () => dlg.close());
  head.appendChild(close);
  dlg.appendChild(head);
  const lead = _el('p', 'share-dlg-lead');
  lead.setAttribute('aria-live', 'polite');
  const msgs = _el('div', 'chat-snap-msgs');
  const problem = _el('p', 'share-dlg-problem');
  problem.setAttribute('role', 'alert');
  problem.hidden = true;
  dlg.append(lead, msgs, problem);
  dlg.setAttribute('aria-label', 'Shared chat');
  let open = true;
  dlg.addEventListener('close', () => { open = false; dlg.remove(); _clearRoute(); });
  document.body.appendChild(dlg);
  try { dlg.showModal(); } catch (_) { dlg.setAttribute('open', ''); }
  const say = (err) => { problem.textContent = err ? err.message : ''; problem.hidden = !err; };

  const base = `/api/shared-chats/${encodeURIComponent(sid)}`;
  let chat;
  try { chat = await _call(base); } catch (err) { say(err); return null; }
  let count = 0;
  let live = null;
  const draw = (c) => {
    chat = c;
    title.textContent = c.title || 'Untitled chat';
    dlg.setAttribute('aria-label', c.title || 'Shared chat');
    lead.textContent = chatLine(c);
    if (c.messages.length) {
      if (live) { live.remove(); live = null; }
      msgs.insertAdjacentHTML('beforeend', c.messages.map(messageHtml).join(''));
      msgs.scrollTop = msgs.scrollHeight;
    }
    count = c.count;
  };
  draw(chat);

  if (chat.role !== 'viewer') {
    const form = _el('form', 'chat-live-form');
    const box = _el('textarea', 'chat-live-box');
    box.rows = 2;
    box.placeholder = 'Message everyone in this chat';
    box.setAttribute('aria-label', 'Message');
    const go = _el('button', 'share-dlg-go', 'Send');
    go.type = 'submit';
    form.append(box, go);
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const text = box.value.trim();
      if (!text || go.disabled) return;
      go.disabled = true;
      say(null);
      live = document.createElement('div');
      live.innerHTML = messageHtml({ role: 'assistant', text: '…' });
      msgs.appendChild(live);
      const bodyEl = live.querySelector('.doclib-chat-bubble-body');
      try {
        box.value = '';
        await _send(sid, text, (said) => { if (bodyEl) bodyEl.textContent = said; msgs.scrollTop = msgs.scrollHeight; });
      } catch (err) {
        box.value = text;
        say(err);
        if (live) { live.remove(); live = null; }
        dlg.querySelector('.chat-live-notice')?.remove();
        if (err.notice) form.before(_noticeCard(sid, err.notice, () => { say(null); form.requestSubmit(); }));
      } finally {
        go.disabled = false;
      }
    });
    box.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
    });
    dlg.insertBefore(form, problem);
  }
  if (chat.role === 'owner') {
    const actions = _el('div', 'chat-snap-actions');
    const share = _el('button', 'share-dlg-go', 'People…');
    share.type = 'button';
    share.addEventListener('click', () => shareChat({ id: sid, name: chat.title }));
    actions.appendChild(share);
    dlg.insertBefore(actions, problem);
  }

  (async () => {
    while (open) {
      try {
        const c = await _call(`/api/shared-chats/${encodeURIComponent(sid)}/watch?after=${count}&running=${chat.running ? 1 : 0}`);
        if (open) draw(c);
      } catch (err) {
        if (!open) break;
        say(err);
        if (err.status === 404 || err.status === 401) break;
        await new Promise((r) => setTimeout(r, 5000));
      }
    }
  })();
  return dlg;
}

/** `B2563`. The cloud notice of a labeled chat, for the person sending:
 *  what the provider keeps, and their "Send to <provider>". */
function _noticeCard(sid, notice, then) {
  const card = _el('div', 'chat-live-notice');
  card.setAttribute('role', 'group');
  card.append(_el('strong', '', cloudNoticeTitle(notice)), _el('p', '', notice.sentence || ''));
  const go = _el('button', 'share-dlg-go', `Send to ${notice.provider_label || 'this provider'}`);
  go.type = 'button';
  go.addEventListener('click', async () => {
    go.disabled = true;
    try {
      await sendToProvider(sid, notice.url);
      card.remove();
      then();
    } catch (err) {
      go.disabled = false;
      card.append(_el('p', 'share-dlg-problem', err.message));
    }
  });
  card.appendChild(go);
  return card;
}

function _fromHash() {
  const m = (window.location?.hash || '').match(ROUTE);
  if (m) openSharedChat(decodeURIComponent(m[1]));
}

if (typeof window !== 'undefined' && window.addEventListener) {
  window.addEventListener('hashchange', _fromHash);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _fromHash);
  else _fromHash();
}

export default { ROUTE, ROLE_WORDS, speaker, messageHtml, chatLine, shareChat, openSharedChat };
