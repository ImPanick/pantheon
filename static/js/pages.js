// SPDX-License-Identifier: AGPL-3.0-or-later
//
// pages.js — the one rule for the full pages, Network, Boards and Code
// (`B3000`): a page is up until the person goes somewhere else.
//
// The owner, 2026-12-26: "There's no easy way to close the network builder.
// Clicking around just refreshes the network builder and opens whatever side
// tile you opened behind the network builder."
//
// Each page took itself down only when the `#hash` changed, and said so only
// through `hashchange`. The side tiles open windows, a new chat rewrites the
// address without that event, and Documents opens in the column a page hides, so
// a press on any of them left the page up with what it opened behind it. What
// takes a page down is here now, once, for all three:
//
//   * a press on any other tile leaves the page, then the tile opens. Back is
//     the page again;
//   * its own tile, its Close and Escape take it down, and the chat shows;
//   * any other address, whoever wrote it (`backStack.js`, `pantheon:address`);
//   * text typed on it that is not saved yet is asked about first, whichever of
//     those it was, and a reload is.
//
// A page builds nothing here. It says how it puts itself away (`pageHas`).

import backStack from './backStack.js';

const PAGES = [['network', 'Network'], ['boards', 'Boards'], ['code', 'Code']].map(([key, name]) => ({
  key, name, cls: `${key}-paged`, host: `${key}-page`, tiles: [`rail-${key}`, `tool-${key}-btn`],
}));
/** What opens something of its own. */
const TILE = '#icon-rail .icon-rail-btn, #sidebar [id^="tool-"][id$="-btn"], #email-section-title, #user-bar-settings, '
  + '#sidebar-new-chat-btn, #sidebar-brand-btn';
/** Tiles that open nothing in the page's place: the sidebar, the search over it. */
const STAYS = new Set(['ck-rail-sidebar', 'rail-search-btn', 'rail-delete-session']);
/** What opens on the conversation's side while that stands beside Code. The first
 *  two bring that side up themselves where there is room for one (`codeWorkspace.js`). */
const BESIDE_RAIL = new Set(['rail-chats', 'rail-assistant']);
const BESIDE = new Set(['tool-assistant-btn', 'sidebar-new-chat-btn', 'sidebar-brand-btn', 'rail-new-session']);
const HAND_MS = 3000;

const _has = new Map();     // key → { peel, half, settle }
const _typed = new Set();   // the fields typed in on a page
let _hand = { at: 0, inside: false };
let _asking = false;
let _current;
let _entering;
const _doors = new Map();

/** What a page does itself. `peel()`: put its innermost open part away, true
 *  when there was one. `half()`: is something half done, which `settle()` keeps;
 *  that answers false when it has to stay. */
export function pageHas(key, hooks) { _has.set(key, hooks); }

const _host = (p) => document.getElementById(p.host);

/** The page the address names, or undefined. */
const _named = () => PAGES.find((p) => backStack.isPageHash(window.location.hash) && window.location.hash.split('/')[1] === p.key);

/** The page that is up, or null. One on its way in is up already. */
export function shownPage() {
  if (typeof document === 'undefined') return null;
  return _named() || PAGES.find((p) => document.documentElement.classList.contains(p.cls)) || null;
}

/** Is `node` on the page that is up? */
export function onPage(node) {
  const p = shownPage();
  return !!(p && node && _host(p)?.contains(node));
}

/** Typed on this page, and still only in its field. Code asks for its own
 *  files; a search, and what a page keeps by itself (`data-kept`), are no loss. */
function _unsaved(p) {
  for (const f of [..._typed]) if (!f.isConnected) _typed.delete(f);
  if (p.key === 'code') return [];
  return [..._typed].filter((f) => (_host(p)?.contains(f) ? f.type !== 'search' && !f.closest('[data-kept]') : f.closest('dialog[open] [data-unsent]'))
    && f.value.trim());
}

/** Is something typed on the page that is up, and not saved? */
export function unsaved() {
  const p = shownPage();
  return !!(p && _unsaved(p).length);
}

/** Is there anything to settle or ask about before it goes? */
const _holds = (p) => !!(_unsaved(p).length || _has.get(p.key)?.half?.());

/** Settle what is half done, then ask about the rest. */
async function _mayGo(p) {
  if (!_holds(p)) return true;
  if (_asking) return false;
  _asking = true;
  try {
    const settle = _has.get(p.key)?.settle;
    if (settle && await settle() === false) return false;
    if (!_unsaved(p).length) return true;
    const { askBeforeLeaving } = await import('./ui.js');
    if (await askBeforeLeaving(p.name, { canSave: false }) !== 'discard') return false;
    _typed.clear();
    return true;
  } finally { _asking = false; }
}

/** Take the page down, and show the chat. */
export async function closePage() {
  const p = shownPage();
  if (!p || !await _mayGo(p)) return false;
  backStack.closePage();
  return true;
}

/** Escape on a page: its innermost open part, then the page. */
export function escapePage() {
  const p = shownPage();
  if (!p) return;
  if (!_has.get(p.key)?.peel?.()) closePage();
}

/** Did the person just press something off the page? What opens a chat by itself
 *  (a reply that ended, a helper) is no reason to take a page from them. */
export function byHand() { return !_hand.inside && Date.now() - _hand.at < HAND_MS; }

/** Something was opened in the column a page hides. By the person's own hand,
 *  off the page: the page makes way for it. By Apollo at work, or from the page
 *  itself, it waits there. So does the page's own window (`code`), which stands
 *  in the column for a moment on its way to the page. */
export function madeWay(what) {
  const p = shownPage();
  if (p && p.key !== what && byHand()) backStack.leavePage();
}

// The address changes before a lazy page has mounted. Let its first Close
// announce the destination, once, unless a field or a dialog already took focus.
function _enter(p) {
  if (!p || p !== _entering) return;
  requestAnimationFrame(() => {
    if (_entering !== p || _named() !== p) return;
    const button = _host(p)?.querySelector('.page-close');
    if (!button?.getClientRects().length) return;
    _entering = null;
    const active = document.activeElement;
    if (active === document.body || active === _doors.get(p) || p.tiles.includes(active?.id)
        || active?.id === 'hamburger-btn') button.focus({ preventScroll: true });
  });
}

// The original tile can now be in a closed phone drawer. A press on
// another tool, its dialog or a text field always wins over this fallback.
function _returnToDoor(p) {
  const root = document.documentElement;
  // Leaving a lazy page can take more than one paint. Wait for the page
  // owner to remove its marker, rather than guessing a transition time.
  if (root.classList.contains(p.cls)) {
    const watch = new MutationObserver(() => {
      if (root.classList.contains(p.cls)) return;
      watch.disconnect();
      clearTimeout(stop);
      _returnToDoor(p);
    });
    const stop = setTimeout(() => watch.disconnect(), 2000);
    watch.observe(root, { attributes: true, attributeFilter: ['class'] });
    return;
  }
  requestAnimationFrame(() => {
    if (shownPage() || backStack.top() || document.activeElement !== document.body
        || document.querySelector('dialog[open]')) return;
    for (const el of [_doors.get(p), ...p.tiles.map(id => document.getElementById(id)), document.getElementById('hamburger-btn')]) {
      if (!el?.isConnected || el.disabled) continue;
      const r = el.getBoundingClientRect();
      if (!r.width || !el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))) continue;
      el.focus({ preventScroll: true });
      return;
    }
  });
}

/** A page's own Close, the same on each. */
export function closeButton(name) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'bd-btn page-close';
  b.title = `Close ${name} (Esc)`;
  b.setAttribute('aria-label', `Close ${name}`);
  const x = document.createElement('span');
  x.className = 'page-close-x';
  x.textContent = '✕';
  x.setAttribute('aria-hidden', 'true');
  const word = document.createElement('span');
  word.className = 'page-close-t';
  word.textContent = 'Close';
  b.append(x, word);
  _enter(PAGES.find(p => p.name === name));
  b.addEventListener('click', () => { closePage(); });
  return b;
}

function _shutDrawer() {
  if (backStack.top() === backStack.DRAWER) window._odyCloseSidebar?.();
}

function _pressed(e) {
  const p = shownPage();
  const t = e.target && e.target.closest ? e.target : null;
  const tile = t && t.closest(TILE);
  const opening = tile && PAGES.find(o => o.tiles.includes(tile.id));
  if (opening && opening !== p) _doors.set(opening, tile);
  if (!p) return;
  const row = !tile && t && t.closest('#sidebar .list-item[data-session-id]');
  if (!(tile || row) || (tile && STAYS.has(tile.id))) return;
  if (tile && tile.id.endsWith('-chev')) return;
  if (tile && BESIDE_RAIL.has(tile.id) && p.key === 'code' && document.documentElement.dataset.codeLayout) return;
  if ((row || BESIDE.has(tile.id)) && backStack.besideCode()) return;
  const stop = () => { e.preventDefault(); e.stopImmediatePropagation(); };
  if (tile && p.tiles.includes(tile.id)) {
    stop();
    if (e.detail > 1) return;      // the second press of a double one, which opened it
    _shutDrawer();
    closePage();
    return;
  }
  if (_holds(p)) {
    stop();
    _mayGo(p).then((ok) => { if (ok) (tile || t).click(); });
    return;
  }
  // A chat, and another page, write the address themselves.
  if (row || opening) return;
  // Open behind the page already: it shows, and is not pressed shut.
  if (tile.id === 'rail-documents' && window.documentModule?.isPanelOpen?.()) stop();
  backStack.leavePage();
}

/** The rail says where you are, as it does for a tool's window (`cockpit.js`). */
function _mark() {
  const p = _named();       // the one being left is still up when this hears of it
  if (p !== _current) {
    const old = _current;
    _current = p;
    _entering = p;
    if (p) _enter(p);
    else if (old) _returnToDoor(old);
  }
  for (const o of PAGES) document.getElementById(o.tiles[0])?.classList.toggle('active-section', o === p);
}

/** Hear the typing in a page's own field. On the field, never on the document:
 *  a listener there runs at every key of a 10 MB file in Code. */
function _hear({ target: f }) {
  if (_heard.has(f) || !('value' in f) || f.tagName === 'SELECT' || ['checkbox', 'radio', 'range'].includes(f.type)) return;
  if (!onPage(f) && !f.closest('[data-unsent]')) return;
  _heard.add(f);
  f.addEventListener('input', () => _typed.add(f));
}
const _heard = new WeakSet();

let _wired = false;

/** Listen for the presses that leave a page. Once, from `app.js`. */
export function initPages() {
  if (_wired) return;
  _wired = true;
  // A shortcut is the app's, wherever the caret stands.
  const hand = (e) => { _hand = { at: Date.now(), inside: onPage(e.target) && !(e.ctrlKey || e.metaKey || e.altKey) }; };
  for (const what of ['pointerdown', 'keydown', 'click']) document.addEventListener(what, hand, true);
  document.addEventListener('click', _pressed, true);
  document.addEventListener('focusin', _hear, true);
  document.addEventListener('pantheon:address', _mark);
  _mark();
  window.addEventListener('beforeunload', (e) => {
    const p = shownPage();
    if (p && _unsaved(p).length) { e.preventDefault(); e.returnValue = ''; }
  });
  // Back, and any other address: the page stays under its question until it is answered.
  backStack.configure({
    pageAsks: () => {
      const p = shownPage();
      if (!p || !_holds(p)) return false;
      _mayGo(p).then((ok) => { if (ok) backStack.closePage(); });
      return true;
    },
  });
}

export default { pageHas, shownPage, onPage, closePage, escapePage, byHand, unsaved, madeWay, closeButton, initPages };
