// SPDX-License-Identifier: AGPL-3.0-or-later
//
// boardsPage.js — Pantheon Boards as a page of its own, at `#/boards` (`B2465`).
//
// The owner's ask gives Boards "standalone access/view as well", with Apollo
// first. The sidebar's Boards and `#rail-boards` open this page; Apollo's deck
// opens the same view in its centre, and each has a switch to the other. The
// page builds nothing of its own: it seats `createBoardView` in `#boards-page`
// and keeps the address on the open board and card, so a reload or a copied
// link opens the same place (`#/boards/<board>/<KEY-N>`).
//
// It is left the way every page is (`pages.js`, `B3000`).

import backStack from './backStack.js';
import { isBoardsRoute, parseRoute, routeFor } from './boardsModel.js';

export const HOST_ID = 'boards-page';
export const HTML_CLASS = 'boards-paged';

export function createBoardsPage({ doc = document, win = window, loadView, toast = () => {}, openApollo = null, openGoal = null, goTo = null }) {
  let _view = null;
  let _busy = null;
  let _turn = 0;
  // The address this page last opened or wrote. Any other one is somebody going
  // elsewhere, and is not written over: a card's drawer says it closed a moment
  // after it does, and used to put the old board's address back.
  let _at = null;

  function _host() {
    let host = doc.getElementById(HOST_ID);
    if (host) return host;
    host = doc.createElement('section');
    host.id = HOST_ID;
    host.className = 'boards-page';
    host.setAttribute('aria-label', 'Boards');
    const chat = doc.getElementById('chat-container');
    if (chat && chat.parentNode) chat.parentNode.insertBefore(host, chat.nextSibling);
    else doc.body.appendChild(host);
    return host;
  }

  function isShown() {
    return doc.documentElement.classList.contains(HTML_CLASS);
  }

  function _follow({ board, card }) {
    if (!isShown() || !isBoardsRoute(win.location.hash)) return;
    if (_at !== null && win.location.hash !== _at) return;
    const next = routeFor(board, card);
    if (win.location.hash !== next) win.history.replaceState(win.history.state, '', next);
    _at = next;
  }

  async function show({ board = '', card = '' } = {}, still = () => true) {
    const host = _host();
    host.hidden = false;
    if (!isShown()) doc.documentElement.classList.add('boards-paged');   // the literal, for the root-class census (= HTML_CLASS)
    if (!_view) {
      const entryFocus = doc.activeElement;
      const { createBoardView } = await loadView();
      if (!still()) return false;            // left before it was there
      _view = createBoardView(host, {
        board, card, seat: 'page', toast,
        onRoute: _follow,
        onSeat: () => leave(),
        onGoal: openGoal ? (id) => { leave(); openGoal(id); } : null,
      });
      if (!card && (doc.activeElement === entryFocus || doc.activeElement === doc.body)) {
        host.querySelector?.('.bd-name')?.focus({ preventScroll: true });
      }
      return true;
    }
    const view = _view;
    if (board && board !== view.boardId()) {
      // Resolve a key without letting the old card replace the incoming one.
      const result = await view.load(board, { follow: false });
      if (!result || !still() || _view !== view) return false;
    }
    if (!card) view.closeCard({ follow: false });
    if (card && !view.cardReady(card)) {
      const result = await view.openCard(card, { follow: false, join: true });
      if (!result || !still() || _view !== view) return false;
    }
    if (!still() || _view !== view) return false;
    // Even a key for the already selected board resolves to its stable id.
    // Keep the requested card; the previous drawer is not a navigation intent.
    _follow({ board: view.boardId(), card });
    return true;
  }

  function hide() {
    if (_view) { _view.destroy(); _view = null; }
    const host = doc.getElementById(HOST_ID);
    if (host) host.hidden = true;
    doc.documentElement.classList.remove(HTML_CLASS);
    // The drawer is closed on return to chat, so its trigger is the
    // reachable equivalent of Track. A different destination owns its focus.
    if (win.location.hash || doc.activeElement !== doc.body) return;
    const rail = doc.getElementById('rail-boards');
    const opener = rail?.offsetWidth ? rail : doc.getElementById('hamburger-btn');
    opener?.focus?.({ preventScroll: true });
  }

  /** Off the page to Apollo, on the same board. */
  function leave() {
    const board = _view ? _view.boardId() : '';
    hide();
    if (isBoardsRoute(win.location.hash)) win.history.replaceState(win.history.state, '', `${win.location.pathname}${win.location.search}`);
    if (openApollo) openApollo(board);
  }

  /** Follow the address: on the route, show the page; off it, take it down. */
  function route() {
    const hash = win.location.hash;
    const want = parseRoute(hash);
    const mine = ++_turn;
    _at = want ? hash : null;
    // Leaving waits for nothing: a slow answer never holds the page up.
    if (!want) { if (isShown()) hide(); return Promise.resolve(false); }
    const still = () => mine === _turn && win.location.hash === hash;
    const run = async () => (still() ? show(want, still) : false);
    _busy = (_busy || Promise.resolve()).then(run, run);
    return _busy;
  }

  /** Open the page from the sidebar or the rail, as a new history entry. */
  function go(target = {}) {
    const next = routeFor(target.board || '', target.card || '');
    if (win.location.hash === next || (isShown() && !target.board)) return route();
    if (goTo && !isShown()) return Promise.resolve(goTo(next));
    win.location.hash = next;
    return Promise.resolve(true);
  }

  return { route, show, hide, go, leave, isShown };
}

let _page = null;

/** The page for this tab, made once. Going back to Apollo opens Apollo's deck
 *  on the same board. */
export function boardsPage() {
  if (!_page) {
    _page = createBoardsPage({
      loadView: () => import('./boardsView.js'),
      toast: (w) => import('./ui.js').then((m) => m.default.showToast(w)).catch(() => {}),
      openApollo: (board) => import('./apolloDeck.js').then((m) => m.openApolloBoard(board)).catch(() => {}),
      goTo: backStack.goPage,
      openGoal: (id) => import('./apolloDeck.js').then((m) => m.openApolloGoal(id)).catch(() => {}),
    });
  }
  return _page;
}

export default { boardsPage, createBoardsPage, HOST_ID, HTML_CLASS };
