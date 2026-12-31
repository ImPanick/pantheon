// SPDX-License-Identifier: AGPL-3.0-or-later
//
// apolloDeck.js — Apollo's page: the deck the work runs on.
//
// The owner's test on a fresh deploy (2026-11-24): Apollo was "another
// ordinary chat ... no tells that it spawned another agent, there's no
// planning, delegation, nothing", and Apollo "must be entirely different from
// the normal chat plane". The shape he chose:
//
//   - Goals rail (left): every goal as a card with its state, its lead and its
//     spend. New goal makes the task and picks its lead on the server
//     (`POST /api/apollo/tasks`, which starts the lead's run), so a goal is
//     staffed whether or not the model would have called a tool for it.
//   - Board (centre): the open goal's plan (the goal and every delegate under
//     it, each with its owner and state), who is on it now, the handoffs
//     between agents, and the lead's own chat, live.
//   - Needs you (right): questions and approvals, answered in place.
//   - Home (no goal open): what moved since the person last looked, what is
//     running, what needs them, and what has been spent.
//   - Apollo's line (bottom): the chat's composer and the conversation, under
//     the deck. What the person tells Apollo turns up on the board.
//
// The deck is as tall as what it holds, up to a share of the page, and the
// conversation has the rest (the owner's test, 2026-12-02: "we have a chat mode
// but then the goals box above takes up 90% of the real estate on screen"). A
// handle under the deck sets that share (`_mountSplit`), and the conversation
// keeps its newest line while its box changes height (`_keepEnd`).
//
// The deck reads `/api/apollo/*` every few seconds while it is on the page and
// redraws a region only when what it shows changed, so an answer being typed
// is never wiped by a refresh.
//
// The rail is Apollo's control pane. On a desktop with the sidebar showing, it
// takes the sidebar's place: the owner's second test (2026-11-24) said "If we
// have apollo up we don't need the pantheon panel with chats and email ... these
// should be merged into the Apollo control pane", so the pane carries the goals,
// the person's other chats and their mail, and the generic sidebar's own list
// is put away while Apollo is up. With the sidebar tucked, or on a phone, the
// same pane is the deck's first column. The deck's columns follow the width it
// has, not the window's, so opening the workspace beside it restacks it rather
// than crushing the board to a word a line (the same test's second screenshot).

import uiModule from './ui.js';
import * as M from './apolloPaneModel.js';
import * as D from './apolloDeckModel.js';
import * as Sp from './apolloSpaces.js';
import { createTaskChat, popOutTaskChat } from './apolloTaskChat.js';
import { renderText } from './apolloText.js';
import { passbackAfter } from './agentStops.js';   // `B3011`
import { accessAsk, givenFirst } from './accessAsk.js';

const DECK_ID = 'apollo-deck';
const POLL_MS = 5000;
const SEEN_KEY = 'pantheon.apollo.deckSeenAt';
const CAP_KEY = 'pantheon.apollo.deckCap';
const END_PX = 80;           // this close to its newest line, the conversation counts as "at the end"

let _deck = null;            // { root, rail, board, needs, form }
let _timer = null;
let _goal = null;            // the open goal's id; null is home
let _chat = null;            // the open goal's lead chat (`createTaskChat`)
let _sigs = {};              // what each region last drew, so a poll redraws only on change
let _seenAt = '';            // when the person last looked, for home's "since you last looked"
let _offSpace = null;
let _gen = 0;
let _watch = null;           // what moves the control pane between the sidebar and the deck
let _parts = null;           // the open goal's board: one node per section, each redrawn on its own
let _liveTimer = null;       // the open goal's run, read between the deck's polls while it works
let _polls = 0;              // how many times the deck has read the server since it was mounted
let _split = null;           // the handle between the deck and the conversation: { bar, off }
let _end = null;             // what keeps the conversation at its newest line as its box changes height
let _bv = null;              // the board open in the centre (`boardsView.js`), in place of a goal or home
let _boardId = '';           // which board that is
let _boardOn = false;        // a board holds the centre (set before its module has loaded)
let _boardGen = 0;           // which press of a board is the latest
let _pending = null;         // a board or goal asked for before the deck was on the page
let _lastTasks = [];         // the goals the rail last drew, to redraw it when a board opens
const LIVE_MS = 1500;
const API_MS = 15000;

function _say(msg) {
  try { uiModule.showToast(msg); } catch (_) { /* no toast host */ }
}

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

function _btn(cls, text, onClick, label) {
  const b = _el('button', `apo-btn ${cls || ''}`.trim(), text);
  b.type = 'button';
  if (label) b.setAttribute('aria-label', label);
  b.addEventListener('click', onClick);
  return b;
}

/** A button whose press sends a request about a goal (Start, Stop, Mark
 *  done): it waits for its answer, reading `busy` meanwhile, so a second
 *  press sends nothing (`D.pressOnce`). */
function _actBtn(cls, text, busy, act, label) {
  const b = _btn(cls, text, () => D.pressOnce([b], act, { on: b, words: busy }), label);
  return b;
}

async function _api(path, { method = 'GET', body } = {}) {
  const opts = { method, credentials: 'same-origin', headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  // A request that never answers used to hold the next poll for good: the
  // loop waits for this one before it sets its timer.
  let giveUp = null;
  if (typeof AbortController === 'function') {
    const stop = new AbortController();
    opts.signal = stop.signal;
    giveUp = setTimeout(() => stop.abort(), API_MS);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (err) {
    throw new Error(err && err.name === 'AbortError' ? 'Apollo took too long to answer.' : 'Apollo could not be reached.');
  } finally {
    if (giveUp) clearTimeout(giveUp);
  }
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok) {
    const why = data && typeof data.detail === 'string' ? data.detail : `Apollo could not do that (${res.status}).`;
    // The status goes with it: "this goal is gone" (404, 403) is not "the
    // read failed this once", and the board treats the two differently.
    throw Object.assign(new Error(why), { status: res.status });
  }
  return data;
}

function _readSeen() {
  try { return localStorage.getItem(SEEN_KEY) || ''; } catch (_) { return ''; }
}

function _writeSeen(iso) {
  try { localStorage.setItem(SEEN_KEY, iso); } catch (_) { /* private window: home just shows nothing as moved */ }
}

function _readCap() {
  try { return D.readCap(localStorage.getItem(CAP_KEY)); } catch (_) { return null; }
}

function _writeCap(share) {
  try {
    if (share === null) localStorage.removeItem(CAP_KEY);
    else localStorage.setItem(CAP_KEY, String(share));
  } catch (_) { /* private window: the split lasts for this visit only */ }
}

function _section(title, cls) {
  const s = _el('section', `apo-deck-sec ${cls || ''}`.trim());
  s.appendChild(_el('h4', 'apo-deck-sec-t', title));
  return s;
}

function _dot(dot) {
  const d = _el('span', `apo-dot ${dot.cls}`);
  d.setAttribute('aria-hidden', 'true');
  return d;
}

const _SVG = (d) => `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const PLUS = _SVG('<path d="M12 5v14M5 12h14"/>');
const HOME = _SVG('<path d="M3 11.5 12 4l9 7.5"/><path d="M5.5 10v9.5h13V10"/>');
const SEARCH = _SVG('<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>');
const LIST = _SVG('<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>');
const MAIL = _SVG('<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3.5 6.5 8.5 6 8.5-6"/>');
const BOARD = _SVG('<rect x="3" y="4" width="5" height="16" rx="1.5"/><rect x="10" y="4" width="5" height="11" rx="1.5"/><rect x="17" y="4" width="4" height="7" rx="1.5"/>');

/** One of the deck's own icons (fixed markup, never server text). */
function _icon(svg) {
  const i = _el('span', 'apo-ico');
  i.setAttribute('aria-hidden', 'true');
  i.innerHTML = svg;
  return i;
}

function _iconBtn(cls, svg, label, onClick) {
  const b = _el('button', cls);
  b.type = 'button';
  b.title = label;
  b.setAttribute('aria-label', label);
  b.appendChild(_icon(svg));
  b.addEventListener('click', onClick);
  return b;
}

// ── the rail ───────────────────────────────────────────────────────────────

function _card(task) {
  const c = D.cardOf(task);
  const b = _el('button', `apo-goal${task.id === _goal ? ' is-open' : ''}`);
  b.type = 'button';
  b.dataset.taskId = task.id;          // the orb finds a task by it (`apolloOrb.js`)
  b.setAttribute('aria-current', task.id === _goal ? 'true' : 'false');
  const top = _el('span', 'apo-goal-top');
  top.appendChild(_dot(c.dot));
  top.appendChild(_el('span', 'apo-goal-t', c.title));
  b.appendChild(top);
  const meta = _el('span', 'apo-goal-meta', [c.dot.words, c.lead, c.spend].filter(Boolean).join(' · '));
  b.appendChild(meta);
  if (c.line) b.appendChild(_el('span', 'apo-goal-line', c.line));
  b.addEventListener('click', () => openGoal(task.id));
  return b;
}

function _newGoalForm(close) {
  const form = _el('form', 'apo-newgoal');
  form.hidden = true;
  const title = _el('input', 'apo-input');
  title.type = 'text';
  title.maxLength = 120;
  title.placeholder = 'What do you want done?';
  title.setAttribute('aria-label', 'The goal');
  const brief = _el('textarea', 'apo-input');
  brief.rows = 3;
  brief.maxLength = 8000;
  brief.placeholder = 'Anything the lead should know (optional)';
  brief.setAttribute('aria-label', 'Brief for the lead');
  const acts = _el('div', 'apo-acts');
  const go = _el('button', 'apo-btn apo-primary', 'Start it');
  go.type = 'submit';
  acts.appendChild(go);
  const dismiss = _btn('', 'Cancel', close);
  acts.appendChild(dismiss);
  let dismissed = 0;
  form.appendChild(title);
  form.appendChild(brief);
  form.appendChild(acts);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (go.disabled) return;
    const words = title.value.trim();
    if (!words) { title.focus(); return; }
    // Staffing a goal takes a second or two (its lead is written and hired):
    // the button says so at once, so the press is never met with nothing.
    go.disabled = true;
    go.textContent = 'Starting…';
    const context = _deck;
    const session = () => window.sessionModule?.getCurrentSessionId?.();
    const sid = session();
    const space = Sp.currentSpace();
    const selection = _boardGen;
    const active = dismissed;
    const details = brief.value.trim();
    const here = () => context === _deck && sid === session() && space === Sp.currentSpace()
      && selection === _boardGen && active === dismissed;
    const unchanged = () => title.value.trim() === words && brief.value.trim() === details;
    try {
      const pick = await _goalPick();
      if (!here() || !unchanged()) return;
      // Once dispatched, hiding the form does not cancel work on the server.
      dismiss.textContent = 'Hide';
      const t = await _api('/api/apollo/tasks', {
        method: 'POST',
        body: { title: words, brief: details || null, space_id: space, start: true,
          ...(pick || {}) },
      });
      if (!here()) {
        if (unchanged()) { title.value = ''; brief.value = ''; }
        return;
      }
      if (!unchanged()) {
        _say('The previous goal was created. Your new draft is here.');
        return;
      }
      title.value = '';
      brief.value = '';
      close();
      // "On it" only when a run did start: a goal whose lead could not be
      // started comes back asking, and the toast says why instead.
      const stalled = t.started === false || t.state === 'needs_you';
      _say(stalled ? (t.question || t.next_step || 'Made, but it has not started.')
        : (t.lead_agent ? `On it. ${t.lead_name || 'The lead'} is leading it.` : (t.next_step || 'Started.')));
      await openGoal(t.id);
    } catch (err) {
      _say(err.message);
    } finally {
      dismiss.textContent = 'Cancel';
      go.disabled = false;
      go.textContent = 'Start it';
    }
  });
  return { form, title, onDismiss: () => { dismissed++; } };
}

function _drawRail(tasks) {
  const rows = D.railRows(tasks);
  const sig = JSON.stringify([_goal, rows.open.map(D.cardOf), rows.done.map(D.cardOf), rows.moreDone]);
  if (_sigs.rail === sig) return;
  _sigs.rail = sig;
  _deck.home.classList.toggle('is-open', !_goal && !_boardOn);
  _deck.home.setAttribute('aria-current', _goal || _boardOn ? 'false' : 'true');
  const list = _deck.railList;
  list.replaceChildren();
  if (!rows.open.length && !rows.done.length) {
    list.appendChild(_el('p', 'apo-deck-none', 'No goals yet. Start one and Apollo staffs it with a lead.'));
    return;
  }
  for (const t of rows.open) list.appendChild(_card(t));
  if (rows.done.length) {
    list.appendChild(_el('h5', 'apo-deck-sub', 'Done'));
    for (const t of rows.done) list.appendChild(_card(t));
    if (rows.moreDone) list.appendChild(_el('p', 'apo-deck-none', `${rows.moreDone} more done`));
  }
}

// ── boards (`B2465`) ───────────────────────────────────────────────────────
//
// Pantheon Boards live inside Apollo first: the pane lists the person's
// boards, and one pressed opens in the deck's centre, where a goal or home
// would be. A card handed to Apollo there becomes a goal in the rail above, and
// the card follows the goal across the board.

async function _drawBoards() {
  if (!_deck) return;
  let got = null;
  try { got = await _api('/api/boards'); } catch (_) { return; }
  if (!_deck) return;
  const list = (got && got.boards) || [];
  const sig = JSON.stringify([_boardId, list.map((b) => [b.id, b.key, b.name, b.needs_you])]);
  if (_sigs.boards === sig) return;
  _sigs.boards = sig;
  const box = _deck.boardList;
  box.replaceChildren();
  if (!list.length) {
    box.appendChild(_el('p', 'apo-deck-none', 'No boards yet. A board holds work as cards that Apollo can take on.'));
    return;
  }
  for (const b of list) {
    const n = _el('button', `apo-nav apo-board-nav${b.id === _boardId ? ' is-open' : ''}`);
    n.type = 'button';
    n.dataset.boardId = b.id;
    n.setAttribute('aria-current', b.id === _boardId ? 'true' : 'false');
    n.appendChild(_el('span', 'apo-board-key', b.key));
    n.appendChild(_el('span', 'apo-nav-t', b.name));
    if (b.needs_you) {
      const c = _el('span', 'apo-count apo-nav-n', String(b.needs_you));
      c.title = `${b.needs_you} need${b.needs_you === 1 ? 's' : ''} you`;
      n.appendChild(c);
    }
    n.addEventListener('click', () => openBoard(b.id));
    box.appendChild(n);
  }
}

function _closeBoard() {
  if (_bv) { _bv.destroy(); _bv = null; }
  _boardId = '';
  _boardOn = false;
  _boardGen += 1;
  if (_deck) _deck.root.classList.remove('has-board');
}

/** Open a board in the deck's centre; '' opens the first one (or offers a new one). */
export async function openBoard(id = '', { card = '' } = {}) {
  if (!_deck) { _pending = { board: id || '', card }; return; }
  if (_bv && id && id === _boardId) { if (card) _bv.openCard(card); return; }
  _goal = null;
  _deck.restore = null;
  _selection(null);
  _stopLive();
  _parts = null;
  if (_chat) { _chat.destroy(); _chat = null; }
  _closeBoard();
  _boardId = id || '';
  _boardOn = true;
  const gen = ++_boardGen;
  _sigs.rail = null;
  _sigs.boards = null;
  _sigs.board = 'board';
  _deck.board.replaceChildren();
  _deck.root.classList.add('has-board');
  _drawRail(_lastTasks);
  let V;
  try { V = await import('./boardsView.js'); } catch (_) { _say('Boards did not load. Reload the page and try again.'); return; }
  if (!_deck || !_boardOn || gen !== _boardGen) return;
  _bv = V.createBoardView(_deck.board, {
    board: id, card, seat: 'apollo', toast: _say,
    onRoute: ({ board }) => { if (board !== _boardId) { _boardId = board; _sigs.boards = null; _drawBoards(); } },
    onSeat: () => {
      const board = _boardId;
      import('./boardsPage.js').then((m) => m.boardsPage().go({ board })).catch(() => _say('The Boards page did not load.'));
    },
    onGoal: (gid) => openGoal(gid),
  });
  _drawBoards();
  _showBoard();
}

export function openBoardId() { return _boardId; }

/** From anywhere (the Boards page's switch back): Apollo's page, on `board`. */
export async function openApolloBoard(board = '') {
  if (_deck) return openBoard(board);
  _pending = { board };
  const A = await import('./assistant.js');
  await A.openAssistantChat();
}

/** From anywhere: Apollo's page, on a goal. */
export async function openApolloGoal(id) {
  if (_deck) return openGoal(id);
  _pending = { goal: id };
  const A = await import('./assistant.js');
  await A.openAssistantChat();
}

// ── the person's other chats and their mail ────────────────────────────────

const _byId = (id) => document.getElementById(id);

/** Whether the person shows this sidebar section (Settings → Appearance, or
 *  a feature they may not use, hides it with `display: none`). */
function _shown(id) {
  const sec = _byId(id);
  return !!sec && !(sec.style && sec.style.display === 'none') && !sec.hidden;
}

/** Press a control the generic sidebar owns, so its own code does the work
 *  (search, the inbox, compose) exactly as it does from the sidebar. */
function _press(id) {
  const b = _byId(id);
  if (b) b.click();
}

async function _drawChats() {
  const box = _deck.chats;
  if (!_shown('sessions-section')) {
    if (_sigs.chats !== 'off') { _sigs.chats = 'off'; box.hidden = true; }
    return;
  }
  let S = null;
  try { S = await import('./sessions.js'); } catch (_) { S = null; }
  if (!_deck || !S) return;
  const got = D.chatRows(S.getSessions?.() || [], S.getCurrentSessionId?.(), {
    incognito: (id) => { try { return !!S.isIncognitoSession?.(id); } catch (_) { return false; } },
  });
  const sig = JSON.stringify(got);
  if (_sigs.chats === sig) return;
  _sigs.chats = sig;
  box.hidden = false;
  const list = _deck.chatList;
  list.replaceChildren();
  if (!got.rows.length) list.appendChild(_el('p', 'apo-deck-none', 'No other chats yet.'));
  for (const r of got.rows) {
    const b = _el('button', `apo-nav${r.pinned ? ' is-pinned' : ''}`);
    b.type = 'button';
    b.dataset.sessionId = r.id;
    b.appendChild(_el('span', 'apo-nav-t', r.name));
    b.addEventListener('click', () => { S.selectSession(r.id); });
    list.appendChild(b);
  }
  if (got.more) {
    list.appendChild(_btn('apo-nav apo-nav-more', `All chats (${got.more} more)`, () => S.openLibrary?.()));
  }
}

function _drawMail() {
  const box = _deck.mail;
  const on = _shown('email-section');
  const dot = _byId('email-unread-dot');
  const n = on && dot && dot.style.display !== 'none' ? String(dot.textContent || '').trim() : '';
  const sig = JSON.stringify([on, n]);
  if (_sigs.mail === sig) return;
  _sigs.mail = sig;
  box.hidden = !on;
  _deck.mailCount.textContent = n;
  _deck.mailCount.hidden = !n;
  _deck.inbox.setAttribute('aria-label', n ? `Inbox, ${n} unread` : 'Inbox');
}

// ── where the control pane sits ────────────────────────────────────────────

/** True when the generic sidebar is showing as a panel beside the page: a
 *  desktop width, not tucked away. Then the control pane takes its place. */
export function sidebarShowing() {
  const sb = _byId('sidebar');
  const html = document.documentElement;
  if (!sb || sb.classList.contains('hidden')) return false;
  if (html && (html.classList.contains('pan-sidebar-mini') || html.classList.contains('pan-sidebar-off'))) return false;
  if (typeof globalThis.matchMedia !== 'function') return false;
  try { return globalThis.matchMedia('(min-width: 769px)').matches; } catch (_) { return false; }
}

/** Put the control pane in the sidebar's place, or in the deck.
 *
 *  It writes a class only when the class has to change. `_watchPlace` runs
 *  this on every class change of the page and the sidebar, and the DOM counts
 *  every `classList.add` and `remove` as a change, even one that changes
 *  nothing: writing `apollo-docked` each time woke the watcher, which ran this
 *  again, without end, and the tab hung (owner's test, 2026-11-25: New chat and
 *  the Chat / Apollo switch "locked up the entire Pantheon system"). */
export function placeControl() {
  if (!_deck) return;
  const { control, root } = _deck;
  const html = document.documentElement;
  const sb = _byId('sidebar');
  if (sidebarShowing()) {
    if (control.parentNode !== sb) {
      const before = _byId('sidebar-user-bar');
      if (before && before.parentNode === sb) sb.insertBefore(control, before);
      else sb.appendChild(control);
    }
    // Written out (not through `_setClass`) so the root-class wiring check sees
    // who writes `apollo-docked`; still only when it isn't already on.
    if (html && !html.classList.contains('apollo-docked')) html.classList.add('apollo-docked');
    _setClass(root, 'rail-out', true);
  } else {
    if (control.parentNode !== root) root.insertBefore(control, root.firstChild || null);
    _setClass(html, 'apollo-docked', false);
    _setClass(root, 'rail-out', false);
  }
}

/** Add or take off `name` only when it isn't already so (see `placeControl`). */
function _setClass(el, name, on) {
  if (!el || el.classList.contains(name) === on) return;
  if (on) el.classList.add(name); else el.classList.remove(name);
}

function _watchPlace() {
  const again = () => placeControl();
  const offs = [];
  if (typeof globalThis.MutationObserver === 'function') {
    const mo = new globalThis.MutationObserver(again);
    const sb = _byId('sidebar');
    if (sb) mo.observe(sb, { attributes: true, attributeFilter: ['class'] });
    if (document.documentElement) mo.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
    offs.push(() => mo.disconnect());
  }
  if (typeof globalThis.matchMedia === 'function') {
    try {
      const mq = globalThis.matchMedia('(min-width: 769px)');
      mq.addEventListener?.('change', again);
      offs.push(() => mq.removeEventListener?.('change', again));
    } catch (_) { /* no media queries: the pane stays in the deck */ }
  }
  return () => offs.forEach((f) => f());
}

// ── Needs you ──────────────────────────────────────────────────────────────

function _answerBox(task) {
  const form = _el('form', 'apo-answer');
  const input = _el('input', 'apo-input');
  input.type = 'text';
  input.maxLength = 600;
  input.placeholder = 'Your answer';
  input.setAttribute('aria-label', `Answer: ${task.title}`);
  const send = _el('button', 'apo-btn apo-primary', 'Send');
  send.type = 'submit';
  form.appendChild(input);
  form.appendChild(send);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const words = input.value.trim();
    if (!words) return;
    send.disabled = true;
    try {
      const out = await _api(`/api/apollo/tasks/${encodeURIComponent(task.id)}/answer`, { method: 'POST', body: { answer: words } });
      input.value = '';
      passbackAfter(form, out && out.handed);          // `B3011`
      if (out && out.handed && out.handed.gone) { _say(out.handed.line); return; }
      _say(out && out.started ? 'Sent. The lead is back on it.' : 'Sent.');
      refresh();
    } catch (err) {
      _say(err.message);
    } finally {
      send.disabled = false;
    }
  });
  return form;
}

function _approvalRow(a) {
  const row = _el('div', 'apo-need');
  row.dataset.taskId = a.task_id;
  row.dataset.approvalId = a.approval_id;   // the orb's attention tour finds it by it
  row.appendChild(_btn('apo-link apo-need-t', a.title, () => openGoal(a.task_id)));
  // Who asks, to do what, and the exact thing: nobody should answer a card
  // without seeing the command it is for.
  const w = D.approvalWords(a);
  row.appendChild(_el('p', 'apo-q', w.ask));
  if (w.detail) row.appendChild(_el('pre', 'apo-need-what', w.detail));
  if (w.why) row.appendChild(_el('p', 'apo-card-line', w.why));
  const more = accessAsk(a.approval_id, a.summary, 'deck');      // `B3040`
  if (more) row.appendChild(more.el);
  const acts = _el('div', 'apo-acts');
  // One answer per card: Allow and Deny both wait while either is on its way.
  const pair = [];
  const answer = (decision, said) => () => D.pressOnce(pair, async () => {
    try {
      if (more && !await givenFirst(more, decision)) return;
      await _api(`/api/tasks/${encodeURIComponent(a.run_task_id)}/runs/${encodeURIComponent(a.run_id)}/answer`, {
        method: 'POST', body: { approval_id: a.approval_id, decision },
      });
      _say(said);
    } catch (err) { _say(err.message); }
    await refresh();
  });
  pair.push(_btn('apo-primary', 'Allow once', answer('approve_task', 'Allowed. The lead carries on.'), `Allow once: ${a.tool}`));
  pair.push(_btn('', 'Deny', answer('deny', 'Denied. It was not done.'), `Deny: ${a.tool}`));
  for (const b of pair) acts.appendChild(b);
  row.appendChild(acts);
  return row;
}

/** Why a goal is asking (`tasks.ASK_KINDS`): Needs more to go on, Potentially
 *  destructive, Design shift or Run stopped. */
function _askKind(t) {
  return _el('span', `apo-ask-kind apo-ask-${String(t.ask_kind || '').replace(/[^a-z_]/g, '')}`, t.ask_words);
}

function _drawNeeds(tasks, approvals) {
  const asks = M.needsYou(tasks);
  const sig = JSON.stringify([asks.map((t) => [t.id, t.title, t.question, t.ask_kind]), approvals.map((a) => a.approval_id)]);
  if (_sigs.needs === sig) return;
  _sigs.needs = sig;
  const box = _deck.needsList;
  // A new question arriving redraws the list. What the person had typed into
  // another answer, and where their cursor was, is put back.
  const typed = {};
  let focused = null;
  for (const row of box.querySelectorAll('.apo-need')) {
    const input = row.querySelector('.apo-input');
    if (!input || !row.dataset.taskId) continue;
    if (input.value) typed[row.dataset.taskId] = input.value;
    if (typeof document !== 'undefined' && document.activeElement === input) focused = row.dataset.taskId;
  }
  box.replaceChildren();
  _deck.needsCount.textContent = String(asks.length + approvals.length);
  if (!asks.length && !approvals.length) {
    box.appendChild(_el('p', 'apo-deck-none', 'Nothing needs you.'));
    return;
  }
  for (const a of approvals) box.appendChild(_approvalRow(a));
  for (const t of asks) {
    const row = _el('div', 'apo-need');
    row.dataset.taskId = t.id;
    row.appendChild(_btn('apo-link apo-need-t', t.title, () => openGoal(t.id)));
    if (t.ask_words) row.appendChild(_askKind(t));
    if (t.question) row.appendChild(_el('p', 'apo-q', t.question));
    const answer = _answerBox(t);
    const input = answer.querySelector('.apo-input');
    if (input && typed[t.id]) input.value = typed[t.id];
    row.appendChild(answer);
    box.appendChild(row);
    if (input && focused === t.id) { try { input.focus(); } catch (_) { /* not on the page yet */ } }
  }
}

// ── the board ──────────────────────────────────────────────────────────────

function _drawHome(h) {
  const sig = JSON.stringify(['home', h]);
  if (_sigs.board === sig) return;
  _sigs.board = sig;
  _parts = null;
  _stopLive();
  const board = _deck.board;
  board.replaceChildren();
  // Home is a strip of readouts: the headline and the spend, what is running,
  // what moved. Side by side where the board has the width, so an idle Apollo
  // is two lines tall and the conversation under it has the page.
  const strip = _el('div', 'apo-strip');
  const top = _el('div', 'apo-strip-top');
  top.appendChild(_el('h3', 'apo-board-t', h.headline));
  top.appendChild(_el('p', 'apo-board-meta', h.spent));
  strip.appendChild(top);
  const running = _section('Running now');
  if (h.running.length) {
    for (const r of h.running) {
      const b = _btn('apo-row', `${r.title} · ${r.lead}`, () => openGoal(r.id));
      b.dataset.taskId = r.id;
      running.appendChild(b);
    }
  } else running.appendChild(_el('p', 'apo-deck-none', 'Nothing is running.'));
  strip.appendChild(running);
  const moved = _section('Since you last looked');
  if (h.moved.length) {
    for (const r of h.moved) {
      const b = _btn('apo-row', `${r.title} · ${r.words}`, () => openGoal(r.id));
      b.dataset.taskId = r.id;
      moved.appendChild(b);
    }
  } else moved.appendChild(_el('p', 'apo-deck-none', 'Nothing has moved.'));
  strip.appendChild(moved);
  board.appendChild(strip);
}

/** The model picked here, for a goal started or run again (`D.goalPick`). */
async function _goalPick() {
  let S = null;
  try { S = await import('./sessions.js'); } catch (_) { S = null; }
  let last = null;
  try { last = window.__pantheonLastPickedRoute || null; } catch (_) { last = null; }
  try {
    return D.goalPick({ sessions: S?.getSessions?.() || [], currentId: S?.getCurrentSessionId?.() ?? null,
      pending: S?.getPendingChat?.() || null, last });
  } catch (_) { return null; }
}

async function _start(task) {
  try {
    const pick = await _goalPick();
    const out = await _api(`/api/apollo/tasks/${encodeURIComponent(task.id)}/start`,
      pick ? { method: 'POST', body: pick } : { method: 'POST' });
    _say(out && out.started ? 'The lead is on it.' : (out && out.why) || 'It could not start.');
  } catch (err) { _say(err.message); }
  await refresh();
}

async function _stop(task) {
  try {
    await _api(`/api/apollo/tasks/${encodeURIComponent(task.id)}/stop`, { method: 'POST' });
    _say('Stopped. Nothing more runs on it until you say.');
  } catch (err) { _say(err.message); }
  await refresh();
}

/** Take the goal as done on the person's word, with what its lead last
 *  reported as the outcome. */
async function _markDone(task) {
  try {
    await _api(`/api/apollo/tasks/${encodeURIComponent(task.id)}`, {
      method: 'PATCH', body: { state: 'done', outcome: task.next_step || 'Marked done.' },
    });
    _say('Marked done.');
  } catch (err) { _say(err.message); }
  await refresh();
}

// A run that returned successfully can still be waiting for evidence or the
// person's decision. Keep the goal's verdict above, and label these as runs.
function _attemptList(task) {
  const box = _el('div', 'apo-deck-sec-b apo-attempts');
  const list = _el('ol', 'apo-plan');
  list.id = 'apo-attempt-list';
  list.hidden = true;
  list.setAttribute('aria-label', 'Lead runs, newest start first');
  let pending = false;
  const status = _el('p', 'apo-deck-none');
  status.setAttribute('role', 'status');
  const button = _btn('apo-attempt-toggle', 'Run history', () => {
    if (!list.hidden) { close(); return; }
    list.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    button.textContent = 'Hide run history';
    load();
  });
  button.setAttribute('aria-controls', list.id);
  button.setAttribute('aria-expanded', 'false');
  const retry = _btn('', 'Retry history', () => { button.focus(); load(); });
  function close() {
    seq++;
    list.hidden = status.hidden = retry.hidden = true;
    button.setAttribute('aria-expanded', 'false');
    button.textContent = 'Run history';
    list.replaceChildren();
  }
  let seq = 0;
  close();
  for (const child of [button, status, list, retry]) box.appendChild(child);
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !list.hidden) {
      e.preventDefault();
      e.stopPropagation();
      close();
      button.focus();
    }
  });
  async function load() {
    const request = ++seq;
    pending = false;
    const current = () => request === seq && box.isConnected && task.id === _goal;
    retry.hidden = true;
    status.hidden = false;
    status.textContent = 'Reading lead runs…';
    list.setAttribute('aria-busy', 'true');
    try {
      const data = await _api('/api/apollo/tasks/' + encodeURIComponent(task.id) + '/run?attempts=1');
      if (!current()) return;
      if (data?.task_id !== task.id || !Array.isArray(data.attempts)) throw new Error('Run history is unavailable.');
      const rows = data.attempts.map((run) => {
        const li = _el('li', 'apo-deck-sec-b');
        const label = { success: 'Run finished', error: 'Failed', failed: 'Failed', aborted: 'Stopped',
          skipped: 'Skipped', running: 'Running', waiting: 'Waiting', queued: 'Queued' }[run.status] || 'Status unavailable';
        const start = run.started_at && new Date(run.started_at);
        const valid = start && Number.isFinite(start.getTime());
        const head = _el('span', 'apo-attempt-head');
        const state = _el('strong', 'apo-card-line', label);
        li.dataset.state = run.status;
        head.appendChild(state);
        const stamp = _el('time', 'apo-deck-none', valid ? start.toLocaleString() : 'Start time unavailable');
        if (valid) stamp.dateTime = start.toISOString();
        head.appendChild(stamp);
        li.appendChild(head);
        if (run.report) li.appendChild(_el('span', 'apo-card-line', 'Lead report · ' + run.report));
        const footer = _el('span', 'apo-attempt-meta');
        const count = run.calls + (run.calls === 1 ? ' tool step' : ' tool steps');
        footer.appendChild(_el('span', 'apo-deck-none', count + (run.failed ? ' · ' + run.failed + ' failed' : '')
          + (run.blocked ? ' · ' + run.blocked + ' blocked' : '')));
        const id = _el('span', 'apo-attempt-id apo-deck-none', 'Run ' + run.run_id.slice(0, 8));
        id.title = run.run_id;
        footer.appendChild(id);
        li.appendChild(footer);
        return li;
      });
      list.replaceChildren(...rows);
      pending = data.attempts.some((r) => ['running', 'queued', 'waiting'].includes(r.status));
      status.textContent = !rows.length ? 'No lead runs recorded yet.'
        : (data.older_omitted ? 'Last 10 lead runs' : 'Lead runs') + ' · newest start first';
    } catch (err) {
      if (!current()) return;
      list.replaceChildren();
      status.textContent = 'Could not load this goal’s runs. ' + err.message;
      retry.hidden = false;
    } finally {
      if (current()) list.removeAttribute('aria-busy');
    }
  }
  let previous;
  return { box, refresh: (signature) => {
    const changed = signature !== previous;
    previous = signature;
    if (!list.hidden && (changed || pending)) load();
  } };
}

function _revision(task) {
  let version = task.updated_at;
  let latest = task;
  const host = _el('div', 'apo-deck-sec-b');
  const edit = _btn('apo-revise', 'Request a revision', () => {
    if (!form.hidden) { close(); return; }
    version = latest.updated_at;
    status.textContent = '';
    edit.setAttribute('aria-expanded', 'true');
    form.hidden = false;
    input.focus();
  });
  const form = _el('form', 'apo-deck-sec apo-revision');
  form.id = 'apo-revision';
  edit.setAttribute('aria-controls', form.id);
  edit.setAttribute('aria-expanded', 'false');
  form.hidden = true;
  const label = _el('label', 'apo-card-line', 'What should the lead change?');
  const input = _el('textarea', 'apo-input');
  input.id = 'apo-revision-text';
  label.htmlFor = input.id;
  input.rows = 3;
  input.maxLength = 600;
  input.required = true;
  const hint = _el('p', 'apo-deck-none', 'Adds to this goal’s brief. Keeps previous runs and uses the goal’s model settings and remaining budget.');
  hint.id = 'apo-revision-hint';
  input.setAttribute('aria-describedby', hint.id);
  const status = _el('p', 'apo-deck-none');
  status.setAttribute('role', 'status');
  const actions = _el('div', 'apo-acts');
  const go = _el('button', 'apo-btn apo-primary', 'Start revision');
  go.type = 'submit';
  function close() {
    if (go.disabled) return;
    form.hidden = true;
    edit.setAttribute('aria-expanded', 'false');
    edit.focus();
  }
  const cancel = _btn('', 'Cancel', close);
  actions.appendChild(go);
  actions.appendChild(cancel);
  for (const child of [label, input, hint, status, actions]) form.appendChild(child);
  form.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
  });
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (go.disabled || _goal !== task.id) return;
    if (version !== latest.updated_at) {
      status.textContent = 'Review the latest outcome. Close and reopen this form to use it with your draft.';
      return;
    }
    const words = input.value.trim();
    if (!words) { input.focus(); status.textContent = 'Describe your change first.'; return; }
    input.readOnly = go.disabled = cancel.disabled = true;
    status.textContent = 'Starting revision…';
    try {
      const result = await _api('/api/apollo/tasks/' + encodeURIComponent(task.id) + '/start', {
        method: 'POST', body: { revision: words, expected_updated_at: version },
      });
      if (result?.id !== task.id) throw new Error('Could not confirm which goal started.');
      const news = result.started ? 'Revision started.' : result.question || result.why || 'Revision saved. The lead did not start.';
      status.textContent = news;
      input.value = '';
      const returnFocus = document.activeElement && (host.contains(document.activeElement) || document.activeElement === document.body);
      input.readOnly = go.disabled = cancel.disabled = false;
      form.hidden = true;
      edit.setAttribute('aria-expanded', 'false');
      // An intervening Working poll detaches this host. Settle its controls
      // before deciding whether this is still the board to update.
      if (_goal !== task.id || _parts?.revision?.host !== host) return;
      _say(news);
      await refresh();
      if (returnFocus && task.id === _goal && document.activeElement === document.body) _focusBoard();
    } catch (err) {
      status.textContent = err.message;
      input.readOnly = go.disabled = cancel.disabled = false;
    }
  });
  host.appendChild(edit);
  host.appendChild(form);
  return { host, update: (current) => {
    latest = current;
    if (version !== current.updated_at && !form.hidden && !go.disabled) {
      status.textContent = 'The goal changed. Review the latest outcome, then close and reopen this form. Your draft stays here.';
    }
  } };
}

/** The open goal's board, made once per goal: a header and one section each
 *  for what it waits on, its plan, its team, who is on it now and its
 *  handoffs. Each is redrawn only when what it shows changed (`_part`), so a
 *  token count moving never rebuilds an answer being typed or drops the lead
 *  chat's cursor, which a whole-board redraw did on every poll. */
function _boardOf(task) {
  if (_parts && _parts.id === task.id) return _parts;
  const board = _deck.board;
  if (_chat && _chat.el.parentNode) _chat.el.parentNode.removeChild(_chat.el);
  board.replaceChildren();
  const head = _el('header', 'apo-board-h');
  head.dataset.taskId = task.id;
  const top = _el('div', 'apo-board-top');
  const spend = _el('p', 'apo-board-meta apo-board-spend');
  const acts = _el('div', 'apo-acts');
  // The board is a live region, so a goal that moves is read out. The token
  // count and *On it now* move every second and a half while a run streams:
  // read out too, they never let a screen reader say anything else.
  spend.setAttribute('aria-live', 'off');
  head.appendChild(top);
  head.appendChild(spend);
  head.appendChild(acts);
  board.appendChild(head);
  // The sections sit in two columns where the board has the width (what is to
  // be done on the left, who is doing it on the right), and in one, in the
  // order they always had, where it has not. The board is then half as tall.
  const secs = _el('div', 'apo-board-secs');
  const what = _el('div', 'apo-board-col');
  const who = _el('div', 'apo-board-col');
  secs.appendChild(what);
  secs.appendChild(who);
  board.appendChild(secs);
  const part = (title, col) => {
    const sec = _section(title);
    const body = _el('div', 'apo-deck-sec-b');
    sec.appendChild(body);
    col.appendChild(sec);
    return { sec, title: sec.firstChild, body };
  };
  _parts = {
    id: task.id, head, top, spend, acts, sigs: {},
    note: part('Next', what), plan: part('Plan', what),
    team: part('Team', who), now: part('On it now', who), log: part('Handoffs', who),
  };
  _parts.now.body.setAttribute('aria-live', 'off');
  if (!_chat || _chat.taskId !== String(task.id)) {
    _chat?.destroy();
    _chat = createTaskChat(task.id);
  }
  board.appendChild(_chat.el);
  return _parts;
}

/** Redraw one part of the board when `shown` differs from what it last drew. */
function _part(name, shown, draw) {
  const sig = JSON.stringify(shown);
  if (_parts.sigs[name] === sig) return;
  _parts.sigs[name] = sig;
  draw();
}

function _drawNow(task, team, live) {
  const now = D.runningNow(team);
  const who = D.followed(team);
  const l = D.liveNow(live);
  const p = _parts.now;
  _part('now', [now, who, l], () => {
    p.body.replaceChildren();
    if (!now.length) {
      p.body.appendChild(_el('p', 'apo-deck-none', 'Nobody is running on this right now.'));
      return;
    }
    // The goal's own title is the board's heading: its lead's line says only
    // that it is on it. A teammate's line says which part it was handed.
    for (const r of now) {
      p.body.appendChild(_el('p', 'apo-card-line', r.on === task.title ? `${r.owner} is on it.` : `${r.owner}: ${r.on}`));
    }
    if (!who) return;
    if (l.note) p.body.appendChild(_el('p', 'apo-card-line apo-live-note', l.note));
    else if (l.words && l.words !== 'Working') p.body.appendChild(_el('p', 'apo-card-line apo-live-note', `${l.words}.`));
    // What the model is doing, from the run's own events: reading its prompt,
    // writing, a tool. "Thinking…" only for a run that has no phase.
    if (l.phase) p.body.appendChild(_el('p', 'apo-card-line apo-live-phase', `${l.phase}.`));
    if (l.saying) p.body.appendChild(_el('p', 'apo-live-say', l.saying));
    else if (l.thinking && !l.phase) p.body.appendChild(_el('p', 'apo-live-say apo-live-thinking', 'Thinking…'));
    if (l.steps.length) {
      const ul = _el('ul', 'apo-live-steps');
      ul.setAttribute('aria-label', `What ${who.owner} just did`);
      for (const st of l.steps) {
        const li = _el('li', `apo-live-step apo-live-${st.status || 'running'}`);
        li.appendChild(_el('span', 'apo-live-tool', st.tool));
        const what = _el('span', 'apo-live-what', st.detail);
        if (st.detail) what.title = st.detail;
        li.appendChild(what);
        if (st.status && st.status !== 'ok') li.appendChild(_el('span', 'apo-live-how', st.status));
        ul.appendChild(li);
      }
      p.body.appendChild(ul);
    }
  });
  // Tokens only go up: the team's count is read every few seconds and the
  // run's own between, and the older of the two never takes the line back.
  _parts.used = Math.max(_parts.used || 0, D.tokensUsed(task, team, live));
  const spend = D.spendLine(task, team, live, _parts.used);
  if (_parts.spend.textContent !== spend) _parts.spend.textContent = spend;
}

function _drawGoal(task, team, live) {
  const P = _boardOf(task);
  P.head.dataset.runs = String(task.progress?.runs || 0);
  P.head.dataset.state = task.state;
  const c = D.cardOf(task);
  // Busy is anyone on the goal working, the lead or a teammate under it: Stop
  // reaches all of them, and Run again waits until they have let go.
  const busy = (task.state === 'working' && !!task.hire_id) || D.runningNow(team).length > 0;
  const verb = busy ? '' : M.runVerb(task);
  const asking = task.state === 'needs_you';
  // The run's note (a card it waits on, room it waits for), unless the state
  // beside it already says the same words.
  let note = task.state === 'working' ? String((task.progress && task.progress.note) || '') : '';
  if (note.replace(/\.$/, '') === c.dot.words) note = '';

  const code = task.code_project && task.code_project.path ? task.code_project : null;
  _part('head', [task.title, task.state, c.dot.words, c.lead, note, verb, busy, asking, code && code.path], () => {
    P.top.replaceChildren();
    const t = _el('h3', 'apo-board-t');
    t.appendChild(_dot(M.dotOf(task.state)));
    t.appendChild(document.createTextNode(` ${task.title}`));
    P.top.appendChild(t);
    P.top.appendChild(_el('p', 'apo-board-meta', [c.dot.words, c.lead].join(' · ')));
    if (note) P.top.appendChild(_el('p', 'apo-board-meta apo-board-note', note));
    P.acts.replaceChildren();
    // A button acts on the goal as the board last read it, not as it was when
    // the button was drawn: the lead's last words are what Mark done keeps.
    const latest = () => (_parts && _parts.id === task.id && _parts.last && _parts.last.task) || task;
    if (verb) P.acts.appendChild(_actBtn('apo-primary', verb, 'Starting…', () => _start(latest()), `${verb}: ${task.title}`));
    if (busy) P.acts.appendChild(_actBtn('', 'Stop', 'Stopping…', () => _stop(latest()), `Stop: ${task.title}`));
    if (asking) P.acts.appendChild(_actBtn('', 'Mark done', '', () => _markDone(latest()), `Mark done: ${task.title}`));
    // A goal that writes code works in a project: watch it there, live.
    if (code) P.acts.appendChild(_actBtn('', 'Watch in Code', 'Opening…', () => _watchInCode(latest()), `Watch ${code.name} in Code: ${task.title}`));
    P.acts.hidden = !P.acts.firstChild;
  });

  if (task.hire_id && !P.history) {
    P.history = _attemptList(task);
    P.plan.sec.appendChild(P.history.box);
  }
  P.history?.refresh(JSON.stringify([task.hire_id, task.state, task.progress?.runs, task.run?.status, task.run?.run_id]));
  _part('note', [task.state, task.question, task.ask_kind, task.outcome, task.next_step], () => {
    const p = P.note;
    p.body.replaceChildren();
    p.sec.className = 'apo-deck-sec';
    p.sec.hidden = false;
    if (task.state === 'needs_you' && task.question) {
      p.sec.className = 'apo-deck-sec apo-deck-ask';
      p.title.textContent = 'Needs your answer';
      if (task.ask_words) p.body.appendChild(_askKind(task));
      p.body.appendChild(_el('p', 'apo-q', task.question));
      p.body.appendChild(_answerBox(task));
    } else if (task.state === 'done') {
      p.sec.className = 'apo-deck-sec apo-deck-outcome';
      p.title.textContent = 'Outcome';
      p.body.appendChild(renderText(_el('div', 'apo-card-line'), task.outcome || 'Marked done.'));
    } else if (task.next_step) {
      p.title.textContent = 'Next';
      p.body.appendChild(_el('p', 'apo-card-line', task.next_step));
    } else {
      p.sec.hidden = true;
    }
  });

  // The result may change in another tab. Keep the draft outside the
  // portion that polling redraws and never silently change its version.
  if (task.state === 'done' && task.lead_agent && task.hire_id && task.updated_at
      && task.done_at && !task.parent_id && !busy) {
    if (!P.revision) P.revision = _revision(task);
    if (!P.revision.host.parentNode) P.note.sec.appendChild(P.revision.host);
    P.revision.update(task);
  } else P.revision?.host.remove();

  const ticks = D.planTicks(task);
  _part('plan', [ticks, task.state], () => {
    const p = P.plan;
    p.body.replaceChildren();
    p.title.textContent = ticks.words ? `Plan · ${ticks.words}` : 'Plan';
    if (!ticks.of) {
      p.body.appendChild(_el('p', 'apo-deck-none', task.state === 'working'
        ? 'The lead hasn\'t written its plan yet.' : 'The lead wrote no plan for this.'));
      return;
    }
    const ol = _el('ol', 'apo-ticks');
    for (const st of ticks.steps) {
      const li = _el('li', `apo-tick${st.done ? ' is-done' : ''}`);
      const box = _el('span', 'apo-tick-box', st.done ? '✓' : '');
      box.setAttribute('aria-hidden', 'true');
      li.appendChild(box);
      li.appendChild(_el('span', 'apo-tick-t', st.text));
      li.setAttribute('aria-label', `${st.done ? 'Done' : 'To do'}: ${st.text}`);
      ol.appendChild(li);
    }
    p.body.appendChild(ol);
  });

  const steps = D.planSteps(team);
  _part('team', [steps, task.state === 'done'], () => {
    const p = P.team;
    p.body.replaceChildren();
    // A goal its lead works alone has no team to list: the heading already
    // names the goal, its lead and where it is.
    if (steps.length <= 1) {
      p.body.appendChild(_el('p', 'apo-deck-none', task.state === 'done'
        ? 'The lead did this itself.' : 'The lead hasn\'t handed any part of this on yet.'));
      return;
    }
    const ol = _el('ol', 'apo-plan');
    for (const st of steps) {
      const li = _el('li', 'apo-step');
      li.dataset.taskId = st.id;
      li.style.setProperty('--depth', String(st.depth));
      li.appendChild(_dot(st.dot));
      li.appendChild(_el('span', 'apo-step-t', st.title));
      li.appendChild(_el('span', 'apo-step-who', [st.owner, st.role, st.dot.words, st.plan].filter(Boolean).join(' · ')));
      if (st.now) li.appendChild(_el('span', 'apo-step-now', `${st.now}.`));
      // Each of them can be talked to: its own chat opens beside the board,
      // and words sent while it works reach it at its next step.
      li.appendChild(_btn('apo-step-talk', 'Talk', () => popOutTaskChat(st.id, { title: st.title }),
        `Talk to ${st.owner} about ${st.title}`));
      ol.appendChild(li);
    }
    p.body.appendChild(ol);
  });

  _drawNow(task, team, live);

  const moves = D.handoffs(team);
  _part('log', moves, () => {
    const p = P.log;
    p.body.replaceChildren();
    if (!moves.length) { p.body.appendChild(_el('p', 'apo-deck-none', 'No handoffs yet.')); return; }
    const ul = _el('ul', 'apo-moves');
    for (const m of moves) ul.appendChild(_el('li', `apo-move apo-move-${m.kind}`, m.line));
    p.body.appendChild(ul);
  });

  _parts.last = { task, team };
  if (busy) _startLive(); else _stopLive();
}

/** While anyone on the open goal works, the run the board follows is read
 *  between the deck's polls, so *On it now* and the token count move as the
 *  model does. Only that section and the spend line are touched. A run that
 *  has let go brings the whole board up to date at once. */
const _LIVE = ['going', 'queued', 'asking', 'deferred'];

function _startLive() {
  if (_liveTimer) return;
  const tick = async () => {
    _liveTimer = null;
    if (!_deck || !_parts || !_goal || !_parts.last) return;
    const id = _goal;
    const who = D.followed(_parts.last.team);
    if (!who) return;
    let live = null;
    try { live = await _api(`/api/apollo/tasks/${encodeURIComponent(who.id)}/run`); } catch (_) { live = null; }
    if (!_deck || !_parts || _goal !== id || !_parts.last) return;
    if (live && !_LIVE.includes(live.status)) {
      // Once, not on every tick: a goal still marked Working a moment after
      // its run ended is read again by the deck's own poll.
      _parts.idle = (_parts.idle || 0) + 1;
      if (_parts.idle === 1) refresh();
      return;
    }
    if (live) { _parts.idle = 0; _drawNow(_parts.last.task, _parts.last.team, live); }
    if (!_liveTimer) _liveTimer = setTimeout(tick, LIVE_MS);
  };
  _liveTimer = setTimeout(tick, LIVE_MS);
}

function _stopLive() {
  clearTimeout(_liveTimer);
  _liveTimer = null;
}

// ── Apollo's lines in the thread ───────────────────────────────────────────

/** Apollo's line about a goal (on it, done, needs you) is saved by the run,
 *  not streamed by a reply, so the thread under the deck showed it only after
 *  a reload. When a goal has moved, and now and then for a check-in, the
 *  thread is asked to draw the lines it does not have yet (`sessions.js`). */
const LINES_EVERY = 6;       // polls: a check-in with no goal behind it shows within half a minute

function _showLines(tasks) {
  _drawLineRows(tasks);
  const moved = JSON.stringify(tasks.map((t) => [t.id, t.state, t.updated_at]));
  _polls += 1;
  if (_sigs.lines === moved && _polls % LINES_EVERY) return;
  _sigs.lines = moved;
  import('./sessions.js').then((S) => S.showPostedLines?.())
    .then((drawn) => { if (drawn && _deck) _drawLineRows(tasks); })
    .catch(() => { /* the board still draws */ });
}

/** The goal's row under Apollo's first line about it in the thread: who leads
 *  it, where it is and how far its plan has got, kept as the goal moves. A
 *  press opens the goal on the board. The thread's bubbles are the chat's; the
 *  deck only adds its own row to the ones that name a goal (`sessions.js`
 *  marks them) and takes its rows away when it leaves. */
function _drawLineRows(tasks) {
  const history = document.getElementById('chat-history');
  if (!history || typeof history.querySelectorAll !== 'function') return;
  const byId = new Map(tasks.map((t) => [String(t.id), t]));
  const seen = new Set();
  // A row makes the thread longer, and the rows are drawn in the same pass
  // that fills the deck. Someone on the newest line stays on it: where they
  // were is read once, before the first row changes anything (`_keepEnd`).
  let pin = null;
  const changing = () => { if (pin === null) pin = !!_end?.atEnd(); };
  for (const msg of history.querySelectorAll('[data-apollo-task]')) {
    const id = String(msg.dataset.apolloTask || '');
    const task = byId.get(id);
    let row = msg.querySelector('.apo-line-goal');
    if (!task || seen.has(id)) { if (row) { changing(); row.remove(); } continue; }
    seen.add(id);
    const r = D.lineRow(task);
    const sig = JSON.stringify(r);
    if (row && row.dataset.sig === sig) continue;
    changing();
    if (!row) {
      row = _el('button', 'apo-line-goal');
      row.type = 'button';
      row.addEventListener('click', () => {
        openGoal(id);
        try { _deck?.board.scrollIntoView({ block: 'nearest' }); } catch (_) { /* nothing to scroll */ }
      });
      const footer = msg.querySelector('.msg-footer');
      if (footer && footer.parentNode === msg) msg.insertBefore(row, footer); else msg.appendChild(row);
    }
    row.dataset.sig = sig;
    row.setAttribute('aria-label', `${r.label}. ${r.words}`);
    row.replaceChildren(_dot(r.dot), _el('span', 'apo-line-goal-t', r.words), _el('span', 'apo-line-goal-go', 'Open'));
  }
  if (pin) history.scrollTop = history.scrollHeight;
}

function _clearLineRows() {
  const history = document.getElementById('chat-history');
  if (!history || typeof history.querySelectorAll !== 'function') return;
  for (const row of history.querySelectorAll('.apo-line-goal')) row.remove();
}

// ── a goal that writes code, in the Code window ────────────────────────────

const CODE_OPENED_SS = 'pantheon-apollo-code-opened';

function _codeOpened() {
  try { return JSON.parse(sessionStorage.getItem(CODE_OPENED_SS) || '[]'); } catch (_) { return []; }
}

/** Open the goal's project in the Code window and follow the agent there
 *  (Watch), so each file it writes opens as it writes it. */
async function _watchInCode(task) {
  const code = window.pantheonCode;
  const p = task && task.code_project;
  if (!code || !p || !p.path || typeof code.project !== 'function') return false;
  const got = await code.project({ path: p.path, goal: task.id });
  if (got && typeof code.watch === 'function') code.watch();
  return !!got;
}

/** A goal that started writing code opens in Code by itself, once. */
function _followCode(tasks) {
  const phone = typeof globalThis.matchMedia === 'function'
    && (() => { try { return globalThis.matchMedia('(max-width: 768px)').matches; } catch (_) { return false; } })();
  const opened = _codeOpened();
  const t = D.codeToOpen(tasks, opened, phone);
  if (!t) return;
  try { sessionStorage.setItem(CODE_OPENED_SS, JSON.stringify([...opened, t.id].slice(-50))); } catch (_) { /* once per page then */ }
  _watchInCode(t).catch(() => { /* the button still opens it */ });
}

// ── the loop ───────────────────────────────────────────────────────────────

/** Read everything the deck shows and redraw what changed. */
export async function refresh() {
  if (!_deck) return;
  const gen = ++_gen;
  const sid = window.sessionModule?.getCurrentSessionId?.();
  const space = Sp.spaceParam();
  let tasks = [];
  let approvals = [];
  try {
    const [t, a] = await Promise.all([
      _api(`/api/apollo/tasks?space=${encodeURIComponent(space)}`),
      _api(`/api/apollo/approvals?space=${encodeURIComponent(space)}`).catch(() => ({ approvals: [] })),
    ]);
    tasks = (t && t.tasks) || [];
    approvals = (a && a.approvals) || [];
  } catch (err) {
    if (gen === _gen && _deck) _deck.status.textContent = err.message;
    return;
  }
  if (gen !== _gen || !_deck) return;
  _deck.status.textContent = '';
  if (_deck.restore && _deck.restore === _selection() && !_goal && !_boardOn) {
    const id = _deck.restore;
    _deck.restore = null;
    if (tasks.some((t) => t.id === id && !t.parent_id)) _goal = id;
    else _selection(null);
  }
  _lastTasks = tasks;
  // Keep only the readout that belongs to this authorized list. Home
  // can paint it synchronously without retaining cards or tool arguments.
  _deck.overview = { sid, space, view: D.home(tasks, approvals, _seenAt) };
  _showLines(tasks);
  _drawRail(tasks);
  _drawNeeds(tasks, approvals);
  _followCode(tasks);
  _drawMail();
  _drawChats().catch(() => { /* the goals still draw */ });
  _drawBoards().catch(() => { /* the goals still draw */ });
  // A board open in the centre draws itself and keeps itself live.
  if (_boardOn) return;
  if (_goal) {
    let task = tasks.find((x) => x.id === _goal);
    let team = null;
    let live = null;
    try {
      [task, team] = await Promise.all([
        task ? Promise.resolve(task) : _api(`/api/apollo/tasks/${encodeURIComponent(_goal)}`),
        _api(`/api/apollo/tasks/${encodeURIComponent(_goal)}/team`),
      ]);
    } catch (err) {
      if (gen !== _gen || !_deck) return;
      // The goal went (removed, or another space's): back to home. A read
      // that only failed this once (a dropped connection, a 5xx, a request
      // given up on) leaves the board, the lead chat and what was typed in
      // it where they are, and says so; the next poll reads again. That is
      // for the goal the board already shows. A goal just pressed has no
      // board yet: what is on the page is the goal that was open before,
      // with its buttons and lead chat live under the new one's name in the
      // rail. That press goes home too, and says why.
      const why = (err && err.message) || 'Apollo could not be reached.';
      if (err && (err.status === 404 || err.status === 403)) { _sigs = {}; openGoal(null); }
      else if (!_parts || _parts.id !== _goal) { _sigs = {}; _say(why); openGoal(null); }
      else _deck.status.textContent = why;
      return;
    }
    if (gen !== _gen || !_deck) return;
    const who = D.followed(team);
    if (who) live = await _api(`/api/apollo/tasks/${encodeURIComponent(who.id)}/run`).catch(() => null);
    if (gen !== _gen || !_deck) return;
    _sigs.board = `goal:${task.id}`;
    _drawGoal(task, team, live);
  } else {
    _drawHome(_deck.overview.view);
  }
}

// This tab remembers only a selection, scoped to the Apollo chat and space.
// Restoration is allowed only from the freshly authorized list for that space.
function _selection(id) {
  try {
    const sid = window.sessionModule?.getCurrentSessionId?.();
    if (!sid) return null;
    const key = 'pantheon.apollo.goal.' + encodeURIComponent(sid) + '.' + encodeURIComponent(Sp.spaceParam());
    if (id === undefined) return sessionStorage.getItem(key);
    if (id) sessionStorage.setItem(key, id); else sessionStorage.removeItem(key);
  } catch (_) { /* a private window can still navigate */ }
  return null;
}

function _focusBoard() {
  const title = _deck?.board?.querySelector?.('.apo-board-t');
  if (!title) return;
  title.tabIndex = -1;
  title.focus?.({ preventScroll: true });
}

/** Open a goal on the board; `null` is home. */
export async function openGoal(id, fromHome = false) {
  if (!_deck) { if (id) _pending = { goal: id }; return; }
  _closeBoard();
  _sigs.boards = null;
  const from = document.activeElement;
  _deck.restore = null;
  _goal = id || null;
  _selection(_goal);
  _sigs.rail = null;
  _sigs.board = null;
  _parts = null;
  _stopLive();
  if (!_goal && _chat) { _chat.destroy(); _chat = null; }
  if (!_goal && fromHome) {
    const snapshot = _deck.overview;
    const sid = window.sessionModule?.getCurrentSessionId?.();
    if (sid && snapshot?.sid === sid && snapshot.space === Sp.spaceParam()) {
      _drawRail(_lastTasks);
      _drawHome(snapshot.view);
      _showBoard();
    } else {
      _deck.board.replaceChildren();
    }
    _deck.status.textContent = 'Refreshing goals…';
  }
  await refresh();
  if (!_deck || _goal !== (id || null)) return;
  _showBoard();
  if (from && (document.activeElement === from || document.activeElement === document.body)) _focusBoard();
}

/** In one column (a phone, or the workspace wide open) the board sits under
 *  Needs you and the goals, out of sight: a goal pressed in the rail, or Home,
 *  changed nothing the person could see. The deck scrolls to the board's head,
 *  and only when that head is outside it.
 *
 *  A card that waits above the board is not scrolled away to do it, where both
 *  can show: the deck stops with the card's first line at its top and the
 *  board's head under it. Scrolled to the board, a deck held to its share
 *  showed Allow once and Deny with the command they are about above its edge.
 *  The same when the board's head is already in view and the card above it is
 *  cut by the deck's edge (Home pressed with the deck scrolled down a goal).
 *
 *  Only with the control pane in the sidebar's place, where the board comes
 *  straight after Needs you. With the pane in the deck (always, on a phone) it
 *  sits between the two: the board that was pressed for comes to the top as it
 *  always did. A deck tall enough for the card, the pane and 72px would
 *  otherwise leave that board a strip at its foot. */
const HEAD_PX = 72;          // this much of the board under a waiting card counts as its head showing
function _showBoard() {
  const deck = _deck && _deck.root;
  const board = _deck && _deck.board;
  if (!deck || !board || typeof board.getBoundingClientRect !== 'function') return;
  const d = deck.getBoundingClientRect();
  const b = board.getBoundingClientRect();
  // Only where the deck itself scrolls, and the board starts below its top third.
  if (!(d.height > 0) || deck.scrollHeight <= deck.clientHeight + 1) return;
  let there = b.top >= d.top - 1 && b.top <= d.top + d.height / 3;
  let top = Math.max(0, deck.scrollTop + (b.top - d.top) - 4);
  const need = deck.classList.contains('rail-out') && _deck.needsList && typeof _deck.needsList.querySelector === 'function'
    ? _deck.needsList.querySelector('.apo-need') : null;
  if (need && typeof need.getBoundingClientRect === 'function') {
    const n = need.getBoundingClientRect();
    const keep = Math.max(0, deck.scrollTop + (n.top - d.top) - 4);
    if (keep < top && (b.top - n.top) + HEAD_PX <= d.height) {
      top = keep;
      there = there && n.top >= d.top - 1;
    }
  }
  if (there) return;
  // At once: the board was just asked for, so showing it is not a flourish, and
  // a scroll that names its own behaviour ignores reduced motion (`P1-15`).
  deck.scrollTop = top;
}

export function openGoalId() { return _goal; }

// ── the deck's share of the page ───────────────────────────────────────────

/** The handle between the deck and the conversation. The deck is as tall as
 *  what it holds, up to a share of the column (`cockpit.css`:
 *  `--apo-deck-auto`, 40%); dragging
 *  the handle sets that share, the arrow keys move it a step, and a
 *  double-click or Enter gives it back to automatic. The share is a CSS
 *  variable on the deck itself, not a class on the page: `_watchPlace` listens
 *  to the page's classes, and a write per pointer move would wake it per move.
 *
 *  The share is a ceiling, not a height: a deck with little to say stays short
 *  whatever was dragged, so an idle Apollo never takes the conversation's room
 *  back. Two things follow from that, and both are kept here. A deck that
 *  shows all it holds cannot be dragged taller, so a pointer below its foot
 *  leaves the share as it was (it used to lower a ceiling the person could not
 *  see). And where the handle could change nothing at all (the deck is already
 *  as short as the handle makes it, and shows all it holds) the grip is not
 *  offered: a control that does nothing is not shown. */
function _mountSplit(host, root, history) {
  const bar = _el('div', 'apo-split');
  bar.setAttribute('role', 'separator');
  bar.setAttribute('aria-orientation', 'horizontal');
  bar.setAttribute('aria-label', "Resize Apollo's board");
  bar.setAttribute('aria-valuemin', String(Math.round(D.CAP_MIN * 100)));
  bar.setAttribute('aria-valuemax', String(Math.round(D.CAP_MAX * 100)));
  bar.title = 'Drag to give the board or the chat more room. Double-click to reset.';
  bar.tabIndex = 0;
  let cap = null;
  const heightOf = (el) => (typeof el.getBoundingClientRect === 'function' ? el.getBoundingClientRect().height : 0);
  // Whether the deck is holding something back: a panel that scrolls in its
  // row, or (one column) the deck itself.
  const clipped = (el) => el.scrollHeight > el.clientHeight + 1;
  const more = () => clipped(root) || Array.from(root.children || []).some(clipped);
  // The share the deck has when the person has set none: the stylesheet's own
  // (40%, and more where a card waits in the strip over the board).
  const auto = () => {
    try {
      const n = parseFloat(getComputedStyle(root).getPropertyValue('--apo-deck-auto')) / 100;
      return n > 0 && n <= 1 ? n : D.CAP_AUTO;
    } catch (_) { return D.CAP_AUTO; }
  };
  const say = () => {
    const w = D.capWords(cap, auto());
    bar.setAttribute('aria-valuenow', String(w.now));
    bar.setAttribute('aria-valuetext', w.text);
  };
  const sync = () => {
    const held = more();
    bar.classList.toggle('apo-split-idle', !D.capUseful(heightOf(root), heightOf(host), held));
    // All it holds is on show: the handle only goes up, and its pointer says so.
    bar.classList.toggle('apo-split-full', !held);
    if (cap === null) say();
  };
  const apply = (share) => {
    cap = share;
    if (share === null) root.style.removeProperty('--apo-deck-cap');
    else root.style.setProperty('--apo-deck-cap', D.capCss(share));
    say();
  };
  const reset = () => { apply(null); _writeCap(null); };
  apply(_readCap());

  // The drag in progress, if any: called with `true` it keeps what was dragged,
  // with `false` it only lets go (the deck left the page mid-drag).
  let endDrag = null;
  bar.addEventListener('pointerdown', (e) => {
    if (e.button || endDrag) return;
    e.preventDefault();
    const column = heightOf(host);
    const deck = root.getBoundingClientRect();
    const grab = e.clientY - deck.bottom;
    // All the deck holds is on show: this is as tall as it gets.
    const full = more() ? Infinity : deck.height;
    const start = cap;
    let moved = false;
    bar.classList.add('apo-splitting');
    try { bar.setPointerCapture(e.pointerId); } catch (_) { /* no capture here: the document's listeners below still follow the pointer */ }
    // Only the pointer that took hold moves it or lets it go: a second finger,
    // a palm or a pen on the page is somebody else's.
    const mine = (ev) => ev.pointerId === undefined || ev.pointerId === e.pointerId;
    const move = (ev) => {
      if (!mine(ev)) return;
      const at = D.capAt(ev.clientY, deck.top, column, grab);
      if (at === null) return;
      const next = at * column >= full - 1 ? start : at;
      if (next === cap) return;
      moved = true;
      apply(next);
    };
    const end = (keep) => {
      endDrag = null;
      bar.classList.remove('apo-splitting');
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', up);
      document.removeEventListener('pointercancel', up);
      bar.removeEventListener('lostpointercapture', lost);
      if (keep && moved) _writeCap(cap);
    };
    const up = (ev) => { if (mine(ev)) end(true); };
    const lost = () => end(true);
    endDrag = end;
    document.addEventListener('pointermove', move);
    document.addEventListener('pointerup', up);
    document.addEventListener('pointercancel', up);
    bar.addEventListener('lostpointercapture', lost);
  });
  bar.addEventListener('dblclick', reset);
  // What the deck holds can outgrow its share without the deck changing size,
  // which no observer reports: read it again as the pointer arrives.
  bar.addEventListener('pointerenter', sync);
  bar.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); reset(); return; }
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
    e.preventDefault();
    const column = heightOf(host);
    const shown = heightOf(root);
    let next;
    if (e.key === 'ArrowUp') {
      // From where the deck ends now, so the first press shows. Already as
      // short as the handle makes it: nothing to do.
      next = D.capStep(shown, -1, column);
      if (next === null || next * column >= shown - 1) return;
    } else {
      // Taller only while the deck holds something back, and from the share
      // it has: a deck that shows all it holds has no use for more room.
      if (!more()) return;
      next = D.capStep(Math.max(shown, (cap === null ? auto() : cap) * column), 1, column);
      if (next === null || next === cap) return;
    }
    apply(next);
    _writeCap(next);
  });

  // Directly under the deck: anything else that sits over the conversation
  // (Earlier, `apolloConversations.js`) goes between this and the thread.
  if (history && history.parentNode === host) host.insertBefore(bar, history);
  else host.appendChild(bar);
  // The deck's height follows what it holds and the column's follows the
  // window, so whether the grip has anything to do is read again when either
  // changes (and once now: an observer reports when it starts).
  let ro = null;
  if (typeof globalThis.ResizeObserver === 'function') {
    ro = new globalThis.ResizeObserver(sync);
    ro.observe(root);
    ro.observe(host);
  }
  return {
    bar,
    off: () => {
      // A drag the page was taken from under is not a decision: nothing is saved.
      if (endDrag) endDrag(false);
      if (ro) ro.disconnect();
      bar.remove();
      root.style.removeProperty('--apo-deck-cap');
    },
  };
}

/** Keep the conversation at its newest line while its box changes height.
 *
 *  The conversation has what the deck leaves, and the deck's height follows
 *  what it holds: a card arriving, a goal opening or the handle being dragged
 *  all resize the conversation's box. A box that gets shorter keeps its scroll
 *  offset, so the newest lines would slide out under the command line with
 *  nothing to say so. If the person was at the end, they stay at the end; if
 *  they had scrolled up to read, nothing moves, and the page's own listeners
 *  are told the box changed (its jump-to-latest button reads only on a scroll
 *  or a new line, and would not have appeared).
 *
 *  "At the end" is read from where the thread was in the box it last had, not
 *  kept from the last scroll: a new conversation, or one that fits its box,
 *  fires no scroll, and a flag left over from the one before cut the newest
 *  reply off. Call it before the deck goes on the page, while the box still
 *  has the height the thread was drawn in.
 *
 *  The deck's own rows in the thread (`_drawLineRows`) are drawn in the pass
 *  that fills the deck, so the thread gets longer in the same layout its box
 *  gets shorter in. Read after that, someone who was on the newest line looks
 *  a few rows short of it; `atEnd` is there for the rows to ask first. */
function _keepEnd(history) {
  if (!history || typeof globalThis.ResizeObserver !== 'function') return null;
  let tall = history.clientHeight;
  const atEnd = () => history.scrollHeight - history.scrollTop - tall < END_PX;
  const ro = new globalThis.ResizeObserver(() => {
    const now = history.clientHeight;
    if (now === tall) return;
    const pin = atEnd();
    tall = now;
    if (pin) history.scrollTop = history.scrollHeight;
    else if (typeof history.dispatchEvent === 'function') history.dispatchEvent(new Event('scroll'));
  });
  ro.observe(history);
  return { atEnd, off: () => ro.disconnect() };
}

function _loop() {
  clearTimeout(_timer);
  _timer = setTimeout(async () => {
    try { await refresh(); } finally { if (_deck) _loop(); }
  }, POLL_MS);
}

/** Put the deck on the page, before the chat thread. */
// Apollo’s top bar wraps as the available width and text size change.
// Keep temporary messages clear of the mode, space and settings controls.
let _noticeOffset = null;
function _placeNotices() {
  if (!globalThis.ResizeObserver) return;
  const bar = document.querySelector('.chat-top-bar');
  const notice = document.getElementById('toast');
  if (!bar || !notice) return;
  const history = document.getElementById('chat-history');
  const observer = new ResizeObserver(() => {
    const header = bar.getBoundingClientRect().bottom;
    const chat = history?.getBoundingClientRect();
    // A narrow goal fills the width below the bar. Keep its title and
    // actions clear when the conversation has room for a transient notice.
    const fits = chat && chat.width <= 720 && chat.height >= notice.offsetHeight + 16;
    const edge = fits ? Math.max(header, chat.top) : header;
    notice.style.setProperty('--apo-bar-end', Math.ceil(edge) + 'px');
  });
  observer.observe(bar);
  observer.observe(notice);
  if (history) observer.observe(history);
  _noticeOffset = () => {
    observer.disconnect();
    notice.style.removeProperty('--apo-bar-end');
  };
}

export function mountDeck() {
  if (_deck) return _deck.root;
  const host = document.getElementById('chat-container');
  const history = document.getElementById('chat-history');
  if (!host) return null;
  _placeNotices();
  _seenAt = _readSeen();
  _writeSeen(new Date().toISOString());

  const root = _el('section', 'apo-deck');
  root.id = DECK_ID;
  root.setAttribute('aria-label', 'Apollo');

  // Apollo's control pane: goals, then the person's other chats and mail.
  const control = _el('aside', 'apo-deck-rail apo-control');
  control.id = 'apollo-control';
  control.setAttribute('aria-label', 'Apollo');
  const { form, title, onDismiss } = _newGoalForm(() => toggleForm(false));
  const newGoal = _btn('apo-primary apo-newgoal-b', 'New goal', () => toggleForm(form.hidden));
  form.id = 'apollo-new-goal';
  newGoal.setAttribute('aria-controls', form.id);
  newGoal.setAttribute('aria-expanded', 'false');
  function toggleForm(open) {
    if (!open) onDismiss();
    form.hidden = !open;
    newGoal.setAttribute('aria-expanded', String(open));
    if (open) title.focus(); else newGoal.focus?.();
  }
  form.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); toggleForm(false); }
  });
  newGoal.insertBefore(_icon(PLUS), newGoal.firstChild);
  control.appendChild(newGoal);
  control.appendChild(form);
  const home = _el('button', 'apo-nav apo-home');
  home.type = 'button';
  home.setAttribute('aria-label', 'Apollo home');
  home.appendChild(_icon(HOME));
  home.appendChild(_el('span', 'apo-nav-t', 'Home'));
  home.addEventListener('click', () => openGoal(null, true));
  control.appendChild(home);
  const goalsSec = _el('section', 'apo-ctl-sec');
  goalsSec.appendChild(_el('h4', 'apo-ctl-t', 'Goals'));
  const railList = _el('div', 'apo-deck-goals');
  goalsSec.appendChild(railList);
  control.appendChild(goalsSec);

  const boardsSec = _el('section', 'apo-ctl-sec apo-ctl-boards');
  const boardsHead = _el('div', 'apo-ctl-h');
  const boardsT = _el('h4', 'apo-ctl-t');
  boardsT.appendChild(_icon(BOARD));
  boardsT.appendChild(document.createTextNode(' Boards'));
  boardsHead.appendChild(boardsT);
  boardsHead.appendChild(_iconBtn('apo-ctl-act', PLUS, 'New board', () => openBoard(_boardId || '').then(() => _bv && _bv.newBoard())));
  boardsSec.appendChild(boardsHead);
  const boardList = _el('div', 'apo-ctl-list apo-deck-boards');
  boardsSec.appendChild(boardList);
  control.appendChild(boardsSec);

  const chats = _el('section', 'apo-ctl-sec apo-ctl-chats');
  chats.hidden = true;
  const chatsHead = _el('div', 'apo-ctl-h');
  chatsHead.appendChild(_el('h4', 'apo-ctl-t', 'Chats'));
  const search = _iconBtn('apo-ctl-act', SEARCH, 'Search chats', () => _press('sidebar-search-btn'));
  const all = _iconBtn('apo-ctl-act', LIST, 'All chats', () => { import('./sessions.js').then((S) => S.openLibrary?.()).catch(() => {}); });
  chatsHead.appendChild(search);
  chatsHead.appendChild(all);
  chats.appendChild(chatsHead);
  const chatList = _el('div', 'apo-ctl-list');
  chats.appendChild(chatList);
  control.appendChild(chats);

  const mail = _el('section', 'apo-ctl-sec apo-ctl-mail');
  mail.hidden = true;
  const mailHead = _el('div', 'apo-ctl-h');
  mailHead.appendChild(_el('h4', 'apo-ctl-t', 'Email'));
  mailHead.appendChild(_iconBtn('apo-ctl-act', PLUS, 'Compose email', () => _press('email-compose-btn')));
  mail.appendChild(mailHead);
  const inbox = _el('button', 'apo-nav apo-inbox');
  inbox.type = 'button';
  inbox.appendChild(_icon(MAIL));
  inbox.appendChild(_el('span', 'apo-nav-t', 'Inbox'));
  const mailCount = _el('span', 'apo-count apo-nav-n');
  mailCount.hidden = true;
  inbox.appendChild(mailCount);
  inbox.addEventListener('click', () => _press('email-section-title'));
  mail.appendChild(inbox);
  control.appendChild(mail);

  const board = _el('div', 'apo-deck-board');
  // A browser can put a focused control just inside the scroller but
  // underneath the sticky goal header. Account for the actual wrapped
  // heading in both the desktop board and the phone's shared scroller.
  board.addEventListener('focusin', (e) => {
    const target = e.target;
    if (!target?.closest?.('.apo-board-secs')) return;
    requestAnimationFrame(() => {
      if (target !== document.activeElement || !board.isConnected) return;
      const header = board.querySelector('.apo-board-h');
      if (!header) return;
      const overlap = header.getBoundingClientRect().bottom + 6 - target.getBoundingClientRect().top;
      if (overlap > 0) {
        const scroller = board.scrollHeight > board.clientHeight && getComputedStyle(board).overflowY !== 'visible' ? board : root;
        scroller.scrollTop = Math.max(0, scroller.scrollTop - overlap);
      }
    });
  });
  board.setAttribute('aria-live', 'polite');

  const needs = _el('aside', 'apo-deck-needs apo-needs');
  needs.setAttribute('aria-label', 'Needs you');
  const needsHead = _el('h4', 'apo-deck-sec-t', 'Needs you ');
  const needsCount = _el('span', 'apo-count', '0');
  needsHead.appendChild(needsCount);
  needs.appendChild(needsHead);
  const needsList = _el('div', 'apo-deck-needs-list');
  needs.appendChild(needsList);

  const status = _el('p', 'apo-deck-status');
  status.setAttribute('role', 'status');

  root.appendChild(control);
  root.appendChild(board);
  root.appendChild(needs);
  root.appendChild(status);
  _end = _keepEnd(history);
  if (history && history.parentNode === host) host.insertBefore(root, history);
  else host.appendChild(root);
  _split = _mountSplit(host, root, history);

  _deck = { root, control, home, railList, boardList, chats, chatList, mail, inbox, mailCount, board, needsList, needsCount, status };
  _sigs = {};
  placeControl();
  _watch = _watchPlace();
  _offSpace = Sp.onSpaceChange(() => { if (_bv) return; _sigs = {}; openGoal(null); });
  const want = _pending;
  _pending = null;
  if (want && want.goal) openGoal(want.goal);
  else if (want) openBoard(want.board || '', { card: want.card || '' });
  else { _deck.restore = _selection(); refresh(); }
  _loop();
  return root;
}

/** Take the deck off the page. */
export function unmountDeck() {
  _noticeOffset?.();
  _noticeOffset = null;
  clearTimeout(_timer);
  _timer = null;
  _stopLive();
  _parts = null;
  _gen += 1;
  _closeBoard();
  if (_chat) { _chat.destroy(); _chat = null; }
  if (_offSpace) { _offSpace(); _offSpace = null; }
  if (_watch) { _watch(); _watch = null; }
  _clearLineRows();
  if (_end) { _end.off(); _end = null; }
  if (_split) { _split.off(); _split = null; }
  _deck?.control.remove();
  document.documentElement?.classList.remove('apollo-docked');
  _deck?.root.remove();
  _deck = null;
  _goal = null;
  _lastTasks = [];
  _sigs = {};
  _polls = 0;
}

export function isDeckMounted() { return !!_deck; }
