// SPDX-License-Identifier: AGPL-3.0-or-later
// Accessibility enhancements for keyboard + screen-reader users.
//
// Several primary controls in Pantheon are authored as click-only <div>s
// (most notably the whole sidebar navigation: New Chat, Search, Brain,
// Calendar, Compare, Forge, Deep Research, Gallery, Library, Notes,
// Tasks, Theme, plus the account row). <div>s are not in the tab order and
// are not announced as buttons, so keyboard and screen-reader users cannot
// reach or operate them.
//
// This module enhances those rows in place — making them focusable
// (tabindex=0), announcing them as buttons when it's safe to do so, and
// activating them with Enter / Space — without changing how they look or
// how they behave for mouse users. The visible focus ring already exists in
// style.css (`.list-item:focus-visible`); it simply never fired because the
// rows were never focusable.

(function () {
  'use strict';

  // Click-as-button rows we want reachable by keyboard.
  var ROW_SELECTOR = ['#sidebar .list-item', '#user-bar-profile'].join(',');

  // Native interactive descendants. If a row contains one of these we must
  // NOT give the row role="button" — a button inside a button is invalid
  // (axe "nested-interactive") and confuses screen readers. Such rows still
  // become focusable + Enter/Space-activatable, just without the role.
  var NESTED_INTERACTIVE =
    'a[href],button,input,select,textarea,[contenteditable="true"],[tabindex]:not([tabindex="-1"])';

  function enhanceRow(el) {
    if (!el || el.nodeType !== 1 || el.dataset.a11yEnhanced === '1') return;
    var tag = el.tagName;
    // Leave genuine native controls alone.
    if (tag === 'BUTTON' || tag === 'A' || tag === 'INPUT' ||
        tag === 'SELECT' || tag === 'TEXTAREA') return;

    el.dataset.a11yEnhanced = '1';
    if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '0');
    el.setAttribute('data-a11y-activatable', '1');

    if (!el.querySelector(NESTED_INTERACTIVE) && !el.hasAttribute('role')) {
      el.setAttribute('role', 'button');
    }

    // Guarantee an accessible name. Visible text normally supplies it; fall
    // back to the title attribute for icon-only rows.
    if (!el.getAttribute('aria-label') &&
        !(el.textContent || '').trim() &&
        el.getAttribute('title')) {
      el.setAttribute('aria-label', el.getAttribute('title'));
    }
  }

  function enhanceAll(root) {
    (root || document).querySelectorAll(ROW_SELECTOR).forEach(enhanceRow);
  }

  // ---- The icon rail, as a toolbar ---------------------------------------
  // `P10-06`. Every button in the rail is a real `<button>`, so every one of
  // them is already in the tab order — which is the problem. Eighteen launchers
  // sit between the page's first control and the sidebar, so a keyboard user
  // pays eighteen Tab presses to get past a strip a mouse user skips by not
  // looking at it. That is the failure `role="toolbar"` and a roving tabindex
  // exist for: the rail becomes ONE tab stop, and the arrow keys move inside
  // it.
  //
  // Vertical, so Up/Down and Home/End — the axis `aria-orientation` declares.
  // Left/Right are deliberately not bound: the rail can be moved to the right
  // side of the window (`.right-side`), and a horizontal binding would then
  // read backwards, which is the bug `P10-03` had to answer for the resize
  // separators. An axis that is always true is better than one that is true
  // half the time.
  //
  // Visibility is read off the inline `display`, because that is how this
  // product hides these buttons: `applyUIVis()` in `app.js` writes
  // `el.style.display = 'none'` for every Customize-UI key, and the two
  // `.rail-dynamic` launchers ship that way in the markup. A hidden button is
  // not focusable, so the ring must not be able to land on one.
  var RAIL_ID = 'icon-rail';
  var RAIL_ITEM = '.icon-rail-btn';
  var RAIL_KEYS = ['ArrowDown', 'ArrowUp', 'Home', 'End'];

  /** `Element.closest`, written out — see the note in `init()`. */
  function up(el, sel) {
    for (var n = el; n; n = n.parentNode) {
      if (n.matches && n.matches(sel)) return n;
    }
    return null;
  }

  function railVisible(btn) {
    return !btn.disabled
      && (btn.style ? btn.style.display !== 'none' : true)
      && btn.getAttribute('hidden') == null;
  }

  function railItems(rail) {
    return Array.prototype.filter.call(rail.querySelectorAll(RAIL_ITEM), railVisible);
  }

  /**
   * Leave exactly one tab stop in the rail.
   *
   * Every button is written, not just the visible ones: a hidden button that
   * kept `tabindex="0"` becomes a second tab stop the moment Customize UI
   * turns it back on, and two tab stops in a toolbar is the defect this
   * function exists to prevent, arriving later and from a settings panel.
   */
  function setRailTabStop(rail, preferred) {
    var all = rail.querySelectorAll(RAIL_ITEM);
    var visible = railItems(rail);
    var stop = null;
    if (preferred && visible.indexOf(preferred) >= 0) stop = preferred;
    if (!stop) {
      for (var i = 0; i < visible.length; i++) {
        if (visible[i].className && visible[i].className.split(/\s+/).indexOf('active') >= 0) {
          stop = visible[i];
          break;
        }
      }
    }
    if (!stop) stop = visible[0] || null;
    Array.prototype.forEach.call(all, function (b) {
      b.setAttribute('tabindex', b === stop ? '0' : '-1');
    });
    return stop;
  }

  function enhanceRail(rail) {
    if (!rail || rail.dataset.a11yToolbar === '1') return;
    rail.dataset.a11yToolbar = '1';
    if (rail.getAttribute('role') == null) rail.setAttribute('role', 'toolbar');
    if (rail.getAttribute('aria-orientation') == null) {
      rail.setAttribute('aria-orientation', 'vertical');
    }
    if (rail.getAttribute('aria-label') == null) {
      rail.setAttribute('aria-label', 'Tools');
    }
    setRailTabStop(rail, null);
  }

  /** Move the rail's focus. Returns the button focused, or null. */
  function moveRailFocus(rail, from, key) {
    var items = railItems(rail);
    var i = items.indexOf(from);
    if (i < 0 || !items.length) return null;
    var next;
    if (key === 'ArrowDown') next = items[(i + 1) % items.length];
    else if (key === 'ArrowUp') next = items[(i - 1 + items.length) % items.length];
    else if (key === 'Home') next = items[0];
    else if (key === 'End') next = items[items.length - 1];
    else return null;
    setRailTabStop(rail, next);
    next.focus();
    return next;
  }

  // ---- Tool windows, from the keyboard -------------------------------------
  // `P10-06`. A tool window opened from the rail, the sidebar or the dock with
  // Enter or Space used to leave the focus on the button that opened it, and
  // the window is appended at the end of <body> (or sits at the top of it):
  // measured 2026-09-27 in Chromium, the Tasks window was twenty Shift+Tab
  // presses from its own launcher, and forward Tab never reached it at all,
  // because it ran into the composer's textarea on the way (`Tab` there
  // toggles Plan mode — filed on the row, the owner's call). Closing it by its
  // own ✕ from the keyboard then dropped the focus to <body>.
  //
  // So a window that appears while the focus is still on the control a
  // person just pressed takes the focus — on the move handle `windowDrag.js`
  // puts first in its header, which is also where it says what the arrow keys
  // do — and when that window goes away with the focus inside it, the focus
  // goes back to the control that opened it. A window a script opens (the
  // assistant opening Notes mid-reply) is never handed the focus: the person
  // did not just press its launcher. A window opened with the mouse is left
  // as it was.
  //
  // Windows are the ones `windowDrag.js` wired (`[data-window-keys]`), and the
  // launchers are the controls in the rail, the sidebar (its user bar holds
  // the Settings gear), the minimized-window dock, and other tool windows —
  // the Skills window has no launcher of its own and opens from the Brain's
  // Skills tab and its "Open Skills" buttons (`P9-06`).
  var WINDOW_SEL = '[data-window-keys]';
  var LAUNCH_WAIT_MS = 2000;   // a window that fetches before it shows (Tasks) is still "this press"
  var LAUNCH_POLL_MS = 50;

  /** Shown on screen, by the browser's own answer where it has one. */
  function shown(el) {
    if (!el) return false;
    if (typeof el.checkVisibility === 'function') return el.checkVisibility();
    for (var n = el; n && n !== document && n.style; n = n.parentNode) {
      if (n.hidden || (n.getAttribute && n.getAttribute('hidden') != null)) return false;
      if (n.style && n.style.display === 'none') return false;
      if (n.className && typeof n.className === 'string'
          && n.className.split(/\s+/).indexOf('hidden') >= 0) return false;
    }
    return true;
  }

  function isLauncher(el) {
    if (!el || !el.matches) return false;
    if (!el.matches('button, [data-a11y-activatable]')) return false;
    return !!(up(el, '#' + RAIL_ID) || up(el, '#sidebar') || up(el, '.minimized-dock-chip')
      || up(el, WINDOW_SEL));
  }

  function shownWindows() {
    return Array.prototype.filter.call(document.querySelectorAll(WINDOW_SEL), shown);
  }

  function firstFocusable(win) {
    var handle = win.querySelector('.window-move-handle');
    if (handle && shown(handle)) return handle;
    var all = win.querySelectorAll(
      'button:not([disabled]), a[href], input:not([type="hidden"]):not([disabled]), '
      + 'select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])');
    for (var i = 0; i < all.length; i++) {
      if (shown(all[i])) return all[i];
    }
    return null;
  }

  var pendingLaunch = null;

  function noteLaunch(from) {
    var before = shownWindows();
    var launch = { from: from, before: before, started: Date.now() };
    pendingLaunch = launch;
    (function check() {
      if (pendingLaunch !== launch) return;
      var fresh = shownWindows().filter(function (w) { return before.indexOf(w) < 0; });
      if (fresh.length) {
        pendingLaunch = null;
        var win = fresh[fresh.length - 1];
        // Only if the person has not moved on since pressing the launcher —
        // and a window that focused something of its own keeps it.
        // A window may have focused its own search box first. It still
        // needs the same way back when that search box disappears.
        if (up(document.activeElement, WINDOW_SEL) === win) {
          win._a11yOpener = from;
          return;
        }
        if (document.activeElement !== from) return;
        var target = firstFocusable(win);
        if (!target) return;
        win._a11yOpener = from;
        try { target.focus(); } catch (_) {}
        return;
      }
      if (Date.now() - launch.started < LAUNCH_WAIT_MS) setTimeout(check, LAUNCH_POLL_MS);
      else pendingLaunch = null;
    })();
  }

  // `B947` (f). The command palette chooses a tool from the keyboard without a
  // launcher button being pressed — Enter lands on its search box, which this
  // module rightly does not count as one. It says so instead, naming the
  // control the focus is returning to, and that control is treated as the
  // launcher: the window takes the focus when it appears, and gives it back
  // there when it closes. Same rules as a press: a person who has moved on, or
  // a window that focused something of its own, is left alone.
  document.addEventListener('pantheon:window-launch', function (e) {
    var from = e && e.detail && e.detail.from;
    if (from && typeof from.focus === 'function') noteLaunch(from);
  });

  // A tap need not move focus into a window. Remember the opener when
  // focus first arrives (even on Close itself), without a polling timer.
  var pointerDoor;
  document.addEventListener('pointerdown', function (e) {
    var button = e.target.closest && e.target.closest(
      '#icon-rail button, #sidebar [id^="tool-"][id$="-btn"], #user-bar-settings, #email-section-title');
    if (button) pointerDoor = { from: button, before: shownWindows(), at: Date.now() };
    else if (!up(e.target, WINDOW_SEL)) pointerDoor = null;
  }, true);

  // A phone hides the opening button with the drawer. Give the new
  // window a starting point for Back and Escape even if nothing inside
  // takes focus. Never focus a text field or raise the software keyboard.
  function focusFromDrawer(modal) {
    var door = pointerDoor;
    if (!modal || !door || Date.now() - door.at > LAUNCH_WAIT_MS || !up(door.from, '#sidebar')) return;
    var win = modal.matches(WINDOW_SEL) ? modal : modal.querySelector(WINDOW_SEL);
    if (!win || door.before.indexOf(win) >= 0) return;
    requestAnimationFrame(function () {
      if (pointerDoor !== door || !shown(win)) return;
      var active = document.activeElement;
      if (active !== document.body && active !== door.from) return;
      if (!win.hasAttribute('tabindex')) win.setAttribute('tabindex', '-1');
      win.focus({ preventScroll: true });
    });
  }

  /** The window the focus just left has gone: hand the focus back. */
  function giveFocusBack(win) {
    var opener = win._a11yOpener;
    if (!opener) return;
    if (win.isConnected !== false && shown(win)) return;   // still open: a click elsewhere
    win._a11yOpener = null;
    var a = document.activeElement;
    if (a && a !== document.body && a !== document.documentElement) return;
    if (opener.isConnected === false) return;
    var drawer = up(opener, '#sidebar');
    if (drawer && opener.getBoundingClientRect && document.elementFromPoint) {
      var r = opener.getBoundingClientRect();
      if (!r.width || !opener.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2))) {
        var close = document.getElementById('sidebar-drawer-close');
        opener = !drawer.classList.contains('hidden') && shown(close) && close.offsetWidth
          ? close : document.getElementById('hamburger-btn');
      }
    }
    // A departing phone sheet can keep the menu out of layout for the
    // last part of its exit. Restore only while focus still has no owner.
    if (opener && opener.id === 'hamburger-btn' && !shown(opener) && typeof ResizeObserver !== 'undefined') {
      var wait = new ResizeObserver(function () {
        if (!shown(opener)) return;
        wait.disconnect();
        clearTimeout(stop);
        if (document.activeElement === document.body && !shown(win)) opener.focus({ preventScroll: true });
      });
      var stop = setTimeout(function () { wait.disconnect(); }, LAUNCH_WAIT_MS);
      wait.observe(opener);
      return;
    }
    if (!shown(opener)) return;
    try { opener.focus({ preventScroll: true }); } catch (_) {}
  }

  // ---- Modal dialogs -----------------------------------------------------
  // Pantheon modals are plain <div class="modal-content"> boxes. Marking
  // them as ARIA dialogs lets screen readers announce them as dialogs and
  // exempts their content from the "all content in landmarks" rule. We also
  // normalize the modal title to heading level 2 (one below the page <h1>)
  // so heading order stays valid no matter which tag the markup uses.
  var titleSeq = 0;
  // Each modal "kind" is a container selector plus where to find its title
  // heading. Standard modals use .modal-content/.modal-header; the docked
  // Notes pane uses its own markup.
  // `overlay` is the full-screen layer the kind sits in — what would block the
  // page behind it, if anything does (`B949`, below).
  var MODAL_KINDS = [
    {
      sel: '.modal-content',
      heading: '.modal-header h1, .modal-header h2, .modal-header h3, ' +
               '.modal-header h4, .modal-header h5, .modal-header h6',
      overlay: '.modal'
    },
    { sel: '.notes-pane', heading: '.notes-pane-title', overlay: '.notes-pane-backdrop' }
  ];
  var MODAL_SEL = MODAL_KINDS.map(function (k) { return k.sel; }).join(',');

  // ---- Which dialogs block ---------------------------------------------------
  // `B949`. This module used to add `aria-modal="true"` to every dialog that
  // lacked it, and the tool windows lack it on purpose: they are dockable,
  // tiling windows over a page that stays usable — `.modal` is
  // `pointer-events: none` with no backdrop. Measured 2026-09-27: Brain,
  // Theme, Prompt, Rename session, Forge, Settings and Tasks all carried it at
  // runtime, so a screen reader that honours `aria-modal` kept its reading
  // cursor inside a window while the chat behind it went on working.
  //
  // So the attribute now says what the overlay does, read from the overlay
  // itself rather than from a list of which windows block: a dialog whose
  // overlay takes the pointer (`pointer-events` other than `none`) is modal,
  // and one whose overlay lets the page through is not. That covers the PDF
  // export (an inline `pointer-events: auto` and a backdrop, `document.js`)
  // and the phone layout, where every window becomes a bottom sheet over a
  // backdrop — which is why it is re-read when the viewport changes. A
  // dialog that came with its own `aria-modal` (the styled confirm and
  // prompt) is the author's word and is left alone; only an attribute this
  // module manages is ever written, and only when it changes.
  function kindFor(mc) {
    for (var i = 0; i < MODAL_KINDS.length; i++) {
      if (mc.matches && mc.matches(MODAL_KINDS[i].sel)) return MODAL_KINDS[i];
    }
    return null;
  }

  function blocksThePage(mc) {
    var kind = kindFor(mc);
    var overlay = kind && up(mc, kind.overlay);
    if (!overlay || typeof getComputedStyle !== 'function') return false;
    try { return getComputedStyle(overlay).pointerEvents !== 'none'; } catch (_) { return false; }
  }

  function syncModality(mc) {
    if (!mc || !mc.dataset || mc.dataset.a11yModal !== 'auto') return;
    var want = blocksThePage(mc);
    if (want && mc.getAttribute('aria-modal') !== 'true') mc.setAttribute('aria-modal', 'true');
    else if (!want && mc.hasAttribute('aria-modal')) mc.removeAttribute('aria-modal');
  }

  function syncAllModality() {
    document.querySelectorAll('[data-a11y-modal="auto"]').forEach(syncModality);
  }

  function enhanceModal(mc, headingSel) {
    if (!mc || mc.nodeType !== 1 || mc.dataset.a11yDialog === '1') return;
    mc.dataset.a11yDialog = '1';
    if (!mc.hasAttribute('role')) mc.setAttribute('role', 'dialog');
    if (!mc.hasAttribute('aria-modal')) {
      mc.dataset.a11yModal = 'auto';
      syncModality(mc);
    }

    var heading = headingSel && mc.querySelector(headingSel);
    if (heading) {
      if (!heading.id) heading.id = 'a11y-modal-title-' + (++titleSeq);
      if (!mc.hasAttribute('aria-labelledby')) {
        mc.setAttribute('aria-labelledby', heading.id);
      }
      // Modal titles sit one level below the page <h1>; normalize so heading
      // order stays valid regardless of the tag the markup happens to use.
      if (!heading.hasAttribute('aria-level')) heading.setAttribute('aria-level', '2');
    }
  }

  function enhanceModals(root) {
    var scope = root || document;
    MODAL_KINDS.forEach(function (k) {
      scope.querySelectorAll(k.sel).forEach(function (mc) { enhanceModal(mc, k.heading); });
    });
  }

  function headingSelFor(el) {
    for (var i = 0; i < MODAL_KINDS.length; i++) {
      if (el.matches(MODAL_KINDS[i].sel)) return MODAL_KINDS[i].heading;
    }
    return null;
  }

  // Delegated keyboard activation. We only act when the focused element is
  // itself an enhanced row (keydown targets the focused element), so a press
  // on a nested native button is left to the browser's own handling.
  document.addEventListener('keydown', function (e) {
    var el = e.target;
    if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') {
      // `P10-06`. Noted before the press is answered: a native button runs
      // its click after this listener, and the window it opens is looked for
      // from then on (see `noteLaunch`).
      if (isLauncher(el)) noteLaunch(el);
      if (!el || !el.matches || !el.matches('[data-a11y-activatable]')) return;
      e.preventDefault(); // Space would otherwise scroll the page
      el.click();
      return;
    }
    // `P10-06`. The rail's arrows ride the SAME delegated listener rather than
    // one of their own. Two keydown listeners on `document` is two places to
    // discover that a key is already taken, and this module exists because the
    // first one was not enough on its own.
    if (RAIL_KEYS.indexOf(e.key) < 0) return;
    if (!el) return;
    var btn = up(el, RAIL_ITEM);
    if (!btn) return;
    var rail = up(btn, '#' + RAIL_ID);
    if (!rail) return;
    if (moveRailFocus(rail, btn, e.key)) e.preventDefault();
  });

  // Focus entering the rail from outside (a Tab press, or a script) decides
  // where the single tab stop sits next, so Shift+Tab back into the rail
  // returns to the button the user left rather than to the top of the strip.
  document.addEventListener('focusin', function (e) {
    var el = e.target;
    if (!el) return;
    if (pointerDoor && el !== pointerDoor.from) {
      var win = up(el, WINDOW_SEL);
      if (win && pointerDoor.before.indexOf(win) === -1) win._a11yOpener = pointerDoor.from;
      pointerDoor = null;
    }
    var btn = up(el, RAIL_ITEM);
    if (!btn) return;
    var rail = up(btn, '#' + RAIL_ID);
    if (rail) setRailTabStop(rail, btn);
  });

  // `P10-06`. A focused control that is hidden or removed loses the focus to
  // <body> — Chromium fires `focusout` with no `relatedTarget` when it does
  // (measured, Chrome 141, for both). If that control was in a window this
  // module handed the focus to, and the window is what went away, the focus
  // goes back to the launcher. A `focusout` into nothing while the window is
  // still open is a click on the page, and is left alone.
  document.addEventListener('focusout', function (e) {
    var el = e.target;
    if (!el || e.relatedTarget) return;
    var win = up(el, WINDOW_SEL);
    if (!win || !win._a11yOpener) return;
    setTimeout(function () { giveFocusBack(win); }, 0);
  });

  function init() {
    enhanceAll(document);
    enhanceModals(document);
    enhanceRail(document.getElementById(RAIL_ID));

    // `B949`. The phone layout turns every window into a sheet over a
    // backdrop, and the stylesheet may still be arriving when this first runs;
    // re-read after it has loaded and whenever the viewport changes.
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      var modalityFrame = 0;
      var raf = window.requestAnimationFrame || function (fn) { return setTimeout(fn, 16); };
      window.addEventListener('resize', function () {
        if (modalityFrame) return;
        modalityFrame = raf(function () { modalityFrame = 0; syncAllModality(); });
      });
      window.addEventListener('load', syncAllModality);
      window.addEventListener('pantheon:modal-opened', function (e) {
        focusFromDrawer(e.detail && e.detail.modal);
      });
    }

    // Sidebar content is re-rendered as the user navigates (session lists,
    // tool sub-rows, etc.). Watch for new rows and enhance them too.
    var sidebar = document.getElementById('sidebar');
    if (sidebar && 'MutationObserver' in window) {
      new MutationObserver(function (muts) {
        for (var i = 0; i < muts.length; i++) {
          var added = muts[i].addedNodes;
          for (var j = 0; j < added.length; j++) {
            var n = added[j];
            if (n.nodeType !== 1) continue;
            if (n.matches && n.matches(ROW_SELECTOR)) enhanceRow(n);
            if (n.querySelectorAll) enhanceAll(n);
          }
        }
      }).observe(sidebar, { childList: true, subtree: true });
    }

    // Customize UI hides rail launchers by writing `style.display`, and the
    // one holding the tab stop can be among them — which would leave the rail
    // with no way in at all. Watching `style` on the rail's own subtree is 18
    // elements and one attribute, and it re-picks the stop the moment one
    // disappears. `setRailTabStop` writes `tabindex`, never `style`, so this
    // cannot observe its own work.
    var _rail = document.getElementById(RAIL_ID);
    if (_rail && 'MutationObserver' in window) {
      new MutationObserver(function () {
        setRailTabStop(_rail, null);
      }).observe(_rail, { attributes: true, subtree: true, attributeFilter: ['style'] });
    }

    // Back can restore the drawer after a tool has already returned focus
    // to its toggle. Keep the keyboard on the visible side of the drawer.
    var sidebar = document.getElementById('sidebar');
    if (sidebar && 'MutationObserver' in window) {
      new MutationObserver(function () {
        var toggle = document.getElementById('hamburger-btn');
        if (!toggle || document.activeElement !== toggle || !shown(sidebar)) return;
        var close = document.getElementById('sidebar-drawer-close');
        if (shown(close) && close.offsetWidth) close.focus({ preventScroll: true });
      }).observe(sidebar, { attributes: true, attributeFilter: ['class'] });
    }

    // Some modals (Notes, Tasks, …) are injected at runtime, usually as
    // direct children of <body>. Catch those without paying for a deep
    // subtree observer over the whole document.
    if ('MutationObserver' in window) {
      new MutationObserver(function (muts) {
        for (var i = 0; i < muts.length; i++) {
          var added = muts[i].addedNodes;
          for (var j = 0; j < added.length; j++) {
            var n = added[j];
            if (n.nodeType !== 1) continue;
            // Tasks arrives already visible, before modal-opened is wired.
            if (pointerDoor && n.matches && n.matches('.modal')) focusFromDrawer(n);
            if (n.matches && n.matches(MODAL_SEL)) enhanceModal(n, headingSelFor(n));
            if (n.querySelector && n.querySelector(MODAL_SEL)) enhanceModals(n);
          }
        }
      }).observe(document.body, { childList: true });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
