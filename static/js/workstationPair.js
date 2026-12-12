// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/workstationPair.js — `B2570`. The pair view of a workstation, and
// the banner while anyone else looks at it.
//
// Team collaboration plan, phase 10: "No shared desktops in v1. Add a pair
// view: the owner invites a group member to watch, and can hand control for a
// session. Admin watching gets an audit row and a visible banner." Two parts:
//
// * **The banner**, on every page of a signed-in person: who is looking at
//   their workstation screen now, by name — an admin, or a guest they let in
//   (`GET /api/workstation/watchers`). Read while the page is visible, every
//   `BANNER_MS`; a refusal (signed out, no workstation) stops it until the
//   page is shown again.
// * **The pair panel**, in the screen window (`workstationScreen.js`): invite
//   someone in a group with you, hand them the mouse and keyboard or take
//   them back, end it; and the invitations to you, to join or decline.
//   `/api/workstation/pair` (`routes/workstation_routes.py`); the rules are
//   the server's (`src/workstation_pairs.py`). Built with DOM calls: names
//   come from people.

import { topPortalZ } from './toolWindowZOrder.js';

export const BANNER_MS = 15000;
const BANNER_ID = 'ws-watched-banner';

async function _call(method, url, body) {
  const res = await fetch(url, {
    method,
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = j.detail;
    const err = new Error(typeof d === 'string' ? d : `That didn't work (${res.status}).`);
    err.status = res.status;
    throw err;
  }
  return j;
}

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function _button(label, onClick, tone) {
  const b = _el('button', 'memory-toolbar-btn wsp-btn', label);
  b.type = 'button';
  if (tone) b.dataset.tone = tone;
  b.addEventListener('click', (e) => { e.preventDefault(); onClick(); });
  return b;
}

// ── the banner ───────────────────────────────────────────────────────────────

/** The banner's sentence for who is looking, or '' for nobody. */
export function bannerSentence(watchers) {
  const list = Array.isArray(watchers) ? watchers : [];
  const admins = list.filter(w => w && w.kind === 'admin').map(w => w.display_name || w.username);
  const guests = list.filter(w => w && w.kind === 'pair').map(w => w.display_name || w.username);
  const parts = [];
  if (admins.length === 1) parts.push(`An admin, ${admins[0]}, is watching your workstation screen.`);
  else if (admins.length) parts.push(`Admins ${admins.join(', ')} are watching your workstation screen.`);
  if (guests.length) {
    parts.push(`${guests.join(', ')} ${guests.length === 1 ? 'is' : 'are'} watching your workstation screen at your invitation.`);
  }
  return parts.join(' ');
}

let _bannerTimer = null;
let _bannerStopped = false;

function _drawBanner(sentence) {
  let node = document.getElementById(BANNER_ID);
  if (!sentence) {
    if (node) node.hidden = true;
    return;
  }
  if (!node) {
    node = _el('div', 'ws-watched-banner');
    node.id = BANNER_ID;
    node.setAttribute('role', 'status');
    node.setAttribute('aria-live', 'polite');
    document.body.appendChild(node);
  }
  if (node.textContent !== sentence) node.textContent = sentence;
  // Above every open tool window, read from the live stack (#4720).
  node.style.zIndex = String(topPortalZ());
  node.hidden = false;
}

export async function readWatchers() {
  if (_bannerStopped || document.hidden) return;
  try {
    const j = await _call('GET', '/api/workstation/watchers');
    _drawBanner(bannerSentence(j.watchers));
  } catch (e) {
    if (e && (e.status === 401 || e.status === 403 || e.status === 404)) _bannerStopped = true;
  }
}

function _bannerLoop() {
  if (_bannerTimer) clearTimeout(_bannerTimer);
  _bannerTimer = null;
  if (_bannerStopped || document.hidden) return;
  readWatchers().finally(() => {
    if (!_bannerStopped && !document.hidden) _bannerTimer = setTimeout(_bannerLoop, BANNER_MS);
  });
}

if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) { _bannerStopped = false; _bannerLoop(); }
  });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _bannerLoop);
  else _bannerLoop();
}

// ── the pairs, read once and shared with the screen window ───────────────────

let _pairs = { mine: [], theirs: [], mates: [] };
const _listeners = new Set();

export function pairs() { return _pairs; }

/** `fn(pairs)` after each read. */
export function onPairs(fn) { _listeners.add(fn); return () => _listeners.delete(fn); }

/** The joined pair that lets me look at `owner`'s screen, or null. */
export function pairWith(owner) {
  const name = String(owner || '').toLowerCase();
  return (_pairs.theirs || []).find(p => p.state === 'joined' && p.owner === name) || null;
}

export async function readPairs() {
  try {
    const j = await _call('GET', '/api/workstation/pair');
    _pairs = { mine: j.mine || [], theirs: j.theirs || [], mates: j.mates || [] };
  } catch (_) {
    _pairs = { mine: [], theirs: [], mates: [] };
  }
  for (const fn of _listeners) { try { fn(_pairs); } catch (_) {} }
  return _pairs;
}

export async function invite(person) {
  await _call('POST', '/api/workstation/pair', { person });
  return readPairs();
}

export async function join(id) {
  const pid = encodeURIComponent(id);
  await _call('POST', `/api/workstation/pair/${pid}/join`);
  return readPairs();
}

export async function decline(id) {
  const pid = encodeURIComponent(id);
  await _call('POST', `/api/workstation/pair/${pid}/decline`);
  return readPairs();
}

export async function handControl(id, control) {
  const pid = encodeURIComponent(id);
  await _call('POST', `/api/workstation/pair/${pid}/control`, { control: !!control });
  return readPairs();
}

export async function endPair(id) {
  const pid = encodeURIComponent(id);
  await _call('DELETE', `/api/workstation/pair/${pid}`);
  return readPairs();
}

// ── the panel in the screen window ───────────────────────────────────────────

/** One line for a pair, as its owner or its guest sees it. */
export function pairLine(p) {
  if (p.mine) {
    const who = p.guest_display || p.guest;
    if (p.state === 'invited') return `${who}: invited, not joined yet`;
    return p.control ? `${who}: watching, with your mouse and keyboard` : `${who}: watching`;
  }
  const who = p.owner_display || p.owner;
  if (p.state === 'invited') return `${who} invites you to watch their screen`;
  return p.control ? `${who}'s screen: you have the mouse and keyboard` : `${who}'s screen: you are watching`;
}

/**
 * Draw the pair panel into `box`; `onWatch(name)` opens a screen the caller
 * joined. Returns a function that redraws it.
 */
export function mountPairPanel(box, onWatch) {
  const say = _el('p', 'wsp-say');
  say.setAttribute('aria-live', 'polite');
  const act = (fn) => async () => {
    say.textContent = '';
    try { await fn(); } catch (e) { say.textContent = e.message || String(e); }
  };
  function draw(p) {
    box.replaceChildren();
    box.appendChild(_el('h3', 'wsp-title', 'Work together'));
    box.appendChild(_el('p', 'wsp-help',
      'Invite someone in a group with you to watch your screen. You can hand them the mouse and keyboard, and take them back, at any time.'));
    const row = _el('div', 'wsp-row');
    const pick = document.createElement('select');
    pick.className = 'wsp-pick';
    pick.setAttribute('aria-label', 'Who to invite to watch your screen');
    const none = document.createElement('option');
    none.value = '';
    none.textContent = (p.mates || []).length ? 'Choose a person' : 'Nobody shares a group with you';
    pick.appendChild(none);
    for (const m of p.mates || []) {
      const o = document.createElement('option');
      o.value = m.username;
      o.textContent = m.display_name || m.username;
      pick.appendChild(o);
    }
    row.appendChild(pick);
    row.appendChild(_button('Invite to watch', act(async () => {
      if (!pick.value) throw new Error('Choose who to invite first.');
      await invite(pick.value);
    })));
    box.appendChild(row);
    for (const pair of [...(p.mine || []), ...(p.theirs || [])]) {
      const line = _el('div', 'wsp-row wsp-pair');
      line.dataset.pair = pair.id;
      line.appendChild(_el('span', 'wsp-line', pairLine(pair)));
      if (pair.mine && pair.state === 'joined') {
        line.appendChild(pair.control
          ? _button('Take control back', act(() => handControl(pair.id, false)))
          : _button('Hand control', act(() => handControl(pair.id, true))));
      }
      if (!pair.mine && pair.state === 'invited') {
        line.appendChild(_button('Join', act(async () => { await join(pair.id); if (onWatch) onWatch(pair.owner); })));
        line.appendChild(_button('Decline', act(() => decline(pair.id))));
      } else if (!pair.mine && pair.state === 'joined' && onWatch) {
        line.appendChild(_button('Watch', act(async () => onWatch(pair.owner))));
      }
      if (pair.mine || pair.state === 'joined') {
        line.appendChild(_button(pair.mine ? 'End' : 'Leave', act(() => endPair(pair.id)), 'danger'));
      }
      box.appendChild(line);
    }
    box.appendChild(say);
  }
  const off = onPairs(draw);
  draw(_pairs);
  readPairs();
  return { redraw: () => readPairs(), unmount: () => { off(); box.replaceChildren(); } };
}
