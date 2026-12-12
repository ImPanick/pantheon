// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/sharedWithMe.js — `B2557`. *Shared with you* in the Library.
//
// What someone else shared with this account, above the person's own list in
// the Library's Documents and Research tabs: a document opens in the editor at
// the role it was shared with (`GET /api/documents/shared/with-me`), a research
// report opens read-only (`GET /api/research/shared/with-me`), and in the
// Chats tab a copy of someone's chat opens to read (`GET /api/chat-snapshots`,
// `B2561`), and a chat someone brought this account into opens live (`GET
// /api/shared-chats`, `B2562`). Nothing shared:
// the strip is not drawn. A failure leaves it out; the person's own list is
// still there.

const SOURCES = {
  documents: { url: '/api/documents/shared/with-me', key: 'documents' },
  research: { url: '/api/research/shared/with-me', key: 'research' },
  // `B2561`: a read-only copy of someone's chat.
  chats: { url: '/api/chat-snapshots', key: 'shared' },
  // `B2562`: someone's chat this account was brought into, to read or send.
  liveChats: { url: '/api/shared-chats', key: 'shared', heading: 'Chats you are in',
               words: { viewer: 'can read', editor: 'can read and send' } },
};

const ROLE_WORDS = { viewer: 'can view', commenter: 'can comment', editor: 'can edit' };

/** The list for *kind*, `[]` when there is none or it did not load. */
export async function sharedWithMe(kind) {
  const src = SOURCES[kind];
  if (!src) return [];
  try {
    const res = await fetch(src.url, { credentials: 'same-origin' });
    if (!res.ok) return [];
    const j = await res.json();
    return Array.isArray(j[src.key]) ? j[src.key] : [];
  } catch (_) {
    return [];
  }
}

/** One line under an item: whose it is, and what this reader may do. */
export function sharedLine(item, words = ROLE_WORDS) {
  const who = item.owner ? `From ${item.owner}` : 'Shared with you';
  return item.role && words[item.role] ? `${who} · you ${words[item.role]}` : who;
}

/**
 * Draw *kind*'s shared items into *host*, each a button that calls
 * `open(item)`. `focus`: an id to bring into view (the inbox's link).
 */
export async function drawShared(host, kind, { open, focus = null } = {}) {
  if (!host) return [];
  const items = await sharedWithMe(kind);
  host.replaceChildren();
  host.hidden = !items.length;
  if (!items.length) return items;
  const h = document.createElement('h3');
  h.className = 'doclib-shared-h';
  h.textContent = `${SOURCES[kind].heading || 'Shared with you'} (${items.length})`;
  host.appendChild(h);
  const list = document.createElement('ul');
  list.className = 'doclib-shared-list';
  for (const item of items) {
    const li = document.createElement('li');
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'doclib-shared-item';
    b.dataset.sharedId = item.id;
    const t = document.createElement('span');
    t.className = 'doclib-shared-t';
    t.textContent = item.title || item.query || item.label || 'Untitled';
    const s = document.createElement('span');
    s.className = 'doclib-shared-s';
    s.textContent = sharedLine(item, SOURCES[kind].words || ROLE_WORDS);
    b.append(t, s);
    b.addEventListener('click', () => open?.(item));
    li.appendChild(b);
    list.appendChild(li);
  }
  host.appendChild(list);
  if (focus) {
    const hit = host.querySelector(`[data-shared-id="${CSS.escape(focus)}"]`);
    if (hit) { hit.classList.add('is-focus'); hit.scrollIntoView({ block: 'nearest' }); }
  }
  return items;
}

export default { sharedWithMe, sharedLine, drawShared };
