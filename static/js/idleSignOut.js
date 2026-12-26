// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/idleSignOut.js — `B2740`. Sign out a browser nobody is at.
//
// The server ends a session nobody has touched for the admin's idle limit
// (`core/auth.py`, Settings → Users → Registration). It can't see a person: a
// tab left open keeps asking for the chat list and the running tasks all day.
// So this module is the one place that says *somebody is here*, and it says so
// only for a press, a click, a tap, a scroll or a moved pointer. No poll, no
// stream and no timer ever counts, which is the whole point of it.
//
// At most one request a minute goes out, however many tabs are open: the tabs
// share when somebody was last here and when the server last heard. A minute
// before the limit a notice says so; moving, or its button, keeps the person
// in. At the limit the page goes to the sign-in page. Work already running on
// the server (an agent's run, a workflow) goes on without the page.
//
// The desktop, the phone and the browser window are pages in a frame, where a
// person can work for an hour without this page seeing one press, so the same
// listeners go inside every frame of this origin. A sandboxed preview is not
// reachable, and moving over it to get there is seen here.

const SEEN_KEY = 'pantheon-person-seen';
const TOLD_KEY = 'pantheon-person-told';
/** How often the server is told, and how long before the limit it is said. */
export const TELL_EVERY_MS = 60 * 1000;
export const WARN_MS = 60 * 1000;
const EVENTS = ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart'];

function _stored(key) {
  try { return Number(localStorage.getItem(key)) || 0; } catch (_) { return 0; }
}
function _store(key, value) {
  try { localStorage.setItem(key, String(value)); } catch (_) { /* this tab alone, then */ }
}

/**
 * Start watching. `minutes` is the limit in force (0 for none: the server is
 * still told, so a limit set later starts from the truth). `leave` goes to the
 * sign-in page, `warn(msg, opts)` and `calm()` show and take down the notice.
 */
export function startIdleSignOut({ minutes, leave, warn, calm, now = () => Date.now() }) {
  let limit = Math.max(0, Number(minutes) || 0) * 60 * 1000;
  let seen = now();          // this tab's own latest
  let warned = false;
  let telling = false;
  let left = false;
  let tellTimer = null;
  _store(SEEN_KEY, seen);

  const lastSeen = () => Math.max(seen, _stored(SEEN_KEY));

  async function tell() {
    if (telling || left) return;
    telling = true;
    _store(TOLD_KEY, now());
    try {
      const res = await fetch('/api/auth/activity', { method: 'POST', credentials: 'same-origin' });
      if (res.status === 401) { go(false); return; }
      if (res.ok) {
        const d = await res.json();
        if (typeof d.idle_seconds === 'number') limit = d.idle_seconds * 1000;
      }
    } catch (_) {
      // Not reached. The next press tries again; nobody is sent away for it.
    } finally {
      telling = false;
    }
  }

  /** Tell the server now, or once the minute since the last telling is up, so
   *  the last press of a burst is never lost. */
  function tellSoon() {
    if (tellTimer || left) return;
    const wait = Math.max(0, _stored(TOLD_KEY) + TELL_EVERY_MS - now());
    if (!wait) { tell(); return; }
    tellTimer = setTimeout(() => {
      tellTimer = null;
      if (_stored(TOLD_KEY) < lastSeen()) tell();
    }, wait);
  }

  function here() {
    const t = now();
    if (left) return;
    // Past the limit already: a laptop waking up is not somebody who stayed.
    if (limit && t - lastSeen() >= limit) { go(true); return; }
    if (t - seen >= 1000 || warned) {
      seen = t;
      _store(SEEN_KEY, t);
    }
    if (warned) { warned = false; calm(); }
    tellSoon();
  }

  /** To the sign-in page. `end` closes the session first: the page can reach
   *  the limit moments before the server does. */
  async function go(end) {
    if (left) return;
    left = true;
    clearTimeout(tellTimer);
    if (end) {
      try { await fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' }); } catch (_) { /* the server ends it itself */ }
    }
    leave();
  }

  function look() {
    if (left || !limit) return;
    const idle = now() - lastSeen();
    if (idle >= limit) { go(true); return; }
    if (idle >= limit - Math.min(WARN_MS, limit / 2)) {
      if (!warned) {
        warned = true;
        warn('Nobody has been here for a while, so you will be signed out in a minute.', {
          action: 'Stay signed in', onAction: here, duration: WARN_MS,
        });
      }
    } else if (warned) {
      warned = false;   // another tab saw them
      calm();
    }
  }

  function listen(target) {
    EVENTS.forEach((e) => target.addEventListener(e, here, { capture: true, passive: true }));
  }
  function enter(frame) {
    try {
      const inside = frame.contentWindow;
      if (inside && inside.document) listen(inside);
    } catch (_) { /* another origin, or sandboxed: not ours to look into */ }
  }

  listen(window);
  document.addEventListener('load', (e) => {
    if (e.target && e.target.tagName === 'IFRAME') enter(e.target);
  }, true);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) look(); });
  const timer = setInterval(look, 5000);
  tell();   // opening the page is somebody being here
  return { look, stop() { clearInterval(timer); clearTimeout(tellTimer); } };
}
