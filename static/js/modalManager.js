// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * ModalManager — unified open/minimize/close behavior for tool modals.
 *
 * Goals:
 *  - The `_` button MINIMIZES: modal hidden, JS state preserved. A phone swipe-down
 *    is Back, which closes like ✕ (`ui.js` `swipeBack`, `P23-06`).
 *  - The ✕ button CLOSES: tears down via the registered closeFn.
 *  - Sidebar/rail click handler: closed → open, minimized → restore, open → minimize.
 *  - Rail icon shows a "minimized" badge when state is held.
 *
 * Usage from a tool module:
 *
 *   import * as Modals from './modalManager.js?v=20261009census';
 *
 *   // After building the modal element and adding it to the body:
 *   Modals.register('gallery-modal', {
 *     railBtnId: 'tool-gallery-btn',
 *     restoreFn: () => { ...whatever the tool needs to do when un-hiding... },
 *     closeFn:   () => { ...full teardown — remove modal element etc... },
 *   });
 *
 *   // From the sidebar/rail button click handler:
 *   if (!Modals.toggle('gallery-modal')) {
 *     // No registered modal — build and open it fresh.
 *     openGallery();
 *   }
 */

import { previewZoneAt, clearPreview, snapModalToZone } from './tileManager.js';
import { suspendDock, resumeDock, clearRightDock, applyEdgeDock } from './modalSnap.js';
import { prefersReducedMotion } from './motion.js';
import { nextToolWindowZ, toolWindowZ } from './toolWindowZOrder.js';
import { WORKFLOW_GLYPH, iconSvg } from './icons.js';
import backStack from './backStack.js';
import { esc } from './util/escapeHtml.js';

const _state = new Map(); // id -> { restoreFn, closeFn, railBtnId, isMinimized, restoreMinHeight }

const _rememberedDockKey = (id) => `pantheon-modal-remembered-dock-${id}`;
function _rememberDock(id, side) {
  if (!id || !side) return;
  try { localStorage.setItem(_rememberedDockKey(id), side); } catch (_) {}
}
function _forgetDock(id) {
  if (!id) return;
  try { localStorage.removeItem(_rememberedDockKey(id)); } catch (_) {}
}
function _getRememberedDock(id) {
  try {
    const side = localStorage.getItem(_rememberedDockKey(id));
    return (side === 'left' || side === 'right') ? side : null;
  } catch (_) {
    return null;
  }
}
function _applyRememberedDock(id) {
  const side = _getRememberedDock(id);
  if (!side) return;
  const modal = document.getElementById(id);
  if (!modal || modal.classList.contains('hidden') || modal.classList.contains('modal-minimized')) return;
  try { applyEdgeDock(modal, side); } catch (e) { console.warn('apply remembered dock failed', e); }
}

// Monotonic stacking counter so the most-recently-surfaced tool window always
// sits on top. Tool modals otherwise carry fixed CSS z-indexes (base .modal
// = 250, cookbook/theme = 260, …), so restoring one from the dock could leave
// it BEHIND an already-open tool with a higher static z-index. Start above
// those statics and bump on every bring-to-front.
let _modalTopZ = 300;
function _bringToFront(modal) {
  if (!modal) return;
  const z = nextToolWindowZ({
    exclude: modal,
    // `B1068`: the z this window was given. Read from the computed style it
    // answered the value a reduced-motion transition was leaving, and this
    // pushed a window `ui.js` had just raised to 1001 back down to 301.
    current: toolWindowZ(modal),
    floor: _modalTopZ,
  });
  _modalTopZ = Math.max(_modalTopZ, z);
  modal.style.setProperty('z-index', String(z), 'important');
}

function _emitModalOpened(id, modal) {
  if (_kept.has(id)) _forgetKept(id);   // `B1185`: it is on screen now
  try {
    window.dispatchEvent(new CustomEvent('pantheon:modal-opened', {
      detail: { id, modal },
    }));
  } catch (_) {}
}

/** `B721`. Announce that a wired window opened, from the first time it does.
 *  `pantheon:modal-opened` came only from `register()`'s observer, and a window
 *  is registered when it is first minimised — so Settings, which opens by
 *  dropping `.hidden` (`settings/lifecycle.js`, and callers that un-hide it
 *  themselves), opened in silence until somebody had minimised it once, and a
 *  panel inside it showing live state could only poll or be stale. This
 *  observer only announces: no registration, so no dock chip or badge a window
 *  nobody minimised never had. `register()` takes over (and disconnects this)
 *  when the window is registered, so each opening is announced once. */
function _watchOpens(id, modal) {
  if (!modal || modal._mmAutoStackObs || modal._mmOpenWatch) return;
  if (typeof MutationObserver === 'undefined') return;
  const shown = () => !modal.classList.contains('hidden')
      && getComputedStyle(modal).display !== 'none';
  let last = shown();
  const obs = new MutationObserver(() => {
    const vis = shown();
    if (vis && !last) _emitModalOpened(id, modal);
    last = vis;
  });
  obs.observe(modal, { attributes: true, attributeFilter: ['class', 'style'] });
  modal._mmOpenWatch = obs;
}

function _captureRestoreHeight(modal, state) {
  if (!modal || !state) return;
  const content = modal.querySelector('.modal-content');
  if (!content) return;
  if (modal.id === 'email-lib-modal'
      && (modal.classList.contains('modal-left-docked')
          || modal.classList.contains('email-snap-left')
          || document.body.classList.contains('email-doc-split-active'))) {
    delete state.restoreMinHeight;
    return;
  }
  // `P23-06` (NAV-M-18). A window minimised while docked to an edge is as
  // tall as the screen; `resumeDock` gives it that height back on restore.
  // Kept here as well, the full height outlived the dock as an inline
  // `min-height` — closed and reopened, the Brain came back 560×876 at y 12
  // instead of 560×690.
  if (modal.classList.contains('modal-right-docked') || modal.classList.contains('modal-left-docked')) {
    delete state.restoreMinHeight;
    return;
  }
  const rect = content.getBoundingClientRect();
  if (!rect || rect.height < 120) return;
  const maxHeight = Math.max(180, window.innerHeight - 24);
  const minHeight = modal.id === 'email-lib-modal' && window.innerWidth > 768
    ? Math.min(560, maxHeight)
    : 0;
  state.restoreMinHeight = `${Math.round(Math.max(minHeight, Math.min(rect.height, maxHeight)))}px`;
}

function _applyRestoreHeight(modal, state) {
  if (!modal || !state?.restoreMinHeight) return;
  const content = modal.querySelector('.modal-content');
  if (!content) return;
  const maxHeight = Math.max(180, window.innerHeight - 24);
  const requested = parseInt(state.restoreMinHeight, 10);
  const minHeight = modal.id === 'email-lib-modal' && window.innerWidth > 768
    ? Math.min(560, maxHeight)
    : 0;
  const height = Number.isFinite(requested) ? Math.max(minHeight, Math.min(requested, maxHeight)) : null;
  if (height) content.style.minHeight = `${height}px`;
}

function _setBadge(btnIds, on) {
  if (!btnIds) return;
  const ids = Array.isArray(btnIds) ? btnIds : [btnIds];
  for (const id of ids) {
    const btn = document.getElementById(id);
    if (btn) btn.classList.toggle('rail-minimized', on);
  }
}

// ── Bottom dock — visible chip per minimized modal ──

const _LABELS = {
  'cookbook-modal':    { label: 'Forge',  icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/></svg>' },
  'calendar-modal':    { label: 'Calendar',  icon: 'M3 4h18v18H3zM16 2v4M8 2v4M3 10h18' },
  'gallery-modal':     { label: 'Gallery',   icon: 'M3 3h18v18H3zM8.5 8.5l3 3M21 15l-5-5L5 21' },
  'tasks-modal':       { label: 'Tasks',     icon: 'M9 11l3 3L22 4M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11' },
  'doclib-modal':      { label: 'Library',   icon: 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2zM9 7h6M9 11h4' },
  // Full SVG markup (not a single path-d) — the rounded-lobe brain needs
  // three sub-paths, which the dock renderer supports when the icon string
  // contains '<'.
  // `P9-06`. The Skills window — the bolt the Brain's Skills tab has always used.
  'skills-modal':      { label: 'Skills',    icon: 'M13 2 3 14h9l-1 8 10-12h-9l1-8z' },
  'memory-modal':      { label: 'Brain',     icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z"/><path d="M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z"/><path d="M15 13a4.5 4.5 0 0 1-3-4 4.5 4.5 0 0 1-3 4"/></svg>' },
  'notes-panel':       { label: 'Notes',     icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3h10l4 4v14H5z"/><path d="M15 3v5h5"/><path d="M8 17.5 15.5 10l2.5 2.5L10.5 20H8z"/></svg>' },
  'email-lib-modal':   { label: 'Email',     icon: 'M2 4h20v16H2zM22 7l-9.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7' },
  // The Prompt window (characters / inject / group). Syringe = "prompt" icon,
  // matching its title bar. Full SVG markup (multi-path) per the dock renderer.
  'custom-preset-modal': { label: 'Prompt',  icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m18 2 4 4"/><path d="m17 7 3-3"/><path d="M19 9 8.7 19.3c-1 1-2.5 1-3.4 0l-.6-.6c-1-1-1-2.5 0-3.4L15 5"/><path d="m9 11 4 4"/><path d="m5 19-3 3"/><path d="m14 4 6 6"/></svg>' },
  'research-overlay':  { label: 'Deep Research', icon: 'M3 11a8 8 0 1 0 16 0a8 8 0 1 0-16 0M21 21l-4.35-4.35M11 8L11 14M8 11L14 11' },
  'theme-modal':       { label: 'Theme',     icon: 'M12 2a10 10 0 1 0 10 10c0-1-1-2-2-2h-2a2 2 0 0 1 0-4h1a2 2 0 0 0 0-4 10 10 0 0 0-7-2zM7.5 12a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zM12 7.5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zM16.5 12a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z' },
  'compare-model-overlay': { label: 'Compare',  icon: 'M4.5 4h5A1.5 1.5 0 0 1 11 5.5v13A1.5 1.5 0 0 1 9.5 20h-5A1.5 1.5 0 0 1 3 18.5v-13A1.5 1.5 0 0 1 4.5 4ZM15.5 4h5A1.5 1.5 0 0 1 22 5.5v13a1.5 1.5 0 0 1-1.5 1.5h-5a1.5 1.5 0 0 1-1.5-1.5v-13A1.5 1.5 0 0 1 15.5 4ZM10 8h4M10 16h4' },
  'settings-modal':    { label: 'Settings',  icon: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.6 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.6a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9c.4.4.62.94.6 1.51V11a2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z' },
  'ge-shortcuts-modal':{ label: 'Shortcuts', icon: 'M2 6h20v12H2zM6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10' },
  // Virtual id — the doc editor pane isn't a modal, but it minimizes to a
  // chip via the same dock infrastructure.
  'doc-panel':         { label: 'Document', icon: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M16 13H8M16 17H8M10 9H8' },
  // `P20-05`. The workstation's screen — the same monitor the Settings panel
  // and the tool card's *workstation* label draw.
  'workstation-screen-modal': { label: 'Workstation screen', icon: 'M4 3h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2zM8 21h8M12 17v4' },
  // `P22-02`. The Workbench — the workflow glyph from the shared table, the
  // same picture as its two doors and ⋮ → Workflow on a task card.
  'workbench-modal':   { label: 'Workbench', icon: iconSvg(WORKFLOW_GLYPH, { outline: true }) },
  // `P25-06`. The agent browser — a globe, the doors' glyph (`browserWindow.js`).
  'agent-browser-modal': { label: 'Agent browser', icon: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zM2 12h20M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z' },
  // `B1751`. The phone — a handset, the door's glyph (`phoneWindow.js`).
  'phone-modal':         { label: 'Phone', icon: 'M8 2h8a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zM11 18h2' },
  // Apollo's pane — a sun, the pane's own glyph (`apolloPane.js`).
  'apollo-pane-modal':   { label: 'Apollo', icon: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2.5v2.5M12 19v2.5M2.5 12H5M19 12h2.5' },
  'design-modal':        { label: 'Design', icon: 'M12 2a10 10 0 0 0 0 20c.9 0 1.6-.7 1.6-1.6 0-.4-.2-.8-.4-1.1-.3-.3-.4-.7-.4-1.1 0-.9.7-1.6 1.6-1.6H16a6 6 0 0 0 6-6c0-5-4.5-8.6-10-8.6z' },
  // `P24-12`. The Agents hall — its glyph is the doors' (`agents/agentsWindow.js:AGENT_ICON`).
  'agents-modal':      { label: 'Agents', icon: 'M7 8h10a3 3 0 0 1 3 3v6a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-6a3 3 0 0 1 3-3zM12 4v4M9 13h.01M15 13h.01M9.5 16.5h5' },
};

// ── `P9-11` — background work, on the dock, whether or not its window is open ──
//
// **The row names five jobs and says all five are invisible. Re-measured
// 2026-09-19: two of the five already had an indicator, and each had built its
// own.** `cookbookRunning.js:_showCookbookNotif` writes live text onto the
// Forge's sidebar button (`#cookbook-bg-status`, `"downloading 62%"`) plus a
// dot and a rail highlight; `research/panel.js:_syncResearchRail` writes a
// pulsing `R2` onto the research button, under a comment that says
// *"panel-independent so it works with the modal closed"*. So the honest
// version of the row is not *nothing reports* — it is **three report nothing
// and the two that do wrote two separate implementations of it** (`Law 14`).
//
// The three with nothing were the skills audit (drawn into `#skills-audit-panel`
// inside the Brain, while `_auditPoll` keeps polling every 1.5s whether or not
// the Brain is on screen), the memory tidy (a spinner on a button in the same
// modal), and the mailbox poll — which is the one where silence actively lies:
// `emailInbox.js` polls every 60s, the server answers `sync.source:
// "unavailable"` with a `retry_in`, and a mailbox Pantheon has stopped being
// able to read shows the same **nothing** as a mailbox with no new mail.
//
// This is the shared one, with a name, so the next job does not write a sixth.
// The dock is where it goes because the dock is already the answer to *"what is
// running that I am not looking at"*: a chip per window, with per-chip state
// that `emailLibrary.js` already writes to (`data-email-unread-label`).
//
// **The one thing this changes about the dock**: a chip may now exist for a
// window that is CLOSED, not merely minimized. That is the row, stated as a
// data structure — the whole complaint is that closing the window hides the
// work. A work chip carries no `×`, because dismissing an indicator while the
// job runs on is the same defect wearing the fix's clothes; it leaves when the
// job does.
//
// **Two jobs, one window, and that is not a corner case — it is the Brain.**
// `#skills-audit-panel` and `#memory-tidy-btn` are both inside `#memory-modal`
// (both in `static/index.html`), so an audit running while somebody
// presses Tidy is one window with two jobs. A `Map` keyed by modal id alone
// would have let the second silently overwrite the first and the first's
// completion then clear the second — a progress indicator that lies about what
// is running, which is worse than the blank it replaced. So the store is keyed
// by **modal id and job key**, and the chip summarises when there is more than
// one.
const _work = new Map(); // modalId -> Map(jobKey -> { label, detail })

// `B813`. Who else draws this answer. The dock was the only reader, so the two
// tools that had built their own indicator before `P9-11` — the Forge's sidebar
// text and rail dot, Research's rail and `R2` — kept computing *is something
// running* themselves, and Research's needed a `window._researchJobsActive`
// handshake with `sessions.js` so one re-render did not erase the other. Now a
// door subscribes and renders running work from this store: the rail dot, the
// sidebar text and the dock chip are three drawings of one answer. What is NOT
// here, by decision (`B813`, option b): a job that *finished* or *failed*. That
// stays with each tool, so `P9-11`'s rule — a work chip has no `×` and leaves
// when its job ends — holds.
const _workListeners = new Set();

/**
 * Be told when any window's background work changes. `fn(id)` is called with
 * the modal id after the dock has redrawn, once per real change (a poll that
 * re-states the same job calls nobody). Returns the unsubscribe.
 */
export function onBackgroundWork(fn) {
  if (typeof fn !== 'function') return () => false;
  _workListeners.add(fn);
  return () => _workListeners.delete(fn);
}

function _workChanged(id) {
  _renderDock();
  for (const fn of [..._workListeners]) {
    // One door that throws must not leave the others drawing the old answer.
    try { fn(id); } catch (e) { console.warn('[modalManager] a background-work door failed to redraw', e); }
  }
}

/**
 * Say that this window has work running, or clear it.
 *
 * @param {string} id     the modal id, as `register`/`_AUTO_WIRE` know it.
 * @param {object|null} work `{ key, label, detail }`.
 *        `key` names the job within the window and defaults to `'default'` —
 *        two jobs in one window need two keys or they overwrite each other.
 *        `label` is the short state ("Auditing 4/19"); **a missing or empty
 *        `label` is how a job says it is over**, and `null` clears `'default'`.
 *        `detail` is the tooltip. Both are drawn with `textContent` — a label
 *        can carry a skill name or a research question, which is user-written
 *        text.
 *        `open` is an optional function that opens this window, for a tool
 *        `_AUTO_WIRE` cannot open — see `openClosedWindow`. Without a door a
 *        work chip is a button that does nothing, which is `Law 13` in
 *        miniature.
 * @returns {boolean} whether the dock changed, so a caller polling on a timer
 *        does not have to care about repeats.
 */
export function setBackgroundWork(id, work) {
  if (!id) return false;
  const key = String((work && work.key) || 'default');
  const jobs = _work.get(id) || null;
  const prev = jobs ? jobs.get(key) || null : null;
  if (!work || !work.label) {
    if (!prev) return false;
    jobs.delete(key);
    if (!jobs.size) _work.delete(id);
    _workChanged(id);
    return true;
  }
  const next = {
    label: String(work.label),
    detail: String(work.detail || work.label),
    // A poll that re-states the same job every tick passes no `open` after the
    // first call, so the opener is kept rather than dropped on the second tick.
    open: typeof work.open === 'function' ? work.open : (prev && prev.open) || null,
  };
  if (prev && prev.label === next.label && prev.detail === next.detail && prev.open === next.open) return false;
  if (jobs) jobs.set(key, next);
  else _work.set(id, new Map([[key, next]]));
  _workChanged(id);
  return true;
}

/** The first opener any job in this window supplied, or null. */
function _workOpener(id) {
  const jobs = _work.get(id);
  if (!jobs) return null;
  for (const w of jobs.values()) if (w.open) return w.open;
  return null;
}

/**
 * What this window is doing, as the chip says it — or null.
 *
 * With two jobs running the label is a count rather than either job's own
 * words: "Auditing 4/19" beside "Tidying memories" on a 16ch chip is two
 * truncated sentences, and neither is then readable. The detail keeps both,
 * one per line, because the tooltip has the room.
 */
export function getBackgroundWork(id) {
  const jobs = _work.get(id);
  if (!jobs || !jobs.size) return null;
  const all = [...jobs.values()];
  if (all.length === 1) return { label: all[0].label, detail: all[0].detail };
  return {
    label: `${all.length} jobs`,
    detail: all.map(w => w.detail).join('\n'),
  };
}

/** Everything running, for a surface that wants to list it rather than dock it. */
export function listBackgroundWork() {
  const out = [];
  for (const [id, jobs] of _work.entries()) {
    for (const [key, w] of jobs.entries()) out.push({ id, key, label: w.label, detail: w.detail });
  }
  return out;
}

function _ensureDock() {
  let dock = document.getElementById('minimized-dock');
  if (dock) return dock;
  dock = document.createElement('div');
  dock.id = 'minimized-dock';
  document.body.appendChild(dock);
  _loadDockState();
  return dock;
}

// Manual order users can rearrange via drag.
let _dockOrder = [];
// Per-chip free-floating position (mobile only). When set, the chip renders
// at this absolute viewport position instead of inside the dock flex layout.
const _chipPositions = new Map(); // modalId -> { left, top }
// User-dragged position of the dock pad itself (both desktop and mobile).
// Remembered across minimize→restore→minimize cycles so the dock reappears
// where the user last parked it instead of snapping back to bottom-center.
// null means "use the CSS default position".
let _dockPos = null; // { left, top } | null
// Snapshot of which ids had a rendered chip after the last _renderDock pass.
// Lets us detect "a brand-new chip just arrived" so we can re-dock the
// existing free-positioned chain to absorb the newcomer.
const _renderedChipIds = new Set();

// ── Persistence (mobile dock + free-chip positions + minimised windows) ──
const _DOCK_STORAGE_KEY = 'pantheon.mobileDockState.v1';
let _dockStateLoaded = false;

// `B1185` (NAV-M-19's second half). Which windows were minimised lived in
// `_state` only, so a reload brought back neither their chips nor the windows.
// The dock state now names them, in dock order, each with the tab it was on,
// and a load draws their chips again — **without opening them**: a chip kept
// from the last load (`_kept`) opens its window through the opener a reload
// uses (`backStack.openerOf`, set by `app.js`) when it is pressed, so the boot
// pays nothing for it. Only a window with such an opener is kept: one that
// cannot be opened again would come back as a chip that does nothing. The
// Document pane (`doc-panel`) has its own per-chat state in `document.js` and
// comes back with its chat, so it is not kept here twice.
const _kept = new Map(); // id -> { tab } — chips from the last load, not yet opened

function _doorIds(id) {
  const wire = _AUTO_WIRE[id];
  return wire ? [wire.rail, wire.sidebar].filter(Boolean) : [];
}

function _minimizedToKeep() {
  const out = [];
  const seen = new Set();
  for (const id of [..._dockOrder, ..._state.keys(), ..._kept.keys()]) {
    if (seen.has(id)) continue;
    seen.add(id);
    const s = _state.get(id);
    let tab = null;
    if (s && s.isMinimized) {
      if (!backStack.openerOf(id)) continue;
      try {
        const h = _tabHooks.get(id);
        tab = h && h.getTab ? h.getTab() : null;
      } catch (_) { tab = null; }
    } else if (!s && _kept.has(id)) {
      tab = _kept.get(id).tab;
    } else {
      continue;
    }
    out.push(tab == null || tab === '' ? { id } : { id, tab: String(tab) });
  }
  return out;
}

function _forgetKept(id, { render = true } = {}) {
  if (!_kept.delete(id)) return;
  _setBadge(_doorIds(id), false);
  if (render) {
    _saveDockState();
    _renderDock();
  }
}

/** A chip kept from the last load was pressed: open its window the way a
 *  reload would, on the tab it was on. */
function _openKept(id) {
  const kept = _kept.get(id);
  const open = backStack.openerOf(id);
  _forgetKept(id);
  if (!open) return false;
  try {
    const r = open((kept && kept.tab) || null);
    if (r && typeof r.catch === 'function') r.catch((e) => console.warn('could not reopen', id, e));
  } catch (e) {
    console.warn('could not reopen', id, e);
    return false;
  }
  return true;
}

/**
 * `B1185` — draw the chips of the windows minimised before the last reload.
 *
 * Called once by `app.js` when the tools' visibility is known: a tool an admin
 * has switched off since (every door hidden) is dropped rather than offered,
 * and a window the load itself reopened (`backStack.restoreFromHistory`) has no
 * chip. Returns the ids drawn.
 */
export function reviveMinimized() {
  _loadDockState();
  for (const id of [..._kept.keys()]) {
    const doors = _doorIds(id).map((d) => document.getElementById(d)).filter(Boolean);
    const off = doors.length > 0 && !doors.some(_doorShown);
    if (off || _state.has(id) || backStack.isOpenNow(id) || !backStack.openerOf(id)) {
      _forgetKept(id, { render: false });
    }
  }
  if (!_kept.size) return [];
  for (const id of _kept.keys()) {
    if (!_dockOrder.includes(id)) _dockOrder.push(id);
    _setBadge(_doorIds(id), true);
  }
  _ensureDock();
  _renderDock();
  return [..._kept.keys()];
}

function _saveDockState() {
  // The dock-pad position is remembered on every platform. The per-chip
  // free-float positions are still a mobile-only gesture, so we only have
  // entries to persist there on touch layouts — but writing the (empty)
  // map on desktop is harmless.
  // Read what the last load left first, so a save before the dock was ever
  // drawn cannot write its kept chips away.
  _loadDockState();
  try {
    const state = {
      dockPos: _dockPos,
      chips: Object.fromEntries(_chipPositions),
      minimized: _minimizedToKeep(),
    };
    localStorage.setItem(_DOCK_STORAGE_KEY, JSON.stringify(state));
  } catch {}
}

function _loadDockState() {
  if (_dockStateLoaded) return;
  _dockStateLoaded = true;
  try {
    const raw = localStorage.getItem(_DOCK_STORAGE_KEY);
    if (!raw) return;
    const state = JSON.parse(raw);
    // `B1185`: the windows minimised when the last load ended, in dock order.
    if (Array.isArray(state.minimized)) {
      for (const w of state.minimized) {
        if (!w || typeof w.id !== 'string' || !w.id || w.id === 'doc-panel') continue;
        if (_state.has(w.id) || _kept.has(w.id)) continue;
        _kept.set(w.id, { tab: typeof w.tab === 'string' && w.tab ? w.tab : null });
        if (!_dockOrder.includes(w.id)) _dockOrder.push(w.id);
      }
    }
    if (state.chips && typeof state.chips === 'object') {
      for (const [id, pos] of Object.entries(state.chips)) {
        if (pos && typeof pos.left === 'number' && typeof pos.top === 'number') {
          // Clamp to current viewport in case orientation/size changed
          const left = Math.max(4, Math.min(window.innerWidth - 44, pos.left));
          const top  = Math.max(4, Math.min(window.innerHeight - 44, pos.top));
          _chipPositions.set(id, { left, top });
        }
      }
    }
    // Dock position — accept the new {left,top} shape, and fall back to the
    // legacy dockLeft/dockTop strings written by older builds.
    let dp = state.dockPos;
    if (!dp && state.dockLeft && state.dockTop) {
      dp = { left: parseFloat(state.dockLeft), top: parseFloat(state.dockTop) };
    }
    if (dp && Number.isFinite(dp.left) && Number.isFinite(dp.top)) {
      // Clamp into the current viewport so a saved spot from a larger
      // window doesn't strand the dock off-screen.
      _dockPos = {
        left: Math.max(8, Math.min(window.innerWidth - 60, dp.left)),
        top:  Math.max(8, Math.min(window.innerHeight - 40, dp.top)),
      };
    }
  } catch {}
}

// Push the remembered dock position onto the live element. Called on every
// render because the empty-dock branch wipes inline styles via cssText='',
// which would otherwise drop the position the moment the dock clears.
function _applyDockPos(dock) {
  if (!_dockPos) return;
  dock.style.left = `${_dockPos.left}px`;
  dock.style.top = `${_dockPos.top}px`;
  dock.style.right = 'auto';
  dock.style.bottom = 'auto';
  dock.style.transform = 'none';
}

// True when `chipRect` is close enough to the dock's current location that
// dropping a free-dragged chip there should re-attach it to the chain.
function _nearDock(chipRect, dock) {
  const dr = dock.getBoundingClientRect();
  // Dock may be empty (all chips detached) — fall back to its style position
  // so the user can still aim at "where the chain lives".
  let cx, cy;
  if (dr.width > 0 && dr.height > 0) {
    cx = dr.left + dr.width / 2;
    cy = dr.top + dr.height / 2;
  } else {
    const fallbackLeft = parseFloat(dock.style.left) || (window.innerWidth / 2);
    const fallbackTop  = parseFloat(dock.style.top)  || (window.innerHeight - 32);
    cx = fallbackLeft;
    cy = fallbackTop;
  }
  const chipCx = chipRect.left + chipRect.width / 2;
  const chipCy = chipRect.top + chipRect.height / 2;
  return Math.hypot(chipCx - cx, chipCy - cy) < REDOCK_RADIUS;
}

function _renderDock() {
  // `P9-11`. The dock element is built lazily, and until this row the only
  // thing that built it was `minimize()`. So on a session where nobody had
  // minimized a window there was no `#minimized-dock` at all, this function
  // returned on its first line, and a work chip was drawn nowhere — the
  // feature would have shipped looking finished and doing nothing for exactly
  // the people it is for (`Law 13`). Work builds the dock; nothing else here
  // does, so an idle session still gets no empty bar.
  const dock = _work.size
    ? _ensureDock()
    : document.getElementById('minimized-dock');
  if (!dock) return;
  const minimizedIds = [..._state.entries()].filter(([_, s]) => s.isMinimized).map(([id]) => id);
  // On mobile we ALSO keep chips around for any modal that's been
  // free-positioned on screen — even while it's open — so the chip acts as
  // a persistent toggle (tap to minimize, tap again to restore).
  const isMobile = window.innerWidth <= 768;
  const persistentIds = isMobile
    ? [..._state.entries()].filter(([id, _]) => _chipPositions.has(id)).map(([id]) => id)
    : [];
  // `P9-11`. A window with work running gets a chip whether it is minimized,
  // open, or closed — the row's whole complaint is that closing the window is
  // what hides the job. An id here that is not in `_state` is a closed window,
  // and the chip's click opens it through `_AUTO_WIRE` rather than `restore`.
  // `B1185`: and a chip kept from the last load whose window is not open yet.
  let keptGone = false;
  for (const id of [..._kept.keys()]) {
    if (_state.has(id) || backStack.isOpenNow(id)) { _forgetKept(id, { render: false }); keptGone = true; }
  }
  if (keptGone) _saveDockState();
  const allIds = Array.from(new Set([...minimizedIds, ...persistentIds, ..._kept.keys(), ..._work.keys()]));
  // Keep _dockOrder for every modal still alive in _state — even when it's
  // currently restored (not in allIds). That way re-minimizing a chip lands
  // back in its original slot instead of being pushed to the right edge.
  // Ids only fall out of _dockOrder once the modal is fully closed
  // (close() → _state.delete()) AND nothing is running in it.
  _dockOrder = _dockOrder.filter(id => _state.has(id) || _work.has(id) || _kept.has(id));
  for (const id of allIds) {
    if (!_dockOrder.includes(id)) _dockOrder.push(id);
  }

  // Capture any custom data-* attributes (e.g. data-tab-num) BEFORE we
  // remove old chips, so they can be restored on the rebuilt chips.
  // Without this, external systems that stamp attributes on chips
  // (like emailLibrary's slot-number badge) see the attribute wiped on
  // every re-render — most visibly after a chain drag, when chips are
  // at body level and get swept by the next render.
  const oldData = new Map();
  document.querySelectorAll('.minimized-dock-chip').forEach(c => {
    const id = c.dataset.modalId;
    if (!id) return;
    const data = {};
    for (const a of c.attributes) {
      if (a.name.startsWith('data-') && a.name !== 'data-modal-id') {
        data[a.name] = a.value;
      }
    }
    if (Object.keys(data).length) oldData.set(id, data);
  });

  // Sweep any free-positioned chips currently on <body> first — they'll be
  // recreated below if still alive, but if _dockOrder ended up empty (e.g.
  // the chain close-all just finished) we need to clear them here too.
  // Previously this sweep only ran in the non-empty branch, leaving the
  // last-rendered chip orphaned on body after the final close.
  document.querySelectorAll('body > .minimized-dock-chip').forEach(c => c.remove());

  // _dockOrder keeps every alive modal's slot (so order is stable across
  // restore→minimize cycles), but we only render chips for ids currently
  // in allIds (minimized or persistent).
  const renderIds = _dockOrder.filter(id => allIds.includes(id));

  // If a brand-new chip is joining and the existing chips are already
  // free-positioned at body level (e.g. previously chain-dropped), the
  // new chip would land in the dock by itself — visually unlinking the
  // group. Collapse everyone back into the dock so the chain stays
  // together as a single group at the new size.
  const newIds = renderIds.filter(id => !_renderedChipIds.has(id));
  if (newIds.length && _chipPositions.size) {
    _chipPositions.clear();
    _saveDockState();
  }
  if (!renderIds.length) {
    dock.innerHTML = '';
    // Scrub ALL drag/animation inline styles, then re-apply display:none so
    // the empty dock stays hidden until new chips arrive.
    dock.style.cssText = '';
    dock.style.display = 'none';
    return;
  }

  // FLIP: capture old positions
  const oldRects = new Map();
  dock.querySelectorAll('.minimized-dock-chip').forEach(c => {
    oldRects.set(c.dataset.modalId, c.getBoundingClientRect());
  });

  dock.style.display = '';
  // Re-assert the remembered position — the empty-dock branch clears inline
  // styles, so without this the dock would snap back to its CSS default the
  // first time it re-populates after every chip was restored.
  _applyDockPos(dock);
  dock.innerHTML = '';
  for (const id of renderIds) {
    const meta = _LABELS[id] || { label: id, icon: '' };
    // `P23-01` (NAV-M-12). The chip was one `<button>` whose × was a `<span>`
    // inside it: the keyboard reached the chip and never the ×, and a button
    // cannot hold another. Now the chip is the group and holds two real
    // buttons — *Restore* (the icon and the name) and *Close* — with the same
    // class and `data-modal-id` on the chip (`FORBIDDEN.md` Part 1).
    const chip = document.createElement('div');
    chip.className = 'minimized-dock-chip';
    chip.dataset.modalId = id;
    chip.setAttribute('role', 'group');
    chip.setAttribute('aria-label', meta.label);
    const work = getBackgroundWork(id);
    chip.title = work ? work.detail : `Restore ${meta.label}`;
    // Restore any external data-* attributes the previous chip carried
    // (e.g. emailLibrary's data-tab-num slot-number badge).
    const prevAttrs = oldData.get(id);
    if (prevAttrs) {
      for (const [name, val] of Object.entries(prevAttrs)) {
        chip.setAttribute(name, val);
      }
    }
    // icon can be either a path-d string (built-in modals) or a complete
    // <svg>...</svg> markup (custom registrants like FX popups).
    const iconHtml = (typeof meta.icon === 'string' && meta.icon.includes('<'))
      ? meta.icon
      : `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="${meta.icon}"/></svg>`;
    // `P9-11`. A chip that exists only because a job is running carries no
    // close control: dismissing the indicator while the job runs on would put
    // the work back out of sight, which is the defect, not the fix. It leaves
    // when `setBackgroundWork(id, null)` is called.
    const workOnly = !!work && !_state.has(id) && !_kept.has(id);
    const restoreBtn = document.createElement('button');
    restoreBtn.type = 'button';
    restoreBtn.className = 'minimized-dock-restore';
    restoreBtn.style.cssText = 'background:none;border:0;padding:0;margin:0;color:inherit;font:inherit;'
      + 'display:inline-flex;align-items:center;gap:6px;cursor:inherit;';
    // A label can be a task's title, which a person or a model wrote.
    restoreBtn.innerHTML = `${iconHtml}<span class="minimized-dock-label">${esc(meta.label)}</span>`;
    chip.appendChild(restoreBtn);
    if (!workOnly) {
      const x = document.createElement('button');
      x.type = 'button';
      x.className = 'minimized-dock-x';
      x.title = 'Close';
      x.setAttribute('aria-label', `Close ${meta.label}`);
      x.style.cssText = 'border:0;background:none;color:inherit;font:inherit;padding:0;cursor:pointer;';
      x.textContent = '×';
      chip.appendChild(x);
    }
    if (work) {
      chip.classList.add('chip-working');
      // `textContent`: a label can carry a skill name or a research question,
      // which is text the person or a model wrote.
      const state = document.createElement('span');
      state.className = 'minimized-dock-work';
      state.textContent = work.label;
      chip.appendChild(state);
    }
    chip.addEventListener('click', (e) => {
      if (chip._wasDragging) { chip._wasDragging = false; return; }
      if (e.target.closest && e.target.closest('.minimized-dock-x')) {
        e.stopPropagation();
        close(id);
        return;
      }
      // Tap toggles: if the modal is currently minimized, restore it. If
      // it's already open (chip is being kept around because it was free-
      // positioned on mobile), minimize it.
      const s = _state.get(id);
      if (s && !s.isMinimized) {
        minimize(id);
      } else if (s) {
        restore(id);
        // `P23-01` (NAV-M-12): the chip is gone with the restore, and the
        // focus went to `<body>` with it. The window takes it, on its move
        // handle — where a door's own press puts it (`a11y.js`).
        focusWindowHandle(id);
      } else if (_kept.has(id)) {
        // `B1185`. Minimised before the reload: opened now, by its door.
        _openKept(id);
      } else {
        // `P9-11`. A work chip for a CLOSED window. There is nothing to
        // restore — the tool has to be opened the way a person would open it,
        // which is the rail or sidebar button `_AUTO_WIRE` already names.
        openClosedWindow(id);
      }
    });
    _wireChipDrag(chip, dock);
    // Visually mark whether the modal is currently open (chip-active) so
    // the user can see at a glance which floating chip belongs to the
    // visible modal.
    const st = _state.get(id);
    if (st && !st.isMinimized) chip.classList.add('chip-active');
    // Free-positioned chips on mobile live OUTSIDE the dock so the dock's
    // transform: translateX(-50%) doesn't shift their `position: fixed`
    // coords. Dock-resident chips render as normal flex children.
    const pos = _chipPositions.get(id);
    if (pos && window.innerWidth <= 768) {
      chip.style.setProperty('position', 'fixed', 'important');
      chip.style.setProperty('left', `${pos.left}px`, 'important');
      chip.style.setProperty('top', `${pos.top}px`, 'important');
      chip.style.setProperty('z-index', '10020', 'important');
      document.body.appendChild(chip);
    } else {
      dock.appendChild(chip);
    }
  }

  // FLIP: animate from old → new positions
  dock.querySelectorAll('.minimized-dock-chip').forEach(c => {
    const oldRect = oldRects.get(c.dataset.modalId);
    if (!oldRect) return;
    const newRect = c.getBoundingClientRect();
    const dx = oldRect.left - newRect.left;
    const dy = oldRect.top - newRect.top;
    if (dx || dy) {
      c.style.transform = `translate(${dx}px, ${dy}px)`;
      c.style.transition = 'none';
      requestAnimationFrame(() => {
        c.style.transition = 'transform 0.28s cubic-bezier(0.34, 1.56, 0.64, 1)';
        c.style.transform = '';
      });
    }
  });

  // Snapshot which ids are rendered now so the next render can tell when
  // a brand-new chip is joining.
  _renderedChipIds.clear();
  for (const id of renderIds) _renderedChipIds.add(id);
}

// Lazy-build the magnetic close target. Horizontally centered; its vertical
// edge is set per-drag in _positionTrashZoneOpposite so the X always lands
// on the side opposite the chip the user is dragging.
function _ensureTrashZone() {
  let z = document.getElementById('dock-trash-zone');
  if (z) return z;
  z = document.createElement('div');
  z.id = 'dock-trash-zone';
  z.innerHTML =
    '<span class="whirlpool"></span>' +
    '<svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  document.body.appendChild(z);
  return z;
}

// Trigger the burst animation on the trash zone, then clean up the class so
// the next drag-in shows the normal spinning ring rather than a stuck burst.
function _trashBurst() {
  const z = document.getElementById('dock-trash-zone');
  if (!z) return;
  z.classList.add('dropping');
  setTimeout(() => { z.classList.remove('dropping'); }, 360);
}

// Place the X on the opposite vertical half from the chip so the user always
// has somewhere to drag toward. Locked at drag-start so it doesn't flip while
// the user is mid-gesture.
function _positionTrashZoneOpposite(z, chipTop, chipHeight) {
  const chipMid = chipTop + chipHeight / 2;
  if (chipMid > window.innerHeight / 2) {
    z.style.top = 'max(24px, env(safe-area-inset-top))';
    z.style.bottom = 'auto';
    z.dataset.side = 'top';
  } else {
    z.style.top = 'auto';
    z.style.bottom = 'max(24px, env(safe-area-inset-bottom))';
    z.dataset.side = 'bottom';
  }
}

// ── Drag behavior ──
// • Mobile dock chips → drag the entire dock as a unit; long-press peels one chip out.
// • Mobile free-floating chips → free-drag puck (drag UP to the trash zone to close).
// • Desktop middle chips → reorder within the dock (FLIP magnetic slide)
// • Desktop edge chips (or single chip) → drag the entire dock as a unit
const LONG_PRESS_MS = 380;
const REDOCK_RADIUS = 90;

function _detachToFreeDrag(chip, dock, chipStartLeft, chipStartTop) {
  if (chip.parentElement === dock) {
    chip.style.setProperty('position', 'fixed', 'important');
    chip.style.setProperty('left', `${chipStartLeft}px`, 'important');
    chip.style.setProperty('top', `${chipStartTop}px`, 'important');
    document.body.appendChild(chip);
  }
  chip.classList.add('chip-free-drag');
}

// ── Chain physics ──
// When the user drags one chip from a multi-chip dock, the other chips
// spring-follow it like a snake. Each follower targets its predecessor's
// position plus a fixed offset (their original spacing), so the chain
// stretches and bunches naturally as the head moves.
function _initChainPhysics(grabbedChip, dock, startX, startY) {
  // Use the canonical _dockOrder so the chain works whether chips are
  // currently parented to the dock or living free at body level.
  const chipEls = _dockOrder
    .map(id => document.querySelector(`.minimized-dock-chip[data-modal-id="${id}"]`))
    .filter(Boolean);
  // Fallback to dock children if _dockOrder is somehow empty.
  const dockChips = chipEls.length >= 2 ? chipEls : [...dock.querySelectorAll('.minimized-dock-chip')];
  const grabbedIdx = dockChips.indexOf(grabbedChip);
  if (grabbedIdx < 0 || dockChips.length < 2) return null;

  const links = dockChips.map((c, i) => {
    const r = c.getBoundingClientRect();
    return {
      chip: c, dockIdx: i,
      width: r.width, height: r.height,
      origX: r.left, origY: r.top,
      x: r.left, y: r.top,
      vx: 0, vy: 0,
      pred: null,
    };
  });
  // Build a single-line chain ordered outward from the head, alternating
  // sides so chips closer to the grabbed one come first. Each link's
  // predecessor is the chip immediately before it in chain order — that
  // makes the whole chain a single tail rather than a Y where two strands
  // dangle from the head.
  const order = [grabbedIdx];
  let lo = grabbedIdx - 1, hi = grabbedIdx + 1;
  while (lo >= 0 || hi < links.length) {
    if (lo >= 0) { order.push(lo); lo--; }
    if (hi < links.length) { order.push(hi); hi++; }
  }
  for (let pos = 1; pos < order.length; pos++) {
    links[order[pos]].pred = links[order[pos - 1]];
  }

  // Detach every chip to body so the dock element can't fight our positioning.
  for (const l of links) {
    l.chip.style.position = 'fixed';
    l.chip.style.left = `${l.x}px`;
    l.chip.style.top = `${l.y}px`;
    l.chip.style.margin = '0';
    l.chip.style.transition = 'none';
    l.chip.style.animation = 'none';
    l.chip.style.zIndex = (l.dockIdx === grabbedIdx) ? '10001' : '10000';
    document.body.appendChild(l.chip);
  }
  // Hide the now-empty dock element itself so it doesn't show a blank pad.
  dock.style.opacity = '0';

  const head = links[grabbedIdx];
  // Use a uniform link spacing — slightly tighter than a chip-width so the
  // chain looks like a connected strand rather than a sparse row.
  const linkSpacing = head.width + 2;
  return {
    links, grabbedIdx, order,
    linkSpacing,
    fingerOffsetX: startX - head.origX,
    fingerOffsetY: startY - head.origY,
    targetX: head.origX, targetY: head.origY,
    // Seed the trail direction with the original layout direction (chips
    // were arranged left-to-right; chain at rest points right).
    trailDirX: 1, trailDirY: 0,
    raf: 0, overTrash: false,
  };
}

function _stepChain(state, trashZone, captureRadius) {
  const HEAD_EASE = 0.85;
  // Followers use critically-damped easing (direct lerp, no velocity) rather
  // than spring + damp — springs oscillate when chasing a moving target, and
  // with a chain of 3+ each link amplifies the wobble.
  const FOLLOWER_EASE = 0.32;
  // Trail direction tracks the head's RECENT movement (smoothed). Reversing
  // direction mid-drag flips the trail; pausing keeps the last orientation.
  // Seeded with the original horizontal layout in _initChainPhysics so the
  // chain has a sensible direction even before the first frame.
  const head = state.links[state.grabbedIdx];
  const hVx = (state.targetX - head.x) * HEAD_EASE;
  const hVy = (state.targetY - head.y) * HEAD_EASE;
  const vMag = Math.hypot(hVx, hVy);
  // Dead zone — micro-velocities from finger drift don't reorient the trail.
  // Only intentional, sustained motion updates direction.
  if (vMag > 2.0) {
    const nx = -hVx / vMag;
    const ny = -hVy / vMag;
    const EASE = 0.12;
    state.trailDirX += (nx - state.trailDirX) * EASE;
    state.trailDirY += (ny - state.trailDirY) * EASE;
  }
  // Renormalize so spacing stays consistent even mid-rotation.
  const tMag = Math.hypot(state.trailDirX, state.trailDirY) || 1;
  const dirX = state.trailDirX / tMag;
  const dirY = state.trailDirY / tMag;
  const spacing = state.linkSpacing;
  for (const i of state.order) {
    const l = state.links[i];
    if (i === state.grabbedIdx) {
      l.x += (state.targetX - l.x) * HEAD_EASE;
      l.y += (state.targetY - l.y) * HEAD_EASE;
    } else {
      const tx = l.pred.x + dirX * spacing;
      const ty = l.pred.y + dirY * spacing;
      l.x += (tx - l.x) * FOLLOWER_EASE;
      l.y += (ty - l.y) * FOLLOWER_EASE;
    }
  }
  for (const l of state.links) {
    l.chip.style.left = `${l.x}px`;
    l.chip.style.top = `${l.y}px`;
  }
  if (trashZone) {
    const head = state.links[state.grabbedIdx];
    const tz = trashZone.getBoundingClientRect();
    const tzcx = tz.left + tz.width / 2;
    const tzcy = tz.top + tz.height / 2;
    const hcx = head.x + head.width / 2;
    const hcy = head.y + head.height / 2;
    const dist = Math.hypot(hcx - tzcx, hcy - tzcy);
    // Trash zone is shown for the whole drag; only .engaged tracks proximity.
    const inZone = dist < captureRadius;
    if (inZone !== state.overTrash) {
      state.overTrash = inZone;
      trashZone.classList.toggle('engaged', inZone);
    }
  }
}

function _wireChipDrag(chip, dock) {
  let startX = 0, startY = 0, dragging = false;
  let dragMode = null; // 'reorder' | 'move-dock' | 'free' | 'chain'
  let dockStartLeft = 0, dockStartTop = 0;
  let chipStartLeft = 0, chipStartTop = 0;
  let trashZone = null;
  let overTrash = false;
  let activePointerId = null;
  let longPressTimer = null;
  let longPressVisual = null;
  let chainState = null;
  let chipSnapZone = null;   // desktop: snap zone under the cursor while dragging a chip
  const CAPTURE_RADIUS = 70;

  const cancelLongPress = () => {
    if (longPressTimer) { clearTimeout(longPressTimer); longPressTimer = null; }
    if (longPressVisual) { clearTimeout(longPressVisual); longPressVisual = null; }
    chip.classList.remove('chip-long-press');
  };

  const onPointerDown = (e) => {
    if (e.target.closest && e.target.closest('.minimized-dock-x')) return;
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    if (activePointerId !== null) return;
    startX = e.clientX; startY = e.clientY; dragging = false;
    activePointerId = e.pointerId;
    // Flag global "a chip is being touched" so other touch handlers (e.g.
    // the chat container's edge-swipe-to-open-sidebar) know to stand down.
    // Set on pointerdown rather than waiting for the drag threshold so the
    // chat container's touchstart, which fires roughly simultaneously, sees
    // it during its own decision pass.
    window._chipDragging = true;

    const cr = chip.getBoundingClientRect();
    chipStartLeft = cr.left;
    chipStartTop = cr.top;

    const onTouch = (e.pointerType === 'touch' || window.innerWidth <= 768);
    if (onTouch) {
      const isFree = _chipPositions.has(chip.dataset.modalId);
      trashZone = _ensureTrashZone();
      overTrash = false;
      // Decide drag mode purely by chip count, not by whether this chip is
      // currently dock-resident or free. As long as there are 2+ chips, the
      // chain owns the gesture so the group stays grouped.
      // Count every currently-rendered chip, whether it lives in the dock
      // or free-positioned at body level after a chain drop. Counting only
      // dock children meant a chained-and-released group could no longer
      // re-activate chain mode on the next drag.
      const totalChips =
        dock.querySelectorAll('.minimized-dock-chip').length +
        document.querySelectorAll('body > .minimized-dock-chip').length;
      if (totalChips >= 2) {
        dragMode = 'chain';
        _positionTrashZoneOpposite(trashZone, chipStartTop, chip.offsetHeight);
        // Long-press a chained chip to peel it off as a single free puck —
        // movement before the timer fires cancels and starts chain physics.
        // Defer the visual pulse so quick taps don't see a scale-up bounce.
        longPressVisual = setTimeout(() => {
          longPressVisual = null;
          chip.classList.add('chip-long-press');
        }, 180);
        longPressTimer = setTimeout(() => {
          longPressTimer = null;
          if (dragging) return; // chain already engaged
          dragMode = 'free';
          chip.classList.remove('chip-long-press');
          _detachToFreeDrag(chip, dock, chipStartLeft, chipStartTop);
          _chipPositions.set(chip.dataset.modalId, { left: chipStartLeft, top: chipStartTop });
          _saveDockState();
          chip._wasDragging = true;
          setTimeout(() => { chip._wasDragging = false; }, 350);
          if (navigator.vibrate) { try { navigator.vibrate(15); } catch {} }
        }, LONG_PRESS_MS);
      } else if (isFree) {
        // Lone free chip — single-puck drag.
        dragMode = 'free';
        _positionTrashZoneOpposite(trashZone, chipStartTop, chip.offsetHeight);
      } else {
        // Lone dock chip — keep move-dock so the user can reposition the
        // dock pad (long-press still promotes to free-drag).
        dragMode = 'move-dock';
        const dr = dock.getBoundingClientRect();
        dockStartLeft = dr.left;
        dockStartTop = dr.top;
        _positionTrashZoneOpposite(trashZone, dr.top, dr.height);
        longPressVisual = setTimeout(() => {
          longPressVisual = null;
          chip.classList.add('chip-long-press');
        }, 180);
        longPressTimer = setTimeout(() => {
          longPressTimer = null;
          if (dragging) return; // committed to move-dock already
          dragMode = 'free';
          chip.classList.remove('chip-long-press');
          _detachToFreeDrag(chip, dock, chipStartLeft, chipStartTop);
          _positionTrashZoneOpposite(trashZone, chipStartTop, chip.offsetHeight);
          // Stick the chip where it was so it stays detached even if the user
          // lifts their finger without dragging.
          _chipPositions.set(chip.dataset.modalId, { left: chipStartLeft, top: chipStartTop });
          _saveDockState();
          // Suppress the trailing click so this hold doesn't immediately
          // restore/minimize the modal under the finger.
          chip._wasDragging = true;
          setTimeout(() => { chip._wasDragging = false; }, 350);
          if (navigator.vibrate) { try { navigator.vibrate(15); } catch {} }
        }, LONG_PRESS_MS);
      }
      document.addEventListener('pointermove', onPointerMove);
      document.addEventListener('pointerup', onPointerUp, { once: true });
      document.addEventListener('pointercancel', onPointerUp, { once: true });
      return;
    }

    // Desktop — reorder vs move-dock
    const chips = [...dock.querySelectorAll('.minimized-dock-chip')];
    const idx = chips.indexOf(chip);
    const isEdge = idx === 0 || idx === chips.length - 1;
    dragMode = (isEdge && chips.length >= 2) ? 'move-dock' : (chips.length >= 2 ? 'reorder' : 'move-dock');
    if (chips.length === 1) dragMode = 'move-dock';
    if (dragMode === 'move-dock') {
      const dr = dock.getBoundingClientRect();
      dockStartLeft = dr.left;
      dockStartTop = dr.top;
    }
    chip.setPointerCapture(e.pointerId);
    chip.addEventListener('pointermove', onPointerMove);
    chip.addEventListener('pointerup', onPointerUp, { once: true });
    chip.addEventListener('pointercancel', onPointerUp, { once: true });
  };

  const onPointerMove = (e) => {
    const dx = e.clientX - startX;
    const dy = e.clientY - startY;
    // Touch fingers drift a few pixels even on a "still" tap, so the touch
    // threshold is generous — otherwise a tap-to-restore reads as a drag
    // and the click gets eaten when the chain settles.
    const DRAG_THRESHOLD = (e.pointerType === 'touch' || window.innerWidth <= 768) ? 14 : 5;
    if (!dragging && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
    if (!dragging) {
      dragging = true;
      cancelLongPress();
      // Reveal the trash X as soon as a drag begins so the user always
      // sees the close target, regardless of distance. The .engaged
      // state still tracks proximity to the zone center.
      if (trashZone) trashZone.classList.add('visible');
      if (dragMode === 'reorder') {
        chip.classList.add('dragging');
      } else if (dragMode === 'free') {
        chip.classList.add('chip-free-drag');
      } else if (dragMode === 'chain') {
        // `P23-06` (NAV-M-17): the spring-following chain is motion a script
        // draws frame by frame, which the stylesheet's reduced-motion guard
        // cannot reach. Under reduce the whole dock moves with the finger.
        chainState = prefersReducedMotion() ? null : _initChainPhysics(chip, dock, startX, startY);
        if (chainState) {
          const stepLoop = () => {
            if (!chainState) return;
            _stepChain(chainState, trashZone, CAPTURE_RADIUS);
            overTrash = chainState.overTrash;
            chainState.raf = requestAnimationFrame(stepLoop);
          };
          chainState.raf = requestAnimationFrame(stepLoop);
        } else {
          // Reduced motion, or init failed — fall back to move-dock so the
          // user's gesture isn't dropped on the floor. The dock's start is
          // read here: pointerdown only reads it for a lone chip.
          dragMode = 'move-dock';
          const dr = dock.getBoundingClientRect();
          dockStartLeft = dr.left;
          dockStartTop = dr.top;
          dock.classList.add('dock-dragging');
        }
      } else {
        dock.classList.add('dock-dragging');
      }
    }

    // Desktop: dragging a chip into a screen snap zone previews restoring the
    // window + snapping it there (top → maximize/fullscreen, right → right
    // dock). Releasing in the zone commits it (see onPointerUp).
    if (e.pointerType !== 'touch' && window.innerWidth > 768) {
      const z = previewZoneAt(e.clientX, e.clientY, modal);
      // Ignore the bottom zone — the dock lives at the bottom, so horizontal
      // chip reordering must not get hijacked into a bottom-half snap.
      chipSnapZone = (z && z.name !== 'bottom-half') ? z : null;
      if (z && !chipSnapZone) clearPreview();
      if (chipSnapZone) {
        chip.style.opacity = '0.35';
        return;  // aiming at a snap zone — suppress reorder/move-dock
      }
      chip.style.opacity = '';
    }

    if (dragMode === 'chain' && chainState) {
      // Pointermove just updates the head's target — the RAF loop drives the
      // actual position update for both head and followers.
      chainState.targetX = e.clientX - chainState.fingerOffsetX;
      chainState.targetY = e.clientY - chainState.fingerOffsetY;
      e.preventDefault && e.preventDefault();
      return;
    }

    if (dragMode === 'free') {
      const tz = trashZone.getBoundingClientRect();
      const tzcx = tz.left + tz.width / 2;
      const tzcy = tz.top + tz.height / 2;
      const dist = Math.hypot(e.clientX - tzcx, e.clientY - tzcy);
      const inZone = dist < CAPTURE_RADIUS;
      // Trash X stays visible for the entire drag; only .engaged tracks
      // when the chip is close enough to capture.
      let tx = e.clientX - (chipStartLeft + chip.offsetWidth / 2);
      let ty = e.clientY - (chipStartTop + chip.offsetHeight / 2);
      if (inZone) {
        const pull = 1 - (dist / CAPTURE_RADIUS);
        const sx = tzcx - (chipStartLeft + chip.offsetWidth / 2);
        const sy = tzcy - (chipStartTop + chip.offsetHeight / 2);
        tx = tx * (1 - pull) + sx * pull;
        ty = ty * (1 - pull) + sy * pull;
      }
      // !important needed because the chip's class-level transform/transition
      // (the FLIP reorder animation + spring transition) outranks plain
      // inline styles set via .style on some Safari versions.
      chip.style.setProperty('transition', 'none', 'important');
      chip.style.setProperty('transform', `translate(${tx}px, ${ty}px) scale(${inZone ? 1.12 : 1.05})`, 'important');
      chip.style.setProperty('z-index', '10030', 'important');
      chip.style.setProperty('position', 'fixed', 'important');
      chip.style.setProperty('left', `${chipStartLeft}px`, 'important');
      chip.style.setProperty('top', `${chipStartTop}px`, 'important');
      chip.style.setProperty('pointer-events', 'none', 'important');
      if (inZone !== overTrash) {
        overTrash = inZone;
        trashZone.classList.toggle('engaged', overTrash);
      }
      e.preventDefault && e.preventDefault();
      return;
    }

    if (dragMode === 'reorder') {
      chip.style.transition = 'none';
      chip.style.transform = `translate(${dx}px, ${dy}px) scale(1.05)`;
      chip.style.zIndex = '10030';

      // Find sibling under cursor and swap
      const siblings = [...dock.querySelectorAll('.minimized-dock-chip:not(.dragging)')];
      for (const sib of siblings) {
        const r = sib.getBoundingClientRect();
        if (e.clientX >= r.left && e.clientX <= r.right) {
          const myIdx = _dockOrder.indexOf(chip.dataset.modalId);
          const sibIdx = _dockOrder.indexOf(sib.dataset.modalId);
          if (myIdx !== sibIdx) {
            _dockOrder.splice(myIdx, 1);
            _dockOrder.splice(sibIdx, 0, chip.dataset.modalId);
            chip.classList.remove('dragging');
            _renderDock();
            return;
          }
        }
      }
    } else {
      // Move-dock: reposition the entire dock element. On touch, the whole
      // chain also interacts with the trash zone — drop on X to close every
      // chip in the dock.
      let newLeft = Math.max(8, Math.min(window.innerWidth  - dock.offsetWidth  - 8, dockStartLeft + dx));
      let newTop  = Math.max(8, Math.min(window.innerHeight - dock.offsetHeight - 8, dockStartTop  + dy));

      if (trashZone) {
        const tz = trashZone.getBoundingClientRect();
        const tzcx = tz.left + tz.width / 2;
        const tzcy = tz.top + tz.height / 2;
        const dockCx = newLeft + dock.offsetWidth / 2;
        const dockCy = newTop + dock.offsetHeight / 2;
        const dist = Math.hypot(dockCx - tzcx, dockCy - tzcy);
        const inZone = dist < CAPTURE_RADIUS;
        // Trash X stays visible for the entire drag — only .engaged
        // tracks proximity to the capture point.
        if (inZone) {
          const pull = 1 - (dist / CAPTURE_RADIUS);
          newLeft = newLeft + (tzcx - dockCx) * pull;
          newTop  = newTop  + (tzcy - dockCy) * pull;
        }
        if (inZone !== overTrash) {
          overTrash = inZone;
          trashZone.classList.toggle('engaged', overTrash);
        }
      }

      dock.style.left = `${newLeft}px`;
      dock.style.top  = `${newTop}px`;
      dock.style.right = 'auto';
      dock.style.bottom = 'auto';
      dock.style.transform = 'none';
      _dockPos = { left: newLeft, top: newTop };
      _saveDockState();
    }
  };

  const onPointerUp = () => {
    document.removeEventListener('pointermove', onPointerMove);
    chip.removeEventListener('pointermove', onPointerMove);
    activePointerId = null;
    cancelLongPress();
    // Clear the global drag flag so the chat container's edge-swipe handler
    // can resume opening the sidebar on plain swipes.
    setTimeout(() => { window._chipDragging = false; }, 0);
    // Desktop snap-on-drop: released over a snap zone → restore the window and
    // snap it there (instead of the normal chip reorder/dock drop).
    if (chipSnapZone) {
      const zone = chipSnapZone; chipSnapZone = null;
      clearPreview();
      chip.style.opacity = '';
      dock.classList.remove('dock-dragging');
      const id = chip.dataset.modalId;
      restore(id);
      const modal = document.getElementById(id);
      if (modal) requestAnimationFrame(() => requestAnimationFrame(() => snapModalToZone(modal, zone)));
      return;
    }
    if (dragMode === 'chain' && chainState) {
      cancelAnimationFrame(chainState.raf);
      const state = chainState;
      chainState = null;
      if (state.overTrash && dragging) {
        // Drop on X: animate every link toward the trash zone, then close.
        const ids = state.links.map(l => l.chip.dataset.modalId);
        // `P23-06` (NAV-M-17): under reduced motion no whirl — the chips go
        // and the windows close at once. The inline transition below would
        // outrank the stylesheet's guard.
        const still = prefersReducedMotion();
        const tz = trashZone && !still ? trashZone.getBoundingClientRect() : null;
        for (const l of state.links) {
          if (tz) {
            const dx = (tz.left + tz.width / 2) - (l.x + l.width / 2);
            const dy = (tz.top + tz.height / 2) - (l.y + l.height / 2);
            l.chip.classList.add('chip-trashing');
            l.chip.style.transition = 'transform 0.32s cubic-bezier(0.45, 0, 0.25, 1), opacity 0.3s ease-in, left 0.32s cubic-bezier(0.45, 0, 0.25, 1), top 0.32s cubic-bezier(0.45, 0, 0.25, 1)';
            // Whirlpool: spin + shrink so the chip swirls into the X.
            l.chip.style.transform = 'scale(0.15) rotate(720deg)';
            l.chip.style.left = `${l.x + dx}px`;
            l.chip.style.top = `${l.y + dy}px`;
          }
          l.chip.style.opacity = '0';
        }
        _trashBurst();
        setTimeout(() => {
          for (const id of ids) close(id);
          dock.style.cssText = '';
          _saveDockState();
        }, still ? 0 : 320);
      } else if (dragging) {
        // Released away from X: settle the chain into a tight line in the
        // last trail direction, then persist each chip's position so they
        // stay together at drop instead of scattering at their in-motion
        // physics positions.
        const tMag = Math.hypot(state.trailDirX, state.trailDirY) || 1;
        const dirX = state.trailDirX / tMag;
        const dirY = state.trailDirY / tMag;
        const spacing = state.linkSpacing;
        for (const i of state.order) {
          const l = state.links[i];
          if (i !== state.grabbedIdx) {
            l.x = l.pred.x + dirX * spacing;
            l.y = l.pred.y + dirY * spacing;
          }
          const clampedLeft = Math.max(4, Math.min(window.innerWidth - l.width - 4, l.x));
          const clampedTop  = Math.max(4, Math.min(window.innerHeight - l.height - 4, l.y));
          _chipPositions.set(l.chip.dataset.modalId, { left: clampedLeft, top: clampedTop });
        }
        dock.style.opacity = '';
        _saveDockState();
        _renderDock();
      } else {
        // Touch without movement: nothing to do (RAF never started, dock
        // never modified). Let the click handler restore as normal.
      }
      if (trashZone) trashZone.classList.remove('visible', 'engaged');
      overTrash = false;
      dock.classList.remove('dock-dragging');
      dragging = false;
      dragMode = null;
      return;
    }
    if (dragMode === 'free') {
      // If the user never actually dragged (just tapped), do nothing here —
      // let the click handler restore the modal as normal. Skipping past
      // the drop logic also avoids saving the chip's position and re-
      // rendering, which was destroying the click target before it fired.
      if (!dragging) {
        dragging = false;
        dragMode = null;
        if (trashZone) trashZone.classList.remove('visible', 'engaged');
        return;
      }
      if (overTrash) {
        // Animate into the X — the inline transforms set during drag have
        // `!important`, so the close animation needs setProperty(...important)
        // too or the styles don't apply and the chip just snaps.
        const cur = chip.style.transform || 'translate(0,0)';
        // `P23-06` (NAV-M-17): no whirl under reduced motion; the
        // `!important` inline styles here outrank the stylesheet's guard.
        const still = prefersReducedMotion();
        chip.classList.add('chip-trashing');
        if (!still) {
          chip.style.setProperty('transition', 'transform 0.32s cubic-bezier(0.45, 0, 0.25, 1), opacity 0.3s ease-in', 'important');
          // Whirlpool: spin + shrink as the chip swirls into the X.
          chip.style.setProperty('transform', `${cur} scale(0.15) rotate(720deg)`, 'important');
        }
        chip.style.setProperty('opacity', '0', 'important');
        _trashBurst();
        const id = chip.dataset.modalId;
        setTimeout(() => close(id), still ? 0 : 320);
      } else {
        // Drop wherever the finger let go — capture the current viewport
        // position. If we land within snap-distance of another floating chip
        // OR within REDOCK_RADIUS of the chain, magnetically align so chips
        // collect into a tidy cluster instead of scattering.
        const r = chip.getBoundingClientRect();
        let dropLeft = r.left;
        let dropTop = r.top;
        const SNAP = 50;       // px — distance under which we snap together
        const myW = r.width, myH = r.height;
        const myId = chip.dataset.modalId;

        // Find the closest other floating chip (if any).
        let nearest = null, nearestDist = Infinity;
        document.querySelectorAll('body > .minimized-dock-chip').forEach(other => {
          if (other === chip) return;
          const or = other.getBoundingClientRect();
          const dx2 = (or.left + or.width / 2) - (r.left + r.width / 2);
          const dy2 = (or.top + or.height / 2) - (r.top + r.height / 2);
          const d = Math.hypot(dx2, dy2);
          if (d < nearestDist) { nearestDist = d; nearest = or; }
        });

        if (nearest && nearestDist < myW + SNAP) {
          // Snap adjacent to the nearest chip — pick the side closest to
          // where the finger let go so it feels like a natural collision.
          const dx2 = (r.left + myW / 2) - (nearest.left + nearest.width / 2);
          const dy2 = (r.top + myH / 2) - (nearest.top + nearest.height / 2);
          const gap = 4;
          if (Math.abs(dx2) >= Math.abs(dy2)) {
            // Horizontal snap
            dropLeft = dx2 >= 0 ? nearest.right + gap : nearest.left - myW - gap;
            dropTop = nearest.top;
          } else {
            // Vertical snap
            dropTop = dy2 >= 0 ? nearest.bottom + gap : nearest.top - myH - gap;
            dropLeft = nearest.left;
          }
        } else if (_nearDock(r, dock)) {
          // Dropped near the dock chain — re-dock.
          _chipPositions.delete(myId);
          chip.style.removeProperty('transform');
          chip.style.removeProperty('z-index');
          chip.style.removeProperty('position');
          chip.style.removeProperty('left');
          chip.style.removeProperty('top');
          chip.style.removeProperty('pointer-events');
          chip.style.removeProperty('transition');
          chip.classList.remove('chip-free-drag');
          _saveDockState();
          _renderDock();
          return;
        }

        const clampedLeft = Math.max(4, Math.min(window.innerWidth - myW - 4, dropLeft));
        const clampedTop  = Math.max(4, Math.min(window.innerHeight - myH - 4, dropTop));
        _chipPositions.set(myId, { left: clampedLeft, top: clampedTop });
        chip.style.removeProperty('transform');
        chip.style.removeProperty('z-index');
        chip.style.removeProperty('position');
        chip.style.removeProperty('left');
        chip.style.removeProperty('top');
        chip.style.removeProperty('pointer-events');
        chip.style.removeProperty('transition');
        chip.classList.remove('chip-free-drag');
        _saveDockState();
        _renderDock();
      }
      if (trashZone) trashZone.classList.remove('visible', 'engaged');
      overTrash = false;
    } else if (dragMode === 'move-dock' && dragging && overTrash) {
      // Dropped the whole chain onto the X — close every chipped modal.
      // Only the ids that actually have a rendered chip (i.e. currently
      // minimized or free-positioned); restored open modals are skipped.
      const ids = [...dock.querySelectorAll('.minimized-dock-chip')]
        .map(c => c.dataset.modalId)
        .filter(Boolean);
      _trashBurst();
      // `P23-06` (NAV-M-17): the dock's whirl is skipped under reduced motion.
      const still = prefersReducedMotion();
      dock.style.opacity = '0';
      if (!still) {
        // Whirlpool: spin + shrink the whole dock as it spirals into the X.
        dock.style.transition = 'transform 0.32s cubic-bezier(0.45, 0, 0.25, 1), opacity 0.3s ease-in';
        dock.style.transform = 'scale(0.2) rotate(720deg)';
      }
      setTimeout(() => {
        for (const id of ids) close(id);
        // The animation left the dock at opacity:0 / scale(0.2) rotated and
        // the drag left it pinned wherever the user landed. Scrub all of
        // that so the NEXT minimized modal renders into a visible, default-
        // positioned dock instead of an invisible one stuck near the trash.
        dock.style.removeProperty('opacity');
        dock.style.removeProperty('transform');
        dock.style.removeProperty('transition');
        dock.style.removeProperty('left');
        dock.style.removeProperty('top');
        dock.style.removeProperty('right');
        dock.style.removeProperty('bottom');
        _saveDockState();
      }, still ? 0 : 320);
      if (trashZone) trashZone.classList.remove('visible', 'engaged');
      overTrash = false;
      dock.classList.remove('dock-dragging');
    } else if (dragMode === 'reorder') {
      chip.classList.remove('dragging');
      chip.style.transition = 'transform 0.25s cubic-bezier(0.34, 1.56, 0.64, 1)';
      chip.style.transform = '';
      chip.style.zIndex = '';
    } else {
      dock.classList.remove('dock-dragging');
      if (trashZone) trashZone.classList.remove('visible', 'engaged');
      overTrash = false;
    }
    if (dragging) {
      chip._wasDragging = true;
      setTimeout(() => { chip._wasDragging = false; }, 50);
    }
    dragging = false;
    dragMode = null;
  };
  chip.addEventListener('pointerdown', onPointerDown);
}

// Tracks which _LABELS entries were created by `register(..., {label, icon})`
// (vs. the built-in static ones). Only these should be removed in
// `unregister` — built-in labels stay for the lifetime of the page.
const _customLabelIds = new Set();

// `P23-01` (C-NAV). A window with tabs gives `getTab` and `setTab` at
// `register`; they are kept here, apart from `_state`, because `close()`
// deletes a window's entry and the tab hooks must outlive one opening — a
// reload or a `←` asks the opener's tab of a window that may have been
// re-registered since.
const _tabHooks = new Map();   // id → { getTab, setTab }

/** C-NAV: the tab hooks of a window, or null. */
export function tabHooks(id) { return _tabHooks.get(id) || null; }

/** C-NAV: give a window tab hooks without registering it for the dock (a
 *  window `register` would change the close path of). */
export function setTabHooks(id, { getTab, setTab } = {}) {
  if (!id) return;
  if (typeof getTab !== 'function' && typeof setTab !== 'function') { _tabHooks.delete(id); return; }
  _tabHooks.set(id, { getTab: typeof getTab === 'function' ? getTab : null,
    setTab: typeof setTab === 'function' ? setTab : null });
}

/** The name a window goes by on its chip and on a `← <opener>` button. */
export function labelOf(id) { return (_LABELS[id] && _LABELS[id].label) || id; }

export function register(id, { restoreFn, closeFn, railBtnId, sidebarBtnId, label, icon, getTab, setTab } = {}) {
  if (typeof getTab === 'function' || typeof setTab === 'function') setTabHooks(id, { getTab, setTab });
  if (_kept.has(id)) _forgetKept(id, { render: false });   // `B1185`: the live window speaks for itself
  // railBtnId can be a single id or an array; we accept both rail and sidebar separately too.
  const btnIds = [];
  if (railBtnId) btnIds.push(...(Array.isArray(railBtnId) ? railBtnId : [railBtnId]));
  if (sidebarBtnId) btnIds.push(...(Array.isArray(sidebarBtnId) ? sidebarBtnId : [sidebarBtnId]));
  _state.set(id, {
    restoreFn: restoreFn || (() => {}),
    closeFn:   closeFn   || (() => {}),
    btnIds,
    isMinimized: false,
    restoreMinHeight: '',
  });
  // Auto-stack: whichever modal becomes visible last sits on top of any
  // already-open modals. The various tool open() functions (gallery,
  // memory/brain, tasks, etc.) all just toggle `.hidden` or `display` —
  // observe both and bump the z-index on the visible→hidden→visible
  // transition. Idempotent on re-register.
  const _modalEl = document.getElementById(id);
  if (_modalEl && !_modalEl._mmAutoStackObs) {
    const _isVisible = () => !_modalEl.classList.contains('hidden')
        && getComputedStyle(_modalEl).display !== 'none';
    _modalEl._mmAutoStackLast = _isVisible();
    // `B721`: this observer takes over from `_watchOpens`, which already
    // announced the opening the window is in, if it is open now.
    const _announced = !!_modalEl._mmOpenWatch && _modalEl._mmAutoStackLast;
    if (_modalEl._mmOpenWatch) { _modalEl._mmOpenWatch.disconnect(); _modalEl._mmOpenWatch = null; }
    const obs = new MutationObserver(() => {
      const vis = _isVisible();
      if (vis && !_modalEl._mmAutoStackLast) {
        _bringToFront(_modalEl);
        _applyRememberedDock(id);
        _emitModalOpened(id, _modalEl);
      }
      _modalEl._mmAutoStackLast = vis;
    });
    obs.observe(_modalEl, { attributes: true, attributeFilter: ['class', 'style'] });
    _modalEl._mmAutoStackObs = obs;
    // If it's already visible at register time (e.g. modal opened before
    // register completes), bump it once now too.
    if (_modalEl._mmAutoStackLast) {
      _bringToFront(_modalEl);
      _applyRememberedDock(id);
      if (!_announced) _emitModalOpened(id, _modalEl);
    }
  }
  // Allow callers to supply their own chip label/icon (path d="..." or
  // full <svg>...</svg>) so ephemeral things like FX popups can dock
  // into the same chain without needing an entry in the built-in
  // _LABELS table. Track the id so `unregister` can drop the entry
  // and avoid an unbounded-growth leak (v2 review HIGH-3).
  if (label || icon) {
    _LABELS[id] = { label: label || id, icon: icon || '' };
    _customLabelIds.add(id);
  }
  // If a docked window was minimized and its chip was closed, reopen the
  // window in the same side dock next time. Defer until the caller finishes
  // removing `.hidden` / applying initial display styles.
  if (_getRememberedDock(id)) {
    requestAnimationFrame(() => requestAnimationFrame(() => _applyRememberedDock(id)));
  }
}

export function unregister(id) {
  const s = _state.get(id);
  if (s) _setBadge(s.btnIds, false);
  _state.delete(id);
  _chipPositions.delete(id);
  // Drop any per-popup _LABELS entry created at register-time.
  if (_customLabelIds.has(id)) {
    delete _LABELS[id];
    _customLabelIds.delete(id);
  }
  // Also prune the dock-order list so a re-rendered dock doesn't try
  // to draw a chip for a now-dead id.
  const idx = _dockOrder.indexOf(id);
  if (idx >= 0) _dockOrder.splice(idx, 1);
  _saveDockState();
  _renderDock();
}

export function isRegistered(id)  { return _state.has(id); }
/** `B1544`. Whether this manager wires the window's `_` itself (`_AUTO_WIRE`),
 *  so `app.js`'s older dock leaves it alone instead of racing it. */
export function isAutoWired(id) { return !!(id && Object.prototype.hasOwnProperty.call(_AUTO_WIRE, id)); }
export function isMinimized(id)   { return _state.get(id)?.isMinimized === true; }

export function minimize(id) {
  // Lazy-register if a known modal isn't yet registered (e.g. user clicked `_`
  // on a tool that doesn't pre-register itself).
  if (!_state.has(id) && _AUTO_WIRE[id]) _autoRegister(id);
  const s = _state.get(id);
  if (!s) return false;
  // The id may refer to a virtual tool (e.g. the document panel) that has no
  // actual modal element — in that case we just track the minimized state
  // and let the chip drive restore/close via the registered functions.
  const modal = document.getElementById(id);
  if (modal) {
    _captureRestoreHeight(modal, s);
    // If this window is edge-docked (right/left), SUSPEND the dock: release
    // the body push so the chat returns to full width while the window is
    // minimized, but keep the dock so restoring the chip snaps it back in.
    if (modal.classList.contains('modal-right-docked')
        || modal.classList.contains('modal-left-docked')
        || modal.classList.contains('email-snap-left')) {
      try { suspendDock(modal); } catch (e) { console.warn('suspendDock on minimize failed', e); }
    }
    modal.classList.add('hidden');
    modal.classList.add('modal-minimized');
    const content = modal.querySelector('.modal-content');
    if (content) {
      content.classList.remove('sheet-ready', 'modal-closing');
      content.style.transform = '';
      content.style.transition = '';
      content.style.animation = '';
    }
  }
  s.isMinimized = true;
  _setBadge(s.btnIds, true);
  _ensureDock();
  _renderDock();
  _saveDockState();   // `B1185`: a reload keeps it
  return true;
}

export function restore(id) {
  const s = _state.get(id);
  if (!s) return false;
  const modal = document.getElementById(id);
  if (modal) {
    modal.classList.remove('hidden', 'modal-minimized');
    modal.style.display = '';
    _applyRestoreHeight(modal, s);
    // Surface above any already-open tool window — restoring from the dock
    // should bring this tool to the front, not leave it stuck behind one with
    // a higher static z-index.
    _bringToFront(modal);
    // If the window was edge-docked when minimized, re-apply the dock so the
    // chat nudges back in and the window returns exactly where it was.
    try { resumeDock(modal); } catch (e) { console.warn('resumeDock on restore failed', e); }
    _emitModalOpened(id, modal);
  }
  s.isMinimized = false;
  _setBadge(s.btnIds, false);
  // Intentionally don't clear _chipPositions here: on mobile a free-
  // positioned chip is meant to act as a persistent toggle that stays
  // visible alongside the open modal, so the user can re-collapse it with
  // one tap. The chip only goes away when the modal is fully closed (see
  // close() above, which does delete the position).
  _renderDock();
  _saveDockState();   // `B1185`
  try { s.restoreFn(); } catch (e) { console.error('restoreFn:', e); }
  return true;
}

/**
 * Open a tool whose window is closed, the way a person would. `P9-11`.
 *
 * `restore` cannot do this: it needs `_state`, and `close()` deletes the entry.
 * So a work chip for a closed window clicks the rail or sidebar button that
 * `_AUTO_WIRE` already names for that id — the same control the person would
 * have used, which means the tool opens through its own path and nothing here
 * has to know how any of the twelve tools open.
 *
 * Returns whether something was clicked, so a caller can tell "opened" from
 * "this id has no door" rather than guessing from the screen.
 */
export function openClosedWindow(id) {
  // A job that declared its own opener wins: `email-lib-modal` is deliberately
  // `{ rail: null, sidebar: null }` below — it has its own unread dot and a
  // second badge was rejected — and `openEmailLibrary` removes and rebuilds the
  // element, so there is nothing to un-hide either. Without this branch its
  // work chip would be a button that does nothing.
  const own = _workOpener(id);
  if (own) { try { own(); return true; } catch (_) { /* fall through to the wire */ } }
  const wire = _AUTO_WIRE[id];
  for (const btnId of [wire && wire.rail, wire && wire.sidebar]) {
    const btn = btnId && document.getElementById(btnId);
    if (btn) { btn.click(); return true; }
  }
  // No rail or sidebar button — the tool opens from an overflow menu or from
  // another window. Un-hiding it is the honest fallback and it is what
  // `_autoRegister`'s own close path assumes in reverse.
  const modal = document.getElementById(id);
  if (!modal) return false;
  modal.classList.remove('hidden');
  modal.style.display = '';
  _bringToFront(modal);
  _emitModalOpened(id, modal);
  return true;
}

/**
 * `P9-01` — the tool windows, as the command palette offers them.
 *
 * Read out of the two tables this module already keeps — `_AUTO_WIRE` for the
 * doors, `_LABELS` for the names — so the palette cannot grow a third list of
 * tools that disagrees with the dock (`Law 14`).
 *
 * `door` is whether a person could press one of the window's buttons: the
 * button exists and is not hidden **on its own**. All three things that take a
 * tool away write `style.display = 'none'` on the button itself — an admin's
 * feature flag (`app.js`, `H05`), a privilege gate (`init.js`) and the person's
 * own Customize UI toggle (`applyUIVis`) — so that is what is read. An ancestor
 * being hidden is not: a collapsed sidebar or a hidden rail is exactly when the
 * palette is the way in.
 */
export function doorShown(btn) {
  return !!btn && !btn.hidden && !btn.classList.contains('hidden')
    && btn.style.display !== 'none';
}
// The name this module has always called it by.
const _doorShown = doorShown;

export function listWindows() {
  return Object.keys(_AUTO_WIRE).map((id) => {
    const wire = _AUTO_WIRE[id] || {};
    const door = [wire.rail, wire.sidebar]
      .some((btnId) => _doorShown(btnId ? document.getElementById(btnId) : null));
    // `B947`. The button ids too, so the palette can name the key that presses
    // one (`KEYBIND_TOOL_DOORS`) without keeping a second map of doors, and
    // the window's state, so a row can say it is already up.
    return { id, label: (_LABELS[id] && _LABELS[id].label) || id, door,
             doors: [wire.rail, wire.sidebar].filter(Boolean), state: windowState(id) };
  });
}

/**
 * `B947` — where a tool window is: `minimized` · `open` · `closed`. An enum
 * (`Law 10`), and the one reading `showWindow` acts on, so a palette row that
 * says "Open" and the door that raises it cannot disagree.
 *
 * "Open" is read off the element, not off `_state` alone: tools that are only
 * auto-registered on minimize keep their entry after their own × closes them.
 * The one exception is a window registered under a key that is not its
 * element's id — Notes registers `notes-panel` and draws `#notes-pane` — which
 * registers on open and unregisters on close, so there registered means open.
 */
export function windowState(id) {
  const s = _state.get(id);
  if (s && s.isMinimized) return 'minimized';
  const modal = document.getElementById(id);
  if (modal) {
    const shown = !modal.classList.contains('hidden')
      && !modal.classList.contains('modal-minimized')
      && modal.style.display !== 'none';
    return shown ? 'open' : 'closed';
  }
  return s ? 'open' : 'closed';
}

/**
 * `P9-01` — bring a tool window to the person, whatever state it is in.
 *
 * A door is a toggle for most tools (`calendar`, `gallery`, `tasks`, `notes`,
 * `research` and `compare` all close an open window on a second press), so
 * "open Calendar" cannot simply press the Calendar button: with the window
 * already up it would close it. The three cases are the dock chip's three
 * cases, in the chip's own order:
 *
 *   minimized → `restore`, as the chip does;
 *   open      → raise it, and press nothing;
 *   closed    → `openClosedWindow`, the door a person would press (`P9-11`).
 *
 * Which case it is, is `windowState`'s answer (`B947` moved the reading
 * there, unchanged, so the palette's rows can say it too).
 *
 * Returns `restored` · `raised` · `opened` · `none`, an enum rather than a
 * boolean because "it was already there" and "it opened" are different news
 * (`Law 10`).
 */
export function showWindow(id, { from, tab } = {}) {
  // `P23-01` (C-NAV). Opened from another window: the opener and the tab it
  // was on, read through its `getTab` when the caller gives none. The opened
  // window's header then says `← <opener>`, and closing it — ×, Escape, Back
  // or that button — re-raises the opener on that tab (`backStack.js`).
  if (from && from !== id) backStack.noteOpener(id, from, tab);
  const state = windowState(id);
  if (state === 'minimized') return restore(id) ? 'restored' : 'none';
  if (state === 'open') {
    const modal = document.getElementById(id);
    if (modal) _bringToFront(modal);
    return 'raised';
  }
  return openClosedWindow(id) ? 'opened' : 'none';
}

/**
 * If the modal is currently MINIMIZED, restore it and return true.
 * Otherwise return false so the caller falls through to its own
 * open/close handling. We deliberately do NOT minimize on toggle —
 * that's the `_` button's job, not the rail/sidebar button's job.
 */
export function toggle(id) {
  const s = _state.get(id);
  if (!s) return false;
  const modal = document.getElementById(id);
  if (!modal) { _state.delete(id); return false; }
  if (s.isMinimized) return restore(id);
  return false;
}

/** Full close — calls closeFn (which should tear down DOM + state) and unregisters. */
export function close(id) {
  const s = _state.get(id);
  if (!s) {
    // `B1185`: the × on a chip kept from the last load — nothing to tear down.
    if (_kept.has(id)) _forgetKept(id);
    return;
  }
  const modalBeforeClose = document.getElementById(id);
  const contentBeforeClose = modalBeforeClose?.querySelector?.('.modal-content');
  const suspendedDockSide = contentBeforeClose?._dockSuspended
    || (modalBeforeClose?.classList?.contains('modal-left-docked') ? 'left'
        : modalBeforeClose?.classList?.contains('modal-right-docked') ? 'right'
          : null);
  const shouldRememberDock = s.isMinimized && !!suspendedDockSide;
  if (shouldRememberDock) _rememberDock(id, suspendedDockSide);
  else _forgetDock(id);
  try { s.closeFn(); } catch (e) { console.error('closeFn:', e); }
  // Some tools (cookbook) animate their close over ~250ms before adding
  // .hidden. If the user re-opens the tool before that finishes, open()
  // sees the modal as "still visible" and takes its no-op early-return
  // path — making the tool feel unresponsive. Force the modal into a
  // fully-closed state synchronously so subsequent open() calls always
  // hit the real open path.
  const modal = document.getElementById(id);
  if (modal) {
    // Tear down the live dock push/classes before hiding. If this close came
    // from a minimized dock chip, the side was persisted above and register()
    // will intentionally re-apply it on the next open.
    if (modal.classList.contains('modal-right-docked') || modal.classList.contains('modal-left-docked')) {
      try { clearRightDock(modal); } catch (e) { console.warn('clearRightDock on close failed', e); }
    }
    modal.classList.add('hidden');
    modal.classList.remove('modal-minimized');
    const content = modal.querySelector('.modal-content');
    if (content) {
      content.classList.remove('modal-closing', 'sheet-ready');
      content.style.transform = '';
      content.style.transition = '';
      content.style.animation = '';
      content.style.opacity = '';
    }
  }
  _setBadge(s.btnIds, false);
  _state.delete(id);
  _chipPositions.delete(id);
  _saveDockState();
  _renderDock();
}

/** The element a window id draws (Notes registers `notes-panel` and draws
 *  `#notes-pane`). */
function _windowEl(id) {
  return document.getElementById(backStack.elementIdOf(id));
}

/** Bring an open window to the top of the windows. */
export function raiseWindow(id) {
  const el = _windowEl(id);
  if (el && el.classList && el.classList.contains('modal')) _bringToFront(el);
}

/** `P23-01` (NAV-M-11/12). Give a window the focus on its move handle — where
 *  a door's own press puts it — when the focus is nowhere in particular.
 *
 *  `B1246`. The handle draws *Move: arrow keys · Resize: Shift + arrows*
 *  over the title bar whenever it has the focus (`style.css`, `P10-06`: "nothing
 *  but a keyboard can focus it"). This function and the back stack's re-raise
 *  (`backStack.js`, through the `focusWindow` hook) focus it after a mouse
 *  too — measured on `a936b5c`: the chip on the Brain's title bar after a click
 *  on `← Brain`, after the browser's Back, after a click on a dock chip. So the
 *  browser is asked whether this focus is a keyboard's (`:focus-visible`, its
 *  own reading of the last input); when it is not, the window itself takes
 *  the focus (`tabindex="-1"`), and Tab still starts inside it. */
export function focusWindowHandle(id) {
  const el = _windowEl(id);
  if (!el) return;
  const a = document.activeElement;
  if (a && a !== document.body && a !== document.documentElement && el.contains && el.contains(a)) return;
  const handle = el.querySelector('.window-move-handle')
    || el.querySelector('.modal-header button, .notes-pane-header button');
  if (handle && typeof handle.focus === 'function') {
    try { handle.focus({ preventScroll: true }); } catch (_) { try { handle.focus(); } catch (__) {} }
  }
  if (!handle || !handle.classList || !handle.classList.contains('window-move-handle')) return;
  if (document.activeElement === handle) {
    let keyboard = true;   // a browser without the selector keeps the handle, as before
    try { keyboard = handle.matches(':focus-visible'); } catch (_) {}
    if (keyboard) return;
  }
  // A pointer's focus, or a handle the phone layout does not draw: the window.
  const box = (el.querySelector && el.querySelector('.modal-content')) || el;
  if (box.getAttribute('tabindex') == null) box.setAttribute('tabindex', '-1');
  try { box.focus({ preventScroll: true }); } catch (_) { try { box.focus(); } catch (__) {} }
}

/**
 * `P23-01` — close a window the way its own × does. Escape (`ui.js`), Back
 * (`backStack.js`) and `← <opener>` all come here, so a window that asks
 * before it closes (the Workbench's *Save / Discard / Keep editing*, `B1052`;
 * a Tasks draft) asks whichever of the three a person used.
 */
export function closeWindow(id) {
  if (id === backStack.DRAWER) {
    if (typeof window._odyCloseSidebar === 'function') window._odyCloseSidebar();
    return;
  }
  if (id === 'notes-panel') {
    const nm = window.notesModule;
    if (nm && typeof nm.closePanel === 'function') { nm.closePanel(); return; }
  }
  const modal = _windowEl(id);
  if (!modal) { if (_state.has(id)) close(id); return; }
  const btn = (id === 'email-lib-modal' && document.getElementById('email-lib-close'))
    || modal.querySelector('.modal-header .close-btn, .modal-header .modal-close, .close-btn, .modal-close, '
      + '.modal-close-btn, [data-close], [data-action="close"]');
  if (btn) { try { btn.click(); return; } catch (_) { /* fall through */ } }
  if (_state.has(id)) { close(id); return; }
  modal.classList.add('hidden');
}

/**
 * `P23-01` (C-NAV, NAV-U-4). The `← <opener>` button at the left of a
 * window's header: one for a window opened from another, none otherwise. It
 * closes this window the way × does; the opener is re-raised on its tab by
 * `backStack.js`, which calls this with `fromId = null` to take it away.
 */
export function drawBackButton(id, fromId) {
  const host = _windowEl(id);
  const header = host && host.querySelector('.modal-header, .notes-pane-header, .research-pane-header');
  if (!header) return;
  let btn = header.querySelector('.modal-back-btn');
  if (!fromId) { if (btn) btn.remove(); return; }
  const label = labelOf(fromId);
  if (!btn) {
    btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'modal-back-btn';
    // Tokens only (`--fg`, `--border`), so every palette draws it; the shape
    // is the header's own icon buttons'.
    btn.style.cssText = 'flex-shrink:0;display:inline-flex;align-items:center;gap:4px;margin:0 8px 0 0;'
      + 'padding:2px 8px;border:1px solid var(--border);border-radius:6px;background:none;'
      + 'color:var(--fg);font:inherit;font-size:12px;line-height:1.6;cursor:pointer;white-space:nowrap;';
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      closeWindow(id);
    });
    header.insertBefore(btn, header.firstChild);
  }
  btn.dataset.backTo = fromId;
  btn.textContent = `← ${label}`;
  btn.title = `Back to ${label}`;
  btn.setAttribute('aria-label', `Back to ${label}`);
}

backStack.configure({
  labelOf,
  tabHooks,
  closeWindow,
  raise: raiseWindow,
  drawBack: drawBackButton,
  focusWindow: focusWindowHandle,   // `B1246`
});

/** Inject a minimize (`_`) button next to the close button in a modal.
 * Skips if a minimize button already exists (any class containing "minimize"). */
export function injectMinimizeButton(modal, modalId) {
  const header = modal.querySelector('.modal-header');
  if (!header) return;
  if (header.querySelector('.modal-minimize-btn, .minimize-btn, [data-minimize]')) {
    // An existing minimize button is present — wire it to the manager instead
    const existing = header.querySelector('.minimize-btn, [data-minimize]');
    if (existing && !existing.dataset._modalsBound) {
      existing.dataset._modalsBound = '1';
      existing.addEventListener('click', (e) => {
        e.stopPropagation();
        minimize(modalId);
      }, true);
    }
    return;
  }
  const closeBtn = header.querySelector('.close-btn, .modal-close');
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'modal-minimize-btn';
  btn.title = 'Minimize';
  btn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="5" y1="18" x2="19" y2="18"/></svg>';
  // Anchor the _/X pair to the right edge regardless of the header's
  // justify-content. Some headers (cookbook) use `space-between`, which
  // would otherwise distribute three children as left/center/right and
  // strand the `_` in the middle. `margin-left:auto` eats the free space
  // to the left so `_` + close sit snug at the right.
  btn.style.flexShrink = '0';
  btn.style.marginLeft = 'auto';
  if (closeBtn) {
    // The close button may carry its own left margin (e.g. compare's inline
    // "margin-left:8px") meant to separate it from the title when it stood
    // alone. Now that `_` sits to its left, that margin becomes a stray gap
    // between the two buttons — zero it. The minimize button's own
    // margin-right (2px, from .modal-minimize-btn) provides the gap.
    closeBtn.style.marginLeft = '0';
    closeBtn.style.flexShrink = '0';
  }
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    minimize(modalId);
  });
  if (closeBtn && closeBtn.parentNode) closeBtn.parentNode.insertBefore(btn, closeBtn);
  else header.appendChild(btn);
}

// ── Auto-wire fallback for modals not explicitly registered ──
// Maps modal-id → { rail btn id, sidebar btn id }. Used to auto-register any
// modal that gets swipe-dismissed so the rail/sidebar shows the badge and
// clicking the same button restores it. Tools that need rebuild-on-restore
// can still register explicitly with custom restoreFn/closeFn.
const _AUTO_WIRE = {
  'cookbook-modal':       { rail: 'rail-cookbook',  sidebar: 'tool-cookbook-btn' },
  'calendar-modal':       { rail: 'rail-calendar',  sidebar: 'tool-calendar-btn' },
  'gallery-modal':        { rail: 'rail-gallery',   sidebar: 'tool-gallery-btn' },
  'tasks-modal':          { rail: 'rail-tasks',     sidebar: 'tool-tasks-btn' },
  'doclib-modal':         { rail: 'rail-archive',   sidebar: 'tool-library-btn' },
  'memory-modal':         { rail: null,             sidebar: 'tool-memory-btn' },
  // `P9-06`. Opened from the Brain, a chat's skills pill or `ui_control`; no
  // button of its own, so a closed-window chip un-hides it.
  'skills-modal':         { rail: null,             sidebar: null },
  'notes-panel':          { rail: 'rail-notes',     sidebar: 'tool-notes-btn' },
  // Email already has its own #email-unread-dot inline next to the title —
  // don't add a second modalManager badge that lands at the right edge.
  'email-lib-modal':      { rail: null,             sidebar: null },
  'research-overlay':     { rail: 'rail-research',  sidebar: 'tool-research-btn' },
  'theme-modal':          { rail: null,             sidebar: 'tool-theme-btn' },
  // `B943`. Settings' doors are the rail gear and the sidebar cog, both of
  // which call `settingsModule.open()`. This named `tool-settings-btn`, which
  // no template renders, so a minimized Settings badged nothing, and the
  // capture-phase restore below never matched the cog: pressing it opened
  // Settings through `settings.js` and left the minimized state and its chip.
  'settings-modal':       { rail: 'rail-settings',  sidebar: 'user-bar-settings' },
  'compare-model-overlay':{ rail: 'rail-compare',   sidebar: 'tool-compare-btn' },
  'ge-shortcuts-modal':   { rail: null,             sidebar: null },
  // Prompt window opens from the overflow menu (no rail/sidebar button), but
  // wiring it here makes tab-down use the new .minimized-dock-chip instead of
  // the legacy .modal-dock-item.
  'custom-preset-modal':  { rail: null,             sidebar: null },
  // `P20-05`. Opened from a workstation tool card, Settings → Workstation and
  // the palette, all through `openWorkstationScreen` (`workstationScreen.js`);
  // no rail or sidebar button of its own.
  'workstation-screen-modal': { rail: null,         sidebar: null },
  // `P22-02`. The Workbench: the last of the sidebar's Tools and its rail twin
  // (`app.js`), and ⋮ → Workflow on a task card — all through
  // `workbench/workbench.js:openWorkbench`.
  'workbench-modal':      { rail: 'rail-workbench', sidebar: 'tool-workbench-btn' },
  // `P24-12`. Built by `agents/agentsWindow.js:openAgents`, which registers it.
  'agents-modal':         { rail: 'rail-agents',    sidebar: 'tool-agents-btn' },
  // `P25-06`. Opened from the + menu's *Browser*, `/browser` and a browser tool
  // card, through `browserWindow.js:openAgentBrowser`; no rail button of its own.
  'agent-browser-modal':  { rail: null,             sidebar: null },
  'design-modal':         { rail: null,             sidebar: null },   // `P26-04`
  'phone-modal':          { rail: null,             sidebar: null },   // `B1751`
  // Opened from the Apollo chat header (`assistant.js`), through
  // `apolloPane.js:openApolloPane`.
  'apollo-pane-modal':    { rail: null,             sidebar: null },
};

function _autoRegister(id) {
  if (_state.has(id)) return _state.get(id);
  const wire = _AUTO_WIRE[id];
  if (!wire) return null;
  // Default close: try to invoke the tool's own close button (so it tears down
  // properly), then hide as a fallback.
  register(id, {
    railBtnId: wire.rail,
    sidebarBtnId: wire.sidebar,
    closeFn: () => {
      const m = document.getElementById(id);
      if (!m) return;
      const closeBtn = m.querySelector('.close-btn, .modal-close, [data-close]');
      if (closeBtn) {
        closeBtn.click();
      } else {
        m.classList.add('hidden');
        m.style.display = 'none';
      }
    },
    restoreFn: () => {},
  });
  return _state.get(id);
}

// Watch the document for tool modals being added/shown and inject the `_`
// button next to the close button. We do NOT pre-register here — only inject
// the button. Registration happens when the modal is actually minimized,
// either via the `_` button click or via swipe-dismiss.
function _scanAndWire() {
  for (const id of Object.keys(_AUTO_WIRE)) {
    const modal = document.getElementById(id);
    if (!modal) continue;
    injectMinimizeButton(modal, id);
    _watchOpens(id, modal);   // `B721`
    if (_kept.has(id) && backStack.isOpenNow(id)) _forgetKept(id);   // `B1185`
  }
}
// `P23-07` (PERF-M-12). This was `setInterval(_scanAndWire, 1000)`: a wake-up
// a second for the life of the tab, hidden or not, and a window built between
// two ticks went up to a second without its `_`. Now the scan runs when the
// document changes in a way that can need it — a wired window or a
// `.modal-header` arrives, or something inside a header is replaced (a tool
// that rebuilds its header drops the `_` with it) — and never otherwise. A
// chat's streaming text adds no header and wakes nothing here.
const _WIRED_SELECTOR = Object.keys(_AUTO_WIRE).map(id => `#${id}`).concat('.modal-header').join(',');
function _mayNeedWiring(records) {
  for (const r of records) {
    let added = false;
    for (const n of r.addedNodes) {
      if (n.nodeType !== 1) continue;
      added = true;
      if ((n.matches && n.matches(_WIRED_SELECTOR)) || (n.querySelector && n.querySelector(_WIRED_SELECTOR))) return true;
    }
    if (added && r.target && r.target.closest && r.target.closest('.modal-header')) return true;
  }
  return false;
}
function _watchForWindows() {
  if (typeof MutationObserver === 'undefined' || !document.body) return;
  new MutationObserver(records => { if (_mayNeedWiring(records)) _scanAndWire(); })
    .observe(document.body, { childList: true, subtree: true });
}
// First scan after DOM ready, and the watch from then on.
if (document.readyState !== 'loading') {
  setTimeout(_scanAndWire, 100);
  _watchForWindows();
} else {
  document.addEventListener('DOMContentLoaded', () => { setTimeout(_scanAndWire, 100); _watchForWindows(); });
}

// `P23-06` (NAV-M-13). Swipe-down was two things: the Forge, Calendar and
// Email (and the per-mail readers) went to a dock chip through a
// `modal-dismissed` listener here, every other window was hidden without its
// own close, and the Forge's floating menus were swept by a second listener.
// Swipe-down is Back now — `ui.js` `swipeBack` closes the sheet the way its ×
// does — so the event, its minimise rule (`_SWIPE_DOWN_MINIMIZES`), the email
// split clean-up only that rule used, and the menu sweep (now in the swipe's
// own sweep) are gone. `_` minimises, on a phone too.

// Capture-phase intercept: if user clicks a sidebar/rail button whose
// associated modal is currently MINIMIZED, restore it and stop the click
// before the tool's own toggle handler runs (which would try to re-open or
// close it).
document.addEventListener('click', (e) => {
  const btn = e.target.closest('[id]');
  if (!btn) return;
  const btnId = btn.id;
  for (const [modalId, s] of _state.entries()) {
    if (!s.isMinimized) continue;
    if (s.btnIds.includes(btnId)) {
      restore(modalId);
      e.stopImmediatePropagation();
      e.preventDefault();
      return;
    }
  }
}, true);

// ── `B1586`: the agent's question is never under a window ────────────────
//
// At 1440×900 the agent browser (1040×780) and the Design window (980×820)
// lie over the chat column, and the agent asks its questions — may it open
// this page, write this file — in a card at the foot of that column: measured
// in Chromium, the window took the press on *Allow*. The person had to find
// the window's `_` to answer a question they could not see.
//
// So a question asked in the chat (`chatRenderer.renderAskUserCard`
// announces it, `pantheon:question-asked`) is answered here, by the one module
// that decides what is on screen: every window lying over the card — what
// `elementFromPoint` finds where the person would press, the test Chromium's
// own click makes — is minimised, the way its `_` does, and restored when the
// card goes (answered, dismissed or replaced). Nothing is restacked: the
// z-order stays the counter's (`toolWindowZOrder.js`). A window the person
// restores or closes in the meantime is theirs again and is not touched.
// The card is told which windows stepped aside (`detail.lowered`), so it can
// say so.

/** Window id -> the question element it was lowered for. */
const _loweredFor = new Map();

/** Where `el` will sit once `scrollIntoView({ block: 'nearest' })` settles:
 *  the chat scrolls smoothly, so the rect read now can still be on its way. */
function _settledRect(el) {
  const r = el.getBoundingClientRect();
  let dy = 0;
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    const cs = getComputedStyle(p);
    if (!/(auto|scroll|overlay)/.test(cs.overflowY) || p.scrollHeight <= p.clientHeight) continue;
    const c = p.getBoundingClientRect();
    if (r.bottom > c.bottom) dy = Math.min(r.bottom - c.bottom, r.top - c.top);
    else if (r.top < c.top) dy = r.top - c.top;
    break;
  }
  return { left: r.left, right: r.right, top: r.top - dy, bottom: r.bottom - dy, dy };
}

/** The window `node` is in, as this manager knows windows: a child of the
 *  body it has registered or wires itself — so only a window it can lower. */
function _windowOf(node) {
  for (let n = node; n && n !== document.body; n = n.parentElement) {
    if (n.parentElement === document.body) {
      return (n.id && (_state.has(n.id) || Object.prototype.hasOwnProperty.call(_AUTO_WIRE, n.id))) ? n : null;
    }
  }
  return null;
}

/** The ids of the windows lying over `el` where a person would press it: its
 *  buttons, and its middle. */
export function windowsOver(el) {
  if (!el || !el.isConnected || typeof document.elementFromPoint !== 'function') return [];
  const settled = _settledRect(el);
  const points = [];
  const add = (r) => points.push([(r.left + r.right) / 2, (r.top + r.bottom) / 2 - settled.dy]);
  el.querySelectorAll('button').forEach((b) => add(b.getBoundingClientRect()));
  points.push([(settled.left + settled.right) / 2, (settled.top + settled.bottom) / 2]);
  const ids = [];
  for (const [x, y] of points) {
    if (!(x >= 0 && y >= 0 && x < window.innerWidth && y < window.innerHeight)) continue;
    const hit = document.elementFromPoint(x, y);
    const win = hit && !el.contains(hit) && _windowOf(hit);
    // The window the question is asked in (a Compare pane's) is not over it.
    if (win && win.id && !win.contains(el) && !ids.includes(win.id)) ids.push(win.id);
  }
  return ids;
}

function _restoreWhatStoodAsideFor(question) {
  for (const [id, q] of [..._loweredFor]) {
    if (q !== question) continue;
    _loweredFor.delete(id);
    if (isMinimized(id)) restore(id);
  }
}

function _watchTheQuestion(question) {
  const parent = question.parentNode;
  if (!parent || typeof MutationObserver === 'undefined') return;
  const obs = new MutationObserver(() => {
    if (question.isConnected) return;
    obs.disconnect();
    // A card replaced by the agent's next question hands its windows on
    // (`questionAsked` below ran first); what is left was lowered for this one.
    _restoreWhatStoodAsideFor(question);
  });
  obs.observe(parent, { childList: true });
}

/** `B1586`. A question was put on screen: lower what lies over it.
 *  Returns the labels of the windows lowered, for the card to say. */
export function questionAsked(question) {
  if (!question || !question.isConnected) return [];
  // A window still lowered for a question that has gone stays lowered for
  // this one: the agent is still asking (one card replaces the last).
  for (const [id, q] of _loweredFor) {
    if (!q.isConnected) _loweredFor.set(id, question);
  }
  for (const id of windowsOver(question)) {
    if (minimize(id)) _loweredFor.set(id, question);
  }
  const mine = [..._loweredFor].filter(([, q]) => q === question).map(([id]) => id);
  if (mine.length) _watchTheQuestion(question);
  return mine.map(labelOf);
}

if (typeof document !== 'undefined') {
  document.addEventListener('pantheon:question-asked', (e) => {
    const d = e && e.detail;
    if (!d || !d.card) return;
    const lowered = questionAsked(d.card);
    if (Array.isArray(d.lowered)) d.lowered.push(...lowered);
  });
  // Restored by the person (its chip, its door) while the question waits:
  // it is theirs again, and answering the question leaves it where it is.
  window.addEventListener('pantheon:modal-opened', (e) => {
    const id = e && e.detail && e.detail.id;
    if (id) _loweredFor.delete(id);
  });
}

export default { register, unregister, isRegistered, isMinimized, minimize, restore, toggle, close,
  injectMinimizeButton, setBackgroundWork, getBackgroundWork, listBackgroundWork, onBackgroundWork,
  openClosedWindow,
  listWindows, showWindow, windowState, doorShown, closeWindow, raiseWindow, drawBackButton,
  focusWindowHandle, tabHooks, setTabHooks, labelOf, questionAsked, windowsOver };
