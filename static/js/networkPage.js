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
// (`networkRoom.js`) and leaves the way Boards does (`boardsPage.js`): Back, or
// a chat picked in the sidebar, takes it down and the chat shows again.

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

export function createNetworkPage({ doc = document, win = window, loadRoom }) {
  let _room = null;
  let _busy = null;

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

  // The rail says where you are, as it does for a tool's window (`cockpit.js`).
  const _here = (on) => doc.getElementById('rail-network')?.classList.toggle('active-section', on);

  const isShown = () => doc.documentElement.classList.contains(HTML_CLASS);

  async function show(id = '') {
    const host = _host();
    host.hidden = false;
    if (!isShown()) doc.documentElement.classList.add('network-paged');   // the literal, for the root-class census (= HTML_CLASS)
    _here(true);
    if (!_room) {
      const { createNetworkRoom } = await loadRoom();
      _room = createNetworkRoom(host);
    }
    await _room.open(id);
    return true;
  }

  function hide() {
    if (_room) { _room.destroy(); _room = null; }
    const host = doc.getElementById(HOST_ID);
    if (host) { host.hidden = true; host.replaceChildren(); }
    doc.documentElement.classList.remove(HTML_CLASS);
    _here(false);
  }

  /** Follow the address: on the route, show the page; off it, take it down. */
  function route() {
    const want = parseNetworkRoute(win.location.hash);
    const run = async () => {
      if (want !== null) return show(want);
      if (isShown()) hide();
      return false;
    };
    _busy = (_busy || Promise.resolve()).then(run, run);
    return _busy;
  }

  /** Open the page from the sidebar or the rail, as a new history entry. */
  function go() {
    if (isShown()) return route();
    win.location.hash = ROUTE;
    return Promise.resolve(true);
  }

  return { route, show, hide, go, isShown };
}

let _page = null;

/** The page for this tab, made once. */
export function networkPage() {
  if (!_page) _page = createNetworkPage({ loadRoom: () => import('./networkRoom.js') });
  return _page;
}

export default { networkPage, createNetworkPage, isNetworkRoute, parseNetworkRoute, HOST_ID, HTML_CLASS };
