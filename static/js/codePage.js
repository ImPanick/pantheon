// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Code as its own page (`code-ide` P12, `B2332`). The left sidebar's "Code"
// and the icon rail's open the Code window as a full page at `#/code`, laid
// out editor-first: the files on the left, the editors in the middle, the
// agent on the right (it collapses), the terminal and problems under the
// editors. `#/code/<project>/<path>` opens a project at a file.
//
// **One window, two places.** The page builds no editor. It takes the one
// Code window (`codeWindow.js`, `.modal.cde-modal`) out of wherever it sat (a
// pane of the workspace column, or floating) and seats it in `#code-page`;
// "Put it beside the chat" seats it back. Open tabs, unsaved text, terminals
// and the agent's run are the same objects in both places, so nothing is
// reloaded and nothing is lost by moving. The workspace column leaves a paged
// window alone (`cockpitWorkspace.isOpen`), so the two never fight over it.
//
// Leaving the route (Back, or picking a chat in the sidebar, which writes the
// chat's own `#id`) puts the window back beside the chat as it was.

import backStack from './backStack.js';

/** The page's route: `#/code`, or `#/code/<project, encoded as one part>/<path>`. */
export const ROUTE_PREFIX = '#/code';
export const HOST_ID = 'code-page';
export const PAGED_CLASS = 'cde-paged';
export const HTML_CLASS = 'code-paged';

/** Whether `hash` is the Code page's route. */
export function isCodeRoute(hash) {
  const h = String(hash || '');
  return h === ROUTE_PREFIX || h.startsWith(`${ROUTE_PREFIX}/`);
}

/** `{project, path}` from a route, or null when `hash` is not the page's. A
 *  project is absolute in the workstation; one that is not is dropped. */
export function parseRoute(hash) {
  if (!isCodeRoute(hash)) return null;
  const rest = String(hash).slice(ROUTE_PREFIX.length + 1);
  if (!rest) return { project: '', path: '' };
  const cut = rest.indexOf('/');
  let project = '';
  let path = '';
  try {
    project = decodeURIComponent(cut < 0 ? rest : rest.slice(0, cut));
    path = cut < 0 ? '' : rest.slice(cut + 1).split('/').map(decodeURIComponent).join('/');
  } catch (_e) {
    return { project: '', path: '' };   // a mangled address opens the page, not a file
  }
  if (!project.startsWith('/')) return { project: '', path: '' };
  if (path.split('/').some((p) => p === '..')) path = '';
  return { project, path };
}

/** The route for a project and a file in it (both optional). */
export function routeFor(project = '', path = '') {
  if (!project) return ROUTE_PREFIX;
  const file = String(path || '').split('/').filter(Boolean).map(encodeURIComponent).join('/');
  return `${ROUTE_PREFIX}/${encodeURIComponent(project)}${file ? `/${file}` : ''}`;
}

/**
 * The page. `deps`: `doc` (document), `win` (window), `load()` (the Code
 * window's module, `codeWindow.js`). Answers `{ route, show, dock, isShown,
 * follow }`.
 */
export function createCodePage({ doc = document, win = window, load, goTo = null, beside = null }) {
  let _busy = null;
  let _turn = 0;
  let _settledTurn = 0;
  let _followedHash = '';

  function _host() {
    let host = doc.getElementById(HOST_ID);
    if (host) return host;
    host = doc.createElement('section');
    host.id = HOST_ID;
    host.className = 'code-page';
    host.setAttribute('aria-label', 'Code');
    const chat = doc.getElementById('chat-container');
    if (chat && chat.parentNode) chat.parentNode.insertBefore(host, chat.nextSibling);
    else doc.body.appendChild(host);
    return host;
  }

  function _node(m) {
    return (m.windowNode && m.windowNode()) || doc.getElementById(m.MODAL_ID || 'code-ide-modal');
  }

  function isShown() {
    return doc.documentElement.classList.contains(HTML_CLASS);
  }

  function _say(on) {
    try { win.dispatchEvent(new win.CustomEvent('pantheon-code-page', { detail: { on } })); } catch (_e) { /* no events here */ }
  }

  /** Seat the Code window on the page, opening it (and `project`, and `path`) first. */
  async function show({ project = '', path = '' } = {}, still = () => true) {
    const m = await load();
    const had = !!(m.isCodeOpen && m.isCodeOpen());
    const ok = still() && await m.openCode(project ? { project } : {});
    if (!ok) return false;
    // Left while the editor loaded: it is not opened after all.
    if (!still()) { if (!had && m.closeCode) await m.closeCode(); return false; }
    const node = _node(m);
    if (!node) return false;
    const host = _host();
    if (node.parentNode !== host) {
      node.classList.remove('ck-docked');
      node.classList.add(PAGED_CLASS);
      node.dataset.paged = '1';
      host.appendChild(node);
    }
    host.hidden = false;
    const opening = !isShown();
    if (opening) {
      doc.documentElement.classList.add('code-paged');   // the literal, so the root-class census sees it (= HTML_CLASS)
    }
    // Commit the conversation layout before the page event's listeners can
    // measure the old dock layout under code-paged's fullscreen rules.
    // The route is already active, so placed() still restores its file URL.
    if (m.placed) m.placed('page');
    if (opening) _say(true);
    if (path) await m.open({ path });
    return true;
  }

  /** Put the window back where it was beside the chat; the workspace seats it. */
  async function dock({ leaveRoute = true } = {}) {
    const m = await load();
    const node = _node(m);
    if (node && node.classList.contains(PAGED_CLASS)) {
      node.classList.remove(PAGED_CLASS);
      delete node.dataset.paged;
      doc.body.appendChild(node);
    }
    const host = doc.getElementById(HOST_ID);
    if (host) host.hidden = true;
    if (isShown()) {
      doc.documentElement.classList.remove(HTML_CLASS);
      _say(false);
    }
    if (m.placed) m.placed('dock');
    // Left for something else on a phone, which has no column beside the chat:
    // it is put away as its own button does, not laid over where they went.
    if (!leaveRoute && m.putAway) m.putAway();
    if (leaveRoute && isCodeRoute(win.location.hash)) {
      // The chat it goes beside is where the page was opened from.
      if (beside) beside();
      else win.history.replaceState(win.history.state, '', `${win.location.pathname}${win.location.search}`);
    }
    return true;
  }

  /** Follow the address: on the page's route, show it; off it, dock. */
  async function route() {
    const address = win.location.hash;
    const want = parseRoute(address);
    const mine = ++_turn;
    const run = async () => {
      try {
        if (want) {
          const opened = await show(want, () => mine === _turn);
          // Project-only routes may select no tab. File routes acknowledge
          // themselves through the shown tab's follow(), including images;
          // show() alone cannot distinguish a failed file read.
          if (opened && !want.path && mine === _turn && win.location.hash === address) _followedHash = address;
          return opened;
        }
        if (isShown()) return await dock({ leaveRoute: false });
        return false;
      } finally {
        if (mine === _turn) _settledTurn = mine;
      }
    };
    _busy = (_busy || Promise.resolve()).then(run, run);
    return _busy;
  }

  /** Open the page from the sidebar or the rail: a new entry in the history,
   *  so Back returns to the chat. Already on it, nothing changes. */
  function go(target = {}) {
    const next = routeFor(target.project || '', target.path || '');
    if (win.location.hash === next || (isShown() && !target.project && isCodeRoute(win.location.hash))) return route();
    if (goTo && !isShown()) return Promise.resolve(goTo(next));
    win.location.hash = next;   // `pantheon:address` routes it
    return Promise.resolve(true);
  }

  /** While the page shows, the address names the open project and file, so a
   *  reload or a copied link opens the same place. Never a new entry. */
  function follow({ project = '', path = '', statusOnly = false } = {}) {
    if (!isShown() || !isCodeRoute(win.location.hash)) return;
    // The address event can precede route()'s import microtask. A status
    // response cannot acknowledge that new link, or an unfinished route.
    if (statusOnly && (_settledTurn !== _turn || win.location.hash !== _followedHash)) return;
    const next = routeFor(project, path);
    // backStack publishes replaceState synchronously: remember an accepted
    // address before those listeners run. Rejected status never reaches here.
    _followedHash = next;
    if (win.location.hash !== next) win.history.replaceState(win.history.state, '', next);
  }

  return { route, show, dock, go, follow, isShown };
}

let _page = null;

/** The page for this tab, made once. */
export function codePage() {
  if (!_page) _page = createCodePage({ load: () => import('./codeWindow.js'), goTo: backStack.goPage, beside: backStack.closePage });
  return _page;
}

export default { codePage, createCodePage, parseRoute, routeFor, isCodeRoute, ROUTE_PREFIX, HOST_ID };
