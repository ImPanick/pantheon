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
//   - Apollo's line (bottom): the chat's composer and a short thread under the
//     deck. What the person tells Apollo turns up on the board.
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
import { createTaskChat } from './apolloTaskChat.js';
import { renderText } from './apolloText.js';

const DECK_ID = 'apollo-deck';
const POLL_MS = 5000;
const SEEN_KEY = 'pantheon.apollo.deckSeenAt';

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

function _newGoalForm() {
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
  acts.appendChild(_btn('', 'Cancel', () => { form.hidden = true; }));
  form.appendChild(title);
  form.appendChild(brief);
  form.appendChild(acts);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const words = title.value.trim();
    if (!words) { title.focus(); return; }
    // Staffing a goal takes a second or two (its lead is written and hired):
    // the button says so at once, so the press is never met with nothing.
    go.disabled = true;
    go.textContent = 'Starting…';
    try {
      const t = await _api('/api/apollo/tasks', {
        method: 'POST',
        body: { title: words, brief: brief.value.trim() || null, space_id: Sp.currentSpace(), start: true },
      });
      title.value = '';
      brief.value = '';
      form.hidden = true;
      // "On it" only when a run did start: a goal whose lead could not be
      // started comes back asking, and the toast says why instead.
      const stalled = t.started === false || t.state === 'needs_you';
      _say(stalled ? (t.question || t.next_step || 'Made, but it has not started.')
        : (t.lead_agent ? `On it. ${t.lead_name || 'The lead'} is leading it.` : (t.next_step || 'Started.')));
      await openGoal(t.id);
    } catch (err) {
      _say(err.message);
    } finally {
      go.disabled = false;
      go.textContent = 'Start it';
    }
  });
  return { form, title };
}

function _drawRail(tasks) {
  const rows = D.railRows(tasks);
  const sig = JSON.stringify([_goal, rows.open.map(D.cardOf), rows.done.map(D.cardOf), rows.moreDone]);
  if (_sigs.rail === sig) return;
  _sigs.rail = sig;
  _deck.home.classList.toggle('is-open', !_goal);
  _deck.home.setAttribute('aria-current', _goal ? 'false' : 'true');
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
      _say(out && out.started ? 'Sent. The lead is back on it.' : 'Sent.');
      input.value = '';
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
  row.appendChild(_btn('apo-link apo-need-t', a.title, () => openGoal(a.task_id)));
  // Who asks, to do what, and the exact thing: nobody should answer a card
  // without seeing the command it is for.
  const w = D.approvalWords(a);
  row.appendChild(_el('p', 'apo-q', w.ask));
  if (w.detail) row.appendChild(_el('pre', 'apo-need-what', w.detail));
  if (w.why) row.appendChild(_el('p', 'apo-card-line', w.why));
  const acts = _el('div', 'apo-acts');
  // One answer per card: Allow and Deny both wait while either is on its way.
  const pair = [];
  const answer = (decision, said) => () => D.pressOnce(pair, async () => {
    try {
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

function _drawNeeds(tasks, approvals) {
  const asks = M.needsYou(tasks);
  const sig = JSON.stringify([asks.map((t) => [t.id, t.title, t.question]), approvals.map((a) => a.approval_id)]);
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

function _drawHome(tasks, approvals) {
  const h = D.home(tasks, approvals, _seenAt);
  const sig = JSON.stringify(['home', h]);
  if (_sigs.board === sig) return;
  _sigs.board = sig;
  _parts = null;
  _stopLive();
  const board = _deck.board;
  board.replaceChildren();
  board.appendChild(_el('h3', 'apo-board-t', h.headline));
  board.appendChild(_el('p', 'apo-board-meta', h.spent));
  const running = _section('Running now');
  if (h.running.length) {
    for (const r of h.running) {
      const b = _btn('apo-row', `${r.title} · ${r.lead}`, () => openGoal(r.id));
      b.dataset.taskId = r.id;
      running.appendChild(b);
    }
  } else running.appendChild(_el('p', 'apo-deck-none', 'Nothing is running.'));
  board.appendChild(running);
  const moved = _section('Since you last looked');
  if (h.moved.length) {
    for (const r of h.moved) {
      const b = _btn('apo-row', `${r.title} · ${r.words}`, () => openGoal(r.id));
      b.dataset.taskId = r.id;
      moved.appendChild(b);
    }
  } else moved.appendChild(_el('p', 'apo-deck-none', 'Nothing has moved.'));
  board.appendChild(moved);
}

async function _start(task) {
  try {
    const out = await _api(`/api/apollo/tasks/${encodeURIComponent(task.id)}/start`, { method: 'POST' });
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
  const part = (title, cls) => {
    const sec = _section(title, cls);
    const body = _el('div', 'apo-deck-sec-b');
    sec.appendChild(body);
    board.appendChild(sec);
    return { sec, title: sec.firstChild, body };
  };
  _parts = {
    id: task.id, head, top, spend, acts, sigs: {},
    note: part('Next'), plan: part('Plan'), team: part('Team'), now: part('On it now'), log: part('Handoffs'),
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
    if (l.saying) p.body.appendChild(_el('p', 'apo-live-say', l.saying));
    else if (l.thinking) p.body.appendChild(_el('p', 'apo-live-say apo-live-thinking', 'Thinking…'));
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

  _part('head', [task.title, task.state, c.dot.words, c.lead, note, verb, busy, asking], () => {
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
    P.acts.hidden = !P.acts.firstChild;
  });

  _part('note', [task.state, task.question, task.outcome, task.next_step], () => {
    const p = P.note;
    p.body.replaceChildren();
    p.sec.className = 'apo-deck-sec';
    p.sec.hidden = false;
    if (task.state === 'needs_you' && task.question) {
      p.sec.className = 'apo-deck-sec apo-deck-ask';
      p.title.textContent = 'Needs your answer';
      p.body.appendChild(_el('p', 'apo-q', task.question));
      p.body.appendChild(_answerBox(task));
    } else if (task.state === 'done' && task.outcome) {
      p.sec.className = 'apo-deck-sec apo-deck-outcome';
      p.title.textContent = 'Outcome';
      p.body.appendChild(renderText(_el('div', 'apo-card-line'), task.outcome));
    } else if (task.next_step) {
      p.title.textContent = 'Next';
      p.body.appendChild(_el('p', 'apo-card-line', task.next_step));
    } else {
      p.sec.hidden = true;
    }
  });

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
  for (const msg of history.querySelectorAll('[data-apollo-task]')) {
    const id = String(msg.dataset.apolloTask || '');
    const task = byId.get(id);
    let row = msg.querySelector('.apo-line-goal');
    if (!task || seen.has(id)) { if (row) row.remove(); continue; }
    seen.add(id);
    const r = D.lineRow(task);
    const sig = JSON.stringify(r);
    if (row && row.dataset.sig === sig) continue;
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
}

function _clearLineRows() {
  const history = document.getElementById('chat-history');
  if (!history || typeof history.querySelectorAll !== 'function') return;
  for (const row of history.querySelectorAll('.apo-line-goal')) row.remove();
}

// ── the loop ───────────────────────────────────────────────────────────────

/** Read everything the deck shows and redraw what changed. */
export async function refresh() {
  if (!_deck) return;
  const gen = ++_gen;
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
  _showLines(tasks);
  _drawRail(tasks);
  _drawNeeds(tasks, approvals);
  _drawMail();
  _drawChats().catch(() => { /* the goals still draw */ });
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
    _drawHome(tasks, approvals);
  }
}

/** Open a goal on the board; `null` is home. */
export async function openGoal(id) {
  _goal = id || null;
  _sigs.rail = null;
  _sigs.board = null;
  _parts = null;
  _stopLive();
  if (!_goal && _chat) { _chat.destroy(); _chat = null; }
  await refresh();
  _showBoard();
}

/** In one column (a phone, or the workspace wide open) the board sits under
 *  Needs you and the goals, out of sight: a goal pressed in the rail, or Home,
 *  changed nothing the person could see. The deck scrolls to the board's head,
 *  and only when that head is outside it. */
function _showBoard() {
  const deck = _deck && _deck.root;
  const board = _deck && _deck.board;
  if (!deck || !board || typeof board.getBoundingClientRect !== 'function') return;
  const d = deck.getBoundingClientRect();
  const b = board.getBoundingClientRect();
  // Only where the deck itself scrolls, and the board starts below its top third.
  if (!(d.height > 0) || deck.scrollHeight <= deck.clientHeight + 1) return;
  if (b.top >= d.top - 1 && b.top <= d.top + d.height / 3) return;
  const top = Math.max(0, deck.scrollTop + (b.top - d.top) - 4);
  // At once: the board was just asked for, so showing it is not a flourish, and
  // a scroll that names its own behaviour ignores reduced motion (`P1-15`).
  deck.scrollTop = top;
}

export function openGoalId() { return _goal; }

function _loop() {
  clearTimeout(_timer);
  _timer = setTimeout(async () => {
    try { await refresh(); } finally { if (_deck) _loop(); }
  }, POLL_MS);
}

/** Put the deck on the page, before the chat thread. */
export function mountDeck() {
  if (_deck) return _deck.root;
  const host = document.getElementById('chat-container');
  const history = document.getElementById('chat-history');
  if (!host) return null;
  _seenAt = _readSeen();
  _writeSeen(new Date().toISOString());

  const root = _el('section', 'apo-deck');
  root.id = DECK_ID;
  root.setAttribute('aria-label', 'Apollo');

  // Apollo's control pane: goals, then the person's other chats and mail.
  const control = _el('aside', 'apo-deck-rail apo-control');
  control.id = 'apollo-control';
  control.setAttribute('aria-label', 'Apollo');
  const { form, title } = _newGoalForm();
  const newGoal = _btn('apo-primary apo-newgoal-b', 'New goal', () => { form.hidden = !form.hidden; if (!form.hidden) title.focus(); });
  newGoal.insertBefore(_icon(PLUS), newGoal.firstChild);
  control.appendChild(newGoal);
  control.appendChild(form);
  const home = _el('button', 'apo-nav apo-home');
  home.type = 'button';
  home.setAttribute('aria-label', 'Apollo home');
  home.appendChild(_icon(HOME));
  home.appendChild(_el('span', 'apo-nav-t', 'Home'));
  home.addEventListener('click', () => openGoal(null));
  control.appendChild(home);
  const goalsSec = _el('section', 'apo-ctl-sec');
  goalsSec.appendChild(_el('h4', 'apo-ctl-t', 'Goals'));
  const railList = _el('div', 'apo-deck-goals');
  goalsSec.appendChild(railList);
  control.appendChild(goalsSec);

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
  if (history && history.parentNode === host) host.insertBefore(root, history);
  else host.appendChild(root);

  _deck = { root, control, home, railList, chats, chatList, mail, inbox, mailCount, board, needsList, needsCount, status };
  _sigs = {};
  placeControl();
  _watch = _watchPlace();
  _offSpace = Sp.onSpaceChange(() => { _sigs = {}; openGoal(null); });
  refresh();
  _loop();
  return root;
}

/** Take the deck off the page. */
export function unmountDeck() {
  clearTimeout(_timer);
  _timer = null;
  _stopLive();
  _parts = null;
  _gen += 1;
  if (_chat) { _chat.destroy(); _chat = null; }
  if (_offSpace) { _offSpace(); _offSpace = null; }
  if (_watch) { _watch(); _watch = null; }
  _clearLineRows();
  _deck?.control.remove();
  document.documentElement?.classList.remove('apollo-docked');
  _deck?.root.remove();
  _deck = null;
  _goal = null;
  _sigs = {};
  _polls = 0;
}

export function isDeckMounted() { return !!_deck; }
