// SPDX-License-Identifier: AGPL-3.0-or-later
// Apollo's orb, the parts with no DOM (phase 6): which mood the signals add up
// to, how each mood looks, where the orb sits, and where a marked line range
// is. `apolloOrb.js` draws it; the cases in
// `tests/test_apollos_orb_shows_its_mood_and_points_js.py` read these.

/** Moods, most pressing first. Listening beats speaking: when the person
 *  talks, the orb is theirs. Needs you is the colour of the resting orb. */
export const MOODS = ['listening', 'speaking', 'thinking', 'needs', 'idle'];

export const MOOD_WORDS = {
  listening: 'listening',
  speaking: 'speaking',
  thinking: 'thinking',
  needs: 'something needs you',
  idle: 'idle',
};

/** One mood from what the page has said. `s` holds booleans:
 *  listening (dictation on), speaking (a reply being read aloud), thinking
 *  (Apollo's chat is busy), needs (a task waits on the person). */
export function mood(s) {
  const x = s || {};
  for (const m of MOODS) if (m !== 'idle' && x[m]) return m;
  return 'idle';
}

// The sun: a warm core, a corona, and how each mood moves it. Periods are in
// seconds; amp is how far the glow swells. Kept here so a test can hold the
// moods apart and the canvas only reads numbers.
const LOOK = {
  idle:      { core: '#ffd27a', rim: '#f29e38', halo: 'rgba(255,190,90,', period: 4.2, amp: 0.06, swirl: 0,    ring: 0 },
  listening: { core: '#fff3d1', rim: '#ffc45c', halo: 'rgba(255,230,170,', period: 1.1, amp: 0.10, swirl: 0,    ring: 1 },
  thinking:  { core: '#ffe08a', rim: '#f5a524', halo: 'rgba(255,200,90,', period: 2.0, amp: 0.08, swirl: 1.6,  ring: 0 },
  speaking:  { core: '#ffe9a8', rim: '#f7b13d', halo: 'rgba(255,214,120,', period: 0.9, amp: 0.12, swirl: 0.4,  ring: 2 },
  needs:     { core: '#ffc04d', rim: '#e8700c', halo: 'rgba(255,150,40,', period: 1.6, amp: 0.12, swirl: 0,    ring: 0 },
};

export function look(m) { return LOOK[m] || LOOK.idle; }

/** How big the glow is at time `t` (seconds). `level` (0..1) is the voice's
 *  loudness while speaking; with no level the swell is the mood's own beat.
 *  `still` holds it at rest, for reduced motion. */
export function glow(m, t, level = null, still = false) {
  const L = look(m);
  if (still) return 1;
  if (m === 'speaking' && typeof level === 'number' && level >= 0) {
    return 1 + Math.min(1, level) * L.amp * 2.2;
  }
  return 1 + Math.sin((t / L.period) * Math.PI * 2) * L.amp;
}

/** Keep a square of `size` inside the viewport with `margin` round it. */
export function clamp(pos, size, vw, vh, margin = 8) {
  const maxX = Math.max(margin, vw - size - margin);
  const maxY = Math.max(margin, vh - size - margin);
  const x = Math.round(Math.min(maxX, Math.max(margin, Number(pos && pos.x) || 0)));
  const y = Math.round(Math.min(maxY, Math.max(margin, Number(pos && pos.y) || 0)));
  return { x, y };
}

/** Where the orb rests until the person moves it: bottom right, clear of the
 *  composer's send button. */
export function home(size, vw, vh) {
  return clamp({ x: vw - size - 28, y: vh - size - 132 }, size, vw, vh);
}

/** Where the orb goes to point at `r` (a rect: left, top, width, height):
 *  beside it on the left when there's room, else on the right, else above,
 *  else below, centred on it. `side` says which, for the beam. */
export function besideRect(r, size, vw, vh, gap = 14) {
  const cy = r.top + r.height / 2 - size / 2;
  const cx = r.left + r.width / 2 - size / 2;
  const tries = [
    ['left', { x: r.left - size - gap, y: cy }, r.left - size - gap >= 8],
    ['right', { x: r.left + r.width + gap, y: cy }, r.left + r.width + gap + size <= vw - 8],
    ['above', { x: cx, y: r.top - size - gap }, r.top - size - gap >= 8],
    ['below', { x: cx, y: r.top + r.height + gap }, r.top + r.height + gap + size <= vh - 8],
  ];
  const pick = tries.find((t) => t[2]) || tries[0];
  return { ...clamp(pick[1], size, vw, vh), side: pick[0] };
}

/** One rect round several (a line range that wraps onto many boxes). */
export function union(rects) {
  const list = (rects || []).filter((r) => r && (r.width > 0 || r.height > 0));
  if (!list.length) return null;
  const left = Math.min(...list.map((r) => r.left));
  const top = Math.min(...list.map((r) => r.top));
  const right = Math.max(...list.map((r) => r.left + r.width));
  const bottom = Math.max(...list.map((r) => r.top + r.height));
  return { left, top, width: right - left, height: bottom - top };
}

/** Character offsets of lines `from`..`to` (1-based, inclusive) in `text`:
 *  [start, end), end at the last line's newline. Null when the range starts
 *  past the end; a range running past the end stops at the last line. */
export function lineSpan(text, from, to) {
  const s = String(text || '');
  const a = Math.max(1, Math.floor(Number(from) || 1));
  const b = Math.max(a, Math.floor(Number(to) || a));
  let start = 0;
  let line = 1;
  while (line < a) {
    const nl = s.indexOf('\n', start);
    if (nl < 0) return null;
    start = nl + 1;
    line += 1;
  }
  if (start >= s.length && a > 1) return null;
  let end = start;
  while (line <= b) {
    const nl = s.indexOf('\n', end);
    if (nl < 0) { end = s.length; break; }
    end = nl;
    if (line === b) break;
    end = nl + 1;
    line += 1;
  }
  return [start, end];
}

/** The words the orb says beside itself for a show, or '' for none. */
export function showWords(detail) {
  const d = detail || {};
  const label = typeof d.label === 'string' ? d.label.trim().slice(0, 140) : '';
  if (label) return label;
  if (Array.isArray(d.lines) && d.lines.length === 2) {
    return d.lines[0] === d.lines[1] ? `Line ${d.lines[0]}` : `Lines ${d.lines[0]} to ${d.lines[1]}`;
  }
  return '';
}

/** Read a show event: the place and its target, or null for one the orb
 *  can't follow. Mirrors `src/apollo/orb.py:PLACES`. */
export const PLACES = ['home', 'pane', 'needs_you', 'activity', 'task', 'chat_input', 'code', 'view', 'selector', 'attention'];

export function readShow(d) {
  if (!d || typeof d.place !== 'string' || !PLACES.includes(d.place)) return null;
  const out = { place: d.place };
  if (d.target !== undefined && d.target !== null && d.target !== '') out.target = d.target;
  if ((d.place === 'task' || d.place === 'view') && out.target === undefined) return null;
  if (d.place === 'selector') {
    if (typeof d.selector !== 'string' || !d.selector.trim()) return null;
    out.selector = d.selector;
    out.glideOnly = !!d.glideOnly;
  }
  if (Array.isArray(d.lines) && d.lines.length === 2 && d.lines.every((n) => Number.isInteger(n) && n > 0)) {
    out.lines = [Math.min(d.lines[0], d.lines[1]), Math.max(d.lines[0], d.lines[1])];
  }
  out.words = showWords({ label: d.label, lines: out.lines });
  return out;
}

/* ───────────── the attention tour ───────────── */

/** Whether a message the person sent asks what needs them: "what's demanding
 *  my attention right now", "what needs me", "where should I look". The orb
 *  answers it by walking them through it (`apolloOrbTour.js`); a long message
 *  that only mentions it is something else. */
export function asksForAttention(text) {
  const s = String(text || '').toLowerCase().replace(/[’‘`]/g, "'").replace(/[^a-z' ]+/g, ' ')
    .replace(/\s+/g, ' ').trim();
  if (!s || s.length > 120) return false;
  return [
    /\bwhat(?:'s| is| s)?\b.*\b(?:demand\w*|needs?|need\w*|wants?|grab\w*|deserves?|requires?)\b.*\b(?:my|me)\b.*\battention\b/,
    /\bwhat(?:'s| is| s)?\b.*\b(?:needs?|waiting on|waits on|pending for) me\b/,
    /\b(?:anything|something)\b.*\b(?:needs?|need\w*|waiting on|waits on) (?:me|my attention)\b/,
    /\bwhat should i (?:look at|be looking at|focus on|check|deal with|handle) (?:first|now|right now|next|today)?\b/,
    /\bwhere should i (?:look|start|focus)\b/,
  ].some((re) => re.test(s));
}

const _SIDES = ['left', 'right', 'above', 'below'];
const _AWAY = { left: 'left', right: 'right', above: 'above', below: 'below' };
const _TOWARD = { left: 'right', right: 'left', above: 'below', below: 'above' };

function _overlap(a, b) {
  if (!a || !b) return 0;
  const w = Math.min(a.left + a.width, b.left + b.width) - Math.max(a.left, b.left);
  const h = Math.min(a.top + a.height, b.top + b.height) - Math.max(a.top, b.top);
  return w > 0 && h > 0 ? w * h : 0;
}

function _within(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }

/** Where the orb sits beside `t` on `side`, and whether it fits there
 *  without being pushed back onto the target. `slot` is where along that
 *  edge: its middle, or level with its start or end (top or left first),
 *  for a target longer than the orb, so a tall row on a phone still leaves
 *  room for the bubble above or below the orb. */
function _orbAt(t, side, size, vw, vh, gap, m, slot = 'mid') {
  const across = side === 'left' || side === 'right';
  const lo = across ? t.top : t.left;
  const len = across ? t.height : t.width;
  const at = slot === 'start' ? lo : slot === 'end' ? lo + len - size : lo + len / 2 - size / 2;
  const p = {
    left: { x: t.left - size - gap, y: at },
    right: { x: t.left + t.width + gap, y: at },
    above: { x: at, y: t.top - size - gap },
    below: { x: at, y: t.top + t.height + gap },
  }[side];
  const fits = side === 'left' ? p.x >= m
    : side === 'right' ? p.x + size <= vw - m
      : side === 'above' ? p.y >= m : p.y + size <= vh - m;
  return { x: Math.round(_within(p.x, m, Math.max(m, vw - size - m))),
    y: Math.round(_within(p.y, m, Math.max(m, vh - size - m))), side, slot, fits };
}

/** Where a bubble of `w`×`h` sits on `side` of the orb at `o`, with its tail
 *  on the edge that faces the orb. `tail` is the tail's centre along that
 *  edge, from the bubble's top (left, right) or left (above, below), so it
 *  points at the orb's centre. `fits` is false when the bubble would leave
 *  the viewport or the tail couldn't reach the orb past a rounded corner. */
export function bubbleAt(o, side, size, w, h, vw, vh, { gap = 10, margin = 8, corner = 16 } = {}) {
  const ox = o.x + size / 2;
  const oy = o.y + size / 2;
  let x;
  let y;
  if (side === 'left' || side === 'right') {
    x = side === 'left' ? o.x - gap - w : o.x + size + gap;
    y = _within(oy - h / 2, margin, Math.max(margin, vh - h - margin));
  } else {
    y = side === 'above' ? o.y - gap - h : o.y + size + gap;
    x = _within(ox - w / 2, margin, Math.max(margin, vw - w - margin));
  }
  x = Math.round(x);
  y = Math.round(y);
  const along = side === 'left' || side === 'right' ? Math.round(oy) - y : Math.round(ox) - x;
  const span = side === 'left' || side === 'right' ? h : w;
  const fits = x >= margin && y >= margin && x + w <= vw - margin && y + h <= vh - margin
    && along >= corner && along <= span - corner;
  return { x, y, side, tail: _within(along, corner, Math.max(corner, span - corner)), fits };
}

/** Where the orb and its bubble go for one stop of the tour. The orb sits
 *  beside the target (`t`, a rect, or null for no target: the orb stays at
 *  `at`) and the bubble beside the orb, clear of the target and its outline,
 *  inside the viewport, its tail on the orb. The first pair that covers none
 *  of the target wins, in order: the orb left, right, above, below the
 *  middle of the target, then level with either end of that edge, and the
 *  bubble on the far side of the orb from the target, then above, below,
 *  and last the near side. `prefer` ({orb, bubble}) is kept
 *  while it still works, so a scroll doesn't flip it from side to side.
 *  `corner` is how far from a corner the tail's centre must stay: the
 *  bubble's corner radius and half the tail, so the tail meets a straight
 *  edge. */
export function tourLayout(t, at, size, w, h, vw, vh, { gap = 14, margin = 8, corner = 16, prefer = null } = {}) {
  const pad = 8;   // the outline round the target, and its glow
  const keep = t ? { left: t.left - pad, top: t.top - pad, width: t.width + pad * 2, height: t.height + pad * 2 } : null;
  const slots = (s) => (t[s === 'left' || s === 'right' ? 'height' : 'width'] > size ? ['start', 'end'] : []);
  const orbs = t
    ? [..._SIDES.map((s) => _orbAt(t, s, size, vw, vh, gap, margin)),
      ..._SIDES.flatMap((s) => slots(s).map((slot) => _orbAt(t, s, size, vw, vh, gap, margin, slot)))]
    : [{ ...clampOrb(at, size, vw, vh, margin), side: 'none', slot: 'mid', fits: true }];
  let best = null;
  orbs.forEach((o, oi) => {
    if (!o.fits) return;
    const order = t
      ? [_AWAY[o.side], ...['above', 'below', 'left', 'right'].filter((s) => s !== _AWAY[o.side] && s !== _TOWARD[o.side]), _TOWARD[o.side]]
      : ['left', 'right', 'above', 'below'];
    order.forEach((side, bi) => {
      const b = bubbleAt(o, side, size, w, h, vw, vh, { margin, corner });
      if (!b.fits) return;
      const box = { left: b.x, top: b.y, width: w, height: h };
      const cost = _overlap(box, keep);
      const preferred = prefer && prefer.orb === o.side && prefer.slot === o.slot && prefer.bubble === side && cost === 0;
      const rank = [preferred ? 0 : 1, cost, oi, bi];
      if (!best || _less(rank, best.rank)) best = { rank, orb: { x: o.x, y: o.y, side: o.side, slot: o.slot }, bubble: b };
    });
  });
  if (best) return { orb: best.orb, bubble: best.bubble };
  // Nothing fits whole (a phone with the target filling it): the orb where
  // it best can, the bubble where it covers least, pushed inside the screen.
  const o = t ? besideRect(t, size, vw, vh, gap) : { ...clampOrb(at, size, vw, vh, margin), side: 'none' };
  let pick = null;
  for (const side of ['below', 'above', 'left', 'right']) {
    const b = bubbleAt(o, side, size, w, h, vw, vh, { margin, corner });
    const x = Math.round(_within(b.x, margin, Math.max(margin, vw - w - margin)));
    const y = Math.round(_within(b.y, margin, Math.max(margin, vh - h - margin)));
    const box = { left: x, top: y, width: w, height: h };
    const cost = _overlap(box, keep) + _overlap(box, { left: o.x, top: o.y, width: size, height: size }) * 4;
    if (!pick || cost < pick.cost) pick = { cost, b: { ...b, x, y, tail: null, fits: false } };
  }
  return { orb: { x: o.x, y: o.y, side: o.side }, bubble: pick.b };
}

function _less(a, b) {
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return a[i] < b[i];
  return false;
}

function clampOrb(at, size, vw, vh, margin) {
  return clamp(at || home(size, vw, vh), size, vw, vh, margin);
}

/** The tail's CSS for a bubble on `side` of the orb with its centre `tail`
 *  px along the edge. The tail is a 12px square (border-box) turned 45°, its
 *  centre on the bubble's outer edge; `border` is the bubble's border width,
 *  since a positioned child is placed from inside the border. Null hides it. */
export function tailCss(side, tail, border = 1) {
  if (tail === null || tail === undefined || !_SIDES.includes(side)) return null;
  const half = 6;
  const at = `${Math.round(tail - border - half)}px`;
  const out = `${-half - border}px`;
  // The bubble's side of the orb is the opposite edge of the bubble.
  if (side === 'left') return { right: out, top: at, edges: ['top', 'right'] };
  if (side === 'right') return { left: out, top: at, edges: ['bottom', 'left'] };
  if (side === 'above') return { bottom: out, left: at, edges: ['bottom', 'right'] };
  return { top: out, left: at, edges: ['top', 'left'] };
}

/** Where the bubble grows from as it pops: the point where its tail meets
 *  the orb, or its middle when it has no tail. */
export function popOrigin(side, tail) {
  if (tail === null || tail === undefined) return '50% 50%';
  const at = `${Math.round(tail)}px`;
  if (side === 'left') return `100% ${at}`;
  if (side === 'right') return `0px ${at}`;
  if (side === 'above') return `${at} 100%`;
  if (side === 'below') return `${at} 0px`;
  return '50% 50%';
}

/** "1 of 3", for the bubble's count. */
export function stopCount(i, n) { return `${i + 1} of ${n}`; }
