// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * `B2260`–`B2263`. Reply to a highlighted part of an earlier message.
 *
 * Panick (2026-12-03): highlighting any portion of a prior message, the
 * person's own or the model's, brings up a reply-to box that carries the
 * highlighted words as the context for the next message.
 *
 * How it hangs together:
 *
 * - Selecting words inside one message's body in `#chat-history` shows a
 *   small "Reply" button by the selection (above it with a mouse, below it on
 *   a touch screen, where the phone's own copy menu sits above).
 * - Pressing it adds the words to the tray inside the message box
 *   (`#reply-quotes`): one chip per passage, each with its ×, up to
 *   `MAX_QUOTES`.
 * - On send, `chat.js` folds the passages into the message as a plain-text
 *   preamble (`withQuotes`), so the model reads them as part of the person's
 *   turn and the saved message keeps them: a reload, an export and the model's
 *   history all hold the same words. `splitQuotes` reads them back, and the
 *   bubble draws them as quote cards above what the person wrote
 *   (`renderQuoteCards`).
 *
 * The preamble is English a model reads without being told about it:
 *
 *     ↪ Replying to this part of your reply:
 *     > Build the tree from those tokens, one rule per grammar line.
 *
 *     Why one rule per grammar line?
 *
 * This module touches no other module's state; `chat.js` asks it for the
 * passages (`list`) and empties the tray once the message is on its way
 * (`clear`).
 */

export const MAX_QUOTES = 6;
export const MAX_QUOTE_CHARS = 4000;

const HEADS = {
  assistant: '↪ Replying to this part of your reply:',
  user: '↪ Replying to this part of my message:',
};
const HEAD_RE = /^↪ Replying to this part of (your reply|my message):\n((?:>[^\n]*(?:\n|$))+)/;

/** Who wrote a passage, as the person reads it on a chip or card. */
export function whoLabel(role) {
  return role === 'user' ? 'Your message' : 'The reply';
}

/** A selection's words, tidied: no runs of blank lines, no edge space, cut at
 *  `MAX_QUOTE_CHARS` with an ellipsis. */
export function cleanQuote(text) {
  let t = String(text || '').replace(/\r\n?/g, '\n').replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n').trim();
  if (t.length > MAX_QUOTE_CHARS) t = t.slice(0, MAX_QUOTE_CHARS - 1).trimEnd() + '…';
  return t;
}

/** The preamble for a list of `{role, text}` passages ('' for none). */
export function formatQuotes(quotes) {
  const parts = [];
  for (const q of quotes || []) {
    const text = cleanQuote(q && q.text);
    if (!text) continue;
    const head = HEADS[q.role === 'user' ? 'user' : 'assistant'];
    const lines = text.split('\n').map((line) => (line ? '> ' + line : '>'));
    parts.push(head + '\n' + lines.join('\n'));
  }
  return parts.join('\n\n');
}

/** The message as sent: the preamble, a blank line, then the person's words. */
export function withQuotes(text, quotes) {
  const pre = formatQuotes(quotes);
  if (!pre) return String(text || '');
  const body = String(text || '');
  return body.trim() ? pre + '\n\n' + body : pre;
}

/** Read a sent message back into its passages and the person's own words.
 *  A message with no preamble comes back whole, with no passages. */
export function splitQuotes(text) {
  // A form post sends line ends as CRLF, so a saved message comes back so.
  let rest = String(text || '').replace(/\r\n?/g, '\n');
  const quotes = [];
  for (;;) {
    const m = HEAD_RE.exec(rest);
    if (!m) break;
    const role = m[1] === 'my message' ? 'user' : 'assistant';
    const quoted = m[2].replace(/\n$/, '').split('\n')
      .map((line) => line.replace(/^> ?/, '')).join('\n');
    quotes.push({ role, text: quoted });
    rest = rest.slice(m[0].length).replace(/^\n+/, '');
  }
  return { quotes, body: quotes.length ? rest : String(text || '') };
}

/** One line for a queued message: its words, with a mark when it quotes. */
export function queueLabel(text) {
  const { quotes, body } = splitQuotes(text);
  if (!quotes.length) return String(text || '');
  return '↪ ' + body;
}

// ── quote cards in a sent bubble ───────────────────────────────────────────

/** The cards for a bubble's passages, built with textContent only. */
export function renderQuoteCards(quotes, doc = document) {
  const wrap = doc.createElement('div');
  wrap.className = 'reply-quote-cards';
  for (const q of quotes || []) {
    const card = doc.createElement('blockquote');
    card.className = 'reply-quote';
    card.dataset.role = q.role === 'user' ? 'user' : 'assistant';
    const who = doc.createElement('span');
    who.className = 'reply-quote-who';
    who.textContent = whoLabel(q.role);
    const words = doc.createElement('span');
    words.className = 'reply-quote-text';
    words.textContent = q.text;
    card.title = q.text;
    card.appendChild(who);
    card.appendChild(words);
    // A long passage is cut to three lines; a press shows it whole.
    card.addEventListener('click', (ev) => {
      if (String(doc.getSelection?.() || '')) return;
      ev.stopPropagation();
      card.classList.toggle('open');
    });
    wrap.appendChild(card);
  }
  return wrap;
}

// ── the tray and the selection button ─────────────────────────────────────

let _quotes = [];
let _tray = null;
let _pop = null;
let _pending = null;   // the passage the button would add
let _timer = 0;

/** The passages waiting in the tray, oldest first (copies). */
export function list() {
  return _quotes.map((q) => ({ ...q }));
}

export function count() {
  return _quotes.length;
}

/** Empty the tray (after a send, or when the chat changes). */
export function clear() {
  if (!_quotes.length) return;
  _quotes = [];
  _drawTray();
}

/** Add a passage; returns false when it is empty, a repeat, or the tray is full. */
export function add(role, text) {
  const t = cleanQuote(text);
  if (!t) return false;
  const r = role === 'user' ? 'user' : 'assistant';
  if (_quotes.some((q) => q.text === t && q.role === r)) return false;
  if (_quotes.length >= MAX_QUOTES) {
    try { window.uiModule?.showToast?.(`Up to ${MAX_QUOTES} quotes per message`); } catch (_) {}
    return false;
  }
  _quotes.push({ role: r, text: t });
  _drawTray();
  return true;
}

/** Put passages back (a queued message taken back into the box). */
export function restore(quotes) {
  _quotes = [];
  for (const q of quotes || []) add(q.role, q.text);
  _drawTray();
}

export function remove(index) {
  _quotes.splice(index, 1);
  _drawTray();
}

function _drawTray() {
  const tray = _tray || document.getElementById('reply-quotes');
  if (!tray) return;
  tray.textContent = '';
  tray.hidden = !_quotes.length;
  _quotes.forEach((q, i) => {
    const chip = document.createElement('div');
    chip.className = 'reply-quote-chip';
    chip.dataset.role = q.role;
    chip.title = q.text;
    const who = document.createElement('span');
    who.className = 'reply-quote-who';
    who.textContent = whoLabel(q.role);
    const words = document.createElement('span');
    words.className = 'reply-quote-text';
    words.textContent = q.text.replace(/\s+/g, ' ');
    const x = document.createElement('button');
    x.type = 'button';
    x.className = 'reply-quote-remove';
    x.setAttribute('aria-label', 'Remove this quote');
    x.title = 'Remove this quote';
    x.textContent = '×';
    x.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      remove(i);
      document.getElementById('message')?.focus();
    });
    chip.appendChild(who);
    chip.appendChild(words);
    chip.appendChild(x);
    tray.appendChild(chip);
  });
  try { window.dispatchEvent(new CustomEvent('pantheon:reply-quotes', { detail: { count: _quotes.length } })); } catch (_) {}
}

/** The message bubble a selection sits wholly inside, with its role, or null. */
export function selectionTarget(sel) {
  if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
  const range = sel.getRangeAt(0);
  let node = range.commonAncestorContainer;
  if (node && node.nodeType !== 1) node = node.parentElement;
  if (!node || !node.closest) return null;
  if (node.closest('textarea, input, [contenteditable="true"], .reply-quote-cards')) return null;
  const body = node.closest('.body');
  const msg = node.closest('.msg');
  if (!body || !msg || !msg.contains(body)) return null;
  if (!msg.closest('#chat-history')) return null;
  if (msg.classList.contains('msg-user-queued') || msg.classList.contains('streaming')) return null;
  const role = msg.classList.contains('msg-user') ? 'user'
    : (msg.classList.contains('msg-ai') ? 'assistant' : null);
  if (!role) return null;
  const text = cleanQuote(sel.toString());
  if (!text) return null;
  return { role, text, rect: range.getBoundingClientRect() };
}

function _hidePop() {
  _pending = null;
  if (_pop) _pop.hidden = true;
}

function _placePop(target) {
  if (!_pop) return;
  _pending = { role: target.role, text: target.text };
  _pop.hidden = false;
  const r = target.rect;
  const touch = window.matchMedia && window.matchMedia('(pointer: coarse)').matches;
  const w = _pop.offsetWidth || 84;
  const h = _pop.offsetHeight || 32;
  const left = Math.min(Math.max(8, r.left + r.width / 2 - w / 2), window.innerWidth - w - 8);
  let top = touch ? r.bottom + 10 : r.top - h - 8;
  if (top < 8) top = r.bottom + 8;
  if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 8);
  _pop.style.left = `${Math.round(left)}px`;
  _pop.style.top = `${Math.round(top)}px`;
}

function _check() {
  _timer = 0;
  const target = selectionTarget(document.getSelection && document.getSelection());
  if (target) _placePop(target);
  else _hidePop();
}

function _schedule(delay = 140) {
  if (_timer) clearTimeout(_timer);
  _timer = setTimeout(_check, delay);
}

function _take() {
  if (!_pending) return;
  const { role, text } = _pending;
  _hidePop();
  add(role, text);
  try { document.getSelection()?.removeAllRanges(); } catch (_) {}
  const input = document.getElementById('message');
  // Not on a phone: focusing raises the keyboard over the chat being read.
  if (input && !(window.matchMedia && window.matchMedia('(pointer: coarse)').matches)) input.focus();
}

/** Wire the tray and the button once; safe to call again. */
export function initReplyQuotes(doc = document) {
  if (initReplyQuotes._done) return;
  initReplyQuotes._done = true;
  _tray = doc.getElementById('reply-quotes');
  _pop = doc.createElement('button');
  _pop.type = 'button';
  _pop.className = 'reply-quote-pop';
  _pop.hidden = true;
  _pop.title = 'Reply to this part';
  _pop.setAttribute('aria-label', 'Reply to the highlighted words');
  _pop.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    + 'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    + '<path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/></svg><span>Reply</span>';
  // Pressing must not clear the selection before the click reads it.
  _pop.addEventListener('mousedown', (ev) => ev.preventDefault());
  _pop.addEventListener('pointerdown', (ev) => { if (ev.pointerType === 'mouse') ev.preventDefault(); });
  _pop.addEventListener('click', (ev) => { ev.preventDefault(); ev.stopPropagation(); _take(); });
  doc.body.appendChild(_pop);

  doc.addEventListener('selectionchange', () => _schedule());
  doc.addEventListener('pointerup', () => _schedule(30));
  doc.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && _pop && !_pop.hidden) _hidePop(); });
  const history = doc.getElementById('chat-history');
  if (history) history.addEventListener('scroll', () => { if (_pop && !_pop.hidden) _schedule(60); }, { passive: true });
  window.addEventListener('resize', () => { if (_pop && !_pop.hidden) _schedule(60); });
  // A tray belongs to the chat it was filled in.
  // (`chat.js` reads the tray before a send's first await, so a first message
  // that makes its chat does not lose its quotes to this.)
  doc.addEventListener('pantheon:session-changed', clear);
  doc.addEventListener('pantheon:session-cleared', clear);
  _drawTray();
}

const replyQuotes = {
  MAX_QUOTES, MAX_QUOTE_CHARS, whoLabel, cleanQuote, formatQuotes, withQuotes, splitQuotes,
  queueLabel, renderQuoteCards, list, count, clear, add, restore, remove, selectionTarget,
  initReplyQuotes,
};
export default replyQuotes;
