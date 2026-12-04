// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2405`. Tags on a person's chats, in the sidebar.
//
// A chat's tags arrive with it on `/api/sessions` (`tags: [{slug, display,
// source, pinned}]`), and every tagged chat is on the first page, so what the
// sidebar holds is every tag the person has. This module is the sidebar's
// half of them: the chips on a row, the filter bar above the list, the "By
// tag" grouping, and the calls that change a chat's tags. The rules (whose
// chat, how a tag is spelled, a person's tag is pinned) are the server's,
// `src/chat_tags.py`; what comes back from a change is the chat's tags as the
// server now holds them.
//
// Reached bare, like `sessions.js` (`B780`).

const API_BASE = window.location.origin;

/** How many chips a row shows before "+n". */
export const ROW_CHIPS = 2;

/** A chat's tags, always an array. */
export function tagsOf(session) {
  return Array.isArray(session && session.tags) ? session.tags : [];
}

/**
 * Every tag across `sessions`, most used first, then by name:
 * `[{slug, display, count}]`. The filter bar and the "Tags" menu's
 * suggestions read this, so a tag on one chat is offered on the next.
 */
export function tagVocabulary(sessions) {
  const seen = new Map();
  for (const s of sessions || []) {
    for (const t of tagsOf(s)) {
      const hit = seen.get(t.slug);
      if (hit) hit.count += 1;
      else seen.set(t.slug, { slug: t.slug, display: t.display, count: 1 });
    }
  }
  return [...seen.values()].sort((a, b) => (b.count - a.count) || a.display.localeCompare(b.display));
}

/**
 * Only the chats that carry every tag in `slugs`. No tags picked: all of them.
 */
export function filterByTags(sessions, slugs) {
  const want = [...(slugs || [])];
  if (!want.length) return sessions;
  return sessions.filter((s) => {
    const have = new Set(tagsOf(s).map((t) => t.slug));
    return want.every((slug) => have.has(slug));
  });
}

/**
 * "By tag": one group per tag, by name, a chat under each tag it carries,
 * in the order given; the untagged chats after them.
 * Returns `{ groups: [{slug, display, sessions}], untagged }`.
 */
export function groupByTag(sessions) {
  const groups = new Map();
  const untagged = [];
  for (const s of sessions || []) {
    const tags = tagsOf(s);
    if (!tags.length) { untagged.push(s); continue; }
    for (const t of tags) {
      if (!groups.has(t.slug)) groups.set(t.slug, { slug: t.slug, display: t.display, sessions: [] });
      groups.get(t.slug).sessions.push(s);
    }
  }
  const ordered = [...groups.values()].sort((a, b) => a.display.localeCompare(b.display));
  return { groups: ordered, untagged };
}

/**
 * The chips on a chat's row: the first `max` tags, then "+n" for the rest.
 * Each chip says its whole tag in its title; a pinned one (the person's own)
 * is marked so. `null` when the chat has no tags.
 */
export function tagChips(session, max = ROW_CHIPS) {
  const tags = tagsOf(session);
  if (!tags.length) return null;
  const wrap = document.createElement('span');
  wrap.className = 'session-tag-chips';
  wrap.setAttribute('aria-label', 'Tags: ' + tags.map((t) => t.display).join(', '));
  for (const t of tags.slice(0, max)) {
    const chip = document.createElement('span');
    chip.className = 'session-tag-chip' + (t.pinned ? ' is-pinned' : '');
    chip.textContent = t.display;
    chip.title = t.pinned ? `${t.display} (yours)` : `${t.display} (suggested)`;
    chip.dataset.tag = t.slug;
    wrap.appendChild(chip);
  }
  if (tags.length > max) {
    const more = document.createElement('span');
    more.className = 'session-tag-chip session-tag-more';
    more.textContent = `+${tags.length - max}`;
    more.title = tags.slice(max).map((t) => t.display).join(', ');
    wrap.appendChild(more);
  }
  return wrap;
}

/**
 * The bar above the chat list that narrows it to chats carrying the picked
 * tags. Each tag is a toggle button (`aria-pressed`); "Clear" drops them
 * all. `onChange(nextSlugs)` is called with the new pick. `null` when there
 * are no tags to pick.
 */
export function tagFilterBar(vocabulary, picked, onChange) {
  if (!vocabulary || !vocabulary.length) return null;
  const chosen = new Set(picked || []);
  const bar = document.createElement('div');
  bar.className = 'session-tag-filter';
  bar.setAttribute('role', 'toolbar');
  bar.setAttribute('aria-label', 'Show chats tagged');
  for (const t of vocabulary) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'session-tag-filter-btn' + (chosen.has(t.slug) ? ' is-on' : '');
    btn.setAttribute('aria-pressed', chosen.has(t.slug) ? 'true' : 'false');
    btn.dataset.tag = t.slug;
    btn.textContent = t.display;
    btn.title = `${t.count} chat${t.count === 1 ? '' : 's'}`;
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const next = new Set(chosen);
      if (next.has(t.slug)) next.delete(t.slug); else next.add(t.slug);
      onChange([...next]);
    });
    bar.appendChild(btn);
  }
  if (chosen.size) {
    const clear = document.createElement('button');
    clear.type = 'button';
    clear.className = 'session-tag-filter-btn session-tag-filter-clear';
    clear.textContent = 'Clear';
    clear.addEventListener('click', (e) => { e.stopPropagation(); onChange([]); });
    bar.appendChild(clear);
  }
  return bar;
}

async function _send(url, method, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = {};
  try { data = await res.json(); } catch (_) { /* an empty answer */ }
  if (!res.ok) {
    const why = (data && (data.detail || data.message)) || `The tag could not be saved (${res.status}).`;
    throw new Error(typeof why === 'string' ? why : 'The tag could not be saved.');
  }
  return Array.isArray(data.tags) ? data.tags : [];
}

const _sid = (sid) => encodeURIComponent(sid);
const _slug = (slug) => encodeURIComponent(slug);

/** Put a tag on a chat; it is the person's, so it is pinned. The chat's tags. */
export function addTag(sid, text) {
  return _send(`${API_BASE}/api/session/${_sid(sid)}/tags`, 'POST', { tag: text });
}
/** Change a tag's words on one chat. The chat's tags. */
export function renameTag(sid, slug, text) {
  return _send(`${API_BASE}/api/session/${_sid(sid)}/tags/${_slug(slug)}`, 'PATCH', { tag: text });
}
/** Pin (the model leaves it alone) or unpin a tag. The chat's tags. */
export function pinTag(sid, slug, pinned) {
  return _send(`${API_BASE}/api/session/${_sid(sid)}/tags/${_slug(slug)}`, 'PATCH', { pinned: !!pinned });
}
/** Take a tag off a chat. The chat's tags. */
export function removeTag(sid, slug) {
  return _send(`${API_BASE}/api/session/${_sid(sid)}/tags/${_slug(slug)}`, 'DELETE');
}

/**
 * `B2407`. A chat's tag history, newest first: `[{action, old_slug, new_slug,
 * actor, reason, ts}]`. Every change is there, the person's and the model's,
 * and so is every change the model asked for and was refused.
 */
export async function fetchTagHistory(sid) {
  const res = await fetch(`${API_BASE}/api/session/${_sid(sid)}/tags/history`);
  let data = {};
  try { data = await res.json(); } catch (_) { /* an empty answer */ }
  if (!res.ok) {
    const why = (data && data.detail) || `The tag history could not be read (${res.status}).`;
    throw new Error(typeof why === 'string' ? why : 'The tag history could not be read.');
  }
  return Array.isArray(data.history) ? data.history : [];
}

/** Who made a change, in words: "You", or the model by its name. */
export function tagActor(actor) {
  const a = String(actor || '');
  if (!a || a === 'user') return 'You';
  if (a.startsWith('model:')) return a.slice(6) ? `The model (${a.slice(6)})` : 'The model';
  if (a === 'model') return 'The model';
  return a;
}

/**
 * One history row as a line a person reads: `{label, note}`, the label what
 * happened and who did it, the note when and why. `display` maps a slug to
 * the words the sidebar shows for it, where it still has them.
 */
export function describeTagEvent(ev, display = {}) {
  const name = (slug) => (slug && display[slug]) || slug || '';
  const who = tagActor(ev && ev.actor);
  const oldT = name(ev && ev.old_slug);
  const newT = name(ev && ev.new_slug);
  let what;
  switch (ev && ev.action) {
    case 'add': what = `${who} added "${newT}"`; break;
    case 'rename': what = `${who} renamed "${oldT}" to "${newT}"`; break;
    case 'drop': what = `${who} removed "${oldT}"`; break;
    case 'pin': what = `${who} pinned "${newT || oldT}"`; break;
    case 'unpin': what = `${who} unpinned "${newT || oldT}"`; break;
    case 'refuse': what = `${who} was stopped from changing "${oldT || newT}"`; break;
    default: what = `${who} changed "${newT || oldT}"`;
  }
  let when = '';
  const t = ev && ev.ts ? new Date(ev.ts) : null;
  if (t && !Number.isNaN(t.getTime())) when = t.toLocaleString();
  const note = [when, ev && ev.reason ? String(ev.reason) : ''].filter(Boolean).join(' \u00b7 ');
  return { label: what, note };
}

export default {
  ROW_CHIPS, tagsOf, tagVocabulary, filterByTags, groupByTag, tagChips, tagFilterBar,
  addTag, renameTag, pinTag, removeTag, fetchTagHistory, tagActor, describeTagEvent,
};
