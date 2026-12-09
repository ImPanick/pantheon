// SPDX-License-Identifier: AGPL-3.0-or-later
//
// boardsSidebar.js — the sidebar's Boards section and the count on `#rail-boards`
// (`B2465`).
//
// The owner asked for Boards out of the Tools, easy to reach on the left, with
// what waits on him in sight ("Add both"): each of his boards is a row with
// its Needs-you count, the section title carries the total, and so does the
// Boards icon on the rail when the sidebar is folded to it. A row opens that
// board where Boards opens (`app.js`: Apollo's deck when Apollo's page is up,
// else `#/boards/<KEY>`).
//
// The counts are `needs_you` from `GET /api/boards` (`routes/board_routes.py`),
// the same number Apollo's deck shows beside each board. They are read when the
// page loads, when the tab comes back, when Boards' address changes, when a
// board view says something changed (`pantheon:boards-changed`), and once a
// minute while the tab is in front. A refusal (Apollo switched off for this
// person) clears the section and stops the reading.

import { parseRoute } from './boardsModel.js';

export const LIST_ID = 'boards-side-list';
export const DOT_ID = 'boards-needs-dot';
export const RAIL_ID = 'rail-boards';
export const RAIL_COUNT_CLASS = 'rail-count';
export const CHANGED_EVENT = 'pantheon:boards-changed';
export const EVERY_MS = 60_000;

// ── the numbers (no DOM) ────────────────────────────────────────────────────

const _n = (v) => Math.max(0, Math.floor(Number(v) || 0));

/** The boards the sidebar lists: open ones, in the server's order. */
export function sideBoards(list) {
  return (Array.isArray(list) ? list : []).filter((b) => b && b.id && !b.archived);
}

/** What waits on him across his boards. */
export function needsTotal(list) {
  return sideBoards(list).reduce((sum, b) => sum + _n(b.needs_you), 0);
}

/** A count as it fits a badge. */
export function countText(n) {
  const v = _n(n);
  return v > 99 ? '99+' : String(v);
}

/** The words a reader hears for a count. */
export function needsWords(n, where = '') {
  const v = _n(n);
  const what = v === 1 ? '1 card needs you' : `${v} cards need you`;
  return where ? `${where}, ${what}` : what;
}

/** True when `board` is the one the address names (by key or id). */
export function isOpenBoard(board, hash) {
  const r = parseRoute(hash);
  if (!r || !r.board || !board) return false;
  const want = String(r.board);
  return want === board.id || want.toUpperCase() === String(board.key || '').toUpperCase();
}

// ── the section ─────────────────────────────────────────────────────────────

export function createBoardsSidebar({ doc = document, win = window, api, open, every = EVERY_MS }) {
  let _list = [];
  let _sig = null;
  let _off = false;
  let _timer = null;
  let _busy = null;

  const _el = (tag, cls, text) => {
    const e = doc.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };

  function _paintDot(total) {
    const dot = doc.getElementById(DOT_ID);
    if (!dot) return;
    if (!total) {
      dot.style.display = 'none';
      dot.textContent = '';
      dot.classList.remove('has-count');
      dot.removeAttribute('role');
      dot.removeAttribute('aria-label');
      dot.title = '';
      return;
    }
    const words = needsWords(total);
    dot.textContent = countText(total);
    dot.classList.add('has-count');
    dot.setAttribute('role', 'img');
    dot.setAttribute('aria-label', words);
    dot.title = words;
    dot.style.display = '';
  }

  function _paintRail(total) {
    const rail = doc.getElementById(RAIL_ID);
    if (!rail) return;
    let badge = rail.querySelector(`.${RAIL_COUNT_CLASS}`);
    if (!total) {
      if (badge) badge.remove();
      rail.setAttribute('aria-label', 'Boards');
      return;
    }
    if (!badge) {
      badge = _el('span', RAIL_COUNT_CLASS);
      badge.setAttribute('aria-hidden', 'true');
      rail.appendChild(badge);
    }
    badge.textContent = countText(total);
    rail.setAttribute('aria-label', needsWords(total, 'Boards'));
  }

  function _row(b) {
    const row = _el('button', 'list-item boards-side-row');
    row.type = 'button';
    row.setAttribute('role', 'listitem');
    row.dataset.board = b.id;
    const name = _el('span', 'grow boards-side-name', b.name || b.key || 'Board');
    const key = _el('span', 'boards-side-key', b.key || '');
    key.setAttribute('aria-hidden', 'true');
    row.append(key, name);
    const n = _n(b.needs_you);
    if (n) {
      const c = _el('span', 'boards-side-count', countText(n));
      c.setAttribute('aria-hidden', 'true');
      row.appendChild(c);
      row.classList.add('waits');
    }
    row.title = n ? needsWords(n, b.name || b.key) : `Open ${b.name || b.key}`;
    row.setAttribute('aria-label', row.title);
    row.addEventListener('click', () => { if (open) open(b); });
    return row;
  }

  function _markOpen() {
    const box = doc.getElementById(LIST_ID);
    if (!box) return;
    for (const row of box.querySelectorAll('.boards-side-row')) {
      const b = _list.find((x) => x.id === row.dataset.board);
      if (b && isOpenBoard(b, win.location.hash)) row.setAttribute('aria-current', 'page');
      else row.removeAttribute('aria-current');
    }
  }

  function paint(list) {
    _list = sideBoards(list);
    const total = needsTotal(_list);
    _paintDot(total);
    _paintRail(total);
    const sig = JSON.stringify(_list.map((b) => [b.id, b.key, b.name, _n(b.needs_you)]));
    const box = doc.getElementById(LIST_ID);
    if (box && sig !== _sig) {
      _sig = sig;
      if (_list.length) box.replaceChildren(..._list.map(_row));
      else {
        const none = _el('button', 'list-item boards-side-row boards-side-new', 'Make your first board');
        none.type = 'button';
        none.setAttribute('role', 'listitem');
        none.addEventListener('click', () => { if (open) open(null); });
        box.replaceChildren(none);
      }
    }
    _markOpen();
    return total;
  }

  function _stop() {
    _off = true;
    if (_timer) { win.clearInterval(_timer); _timer = null; }
    _sig = null;
    paint([]);
    const box = doc.getElementById(LIST_ID);
    if (box) box.replaceChildren();
  }

  /** Read the boards again; one reading at a time. */
  function refresh() {
    if (_off) return Promise.resolve(null);
    if (_busy) return _busy;
    _busy = (async () => {
      try {
        const got = await api('/api/boards');
        return paint(got && got.boards);
      } catch (err) {
        if (err && (err.status === 401 || err.status === 403)) _stop();
        return null;
      } finally {
        _busy = null;
      }
    })();
    return _busy;
  }

  function start() {
    refresh();
    win.addEventListener('hashchange', () => { _markOpen(); if (parseRoute(win.location.hash)) refresh(); });
    doc.addEventListener(CHANGED_EVENT, () => refresh());
    doc.addEventListener('visibilitychange', () => { if (doc.visibilityState === 'visible') refresh(); });
    _timer = win.setInterval(() => { if (doc.visibilityState !== 'hidden') refresh(); }, every);
  }

  return { start, refresh, paint };
}

/** Status-aware fetch: a refusal carries its status so the section can stand down. */
async function _get(path) {
  const res = await fetch(path, { credentials: 'same-origin' });
  if (!res.ok) throw Object.assign(new Error(`Boards answered ${res.status}.`), { status: res.status });
  return res.json();
}

let _side = null;

/** The section for this tab, made and started once. */
export function mountBoardsSidebar({ open }) {
  if (!_side) {
    _side = createBoardsSidebar({ api: _get, open });
    _side.start();
  }
  return _side;
}

export default { mountBoardsSidebar, createBoardsSidebar, sideBoards, needsTotal, countText, needsWords, isOpenBoard };
