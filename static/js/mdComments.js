// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2488`. Comments on a written document: a remark pinned to some words,
// kept beside the document (never in its text) at
// `/api/document/{id}/comments`. This module holds the two rules the editor
// needs and the calls it makes; `document.js` draws the Comments menu.
//
// A comment keeps the words it was made on, a few words before them and
// where they started. The text moves as the writer works, so `locate` finds
// the words again: the copy with the same words before it, nearest to where
// they were; failing that, the nearest copy; failing that, nothing, and the
// comment says its words have changed. Positions are the editor's own
// (a browser string's UTF-16 index), which is what the server stores.

/** How many characters before the words tell two copies of them apart. */
export const PREFIX_LEN = 32;

/** The anchor for a comment on `text.slice(from, to)`. */
export function anchorOf(text, from, to) {
  const src = String(text ?? '');
  const a = Math.max(0, Math.min(from, to, src.length));
  const b = Math.max(a, Math.min(Math.max(from, to), src.length));
  return { quote: src.slice(a, b), prefix: src.slice(Math.max(0, a - PREFIX_LEN), a), position: a };
}

/**
 * Where a comment's words are now: `{from, to, moved}`, or null when they are
 * gone. `moved` says the words are not where the comment last had them, so
 * the editor can store the new place.
 */
export function locate(text, anchor) {
  const src = String(text ?? '');
  const quote = String(anchor?.quote ?? '');
  if (!quote) return null;
  const prefix = String(anchor?.prefix ?? '');
  const pos = Number(anchor?.position) || 0;
  let best = null;
  for (let at = src.indexOf(quote); at !== -1; at = src.indexOf(quote, at + 1)) {
    const fits = !prefix || src.slice(Math.max(0, at - prefix.length), at) === prefix;
    const score = [fits ? 0 : 1, Math.abs(at - pos)];
    if (!best || score[0] < best.score[0] || (score[0] === best.score[0] && score[1] < best.score[1])) {
      best = { at, score };
    }
  }
  if (!best) return null;
  return { from: best.at, to: best.at + quote.length, moved: best.at !== pos };
}

/** A line of a comment's words for the list: one line, cut at `max`. */
export function snippet(quote, max = 80) {
  const one = String(quote ?? '').replace(/\s+/g, ' ').trim();
  return one.length > max ? one.slice(0, max - 1).trimEnd() + '…' : one;
}

async function _json(res) {
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = j.detail;
    throw new Error(typeof d === 'string' ? d : `The request failed (${res.status}).`);
  }
  return j;
}

/** The comment calls for one document. `fetchFn` is for tests. */
export function commentsApi(apiBase, docId, fetchFn = (...a) => fetch(...a)) {
  const doc = encodeURIComponent(docId);
  const json = (method, body) => ({
    method,
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  return {
    list: () => fetchFn(`${apiBase}/api/document/${doc}/comments`, { credentials: 'same-origin' })
      .then(_json).then((j) => j.comments || []),
    create: (anchor, body) => fetchFn(`${apiBase}/api/document/${doc}/comments`, json('POST', { ...anchor, body }))
      .then(_json),
    // `B2557`: an answer under a comment, in its thread.
    reply: (replyTo, body) => fetchFn(`${apiBase}/api/document/${doc}/comments`, json('POST', { reply_to: replyTo, body }))
      .then(_json),
    update: (id, patch) => fetchFn(`${apiBase}/api/document/${doc}/comments/${encodeURIComponent(id)}`, json('PATCH', patch))
      .then(_json),
    remove: (id) => fetchFn(`${apiBase}/api/document/${doc}/comments/${encodeURIComponent(id)}`, { method: 'DELETE', credentials: 'same-origin' })
      .then(_json),
  };
}

export default { PREFIX_LEN, anchorOf, locate, snippet, commentsApi };
