// SPDX-License-Identifier: AGPL-3.0-or-later
// Apollo's orb gives a tour of what needs the person (the owner, 2026-12-11:
// "When a user should ask 'What's demanding my attention the most right
// now..' that little orb should pop around the screen showing exactly where
// the user should look for things, and speech bubbles pop up out of the orb
// giving a very quick" summary "of what it is the user should be looking at and
// expecting").
//
// It works like the guided tours (`slashCommands.js:_tourSession`): one stop at
// a time, the place outlined, a card with ← and →, Escape to stop. Here the
// card is a speech bubble that comes out of the orb, its tail on the orb, and
// the orb flies from stop to stop. The stops come from the server
// (`GET /api/apollo/attention`, `src/apollo/attention.py`), most pressing first,
// their words built there from the records, so they read the same on every
// model. A stop is found on the page where the person already looks: Apollo's
// deck (its Needs you and Boards), then the sidebar, then Apollo's pane, which
// opens for what only it shows (a locked space, an offer, an open loop). A row
// that isn't on the page leaves the bubble beside the orb with the same words.
//
// Where the orb and the bubble go is `apolloOrbModel.tourLayout`: beside the
// row, clear of it and its outline, inside the window, the tail on the orb.
// It is worked out again every frame, so the bubble stays on the orb as the
// page scrolls, the pane redraws or the window changes size.
//
// The tour ends on Done, ×, Escape, when the person drags the orb (it stays
// where they put it), when the model points the orb somewhere else, when the
// pane a stop is in is closed, or when Apollo's chat closes.

import * as Orb from './apolloOrb.js';
import * as M from './apolloOrbModel.js';
import { prefersReducedMotion, scrollBehavior } from './motion.js';

const FIND_MS = 2500;        // how long a stop waits for its row to be drawn
const AGAIN_MS = 4000;       // a second ask this soon is the same ask
const ANSWER_MS = 120000;    // Apollo's `show attention` in its answer to their words is that same ask too
const EMPTY_MS = 9000;       // how long "nothing needs you" stays

let _tour = null;            // { stops, i, more, bubble, parts, step, prefer, ended }
let _startedAt = -Infinity;
let _askedAt = -Infinity;

function _now() { return (globalThis.performance && performance.now) ? performance.now() : Date.now(); }
function _vw() { return window.innerWidth || 1024; }
function _vh() { return window.innerHeight || 768; }

export function isTourRunning() { return !!_tour; }

/* ───────────── finding a stop on the page ───────────── */

function _q(sel) {
  try { return document.querySelector(sel); } catch (_) { return null; }
}

function _esc(v) {
  const s = String(v === undefined || v === null ? '' : v);
  return (globalThis.CSS && CSS.escape) ? CSS.escape(s) : s.replace(/["\\]/g, '\\$&');
}

function _rectOf(el) {
  if (!el || !el.getBoundingClientRect) return null;
  const b = el.getBoundingClientRect();
  if (!(b.width > 0 && b.height > 0)) return null;
  return { left: b.left, top: b.top, width: b.width, height: b.height };
}

/** On the page, drawn, and not under another window. */
function _shows(el) {
  if (!el || (el.isConnected === false)) return false;
  if (typeof el.checkVisibility === 'function' && !el.checkVisibility()) return false;
  const r = _rectOf(el);
  if (!r) return false;
  const x = r.left + r.width / 2;
  const y = r.top + Math.min(r.height / 2, 20);
  if (x < 0 || y < 0 || x > _vw() || y > _vh() || typeof document.elementFromPoint !== 'function') return true;
  const hit = document.elementFromPoint(x, y);
  if (!hit) return true;
  if (el === hit || (el.contains && el.contains(hit))) return true;
  // The tour's own bubble and the orb may sit over it for a frame.
  return !!(hit.closest && hit.closest('.apollo-orb, .apollo-orb-bubble'));
}

const PANE = '#apollo-pane-modal';
const DECK = '.apo-deck-needs';

/** Where each kind of stop is drawn, in the order to look. A selector after
 *  `pane` is in Apollo's pane, which is opened for it. */
function _places(anchor) {
  const id = _esc(anchor.id);
  switch (anchor.place) {
    case 'approval':
      return [`${DECK} .apo-need[data-approval-id="${id}"]`, 'pane', `${PANE} .apo-approval[data-approval-id="${id}"]`];
    case 'task':
      return [`${DECK} .apo-need[data-task-id="${id}"]:not([data-approval-id])`, 'pane',
        `${PANE} .apo-need[data-task-id="${id}"]:not([data-approval-id])`];
    case 'board':
      return [`#apollo-control .apo-board-nav[data-board-id="${id}"]`, `#boards-side-list .boards-side-row[data-board="${id}"]`, '#rail-boards'];
    case 'locked_space':
      return ['pane', `${PANE} .apo-need-locked[data-space-id="${id}"]`];
    case 'offer':
      return ['pane', `${PANE} .apo-offer[data-trust-id="${id}"]`];
    case 'loop':
      return ['pane', `${PANE} .apo-loop[data-note-id="${id}"]`];
    default:
      return [];
  }
}

async function _openPane() {
  try {
    const P = await import('./apolloPane.js');
    P.openApolloPaneMain();
    return true;
  } catch (_) { return false; }
}

function _wait(find, ms) {
  return new Promise((resolve) => {
    const start = Date.now();
    const look = () => {
      const el = find();
      if (el || Date.now() - start > ms) return resolve(el || null);
      setTimeout(look, 100);
    };
    look();
  });
}

function _scrollTo(el) {
  try { el.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: scrollBehavior() }); } catch (_) { /* detached */ }
}

/** The selector a stop is pointed at by, found and brought into view, or
 *  null when nothing on the page shows it. */
async function _locate(anchor) {
  const list = _places(anchor);
  let paneNext = false;
  for (const sel of list) {
    if (sel === 'pane') { paneNext = true; continue; }
    if (paneNext) {
      await _openPane();
      const el = await _wait(() => _q(sel), FIND_MS);
      if (el) { _scrollTo(el); return sel; }
      continue;
    }
    const el = _q(sel);
    if (!el) continue;
    _scrollTo(el);
    if (_shows(el)) return sel;
  }
  return null;
}

/* ───────────── the bubble ───────────── */

function _btn(cls, text, label, act) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = cls;
  b.textContent = text;
  if (label) b.setAttribute('aria-label', label);
  b.dataset.act = act;
  return b;
}

function _makeBubble() {
  const el = document.createElement('div');
  el.className = 'apollo-orb-bubble';
  el.setAttribute('role', 'dialog');
  el.setAttribute('aria-modal', 'false');
  const what = document.createElement('p');
  what.className = 'apollo-orb-bubble-what';
  what.setAttribute('aria-live', 'polite');
  const next = document.createElement('p');
  next.className = 'apollo-orb-bubble-next';
  const nav = document.createElement('div');
  nav.className = 'apollo-orb-bubble-nav';
  const back = _btn('apollo-orb-bubble-step', '←', 'Previous', 'back');
  const count = document.createElement('span');
  count.className = 'apollo-orb-bubble-count';
  const fwd = _btn('apollo-orb-bubble-step', '→', 'Next', 'next');
  for (const n of [back, count, fwd]) nav.appendChild(n);
  const x = _btn('apollo-orb-bubble-x', '×', 'End the tour', 'end');
  const tail = document.createElement('span');
  tail.className = 'apollo-orb-bubble-tail';
  tail.setAttribute('aria-hidden', 'true');
  for (const n of [x, what, next, nav, tail]) el.appendChild(n);
  el.addEventListener('click', (ev) => {
    let b = ev.target;
    while (b && b !== el && !(b.dataset && b.dataset.act)) b = b.parentNode;
    if (!b || b === el || !_tour || b.disabled) return;
    if (b.dataset.act === 'back') _go(_tour.i - 1);
    else if (b.dataset.act === 'next') _go(_tour.i + 1);
    else _end('done');
  });
  el.addEventListener('keydown', (ev) => {
    if (!_tour) return;
    if (ev.key === 'ArrowLeft') { ev.preventDefault(); _go(_tour.i - 1); }
    else if (ev.key === 'ArrowRight') { ev.preventDefault(); _go(_tour.i + 1); }
  });
  document.body.appendChild(el);
  return { el, what, next, back, count, fwd, x, tail };
}

/** Fill the bubble for stop `i` (or the one-off line when there are none). */
function _fill(t) {
  const b = t.parts;
  const s = t.stops[t.i];
  const n = t.stops.length;
  b.what.textContent = s.what;
  const last = t.i === n - 1;
  // The tour stops at the most pressing few; the rest are counted, not
  // walked (they are in Apollo's pane and on the boards).
  const more = last && t.more ? ` ${t.more} more ${t.more === 1 ? 'is' : 'are'} waiting too.` : '';
  b.next.textContent = (s.expect || '') + more;
  b.next.hidden = !b.next.textContent;
  b.el.setAttribute('aria-label', n > 1 ? `What needs you, ${M.stopCount(t.i, n)}` : 'What needs you');
  const solo = n === 1;
  b.back.hidden = solo;
  b.count.hidden = solo;
  b.count.textContent = solo ? '' : M.stopCount(t.i, n);
  b.back.disabled = t.i === 0;
  b.fwd.textContent = last ? 'Done' : '→';
  b.fwd.setAttribute('aria-label', last ? 'Done' : 'Next');
  b.fwd.classList.toggle('apollo-orb-bubble-done', last);
}

/** The bubble as laid out: its size (offsetWidth/Height, which a pop's
 *  scale doesn't shrink), its border, and how far from a corner the tail
 *  must stay (the corner's radius, plus half the tail's diagonal so all of
 *  it meets a straight edge). */
function _size(b) {
  const el = b.el;
  let w = el.offsetWidth;
  let h = el.offsetHeight;
  if (!(w > 0 && h > 0)) {
    const r = el.getBoundingClientRect();
    w = r.width;
    h = r.height;
  }
  let radius = 10;
  let border = 1;
  try {
    const cs = getComputedStyle(el);
    radius = parseFloat(cs.borderTopLeftRadius) || 0;
    border = parseFloat(cs.borderTopWidth) || 0;
  } catch (_) { /* no styles: the defaults */ }
  return { w: Math.round(w) || 288, h: Math.round(h) || 120, border, corner: Math.ceil(radius + 9) };
}

/** Put the bubble at `lay.bubble`, its tail on the orb. Its place is
 *  left/top, so the pop (a scale) has `transform` to itself. */
function _draw(t, lay, border) {
  const b = t.parts;
  b.el.style.left = `${lay.bubble.x}px`;
  b.el.style.top = `${lay.bubble.y}px`;
  b.el.dataset.side = lay.bubble.side;
  const css = M.tailCss(lay.bubble.side, lay.bubble.tail, border);
  const tail = b.tail;
  tail.hidden = !css;
  for (const k of ['left', 'right', 'top', 'bottom']) tail.style[k] = (css && css[k] !== undefined) ? css[k] : '';
  tail.dataset.edges = css ? css.edges.join(' ') : '';
  // It grows out of the orb: from where the tail meets it.
  b.el.style.transformOrigin = M.popOrigin(lay.bubble.side, css ? lay.bubble.tail : null);
}

/** Show the bubble, popping out of the orb unless it should keep still. */
function _pop(t) {
  const el = t.parts.el;
  t.shown = true;
  el.classList.toggle('apollo-orb-bubble-still', prefersReducedMotion() || Orb.orbStill());
  el.classList.add('apollo-orb-bubble-in');
}

/* ───────────── walking the stops ───────────── */

/** One frame: where the row is now, so the orb and bubble stay on it. */
function _frame(t, step, { gliding }) {
  if (_tour !== t || t.step !== step) return;
  const el = step.sel ? _q(step.sel) : null;
  if (step.sel && step.pane && !_q(PANE)) { _end('closed'); return; }
  const r = el ? _rectOf(el) : null;
  // The row is between draws (the pane redrawing it) or has gone (handled
  // elsewhere): the orb and bubble stay where they are until it's back.
  if (step.sel && !r && (t.shown || gliding)) return;
  const { w, h, border, corner } = _size(t.parts);
  const lay = M.tourLayout(r, r ? step.home : (Orb.orbAt() || step.home), Orb.SIZE, w, h, _vw(), _vh(),
    { prefer: t.prefer, corner });
  if (gliding) {
    // On its way: the bubble waits, and the orb aims where the row is now.
    if (step.to && (lay.orb.x !== step.to.x || lay.orb.y !== step.to.y)) {
      step.to = lay.orb;
      Orb.glideTo(lay.orb);
    }
    return;
  }
  t.prefer = { orb: lay.orb.side, slot: lay.orb.slot, bubble: lay.bubble.side };
  const at = Orb.orbAt();
  if (at && (at.x !== lay.orb.x || at.y !== lay.orb.y)) Orb.jumpTo(lay.orb);
  _draw(t, lay, border);
  if (!t.shown) _pop(t);
}

async function _go(i) {
  const t = _tour;
  if (!t || i < 0) return;
  if (i >= t.stops.length) { _end('done'); return; }
  t.i = i;
  const stop = t.stops[i];
  t.shown = false;
  t.parts.el.classList.remove('apollo-orb-bubble-in');
  _fill(t);
  const step = { stop, sel: null, pane: false, home: Orb.orbAt(), to: null };
  t.step = step;
  t.prefer = null;
  const sel = stop.anchor ? await _locate(stop.anchor) : null;
  if (_tour !== t || t.step !== step) return;
  step.sel = sel;
  step.pane = !!(sel && sel.startsWith(PANE));
  const el = sel ? _q(sel) : null;
  const r = el ? _rectOf(el) : null;
  const { w, h, corner } = _size(t.parts);
  const lay = M.tourLayout(r, step.home, Orb.SIZE, w, h, _vw(), _vh(), { corner });
  step.to = lay.orb;
  t.stepping = true;
  Orb.point(sel ? () => _rectOf(_q(sel)) : null, '', {
    hold: true,
    to: lay.orb,
    onFrame: (f) => _frame(t, step, f),
    onEnd: (why) => { if (!t.stepping) _end(why); },
  });
  t.stepping = false;
}

function _onKey(ev) {
  if (!_tour || ev.key !== 'Escape') return;
  ev.preventDefault();
  ev.stopPropagation();
  _end('escape');
}

function _end(why) {
  const t = _tour;
  if (!t) return;
  _tour = null;
  if (t.timer) clearTimeout(t.timer);
  document.removeEventListener('keydown', _onKey, true);
  t.parts.el.remove();
  // The orb goes back to where the person keeps it. Not when they have just
  // put it somewhere (moved), it has gone (the chat closed) or the model has
  // pointed it somewhere else (replaced).
  if (why === 'done' || why === 'closed' || why === 'escape') Orb.goHome();
}

/** Start the tour. `why` is 'asked' (the person's own words) or 'model' (a
 *  `show attention` from Apollo). A second start while one runs, or right
 *  after one began, is the same ask and is left alone; so is Apollo's
 *  `show attention` answering the words that already started it, even if
 *  the person has finished the tour by the time the answer comes. */
export async function startAttentionTour({ why = 'asked' } = {}) {
  if (!Orb.isOrbShowing()) return false;
  if (_tour || _now() - _startedAt < AGAIN_MS) return true;
  if (why === 'model' && _now() - _askedAt < ANSWER_MS) { _askedAt = -Infinity; return true; }
  _startedAt = _now();
  if (why === 'asked') _askedAt = _startedAt;
  let space = '';
  let reach = 'here';
  try { space = (await import('./apolloSpaces.js')).spaceParam() || ''; } catch (_) { space = ''; }
  try { reach = (await import('./apolloPane.js')).paneReach() || 'here'; } catch (_) { reach = 'here'; }
  let out = null;
  try {
    const q = new URLSearchParams();
    if (space) q.set('space', space);
    if (reach === 'all') q.set('reach', 'all');
    const qs = q.toString();
    const r = await fetch(qs ? `/api/apollo/attention?${qs}` : '/api/apollo/attention', { credentials: 'same-origin' });
    out = r.ok ? await r.json() : null;
  } catch (_) { out = null; }
  if (!Orb.isOrbShowing() || _tour) return false;
  const stops = (out && Array.isArray(out.stops) ? out.stops : []).filter((s) => s && s.what);
  const parts = _makeBubble();
  const t = { stops, i: 0, more: (out && out.more) || 0, parts, step: null, prefer: null, why, timer: 0,
    shown: false, stepping: false };
  _tour = t;
  document.addEventListener('keydown', _onKey, true);
  if (!stops.length) {
    // Nothing to walk through: one bubble beside the orb where it is.
    t.stops = [out && out.empty ? { what: out.empty.what, expect: out.empty.expect, anchor: null }
      : { what: "I couldn't check what needs you just now.", expect: 'Ask again in a moment.', anchor: null }];
    t.timer = setTimeout(() => { if (_tour === t && !t.parts.el.matches(':hover, :focus-within')) _end('done'); }, EMPTY_MS);
  }
  await _go(0);
  return true;
}
