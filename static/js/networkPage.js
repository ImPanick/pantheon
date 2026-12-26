// SPDX-License-Identifier: AGPL-3.0-or-later
//
// networkPage.js — Network as a page of its own, at `#/network` (`B2724`).
//
// The owner, 2026-12-25: "Let's place a "network" on the left side of the
// console ... in the icon-rail area - somewhere along with our "rail-cookbook"
// titled "forge". I want users to be able to build an entire network map for
// their infrastructure just like they would with automations in N8N.
// Drag-And-Drop then Label."
//
// The sidebar's Network and `#rail-network` open it, and `#/network/<id>` opens
// it on one thing. The page builds nothing itself: it seats `createNetworkRoom`
// (`networkRoom.js`) and is left the way every page is (`pages.js`, `B3000`).

import backStack from './backStack.js';
import { pageHas } from './pages.js';

export const HOST_ID = 'network-page';
export const HTML_CLASS = 'network-paged';
const ROUTE = '#/network';

export const isNetworkRoute = (hash) => hash === ROUTE || String(hash || '').startsWith(`${ROUTE}/`);

/** The thing an address opens on, '' for none, null off the route. */
export function parseNetworkRoute(hash) {
  if (!isNetworkRoute(hash)) return null;
  const id = String(hash).slice(ROUTE.length + 1);
  return /^[A-Za-z0-9-]{1,64}$/.test(id) ? id : '';
}

export function createNetworkPage({ doc = document, win = window, loadRoom, goTo = null }) {
  let _room = null;
  let _on = null;           // the thing it was opened on
  let _busy = null;
  let _turn = 0;

  function _host() {
    let host = doc.getElementById(HOST_ID);
    if (host) return host;
    host = doc.createElement('section');
    host.id = HOST_ID;
    host.className = 'network-page';
    host.setAttribute('aria-label', 'Network');
    const chat = doc.getElementById('chat-container');
    if (chat && chat.parentNode) chat.parentNode.insertBefore(host, chat.nextSibling);
    else doc.body.appendChild(host);
    return host;
  }

  const isShown = () => doc.documentElement.classList.contains(HTML_CLASS);

  async function show(id = '', still = () => true) {
    const host = _host();
    host.hidden = false;
    if (!isShown()) doc.documentElement.classList.add('network-paged');   // the literal, for the root-class census (= HTML_CLASS)
    if (!_room) {
      const { createNetworkRoom } = await loadRoom();
      if (!still()) return false;            // left before it was there
      _room = createNetworkRoom(host);
    } else if (id === _on) return true;      // up already: nothing to read again
    _on = id;
    await _room.open(id);
    return true;
  }

  pageHas('network', { peel: () => !!_room?.peel(), half: () => !!_room?.half(), settle: () => (_room ? _room.settle() : true) });

  function hide() {
    if (_room) { _room.destroy(); _room = null; }
    _on = null;
    const host = doc.getElementById(HOST_ID);
    if (host) { host.hidden = true; host.replaceChildren(); }
    doc.documentElement.classList.remove(HTML_CLASS);
  }

  /** Follow the address: on the route, show the page; off it, take it down. */
  function route() {
    const want = parseNetworkRoute(win.location.hash);
    const mine = ++_turn;
    // Leaving waits for nothing: a slow answer never holds the page up.
    if (want === null) { if (isShown()) hide(); return Promise.resolve(false); }
    const run = async () => (mine === _turn ? show(want, () => mine === _turn) : false);
    _busy = (_busy || Promise.resolve()).then(run, run);
    return _busy;
  }

  /** Open the page from the sidebar or the rail, as a new history entry. */
  function go() {
    if (isShown() || isNetworkRoute(win.location.hash)) return route();
    if (goTo) return Promise.resolve(goTo(ROUTE));
    win.location.hash = ROUTE;
    return Promise.resolve(true);
  }

  return { route, show, hide, go, isShown };
}

let _page = null;

/** The page for this tab, made once. */
export function networkPage() {
  if (!_page) _page = createNetworkPage({ loadRoom: () => import('./networkRoom.js'), goTo: backStack.goPage });
  return _page;
}

export default { networkPage, createNetworkPage, isNetworkRoute, parseNetworkRoute, HOST_ID, HTML_CLASS };
