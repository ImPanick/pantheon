// SPDX-License-Identifier: AGPL-3.0-or-later
// One way for a menu, popover or tooltip to sit beside the thing that opened
// it: inside the window, flipped or slid when an edge is near, above the
// sidebars and panes, and never cut off by a parent that scrolls or clips.
//
// Why one module: the owner, 2026-12-11, "UI/UX Alignment pass. All menues,
// etc.. Need to be checked and verified", after Apollo's space menu opened
// under the icon rail (it hung off the button's right edge, so its left third
// went behind the rail) and the workspace's "Open Apollo" tooltip was cut in
// half by the workspace column. Each surface had placed itself with its own
// `position: absolute` and one edge rule, so each broke at a different window
// width. Here the rule is written once:
//
//   placeFloat()   the arithmetic, no DOM: where a box of a size goes beside
//                  an anchor in a viewport. Tests read it directly.
//   anchorFloat()  a live panel: lifted into the browser's top layer (the
//                  popover API, so no ancestor's overflow, z-index or
//                  transform can clip or bury it), placed by placeFloat, and
//                  kept placed while the window scrolls or resizes.
//   bindFloat()    the same, switched on and off by the panel's own `hidden`
//                  attribute or display, for menus that already toggle those.
//   initFloatTips() one tooltip for every `.ctl-tip[data-tip]` control,
//                  placed the same way (it replaced a CSS ::after tooltip that
//                  any clipping parent cut off).
//
// The panel keeps its place in the DOM, so its stylesheet rules, its theme
// variables and its click-outside handlers all still apply; only where it is
// drawn changes. `static/style.css` "Floating layer" resets what the browser's
// own popover style would otherwise add.

const MARGIN = 8;   // the panel's closest approach to the window's edge
const GAP = 6;      // between the anchor and the panel

const OPP = { top: 'bottom', bottom: 'top', left: 'right', right: 'left' };

/**
 * Where a box goes beside an anchor.
 *
 * anchor: { left, top, right, bottom } in viewport pixels.
 * size:   { width, height } of the box.
 * view:   { width, height } of the viewport.
 * opts.side  'bottom' | 'top' | 'right' | 'left' — the side it prefers.
 * opts.align 'start' | 'center' | 'end' — along that side; 'auto' (the
 *            default) is start when the anchor sits in the window's first
 *            half and end in its second, so a menu opens toward the room.
 *
 * It takes the preferred side when the box fits there, else the opposite side
 * when that has more room; it slides along the side to stay inside the
 * window (trying the other alignment first, so a menu at the right edge
 * hangs leftward from its button rather than floating free of it); and when
 * the box is taller (or wider) than the room on its side it says so in
 * maxHeight (maxWidth), so the panel scrolls instead of leaving the window.
 */
export function placeFloat(anchor, size, view, opts = {}) {
  const margin = opts.margin ?? MARGIN;
  const gap = opts.gap ?? GAP;
  let side = OPP[opts.side] ? opts.side : 'bottom';
  const W = view.width, H = view.height;
  const a = { left: anchor.left, top: anchor.top, right: anchor.right, bottom: anchor.bottom };
  const vert0 = side === 'top' || side === 'bottom';
  const mid = vert0 ? (a.left + a.right) / 2 < W / 2 : (a.top + a.bottom) / 2 < H / 2;
  const align = ['start', 'center', 'end'].includes(opts.align) ? opts.align : (mid ? 'start' : 'end');
  const w = Math.max(0, size.width), h = Math.max(0, size.height);
  const vertical = side === 'top' || side === 'bottom';

  // Room on each side of the anchor, inside the margin.
  const room = {
    bottom: H - margin - (a.bottom + gap),
    top: (a.top - gap) - margin,
    right: W - margin - (a.right + gap),
    left: (a.left - gap) - margin,
  };
  const need = vertical ? h : w;
  if (room[side] < need && room[OPP[side]] > room[side]) side = OPP[side];

  // Across: the side picks the coordinate; the room left caps the size.
  let left, top, maxWidth = null, maxHeight = null;
  if (side === 'bottom') top = a.bottom + gap;
  else if (side === 'top') top = a.top - gap - Math.min(h, Math.max(0, room.top));
  else if (side === 'right') left = a.right + gap;
  else left = a.left - gap - Math.min(w, Math.max(0, room.left));
  if (vertical && h > room[side]) maxHeight = Math.max(0, Math.floor(room[side]));
  if (!vertical && w > room[side]) maxWidth = Math.max(0, Math.floor(room[side]));
  if (side === 'top' && maxHeight !== null) top = margin;
  if (side === 'left' && maxWidth !== null) left = margin;

  // Along: the alignment, then the other alignment, then a slide.
  const along = (start, end, len, limit) => {
    const at = { start, end: end - len, center: (start + end) / 2 - len / 2 };
    const fits = (x) => x >= margin - 0.5 && x + len <= limit - margin + 0.5;
    let x = at[align];
    if (!fits(x)) {
      const other = align === 'start' ? 'end' : align === 'end' ? 'start' : null;
      if (other && fits(at[other])) x = at[other];
    }
    const lo = margin, hi = limit - margin - len;
    if (hi < lo) return { x: margin, cap: Math.max(0, limit - 2 * margin) };
    return { x: Math.min(Math.max(x, lo), hi), cap: null };
  };
  let used = align;
  if (vertical) {
    const r = along(a.left, a.right, w, W);
    left = r.x;
    if (r.cap !== null) maxWidth = r.cap;
    used = _usedAlign(left, w, a.left, a.right);
  } else {
    const r = along(a.top, a.bottom, h, H);
    top = r.x;
    if (r.cap !== null) maxHeight = r.cap;
    used = _usedAlign(top, h, a.top, a.bottom);
  }
  return { left: Math.round(left), top: Math.round(top), side, align: used, maxWidth, maxHeight };
}

function _usedAlign(x, len, start, end) {
  if (Math.abs(x - start) < 1) return 'start';
  if (Math.abs(x + len - end) < 1) return 'end';
  if (Math.abs(x + len / 2 - (start + end) / 2) < 1) return 'center';
  return 'shifted';
}

// ── live panels ──────────────────────────────────────────────────────────────

const _live = new Map();   // panel -> { anchor, opts, onMove, ro }

// The window's events, where there is a window (the node tests load this
// module beside a stub document and no window).
const _win = typeof window !== 'undefined' && window && typeof window.addEventListener === 'function' ? window : null;
function _on(type, fn, cap) { if (_win) _win.addEventListener(type, fn, cap); }
function _off(type, fn, cap) { if (_win) _win.removeEventListener(type, fn, cap); }

function _canLift(panel) {
  return typeof panel.showPopover === 'function';
}

function _zoom(el) {
  // `zoom` on the root (Settings → text size) scales every CSS length the
  // panel is given; the rectangles the browser reports are not scaled.
  const z = el && el.currentCSSZoom;
  return typeof z === 'number' && z > 0 ? z : 1;
}

function _shown(panel) {
  if (!panel.isConnected || panel.hidden) return false;
  return getComputedStyle(panel).display !== 'none';
}

/** Put a shown panel beside its anchor now. */
function _place(panel) {
  const st = _live.get(panel);
  if (!st) return;
  // A menu its own code took out of the page is done: stop following it.
  if (!panel.isConnected) { releaseFloat(panel); return; }
  const anchor = typeof st.anchor === 'function' ? st.anchor() : st.anchor;
  if (!anchor || !anchor.isConnected) return;
  const z = _zoom(panel);
  const s = panel.style;
  if (st.opts.place === false) { _nudge(panel, z); return; }
  // Measure at the size it wants: drop the caps from the last placement.
  s.maxHeight = st.baseMaxHeight;
  s.maxWidth = st.baseMaxWidth;
  const r = anchor.getBoundingClientRect();
  const box = _size(panel, z);
  const view = { width: document.documentElement.clientWidth || innerWidth, height: innerHeight };
  // The gap is a length in the page's own pixels, so it scales with the page.
  const o = st.opts.gap === undefined ? { ...st.opts, gap: GAP * z } : { ...st.opts, gap: st.opts.gap * z };
  const p = placeFloat(r, box, view, o);
  s.left = `${p.left / z}px`;
  s.top = `${p.top / z}px`;
  if (p.maxHeight !== null) s.maxHeight = `${p.maxHeight / z}px`;
  if (p.maxWidth !== null) s.maxWidth = `${p.maxWidth / z}px`;
  panel.dataset.floatSide = p.side;
  panel.dataset.floatAlign = p.align;
}

/** The panel's laid-out size in viewport pixels. Not its bounding box: a
 *  menu that opens with a scale animation measures small for its first
 *  frames, and a place worked out from that is off once it grows. */
function _size(panel, z) {
  const w = panel.offsetWidth, h = panel.offsetHeight;
  if (w > 0 && h > 0) return { width: w * z, height: h * z };
  const b = panel.getBoundingClientRect();
  return { width: b.width, height: b.height };
}

/** Lift-only mode: the panel keeps the place its own code gave it, and is
 *  only slid back inside the window if that place runs past an edge. */
function _nudge(panel, z) {
  const r = panel.getBoundingClientRect();
  const W = document.documentElement.clientWidth || innerWidth, H = innerHeight;
  const dx = r.right > W - MARGIN ? (W - MARGIN) - r.right : (r.left < MARGIN ? MARGIN - r.left : 0);
  const dy = r.bottom > H - MARGIN ? (H - MARGIN) - r.bottom : (r.top < MARGIN ? MARGIN - r.top : 0);
  if (!dx && !dy) return;
  const s = panel.style;
  s.left = `${Math.max(MARGIN, r.left + dx) / z}px`;
  s.top = `${Math.max(MARGIN, r.top + dy) / z}px`;
  s.right = 'auto';
  s.bottom = 'auto';
}

/**
 * Lift `panel` into the top layer beside `anchor` (an element, or a function
 * returning one) and keep it there until release(). opts: side, align, gap,
 * margin as placeFloat takes them; keepWidth (default true) keeps the width
 * the panel had where its stylesheet draws it; place: false lifts a
 * `position: fixed` panel that already places itself (its own left/top stay,
 * only an edge it runs past is corrected). Returns { update, release }.
 */
export function anchorFloat(anchor, panel, opts = {}) {
  if (!panel) return { update() {}, release() {} };
  if (_live.has(panel)) {
    const st = _live.get(panel);
    st.anchor = anchor; st.opts = opts;
    _place(panel);
    return st.handle;
  }
  const s = panel.style;
  const st = {
    anchor, opts,
    baseMaxHeight: s.maxHeight, baseMaxWidth: s.maxWidth,
    saved: { position: s.position, left: s.left, top: s.top, right: s.right, bottom: s.bottom, margin: s.margin, transform: s.transform, width: s.width },
    lifted: false,
  };
  // The width it has where its stylesheet draws it, kept: lifted out, a
  // shrink-to-fit panel would measure against the whole window and grow.
  // Its computed width, not its bounding box, which a scale animation shrinks.
  let inPlace = '';
  if (opts.keepWidth !== false && opts.place !== false && _shown(panel)) {
    const w = getComputedStyle(panel).width;
    if (/px$/.test(w) && parseFloat(w) > 0) inPlace = w;
  }
  _live.set(panel, st);
  panel.classList.add('float-layer');
  if (_canLift(panel)) {
    if (!panel.hasAttribute('popover')) panel.setAttribute('popover', 'manual');
    try { if (!panel.matches(':popover-open')) panel.showPopover(); st.lifted = true; } catch (_) { st.lifted = false; }
  }
  if (opts.place !== false) {
    s.position = 'fixed';
    if (inPlace) s.width = inPlace;
    s.right = 'auto';
    s.bottom = 'auto';
    s.margin = '0';
  }
  const onMove = () => { if (_live.has(panel)) _place(panel); };
  st.onMove = onMove;
  _on('resize', onMove);
  _on('scroll', onMove, true);
  if (typeof ResizeObserver === 'function') {
    st.ro = new ResizeObserver(onMove);
    st.ro.observe(panel);
    const a = typeof anchor === 'function' ? anchor() : anchor;
    if (a) st.ro.observe(a);
  }
  _place(panel);
  // Once more after the opener's own code has run: some set their position
  // just after showing the panel, and that would undo this one.
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(onMove);
  st.handle = {
    update: () => _place(panel),
    release: () => releaseFloat(panel),
  };
  return st.handle;
}

/** Put a panel back where its stylesheet draws it. */
export function releaseFloat(panel) {
  const st = _live.get(panel);
  if (!st) return;
  _live.delete(panel);
  _off('resize', st.onMove);
  _off('scroll', st.onMove, true);
  if (st.ro) st.ro.disconnect();
  if (st.lifted) {
    try { if (panel.matches(':popover-open')) panel.hidePopover(); } catch (_) { /* already closed */ }
  }
  if (panel.getAttribute('popover') === 'manual') panel.removeAttribute('popover');
  panel.classList.remove('float-layer');
  const s = panel.style;
  for (const [k, v] of Object.entries(st.saved)) s[k] = v;
  s.maxHeight = st.baseMaxHeight;
  s.maxWidth = st.baseMaxWidth;
  delete panel.dataset.floatSide;
  delete panel.dataset.floatAlign;
}

/**
 * Float `panel` whenever it is shown and put it back when it is hidden, for a
 * menu that opens and closes itself by its `hidden` attribute, a class or an
 * inline display. Returns a function that stops watching.
 */
export function bindFloat(anchor, panel, opts = {}) {
  if (!panel || typeof MutationObserver !== 'function') return () => {};
  let busy = false;
  const sync = () => {
    if (busy) return;
    busy = true;
    try {
      const on = _shown(panel);
      if (on && !_live.has(panel)) anchorFloat(anchor, panel, opts);
      else if (!on && _live.has(panel)) releaseFloat(panel);
    } finally { busy = false; }
  };
  const mo = new MutationObserver(sync);
  mo.observe(panel, { attributes: true, attributeFilter: ['hidden', 'class', 'style'] });
  sync();
  return () => { mo.disconnect(); releaseFloat(panel); };
}

// ── the tooltip ─────────────────────────────────────────────────────────────

const TIP_SEL = '.ctl-tip[data-tip]';
let _tip = null, _tipFor = null, _tipTimer = 0, _tipMo = null;

function _tipSide(el) {
  const c = el.classList;
  if (c.contains('ctl-tip-above') || c.contains('ctl-tip-top')) return { side: 'top', align: 'center' };
  if (c.contains('ctl-tip-right')) return { side: 'right', align: 'center' };
  if (c.contains('ctl-tip-left')) return { side: 'left', align: 'center' };
  if (c.contains('ctl-tip-end')) return { side: 'bottom', align: 'end' };
  return { side: 'bottom', align: 'center' };
}

function _tipEl() {
  if (_tip && _tip.isConnected) return _tip;
  _tip = document.createElement('div');
  _tip.className = 'float-tip';
  _tip.id = 'float-tip';
  _tip.setAttribute('role', 'tooltip');
  _tip.hidden = true;
  document.body.appendChild(_tip);
  return _tip;
}

function _showTip(el) {
  const text = el.getAttribute('data-tip');
  // No name over a menu its own button has open.
  if (!text || el.matches('[aria-expanded="true"], .is-open')) { _hideTip(); return; }
  const tip = _tipEl();
  _tipFor = el;
  tip.textContent = text;
  tip.classList.toggle('is-wrap', el.hasAttribute('data-tip-wrap'));
  tip.hidden = false;
  anchorFloat(el, tip, { ..._tipSide(el), gap: 8, keepWidth: false });
  tip.classList.add('is-on');
  // The words can change while it shows (the workspace's tabs say "· open"
  // the moment a surface opens).
  if (_tipMo) _tipMo.disconnect();
  _tipMo = new MutationObserver(() => {
    if (_tipFor !== el) return;
    const t = el.getAttribute('data-tip');
    if (!t || !el.isConnected) { _hideTip(); return; }
    if (tip.textContent !== t) { tip.textContent = t; _place(tip); }
  });
  _tipMo.observe(el, { attributes: true, attributeFilter: ['data-tip'] });
}

function _hideTip() {
  clearTimeout(_tipTimer);
  _tipFor = null;
  if (_tipMo) { _tipMo.disconnect(); _tipMo = null; }
  if (!_tip) return;
  _tip.classList.remove('is-on');
  releaseFloat(_tip);
  _tip.hidden = true;
}

/** One tooltip for every `.ctl-tip[data-tip]`, on hover after a beat and at
 *  once on keyboard focus. Safe to call more than once. */
export function initFloatTips(root = document) {
  if (root.__floatTips) return;
  root.__floatTips = true;
  root.addEventListener('pointerover', (e) => {
    const el = e.target && e.target.closest ? e.target.closest(TIP_SEL) : null;
    if (el === _tipFor) return;
    clearTimeout(_tipTimer);
    if (!el) { if (_tipFor) _hideTip(); return; }
    if (_tipFor) _hideTip();
    _tipTimer = setTimeout(() => _showTip(el), 350);
  });
  root.addEventListener('pointerout', (e) => {
    const el = e.target && e.target.closest ? e.target.closest(TIP_SEL) : null;
    if (!el) return;
    if (e.relatedTarget && el.contains(e.relatedTarget)) return;
    clearTimeout(_tipTimer);
    if (_tipFor === el) _hideTip();
  });
  root.addEventListener('focusin', (e) => {
    const el = e.target && e.target.closest ? e.target.closest(TIP_SEL) : null;
    if (!el || !el.matches(':focus-visible')) return;
    clearTimeout(_tipTimer);
    _showTip(el);
  });
  root.addEventListener('focusout', (e) => {
    if (_tipFor && e.target === _tipFor) _hideTip();
  });
  root.addEventListener('pointerdown', () => { if (_tipFor) _hideTip(); }, true);
  root.addEventListener('keydown', (e) => { if (e.key === 'Escape' && _tipFor) _hideTip(); }, true);
  _on('blur', () => { if (_tipFor) _hideTip(); });
}

if (typeof document !== 'undefined' && document.addEventListener) {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => initFloatTips());
  else initFloatTips();
}
