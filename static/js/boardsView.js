// SPDX-License-Identifier: AGPL-3.0-or-later
//
// boardsView.js — Pantheon Boards on the page (`B2465`).
//
// The owner's ask (2026-12-08): "Incorporate this into Apollo directly as a
// product inside apollo.. but also give it standalone access/view as well...
// Primarily though for/with apollo." So one view, two seats: Apollo's deck
// opens a board in its centre (`apolloDeck.js`), and `#/boards` gives it a page
// of its own (`boardsPage.js`). Both are this module; neither knows the other.
//
// What it draws: a header (the board picker, the board's name and key, the
// Auto-start switch, a filter, New card), the columns side by side with their
// counts and WIP limits, the cards (ref, title, labels, priority edge, the
// lamp of the Apollo goal a card is bound to, its checklist), and a card's
// drawer (its fields, its checklist, its goal with the question it asks and
// the answer box, Hand to Apollo, its comments, links and activity). Cards
// move by dragging; the drawer's Column picker moves one without a mouse.
//
// The board stays live: `/api/boards/<id>/watch` answers as soon as anything
// moves (an agent's claim, a goal finishing, another person's drag), and the
// view reads the board again. Nothing the person is typing is redrawn under
// them: a drawer with focus in it is read again once focus leaves.
//
// Every word from the server is set as text. The only markup written is the
// view's own icons.

import * as BM from './boardsModel.js';
import * as PM from './boardsPlanModel.js';   // `B2712`
import { createPlan } from './boardsPlan.js';
import { STOP_GLYPH, chevronGlyph } from './icons.js';
import { offerPeople } from './peoplePicker.js';   // `B2552`
import { offerMentions } from './mentions.js';   // `B2555`
import { passbackAfter } from './agentStops.js';   // `B3011`
import { closeButton } from './pages.js';   // `B3000`
import { DOORS, whenLine } from './doors.js';   // `B3020`

const API_MS = 15000;
const WATCH_MS = 20000;

const _SVG = (d) => `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const ICONS = {
  plus: _SVG('<path d="M12 5v14M5 12h14"/>'),
  search: _SVG('<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>'),
  gear: _SVG('<circle cx="12" cy="12" r="3"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1"/>'),
  expand: _SVG('<path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/>'),
  back: _SVG('<path d="M15 18l-6-6 6-6"/>'),
  close: _SVG('<path d="M6 6l12 12M18 6 6 18"/>'),
  spark: _SVG('<path d="M12 3v4M12 17v4M3 12h4M17 12h4M6.3 6.3l2.5 2.5M15.2 15.2l2.5 2.5M6.3 17.7l2.5-2.5M15.2 8.8l2.5-2.5"/>'),
  stop: _SVG(STOP_GLYPH),   // the one stop square (`icons.js`)
  up: _SVG(chevronGlyph('up')),   // the one chevron (`icons.js`)
  issue: _SVG('<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="1.8"/>'),
  board: _SVG('<rect x="3" y="4" width="5" height="16" rx="1.5"/><rect x="10" y="4" width="5" height="11" rx="1.5"/><rect x="17" y="4" width="4" height="7" rx="1.5"/>'),
  next: _SVG(chevronGlyph('right')),
  plan: _SVG('<path d="M4 6h9M8 12h9M12 18h8"/>'),
  calendar: _SVG('<rect x="3.5" y="5" width="17" height="15" rx="2"/><path d="M3.5 10h17M8 3v4M16 3v4"/>'),
  columns: _SVG('<rect x="3.5" y="4.5" width="5" height="15" rx="1.5"/><rect x="10.5" y="4.5" width="5" height="15" rx="1.5"/><path d="M17.5 4.5h3v15h-3"/>'),
  list: _SVG('<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1.2"/><circle cx="4.5" cy="12" r="1.2"/><circle cx="4.5" cy="18" r="1.2"/>'),
};

const RING_R = 8;
const RING_C = 2 * Math.PI * RING_R;

/** A progress ring: `p` from `BM.progress` (or a step's `{tone, share}`).
 *  Full and green once in Review or Done, a partial arc in the card's state
 *  colour while it moves, a short turning arc when it works with no steps
 *  yet, and a dotted grey ring while it waits to start. Built node by node:
 *  only the view's own icons are ever markup. */
const SVG_NS = 'http://www.w3.org/2000/svg';

function _svg(tag, attrs) {
  const n = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
  return n;
}

function _ring(p, cls = '') {
  const tone = p.tone || 'idle';
  const r = _el('span', `bd-ring is-${tone}${p.dotted ? ' is-dotted' : ''}${p.share == null ? ' is-busy' : ''} ${cls}`.trim());
  r.setAttribute('aria-hidden', 'true');
  const share = p.share == null ? 0.28 : Math.max(0, Math.min(1, Number(p.share) || 0));
  const svg = _svg('svg', { viewBox: '0 0 20 20', width: 18, height: 18 });
  svg.appendChild(_svg('circle', { class: 'bd-ring-track', cx: 10, cy: 10, r: RING_R }));
  if (share > 0) {
    svg.appendChild(_svg('circle', {
      class: 'bd-ring-fill', cx: 10, cy: 10, r: RING_R,
      'stroke-dasharray': `${(share * RING_C).toFixed(2)} ${RING_C.toFixed(2)}`, transform: 'rotate(-90 10 10)',
    }));
  }
  if (share >= 1 && tone === 'done') svg.appendChild(_svg('path', { class: 'bd-ring-tick', d: 'M6.6 10.3l2.3 2.3 4.6-4.9' }));
  r.appendChild(svg);
  return r;
}

function _stored(name, fallback, allowed) {
  try {
    const v = localStorage.getItem(`pantheon.boards.${name}`);
    return allowed.includes(v) ? v : fallback;
  } catch (_e) {
    return fallback;   // storage blocked: the default stands for this visit
  }
}

function _store(name, value) {
  try { localStorage.setItem(`pantheon.boards.${name}`, value); } catch (_e) { /* storage blocked: kept for this visit only */ }
}

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

function _icon(name) {
  const i = _el('span', 'bd-ico');
  i.setAttribute('aria-hidden', 'true');
  i.innerHTML = ICONS[name];   // the view's own markup, never the server's
  return i;
}

function _btn(cls, text, onClick, { icon, label, type = 'button' } = {}) {
  const b = _el('button', `bd-btn ${cls || ''}`.trim());
  b.type = type;
  if (icon) b.appendChild(_icon(icon));
  if (text) b.appendChild(_el('span', 'bd-btn-t', text));
  if (label) { b.setAttribute('aria-label', label); b.title = label; }
  if (onClick) b.addEventListener('click', onClick);
  return b;
}

function _field(labelText, control, cls = '') {
  // A <label> passes every click inside it to its first control, so a row of
  // words and a button (the assignee and its Let go) is a <div>: a click on
  // the name must not press Let go.
  const one = control.matches && control.matches('input, select, textarea');
  const f = _el(one ? 'label' : 'div', `bd-field ${cls}`.trim());
  f.appendChild(_el('span', 'bd-field-l', labelText));
  f.appendChild(control);
  return f;
}

function _input(type, value, attrs = {}) {
  const i = _el(type === 'textarea' ? 'textarea' : 'input', 'bd-input');
  if (type !== 'textarea') i.type = type;
  i.value = value == null ? '' : String(value);
  for (const [k, v] of Object.entries(attrs)) i.setAttribute(k, String(v));
  return i;
}

function _select(options, value) {
  const s = _el('select', 'bd-input bd-select');
  for (const o of options) {
    const [v, words] = Array.isArray(o) ? o : [o, o];
    const opt = _el('option', '', words);
    opt.value = v;
    if (v === value) opt.selected = true;
    s.appendChild(opt);
  }
  return s;
}

const _words = (s) => String(s || '').replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());

export async function api(path, { method = 'GET', body, signal, timeout = API_MS } = {}) {
  const opts = { method, credentials: 'same-origin', headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let giveUp = null;
  if (typeof AbortController === 'function') {
    const stop = new AbortController();
    if (signal) signal.addEventListener('abort', () => stop.abort(), { once: true });
    opts.signal = stop.signal;
    giveUp = setTimeout(() => stop.abort(), timeout);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (err) {
    const gone = signal && signal.aborted;
    throw Object.assign(new Error(err && err.name === 'AbortError' && !gone ? 'Boards took too long to answer.' : 'Boards could not be reached.'), { aborted: !!gone });
  } finally {
    if (giveUp) clearTimeout(giveUp);
  }
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok) {
    const why = data && typeof data.detail === 'string' ? data.detail : `Boards could not do that (${res.status}).`;
    throw Object.assign(new Error(why), { status: res.status });
  }
  return data;
}

/**
 * A board view in `host`. `opts`:
 *  - `board`: the board to open first (id or key); none opens the first one.
 *  - `card`: a card to open in the drawer once the board shows.
 *  - `seat`: 'apollo' or 'page' (which way the switch beside the name goes).
 *  - `onSeat()`: open the other seat (the full page, or back to Apollo).
 *  - `onRoute({board, card})`: the open board and card changed.
 *  - `onGoal(id)`: open an Apollo goal.
 *  - `toast(words)`.
 */
export function createBoardView(host, opts = {}) {
  const toast = opts.toast || (() => {});
  const seat = opts.seat === 'page' ? 'page' : 'apollo';
  const root = _el('section', `bd-view bd-in-${seat}`);
  root.setAttribute('aria-label', 'Board');
  host.appendChild(root);

  let boards = [];
  let view = null;
  let filter = '';
  let show = _stored('show', 'all', BM.SHOWS.map((x) => x[0]));
  let layout = _stored('layout', 'columns', BM.LAYOUTS);
  let openCardId = opts.card || '';
  let pendingSilentCloses = 0;
  let cardRequest = 0;
  let cardRead = null;
  let watchStop = null;
  let fails = 0;
  let reloadTimer = null;
  let drawerStale = false;
  let dragId = '';
  let dragSerial = 0;   // counts drags, so a column reads its card boxes afresh for each one
  let dead = false;
  let lastSig = '';

  // ── the frame ────────────────────────────────────────────────────────────

  const head = _el('header', 'bd-head');
  const ident = _el('div', 'bd-ident');
  const pick = _select([], '');
  pick.classList.add('bd-pick');
  pick.setAttribute('aria-label', 'Board');
  const name = _el('h2', 'bd-name');
  if (seat === 'page') name.tabIndex = -1;
  const key = _el('span', 'bd-key');
  ident.appendChild(_icon('board'));
  ident.appendChild(name);
  ident.appendChild(key);
  ident.appendChild(pick);

  const pilot = _el('div', 'bd-seg');
  pilot.setAttribute('role', 'radiogroup');
  // `B3022`. Auto-start: *Autopilot* is the hosts' window of playbooks run
  // without asking, and one word for both was two things a person could switch
  // on thinking it was the other. The field keeps its name on the wire.
  pilot.setAttribute('aria-label', 'Auto-start');
  if (seat === 'page') pilot.appendChild(_el('span', 'bd-start-label', 'Auto-start'));
  const pilotBtns = BM.AUTOPILOT.map(([v, words, why]) => {
    const b = _btn('bd-seg-b', words, () => setPilot(v), { label: `Auto-start: ${words}. ${why}` });
    b.setAttribute('role', 'radio');
    b.dataset.v = v;
    pilot.appendChild(b);
    return b;
  });

  const find = _el('label', 'bd-find');
  find.appendChild(_icon('search'));
  const findIn = _input('search', '', { placeholder: 'Filter: words, #label, @me, !', 'aria-label': 'Filter cards' });
  find.appendChild(findIn);
  findIn.addEventListener('input', () => { filter = findIn.value; drawLanes(true); });

  const tools = _el('div', 'bd-tools');
  const newCard = _btn('is-primary', 'New card', () => quickAdd(null), { icon: 'plus' });
  const settings = _btn('is-icon', '', () => openSettings(), { icon: 'gear', label: 'Board settings' });
  const issuesBtn = _btn('is-icon', '', () => openIssues(), { icon: 'issue', label: 'Repository issues' });
  const newBoard = _btn('is-icon', '', () => openNewBoard(), { icon: 'plus', label: 'New board' });
  const seatBtn = seat === 'page'
    ? _btn('is-ghost', 'Apollo', () => opts.onSeat && opts.onSeat(), { icon: 'back', label: 'Back to Apollo' })
    : _btn('is-icon', '', () => opts.onSeat && opts.onSeat(), { icon: 'expand', label: 'Open as a page' });
  tools.appendChild(newCard);
  tools.appendChild(newBoard);
  tools.appendChild(issuesBtn);
  tools.appendChild(settings);
  tools.appendChild(seatBtn);
  if (seat === 'page') tools.appendChild(closeButton('Boards'));

  head.appendChild(ident);
  head.appendChild(pilot);
  head.appendChild(find);
  head.appendChild(tools);
  if (seat === 'page') head.appendChild(whenLine(DOORS.track.when, 'bd-when'));

  // All, Suggested or Scheduled, and columns or a list (the owner,
  // 2026-12-10, after Claude Duet's own task list).
  const bar = _el('div', 'bd-bar');
  const showSeg = _el('div', 'bd-seg bd-shows');
  showSeg.setAttribute('role', 'radiogroup');
  showSeg.setAttribute('aria-label', 'Show');
  const showBtns = BM.SHOWS.map(([v, words, why]) => {
    const b = _btn('bd-seg-b', words, () => setShow(v), { label: `Show ${words}. ${why}` });
    b.setAttribute('role', 'radio');
    b.dataset.v = v;
    b.appendChild(_el('span', 'bd-seg-n'));
    showSeg.appendChild(b);
    return b;
  });
  const layoutSeg = _el('div', 'bd-seg bd-layouts');
  layoutSeg.setAttribute('role', 'radiogroup');
  layoutSeg.setAttribute('aria-label', 'Layout');
  const layoutBtns = [['columns', 'Show as columns'], ['list', 'Show as list'], ['plan', 'Plan: epics, sprints and phases'],
    ['calendar', 'Calendar: what falls on which day']].map(([v, words]) => {
    const b = _btn('bd-seg-b is-icon', '', () => setLayout(v), { icon: v, label: words });
    b.setAttribute('role', 'radio');
    b.dataset.v = v;
    layoutSeg.appendChild(b);
    return b;
  });
  bar.appendChild(showSeg);
  bar.appendChild(layoutSeg);

  const lanesEl = _el('div', 'bd-lanes');
  const listEl = _el('div', 'bd-list');
  listEl.setAttribute('role', 'list');
  listEl.hidden = true;
  // `B2712`: the running sprint or phase over the board, the plan, the month.
  const nowEl = _el('div', 'bd-nows');
  const planEl = _el('div', 'bd-plan');
  const calEl = _el('div', 'bd-calendar');
  const panes = { columns: lanesEl, list: listEl, plan: planEl, calendar: calEl };
  for (const n of [nowEl, planEl, calEl]) n.hidden = true;
  const empty = _el('div', 'bd-empty');
  const status = _el('p', 'bd-status');
  status.setAttribute('role', 'status');
  if (seat === 'page') {
    // The list has not answered yet. Keep the page exits and New board,
    // but neither advertise an empty board nor offer actions without a role.
    name.textContent = 'Boards';
    for (const el of [empty, lanesEl, bar, pilot, find, pick, newCard, issuesBtn, settings]) el.hidden = true;
  }
  root.appendChild(head);
  root.appendChild(bar);
  root.appendChild(nowEl);
  root.appendChild(lanesEl);
  root.appendChild(listEl);
  root.appendChild(planEl);
  root.appendChild(calEl);
  root.appendChild(empty);
  root.appendChild(status);

  const drawer = _el('dialog', 'bd-drawer');
  drawer.setAttribute('aria-label', 'Card');
  const dialog = _el('dialog', 'bd-dialog');
  if (seat === 'page') dialog.classList.add('bd-page-dialog');
  document.body.appendChild(drawer);
  document.body.appendChild(dialog);
  drawer.addEventListener('close', () => {
    if (dead) return;
    if (pendingSilentCloses) { pendingSilentCloses--; return; }
    if (openCardId) { openCardId = ''; cardRequest++; cardRead = null; _route(); }
  });
  drawer.addEventListener('click', (e) => { if (e.target === drawer) drawer.close(); });
  drawer.addEventListener('focusout', () => {
    setTimeout(() => {
      if (drawerStale && !drawer.contains(document.activeElement)) { drawerStale = false; drawCard(); }
    }, 0);
  });
  pick.addEventListener('change', () => { if (pick.value) load(pick.value); });

  const role = () => (view && view.role) || 'viewer';
  const editor = () => BM.may(role(), 'editor');

  const me = () => (view && view.owner && view.role === 'owner' ? view.owner : '');
  const plan = createPlan({
    el: _el, btn: _btn, icon: _icon, field: _field, input: _input, select: _select, svg: _svg, ring: _ring, words: _words, api, toast,
    fail: _fail, view: () => view, editor, filter: () => filter, openCard,
    keep: (c) => BM.matches(c, filter, me()) && BM.shows(c, _shown(), view),
    dialog: _dialog,
    closeDialog: () => dialog.close(),
    // A change made in the plan is drawn even over a line still in focus.
    changed: async () => { await reload(); if (view) drawLanes(true); },
    redrawCard: () => drawCard(),
    showPlan: () => setLayout('plan'),
  });
  /** What the board shows now: Running only means something where sprints or
   *  phases do, so a board without them shows All. */
  const _shown = () => (show === 'stage' && !PM.running(view) ? 'all' : show);

  function _route() {
    if (opts.onRoute) opts.onRoute({ board: view ? view.id : '', card: openCardId });
  }

  function _fail(err) {
    if (dead || (err && err.aborted)) return;
    toast((err && err.message) || 'Boards could not do that.');
  }

  // ── reading ──────────────────────────────────────────────────────────────

  async function readBoards() {
    const got = await api('/api/boards');
    boards = (got && got.boards) || [];
    pick.replaceChildren();
    for (const b of boards) {
      const line = BM.boardLine(b);
      const o = _el('option', '', `${line.key} · ${line.name}${line.needs ? ` (${line.needs})` : ''}`);
      o.value = b.id;
      pick.appendChild(o);
    }
    return boards;
  }

  /** Open a board (id or key); none opens the first. */
  async function load(which, { follow = true, reopenCard = true } = {}) {
    status.textContent = seat === 'page' && !view ? 'Loading boards…' : '';
    try {
      if (!boards.length) await readBoards();
    } catch (err) {
      status.textContent = err.message;
      return;
    }
    const want = which || (view && view.id) || '';
    const hit = boards.find((b) => b.id === want || b.key === String(want).toUpperCase());
    const id = (hit && hit.id) || (!want && boards[0] && boards[0].id) || want;
    if (!id) { drawNone(); return; }
    let got;
    try {
      got = await api(`/api/boards/${encodeURIComponent(id)}`);
    } catch (err) {
      if (err.status === 404 || err.status === 403) {
        // A board that went (or was never shared): the first one left, or none.
        if (want) toast(err.message);
        view = null;
        await readBoards().catch(() => {});
        if (boards[0] && boards[0].id !== id) return load(boards[0].id, { follow, reopenCard });
        drawNone();
        return;
      }
      status.textContent = err.message;
      return;
    }
    if (dead) return;
    if (seat === 'page') status.textContent = '';
    const switched = !view || view.id !== got.id;
    view = got;
    lastSig = '';
    if (switched) { if (follow) _route(); watch(); }
    drawHead();
    drawLanes();
    // A page following an incoming address opens that address's card itself.
    if (openCardId && follow && reopenCard) openCard(openCardId, { quiet: true });
    return view;
  }

  async function reload() {
    if (!view || dead) return;
    try {
      const got = await api(`/api/boards/${encodeURIComponent(view.id)}`);
      if (dead || !view || got.id !== view.id) return;
      view = got;
      drawHead();
      if (!dragId && !plan.dragging()) drawLanes();
    } catch (err) {
      if (err.status === 404 || err.status === 403) { view = null; boards = []; load(''); }
    }
  }

  function soon() {
    clearTimeout(reloadTimer);
    reloadTimer = setTimeout(() => { reload(); readBoards().catch(() => {}); }, 120);
  }

  // ── the live feed ────────────────────────────────────────────────────────

  function watch() {
    if (watchStop) watchStop.abort();
    if (!view || typeof AbortController !== 'function') return;
    const stop = new AbortController();
    watchStop = stop;
    const id = view.id;
    let since = Number(view.seq) || 0;
    fails = 0;
    const turn = async () => {
      if (stop.signal.aborted || dead) return;
      let result = 'quiet';
      try {
        const got = await api(`/api/boards/${encodeURIComponent(id)}/watch?since=${since}&wait_ms=${WATCH_MS}`,
          { signal: stop.signal, timeout: WATCH_MS + 10000 });
        if (stop.signal.aborted) return;
        fails = 0;
        const evs = (got && got.events) || [];
        if (evs.length) {
          result = 'news';
          since = Math.max(since, ...evs.map((e) => Number(e.seq) || 0));
          soon();
          // The sidebar's Boards counts read again (`boardsSidebar.js`).
          document.dispatchEvent(new CustomEvent('pantheon:boards-changed', { detail: { board: id } }));
          if (BM.touches(evs, openCardId)) {
            if (drawer.contains(document.activeElement)) drawerStale = true;
            else openCard(openCardId, { quiet: true });
          }
        } else if (got && Number(got.seq) > since) {
          since = Number(got.seq);
        }
      } catch (err) {
        if (stop.signal.aborted) return;
        result = 'failed';
        fails += 1;
        if (err.status === 404 || err.status === 403) return;
      }
      setTimeout(turn, BM.nextWait(result, fails));
    };
    turn();
  }

  // ── drawing the board ────────────────────────────────────────────────────

  function drawNone() {
    if (seat === 'page') status.textContent = '';
    view = null;
    lanesEl.replaceChildren();
    lanesEl.hidden = true;
    listEl.replaceChildren();
    listEl.hidden = true;
    for (const n of [nowEl, planEl, calEl]) { n.replaceChildren(); n.hidden = true; }
    bar.hidden = true;
    pilot.hidden = true;
    find.hidden = true;
    newCard.hidden = true;
    if (seat === 'page') {
      // No board to configure or sync. The empty state has the create action.
      newBoard.hidden = true;
      issuesBtn.hidden = true;
    }
    settings.hidden = true;
    pick.hidden = true;
    name.textContent = 'Boards';
    key.textContent = '';
    empty.hidden = false;
    empty.replaceChildren();
    empty.appendChild(_el('h3', 'bd-empty-t', 'No boards yet'));
    empty.appendChild(_el('p', 'bd-empty-p',
      'A board holds the work as cards. Hand a card to Apollo and it becomes a goal with a lead; the card moves as the goal does.'));
    empty.appendChild(_btn('is-primary', 'New board', () => openNewBoard(), { icon: 'plus' }));
    _route();
  }

  function drawHead() {
    if (!view) return;
    empty.hidden = true;
    for (const [k, n] of Object.entries(panes)) n.hidden = k !== layout;
    bar.hidden = false;
    pilot.hidden = false;
    find.hidden = false;
    pick.hidden = boards.length < 2;
    pick.value = view.id;
    name.textContent = view.name;
    key.textContent = view.key;
    newCard.hidden = !editor();
    if (seat === 'page') newBoard.hidden = false;
    settings.hidden = !BM.may(role(), 'admin');
    issuesBtn.hidden = !editor();
    const adm = BM.may(role(), 'admin');
    for (const b of pilotBtns) {
      const on = b.dataset.v === (view.autopilot || 'off');
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
      b.disabled = !adm;
    }
    pilot.dataset.v = view.autopilot || 'off';
  }

  function setShow(v) {
    if (show === v) return;
    show = v;
    _store('show', v);
    drawLanes(true);
  }

  function setLayout(v) {
    if (layout === v) return;
    layout = v;
    _store('layout', v);
    drawLanes(true);
  }

  function drawBar() {
    const n = BM.showCounts(view);
    const run = PM.running(view);
    for (const b of showBtns) {
      if (b.dataset.v === 'stage') {
        // It wears the running one's name; a board with none doesn't show it.
        b.hidden = !run;
        if (run) b.querySelector('.bd-btn-t').textContent = run.name;
      }
      const on = b.dataset.v === _shown();
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
      b.querySelector('.bd-seg-n').textContent = String(n[b.dataset.v] ?? 0);
    }
    for (const b of layoutBtns) {
      const on = b.dataset.v === layout;
      b.classList.toggle('is-on', on);
      b.setAttribute('aria-checked', on ? 'true' : 'false');
    }
    root.dataset.show = show;
    root.dataset.layout = layout;
  }

  function drawLanes(force = false) {
    if (!view) return;
    drawBar();
    for (const [k, n] of Object.entries(panes)) n.hidden = k !== layout;
    const showing = _shown();
    if (layout === 'plan' || layout === 'calendar') {
      const sig = JSON.stringify([layout, showing, filter, view.role, view.stages, view.cards]);
      if (!force && sig === lastSig) return;
      lastSig = sig;
      // Words being typed into a quick-add line outlive a redraw from the feed.
      if (!force && panes[layout].contains(document.activeElement) && document.activeElement.matches('input, textarea')) { lastSig = 'typing'; return; }
      plan.drawNow(nowEl, layout);
      if (layout === 'plan') plan.drawPlan(planEl);
      else plan.drawCalendar(calEl);
      return;
    }
    if (layout === 'list') {
      const rs = BM.rows(view, filter, me(), showing);
      const sig = JSON.stringify(['list', showing, filter, view.role, view.stages, rs.map((r) => [r.card, r.column])]);
      if (!force && sig === lastSig) return;
      lastSig = sig;
      plan.drawNow(nowEl, layout);
      const scroll = listEl.scrollTop;
      listEl.replaceChildren();
      for (const r of rs) listEl.appendChild(drawRow(r));
      if (!rs.length) listEl.appendChild(_el('p', 'bd-list-none', _noneWords()));
      listEl.scrollTop = scroll;
      return;
    }
    const ls = BM.lanes(view, filter, me(), showing);
    const sig = JSON.stringify(['columns', showing, filter, view.role, view.stages, PM.epics(view), ls.map((l) => [l.column, l.count, l.cards])]);
    if (!force && sig === lastSig) return;
    lastSig = sig;
    plan.drawNow(nowEl, layout);
    const scroll = lanesEl.scrollLeft;
    lanesEl.replaceChildren();
    for (const l of ls) lanesEl.appendChild(drawLane(l));
    lanesEl.scrollLeft = scroll;
  }

  function _noneWords() {
    if (filter) return 'Nothing matches.';
    if (show === 'suggested') return 'Nothing suggested. Cards Apollo or an agent put forward show here until someone starts them.';
    if (show === 'scheduled') return "Nothing scheduled. Give a card a due date in its Due field and it shows here, soonest first.";
    return 'No cards yet.';
  }

  /** One row of the list: the ring, the title, how long since it moved (or
   *  when it is due, on Scheduled), and its state in words with the next step. */
  function drawRow(r) {
    const c = r.card;
    const p = r.progress;
    const row = _el('article', `bd-row${c.id === openCardId ? ' is-open' : ''}`);
    row.dataset.cardId = c.id;
    row.dataset.priority = c.priority || 'none';
    row.tabIndex = 0;
    row.setAttribute('role', 'listitem');
    const stepsWords = p.total ? `, ${p.done} of ${p.total} steps done` : '';
    row.setAttribute('aria-label', `${c.ref}: ${c.title}. ${p.words}${stepsWords}`);
    const ring = _ring(p, 'bd-row-ring');
    ring.title = `${p.words}${stepsWords}`;
    row.appendChild(ring);
    const main = _el('div', 'bd-row-main');
    const top = _el('div', 'bd-row-top');
    top.appendChild(_el('span', 'bd-row-t', c.title));
    const due = show === 'scheduled' ? BM.dueWords(c.due) : null;
    const when = due
      ? _el('span', `bd-row-when is-due${due.late ? ' is-late' : ''}`, due.text)
      : _el('span', 'bd-row-when', BM.ago(c.updated_at || c.created_at));
    if (!due && c.updated_at) when.title = new Date(c.updated_at).toLocaleString();
    top.appendChild(when);
    main.appendChild(top);
    const sub = _el('div', 'bd-row-sub');
    sub.appendChild(_el('span', `bd-row-state is-${p.tone}`, p.words));
    if (p.next) {
      sub.appendChild(_el('span', 'bd-row-dot', '·'));
      sub.appendChild(_el('span', 'bd-row-next', p.next));
    }
    main.appendChild(sub);
    row.appendChild(main);
    row.appendChild(_el('span', 'bd-ref bd-row-ref', c.ref));
    row.addEventListener('click', () => openCard(c.id));
    row.addEventListener('keydown', (e) => {
      if (e.target !== row) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openCard(c.id); }
    });
    return row;
  }

  function drawLane(l) {
    const col = l.column;
    const lane = _el('section', `bd-lane${l.over ? ' is-over' : ''}`);
    lane.dataset.kind = col.kind;
    lane.dataset.columnId = col.id;
    lane.setAttribute('aria-label', col.name);
    const h = _el('header', 'bd-lane-h');
    h.appendChild(_el('span', 'bd-lane-lamp'));
    h.appendChild(_el('h3', 'bd-lane-t', col.name));
    const n = _el('span', 'bd-lane-n', col.wip_limit ? `${l.count}/${col.wip_limit}` : String(l.count));
    if (l.over) n.title = `Over its limit of ${col.wip_limit}`;
    h.appendChild(n);
    if (editor() && col.kind !== 'done') {
      h.appendChild(_btn('is-icon bd-lane-add', '', () => quickAdd(col, lane), { icon: 'plus', label: `Add a card to ${col.name}` }));
    }
    lane.appendChild(h);
    if (col.wip_limit) {
      const meter = _el('div', 'bd-wip');
      const fill = _el('span', 'bd-wip-fill');
      fill.style.width = `${Math.min(100, Math.round((l.count / col.wip_limit) * 100))}%`;
      meter.appendChild(fill);
      lane.appendChild(meter);
    }
    const list = _el('div', 'bd-cards');
    list.dataset.columnId = col.id;
    for (const c of l.cards) list.appendChild(drawCardTile(c));
    if (!l.cards.length) list.appendChild(_el('p', 'bd-lane-none', filter || show !== 'all' ? 'Nothing matches.' : (col.kind === 'inbox' ? 'New work lands here.' : 'Empty')));
    if (editor()) wireDrop(list, col, l.cards);
    lane.appendChild(list);
    return lane;
  }

  function drawCardTile(c) {
    const t = _el('article', `bd-card${c.id === openCardId ? ' is-open' : ''}${c.proposal ? ' is-proposed' : ''}`);
    t.dataset.cardId = c.id;
    t.dataset.priority = c.priority || 'none';
    t.tabIndex = 0;
    t.setAttribute('role', 'button');
    t.setAttribute('aria-label', `${c.ref}: ${c.title}`);
    const top = _el('div', 'bd-card-top');
    const pg = BM.progress(c, view);
    const ring = _ring(pg, 'bd-card-ring');
    ring.title = `${pg.words}${pg.total ? `, ${pg.done} of ${pg.total} steps done` : ''}`;
    top.appendChild(ring);
    top.appendChild(_el('span', 'bd-ref', c.ref));
    if (c.kind && c.kind !== 'task') top.appendChild(_el('span', `bd-kind is-${c.kind}`, c.kind));
    if (c.proposal) top.appendChild(_el('span', 'bd-badge', 'Proposed'));
    const pri = c.priority || 'none';
    if (editor()) {
      // One tap raises it a step, Shift lowers it; + and - do the same on a focused card.
      const p = _el('button', `bd-pri is-${pri}`, pri === 'none' ? '' : _words(pri));
      p.type = 'button';
      p.title = pri === 'urgent' ? 'Urgent. Shift-click to lower it.' : `Priority: ${_words(pri)}. Click to raise it, Shift-click to lower it.`;
      p.setAttribute('aria-label', `Priority ${_words(pri)}. Raise it.`);
      p.appendChild(_icon('up'));
      p.addEventListener('click', (e) => { e.stopPropagation(); bumpPriority(c, t, e.shiftKey ? -1 : 1); });
      top.appendChild(p);
    } else if (pri !== 'none') {
      top.appendChild(_el('span', `bd-pri is-${pri} is-still`, _words(pri)));
    }
    t.appendChild(top);
    t.appendChild(_el('h4', 'bd-card-t', c.title));
    const epic = PM.epicOf(c, view);
    if (epic) t.appendChild(plan.chip(epic));   // `B2712`
    if ((c.labels || []).length) {
      const labs = _el('div', 'bd-labels');
      for (const lab of c.labels.slice(0, 4)) labs.appendChild(_el('span', 'bd-label', lab));
      if (c.labels.length > 4) labs.appendChild(_el('span', 'bd-label is-more', `+${c.labels.length - 4}`));
      t.appendChild(labs);
    }
    const foot = _el('div', 'bd-card-foot');
    const lp = BM.lamp(c);
    if (lp) {
      const l = _el('span', `bd-lamp ${lp.cls}`);
      l.appendChild(_el('span', 'bd-lamp-dot'));
      l.appendChild(_el('span', 'bd-lamp-t', lp.words));
      foot.appendChild(l);
    }
    const ck = BM.checklist(c);
    if (ck) {
      const bar = _el('span', 'bd-check');
      bar.title = `${ck.text} done`;
      const track = _el('span', 'bd-check-track');
      const fill = _el('span', 'bd-check-fill');
      fill.style.width = `${Math.round(ck.share * 100)}%`;
      track.appendChild(fill);
      bar.appendChild(track);
      bar.appendChild(_el('span', 'bd-check-t', ck.text));
      foot.appendChild(bar);
    }
    if (c.points !== null && c.points !== undefined) foot.appendChild(plan.points(c));
    const who = BM.holder(c);
    if (who) {
      const m = _el('span', `bd-who${c.goal || c.delegate ? ' is-agent' : ''}`, BM.initials(c.goal ? (c.goal.lead_agent || 'Apollo') : (c.delegate || c.assignee)));
      m.title = who;
      foot.appendChild(m);
    }
    if (foot.childNodes.length) t.appendChild(foot);
    t.addEventListener('click', () => openCard(c.id));
    t.addEventListener('keydown', (e) => {
      if (e.target !== t) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openCard(c.id); return; }
      if (!editor()) return;
      if (e.key === '+' || e.key === '=') { e.preventDefault(); bumpPriority(c, t, 1); }
      else if (e.key === '-' || e.key === '_') { e.preventDefault(); bumpPriority(c, t, -1); }
    });
    if (editor()) {
      t.draggable = true;
      t.addEventListener('dragstart', (e) => {
        dragId = c.id;
        dragSerial += 1;
        t.classList.add('is-dragging');
        root.classList.add('is-dragging');
        try { e.dataTransfer.setData('text/plain', c.id); e.dataTransfer.effectAllowed = 'move'; } catch (_) { /* no data transfer */ }
      });
      t.addEventListener('dragend', () => {
        dragId = '';
        t.classList.remove('is-dragging');
        root.classList.remove('is-dragging');
        for (const m of root.querySelectorAll('.bd-drop')) m.remove();
        for (const z of root.querySelectorAll('.bd-cards.is-target')) z.classList.remove('is-target');
      });
    }
    return t;
  }

  // A drag over a column costs nothing until the slot under the pointer
  // changes. Chrome fires dragover on every mouse move (a gaming mouse sends a
  // thousand a second) and again every 50 ms while the pointer rests, and it
  // waits on the page's answer before the drag moves on. The handler used to
  // move the drop line and read every card's box on each one: a DOM change, a
  // forced layout and a repaint of the glass column, a thousand times a second,
  // while the lamps and rings animate. Now the card midlines are read once
  // when the pointer enters a column, the slot is worked out once a frame, and
  // the drop line moves only when the slot is a different one.
  function wireDrop(list, col, cards) {
    let marker = null;
    let mids = null;       // [card, midline in list content coordinates], read once a drag
    let midsDrag = -1;     // which drag `mids` were read in
    let pointerY = 0;
    let frame = 0;
    const readMids = () => {
      const top = list.scrollTop;
      mids = [];
      for (const n of list.querySelectorAll('.bd-card:not(.is-dragging)')) {
        const r = n.getBoundingClientRect();
        mids.push([n, r.top + r.height / 2 + top]);
      }
      midsDrag = dragSerial;
    };
    const beforeAt = (y) => {
      if (!mids || midsDrag !== dragSerial) readMids();
      const at = y + list.scrollTop;
      for (const [n, mid] of mids) if (at < mid) return n;
      return null;
    };
    const place = () => {
      frame = 0;
      if (!dragId) return;
      if (!list.classList.contains('is-target')) list.classList.add('is-target');
      if (!marker) marker = _el('div', 'bd-drop');
      const at = beforeAt(pointerY);
      if (marker.parentNode === list && marker.nextElementSibling === at) return;   // same slot: nothing to redraw
      if (at) list.insertBefore(marker, at);
      else list.appendChild(marker);
    };
    const clear = () => {
      if (frame) { cancelAnimationFrame(frame); frame = 0; }
      list.classList.remove('is-target');
      if (marker) { marker.remove(); marker = null; }
      mids = null;
    };
    list.addEventListener('dragover', (e) => {
      if (!dragId) return;
      e.preventDefault();
      pointerY = e.clientY;
      if (!frame) frame = requestAnimationFrame(place);
    });
    list.addEventListener('dragleave', (e) => {
      if (e.relatedTarget && list.contains(e.relatedTarget)) return;
      clear();
    });
    list.addEventListener('drop', async (e) => {
      e.preventDefault();
      const id = dragId || (e.dataTransfer && e.dataTransfer.getData('text/plain'));
      const at = id ? beforeAt(e.clientY) : null;
      clear();
      if (!id) return;
      const tile = root.querySelector(`.bd-card[data-card-id="${CSS.escape(id)}"]`);
      if (tile) { if (at) list.insertBefore(tile, at); else list.appendChild(tile); }
      const place = BM.dropPlace(cards, id, at ? at.dataset.cardId : '');
      dragId = '';
      await move(id, col.id, place);
    });
  }

  async function move(cardId, columnId, place = {}) {
    try {
      await api(`/api/boards/cards/${encodeURIComponent(cardId)}/move`, { method: 'POST', body: { column: columnId, ...place } });
    } catch (err) {
      _fail(err);
    }
    lastSig = '';
    await reload();
    if (openCardId === cardId) openCard(cardId, { quiet: true });
  }

  async function setPilot(v) {
    if (!view || view.autopilot === v) return;
    try {
      view = await api(`/api/boards/${encodeURIComponent(view.id)}`, { method: 'PATCH', body: { autopilot: v } });
      drawHead();
      toast(v === 'auto' ? 'Auto-start is on: Apollo hands Ready cards to goals.' : v === 'suggest' ? 'Apollo will propose a lead for each card.' : 'Auto-start is off.');
    } catch (err) { _fail(err); }
  }

  // ── adding ───────────────────────────────────────────────────────────────

  function quickAdd(col, laneEl) {
    if (!view || !editor()) return;
    if (!col && layout !== 'columns') setLayout('columns');   // New card adds into a column, so show them
    const target = col || (view.columns || []).find((c) => c.kind === 'backlog') || (view.columns || [])[0];
    const lane = laneEl || lanesEl.querySelector(`.bd-lane[data-column-id="${CSS.escape(target.id)}"]`);
    if (!lane) return;
    const had = lane.querySelector('.bd-quick');
    if (had) { had.querySelector('textarea').focus(); return; }
    const form = _el('form', 'bd-quick');
    const t = _input('textarea', '', { rows: 2, maxlength: 160, placeholder: 'What needs doing?', 'aria-label': 'New card title' });
    const acts = _el('div', 'bd-acts');
    acts.appendChild(_btn('is-primary is-small', 'Add', null, { type: 'submit' }));
    acts.appendChild(_btn('is-ghost is-small', 'Cancel', () => form.remove()));
    form.appendChild(t);
    form.appendChild(acts);
    lane.querySelector('.bd-cards').prepend(form);
    t.focus();
    t.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
      if (e.key === 'Escape') form.remove();
    });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const title = t.value.trim();
      if (!title) { t.focus(); return; }
      t.disabled = true;
      try {
        const got = await api(`/api/boards/${encodeURIComponent(view.id)}/cards`, { method: 'POST', body: { title, column: target.id } });
        if (got && got.possible_duplicate) toast(`Filed. It looks like ${got.possible_duplicate.ref}: ${got.possible_duplicate.title}`);
        form.remove();
        lastSig = '';
        await reload();
      } catch (err) {
        t.disabled = false;
        _fail(err);
      }
    });
  }

  // ── the card's drawer ────────────────────────────────────────────────────

  let card = null;

  async function openCard(id, { quiet = false, follow = true, join = false } = {}) {
    if (!id) return;
    // A canonical route echo waits for the constructor's read, rather than
    // repainting the same drawer when a second answer arrives after typing.
    if (join && cardRead?.id === id && !cardRead.settled) return joinCard(id, cardRead);
    const mine = ++cardRequest;
    const pending = { id, mine, promise: null, settled: false };
    cardRead = pending;
    pending.promise = (async () => {
      try { return await readCard(id, { quiet, follow }, mine); }
      finally { pending.settled = true; }
    })();
    return join ? joinCard(id, pending) : pending.promise;
  }

  async function joinCard(id, pending) {
    for (;;) {
      const result = await pending.promise;
      if (cardRead === pending) return pending.mine === cardRequest ? result : undefined;
      // A quiet refresh may replace the constructor's read before it settles.
      // Follow that read's actual outcome, even if it has already completed.
      if (cardRead?.id !== id) return;
      pending = cardRead;
    }
  }

  async function readCard(id, { quiet, follow }, mine) {
    openCardId = id;
    let got;
    try {
      got = await api(`/api/boards/cards/${encodeURIComponent(id)}`);
    } catch (err) {
      if (dead || mine !== cardRequest || openCardId !== id) return;
      if (!quiet) _fail(err);
      if (err.status === 404 || err.status === 403) closeCard({ follow: false });
      return;
    }
    if (dead || openCardId !== id || mine !== cardRequest) return;
    card = got;
    if (view && card.board && card.board.id !== view.id) {
      if (!await load(card.board.id, { follow, reopenCard: false })) return;
      if (dead || openCardId !== id || mine !== cardRequest) return;
    }
    drawCard();
    if (!drawer.open) { try { drawer.showModal(); } catch (_) { drawer.setAttribute('open', ''); } }
    for (const n of root.querySelectorAll('.bd-card.is-open')) n.classList.remove('is-open');
    const tile = root.querySelector(`.bd-card[data-card-id="${CSS.escape(id)}"]`);
    if (tile) tile.classList.add('is-open');
    if (!quiet && follow) _route();
    return card;
  }

  /** Pending intent is not a loaded drawer; settled cards need no redraw. */
  function cardReady(id) {
    return !!id && !dead && drawer.open && openCardId === id && !!card && !!view
      && card.board?.id === view.id && (card.id === id || card.ref === id);
  }

  /** A board-only address leaves no earlier card presented over that board. */
  function closeCard({ follow = true } = {}) {
    openCardId = '';
    cardRequest++;
    cardRead = null;
    if (drawer.open) { pendingSilentCloses++; drawer.close(); }
    if (follow) _route();
  }

  /** Raise or lower a card's priority from its tile: the edge lights at
   *  once, and the board is redrawn from what the server kept. */
  async function bumpPriority(c, tile, step) {
    const to = BM.bump(c.priority, step);
    if (to === (c.priority || 'none')) return;
    tile.dataset.priority = to;
    try {
      await api(`/api/boards/cards/${encodeURIComponent(c.id)}`, { method: 'PATCH', body: { priority: to } });
      if (card && card.id === c.id) card.priority = to;
    } catch (err) {
      tile.dataset.priority = c.priority || 'none';
      _fail(err);
    }
    lastSig = '';
    reload();
    const again = root.querySelector(`.bd-card[data-card-id="${CSS.escape(c.id)}"]`);
    if (again && document.activeElement === document.body) again.focus();
  }

  async function patch(fields) {
    if (!card) return false;
    try {
      card = await api(`/api/boards/cards/${encodeURIComponent(card.id)}`, { method: 'PATCH', body: fields });
      lastSig = '';
      reload();
      return true;
    } catch (err) {
      _fail(err);
      return false;
    }
  }

  /** A press that asks the server to do something with the open card; the
   *  button says it is busy, and a second press sends nothing. */
  async function act(url, body, busyBtn, words) {
    if (!card) return null;
    if (busyBtn) { busyBtn.disabled = true; busyBtn.dataset.words = busyBtn.textContent; busyBtn.querySelector('.bd-btn-t').textContent = words; }
    try {
      const got = await api(url, { method: 'POST', body: body || {} });
      card = got;
      lastSig = '';
      reload();
      drawCard();
      return got;
    } catch (err) {
      _fail(err);
      if (busyBtn && busyBtn.isConnected) { busyBtn.disabled = false; busyBtn.querySelector('.bd-btn-t').textContent = busyBtn.dataset.words; }
      return null;
    }
  }

  function drawCard() {
    if (!card) return;
    const c = card;
    const can = BM.may((c.board && c.board.role) || role(), 'editor');
    drawer.replaceChildren();
    drawer.dataset.priority = c.priority || 'none';

    const top = _el('header', 'bd-dr-head');
    const crumbs = _el('div', 'bd-dr-crumbs');
    crumbs.appendChild(_el('span', 'bd-ref', c.ref));
    if (c.board) crumbs.appendChild(_el('span', 'bd-dr-board', c.board.name));
    const fromIssue = c.source === 'issue' && /^https:\/\//.test(c.source_ref || '');
    if (fromIssue) {
      // The issue it came from: the forge owns its title and description.
      const a = _el('a', 'bd-dr-issue');
      a.href = c.source_ref;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.appendChild(_icon('issue'));
      a.appendChild(_el('span', '', 'Issue #' + (String(c.source_ref).match(/(\d+)\/?$/) || ['', ''])[1]));
      a.title = 'Open the issue this card came from';
      crumbs.appendChild(a);
    }
    top.appendChild(crumbs);
    top.appendChild(_btn('is-icon', '', () => drawer.close(), { icon: 'close', label: 'Close' }));
    drawer.appendChild(top);

    const title = _input('textarea', c.title, { rows: 1, maxlength: 160, 'aria-label': 'Title' });
    title.classList.add('bd-dr-title');
    title.readOnly = !can || fromIssue;
    title.addEventListener('change', () => { const v = title.value.trim(); if (v && v !== c.title) patch({ title: v }); });
    title.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); title.blur(); } });
    drawer.appendChild(title);

    // The facts, side by side.
    const facts = _el('div', 'bd-dr-facts');
    const colSel = _select((view ? view.columns : []).map((x) => [x.id, x.name]), c.column_id);
    colSel.disabled = !can;
    colSel.addEventListener('change', () => move(c.id, colSel.value, {}));
    if (!c.epic) facts.appendChild(_field('Column', colSel));   // an epic isn't in one (`B2712`)
    const pri = _select(BM.PRIORITIES.map((p) => [p, _words(p)]), c.priority || 'none');
    pri.disabled = !can;
    pri.addEventListener('change', () => patch({ priority: pri.value }));
    facts.appendChild(_field('Priority', pri));
    const kind = _select(BM.KINDS.map((k) => [k, _words(k)]), c.kind || 'task');
    kind.disabled = !can;
    kind.addEventListener('change', async () => {
      // An epic's drawer is another one, so it is drawn again.
      if (!(await patch({ kind: kind.value }))) { kind.value = c.kind || 'task'; return; }
      if ([kind.value, c.kind].some((k) => k === 'epic' || k === 'story')) { await openCard(c.id, { quiet: true }); }
    });
    facts.appendChild(_field('Kind', kind));
    const due = _input('date', c.due ? String(c.due).slice(0, 10) : '', { 'aria-label': 'Due' });
    due.disabled = !can;
    due.addEventListener('change', () => patch({ due: due.value || null }));
    facts.appendChild(_field('Due', due));
    if (!c.epic) for (const f of plan.cardFields(c, can, patch)) facts.appendChild(f);   // `B2712`
    const labels = _input('text', (c.labels || []).join(', '), { placeholder: 'ui, api', maxlength: 400 });
    labels.disabled = !can;
    labels.addEventListener('change', () => patch({ labels: labels.value.split(',').map((s) => s.trim()).filter(Boolean) }));
    facts.appendChild(_field('Labels', labels, 'is-wide'));
    const own = _el('div', 'bd-own');
    if (can && !c.goal && (c.assignable || []).length) {
      // `B2556`: a card is handed to someone the board is shared with.
      const names = c.assignable.slice();
      if (c.assignee && !names.includes(c.assignee)) names.unshift(c.assignee);
      const who = _select([['', 'No one'], ...names.map((n) => [n, n])], c.assignee || '');
      who.setAttribute('aria-label', 'Assignee');
      who.addEventListener('change', () => patch({ assignee: who.value || null }));
      own.appendChild(who);
    } else {
      own.appendChild(_el('span', 'bd-own-t', c.assignee ? c.assignee : 'No one has it yet'));
    }
    if (can && !c.goal) {
      const mine = !!c.assignee;
      const b = _btn('is-ghost is-small', mine ? 'Let go' : 'Take it', async () => {
        const got = await act(mine ? `/api/boards/cards/${encodeURIComponent(c.id)}/release` : `/api/boards/cards/${encodeURIComponent(c.id)}/claim`, {}, b, mine ? 'Letting go…' : 'Taking…');
        if (got) toast(mine ? 'Let go.' : 'It is yours.');
      });
      own.appendChild(b);
    }
    facts.appendChild(_field('Assignee', own, 'is-wide'));
    // `B2556`: watchers hear of the card's comments and who it is handed to.
    const watching = _el('div', 'bd-own');
    const n = Number(c.watchers || 0);
    watching.appendChild(_el('span', 'bd-own-t', n ? `${n} watching` : 'No one is watching'));
    const wb = _btn('is-ghost is-small', c.watching ? 'Stop watching' : 'Watch', async () => {
      const got = await act(`/api/boards/cards/${encodeURIComponent(c.id)}/watch`, { on: !c.watching }, wb, c.watching ? 'Stopping…' : 'Watching…');
      if (got) toast(c.watching ? 'You will not hear about it any more.' : 'You will hear about its comments.');
    });
    wb.setAttribute('aria-pressed', c.watching ? 'true' : 'false');
    watching.appendChild(wb);
    facts.appendChild(_field('Watchers', watching, 'is-wide'));
    drawer.appendChild(facts);

    if (c.shut) drawer.appendChild(_el('p', 'bd-shut', c.shut));   // its phase hasn't opened (`B2712`)
    if (c.epic) drawer.appendChild(plan.drawEpic(c, can));
    // An epic's goal plans it, so its panel shows only once there is one.
    if (!c.epic || (c.goal && c.goal.state !== 'done')) drawer.appendChild(drawGoal(c, can));

    const body = _input('textarea', c.body || '', { rows: 5, maxlength: 20000, placeholder: can ? 'Describe the work' : '' });
    body.readOnly = !can || fromIssue;
    body.addEventListener('change', () => { if (body.value !== (c.body || '')) patch({ body: body.value }); });
    const described = _sec('Description', body);
    if (fromIssue) described.appendChild(_el('p', 'bd-hint', 'From the issue, in its author\'s words. Edit the issue to change it; the rest of the card is the board\'s.'));
    drawer.appendChild(described);
    if (can && !fromIssue && c.kind === 'story' && !c.body) drawer.appendChild(plan.storyHelp(c, patch));   // `B2712`

    drawer.appendChild(drawChecklist(c, can));

    if (c.plan || c.notes || c.branch || c.pr_url) {
      const work = _el('div', 'bd-work');
      if (c.plan) work.appendChild(_pre('Plan', c.plan));
      if (c.notes) work.appendChild(_pre('Notes', c.notes));
      if (c.branch) work.appendChild(_kv('Branch', c.branch));
      if (c.pr_url) work.appendChild(_kv('Pull request', c.pr_url));
      drawer.appendChild(_sec('The work so far', work));
    }

    if (c.qa) drawer.appendChild(_sec('QA', drawQA(c, can)));

    if ((c.links || []).length || (c.sub_cards || []).length || can) {
      const rel = _el('div', 'bd-rel');
      for (const l of c.links || []) rel.appendChild(_relRow(_words(l.kind), l));
      if (c.parent) rel.appendChild(_relRow(c.parent.kind === 'epic' ? 'Epic' : 'Part of', { card_id: c.parent.id, ref: c.parent.ref, title: c.parent.title }));
      if (!c.epic) for (const s of c.sub_cards || []) rel.appendChild(_relRow('Sub-card', { card_id: s.id, ref: s.ref, title: s.title }));
      if (can) rel.appendChild(drawLinkForm(c));
      drawer.appendChild(_sec('Linked', rel));
    }

    drawer.appendChild(drawComments(c, BM.may((c.board && c.board.role) || role(), 'commenter')));   // `B2556`
    const activity = _el('ol', 'bd-activity');
    drawer.appendChild(_sec('Activity', activity));
    readActivity(c.id, activity);
  }

  // QA by eye (src/boards/qa.py): what Pantheon found about the model that
  // built the card, the builder's hand-off, and the tester's card.
  function drawQA(c, can) {
    const q = c.qa;
    const box = _el('div', 'bd-qa');
    box.appendChild(_el('p', `bd-qa-limits ${q.sees === true ? 'is-sees' : 'is-blind'}`, q.words || ''));
    if (q.qa_card) box.appendChild(_relRow('Tested in', { card_id: q.qa_card.id, ref: q.qa_card.ref, title: q.qa_card.title }));
    // What has to unload before the tester's model loads, from the shared
    // model loader (`model_swap`), so a machine short on memory isn't a surprise.
    if (q.room) box.appendChild(_el('p', 'bd-qa-room', q.room));
    if (q.handoff) {
      const d = _el('details', 'bd-qa-doc');
      d.appendChild(_el('summary', '', 'The builder\'s hand-off'));
      d.appendChild(_el('p', 'bd-pre-t', q.handoff));
      box.appendChild(d);
    }
    if (can && q.can_hand) {
      const hand = _btn('is-primary is-small', 'Hand QA to a model that can see', async () => {
        const got = await act(`/api/boards/cards/${encodeURIComponent(c.id)}/qa`, {}, hand, 'Handing on…');
        if (got) toast(got.why || 'Filed a QA card for a model that can see.');
      }, { icon: 'spark' });
      box.appendChild(hand);
    }
    return box;
  }

  function _sec(title, content) {
    const s = _el('section', 'bd-dr-sec');
    s.appendChild(_el('h5', 'bd-dr-sec-t', title));
    s.appendChild(content);
    return s;
  }

  function _pre(label, text) {
    const d = _el('div', 'bd-pre');
    d.appendChild(_el('span', 'bd-field-l', label));
    d.appendChild(_el('p', 'bd-pre-t', text));
    return d;
  }

  function _kv(k, v) {
    const d = _el('p', 'bd-kv');
    d.appendChild(_el('span', 'bd-field-l', k));
    d.appendChild(_el('code', 'bd-kv-v', v));
    return d;
  }

  function _relRow(kindWords, l) {
    const r = _btn('bd-rel-row', '', () => openCard(l.card_id));
    r.appendChild(_el('span', 'bd-rel-k', kindWords));
    r.appendChild(_el('span', 'bd-ref', l.ref));
    r.appendChild(_el('span', 'bd-rel-t', l.title));
    return r;
  }

  function drawLinkForm(c) {
    const f = _el('form', 'bd-link-f');
    const kind = _select([['blocks', 'Blocks'], ['relates', 'Relates to'], ['duplicates', 'Duplicates']], 'relates');
    kind.setAttribute('aria-label', 'How they are linked');
    const other = _input('text', '', { maxlength: 40, placeholder: `${(view && view.key) || 'KEY'}-12`, 'aria-label': 'The other card' });
    const add = _btn('is-ghost is-small', 'Link', null, { type: 'submit' });
    f.appendChild(kind);
    f.appendChild(other);
    f.appendChild(add);
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      const ref = other.value.trim().toUpperCase();
      if (!ref) { other.focus(); return; }
      const got = await act(`/api/boards/cards/${encodeURIComponent(c.id)}/links`, { other: ref, kind: kind.value }, add, 'Linking…');
      if (got) { await openCard(c.id, { quiet: true }); }
    });
    return f;
  }

  function drawGoal(c, can) {
    const g = c.goal;
    const box = _el('section', `bd-goal${g ? ` is-${g.state}` : ''}`);
    if (!g) {
      if (!can || c.column === 'done') { box.hidden = true; return box; }
      const p = c.proposal;
      const head = _el('div', 'bd-goal-h');
      head.appendChild(_icon('spark'));
      head.appendChild(_el('h5', 'bd-goal-t', p ? 'Apollo proposes' : 'Hand it to Apollo'));
      box.appendChild(head);
      if (p) {
        if (p.lead_agent || (p.lead && p.lead.name)) box.appendChild(_el('p', 'bd-goal-p', `Lead: ${p.lead_agent || p.lead.name}`));
        if (p.model) box.appendChild(_el('p', 'bd-goal-p', `On: ${String(p.model).split('/').pop()}`));
        if (p.why) box.appendChild(_el('p', 'bd-goal-p', p.why));
        if (p.plan) box.appendChild(_el('p', 'bd-goal-plan', p.plan));
      } else {
        box.appendChild(_el('p', 'bd-goal-p', 'Apollo makes it a goal, picks a lead and starts. The card follows the goal across the board.'));
      }
      // A lead by name (a saved agent) is optional: without one Apollo writes a
      // temporary lead for this goal alone.
      const lead = _input('text', p ? (p.lead_agent || '') : '', { maxlength: 120, placeholder: 'Apollo picks one', 'aria-label': 'Lead agent (optional)' });
      box.appendChild(_field('Lead (optional)', lead));
      const acts = _el('div', 'bd-acts');
      const go = _btn('is-primary', p ? 'Start it' : 'Hand to Apollo', async () => {
        const who = lead.value.trim();
        const body = who ? { lead_agent: who } : (p ? { lead_agent: p.lead_agent || null, lead: p.lead || null } : {});
        const got = await act(`/api/boards/cards/${encodeURIComponent(c.id)}/delegate`, body, go, 'Starting…');
        if (got) toast(got.started === false ? (got.why || 'Made a goal, but it has not started.') : 'On it. The card moves as the goal does.');
      }, { icon: 'spark' });
      acts.appendChild(go);
      if (!p) {
        // On a Suggest board a person can leave the lead for later: the card
        // shows as Proposed until someone presses Start.
        const later = _btn('is-ghost', 'Propose for later', async () => {
          const who = lead.value.trim();
          const got = await act(`/api/boards/cards/${encodeURIComponent(c.id)}/propose`, { lead_agent: who || null, why: 'Proposed from the board.' }, later, 'Saving…');
          if (got) toast('Proposed. Press Start it when you are ready.');
        });
        acts.appendChild(later);
      }
      box.appendChild(acts);
      return box;
    }
    const head = _el('div', 'bd-goal-h');
    const lp = BM.lamp(c);
    const lamp = _el('span', `bd-lamp ${lp ? lp.cls : ''}`);
    lamp.appendChild(_el('span', 'bd-lamp-dot'));
    lamp.appendChild(_el('span', 'bd-lamp-t', g.state_words || _words(g.state)));
    head.appendChild(lamp);
    head.appendChild(_el('span', 'bd-goal-lead', g.lead_agent ? `Led by ${g.lead_agent}` : 'Apollo goal'));
    if (g.tokens || g.spent_tokens) head.appendChild(_el('span', 'bd-goal-spend', `${Number(g.spent_tokens || g.tokens).toLocaleString()} tokens`));
    box.appendChild(head);
    if (g.sealed) {
      box.appendChild(_el('p', 'bd-goal-p', 'This goal is sealed; only its owner sees inside it.'));
    } else {
      if (g.question && g.state === 'needs_you') {
        const q = _el('div', 'bd-ask');
        q.appendChild(_el('p', 'bd-ask-q', g.question));
        if (can) {
          const f = _el('form', 'bd-ask-f');
          const a = _input('textarea', '', { rows: 2, maxlength: 8000, placeholder: 'Your answer', 'aria-label': 'Your answer', 'data-unsent': '' });
          const send = _btn('is-primary is-small', 'Answer', null, { type: 'submit' });
          f.appendChild(a);
          f.appendChild(send);
          f.addEventListener('submit', async (e) => {
            e.preventDefault();
            const words = a.value.trim();
            if (!words) { a.focus(); return; }
            const got = await act(`/api/boards/cards/${encodeURIComponent(c.id)}/answer`, { answer: words }, send, 'Sending…');
            if (!got) return;
            toast(got.handed && got.handed.gone ? got.handed.line : 'Answered. The lead picks it up from here.');
            // `B3011`: the card is drawn again by now, with its question if it kept it.
            passbackAfter(drawer.querySelector('.bd-ask-f') || drawer.querySelector('.bd-goal-h'), got.handed);
          });
          q.appendChild(f);
        }
        box.appendChild(q);
      } else if (g.next_step) {
        box.appendChild(_el('p', 'bd-goal-p', g.next_step));
      }
      if (g.outcome) box.appendChild(_el('p', 'bd-goal-out', g.outcome));
      if ((g.steps || []).length) {
        // Each step wears its own ring, and the finished run before the first
        // open step folds into one line that opens it again.
        const fold = BM.foldSteps(g.steps);
        const tone = BM.progress(c, view).tone;
        const ol = _el('ol', 'bd-steps');
        const stepLi = (s) => {
          const li = _el('li', `bd-step${s.done ? ' is-done' : ''}${s.current ? ' is-current' : ''}`);
          li.appendChild(_ring(s.done ? { tone: 'review', share: 1 }
            : (s.current ? { tone: tone === 'idle' ? 'working' : tone, share: null } : { tone: 'idle', share: 0, dotted: true }), 'bd-step-ring'));
          li.appendChild(_el('span', 'bd-step-t', s.text));
          return li;
        };
        if (fold.earlier) {
          const more = _el('li', 'bd-step bd-step-more');
          const open = _btn('is-ghost is-small bd-step-more-b', `${fold.earlier} earlier step${fold.earlier === 1 ? '' : 's'}`, () => {
            const done = g.steps.slice(0, fold.earlier).map((s) => stepLi({ ...s, current: false }));
            more.replaceWith(...done);
          }, { label: `Show ${fold.earlier} earlier steps` });
          open.setAttribute('aria-expanded', 'false');
          more.appendChild(open);
          ol.appendChild(more);
        }
        for (const s of fold.shown) ol.appendChild(stepLi(s));
        box.appendChild(ol);
      }
    }
    const acts = _el('div', 'bd-acts');
    if (opts.onGoal) acts.appendChild(_btn('is-ghost is-small', 'Open in Apollo', () => { drawer.close(); opts.onGoal(g.id); }));
    if (can && g.state !== 'done') {
      const stop = _btn('is-danger is-small', 'Stop', async () => {
        const got = await act(`/api/boards/cards/${encodeURIComponent(c.id)}/stop`, {}, stop, 'Stopping…');
        if (got) toast('Stopped.');
      }, { icon: 'stop' });
      acts.appendChild(stop);
    }
    if (acts.childNodes.length) box.appendChild(acts);
    return box;
  }

  function drawChecklist(c, can) {
    const list = _el('ul', 'bd-acc');
    const items = c.acceptance || [];
    items.forEach((a, i) => {
      const li = _el('li', a.done ? 'is-done' : '');
      const box = _el('input', 'bd-tick');
      box.type = 'checkbox';
      box.checked = !!a.done;
      box.disabled = !can;
      box.setAttribute('aria-label', a.text);
      box.addEventListener('change', () => {
        const next = items.map((x, j) => ({ text: x.text, done: j === i ? box.checked : !!x.done }));
        patch({ acceptance: next, acceptance_was: items }).then(() => drawCard());
      });
      li.appendChild(box);
      li.appendChild(_el('span', 'bd-acc-t', a.text));
      list.appendChild(li);
    });
    const wrap = _el('div', 'bd-acc-wrap');
    wrap.appendChild(list);
    if (can) {
      const f = _el('form', 'bd-acc-add');
      const t = _input('text', '', { maxlength: 300, placeholder: 'Add what "done" means', 'aria-label': 'Add a checklist line' });
      f.appendChild(t);
      f.appendChild(_btn('is-ghost is-small', 'Add', null, { type: 'submit' }));
      f.addEventListener('submit', (e) => {
        e.preventDefault();
        const line = t.value.trim();
        if (!line) return;
        patch({ acceptance: [...items.map((x) => ({ text: x.text, done: !!x.done })), { text: line, done: false }], acceptance_was: items }).then(() => drawCard());
      });
      wrap.appendChild(f);
    }
    const ck = BM.checklist(c);
    return _sec(ck ? `Done when (${ck.text})` : 'Done when', wrap);
  }

  function drawComments(c, can) {
    const wrap = _el('div', 'bd-comments');
    for (const m of c.comments || []) {
      const row = _el('div', `bd-comment${/^(agent:|goal:|apollo$)/.test(m.author || '') ? ' is-agent' : ''}`);
      const h = _el('div', 'bd-comment-h');
      h.appendChild(_el('span', 'bd-who', BM.initials(m.author)));
      h.appendChild(_el('span', 'bd-comment-a', m.author));
      h.appendChild(_el('time', 'bd-comment-at', m.at ? new Date(m.at).toLocaleString() : ''));
      row.appendChild(h);
      row.appendChild(_el('p', 'bd-comment-b', m.body));
      wrap.appendChild(row);
    }
    if (!(c.comments || []).length) wrap.appendChild(_el('p', 'bd-lane-none', 'No comments yet.'));
    if (can) {
      const f = _el('form', 'bd-comment-f');
      const t = _input('textarea', '', { rows: 2, maxlength: 8000, placeholder: 'Comment, or tell the lead something. @name tells a person', 'aria-label': 'Comment', 'data-unsent': '' });
      const send = _btn('is-small', 'Comment', null, { type: 'submit' });
      f.appendChild(t);
      f.appendChild(send);
      offerMentions(t);   // `B2555`: "@name" tells someone who can open the card
      f.addEventListener('submit', async (e) => {
        e.preventDefault();
        const body = t.value.trim();
        if (!body) return;
        send.disabled = true;
        try {
          await api(`/api/boards/cards/${encodeURIComponent(c.id)}/comments`, { method: 'POST', body: { body } });
          t.value = '';
          await openCard(c.id, { quiet: true });
        } catch (err) { _fail(err); send.disabled = false; }
      });
      wrap.appendChild(f);
    }
    return _sec('Comments', wrap);
  }

  async function readActivity(id, list) {
    if (!view) return;
    try {
      const got = await api(`/api/boards/${encodeURIComponent(view.id)}/events?card=${encodeURIComponent(id)}`);
      const evs = ((got && got.events) || []).slice(-30).reverse();
      list.replaceChildren();
      for (const e of evs) {
        const li = _el('li', 'bd-act');
        li.appendChild(_el('span', 'bd-act-a', e.actor || 'Pantheon'));
        li.appendChild(_el('span', 'bd-act-k', _words(e.kind)));
        if (e.data && e.data.column) li.appendChild(_el('span', 'bd-act-d', `→ ${_words(e.data.column)}`));
        li.appendChild(_el('time', 'bd-act-at', e.at ? new Date(e.at).toLocaleString() : ''));
        list.appendChild(li);
      }
      if (!evs.length) list.appendChild(_el('li', 'bd-lane-none', 'Nothing yet.'));
    } catch (_) { /* the drawer is whole without it */ }
  }

  // ── dialogs: a new board, the board's settings ──────────────────────────

  function _dialog(titleText, build, onSave, saveWords = 'Save') {
    dialog.replaceChildren();
    if (seat === 'page') dialog.setAttribute('aria-label', titleText);
    const f = _el('form', 'bd-dlg');
    f.method = 'dialog';
    const h = _el('header', 'bd-dlg-h');
    h.appendChild(_el('h3', 'bd-dlg-t', titleText));
    h.appendChild(_btn('is-icon', '', () => dialog.close(), { icon: 'close', label: 'Close' }));
    f.appendChild(h);
    const body = _el('div', 'bd-dlg-b');
    build(body);
    f.appendChild(body);
    const feedback = seat === 'page' ? _el('p', 'bd-form-error') : null;
    if (feedback) {
      feedback.setAttribute('role', 'alert');
      f.appendChild(feedback);
    }
    const acts = _el('div', 'bd-acts bd-dlg-acts');
    const submitText = busy => typeof saveWords === 'function' ? saveWords(busy) : busy ? 'Saving…' : saveWords;
    const save = _btn('is-primary', submitText(false), null, { type: 'submit' });
    acts.appendChild(_btn('is-ghost', 'Cancel', () => dialog.close()));
    acts.appendChild(save);
    f.appendChild(acts);
    f.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (save.disabled) return;
      save.disabled = true;
      if (feedback) {
        feedback.textContent = '';
        f.setAttribute('aria-busy', 'true');
        save.querySelector('.bd-btn-t').textContent = submitText(true);
      }
      try {
        const saved = await onSave();
        if (saved && (!feedback || dialog.contains(f))) {
          dialog.close();
          // The empty-state opener disappears when the first board is created.
          if (feedback && document.activeElement === document.body) name.focus({ preventScroll: true });
        }
      } catch (err) {
        if (feedback && dialog.open && dialog.contains(f) && !dead && !err?.aborted) {
          feedback.textContent = err?.message || 'Boards could not do that.';
        } else _fail(err);
      } finally {
        if (feedback) {
          f.removeAttribute('aria-busy');
          save.querySelector('.bd-btn-t').textContent = submitText(false);
        }
        save.disabled = false;
      }
    });
    dialog.appendChild(f);
    try { dialog.showModal(); } catch (_) { dialog.setAttribute('open', ''); }
  }

  function _pilotPicker(value) {
    const sel = _select(BM.AUTOPILOT.map(([v, w, why]) => [v, `${w}: ${why}`]), value || 'suggest');
    return sel;
  }

  function openNewBoard() {
    let nm; let k; let proj; let ap; let way; let fields;
    let created = null;
    const action = busy => {
      if (created) return busy ? 'Opening…' : 'Open board';
      return busy ? 'Saving…' : 'Create board';
    };
    _dialog('New board', (b) => {
      fields = b;
      nm = _input('text', '', { maxlength: 80, placeholder: 'Pantheon', required: 'required' });
      k = _input('text', '', { maxlength: 6, placeholder: 'PAN', 'aria-describedby': 'bd-key-hint' });
      proj = _input('text', '', { maxlength: 400, placeholder: '/workspace/pantheon (optional)' });
      ap = seat === 'page' ? _select(BM.AUTOPILOT, 'suggest') : _pilotPicker('suggest');
      b.appendChild(_field('Name', nm));
      const kf = _field('Key', k);
      const hint = _el('span', 'bd-hint', 'Cards are numbered with it: PAN-12.');
      if (seat === 'page') hint.id = 'bd-key-hint';
      kf.appendChild(hint);
      b.appendChild(kf);
      way = plan.wayPicker('flow', 14);   // `B2712`
      b.appendChild(way.node);
      b.appendChild(_field('Project folder', proj));
      const start = _field('Auto-start', ap);
      if (seat === 'page') {
        // The native select truncates the consequence on a narrow screen.
        // Keep the choice short and show its full explanation beneath.
        const why = _el('span', 'bd-hint');
        why.id = 'bd-start-hint';
        why.setAttribute('role', 'status');
        ap.setAttribute('aria-describedby', why.id);
        const explain = () => { why.textContent = BM.AUTOPILOT.find(([v]) => v === ap.value)?.[2] || ''; };
        ap.addEventListener('change', explain);
        explain();
        start.appendChild(why);
      }
      b.appendChild(start);
      setTimeout(() => nm.focus(), 0);
    }, async () => {
      const got = created || await api('/api/boards', { method: 'POST', body: {
        name: nm.value.trim(), key: k.value.trim() || null, project_path: proj.value.trim() || null, autopilot: ap.value,
        method: way.method(), sprint_days: way.method() === 'agile' ? way.days() : null,
      } });
      boards = [];
      if (seat === 'page') {
        // A successful POST already created the board. A failed list or
        // detail read can only retry opening that same board.
        created = got;
        if (dead) return false;
        const shown = await load(got.id);
        if (dead) return false;
        if (shown?.id !== got.id) {
          fields.replaceChildren(_el('p', 'bd-hint', got.name + ' was created.'));
          throw new Error('Could not open the board. Try opening it again.');
        }
      } else {
        await readBoards();
        view = null;
        await load(got.id);
      }
      toast(`${got.name} is ready. New work lands in its Inbox.`);
      return true;
    }, seat === 'page' ? action : 'Make it');
  }

  async function openSettings() {
    if (!view) return;
    const v = view;
    const owner = v.role === 'owner';
    // `B2556`: the groups the owner is in, to share with or spend the budget of.
    let myGroups = [];
    if (owner) {
      try { myGroups = ((await api('/api/groups')).groups || []).filter((g) => !g.archived); } catch (_) { myGroups = []; }
    }
    let nm; let proj; let guide; let budget; let spends; let way; let newColKind; let newColName; const colRows = []; const memberRows = [];
    _dialog('Board settings', (b) => {
      nm = _input('text', v.name, { maxlength: 80 });
      proj = _input('text', v.project_path || '', { maxlength: 400, placeholder: 'Where its code lives (optional)' });
      guide = _input('textarea', v.guidance || '', { rows: 4, maxlength: 12000, placeholder: 'What Apollo should know when it sorts and hands out this board\'s cards' });
      budget = _input('number', v.budget_tokens || '', { min: 0, step: 1000, placeholder: 'No cap' });
      b.appendChild(_field('Name', nm));
      way = plan.wayPicker(PM.methodOf(v), v.sprint_days);   // `B2712`
      b.appendChild(way.node);
      b.appendChild(_field('Project folder', proj));
      b.appendChild(_field('Guidance for Apollo', guide));
      const bf = _field('Token budget per goal', budget);
      bf.appendChild(_el('span', 'bd-hint', 'Paid models only. Local models have no cap.'));
      b.appendChild(bf);
      if (owner && (myGroups.length || v.group)) {
        const opts = [['', 'No group'], ...myGroups.map((g) => [g.id, g.name])];
        if (v.group && !opts.some(([id]) => id === v.group.id)) opts.push([v.group.id, v.group.name]);
        spends = _select(opts, v.group ? v.group.id : '');
        const gf = _field('Spend a group\'s budget', spends);
        gf.appendChild(_el('span', 'bd-hint', v.group && !v.group.spending
          ? 'You are no longer in this group, so the board spends only its own budget.'
          : 'Every goal on the board counts against the group\'s monthly budget, logged to the person it ran for. Paid models only.'));
        b.appendChild(gf);
      }

      const cols = _el('fieldset', 'bd-set-cols');
      cols.appendChild(_el('legend', 'bd-field-l', 'Columns'));
      for (const c of v.columns || []) {
        const row = _el('div', 'bd-set-row');
        const n = _input('text', c.name, { maxlength: 40, 'aria-label': 'Column name' });
        const w = _input('number', c.wip_limit || '', { min: 0, max: 999, placeholder: 'No limit', 'aria-label': `${c.name} WIP limit` });
        row.appendChild(_el('span', 'bd-set-kind', _words(c.kind)));
        row.appendChild(n);
        row.appendChild(w);
        colRows.push({ c, n, w });
        cols.appendChild(row);
      }
      const addCol = _el('div', 'bd-set-row bd-set-add');
      newColKind = _select(BM.COLUMN_KINDS.map((k) => [k, _words(k)]), 'review');
      newColKind.setAttribute('aria-label', 'Kind of the new column');
      newColName = _input('text', '', { maxlength: 40, placeholder: 'Add a column', 'aria-label': 'New column name' });
      addCol.appendChild(newColKind);
      addCol.appendChild(newColName);
      cols.appendChild(addCol);
      b.appendChild(cols);

      if (owner) {
        const mem = _el('fieldset', 'bd-set-cols');
        mem.appendChild(_el('legend', 'bd-field-l', 'Shared with'));
        const list = _el('div', 'bd-set-mem');
        const addRow = (m = { name: '', role: 'editor' }) => {
          const row = _el('div', 'bd-set-row');
          let n;
          if (m.group !== undefined) {
            // `B2556`: a whole group, one of the owner's.
            const opts = myGroups.map((g) => [g.id, g.name]);
            if (m.group && !opts.some(([id]) => id === m.group)) opts.unshift([m.group, m.name || 'A group']);
            n = _select(opts, m.group || (opts[0] ? opts[0][0] : ''));
            n.setAttribute('aria-label', 'Group');
          } else {
            n = _input('text', m.name, { maxlength: 120, placeholder: 'Name or account', 'aria-label': 'Account name', autocomplete: 'off' });
            offerPeople(n);   // `B2552`
          }
          const r = _select(BM.ROLES.map((x) => [x, _words(x)]), m.role);
          const x = _btn('is-icon', '', () => { row.remove(); memberRows.splice(memberRows.indexOf(entry), 1); }, { icon: 'close', label: 'Remove' });
          const entry = { n, r, group: m.group !== undefined };
          row.appendChild(n); row.appendChild(r); row.appendChild(x);
          memberRows.push(entry);
          list.appendChild(row);
        };
        for (const m of v.members || []) addRow(m);
        mem.appendChild(list);
        mem.appendChild(_btn('is-ghost is-small', 'Add a person', () => addRow(), { icon: 'plus' }));
        if (myGroups.length) mem.appendChild(_btn('is-ghost is-small', 'Add a group', () => addRow({ group: '', role: 'viewer' }), { icon: 'plus' }));
        b.appendChild(mem);
      }
    }, async () => {
      const fields = {};
      if (nm.value.trim() && nm.value.trim() !== v.name) fields.name = nm.value.trim();
      if ((proj.value.trim() || null) !== (v.project_path || null)) fields.project_path = proj.value.trim() || null;
      if (guide.value !== (v.guidance || '')) fields.guidance = guide.value;
      const bt = budget.value === '' ? null : Number(budget.value);
      if (bt !== (v.budget_tokens || null)) fields.budget_tokens = bt;
      if (way.method() !== PM.methodOf(v)) fields.method = way.method();
      if (way.method() === 'agile' && way.days() !== v.sprint_days) fields.sprint_days = way.days();
      if (owner) {
        const one = (m) => (m.group ? { group: m.group, role: m.role } : { name: m.name, role: m.role });
        const members = memberRows.map((m) => (m.group ? { group: m.n.value, role: m.r.value } : { name: m.n.value.trim(), role: m.r.value }))
          .filter((m) => m.group || m.name);
        if (JSON.stringify(members) !== JSON.stringify((v.members || []).map(one))) fields.members = members;
        if (spends && (spends.value || null) !== (v.group ? v.group.id : null)) fields.group_id = spends.value || null;
      }
      if (Object.keys(fields).length) {
        view = await api(`/api/boards/${encodeURIComponent(v.id)}`, { method: 'PATCH', body: fields });
      }
      for (const { c, n, w } of colRows) {
        const change = {};
        if (n.value.trim() && n.value.trim() !== c.name) change.name = n.value.trim();
        const wl = w.value === '' || Number(w.value) === 0 ? null : Number(w.value);
        if (wl !== (c.wip_limit || null)) change.wip_limit = wl;
        if (Object.keys(change).length) {
          await api(`/api/boards/${encodeURIComponent(v.id)}/columns/${encodeURIComponent(c.id)}`, { method: 'PATCH', body: change });
        }
      }
      if (newColName.value.trim()) {
        await api(`/api/boards/${encodeURIComponent(v.id)}/columns`, { method: 'POST', body: { name: newColName.value.trim(), kind: newColKind.value } });
      }
      boards = [];
      await readBoards();
      lastSig = '';
      await reload();
      return true;
    });
  }

  // ── the repository's issues ──────────────────────────────────────────────

  async function openIssues() {
    if (!view) return;
    const v = view;
    const adm = BM.may(role(), 'admin');
    let st;
    try {
      st = await api(`/api/boards/${encodeURIComponent(v.id)}/issues`);
    } catch (err) { _fail(err); return; }
    let repoIn = null;
    _dialog('Repository issues', (b) => {
      b.appendChild(_el('p', 'bd-iss-lead', st.linked
        ? `Open issues from ${st.repo_words} on ${st.forge_name} come onto this board as Inbox cards. Their edits and closes follow every 15 minutes.`
        : 'Bring a GitHub or GitLab repository\'s open issues onto this board as Inbox cards. They stay in step every 15 minutes, and nothing is written back.'));
      if (st.linked) {
        const facts = _el('dl', 'bd-iss-facts');
        const fact = (k, val) => { facts.appendChild(_el('dt', '', k)); facts.appendChild(_el('dd', '', val)); };
        fact('Last sync', st.last_sync ? new Date(st.last_sync + (String(st.last_sync).endsWith('Z') ? '' : 'Z')).toLocaleString() : 'Not yet');
        fact('Open issue cards', String(st.cards || 0));
        fact('Read with', `${st.linked_by}'s token, if one is set`);
        b.appendChild(facts);
        if (st.problem) b.appendChild(_el('p', 'bd-iss-problem', st.problem));
      }
      if (adm) {
        repoIn = _input('text', st.linked ? st.repo : '', {
          maxlength: 200,
          placeholder: st.project_path ? 'Empty: the project folder\'s own remote' : 'owner/repo, or its address',
          'aria-label': 'Repository',
        });
        const f = _field('Repository', repoIn);
        f.appendChild(_el('span', 'bd-hint', 'A private repository reads with your token in Settings → Git.'));
        b.appendChild(f);
        if (st.linked) {
          const stop = _btn('is-ghost is-small', 'Stop syncing', async () => {
            stop.disabled = true;
            try {
              const got = await api(`/api/boards/${encodeURIComponent(v.id)}/issues`, { method: 'DELETE' });
              toast(got.said || 'Stopped syncing.');
              dialog.close();
            } catch (err) { _fail(err); } finally { stop.disabled = false; }
          });
          b.appendChild(stop);
        }
      } else if (!st.linked) {
        b.appendChild(_el('p', 'bd-hint', 'The board\'s owner or an admin links its repository.'));
      }
      b.appendChild(_el('p', 'bd-hint', 'An imported card\'s title and description follow its issue. Its column, priority, labels and everything else are the board\'s.'));
    }, async () => {
      const body = {};
      const want = repoIn ? repoIn.value.trim() : '';
      if (want && !(st.linked && want === st.repo)) body.repo = want;
      const got = await api(`/api/boards/${encodeURIComponent(v.id)}/issues`, { method: 'POST', body, timeout: 90000 });
      toast(got.said || 'Synced.');
      lastSig = '';
      await reload();
      return true;
    }, st.linked ? 'Sync now' : 'Link and sync');
  }

  // ── the view's handle ────────────────────────────────────────────────────

  function destroy() {
    dead = true;
    clearTimeout(reloadTimer);
    if (watchStop) watchStop.abort();
    if (drawer.open) drawer.close();
    if (dialog.open) dialog.close();
    drawer.remove();
    dialog.remove();
    root.remove();
  }

  load(opts.board || '');

  return {
    root,
    load,
    openCard,
    cardReady,
    closeCard,
    reload,
    newBoard: openNewBoard,
    destroy,
    boardId: () => (view ? view.id : ''),
    cardId: () => openCardId,
  };
}

export default { createBoardView, api };
