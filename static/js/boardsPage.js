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
// Leaving the route (Back, or a chat picked in the sidebar) takes the page
// down and the chat shows again, as the Code page does (`codePage.js`).

import { isBoardsRoute, parseRoute, routeFor } from './boardsModel.js';

export const HOST_ID = 'boards-page';
export const HTML_CLASS = 'boards-paged';

export function createBoardsPage({ doc = document, win = window, loadView, toast = () => {}, openApollo = null, openGoal = null }) {
  let _view = null;
  let _prev = '';
  let _busy = null;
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

  async function show({ board = '', card = '' } = {}) {
    const host = _host();
    host.hidden = false;
    if (!isShown()) doc.documentElement.classList.add('boards-paged');   // the literal, for the root-class census (= HTML_CLASS)
    if (!_view) {
      const { createBoardView } = await loadView();
      _view = createBoardView(host, {
        board, card, seat: 'page', toast,
        onRoute: _follow,
        onSeat: () => leave({ toApollo: true }),
        onGoal: openGoal ? (id) => { leave({ toApollo: true }); openGoal(id); } : null,
      });
      return true;
    }
    if (board && board !== _view.boardId()) await _view.load(board);
    if (card && card !== _view.cardId()) await _view.openCard(card);
    return true;
  }

  function hide() {
    if (_view) { _view.destroy(); _view = null; }
    const host = doc.getElementById(HOST_ID);
    if (host) host.hidden = true;
    doc.documentElement.classList.remove(HTML_CLASS);
  }

  /** Off the page: back where the person was, or to Apollo. */
  function leave({ toApollo = false } = {}) {
    if (toApollo && openApollo) {
      hide();
      if (isBoardsRoute(win.location.hash)) win.history.replaceState(win.history.state, '', _prev || `${win.location.pathname}${win.location.search}`);
      openApollo(_view ? _view.boardId() : '');
      return;
    }
    if (isBoardsRoute(win.location.hash)) win.history.back();
    else hide();
  }

  /** Follow the address: on the route, show the page; off it, take it down. */
  function route() {
    const hash = win.location.hash;
    const want = parseRoute(hash);
    const run = async () => {
      _at = want ? hash : null;
      if (want) return show(want);
      if (isShown()) hide();
      return false;
    };
    _busy = (_busy || Promise.resolve()).then(run, run);
    return _busy;
  }

  /** Open the page from the sidebar or the rail, as a new history entry. */
  function go(target = {}) {
    if (!isBoardsRoute(win.location.hash)) _prev = win.location.hash || '';
    const next = routeFor(target.board || '', target.card || '');
    if (win.location.hash === next || (isShown() && !target.board)) return route();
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
      openGoal: (id) => import('./apolloDeck.js').then((m) => m.openApolloGoal(id)).catch(() => {}),
    });
  }
  return _page;
}

export default { boardsPage, createBoardsPage, HOST_ID, HTML_CLASS };
