// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2612`. A few of the stylesheet's rules style a box by what it holds: an
// expanded card hides the rest of its panel, a run's open canvas hides the
// run list's details, a header's button group sits on its centre line. Written
// as `X:has(…) > *` or `div:has(…)`, the browser has to ask that question again
// whenever anything on the page changes, an editor's lines and cursor
// included, and each time it worked out the styles of the whole page again:
// selecting text in the Code page cost 60 ms a move (the browser test's
// `:has()` build-up). Here each question is asked by script instead, only
// when something outside an editor or a terminal changed, once a frame, and
// its answer kept as a class on the box; the stylesheet reads the class.
//
// Each bridge: `anchor`, the boxes; `has`, what one must hold (relative to the
// box, as `:has()` reads it); `cls`, the class it gets while it does.

export const BRIDGES = Object.freeze([
  // style.css: an expanded Library or Forge card hides the rest of its panel.
  { anchor: '.admin-card', has: '.doclib-card-expanded', cls: 'has-card-expanded' },
  { anchor: '.admin-card', has: '.doclib-chat-row.doclib-card-expanded', cls: 'has-chat-expanded' },
  // style.css: a workflow run's open canvas, on a phone, leaves only its marks.
  { anchor: '.wf-runs', has: ':scope > .wf-run-canvas.wb-panel-open', cls: 'has-run-panel' },
  // style.css: the photo editor open pins the Gallery's height.
  { anchor: '.gallery-modal-content', has: '#gallery-editor-container[style*="flex"]', cls: 'has-photo-editor' },
  // cockpit.css: a window header's button group, and two rows of Settings and Compare.
  { anchor: ':is(.modal-header, .notes-pane-header, .research-pane-header) > div',
    has: ':scope > :is(.close-btn, .modal-close, .modal-minimize-btn, .minimize-btn)', cls: 'has-close-group' },
  { anchor: '.admin-card > div:first-child', has: ':scope > h2 ~ .memory-toolbar-btn', cls: 'has-heading-buttons' },
  { anchor: '#compare-model-overlay .modal-body > div', has: ':scope > input[type="number"]', cls: 'has-number-field' },
  { anchor: '#set-forgeServers > div', has: ':scope > #set-forge-server-add', cls: 'has-server-add' },
]);

/**
 * Flags on `<body>` for one element's state, where the stylesheet asked
 * `body:has(…)` of it. Performance (2026-12-23): Chromium answers
 * `body:has(.doc-version-panel:not(.hidden))` by walking the whole page each
 * time it restyles the element the rule styles, and it restyled it on every
 * token of a streaming reply: 2.5 ms a time, the most expensive selector on
 * the page by twenty times (the shell probe's selector statistics), and with
 * it gone the next `body:has()` took its place (`.sidebar.right-side`, 2.3 ms).
 * A `body:has()` whose answer is "no" walks the page each time; these read a
 * class on `<body>` instead, set here when what they ask about changes.
 */
export const FLAGS = Object.freeze([
  // style.css: version history open in the document pane hides the hamburger.
  { sel: '#doc-version-panel:not(.hidden)', cls: 'has-doc-versions' },
  // style.css: the sidebar on the right flips New chat and the incognito badge.
  { sel: '.sidebar.right-side', cls: 'has-sidebar-right' },
  // style.css: Notes docked right moves the toasts to the left.
  { sel: '.notes-pane.modal-right-docked', cls: 'has-notes-right-docked' },
  // style.css: Compare mode, and (on a phone) Notes, hide the hamburger.
  { sel: '.compare-active', cls: 'has-compare-active' },
  { sel: '#notes-pane', cls: 'has-notes-pane' },
  // style.css: on a phone, the drawer's dim layer with the drawer put away.
  { sel: '#sidebar.hidden', cls: 'has-sidebar-hidden' },
  { sel: '#icon-rail.mobile-mini', cls: 'has-rail-mobile-mini' },
]);

/** Where a change can't touch a bridge's answer: inside an editor or a terminal. */
const QUIET = '.cm-editor, .xterm';

/**
 * What a bridge's answer can turn on: an element of these added, taken away,
 * or given or relieved of a class (or, for the photo editor, a style). A
 * line of text rewritten, as a status bar does on every cursor move, is not.
 */
const WATCH = ['doclib-card-expanded', 'doclib-chat-row', 'wf-run-canvas', 'wb-panel-open',
  'close-btn', 'modal-close', 'modal-minimize-btn', 'minimize-btn', 'memory-toolbar-btn',
  'gallery-editor-container', 'set-forge-server-add', 'doc-version-panel',
  // FLAGS: the classes and ids they read.
  'right-side', 'modal-right-docked', 'notes-pane', 'compare-active', 'sidebar', 'icon-rail', 'mobile-mini'];
// Each entry names a whole class or id. A state change on .icon-rail-btn
// or .sidebar-notif-dot cannot move #icon-rail or hide #sidebar. Treating
// those prefixes as matches scanned every window each time the rail re-lit.
const _names = new Set(WATCH);
const _watched = (text) => !!text && text.split(/[\t\n\f\r ]+/).some((name) => _names.has(name));

// A bridge's answer for a box reads only that box's own subtree, and which
// elements are boxes reads the box and its parent (`:first-child`, `> div`).
// So an element added or taken away can change an answer only where it lands
// inside a box or a box's parent, or is (or holds) a box itself. Anything else
// cannot, and while a reply streams that is every change on the page: each
// token's new paragraph in the chat used to set off all eight bridges'
// page-wide searches once a frame, the most expensive thing the page did
// while streaming (568 ms of `querySelectorAll` in a 10 s reply, the shell's
// browser probe, 2026-12-23).
const _parentOf = (sel) => {
  const i = sel.lastIndexOf('>');
  return i > 0 ? sel.slice(0, i).trim() : '';
};
const BOXES = [...BRIDGES.map((b) => b.anchor), ...FLAGS.map((f) => f.sel)].join(', ');
const NEAR = [...new Set(BRIDGES.flatMap((b) => [b.anchor, _parentOf(b.anchor)]).filter(Boolean))].join(', ');

function _nearABox(el) {
  try { return !!el.closest(NEAR); } catch (_) { return true; }
}

function _isOrHoldsABox(n) {
  if (!n || n.nodeType !== 1) return false;
  try { return n.matches(BOXES) || !!n.querySelector(BOXES); } catch (_) { return true; }
}

/** Whether any of the observer's records could change a bridge's answer. */
export function matters(records) {
  for (const r of records) {
    const t = r.target;
    const el = t && (t.nodeType === 1 ? t : t.parentElement);
    if (!el) continue;
    if (typeof el.closest === 'function' && el.closest(QUIET)) continue;
    if (r.type === 'childList') {
      const nodes = [...(r.addedNodes || []), ...(r.removedNodes || [])];
      if (!nodes.some((n) => n && n.nodeType === 1)) continue;
      if (typeof el.closest !== 'function') return true;
      if (_nearABox(el) || nodes.some(_isOrHoldsABox)) return true;
      continue;
    }
    if (r.type === 'attributes') {
      if (r.attributeName === 'type' || r.attributeName === 'id') return true;
      if (_watched(String(el.className && el.className.baseVal !== undefined ? el.className.baseVal : el.className))
          || _watched(r.oldValue) || _watched(el.id)) return true;
    }
  }
  return false;
}

/** Bring every bridge's class in line with what the page holds now. */
export function syncBridges(root = document) {
  const body = root.body || (typeof document !== 'undefined' ? document.body : null);
  if (body) {
    for (const f of FLAGS) {
      let on = false;
      try { on = !!root.querySelector(f.sel); } catch (_) { on = false; }
      if (body.classList.contains(f.cls) !== on) body.classList.toggle(f.cls, on);
    }
  }
  for (const b of BRIDGES) {
    let boxes;
    try { boxes = root.querySelectorAll(b.anchor); } catch (_) { continue; }
    for (const box of boxes) {
      let on = false;
      try { on = !!box.querySelector(b.has); } catch (_) { on = false; }
      if (box.classList.contains(b.cls) !== on) box.classList.toggle(b.cls, on);
    }
  }
}

let _frame = 0;
function _later() {
  if (_frame) return;
  _frame = requestAnimationFrame(() => { _frame = 0; syncBridges(); });
}

export function initBridges() {
  if (typeof document === 'undefined' || typeof MutationObserver !== 'function') return;
  syncBridges();
  new MutationObserver((records) => { if (matters(records)) _later(); })
    .observe(document.body, { subtree: true, childList: true, attributes: true, attributeOldValue: true,
                              attributeFilter: ['class', 'style', 'id', 'type'] });
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initBridges);
  else initBridges();
}
