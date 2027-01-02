// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/ui.js

/**
 * UI utilities for toasts, modals, scrolling, and user feedback
 */

import themeModule from './theme.js';
import * as Modals from './modalManager.js?v=20261009census';
import spinnerModule from './spinner.js';
import { registerMenuDismiss, dismissTopMenu, dismissOrRemove } from './escMenuStack.js';
import { nextToolWindowZ, topToolWindowZ, toolWindowZ } from './toolWindowZOrder.js';
import { prefersReducedMotion, scrollBehavior, whenShut } from './motion.js';
import { esc } from './util/escapeHtml.js';
import backStack from './backStack.js';
import * as pages from './pages.js';   // `B3000`

let toastEl = null;
let autoScrollEnabled = true;
let hoveredToggleCard = null;
let hoveredToggleWindow = null;
let hoveredDockChip = null;
let _lastPointerClientX = null;
let _lastPointerClientY = null;

// Smooth scroll state
let _scrollRafId = null;
let _scrollBox = null;

function _isTextEditingTarget(target) {
  const el = target && target.nodeType === 1 ? target : target?.parentElement;
  return !!(el && el.closest('input, textarea, select, [contenteditable="true"], [contenteditable=""]'));
}

function _targetEl(target) {
  return target && target.nodeType === 1 ? target : target?.parentElement || null;
}

const SPACE_CARD_SELECTOR = [
  '#email-lib-modal .doclib-card',
  '#doclib-modal .doclib-card',
  '#doclib-modal .doclib-chat-row',
  '#memory-modal .doclib-card',
  '#tasks-modal .task-card',
  '#tasks-modal .task-log-row',
  '#research-overlay [data-job-id]',
  '#cookbook-modal .doclib-card',
  '.email-reader-tab-modal .doclib-card',
  '.email-window-modal .doclib-card',
].join(', ');

const SPACE_BLOCKED_SELECTOR = [
  'button',
  'a',
  'input',
  'textarea',
  'select',
  '[contenteditable="true"]',
  '[contenteditable=""]',
  '.recipient-chip',
  '.doclib-card-dropdown',
  '.email-card-dropdown',
  '.task-log-row-actions',
  '.modal-header',
].join(', ');

function _visibleModalForSpace(win) {
  const modal = win?.closest?.('.modal[id]');
  if (!modal || modal.classList.contains('hidden') || modal.classList.contains('modal-minimized')) return null;
  return modal;
}

function _isSpaceVisible(el) {
  if (!el || !document.contains(el)) return false;
  if (el.closest?.('.modal.hidden, .modal.modal-minimized, [hidden]')) return false;
  return true;
}

function _spaceWindowId(win) {
  if (!win || !document.contains(win)) return null;
  const modal = _visibleModalForSpace(win);
  if (modal && Modals.isRegistered(modal.id)) return modal.id;
  if (win.closest?.('.doc-editor-pane') && Modals.isRegistered('doc-panel') && !Modals.isMinimized('doc-panel')) return 'doc-panel';
  return null;
}

function _containsPointer(el) {
  if (!el || _lastPointerClientX == null || _lastPointerClientY == null) return false;
  const r = el.getBoundingClientRect();
  return _lastPointerClientX >= r.left && _lastPointerClientX <= r.right
    && _lastPointerClientY >= r.top && _lastPointerClientY <= r.bottom;
}

function _spaceIsBlocked(e, surface) {
  const target = _targetEl(e.target);
  if (!target) return false;
  if (_isTextEditingTarget(target)) return !surface || surface.contains(target);
  const blocked = target.closest?.(SPACE_BLOCKED_SELECTOR);
  return !!(blocked && (!surface || surface.contains(blocked)));
}

function _activateSpaceCard(card) {
  if (!card || !document.contains(card)) return false;
  if (card.matches('#tasks-modal .task-card')) {
    const titleRow = card.querySelector('.memory-item-title')?.closest('div');
    if (titleRow) {
      titleRow.click();
      return true;
    }
  }
  card.dataset.spaceToggle = '1';
  card.click();
  setTimeout(() => {
    try { delete card.dataset.spaceToggle; } catch {}
  }, 0);
  return true;
}

function _initHoverCardSpaceToggle() {
  if (document._pantheonHoverCardSpaceToggle) return;
  document._pantheonHoverCardSpaceToggle = true;
  document.addEventListener('pointerover', (e) => {
    _lastPointerClientX = e.clientX;
    _lastPointerClientY = e.clientY;
    const chip = e.target?.closest?.('.minimized-dock-chip[data-modal-id]');
    if (chip) hoveredDockChip = chip;
    const card = e.target?.closest?.(SPACE_CARD_SELECTOR);
    if (card) hoveredToggleCard = card;
    const win = e.target?.closest?.('.modal:not(.hidden):not(.modal-minimized) .modal-content, .doc-editor-pane');
    if (win) hoveredToggleWindow = win;
  }, true);
  document.addEventListener('pointermove', (e) => {
    _lastPointerClientX = e.clientX;
    _lastPointerClientY = e.clientY;
  }, true);
  document.addEventListener('pointerout', (e) => {
    const next = e.relatedTarget;
    if (hoveredDockChip && (!next || !hoveredDockChip.contains(next))) hoveredDockChip = null;
    if (hoveredToggleCard && (!next || !hoveredToggleCard.contains(next))) hoveredToggleCard = null;
    if (hoveredToggleWindow && (!next || !hoveredToggleWindow.contains(next))) hoveredToggleWindow = null;
  }, true);
  document.addEventListener('keydown', (e) => {
    if (e.code !== 'Space' || e.repeat) return;
    if (hoveredToggleCard && _isSpaceVisible(hoveredToggleCard)) {
      if (_spaceIsBlocked(e, hoveredToggleCard)) return;
      e.preventDefault();
      _activateSpaceCard(hoveredToggleCard);
      return;
    }
    if (hoveredDockChip && document.contains(hoveredDockChip)) {
      if (_spaceIsBlocked(e, hoveredDockChip)) return;
      const id = hoveredDockChip.dataset.modalId;
      if (id && Modals.isRegistered(id)) {
        e.preventDefault();
        Modals.restore(id);
      }
      return;
    }
    const id = _spaceWindowId(hoveredToggleWindow);
    if (!id) return;
    if (_spaceIsBlocked(e, hoveredToggleWindow)) return;
    e.preventDefault();
    Modals.minimize(id);
  }, true);
}

_initHoverCardSpaceToggle();

/**
 * Copy text to clipboard
 */
// `B59`. One clipboard mechanism, `execCommand` first — and the order is the
// whole row.
//
// **The browser only lets a page write the clipboard while it is still inside
// the user's gesture.** An `await` ends that: the continuation after it runs in
// a microtask, by which time the gesture is over. So a helper that tries
// `navigator.clipboard.writeText` first and falls back in its `catch` has put
// the reliable path on the far side of the thing that makes it unreliable.
//
// The analysis, because the fix is otherwise a coin flip. **Over plain `http`
// on a LAN — which `Law 17` calls the normal way to reach this app —
// `navigator.clipboard` is `undefined`**, so the property access throws
// *synchronously*, the `catch` runs inside the gesture, and the old order
// happened to work. It costs something only in a **secure** context where
// `writeText` *rejects* rather than throwing: there the `catch` is a microtask
// and the gesture is gone. So this was never broken on the deployment that
// matters — it was right by accident, in an order another file in this repo
// already documents as backwards.
//
// This function is `async` and still synchronous where it counts: an async
// body runs to its first `await`, and the `execCommand` work is all before
// one. `tests/harness/copy_text.js` calls it without awaiting and asserts the
// copy already happened, which is the only way to check that property.
export async function copyText(text) {
  const value = String(text ?? '');
  let ok = false;
  // `ta` is declared out here so `finally` can reach it. Found by the harness:
  // with `ta.remove()` as the last statement of the `try`, an `execCommand`
  // that **throws** — a permissions policy can — skipped the removal and left
  // an off-screen textarea in the DOM, one per failed copy, forever.
  let ta = null;
  try {
    ta = document.createElement('textarea');
    ta.value = value;
    // Off-screen but not `display:none` — a hidden element cannot be selected,
    // and `font-size:16px` stops iOS zooming to the focused field.
    ta.style.cssText =
      'position:fixed;top:0;left:0;width:1px;height:1px;padding:0;border:0;'
      + 'opacity:0;font-size:16px;';
    ta.setAttribute('readonly', 'readonly');
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    try { ta.setSelectionRange(0, value.length); } catch (_) { /* not text-like */ }
    ok = !!(document.execCommand && document.execCommand('copy'));
  } catch (_) { /* fall through to the async path */ }
  finally { try { if (ta) ta.remove(); } catch (_) { /* already gone */ } }
  // Backup, and only a backup. Guarded on `isSecureContext` rather than left to
  // throw, so the failure is a branch rather than an exception.
  if (!ok && navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(value);
      ok = true;
    } catch (_) { /* both paths refused */ }
  }
  return ok;
}

// The toasting wrapper, kept because thirteen callers use it and expect the
// toast (`Law 1`). New callers that do their own messaging use `copyText`.
export async function copyToClipboard(text) {
  const ok = await copyText(text);
  showToast(ok ? 'Copied' : 'Copy failed');
  return ok;
}

// Wire swipe-to-dismiss on the shared toast element. Runs once, the first
// time a toast is shown. Tracks horizontal touch drag; if the user drags
// more than DISMISS_PX, the toast slides off in the drag direction and
// hides early. Anything less snaps back. Desktop unaffected (touch
// listeners only fire from a touchscreen — mouse is handled by the
// existing × button and auto-hide timer).
function _wireToastSwipe(el) {
  if (!el || el._swipeWired) return;
  el._swipeWired = true;
  const DISMISS_PX = 70;
  let startX = 0, currentX = 0, swiping = false;
  el.addEventListener('touchstart', (e) => {
    if (!el.classList.contains('show')) return;
    const t = e.touches[0];
    if (!t) return;
    startX = t.clientX;
    currentX = t.clientX;
    swiping = true;
    // Kill the slide-in transition mid-flight so the touch tracks the
    // finger 1:1 instead of fighting a still-running animation.
    el.style.transition = 'none';
  }, { passive: true });
  el.addEventListener('touchmove', (e) => {
    if (!swiping) return;
    const t = e.touches[0];
    if (!t) return;
    currentX = t.clientX;
    const dx = currentX - startX;
    el.style.transform = `translateX(${dx}px)`;
    // Fade as the toast leaves the rest position — visual cue for
    // approaching the dismiss threshold.
    el.style.opacity = String(Math.max(0.2, 1 - Math.abs(dx) / 200));
  }, { passive: true });
  const endSwipe = () => {
    if (!swiping) return;
    swiping = false;
    const dx = currentX - startX;
    // Restore the transition so the next mutation animates.
    el.style.transition = '';
    if (Math.abs(dx) > DISMISS_PX) {
      // Fling off in the drag direction, then hide.
      el.style.transform = `translateX(${dx > 0 ? '120%' : '-120%'})`;
      el.style.opacity = '0';
      clearTimeout(el._hideTimer);
      setTimeout(() => {
        el.classList.remove('show');
        el.classList.add('exiting');
        el.style.transform = '';
        el.style.opacity = '';
      }, 180);
    } else {
      // Snap back to rest.
      el.style.transform = '';
      el.style.opacity = '';
    }
  };
  el.addEventListener('touchend', endSwipe);
  el.addEventListener('touchcancel', endSwipe);
}

/**
 * Show success toast message
 */
export function showToast(msg, durationOrOpts) {
  if (!toastEl) {
    toastEl = document.getElementById('toast');
  }
  _wireToastSwipe(toastEl);
  toastEl.textContent = '';
  toastEl.classList.remove('error');

  let duration = 1200, actionLabel = null, onAction = null, actionHint = null, actionIcon = null, leadingIcon = null;
  if (typeof durationOrOpts === 'object' && durationOrOpts) {
    duration = durationOrOpts.duration || 5000;
    actionLabel = durationOrOpts.action;
    onAction = durationOrOpts.onAction;
    actionHint = durationOrOpts.actionHint || null;
    actionIcon = durationOrOpts.actionIcon || null;
    leadingIcon = durationOrOpts.leadingIcon || null;
  } else if (typeof durationOrOpts === 'number') {
    duration = durationOrOpts;
  }

  const textSpan = document.createElement('span');
  if (leadingIcon === 'check') {
    const icon = document.createElement('span');
    icon.className = 'toast-checkmark';
    icon.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';
    toastEl.appendChild(icon);
  } else if (leadingIcon === 'spinner') {
    const wp = spinnerModule.createWhirlpool(14);
    const icon = wp.element;
    icon.classList.add('toast-whirlpool');
    icon.style.cssText = 'width:14px;height:14px;margin:0 8px 0 0;display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;';
    toastEl.appendChild(icon);
  }
  textSpan.textContent = msg;
  toastEl.appendChild(textSpan);

  if (actionLabel && onAction) {
    // Wrap the action in a small column so we can stack a Ctrl-Z-style hint
    // directly under the button.
    const stack = document.createElement('span');
    stack.className = 'toast-action-stack';
    stack.style.cssText = 'display:inline-flex;flex-direction:column;align-items:center;gap:1px;margin-left:10px;line-height:1;';

    const btn = document.createElement('button');
    if (actionIcon) {
      btn.innerHTML = `<span style="display:inline-flex;align-items:center;gap:5px;">${actionIcon}<span></span></span>`;
      btn.querySelector('span span').textContent = actionLabel;
    } else {
      btn.textContent = actionLabel;
    }
    // `white-space:nowrap` (`B1194`): a two-word action ("Open archive") broke
    // onto two lines beside a long sentence; the sentence wraps, the button not.
    btn.style.cssText = 'padding:2px 10px;border:1px solid var(--fg);border-radius:4px;background:none;color:var(--fg);cursor:pointer;font-size:12px;pointer-events:auto;display:inline-flex;align-items:center;white-space:nowrap;';
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      e.preventDefault();
      toastEl.classList.remove('show');
      onAction();
    });
    stack.appendChild(btn);

    if (actionHint && window.innerWidth > 768) {
      const hint = document.createElement('span');
      hint.textContent = actionHint;
      hint.style.cssText = 'font-size:9px;opacity:0.55;letter-spacing:0.4px;text-transform:uppercase;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;margin-top:1px;pointer-events:none;';
      stack.appendChild(hint);
    }

    toastEl.appendChild(stack);
    toastEl.style.pointerEvents = 'auto';
  } else {
    toastEl.style.pointerEvents = '';
  }

  // Close button for all toasts — dismiss without waiting for timeout.
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'toast-close-btn';
  closeBtn.setAttribute('aria-label', 'Dismiss');
  closeBtn.title = 'Dismiss';
  closeBtn.textContent = '×';
  closeBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    e.preventDefault();
    clearTimeout(toastEl._hideTimer);
    toastEl.classList.add('exiting');
    toastEl.classList.remove('show');
    toastEl.style.pointerEvents = '';
  });
  toastEl.appendChild(closeBtn);

  // Pin to top-right via CSS — clear any legacy inline overrides so the
  // slide-in-from-right / slide-out-to-left transition can run cleanly.
  toastEl.style.left = '';
  toastEl.style.transform = '';
  toastEl.classList.remove('exiting');
  toastEl.classList.add('show');
  clearTimeout(toastEl._hideTimer);
  toastEl._hideTimer = setTimeout(() => {
    // Add `exiting` so the CSS rule slides it off to the LEFT instead of
    // back to the right (where it came from). We piggyback on the same
    // .toast base; .exiting overrides the resting transform.
    toastEl.classList.add('exiting');
    toastEl.classList.remove('show');
    // Reset pointer-events so an action-toast (which sets it to 'auto'
    // for its clickable button) doesn't leave the toast intercepting
    // clicks after it's slid away. Was previously only cleared on the
    // NEXT plain toast, so a lingering action-toast could appear to
    // "lock" interaction near the top-right.
    toastEl.style.pointerEvents = '';
  }, duration);
}

/**
 * Show error toast message
 */
export function showError(msg) {
  if (!toastEl) {
    toastEl = document.getElementById('toast');
  }
  _wireToastSwipe(toastEl);
  toastEl.textContent = '';
  toastEl.classList.add('error');
  toastEl.style.left = '';
  toastEl.style.transform = '';
  toastEl.classList.remove('exiting');
  toastEl.classList.add('show');
  clearTimeout(toastEl._hideTimer);

  const textSpan = document.createElement('span');
  textSpan.textContent = msg;
  toastEl.appendChild(textSpan);

  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'toast-close-btn';
  closeBtn.setAttribute('aria-label', 'Dismiss');
  closeBtn.title = 'Dismiss';
  closeBtn.textContent = '×';
  closeBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    e.preventDefault();
    clearTimeout(toastEl._hideTimer);
    toastEl.classList.add('exiting');
    toastEl.classList.remove('show');
    toastEl.style.pointerEvents = '';
  });
  toastEl.appendChild(closeBtn);

  toastEl._hideTimer = setTimeout(() => {
    toastEl.classList.add('exiting');
    toastEl.classList.remove('show');
  }, 6000);
}

/**
 * Name the files a partial `POST /api/upload` batch refused.
 *
 * `B03`. That endpoint used to fail the whole request when any file was
 * rejected. It now answers **200** with `{files: [...], rejected: [{name,
 * status, error}]}` and keeps the files that did land — so every caller
 * written against "2xx means all of them landed" silently discards the
 * `rejected` half. Six frontend call sites read the response; none reads
 * `rejected`. Two of them can reach the partial path (the chat composer and
 * the markdown image insert); the other four post a single file, and a
 * single-file batch with nothing written re-raises the original status
 * instead, so they cannot.
 *
 * This lives here, once, rather than at each of those two sites: the message
 * is about a response shape the server owns, and two hand-built versions of it
 * are how the composer and the editor end up telling a user different things
 * about the same refusal (`Law 13`).
 *
 * @param {Array<{name?: string, status?: number, error?: string}>} rejected
 * @param {{suffix?: string}} [opts] extra clause appended after the reason —
 *        each caller says what it did with the files that DID land.
 * @returns {number} how many rejections were surfaced (0 = nothing shown).
 */
export function showUploadRejections(rejected, opts = {}) {
  const list = (Array.isArray(rejected) ? rejected : []).filter(Boolean);
  if (!list.length) return 0;
  // Name them. The row's own Verify is "drop 30 files, see a message naming
  // the 5 that did not upload" — the names ARE the message, a count alone
  // does not tell the user which chip to retry. Capped at five because the
  // composer allows ten files and ten filenames in a toast is a wall nobody
  // reads; the remainder is counted, never dropped.
  const MAX_NAMED = 5;
  const names = list.map(r => (r && r.name) || 'unnamed file');
  const named = names.slice(0, MAX_NAMED).join(', ');
  const more = names.length > MAX_NAMED ? ` and ${names.length - MAX_NAMED} more` : '';
  // One reason per file, and they are usually identical — a rate limit hits
  // the tail of a batch, so every entry carries the same detail. Collapse the
  // duplicates; when the reasons genuinely differ, say the first and say that
  // there are others rather than picking one and implying it covers all.
  // Server details are whole sentences ("…Please try again later.") and this
  // sentence ends in its own full stop, so trim theirs rather than print "..".
  const reasons = [...new Set(
    list.map(r => String((r && r.error) || '').trim().replace(/\.+$/, '')).filter(Boolean),
  )];
  const why = reasons.length === 1
    ? ` — ${reasons[0]}`
    : reasons.length > 1
      ? ` — ${reasons[0]} (+${reasons.length - 1} other reason${reasons.length > 2 ? 's' : ''})`
      : '';
  const head = list.length === 1
    ? '1 file was not uploaded'
    : `${list.length} files were not uploaded`;
  const tail = opts && opts.suffix ? ` ${opts.suffix}` : '';
  showError(`${head}: ${named}${more}${why}.${tail}`);
  return list.length;
}

/**
 * Smooth-scroll chat history to bottom using rAF lerp.
 * Throttled during streaming so it doesn't fight user scrolling.
 */
let _scrollThrottleTimer = null;
export function scrollHistory() {
  if (!autoScrollEnabled) return;
  if (!_scrollBox) {
    _scrollBox = document.getElementById('chat-history');
  }
  // Throttle: only start a new scroll animation every 500ms
  if (_scrollThrottleTimer) return;
  _scrollThrottleTimer = setTimeout(() => { _scrollThrottleTimer = null; }, 500);
  // `P10-05`. The eighth JS animator, and the one nothing was covering. This
  // is a hand-rolled lerp — it moves `scrollTop` a fraction of the remaining
  // distance every frame — so it is invisible to all three guards that exist:
  // the CSS one in `style.css` (`scroll-behavior: auto !important` describes a
  // *declarative* scroll, not a script writing `scrollTop`), `P1-15`'s sweep
  // (which looks for the literal `behavior: 'smooth'`, and there is none here),
  // and `theme.js`'s canvas check. Under reduced motion it lands where it was
  // always going to land, in one frame, through the instant path that already
  // exists beside it rather than a second one written here.
  if (prefersReducedMotion()) { scrollHistoryInstant(); return; }
  if (!_scrollRafId) {
    _scrollRafId = requestAnimationFrame(_smoothScrollStep);
  }
}

function _smoothScrollStep() {
  const box = _scrollBox;
  if (!box || !autoScrollEnabled) {
    _scrollRafId = null;
    return;
  }
  const target = box.scrollHeight - box.clientHeight;
  const current = box.scrollTop;
  const diff = target - current;

  // If user scrolled up significantly, don't force them down
  if (diff > 300) {
    _scrollRafId = null;
    return;
  }

  if (diff <= 1) {
    box.scrollTop = target;
    _scrollRafId = null;
    return;
  }

  // Lerp: gentle catch-up
  const factor = window.innerWidth <= 768 ? 0.4 : 0.2;
  // A 2 px gap on a desktop used to ask Chromium to move 0.4 CSS px.
  // That rounds to zero at 1x, leaving the callback running indefinitely.
  // Advance a whole pixel near the end, even at fractional zoom.
  box.scrollTop = current + Math.max(1, diff * factor);
  _scrollRafId = requestAnimationFrame(_smoothScrollStep);
}

/**
 * Instant scroll to bottom — use for non-streaming contexts
 * like loading history or switching sessions.
 */
export function scrollHistoryInstant() {
  if (!_scrollBox) {
    _scrollBox = document.getElementById('chat-history');
  }
  if (_scrollBox) {
    _scrollBox.scrollTop = _scrollBox.scrollHeight;
  }
}

/**
 * Enable/disable auto-scroll
 */
export function setAutoScroll(enabled) {
  autoScrollEnabled = enabled;
}

/**
 * Auto-resize textarea based on content
 */
// What decides how tall a run of text wraps to: the measuring copy takes
// these from the box it measures. `getComputedStyle(…).cssText` was the copy
// once, but Chromium returns an empty string for it now, so the copy measured
// in the browser's default textarea font and the composer stopped growing a
// line or more short of its words, the first ones scrolled out of sight.
const _MEASURED_PROPS = [
  'font-family', 'font-size', 'font-weight', 'font-style', 'font-stretch',
  'font-variant', 'font-feature-settings', 'font-variation-settings',
  'line-height', 'letter-spacing', 'word-spacing', 'text-transform', 'text-indent',
  'tab-size', 'white-space', 'word-break', 'overflow-wrap', 'hyphens',
  'box-sizing', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-top-style', 'border-right-style', 'border-bottom-style', 'border-left-style',
];

export function autoResize(textarea) {
  const cs = getComputedStyle(textarea);
  const lineHeight = parseFloat(cs.lineHeight) || (parseFloat(cs.fontSize) || 15) * 1.5;
  const isMobile = window.innerWidth <= 768;
  // The stylesheet's own ceiling wins when it is lower: a box held at 160px
  // by CSS while this thought it could reach 180 kept `overflow: hidden`, so
  // a long message could not be scrolled back through.
  const cssMax = parseFloat(cs.maxHeight);
  let maxHeight = isMobile ? 150 : lineHeight * 8;
  if (Number.isFinite(cssMax) && cssMax > 0) maxHeight = Math.min(maxHeight, cssMax);

  // Use a hidden clone to measure without disrupting the real textarea
  let clone = textarea._resizeClone;
  if (!clone) {
    clone = textarea.cloneNode(false);
    // `B1073`. A measuring copy, not a second control. `cloneNode` copies every
    // attribute, so after the first keystroke the composer had two
    // `textarea#message` — the second hidden, `required`, `autofocus`, and
    // labelled "Message input": `getElementById` still found the first, a
    // strict locator, `querySelectorAll('#message')` and a validator did not.
    // What only names, labels or submits it goes; what shapes the text it
    // measures (rows, wrap, placeholder) stays.
    for (const attr of clone.getAttributeNames()) {
      if (attr === 'id' || attr === 'name' || attr === 'form' || attr === 'required'
          || attr === 'autofocus' || attr.startsWith('aria-')) clone.removeAttribute(attr);
    }
    clone.setAttribute('aria-hidden', 'true');
    clone.tabIndex = -1;
    clone.style.cssText = '';
    clone.style.position = 'absolute';
    // Its text may wrap every keystroke, but its zero-height measuring box
    // never determines the size or paint of the surrounding composer.
    clone.style.contain = 'strict';
    clone.style.visibility = 'hidden';
    clone.style.height = '0';
    clone.style.transition = 'none';
    clone.style.overflow = 'hidden';
    clone.style.pointerEvents = 'none';
    clone.style.zIndex = '-1';
    textarea.parentNode.appendChild(clone);
    textarea._resizeClone = clone;
  }
  // Re-read every time: a theme or the cockpit can change the font after the
  // copy was made.
  for (const prop of _MEASURED_PROPS) {
    const value = cs.getPropertyValue(prop);
    if (value !== clone.style.getPropertyValue(prop)) clone.style.setProperty(prop, value);
  }
  clone.style.minHeight = '0';
  clone.style.maxHeight = 'none';
  clone.style.width = textarea.offsetWidth + 'px';
  // The placeholder shapes an empty box, and `app.js` swaps it for a shorter
  // one when the box narrows, after the copy was made: the copy's stale long
  // one wrapped to three lines and held an empty 136px box at 72px.
  const placeholder = textarea.getAttribute('placeholder');
  if (clone.getAttribute('placeholder') !== placeholder) {
    if (placeholder === null) clone.removeAttribute('placeholder');
    else clone.setAttribute('placeholder', placeholder);
  }
  clone.value = textarea.value;
  clone.style.height = '0';
  const minHeight = Math.max(lineHeight, parseFloat(cs.minHeight) || 0);
  const newHeight = Math.min(Math.max(Math.ceil(clone.scrollHeight), minHeight), maxHeight);
  textarea.style.height = newHeight + 'px';
  textarea.style.overflow = newHeight >= maxHeight ? 'auto' : 'hidden';
}

/**
 * Debounce function for performance
 */
export function debounce(func, wait) {
  let timeout;
  return function(...args) {
    const later = () => {
      timeout = null;
      func.apply(this, args);
    };
    clearTimeout(timeout);
    timeout = setTimeout(later, wait);
  };
}

/**
 * Get element by ID (utility helper)
 */
export function el(id) {
  return document.getElementById(id);
}

/**
 * The `details` list under a confirm's message. `P9-10`.
 *
 * Split out of `styledConfirm` because of the one property that is easy to get
 * wrong and invisible when you do: **the overlay is reused across calls.** A
 * list appended and not removed would be shown above the *next* confirm's
 * message — a person deleting one thing, reading the previous operation's
 * inventory. So this always removes first and only then decides whether to
 * draw, and it is the first statement rather than a branch inside an `if`.
 */
function _renderConfirmDetails(overlay, msgEl, details) {
  const prev = overlay.querySelector('.styled-confirm-details');
  if (prev) prev.remove();
  const items = (details && Array.isArray(details.items)) ? details.items.filter(Boolean) : [];
  if (!details || (!items.length && !details.heading)) return null;

  const box = document.createElement('div');
  box.className = 'styled-confirm-details';
  if (details.heading) {
    const head = document.createElement('div');
    head.className = 'styled-confirm-details-heading';
    head.textContent = details.heading;
    box.appendChild(head);
  }
  if (items.length) {
    const list = document.createElement('ul');
    list.className = 'styled-confirm-details-list';
    for (const item of items) {
      const row = document.createElement('li');
      row.className = 'styled-confirm-detail';
      const label = document.createElement('span');
      label.className = 'styled-confirm-detail-label';
      label.textContent = String(item.label == null ? '' : item.label);
      row.appendChild(label);
      if (item.note) {
        const note = document.createElement('span');
        note.className = 'styled-confirm-detail-note';
        note.textContent = String(item.note);
        row.appendChild(note);
      }
      list.appendChild(row);
    }
    box.appendChild(list);
  }
  if (details.footnote) {
    const foot = document.createElement('div');
    foot.className = 'styled-confirm-details-foot';
    foot.textContent = details.footnote;
    box.appendChild(foot);
  }
  msgEl.parentNode.insertBefore(box, msgEl.nextSibling);
  return box;
}

/**
 * Styled confirm dialog — replaces native browser confirm().
 * Returns a Promise<boolean|'alternate'>. Existing two-button callers only
 * receive true/false; callers that pass alternateText can detect the third
 * action via the string 'alternate'.
 *
 * `P9-10` adds `details`, and it is an extension of this dialog rather than a
 * second one (`Law 14`). A destructive AI operation has to be able to say what
 * it is about to do *before* it does it, and one sentence cannot carry a list
 * of seven reports with a reason each. The shape is deliberately the same one
 * `P8-33` settled on for the task dry run — **lines saying what would happen** —
 * so the preview a person reads before pressing Tidy and the plan a dry-run
 * task writes into its step log are the same kind of answer.
 *
 * @param {object}  details
 * @param {string}  details.heading  one line above the list.
 * @param {Array}   details.items    `[{ label, note }]`. `label` is the thing,
 *                                   `note` is why it is in the list.
 * @param {string}  details.footnote one line below, for what is NOT included.
 * @param {boolean} alternateDanger  `P21-01`: draw the third (alternate) button
 *                                   as the destructive one, so the focused
 *                                   confirm can stay the safe answer.
 *
 * Every string goes through `textContent`. The labels here are chat titles,
 * document names and research questions — user-supplied text on its way into a
 * dialog, which is exactly where `innerHTML` would be an injection hole with a
 * chat title as the payload.
 *
 * The return value does not change. A dialog that resolved `true` for a plain
 * confirm and an object for a detailed one would be two contracts wearing one
 * name, which is the shape `Law 10` is about — so the list is what a person
 * reads, and the answer is still yes or no.
 */
export function styledConfirm(message, { confirmText = 'Confirm', cancelText = 'Cancel', alternateText = '', alternateDanger = false, title = 'Confirm', danger = false, details = null, focusCancel = false, prepare = null, returnFocus = null } = {}) {
  return new Promise(resolve => {
    // Reuse or create the modal
    let overlay = document.getElementById('styled-confirm-overlay');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.id = 'styled-confirm-overlay';
      overlay.className = 'modal';
      overlay.innerHTML =
        '<div class="modal-content styled-confirm-box" role="dialog" aria-modal="true" aria-labelledby="styled-confirm-title" aria-describedby="styled-confirm-msg">' +
          '<div class="modal-header"><h4 id="styled-confirm-title">Confirm</h4></div>' +
          '<div class="modal-body"><p id="styled-confirm-msg"></p></div>' +
          '<div class="modal-footer">' +
            '<button id="styled-confirm-cancel"></button>' +
            '<button id="styled-confirm-alt" style="display:none;"></button>' +
            '<button id="styled-confirm-ok"></button>' +
          '</div>' +
        '</div>';
      document.body.appendChild(overlay);
    }

    const msgEl = document.getElementById('styled-confirm-msg');
    const titleEl = document.getElementById('styled-confirm-title');
    const okBtn = document.getElementById('styled-confirm-ok');
    const cancelBtn = document.getElementById('styled-confirm-cancel');
    let altBtn = document.getElementById('styled-confirm-alt');
    if (!altBtn) {
      altBtn = document.createElement('button');
      altBtn.id = 'styled-confirm-alt';
      okBtn.parentNode.insertBefore(altBtn, okBtn);
    }

    if (titleEl) titleEl.textContent = title || 'Confirm';
    msgEl.textContent = message;
    _renderConfirmDetails(overlay, msgEl, details);
    okBtn.textContent = confirmText;
    cancelBtn.textContent = cancelText;
    altBtn.textContent = alternateText || '';
    okBtn.className = danger ? 'confirm-btn confirm-btn-danger' : 'confirm-btn confirm-btn-primary';
    cancelBtn.className = 'confirm-btn confirm-btn-secondary';
    // `P21-01`. A third answer can be the destructive one while the focused
    // answer is the safe one — removing a folder offers "move them up" (focused)
    // and "delete them too", and the second must look like what it does.
    altBtn.className = alternateDanger ? 'confirm-btn confirm-btn-danger' : 'confirm-btn confirm-btn-secondary';
    altBtn.style.display = alternateText ? '' : 'none';
    // `B2407`. A dialog that only shows something (a chat's tag history) has
    // one answer: an empty `cancelText` leaves the one button.
    cancelBtn.style.display = cancelText ? '' : 'none';
    const _answers = () => [cancelBtn, altBtn, okBtn].filter((b) => b.style.display !== 'none');

    // Remember what had focus so we can restore it when the dialog closes.
    // Apply the caller's description and background state before focusing.
    // Release both in the same layout pass that restores the trigger.
    const _prevFocus = document.activeElement;
    const release = prepare?.(overlay, cancelBtn);
    overlay.classList.remove('hidden');
    overlay.style.display = '';

    function cleanup(result) {
      overlay.classList.add('hidden');
      overlay.style.display = 'none';
      okBtn.removeEventListener('click', onOk);
      cancelBtn.removeEventListener('click', onCancel);
      altBtn.removeEventListener('click', onAlt);
      overlay.removeEventListener('click', onBackdrop);
      document.removeEventListener('keydown', onKey);
      release?.();
      try {
        if (returnFocus) {
          if (returnFocus.isConnected && (document.activeElement === document.body || overlay.contains(document.activeElement))) {
            returnFocus.focus({ preventScroll: true });
          }
        } else { _prevFocus && _prevFocus.focus && _prevFocus.focus(); }
      } catch {}
      resolve(result);
    }
    function onOk() { cleanup(true); }
    function onAlt() { cleanup('alternate'); }
    function onCancel() { cleanup(false); }
    function onBackdrop(e) { if (e.target === overlay) cleanup(false); }
    function onKey(e) {
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault();
        const f = _answers();
        const i = f.indexOf(document.activeElement);
        const dir = e.key === 'ArrowRight' ? 1 : -1;
        f[(i + dir + f.length) % f.length].focus();
      } else if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        cleanup(false);
      } else if (e.key === 'Tab') {
        // Trap focus inside the dialog so Tab can't wander to the page behind.
        e.preventDefault();
        const f = _answers();
        const i = f.indexOf(document.activeElement);
        const n = e.shiftKey ? (i <= 0 ? f.length - 1 : i - 1) : (i >= f.length - 1 ? 0 : i + 1);
        f[n].focus();
      }
    }

    okBtn.addEventListener('click', onOk);
    altBtn.addEventListener('click', onAlt);
    cancelBtn.addEventListener('click', onCancel);
    overlay.addEventListener('click', onBackdrop);
    document.addEventListener('keydown', onKey);
    // `B1704`. A dialog whose yes is a risk the person accepts opens on the
    // safe answer, so a reflexive Enter keeps things as they were.
    (focusCancel ? cancelBtn : okBtn).focus();
  });
}

/**
 * Styled text-input prompt — drop-in replacement for window.prompt().
 * Resolves to the trimmed string the user typed, or null on Cancel / Escape / backdrop.
 */
export function styledPrompt(message, {
  title = 'Name',
  defaultValue = '',
  placeholder = '',
  confirmText = 'Save',
  cancelText = 'Cancel',
  maxLength = 80,
} = {}) {
  return new Promise(resolve => {
    let overlay = document.getElementById('styled-prompt-overlay');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.id = 'styled-prompt-overlay';
      overlay.className = 'modal';
      overlay.innerHTML =
        '<div class="modal-content styled-confirm-box styled-prompt-box" role="dialog" aria-modal="true" aria-labelledby="styled-prompt-title" aria-describedby="styled-prompt-msg">' +
          '<div class="modal-header"><h4 id="styled-prompt-title"></h4></div>' +
          '<div class="modal-body">' +
            '<p id="styled-prompt-msg"></p>' +
            '<input type="text" id="styled-prompt-input" class="styled-prompt-input" />' +
          '</div>' +
          '<div class="modal-footer">' +
            '<button id="styled-prompt-cancel" class="confirm-btn confirm-btn-secondary"></button>' +
            '<button id="styled-prompt-ok" class="confirm-btn confirm-btn-primary"></button>' +
          '</div>' +
        '</div>';
      document.body.appendChild(overlay);
    }

    const titleEl = document.getElementById('styled-prompt-title');
    const msgEl = document.getElementById('styled-prompt-msg');
    const input = document.getElementById('styled-prompt-input');
    const okBtn = document.getElementById('styled-prompt-ok');
    const cancelBtn = document.getElementById('styled-prompt-cancel');

    titleEl.textContent = title;
    msgEl.textContent = message || '';
    msgEl.style.display = message ? '' : 'none';
    input.value = defaultValue || '';
    input.placeholder = placeholder || '';
    input.maxLength = maxLength;
    okBtn.textContent = confirmText;
    cancelBtn.textContent = cancelText;

    // Remember what had focus so we can restore it when the dialog closes.
    const _prevFocus = document.activeElement;
    overlay.classList.remove('hidden');
    overlay.style.display = '';

    function cleanup(result) {
      overlay.classList.add('hidden');
      overlay.style.display = 'none';
      okBtn.removeEventListener('click', onOk);
      cancelBtn.removeEventListener('click', onCancel);
      overlay.removeEventListener('click', onBackdrop);
      document.removeEventListener('keydown', onKey);
      input.removeEventListener('keydown', onInputKey);
      try { _prevFocus && _prevFocus.focus && _prevFocus.focus(); } catch {}
      resolve(result);
    }
    function onOk() { cleanup((input.value || '').trim()); }
    function onCancel() { cleanup(null); }
    function onBackdrop(e) { if (e.target === overlay) cleanup(null); }
    function onKey(e) {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        cleanup(null);
      } else if (e.key === 'Tab') {
        // Trap focus inside the dialog (input → Cancel → OK → input …).
        e.preventDefault();
        const f = [input, cancelBtn, okBtn];
        const i = f.indexOf(document.activeElement);
        const n = e.shiftKey ? (i <= 0 ? f.length - 1 : i - 1) : (i >= f.length - 1 ? 0 : i + 1);
        f[n].focus();
      }
    }
    function onInputKey(e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        onOk();
      }
    }

    okBtn.addEventListener('click', onOk);
    cancelBtn.addEventListener('click', onCancel);
    overlay.addEventListener('click', onBackdrop);
    document.addEventListener('keydown', onKey);
    input.addEventListener('keydown', onInputKey);

    requestAnimationFrame(() => {
      input.focus();
      input.select();
    });
  });
}

// `B866`. The implementation moved to `util/escapeHtml.js`, which imports
// nothing, and is re-exported here under the name it has always had — so
// `import { esc } from './ui.js'` and `uiModule.esc(...)` are untouched at
// every one of their call sites. The move is what lets the two modules that
// cannot import `ui.js` (it pulls six others) use the canonical escaper
// instead of keeping a weaker copy; see that file's header.
export { esc };

// ── Mobile: suppress synthetic click/mousedown on backdrop ──
// When a touch starts inside .modal-content, set a flag so that
// synthetic mouse events on the backdrop are ignored.
let _touchInsideModal = false;
if ('ontouchstart' in window) {
  document.addEventListener('touchstart', (e) => {
    if (e.target.closest('.modal-content')) {
      _touchInsideModal = true;
    }
  }, { passive: true });
  document.addEventListener('touchend', () => {
    // Clear after a short delay — synthetic click fires ~300ms after touchend
    setTimeout(() => { _touchInsideModal = false; }, 400);
  }, { passive: true });
}

/**
 * Check if a backdrop dismiss should be suppressed on mobile.
 * Other modules can call this to guard their own backdrop handlers.
 */
export function isTouchInsideModal() {
  return _touchInsideModal;
}

// Close floating dropdowns/popups on scroll to prevent them drifting.
//
// `B733`. If `#chat-history` is not there yet, it retries once, 500 ms later,
// and then stops. The comment said "retry once" while the code re-armed itself
// every 500 ms for as long as the element was missing — nothing on the shipped
// page (the element is in the markup, and the first call binds), but a live
// timer forever on any page that loads this module without a chat history:
// every test sandbox, and any page that reuses it.
function _initScrollDismiss(retried = false) {
  const chatHistory = document.getElementById('chat-history');
  if (chatHistory) {
    // Performance (2026-12-23): `.ctx-popup` is always a child of `<body>`
    // (`chatRenderer.js`), so the body's children are searched, not the
    // page, on each of the scrolls a streaming reply makes every frame.
    chatHistory.addEventListener('scroll', () => {
      chatHistory.querySelectorAll('.dropdown.show').forEach(d => d.classList.remove('show'));
      for (const child of [...document.body.children]) {
        if (child.classList.contains('ctx-popup')) dismissOrRemove(child);
      }
    }, { passive: true });
  } else if (!retried) {
    setTimeout(() => _initScrollDismiss(true), 500);
  }
}
if (document.readyState === 'loading') {
  // Wrapped: the event would otherwise arrive as `retried`.
  document.addEventListener('DOMContentLoaded', () => _initScrollDismiss());
} else {
  _initScrollDismiss();
}

/**
 * Returns the SVG string for an empty-state icon. `kind` is one of
 * 'smiley' | 'sad' | 'neutral'. The returned <svg> has NO inline style —
 * callers wrap with `<span style="vertical-align:-3px;margin-left:6px;">…</span>`
 * (or similar) to keep the per-site visual nudge they need.
 */
export function emptyStateIcon(kind) {
  const SVG_OPEN = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">';
  const SVG_CLOSE = '</svg>';
  let inner;
  switch (kind) {
    case 'sad':
      inner = '<circle cx="12" cy="12" r="10"/><path d="M16 16s-1.5-2-4-2-4 2-4 2"/><line x1="9" y1="9" x2="9.01" y2="9"/><line x1="15" y1="9" x2="15.01" y2="9"/>';
      break;
    case 'neutral':
      inner = '<circle cx="12" cy="12" r="10"/><line x1="8" y1="15" x2="16" y2="15"/><line x1="9" y1="9" x2="9.01" y2="9"/><line x1="15" y1="9" x2="15.01" y2="9"/>';
      break;
    case 'smiley':
    default:
      inner = '<circle cx="12" cy="12" r="10"/><path d="M8 14s1.5 2 4 2 4-2 4-2"/><line x1="9" y1="9" x2="9.01" y2="9"/><line x1="15" y1="9" x2="15.01" y2="9"/>';
      break;
  }
  return SVG_OPEN + inner + SVG_CLOSE;
}

/**
 * P9-07 / P9-08 — one empty state, and the three things it has to tell apart.
 *
 * **The row's premise was that no empty state exists. It was corrected to "wrong
 * by about fifty-four", and that correction is closer but still not the defect.**
 * Re-measured 2026-09-18: **25 distinct class names containing `empty`, at 70
 * textual occurrences across 17 files** (scope: `class="…"` attributes and
 * `classList.add()` in `static/**\/*.js` outside `static/lib/**`, plus
 * `static/*.html`). Empty states are not missing. What is missing is the
 * distinction between the states they cover, and that is a `Law 15` defect
 * rather than a coverage one: a person reads one sentence and cannot tell which
 * of three situations they are in, so they cannot tell what to do next.
 *
 *   * **nothing yet** — make one. The way to make one belongs on the screen.
 *   * **nothing matched** — you have things; a search box or a chip is hiding
 *     them. The way out is to clear it, and that also belongs on the screen.
 *   * **it broke** — the server said something. Saying it, and offering the
 *     retry, is the whole of `P9-08`.
 *
 * The Library modal is where this is visible without being told, because its
 * four tabs sit side by side and answered the same question four ways.
 * Documents said *"No documents match your search."* in one branch and *"No
 * documents yet"* with an Import link in the other — the only tab that had the
 * distinction. Chats said *"No chats"* whether you had none or had typed a
 * query that matched none. Archive said *"No archived items"* **when all three
 * of its fetches had failed**, because each one carried its own
 * `.catch(() => ({}))` and the outer `.catch` could therefore never run.
 * Research drew both its empty state and its error in `.hwfit-loading`, the
 * *loading* class, so a failure read as "still working".
 *
 * WHY THIS LIVES IN `ui.js` AND NOT IN A MODULE OF ITS OWN (`Law 14`). `ui.js`
 * already owns the only shared piece of this vocabulary — `emptyStateIcon()`,
 * below — and is imported by 82 sites, none of which carry a `?v=` specifier.
 * A new module would be a second place to look for the same answer, and the
 * three faces it already defines are exactly the three bands this needs.
 *
 * NO `innerHTML`. Every node is built and every string is assigned through
 * `textContent`, so a server's error text cannot become markup. That is also
 * what makes the tests able to read the result back as a person reads it.
 *
 * NO NEW `var(--accent…)` SITE. `tests/test_accent_fallback_semantics_css.py`
 * pins `static/style.css` at 814 uses precisely so that a new one is a
 * decision; the action here is a bordered button using `currentColor`, which is
 * the house alternative the last three waves used.
 */
export const EMPTY_STATE_KINDS = Object.freeze(['empty', 'filtered', 'error']);

/** Which of `emptyStateIcon`'s three faces each state wears. */
const _EMPTY_STATE_ICON = Object.freeze({
  empty: 'smiley',
  filtered: 'neutral',
  error: 'sad',
});

/**
 * The sentence that is used when a caller does not write its own. Deliberately
 * present for all three: a caller that forgets the copy still ships a screen
 * that says which state it is in, rather than a blank one.
 */
const _EMPTY_STATE_FALLBACK_TITLE = Object.freeze({
  empty: 'Nothing here yet',
  filtered: 'Nothing matches your search',
  error: 'Could not load this',
});

function _coerceEmptyStateKind(value) {
  const kind = String(value == null ? '' : value).trim().toLowerCase();
  // Fail to the honest end of the range. An unrecognised kind is a caller bug,
  // and drawing "nothing here yet" over a failure is the lie this exists to
  // stop — so an unknown kind reads as an error, never as an empty shelf.
  return EMPTY_STATE_KINDS.includes(kind) ? kind : 'error';
}

/**
 * Draw the one empty state into `host`, replacing whatever is there.
 *
 * @param {Element} host      the container being emptied.
 * @param {object}  spec
 * @param {string}  spec.kind      'empty' | 'filtered' | 'error'. Required in
 *                                 practice; an unknown value becomes 'error'.
 * @param {string}  spec.title     the headline.
 * @param {string}  spec.message   one sentence saying what to do next.
 * @param {string}  spec.reason    the server's own words. `error` only, and it
 *                                 is rendered verbatim as text.
 * @param {string}  spec.className the caller's existing empty class, kept so
 *                                 the CSS already written for it still applies
 *                                 and no class name has to move.
 * @param {object}  spec.action    `{ label, onClick }` — the way out of an
 *                                 `empty` or `filtered` state.
 * @param {Function} spec.onRetry  `error` only. Draws "Try again".
 * @param {string}  spec.icon      override for the default face; `null` for none.
 * @returns {Element} the element that was drawn, for callers and for tests.
 */
export function renderEmptyState(host, spec = {}) {
  const kind = _coerceEmptyStateKind(spec.kind);
  const box = document.createElement('div');
  box.className = ['empty-state', `empty-state-${kind}`, spec.className || '']
    .filter(Boolean).join(' ');
  box.dataset.emptyState = kind;
  // An error is news; a person who is not looking at this corner still needs
  // it. The other two are the state of a list they are already reading.
  box.setAttribute('role', kind === 'error' ? 'alert' : 'status');

  const iconKind = spec.icon === undefined ? _EMPTY_STATE_ICON[kind] : spec.icon;
  if (iconKind) {
    const icon = document.createElement('span');
    icon.className = 'empty-state-icon';
    // `emptyStateIcon` returns a fixed SVG string built in this file from a
    // closed set of three — no caller text reaches it.
    icon.innerHTML = emptyStateIcon(iconKind);
    box.appendChild(icon);
  }

  const title = document.createElement('div');
  title.className = 'empty-state-title';
  title.textContent = spec.title || _EMPTY_STATE_FALLBACK_TITLE[kind];
  box.appendChild(title);

  if (spec.message) {
    const message = document.createElement('div');
    message.className = 'empty-state-message';
    message.textContent = spec.message;
    box.appendChild(message);
  }

  // The server's own words. Never summarised, never swallowed, never trusted
  // as markup — `P9-08` exists because "Failed to load" told a person nothing
  // they could act on or report.
  if (kind === 'error' && spec.reason) {
    const reason = document.createElement('div');
    reason.className = 'empty-state-reason';
    reason.textContent = String(spec.reason);
    box.appendChild(reason);
  }

  const actions = document.createElement('div');
  actions.className = 'empty-state-actions';
  const addButton = (label, onClick) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'empty-state-action';
    button.textContent = label;
    button.addEventListener('click', (event) => {
      event.preventDefault();
      try { onClick(event); } catch (e) { console.error('Empty-state action failed', e); }
    });
    actions.appendChild(button);
    return button;
  };
  if (kind === 'error' && typeof spec.onRetry === 'function') {
    addButton(spec.retryLabel || 'Try again', spec.onRetry);
  }
  if (spec.action && spec.action.label && typeof spec.action.onClick === 'function') {
    addButton(spec.action.label, spec.action.onClick);
  }
  // `B730`. More than one way out, in order — an empty calendar offers a new
  // one, an import, or a sync, and the shape it came from drew all three.
  for (const extra of (Array.isArray(spec.actions) ? spec.actions : [])) {
    if (extra && extra.label && typeof extra.onClick === 'function') addButton(extra.label, extra.onClick);
  }
  if (actions.childNodes.length) box.appendChild(actions);

  if (host) {
    host.innerHTML = '';
    host.appendChild(box);
  }
  return box;
}

// A temporary, body-mounted dialog has one way out, even when an editor
// must first ask permission to discard a draft. Escape and browser Back
// use the existing menu stack. A backdrop press must not also arm the
// generic modal animation, which can hide the draft after a cancellation.
function bindTransientDialog(overlay, mayClose) {
  const opener = document.activeElement;
  let asking = false;
  let release = registerMenuDismiss(fromStack);
  function fromStack() {
    if (!overlay.isConnected) return;
    // The arbiter just popped this entry. Keep the dialog registered while
    // its own question is up and if the person elects to stay.
    release = registerMenuDismiss(fromStack);
    close();
  }
  async function close() {
    if (asking || !overlay.isConnected) return;
    if (mayClose) {
      asking = true;
      try { if (!await mayClose()) return; }
      finally { asking = false; }
    }
    release();
    overlay.remove();
    if (opener?.isConnected) opener.focus({ preventScroll: true });
  }
  overlay.addEventListener('mousedown', e => {
    if (e.target === overlay) { e.preventDefault(); e.stopPropagation(); }
  });
  overlay.addEventListener('click', e => {
    if (e.target !== overlay) return;
    e.stopPropagation();  // app.js also dismisses modal backdrops on click.
    if (!isTouchInsideModal()) close();
  });
  overlay.addEventListener('keydown', e => {
    if (e.key !== 'Tab' || e.defaultPrevented) return;
    const controls = Array.from(overlay.querySelectorAll('button, input, textarea, select, a[href], [tabindex]'))
      .filter(x => x.tabIndex >= 0 && !x.disabled && x.getClientRects().length && getComputedStyle(x).visibility !== 'hidden');
    if (!controls.length) return;
    const first = controls[0], last = controls[controls.length - 1];
    if (document.activeElement !== (e.shiftKey ? first : last)) return;
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
  });
  return close;
}

const uiModule = {
  copyToClipboard,
  copyText,
  showToast,
  showError,
  showUploadRejections,
  styledConfirm,
  styledPrompt,
  scrollHistory,
  scrollHistoryInstant,
  setAutoScroll,
  autoResize,
  debounce,
  el,
  esc,
  isTouchInsideModal,
  emptyStateIcon,
  renderEmptyState,
  registerMenuDismiss,
  bindTransientDialog,
  askBeforeLeaving,   // `P23-01`
};

export default uiModule;

// Expose the styled confirm globally so any module can replace the native
// browser confirm() with the themed dialog — even files that don't import
// uiModule. Usage: `if (!await window.styledConfirm(msg, { danger:true })) return;`
if (typeof window !== 'undefined') {
  window.styledConfirm = styledConfirm;
}

// ── Mobile: clear enter animation so inline transform works for dragging ──
// The CSS `animation: sheet-enter ... forwards` holds the final transform,
// blocking any inline style changes. We clear it once the animation completes.
if ('ontouchstart' in window || window.innerWidth <= 768) {
  document.addEventListener('animationend', (e) => {
    if (e.animationName === 'sheet-enter' &&
        (e.target.classList.contains('modal-content') || e.target.id === 'theme-popup')) {
      e.target.classList.add('sheet-ready');
    }
  });
  // When a modal is re-shown, remove sheet-ready so the enter animation plays again
  new MutationObserver((mutations) => {
    for (const m of mutations) {
      if (m.type === 'attributes' && m.attributeName === 'class') {
        const modal = m.target;
        if (modal.classList.contains('modal') && !modal.classList.contains('hidden')) {
          const content = modal.querySelector('.modal-content') || modal.querySelector('#theme-popup');
          if (content) {
            content.classList.remove('sheet-ready', 'modal-closing');
          }
        }
      }
    }
  }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ['class'] });
}

// ── Mobile swipe-down-to-dismiss for bottom sheet modals ──
// Finger-following drag with velocity-based dismiss.
// Works from grab handle, header, OR anywhere on the sheet when content is scrolled to top.

/**
 * `P23-06` (NAV-M-13, NAV-U-2). Swipe-down on a phone sheet is Back — one
 * meaning. It used to hide the sheet and fire `modal-dismissed`, which
 * minimised the Forge, Calendar and Email to a chip and closed the rest
 * without the close their × runs (a Tasks draft, the Workbench's *Save /
 * Discard / Keep editing*). Now it closes the sheet the way its × does,
 * through the path Escape, the browser's Back and `← <opener>` share —
 * `Modals.closeWindow` (C-NAV, fx-back's `P23-01`); until that half is on
 * this branch, the sheet's own ×, which is what `closeWindow` presses. The
 * back stack sees the window go and takes its history entry off. A window
 * that asks before it closes keeps its sheet, which comes back up.
 * Returns whether a window was asked to close.
 */
function swipeBack(el) {
  const modal = el && typeof el.closest === 'function' ? el.closest('.modal') : null;
  const settle = () => {
    el.classList.remove('sheet-ready');
    el.style.removeProperty('animation');
    el.style.transform = '';
    el.style.transition = '';
  };
  if (!modal) { settle(); return false; }
  // The finger left the sheet off the bottom; its own closing animation
  // would start it back at the top first.
  el.style.setProperty('animation', 'none', 'important');
  const id = modal.id;
  if (typeof Modals.closeWindow === 'function') {
    Modals.closeWindow(id);
  } else {
    const btn = (id === 'email-lib-modal' && document.getElementById('email-lib-close'))
      || modal.querySelector('.modal-header .close-btn, .modal-header .modal-close, .close-btn, .modal-close, '
        + '.modal-close-btn, [data-close], [data-action="close"]');
    if (btn) btn.click();
    else if (Modals.isRegistered(id)) Modals.close(id);
    else modal.classList.add('hidden');
  }
  setTimeout(() => {
    const stillUp = modal.isConnected && !modal.classList.contains('hidden')
      && !modal.classList.contains('modal-minimized') && modal.style.display !== 'none'
      && !el.classList.contains('modal-closing');
    if (stillUp) {
      // It asked first (Save / Discard / Keep editing): the sheet comes back.
      el.style.removeProperty('animation');
      el.style.transition = prefersReducedMotion() ? 'none' : 'transform 0.25s cubic-bezier(0.2, 0.9, 0.3, 1.05)';
      el.style.transform = '';
      setTimeout(() => { el.style.transition = ''; }, 260);
      return;
    }
    settle();
    // Swiping a tool away to reveal a new/empty chat replays the welcome
    // "splash" reveal — only when the welcome screen is already showing.
    const ws = document.getElementById('welcome-screen');
    if (ws && !ws.classList.contains('hidden')) window.chatModule?.showWelcomeScreen?.();
  }, 320);
  return true;
}

if ('ontouchstart' in window) {
  const DISMISS_THRESHOLD = 50;    // px — dismiss if dragged past this
  const VELOCITY_THRESHOLD = 0.3;  // px/ms — fast flick dismisses even below threshold
  const RUBBER_RESISTANCE = 0.35;  // drag resistance when pulling up past origin

  let _swipeTarget = null;
  let _startY = 0, _startX = 0;
  let _lastY = 0, _lastT = 0;
  let _velocity = 0;
  let _dragging = false;    // true once we've committed to a vertical drag
  let _cancelled = false;   // true if horizontal movement detected

  // Close any floating dropdowns/menus that hang off body via position:fixed.
  // Called when a swipe-dismiss gesture starts so the menu doesn't orphan over
  // the page after the sheet slides away.
  function _closeFloatingDropdownsForSwipe() {
    // `P23-06`: the Forge's task and GPU menus joined this list from the
    // `modal-dismissed` listener `modalManager.js` kept for them — a swipe no
    // longer fires that event (it is Back now, below).
    document.querySelectorAll(
      '.email-card-dropdown, .hwfit-cached-dropdown, .cookbook-saved-menu, .cookbook-dep-menu, '
      + '.cookbook-task-dropdown, .cookbook-gpu-split-menu'
    ).forEach(d => {
      if (d._anchor) d._anchor.classList.remove('cookbook-menu-active', 'reader-more-active');
      // Registered menus tear down through their own dismiss (releasing the
      // Escape-stack entry); unregistered ones (email/dep) just get removed.
      dismissOrRemove(d);
    });
  }

  document.addEventListener('touchstart', (e) => {
    // Match .modal-content or #theme-popup (which acts as modal-content but uses its own ID)
    const content = e.target.closest('.modal-content') || e.target.closest('#theme-popup');
    if (!content) return;

    // The image editor owns all touches inside its container so the user
    // can paint / move layers / draw selections without the modal trying
    // to interpret it as a swipe-to-dismiss gesture. Skip the swipe init
    // entirely when the touch starts inside the editor area.
    if (e.target.closest('.gallery-editor, .gallery-editor-container')) return;
    // Internal vertical drag handles (e.g. the calendar's cal-splitter that
    // resizes the day-detail pane) consume vertical touches themselves. If
    // we don't bail here, the swipe-dismiss path also tracks the touch and
    // slides the whole modal down as the user drags the handle. The
    // [data-no-swipe-dismiss] hook lets other components opt out the same
    // way without having to hard-code their selector here.
    if (e.target.closest('.cal-splitter, [data-no-swipe-dismiss]')) return;

    // Only allow swipe-dismiss from header or grab handle (top 48px)
    const isHeader = !!e.target.closest('.modal-header');
    const isButton = !!e.target.closest('button, input, select, label');
    if (isHeader && isButton) return; // let button clicks through
    const touch = e.touches[0];
    const contentRect = content.getBoundingClientRect();
    const isGrabZone = (touch.clientY - contentRect.top) < 48;
    // Also allow swipe-dismiss from anywhere on the sheet when it's already
    // scrolled to the top — feels natural and matches iOS bottom-sheet UX.
    const isAtScrollTop = content.scrollTop <= 0;

    if (!isHeader && !isGrabZone && !isAtScrollTop) return; // body touches → let native scroll handle it

    _swipeTarget = content;
    // Ensure CSS animation is cleared so inline transform works
    content.classList.add('sheet-ready');
    content.style.animation = 'none';
    _startY = touch.clientY;
    _startX = touch.clientX;
    _lastY = _startY;
    _lastT = e.timeStamp;
    _velocity = 0;
    _dragging = false;
    _cancelled = false;
  }, { passive: true });

  document.addEventListener('touchmove', (e) => {
    if (!_swipeTarget || _cancelled) return;
    const touch = e.touches[0];
    const dx = Math.abs(touch.clientX - _startX);
    const dy = touch.clientY - _startY;

    // First few pixels: decide if this is horizontal scroll or content scroll
    if (!_dragging) {
      if (dx > 40 && dx > Math.abs(dy) * 2) {
        _swipeTarget.style.transform = '';
        _swipeTarget = null;
        _cancelled = true;
        return;
      }
      if (Math.abs(dy) > 8) {
        // Find the nearest scrollable ancestor of the touch point
        let scrollEl = e.target;
        while (scrollEl && scrollEl !== _swipeTarget) {
          if (scrollEl.scrollHeight > scrollEl.clientHeight + 1) {
            const ov = getComputedStyle(scrollEl).overflowY;
            if (ov === 'auto' || ov === 'scroll') break;
          }
          scrollEl = scrollEl.parentElement;
        }
        const hasScroller = scrollEl && scrollEl !== _swipeTarget;
        // If touch is inside a scrollable child, let native scroll handle it
        if (hasScroller) {
          _swipeTarget.style.transform = '';
          _swipeTarget = null;
          _cancelled = true;
          return;
        }
        // If swiping up and modal-content itself is scrollable, let native handle it
        if (dy < 0 && _swipeTarget.scrollHeight > _swipeTarget.clientHeight + 1) {
          _swipeTarget.style.transform = '';
          _swipeTarget = null;
          _cancelled = true;
          return;
        }
        // If swiping down but content isn't at the top, let native scroll
        if (dy > 0 && _swipeTarget.scrollTop > 0) {
          _swipeTarget.style.transform = '';
          _swipeTarget = null;
          _cancelled = true;
          return;
        }
        _dragging = true;
        _swipeTarget.style.transition = 'none';
        _swipeTarget.style.willChange = 'transform';
        // A swipe is starting — close any floating menus/dropdowns so they
        // don't orphan over the page once the sheet slides away. Covers the
        // email reader More menu, cookbook serve kebab + saved-configs, and
        // anything else hanging off body via _anchor.
        _closeFloatingDropdownsForSwipe();
      } else {
        return;
      }
    }

    // Track velocity (exponential moving average)
    const dt = e.timeStamp - _lastT;
    if (dt > 0) {
      const instantV = (touch.clientY - _lastY) / dt;
      _velocity = _velocity * 0.6 + instantV * 0.4;
    }
    _lastY = touch.clientY;
    _lastT = e.timeStamp;

    e.preventDefault();
    if (dy > 0) {
      _swipeTarget.style.transform = `translateY(${dy}px)`;
    } else {
      const rubberDy = dy * RUBBER_RESISTANCE;
      _swipeTarget.style.transform = `translateY(${rubberDy}px)`;
    }
  }, { passive: false });

  document.addEventListener('touchend', (e) => {
    if (!_swipeTarget || !_dragging) {
      _swipeTarget = null;
      return;
    }
    const el = _swipeTarget;
    _swipeTarget = null;

    const dy = _lastY - _startY;
    const shouldDismiss = dy > DISMISS_THRESHOLD || (dy > 20 && _velocity > VELOCITY_THRESHOLD);

    el.style.willChange = '';

    if (shouldDismiss) {
      // Animate out — use remaining distance to calculate duration. Under
      // reduced motion the sheet goes at once (`P23-06`, NAV-M-17's rule).
      const remaining = el.offsetHeight - dy;
      const speed = Math.max(Math.abs(_velocity), 0.8); // min speed
      const duration = prefersReducedMotion() ? 0 : Math.min(Math.max(remaining / speed, 120), 300);
      el.style.transition = duration ? `transform ${duration}ms cubic-bezier(0.2, 0, 0.4, 1)` : 'none';
      el.style.transform = 'translateY(100%)';
      setTimeout(() => swipeBack(el), duration + 10);
    } else {
      // Snap back with spring-like easing
      el.style.transition = 'transform 0.25s cubic-bezier(0.2, 0.9, 0.3, 1.05)';
      el.style.transform = '';
      setTimeout(() => { el.style.transition = ''; el.style.animation = ''; }, 260);
    }
  }, { passive: true });
}

// ---- Bring modal to front on click ----
{
  const raiseModalToFront = (modal, floor = 250) => {
    const z = nextToolWindowZ({
      exclude: modal,
      current: toolWindowZ(modal),   // B1068: the z it was given, not one mid-transition
      floor,
    });
    modal.style.setProperty('z-index', String(z), 'important');
    return z;
  };

  document.addEventListener('mousedown', (e) => {
    const modalContent = e.target.closest('.modal-content');
    if (!modalContent) return;
    const modal = modalContent.closest('.modal');
    if (!modal) return;
    raiseModalToFront(modal);
  });

  // Backdrop tap to close — delegated for all modals
  document.addEventListener('mousedown', (e) => {
    if (_touchInsideModal) return; // suppress synthetic events from content scrolling
    if (!e.target.classList.contains('modal')) return;
    const modal = e.target;
    if (modal.classList.contains('hidden')) return;
    const content = modal.querySelector('.modal-content');
    if (content) closeFromBackdrop(modal, content);
    else modal.classList.add('hidden');
  });

  /** `B1638`. A backdrop tap shuts its window once, whichever of the closing
   *  animation's end and the 300 ms fallback comes first (`whenShut`,
   *  `B1567`): a fallback that won left the `animationend` listener armed,
   *  and the window's next opening animation shut it again. */
  function closeFromBackdrop(modal, content) {
    content.classList.add('modal-closing');
    whenShut(content, () => {
      modal.classList.add('hidden');
      content.classList.remove('modal-closing');
    }, 300);
  }
}

// ── Mobile: keep focused inputs visible above the keyboard ──
// When an input inside a modal gets focus on mobile, the OS keyboard
// covers the bottom half of the screen. The browser is supposed to
// scroll the input into view, but in bottom-sheet modals with their
// own scrolling container that often fails — the user types blind.
// Scroll the input into the middle of the still-visible viewport
// after the keyboard has had a moment to animate in.
if ('ontouchstart' in window || window.innerWidth <= 768) {
  let _kbScrollTimer = null;
  document.addEventListener('focusin', (e) => {
    const el = e.target;
    if (!el || el.nodeType !== 1) return;
    const tag = el.tagName;
    const isText = tag === 'INPUT' || tag === 'TEXTAREA' ||
                   (tag === 'DIV' && el.isContentEditable);
    if (!isText) return;
    // Inputs of type button/checkbox/radio/range/etc. don't summon a keyboard
    if (tag === 'INPUT') {
      const t = (el.type || 'text').toLowerCase();
      if (['button','submit','reset','checkbox','radio','range','color','file','image'].includes(t)) return;
    }
    if (_kbScrollTimer) clearTimeout(_kbScrollTimer);
    // The keyboard typically takes 200–300ms to slide up; do the scroll
    // after that so we know the final visible viewport height.
    _kbScrollTimer = setTimeout(() => {
      _kbScrollTimer = null;
      // Skip the scroll if the input is already visible inside the
      // current viewport (with a small comfort margin). Otherwise every
      // re-focus — including the programmatic refocus that happens when
      // a typeahead input rebuilds the DOM on every keystroke — would
      // re-scroll the modal and yank the page up and down as the user
      // types.
      try {
        const r = el.getBoundingClientRect();
        const vh = (window.visualViewport?.height) || window.innerHeight;
        const margin = 24;
        const fullyVisible = r.top >= margin && r.bottom <= vh - margin;
        if (fullyVisible) return;
        el.scrollIntoView({ block: 'center', behavior: scrollBehavior() });
      } catch {
        try { el.scrollIntoView(); } catch {}
      }
    }, 300);
  });
}

/**
 * `P23-01` — `B1052`'s question, for any form: leaving one with changes asks
 * once, *Save* / *Discard* / *Keep editing*, and Escape is *Keep editing*.
 * The Workbench asks inside its room; a window without a place of its own for
 * the question (the Tasks form) asks here. Resolves `'save'`, `'discard'` or
 * `'keep'`.
 */
export async function askBeforeLeaving(name, { canSave = true } = {}) {
  const what = name ? `“${name}”` : 'This form';
  const answer = await styledConfirm(`${what} has changes that are not saved.`, {
    title: 'Unsaved changes',
    confirmText: canSave ? 'Save' : 'Discard',
    alternateText: canSave ? 'Discard' : '',
    cancelText: 'Keep editing',
  });
  if (answer === 'alternate') return 'discard';
  if (answer === true) return canSave ? 'save' : 'discard';
  return 'keep';
}

/**
 * `P23-01` — the inner layers of a window that are not on the Escape stack,
 * peeled one per Escape (and per Back), innermost first. Returns whether one
 * was. `win` is the top window, or null with no window open.
 *
 *   * a popover a window draws inside itself (Settings' kebabs and provider
 *     pickers — the rule `settings/lifecycle.js` kept in its own listener);
 *   * select mode: its visible `*-bulk-cancel` button, which already runs the
 *     right teardown (the rule `keyboard-shortcuts.js` kept in a second
 *     capture listener that ran after this arbiter and so never got the key);
 *   * an inline memory edit, an expanded card.
 */
export function peelInnerLayer(win) {
  const scope = win || document;
  const shownEl = (n) => {
    if (!n || n.disabled || (n.closest && n.closest('.hidden,[hidden]'))) return false;
    if (n.style && n.style.display === 'none') return false;
    try {
      const cs = getComputedStyle(n);
      if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    } catch {}
    return true;
  };
  if (win) {
    const pop = win.querySelector('#adm-epLocalMoreMenu, #adm-epApiMoreMenu, #adm-provider-menu, '
      + '#search-provider-menu, [data-popover-open="1"]');
    if (pop && shownEl(pop)) {
      if (pop.id === 'search-provider-menu' || pop.id === 'adm-provider-menu') pop.classList.add('hidden');
      else pop.style.display = 'none';
      if (pop.dataset && pop.dataset.popoverOpen) delete pop.dataset.popoverOpen;
      const btn = pop.id && document.getElementById(pop.id.replace(/Menu$/, 'Btn'));
      if (btn) btn.setAttribute('aria-expanded', 'false');
      return true;
    }
  }
  const scoreboard = document.getElementById('scoreboard-overlay');
  if (scoreboard && (!win || win.id === 'compare-model-overlay' || !win.contains(scoreboard))) {
    scoreboard.remove();
    return true;
  }
  for (const btn of scope.querySelectorAll('[id$="-bulk-cancel"]')) {
    if (shownEl(btn) && (btn.offsetWidth > 0 || btn.offsetHeight > 0 || btn.getClientRects?.().length)) {
      btn.click();
      return true;
    }
  }
  const editing = scope.querySelector('.memory-item-editing');
  if (editing && window.memoryModule && typeof window.memoryModule.renderMemoryList === 'function') {
    window.memoryModule.renderMemoryList();
    return true;
  }
  const expanded = scope.querySelector('.doclib-card-expanded');
  if (expanded) { try { expanded.click(); } catch {} return true; }
  return false;
}

// ── Global Escape arbiter: close exactly one thing per press ──
// Priority: expanded library card → open chat thinking block → topmost modal.
// Runs capture-phase + stopImmediatePropagation so per-modal ESC listeners
// never also fire (which would otherwise close several modals at once).
if (!window._odyEscExpandGuard) {
  window._odyEscExpandGuard = true;

  // Auto-promote any modal that becomes visible to the top of the z-stack.
  // Every modal shares `z-index: 250` from the base `.modal` rule, so visual
  // stacking falls back to DOM order — which is unpredictable (cookbook is
  // a static HTML node, calendar gets appended once and stays, compare and
  // research get re-appended on each open). Result: opening compare AFTER
  // cookbook can render compare UNDER it. Bumping the z-index on every
  // open guarantees most-recently-opened wins both visually AND for ESC.
  let _zCounter = 1000;
  const _isVisible = (m) => !m.classList.contains('hidden') && getComputedStyle(m).display !== 'none';
  const _promote = (m) => {
    if (!m?.classList?.contains('modal') || !_isVisible(m)) return;
    // A window with one opened from it over it is marked as that opens
    // (`backStack.js`, `back-opener`). The mark is a class change too, and it
    // raised the opener over the window just opened from it (`B3023`).
    if (m.classList.contains('back-opener')) return;
    // Re-entry guard: setting style.zIndex itself fires the observer that
    // calls us back. Skip if this element is already pinned to the top
    // (matches the current counter) so we don't spin into an infinite loop.
    // `B1068`: read the z this element was given. The computed one lags a
    // frame under reduced motion (see `toolWindowZ`), and this guard, reading
    // it, spun forever on the Workbench and the Forge.
    const cur = toolWindowZ(m) || 0;
    if (cur === _zCounter && cur > topToolWindowZ({ exclude: m })) return;
    const z = nextToolWindowZ({
      exclude: m,
      current: cur,
      floor: _zCounter,
    });
    _zCounter = Math.max(_zCounter, z);
    if (z !== cur) m.style.setProperty('z-index', String(z), 'important');
  };
  new MutationObserver((muts, watch) => {
    for (const m of muts) {
      if (m.type === 'childList') m.addedNodes.forEach(n => n.nodeType === 1 && _promote(n));
      else if (m.type === 'attributes' && m.target?.classList?.contains('modal')) _promote(m.target);
    }
    // What is waiting now is only the z just written above. Answered, two
    // windows that changed in one step raised each other for ever (`B3023`).
    watch?.takeRecords?.();
  }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'style'] });
  document.querySelectorAll('.modal').forEach(_promote);

  const pickTopModal = () => {
    const modals = [...document.querySelectorAll('.modal')].filter(_isVisible);
    if (!modals.length) return null;
    // `B1068`: the z a window was given, not one a transition is leaving.
    const zOf = (m) => toolWindowZ(m) || parseInt(getComputedStyle(m).zIndex, 10) || 0;
    return modals.reduce((top, m) => (zOf(m) >= zOf(top) ? m : top));
  };

  // `P23-01` — the one Escape arbiter (`D-2026-10-03-01` §2). Escape = Back =
  // `←`: one press peels the innermost layer. Measured on `9560d50` (NAV-M-2/3/
  // 4/6, DOCS-U-1/2, BRAIN-U-4): four handlers owned Escape — this one, a
  // second arbiter in `app.js` that closed a fixed list of windows whatever was
  // on top and with no text-field guard, the stream stop, and ten per-window
  // `document` listeners — and which layer closed depended on where the pointer
  // was, where the focus was and which module loaded first. Escape typed in a
  // field closed its window and destroyed a Tasks draft; with a ⋮ menu open and
  // the pointer on the window it closed the window; with the focus in the
  // composer it closed the window *behind*.
  //
  // The order now, the first hit wins:
  //   1. a dialog that answers its own Escape (the palette, a confirm, a
  //      prompt) — left to it;
  //   2. the Escape stack (`escMenuStack.js`): a menu, a picker, a panel, a
  //      form — every window's own layers, for every window (`B1052`'s rule,
  //      no longer only for windows that mark one);
  //   3. a text field inside a window keeps its Escape: the key goes on to the
  //      field's own handler, and if none used it the field is left (blurred)
  //      — the window stays, with the draft (NAV-M-2);
  //   4. the top window's inner layers this arbiter knows (`peelInnerLayer`):
  //      an open popover, select mode, an expanded card, an inline edit;
  //   5. the top window, by z — through its own close path, so a window that
  //      asks before it closes still asks; Back and `←` close it the same way.
  //      Notes keeps its own layered Escape (`notes.js`).
  //   6. nothing open: the phone drawer, then a full page (`pages.js`: what is
  //      open on it, then the page), then the document pane (to its chip),
  //      then — unless a reply is streaming, when the key is its Stop
  //      (`B1243`) — an open thinking block.
  const _OWN_ESCAPE_DIALOGS = ['styled-confirm-overlay', 'styled-prompt-overlay'];
  const _openById = (id) => {
    const n = document.getElementById(id);
    return !!(n && !n.classList.contains('hidden') && n.style.display !== 'none');
  };
  const _inWindow = (t) => !!(t && t.closest && t.closest('.modal, .doc-editor-pane, .notes-pane, .network-page, .boards-page'));
  // Windows in other modules whose own Escape listener peels layers the stack
  // does not hold: Calendar's settings panel and event form, the Gallery's
  // photo (its *← Back*) and editor, the Forge's highlighted row and open
  // serve card. While one is open this arbiter leaves the key to that
  // listener — which, before `P23-01`, it never reached, because this one
  // closed the window first.
  const _OWN_LAYERS = {
    'calendar-modal': ['#cal-settings-panel', '.cal-form'],
    'gallery-modal': ['#gallery-detail', '#gallery-editor-container'],
    'cookbook-modal': ['.hwfit-row-active', '.memory-item.doclib-card-expanded'],
  };
  const _ownLayerOpen = (win) => {
    const sels = _OWN_LAYERS[win.id];
    if (!sels) return false;
    return sels.some((sel) => {
      const n = win.querySelector(sel) || (sel[0] === '#' ? document.getElementById(sel.slice(1)) : null);
      if (!n || n.hidden || n.classList.contains('hidden')) return false;
      if (n.id === 'gallery-editor-container' && !n.querySelector('.gallery-editor')) return false;
      try { return getComputedStyle(n).display !== 'none'; } catch { return n.style.display !== 'none'; }
    });
  };

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing) return;
    if (_OWN_ESCAPE_DIALOGS.some(_openById)) return;
    const done = () => { e.stopImmediatePropagation(); e.preventDefault(); };
    // The palette answers Escape typed in its box itself (`search-chat.js`);
    // with the caret moved off the box, it is closed the way a click on its
    // backdrop closes it — the rule `app.js`'s second arbiter kept.
    if (_openById('search-overlay')) {
      const pal = document.getElementById('search-overlay');
      const t0 = _targetEl(e.target);
      if (t0 && pal.contains(t0)) return;
      done();
      try { pal.click(); } catch {}
      return;
    }

    if (dismissTopMenu()) { done(); return; }

    const target = _targetEl(e.target);
    if (_isTextEditingTarget(target) && _inWindow(target)) return;   // step 3, below

    const picker = document.getElementById('model-picker-menu');
    if (picker && picker.classList.contains('open')) { picker.classList.remove('open'); done(); return; }

    const topModal = pickTopModal();
    const stackTop = backStack.top();
    // A window whose own listener peels an inner layer it has open keeps the
    // key for that (`_OWN_LAYERS`); its next Escape comes back here.
    if (topModal && _ownLayerOpen(topModal)) return;
    if (peelInnerLayer(topModal)) { done(); return; }

    if (topModal) {
      done();
      if (backStack.isTracked(topModal.id)) { Modals.closeWindow(topModal.id); return; }
      const closeBtn = topModal.querySelector('.close-btn, .modal-close, .modal-close-btn, [data-action="close"]');
      if (closeBtn) { try { closeBtn.click(); } catch {} }
      else { try { topModal.classList.add('hidden'); } catch {} }
      return;
    }
    if (stackTop === 'notes-panel') return;        // `notes.js` peels its own layers
    if (stackTop === backStack.DRAWER) { done(); Modals.closeWindow(stackTop); return; }
    if (pages.shownPage()) {
      if (document.querySelector('dialog[open]')) return;   // the browser closes it
      done();
      pages.escapePage();
      return;
    }

    const dm = window.documentModule;
    if (dm && typeof dm.isPanelOpen === 'function' && dm.isPanelOpen()) {
      // A selection in the editor is the field's to clear first.
      const ta = document.getElementById('doc-editor-textarea');
      if (ta && ta.selectionStart !== ta.selectionEnd) return;
      done();
      dm.closePanel('down');
      return;
    }
    // `B1243`. A reply streaming into the chat: this Escape is its Stop
    // (`keyboard-shortcuts.js`, on `window` after every listener — `CHAT-M-1`),
    // so the key goes on unclaimed. The reply's live reasoning is drawn open,
    // and this rule folded it first: measured on `a936b5c`, Escape #1 folded
    // the thinking while the reply went on (26 → 188 words), Escape #2 stopped
    // it. A fold is not a layer to peel before the stop; it is the next press.
    const send = document.querySelector('.send-btn');
    if (send && send.dataset && send.dataset.mode === 'streaming') return;
    const think = document.querySelector('.thinking-content.expanded');
    if (think) {
      done();
      const thinkHeader = think.closest('.thinking-section')?.querySelector('.thinking-header[data-thinking-id]');
      if (thinkHeader) { try { thinkHeader.click(); } catch {} }
      else { try { think.classList.remove('expanded'); } catch {} }
    }
  }, true);

  // Step 3's second half. A text field in a window whose own handler did not
  // use the Escape is left — the first Escape takes the person out of the
  // field, the next one closes the window. `document`, bubble phase: after the
  // field's own listeners, before `keyboard-shortcuts.js`'s stop on `window`.
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing) return;
    const target = _targetEl(e.target);
    if (!_isTextEditingTarget(target) || !_inWindow(target)) return;
    e.preventDefault();
    try { target.blur(); } catch {}
  });

  // Back (`backStack.js`) peels the same layers Escape does, first.
  backStack.configure({
    dismissTopMenu: () => dismissTopMenu() || peelInnerLayer(pickTopModal()),
  });
}
