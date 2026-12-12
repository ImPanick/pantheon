// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/chatSnapshots.js — `B2561`. A chat shared as a read-only copy.
//
// Team collaboration plan, phase 7, part 1. A chat's menu offers *Share a
// copy…*: the server copies the chat as it is now (`POST
// /api/session/{sid}/snapshots`) and the share dialog (`shareDialog.js`)
// shares that copy, to read, with people or a group. The copy opens in a
// dialog that draws each message as the Library's chat preview does; its
// owner can share it again or withdraw it. The Library's Chats tab lists the
// copies shared with you and the ones you shared, and the inbox's link
// (`#/chats/shared/<id>`) opens one. A Nobody, labeled or air-gapped chat is
// refused by the server, in its own words.

import markdownModule from './markdown.js';
import { openShareDialog } from './shareDialog.js';

export const ROUTE = /^#\/chats\/shared\/([^/?#]+)$/;

async function _call(url, opts = {}) {
  const res = await fetch(url, { credentials: 'same-origin', ...opts });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = j.detail;
    throw new Error(typeof d === 'string' ? d : `That didn't work (${res.status}).`);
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

/** A copy's date as the reader's clock says it. */
export function takenText(iso) {
  const d = iso ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return '';
  return d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

/** The line under a copy's title: whose it is and that it doesn't change. */
export function copyLine(snap) {
  const when = takenText(snap.taken_at);
  const whose = snap.role === 'owner' ? 'Your chat' : `${snap.owner}'s chat`;
  return `${whose} as it was${when ? ` on ${when}` : ''}. Messages sent later aren't in this copy.`;
}

/** Who said a message: the chat's owner, or the model by name. */
export function speaker(m, snap) {
  if (m.role === 'user') return snap.role === 'owner' ? 'You' : (snap.owner || 'Them');
  return m.model ? String(m.model).split('/').pop() : 'Assistant';
}

/** One message as the Library's chat preview draws it. */
export function messageHtml(m, snap) {
  let body;
  try { body = markdownModule.mdToHtml(m.text || ''); } catch (_) { body = _esc(m.text || ''); }
  const side = m.role === 'user' ? 'user' : 'assistant';
  return `<div class="doclib-chat-bubble-row ${side}"><div class="doclib-chat-bubble">`
    + `<span class="doclib-chat-msg-model">${_esc(speaker(m, snap))}</span>`
    + `<div class="doclib-chat-bubble-body">${body}</div></div></div>`;
}

/** Share a copy's people and groups (the owner's). */
export function shareCopy(snap) {
  return openShareDialog({
    url: `/api/chat-snapshots/${encodeURIComponent(snap.id)}/shares`,
    oneUrl: (id) => `/api/chat-snapshots/${encodeURIComponent(snap.id)}/shares/${encodeURIComponent(id)}`,
    title: `Share a copy of “${snap.title}”`,
    lead: 'They can read this chat as it is now. Messages you send later aren\'t added to the copy.',
    roles: ['viewer'],
  });
}

/** Copy the chat *chat* (`{id, name}`) now and share the copy. */
export async function shareChatCopy(chat) {
  const snap = await _call(`/api/session/${encodeURIComponent(chat.id)}/snapshots`, { method: 'POST' });
  return shareCopy(snap);
}

/** Withdraw a copy: it is gone for everyone it was shared with. */
export async function withdrawCopy(id) {
  return _call(`/api/chat-snapshots/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

function _clearRoute() {
  if (ROUTE.test(window.location?.hash || '')) {
    try { history.replaceState(null, '', window.location.pathname + window.location.search); } catch (_) { /* no history */ }
  }
}

/** Open one copy, read only. Answers the dialog, or null when it's gone. */
export async function openSnapshot(id, { onChange } = {}) {
  const dlg = _el('dialog', 'share-dlg chat-snap-dlg');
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
  const msgs = _el('div', 'chat-snap-msgs');
  const problem = _el('p', 'share-dlg-problem');
  problem.setAttribute('role', 'alert');
  problem.hidden = true;
  dlg.append(lead, msgs, problem);
  dlg.setAttribute('aria-label', 'Shared chat');
  dlg.addEventListener('close', () => { dlg.remove(); _clearRoute(); });
  document.body.appendChild(dlg);
  try { dlg.showModal(); } catch (_) { dlg.setAttribute('open', ''); }
  let snap;
  try {
    snap = await _call(`/api/chat-snapshots/${encodeURIComponent(id)}`);
  } catch (err) {
    problem.textContent = err.message;
    problem.hidden = false;
    return null;
  }
  title.textContent = snap.title || 'Untitled chat';
  dlg.setAttribute('aria-label', snap.title || 'Shared chat');
  lead.textContent = copyLine(snap);
  msgs.innerHTML = (snap.messages || []).map((m) => messageHtml(m, snap)).join('');
  if (snap.role === 'owner') {
    const actions = _el('div', 'chat-snap-actions');
    const share = _el('button', 'share-dlg-go', 'Share…');
    share.type = 'button';
    share.addEventListener('click', () => shareCopy(snap));
    const withdraw = _el('button', 'share-dlg-remove', 'Withdraw this copy');
    withdraw.type = 'button';
    withdraw.addEventListener('click', async () => {
      withdraw.disabled = true;
      try { await withdrawCopy(snap.id); onChange?.(); dlg.close(); } catch (err) {
        withdraw.disabled = false;
        problem.textContent = err.message;
        problem.hidden = false;
      }
    });
    actions.append(withdraw, share);
    dlg.insertBefore(actions, problem);
  }
  return dlg;
}

/** *Copies you shared* in the Library's Chats tab: each opens, to share
 *  again or withdraw. Nothing shared: the strip is not drawn. */
export async function drawMyCopies(host) {
  if (!host) return [];
  let mine = [];
  try { mine = (await _call('/api/chat-snapshots')).mine || []; } catch (_) { mine = []; }
  host.replaceChildren();
  host.hidden = !mine.length;
  if (!mine.length) return mine;
  host.appendChild(_el('h3', 'doclib-shared-h', `Copies you shared (${mine.length})`));
  const list = _el('ul', 'doclib-shared-list');
  for (const snap of mine) {
    const li = document.createElement('li');
    const b = _el('button', 'doclib-shared-item');
    b.type = 'button';
    b.dataset.sharedId = snap.id;
    const people = snap.shared_with === 1 ? '1 share' : `${snap.shared_with || 0} shares`;
    b.append(_el('span', 'doclib-shared-t', snap.title || 'Untitled chat'),
      _el('span', 'doclib-shared-s', `${takenText(snap.taken_at)} · ${people}`));
    b.addEventListener('click', () => openSnapshot(snap.id, { onChange: () => drawMyCopies(host) }));
    li.appendChild(b);
    list.appendChild(li);
  }
  host.appendChild(list);
  return mine;
}

function _fromHash() {
  const m = (window.location?.hash || '').match(ROUTE);
  if (m) openSnapshot(decodeURIComponent(m[1]));
}

if (typeof window !== 'undefined' && window.addEventListener) {
  window.addEventListener('hashchange', _fromHash);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _fromHash);
  else _fromHash();
}

export default { ROUTE, takenText, copyLine, speaker, messageHtml, shareCopy, shareChatCopy, withdrawCopy, openSnapshot, drawMyCopies };
