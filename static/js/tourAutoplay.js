// SPDX-License-Identifier: AGPL-3.0-or-later
// tourAutoplay.js — offer a tool walkthrough the first time its window
// opens. Only an explicit Start can run it. The general /tour is available
// on demand on any screen size, independent of first-run preferences.
//
// Pairs with the existing tourHints.js (which shows a single global "drag
// title bar to snap" hint). Tours are richer per-feature walkthroughs.
//
// Mobile is excluded — tours position halos by rect math that doesn't fit
// the bottom-sheet layout cleanly.
//
// This was switched off between 2025 and 2026-09-08 with the note "Disabled for
// v1 stability: opening ordinary app windows must never auto-spawn tour
// overlays or interfere with close/backdrop behavior", and nobody recorded what
// the instability was. `P3-10b` found it, and it was not the overlays:
// `handleSlashCommand` echoes the command as a **user message and persists it**,
// and `_persistMsg` materialises a pending session when there is none — so
// opening Settings for the first time on a fresh install created a chat in the
// sidebar containing `/tour-settings`, a command the user never typed. Firing a
// tour is now explicitly `{ echo: false, persist: false }`.
//
// Four gates decide whether a tour may play, and three of them deliberately do
// **not** mark the tour seen, so a walkthrough skipped because the moment was
// wrong is still waiting the next time the moment is right:
//
//   preference   the user turned first-run tours off (Settings → Appearance)
//   mobile       the header has always claimed this and never implemented it
//   composer     there is a draft in the chat box — every tour begins by
//                clearing it, which is right when you typed the command there
//                and is destroying your work when you did not
//   setup        the first-run setup wizard owns the screen
//
// Only the preference gate marks nothing and re-reads live, so turning tours
// back on in Settings takes effect without a reload.

import { handleSlashCommand, getSetupMode } from './slashCommands.js?v=20261009approvalcensus';
import uiModule from './ui.js';

// Modal id → slash command to fire (without the leading "/"). Add to this
// map when a new feature picks up a `tour-*` command.
const TOUR_FOR_MODAL = {
  'doclib-modal':           'tour-library',
  'cookbook-modal':         'tour-cookbook',
  'research-overlay':       'tour-research',
  'compare-model-overlay':  'tour-compare',
  'theme-modal':            'tour-theme',
  'settings-modal':         'tour-settings',
  'gallery-modal':          'tour-gallery',
};

const SEEN_KEY = (tour) => `pantheon-tour-autoplay-seen-${tour}`;

// Settings → Appearance writes this into the shared UI-preferences map that
// `app.js` owns (`loadUIVis`/`saveUIVis`). Read through the same key here, at
// fire time rather than at boot, so switching tours off takes effect at once.
// Absent means on: a preference nobody has expressed is the default, and the
// default for onboarding is that it happens.
export const TOURS_ENABLED_KEY = 'first-run-tours';
const UI_VIS_STORAGE_KEY = 'pantheon-ui-visibility';

// The one width the product agrees on (`B50` / `P3-07`).
const MOBILE_MAX_WIDTH = 768;

export function toursEnabled() {
  try {
    const raw = localStorage.getItem(UI_VIS_STORAGE_KEY);
    if (!raw) return true;
    return JSON.parse(raw)[TOURS_ENABLED_KEY] !== false;
  } catch (_) {
    return true;
  }
}

/** `P23-05` (COPY-M-6). The two hints a person meets first — the drag-to-snap
 *  hint (`tourHints.js` `HINT_SEEN_KEY`) and the Notes first-open hint
 *  (`notes.js` `NOTES_FIRST_OPEN_HINT_KEY`) — are not tours, but the switch says
 *  *first-run tours* and *Replay* says *again*, so both govern them: they ask
 *  `window.pantheonToursEnabled` (set below) before showing, and Replay clears
 *  their keys. The keys are written in those two modules;
 *  `tests/test_the_hints_obey_the_tours_switch.py` holds the three equal. */
export const HINT_KEYS = Object.freeze([
  'pantheon-hint-drag-to-snap-seen',
  'pantheon-notes-first-open-hint-v1',
  'pantheon-hint-phone-controls-v1',
]);

/** Clears every per-tour marker, so the walkthroughs play again — and the
 *  first-open hints with them. */
export function resetSeenTours() {
  Object.values(TOUR_FOR_MODAL).forEach(tour => {
    try { localStorage.removeItem(SEEN_KEY(tour)); } catch (_) {}
  });
  HINT_KEYS.forEach(key => {
    try { localStorage.removeItem(key); } catch (_) {}
  });
}

function _composerHasDraft() {
  const el = document.getElementById('message');
  return !!(el && String(el.value || '').trim());
}

function _isMobile() {
  return window.innerWidth <= MOBILE_MAX_WIDTH;
}

let _initialized = false;
// `audit-P1-tours`. The modal the running tour is anchored to. Closing it, or
// opening another tool over it, ends the tour so its tip and glowing outline do
// not linger on the next destination.
let _activeTourModalId = null;
const _queued = new WeakSet();
let _offered = null;

function _dropOffer() {
  const close = _offered?.close;
  _offered = null;
  // A subsequent toast owns its own controls.
  if (close?.isConnected) close.click();
}

function _offerTour(input, title, start) {
  const id = _activeTourModalId;
  if (!id || input !== '/' + TOUR_FOR_MODAL[id]) return false;
  const modal = document.getElementById(id);
  if (!_isVisible(modal)) return true;
  const toast = document.getElementById('toast');
  if (toast?.classList.contains('show')) return true;
  // Put the invitation on the side away from the window's controls.
  // The action leaves with this toast, so the next notice gets its normal position.
  const controls = modal.querySelector('.modal-header .close-btn, .modal-close, .notes-pane-header, .research-pane-header');
  const bounds = (controls || modal).getBoundingClientRect();
  uiModule.showToast(title.split(':')[0], {
    action: 'Start tour', duration: 9000,
    onAction() {
      _offered = null;
      if (!modal.isConnected || !_isVisible(modal) || !toursEnabled() || _tourActive() || _isMobile() ||
          _composerHasDraft() || getSetupMode()) return;
      _activeTourModalId = id;
      start();
    },
  });
  const action = toast?.querySelector('button:not(.toast-close-btn)');
  if (action) action.dataset.tourEdge = bounds.left + bounds.right >= window.innerWidth ? 'left' : 'right';
  _offered = { modal, close: toast?.querySelector('.toast-close-btn') };
  return true;
}
// Suppress re-fire if a tour is already active or another modal opens while
// we're mid-tour. The slash command itself adds `body.tour-active` for the
// duration of its halos.
function _tourActive() {
  return document.body.classList.contains('tour-active');
}

function _isVisible(el) {
  if (!el || el.classList.contains('hidden')) return false;
  if (el.style.display === 'none') return false;
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0;
}

async function _maybeFire(modal) {
  const id = modal.id;
  const tour = TOUR_FOR_MODAL[id];
  if (!tour) return;
  if (_offered && _offered.modal !== modal) _dropOffer();
  if (_tourActive()) {
    try { window.cancelActiveTour?.('modal-opened'); } catch (_) {}
    _activeTourModalId = null;
    return;
  }
  // The three "wrong moment" gates. None of them marks the tour seen — a
  // walkthrough skipped because the window was narrow, or because there was a
  // half-written message in the composer, is one the user has still never had.
  if (!toursEnabled()) return;
  if (_isMobile()) return;
  if (_composerHasDraft()) return;
  try { if (getSetupMode()) return; } catch (_) {}
  let seen = false;
  try { seen = localStorage.getItem(SEEN_KEY(tour)) === '1'; } catch (_) {}
  if (seen) return;
  if (_queued.has(modal)) return;
  _queued.add(modal);
  setTimeout(() => {
    _queued.delete(modal);
    // A tool may have closed, a draft may have arrived or the preference
    // may have changed during the opening transition. Do not burn the offer.
    if (modal.isConnected === false || !_isVisible(modal) || !toursEnabled() ||
        _isMobile() || _composerHasDraft() || _tourActive() || getSetupMode()) return;
    try {
      if (localStorage.getItem(SEEN_KEY(tour)) === '1') return;
      localStorage.setItem(SEEN_KEY(tour), '1');
    } catch (_) {}
    try {
      // Not conversation: no echoed command, nothing written to the session.
      _activeTourModalId = id;   // `audit-P1-tours`: what this tour is anchored to
      handleSlashCommand('/' + tour, { echo: false, persist: false });
    } catch (e) {
      // If firing fails we don't unmark — re-attempting on every modal open
      // would be more annoying than a missed tour. User can run `/tour-x`
      // manually from the chat input.
      // eslint-disable-next-line no-console
      console.warn(`Tour autoplay failed for ${id}:`, e);
    }
  }, 400);
}

function _watchModals() {
  if (typeof MutationObserver === 'undefined') return;
  const observer = new MutationObserver((muts) => {
    for (const m of muts) {
      if (m.attributeName !== 'class' && m.attributeName !== 'style') continue;
      const el = m.target;
      if (!(el instanceof HTMLElement)) continue;
      if (!(el.id in TOUR_FOR_MODAL)) continue;
      const wasHidden = !m.oldValue
        || /\bhidden\b/.test(m.oldValue)
        || /display:\s*none/.test(m.oldValue);
      if (wasHidden && _isVisible(el)) _maybeFire(el);
    }
  });
  // Observe each known target if it exists at boot…
  Object.keys(TOUR_FOR_MODAL).forEach(id => {
    const el = document.getElementById(id);
    if (el) {
      observer.observe(el, {
        attributes: true,
        attributeOldValue: true,
        attributeFilter: ['class', 'style'],
      });
    }
  });
  // …and also for any matching modal added later (research overlay is
  // appended on demand, for example).
  const docObserver = new MutationObserver((muts) => {
    if (_offered && !_offered.modal.isConnected) _dropOffer();
    for (const m of muts) {
      m.addedNodes.forEach(node => {
        if (!(node instanceof HTMLElement)) return;
        if (node.id in TOUR_FOR_MODAL) {
          observer.observe(node, {
            attributes: true,
            attributeOldValue: true,
            attributeFilter: ['class', 'style'],
          });
          if (_isVisible(node)) _maybeFire(node);
        }
      });
    }
  });
  docObserver.observe(document.body, { childList: true, subtree: false });

  // `audit-P1-tours`. Any `.modal` visibility change, while a tour is running:
  // the anchor closing, or another tool opening over it, ends the tour. This is
  // separate from the fire path above (which only watches tour-target modals),
  // because the destination a stale halo lands on is often NOT a tour target.
  const cancelObserver = new MutationObserver((muts) => {
    if (_offered && !_offered.close?.closest('#toast.show')) _offered = null;
    if (_offered && (!_isVisible(_offered.modal) ||
        muts.some(m => m.target !== _offered.modal && m.target.classList?.contains('modal') &&
          /\bhidden\b/.test(m.oldValue || '') && _isVisible(m.target)))) _dropOffer();
    if (!_tourActive()) { _activeTourModalId = null; return; }
    for (const m of muts) {
      if (m.attributeName !== 'class' && m.attributeName !== 'style') continue;
      const el = m.target;
      if (!(el instanceof HTMLElement) || !el.classList.contains('modal')) continue;
      const wasHidden = !m.oldValue || /\bhidden\b/.test(m.oldValue) || /display:\s*none/.test(m.oldValue);
      const nowVisible = _isVisible(el);
      // The anchor was closed.
      if (el.id && el.id === _activeTourModalId && !nowVisible) {
        try { window.cancelActiveTour?.('anchor-closed'); } catch (_) {}
        _activeTourModalId = null;
        return;
      }
      // Another tool opened over the running tour.
      if (wasHidden && nowVisible && el.id !== _activeTourModalId) {
        try { window.cancelActiveTour?.('other-modal-opened'); } catch (_) {}
        _activeTourModalId = null;
        return;
      }
    }
  });
  cancelObserver.observe(document.body, {
    attributes: true, attributeOldValue: true, attributeFilter: ['class', 'style'], subtree: true,
  });
}

// Settings → Appearance carries the "Show again" button next to the tours
// toggle. It is bound here rather than in `settings.js` because this module
// owns the markers it clears, and because importing this file from there would
// close a cycle: settings.js -> tourAutoplay.js -> slashCommands.js ->
// settings.js. `P3-11` is this project's record of what module-identity trouble
// costs, so the cycle is worth one comment in each file to avoid.
function _bindReplayButton() {
  const btn = document.getElementById('set-replay-tours');
  if (!btn || btn.dataset.tourReplayBound === '1') return;
  btn.dataset.tourReplayBound = '1';
  btn.addEventListener('click', () => {
    resetSeenTours();
    // Resetting while the preference is off would clear the markers and show
    // nothing, which reads as a broken button. Turn tours back on, through the
    // checkbox, so the preference is saved by the handler that owns it.
    const toggle = document.querySelector('[data-ui-key="' + TOURS_ENABLED_KEY + '"]');
    if (toggle && !toggle.checked) {
      toggle.checked = true;
      toggle.dispatchEvent(new Event('change', { bubbles: true }));
    }
    try { uiModule?.showToast?.('Tours reset. Open a tool to see its tour.'); } catch (_) {}
  });
}

export function init() {
  // The observers go on once — a second set fires every tour twice. The
  // button binding must NOT sit behind that latch: this module can be imported
  // before the Settings markup exists, and then the single call that would
  // have bound it is the one that returned early. `_bindReplayButton` carries
  // its own guard, so calling `init()` again is safe and does the right thing.
  if (!_initialized) {
    _initialized = true;
    window.pantheonOfferTour = _offerTour;
    document.addEventListener('click', e => {
      const tourOpener = e.target.closest?.('#welcome-tour, #set-start-tour');
      if (!tourOpener) return;
      _dropOffer();
      handleSlashCommand('/tour', { tourOpener });
    });
    document.addEventListener('change', e => {
      if (e.target.dataset?.uiKey === TOURS_ENABLED_KEY && !e.target.checked) _dropOffer();
    });
    // The observers are always attached; `_maybeFire` decides. Gating here
    // instead would freeze the preference at page load, so a user who turned
    // tours back on would have to reload to see one.
    _watchModals();
  }
  _bindReplayButton();
}

if (typeof window !== 'undefined') {
  // The hints' modules (`tourHints.js`, `notes.js`) read the switch through
  // this, not by importing this module: it imports `slashCommands.js`, and a
  // hint must not pull the command table in (or into a node sandbox).
  try { window.pantheonToursEnabled = toursEnabled; } catch (_) {}
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
}

export default { init, toursEnabled, resetSeenTours, TOURS_ENABLED_KEY, HINT_KEYS };
