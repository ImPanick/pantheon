// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2723`. A person's infrastructure, drawn: the same entries as the list, as
// boxes in boxes with lines between them, and changed by drawing on it.
//
// It draws and says what the hand did; `infraSurface.js` asks the server and
// draws the answer. Everything done here with a pointer has a way without one
// in the details under the map (Edit's "Runs inside", "Connected to").
//
// `B2725`. A drag, a pan and a zoom are each worked out once a frame, however
// many times the pointer reports in it, and touch only the boxes that move and
// the lines on them.
//
// Its own SVG and not the Workbench's canvas: that one joins an outgoing port to
// an incoming one and has no box inside a box. The view helpers are shared.

import { clampZoom, fitView } from './workbench/graphLayout.js';
import { KEY_STEP, MOVE_THRESHOLD } from './windowDrag.js';
import { GAP, HEAD_H, ZONE_HEAD, ZONE_PAD, fitText, inside, boxed, keptWords, layoutMap, linePath, nodeAt, prefixAt, zoneAt, zoneOf } from './infraLayout.js';

const NS = 'http://www.w3.org/2000/svg';

/** What each kind looks like, 24 × 24, drawn with a line. A word of the
 *  person's own gets the plain one. */
const ICONS = {
  internet: 'M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18',
  cloud: 'M7 18a4.5 4.5 0 0 1-.5-9A6 6 0 0 1 18 10a4 4 0 0 1 0 8Z',
  site: 'M4 21V8l8-5 8 5v13M9 21v-6h6v6M8 11h.01M12 11h.01M16 11h.01',
  firewall: 'M3 5h18v14H3ZM3 9.7h18M3 14.3h18M9 5v4.7M15 5v4.7M12 9.7v4.6M9 14.3V19M15 14.3V19',
  router: 'M3 13h18v6H3ZM7 16h.01M11 16h.01M12 13V8M8.5 7.5a5 5 0 0 1 7 0M6 5a8.500 8.500 0 0 1 12 0',
  switch: 'M3 8h18v8H3ZM7 12h.01M10.500 12h.01M14 12h.01M17 12h.01M7 16v3M12 16v3M17 16v3',
  wifi: 'M12 18h.01M8.500 14.500a5 5 0 0 1 7 0M5.500 11a9.500 9.500 0 0 1 13 0M2.500 7.500a14 14 0 0 1 19 0',
  server: 'M4 4h16v7H4ZM4 13h16v7H4ZM8 7.500h.01M8 16.500h.01M12 7.500h5M12 16.500h5',
  hypervisor: 'M3 4h18v16H3ZM7 8h4v4H7ZM13 8h4v4h-4ZM7 15h10',
  storage: 'M4 6c0-4 16-4 16 0v12c0 4-16 4-16 0ZM4 6c0 4 16 4 16 0M4 12c0 4 16 4 16 0',
  database: 'M4 6c0-4 16-4 16 0v12c0 4-16 4-16 0ZM4 6c0 4 16 4 16 0M4 12c0 4 16 4 16 0',
  vm: 'M3 4h18v12H3ZM8 20h8M12 16v4M9 8l3 2 3-2M12 10v3',
  container: 'M12 3l8 4.500v9L12 21l-8-4.500v-9ZM4 7.500l8 4.500 8-4.500M12 12v9',
  service: 'M4 5h16v14H4ZM4 9h16M7 7h.01M10 7h.01M8 13h8',
  computer: 'M3 4h18v12H3ZM8 20h8M12 16v4',
  phone: 'M7 2h10v20H7ZM11 18.500h2',
  camera: 'M3 7h4l2-3h6l2 3h4v13H3ZM12 10a3.500 3.500 0 1 0 0 7a3.500 3.500 0 1 0 0-7',
  printer: 'M7 8V3h10v5M7 17H3V8h18v9h-4M7 14h10v7H7Z',
  power: 'M13 2L5 13h6l-1 9 8-12h-6Z',
  device: 'M5 5h14v14H5ZM9 9h6v6H9ZM9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3',
};

/** A status by its shape as well as its color. */
export const STATES = {
  up: { word: 'up', mark: 'M-3 0l2 2.500 4-5' },
  error: { word: 'answers, but something is wrong', mark: 'M0-3.500v4M0 3v.01' },
  down: { word: 'down', mark: 'M-2.500-2.500l5 5M2.500-2.500l-5 5' },
  blocked: { word: 'not checked', mark: 'M-3 0h6' },
};

/** A zone: an edge, and what is in it. */
export const ZONE = 'M3 7V4h3M10 4h4M18 4h3v3M21 11v3M21 18v3h-3M14 21h-4M6 21H3v-3M3 14v-3M9 9.500h6v5H9Z';

/** A saved login is linked to it. */
export const KEY = 'M11 12a4 4 0 1 0-8 0a4 4 0 0 0 8 0h10v4M17 12v3';

export const iconPath = (kind) => ICONS[kind] || ICONS.device;

function _s(tag, attrs = {}, kids = []) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined && v !== '') n.setAttribute(k, v);
  for (const k of kids) if (k) n.appendChild(typeof k === 'string' ? document.createTextNode(k) : k);
  return n;
}

export function where(e) {
  if (!e.at) return e.port ? `port ${e.port}` : '';
  const at = e.at.includes(':') && e.port ? `[${e.at}]` : e.at;
  return at + (e.port ? `:${e.port}` : '');
}

/** What a thing is, in words, for someone who does not see the drawing. */
export function spoken(e) {
  const seen = e.seen && STATES[e.seen.state];
  if (e.ghost) return `${e.name}, ${e.shown_kind}, not there yet: part of Apollo's plan`;
  return [e.name, e.shown_kind, where(e), seen ? seen.word : 'not checked yet',
    e.inside_names && e.inside_names.length ? `inside ${e.inside_names[0]}` : '',
    e.links && e.links.length ? `connected to ${e.links.map((l) => l.name).join(', ')}` : '',
    e.login ? 'has a login' : '',
    e.touch ? `Apollo's plan changes it in step ${e.touch}` : '',
  ].filter(Boolean).join(', ');
}

export function statusDot(e, x, y) {
  const st = e.seen && STATES[e.seen.state];
  return _s('g', { class: `infra-dot infra-dot-${st ? e.seen.state : 'none'}`, transform: `translate(${x} ${y})` },
    [_s('circle', { r: 6.5 }), st ? _s('path', { d: st.mark }) : null]);
}

const ARROW = () => _s('defs', {}, [_s('marker', { id: 'infra-arrow', viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse' },
  [_s('path', { class: 'infra-arrow', d: 'M0 0L10 5L0 10Z' })])]);

/**
 * Draw into `host`. `on` hears what the hand did:
 *   select(id | null) · selectLine(a, b) · moved({id: [x, y]}) ·
 *   putInside(id, parentId | '', [x, y]) · connected(a, b) · addAt({x, y}, prefix) ·
 *   edit(id) · remove(id) · removeLine(a, b) · removeZone(zone) ·
 *   selectZoneLine(line) · removeZoneLine(line) (`B3001`) · connectedNowhere(id, {x, y}, pointer event), optional ·
 *   selectZone(zone) · zoneMoved(name, [x, y]) · zoneLine(a, b) ·
 *   putInZone(id, name, [x, y]) (`B2787`)
 * `wheel`: a plain wheel zooms (a page of its own), not only with Ctrl.
 */
export function mountMap(host, on, { wheel = false } = {}) {
  let entries = [];
  let networks = [];
  let byId = new Map();     // the map's nodes by id
  let map = layoutMap([]);
  let view = null;
  let chosen = null;        // an entry's id, "a b" for a line, `n:` a zone, `z:a>b` a line between two
  let hand = null;          // what the pointer is doing
  const fingers = new Map();
  const nodeEls = new Map();
  const lineEls = new Map();
  const labelEls = new Map();
  const zoneEls = new Map();
  const zoneLineEls = new Map();

  const world = _s('g');
  const svg = _s('svg', { class: 'infra-svg', role: 'group', 'aria-label': 'Your infrastructure, drawn' }, [world]);
  host.replaceChildren(svg);

  const at = (ev) => {
    const r = svg.getBoundingClientRect();
    return { x: (ev.clientX - r.left - view.x) / view.zoom, y: (ev.clientY - r.top - view.y) / view.zoom };
  };
  const show = () => world.setAttribute('transform', `translate(${view.x} ${view.y}) scale(${view.zoom})`);
  const node = (id) => byId.get(id);
  const lay = () => { map = layoutMap(entries, { networks }); byId = new Map(map.nodes.map((n) => [n.id, n])); };

  // One piece of work a frame, the latest: `soon(fn)` drops the one before it.
  let due = null;
  let frame = 0;
  const run = () => { frame = 0; const fn = due; due = null; if (fn) fn(); };
  const soon = (fn) => { due = fn; if (!frame) frame = requestAnimationFrame(run); };
  const now = () => { if (frame) { cancelAnimationFrame(frame); run(); } };

  function fit() {
    const r = svg.getBoundingClientRect();
    view = fitView(map.bounds, r.width, r.height, 24);
    show();
  }

  function zoomBy(factor, cx, cy) {
    const r = svg.getBoundingClientRect();
    const [px, py] = [cx === undefined ? r.width / 2 : cx - r.left, cy === undefined ? r.height / 2 : cy - r.top];
    const zoom = clampZoom(view.zoom * factor);
    view = { zoom, x: px - ((px - view.x) / view.zoom) * zoom, y: py - ((py - view.y) / view.zoom) * zoom };
    show();
  }

  function _node(n) {
    const { e } = n;
    const text = _s('text', { x: 42, y: 22, class: 'infra-name' }, [fitText(e.name, n.w - 72, 12.5)]);
    // In another zone than the machine it is drawn in: said on it.
    const top = n.depth ? node(n.root).e.network : null;
    const apart = n.depth && e.network && (!top || top.name !== e.network.name) ? ` · in ${e.network.name}` : '';
    const sub = e.drawn ? (e.network ? `still in ${e.network.name}` : 'not there yet') : (where(e) || e.shown_kind) + apart;
    const g = _s('g', {
      class: `infra-node${n.box ? ' infra-box' : ''}${chosen === n.id ? ' infra-chosen' : ''}${e.ghost ? ' infra-ghost' : ''}${e.drawn ? ' infra-not-there' : ''}${e.touch ? ` infra-touched${e.touch_state ? ` infra-touched-${e.touch_state}` : ''}` : ''}`,
      transform: `translate(${n.x} ${n.y})`, tabindex: 0, role: 'button', 'aria-label': spoken(e), 'data-id': n.id,
    }, [
      _s('rect', { class: 'infra-card', width: n.w, height: n.h, rx: 9 }),
      _s('path', { class: 'infra-icon', d: iconPath(e.shown_kind), transform: 'translate(12 15) scale(.92)' }),
      text,
      _s('text', { x: 42, y: 39, class: 'infra-sub' }, [fitText(sub, n.w - 54, 10.5)]),
      e.ghost ? null : statusDot(e, n.w - 15, 17),
      e.login ? _s('path', { class: 'infra-key', d: KEY, transform: `translate(${n.w - 23} 27) scale(.62)` }) : null,
      e.touch ? _s('g', { class: 'infra-step' }, [
        _s('rect', { x: -9, y: -9, height: 18, rx: 9, width: Math.max(18, 10 + e.touch.length * 6) }),
        _s('text', { x: Math.max(18, 10 + e.touch.length * 6) / 2 - 9, y: 3.5 }, [e.touch])]) : null,
      e.ghost ? null : _s('g', { class: 'infra-handle', 'data-handle': n.id, transform: `translate(${n.w} ${Math.min(n.h, HEAD_H) / 2})` },
        [_s('circle', { r: 11, class: 'infra-handle-reach' }), _s('circle', { r: 5 }),
          _s('title', {}, ['Drag to something it is connected to'])]),
      _s('title', {}, [spoken(e)]),
    ]);
    nodeEls.set(n.id, g);
    return g;
  }

  function _line(l) {
    const [a, b] = [node(l.a), node(l.b)];
    const p = linePath(a, b);
    const key = `${l.a} ${l.b}`;
    const g = _s('g', {
      class: `infra-join${chosen === key ? ' infra-chosen' : ''}`, tabindex: 0, role: 'button', 'data-line': key,
      'aria-label': `${a.e.name} is connected to ${b.e.name}${l.label ? `, ${l.label}` : ''}`,
    }, [_s('path', { class: 'infra-line-reach', d: p.d }), _s('path', { class: 'infra-line', d: p.d })]);
    g._l = l;
    lineEls.set(key, g);
    return g;
  }

  /** The words on the lines, over every line, so that none runs through them. */
  function _labels() {
    labelEls.clear();
    return _s('g', { class: 'infra-labels', 'aria-hidden': 'true' }, map.links.filter((l) => l.label).map((l) => {
      const p = linePath(node(l.a), node(l.b));
      const text = fitText(l.label, 130, 10);
      // Pressing the words is pressing the line they are on.
      const g = _s('g', { transform: `translate(${p.x} ${p.y})`, 'data-line': `${l.a} ${l.b}` }, [
        _s('rect', { class: 'infra-label-back', x: -text.length * 3.1 - 5, y: -8, width: text.length * 6.2 + 10, height: 16, rx: 5 }),
        _s('text', { class: 'infra-label', y: 3.5 }, [text])]);
      labelEls.set(`${l.a} ${l.b}`, g);
      return g;
    }));
  }

  function redraw() {
    const held = document.activeElement && world.contains(document.activeElement)
      ? ['data-id', 'data-line', 'data-zone', 'data-zone-line'].map((k) => document.activeElement.getAttribute(k)).find(Boolean) : null;
    nodeEls.clear();
    lineEls.clear();
    zoneEls.clear();
    zoneLineEls.clear();
    const zones = map.zones.map(_zone);
    // Lines over the boxes they leave and under nothing: a line to something
    // inside a box would be hidden by the box.
    world.replaceChildren(ARROW(), ...zones, ..._zoneLines(), ...map.nodes.map(_node), ...map.links.map(_line), _labels());
    if (held) (nodeEls.get(held) || lineEls.get(held) || zoneEls.get(held) || zoneLineEls.get(held))?.focus({ preventScroll: true });
    _cross();
  }

  /** `B2787`. A zone: its edge, its name and how it is kept, what is in it but
   *  drawn elsewhere, and the dot a line to another is pulled from. */
  function _zone(z) {
    const kept = keptWords(z);
    const name = fitText(z.trust === 'untrusted' ? `${z.name} (untrusted)` : z.name, z.w - 24, 11.5);
    const room = z.w - 34 - name.length * 6.7;
    const g = _s('g', {
      class: `infra-zone${z.declared ? '' : ' infra-zone-guess'}${z.trust === 'untrusted' ? ' infra-zone-untrusted' : ''}${z.apart ? ' infra-zone-apart' : ''}${z.trust === 'out-of-band' ? ' infra-zone-oob' : ''}${z.stand ? ` infra-zone-${z.stand}` : ''}${chosen === z.key ? ' infra-chosen' : ''}`,
      'data-zone': z.key, tabindex: 0, role: 'button',
      'aria-label': `${z.declared ? `The zone ${z.name}${kept ? `, ${kept}` : ''}` : `${z.name}, not named yet`}`,
    }, [
      _s('rect', { x: z.x, y: z.y, width: z.w, height: z.h, rx: 16 }),
      _s('text', { x: z.x + 14, y: z.y + 20 }, [name]),
      kept && kept !== 'untrusted' && room > 40
        ? _s('text', { class: 'infra-zone-kept', x: z.x + z.w - 14, y: z.y + 20 }, [fitText(kept, room, 10.5)]) : null,
      z.empty ? _s('text', { class: 'infra-zone-note', x: z.x + z.w / 2, y: z.y + z.h / 2 + 8 }, [
        fitText(z.within && z.within.length ? `${z.within.join(', ')} (inside other machines)` : 'Drop things in here', z.w - 24, 10.5)]) : null,
      z.yours && z.trust !== 'out-of-band' ? _s('g', { class: 'infra-handle', 'data-zone-handle': z.name, transform: `translate(${z.x + z.w} ${z.y + z.h / 2})` },
        [_s('circle', { r: 12, class: 'infra-handle-reach' }), _s('circle', { r: 5 }),
          _s('title', {}, ['Drag to a zone it may start connections to'])]) : null,
    ]);
    zoneEls.set(z.key, g);
    return g;
  }

  /** `B3001`. What takes a chosen part off, and where on the drawing its × goes. */
  function _removal(key) {
    const n = node(key);
    if (n) return n.e.ghost ? null : { word: `Remove ${n.e.name}`, x: n.x + n.w, y: n.y, run: () => on.remove(key) };
    const l = lineEls.get(key)?._l;
    if (l) {
      if (node(l.a).e.ghost || node(l.b).e.ghost) return null;
      const p = linePath(node(l.a), node(l.b));
      const aside = l.label ? fitText(l.label, 130, 10).length * 3.1 + 18 : 0;
      return { word: `Remove the line between ${node(l.a).e.name} and ${node(l.b).e.name}`, x: p.x + aside, y: p.y, run: () => on.removeLine?.(l.a, l.b) };
    }
    const zl = map.zoneLines.find((k) => _zoneLineKey(k) === key);
    if (zl) {
      const p = linePath(_drawnZone(zl.a), _drawnZone(zl.b));
      return { word: `Remove the line from ${zl.a} to ${zl.b}`, x: p.x, y: p.y, run: () => on.removeZoneLine?.(zl) };
    }
    const z = map.zones.find((k) => k.key === key);
    return z && z.yours && on.removeZone ? { word: `Remove the zone ${z.name}`, x: z.x + z.w, y: z.y, run: () => on.removeZone(z) } : null;
  }

  /** The × on what is chosen. Delete does the same. */
  function _cross() {
    world.querySelector('.infra-x')?.remove();
    const r = chosen && _removal(chosen);
    if (!r) return;
    world.appendChild(_s('g', { class: 'infra-x', 'data-remove': chosen, transform: `translate(${r.x} ${r.y})`, role: 'button', 'aria-label': r.word }, [
      _s('circle', { r: 16, class: 'infra-x-reach' }), _s('circle', { r: 9.5 }), _s('path', { d: 'M-3.4-3.4l6.8 6.8M3.4-3.4l-6.8 6.8' }),
      _s('title', {}, [`${r.word} (Delete)`])]));
  }

  const _zoneLineKey = (l) => `z:${l.a}>${l.b}`;
  const _drawnZone = (name) => map.zones.find((z) => z.declared && z.name === name);

  function _zoneLines() {
    return map.zoneLines.map((l) => {
      const p = linePath(_drawnZone(l.a), _drawnZone(l.b));
      const key = _zoneLineKey(l);
      const g = _s('g', { class: `infra-zone-line${chosen === key ? ' infra-chosen' : ''}`, 'data-zone-line': key, tabindex: 0, role: 'button',
        'aria-label': `${l.a} may start connections to ${l.b}${l.both ? ', and back' : ''}` }, [
        _s('path', { class: 'infra-line-reach', d: p.d }),
        _s('path', { class: 'infra-line', d: p.d, 'marker-end': 'url(#infra-arrow)', 'marker-start': l.both ? 'url(#infra-arrow)' : null }),
        _s('title', {}, [`${l.a} may start connections to ${l.b}${l.both ? ', and back' : ''}`])]);
      g._l = l;
      zoneLineEls.set(key, g);
      return g;
    });
  }

  function draw(next, { refit = false, zones = networks } = {}) {
    entries = next;
    networks = zones;
    lay();
    if (!view || refit) fit();
    redraw();
  }

  function choose(id) {
    chosen = id;
    for (const [key, g] of [...nodeEls, ...lineEls, ...zoneEls, ...zoneLineEls]) g.classList.toggle('infra-chosen', key === id);
    _cross();
  }

  /** Everything outermost where it stands now, so that moving one thing for
   *  the first time never moves another. */
  function _places(changed) {
    const roots = map.nodes.filter((n) => !n.depth);
    const all = roots.some((n) => !Number.isFinite(n.e.x));
    const out = {};
    for (const n of roots) if (all || n.id === changed) out[n.id] = [Math.round(n.x), Math.round(n.y)];
    return out;
  }

  /** What moves with a thing: it, all that is in it, and the lines on them. */
  function _carried(id) {
    const all = new Set(inside(map.nodes, id));
    return { nodes: [...all].map(node), lines: [...lineEls].filter(([, g]) => all.has(g._l.a) || all.has(g._l.b)) };
  }

  function _shift(carried, dx, dy) {
    world.querySelector('.infra-x')?.remove();       // back once it is let go
    for (const n of carried.nodes) {
      n.x += dx;
      n.y += dy;
      nodeEls.get(n.id).setAttribute('transform', `translate(${n.x} ${n.y})`);
    }
    for (const [key, g] of carried.lines) {
      const p = linePath(node(g._l.a), node(g._l.b));
      for (const path of g.children) path.setAttribute('d', p.d);
      labelEls.get(key)?.setAttribute('transform', `translate(${p.x} ${p.y})`);
    }
  }

  let box_ = null;          // who hears of a box being drawn round things
  /** The next drag draws a box round things (`B2788`); `then({x, y, things})`
   *  hears it, and null stops waiting for one. */
  function drawBox(then) {
    box_ = then;
    svg.classList.toggle('infra-boxing-on', !!then);
  }

  let dropZone = null;
  /** Mark the zone something is held over, and say which it is. */
  const _overZone = (z) => {
    const key = z && z.declared ? z.key : null;
    if (dropZone !== key) {
      zoneEls.get(dropZone)?.classList.remove('infra-zone-drop');
      zoneEls.get(key)?.classList.add('infra-zone-drop');
      dropZone = key;
    }
    return key ? z : null;
  };
  const _landsIn = (p, id) => {
    const z = zoneAt(map.zones, p);
    const now = zoneOf(node(id).e);
    return z && z.yours && z.trust !== 'untrusted' && !(now && now.key === z.key) ? z : null;
  };

  let dropOn = null;
  const _drop = (id) => {
    if (dropOn === id) return;
    nodeEls.get(dropOn)?.classList.remove('infra-drop');
    nodeEls.get(id)?.classList.add('infra-drop');
    dropOn = id;
  };

  // ── the pointer ────────────────────────────────────────────────────────

  svg.addEventListener('pointerdown', (ev) => {
    if (ev.button) return;
    fingers.set(ev.pointerId, ev);
    now();
    if (fingers.size === 2) {
      if (hand && hand.moved && hand.kind === 'node') { lay(); redraw(); }
      hand = { kind: 'pinch', apart: _apart() };
      return;
    }
    const cross = ev.target.closest('[data-remove]');
    if (cross && !box_) { hand = { kind: 'remove', key: cross.getAttribute('data-remove') }; svg.setPointerCapture?.(ev.pointerId); return; }
    const p = at(ev);
    // The dot a line is pulled from wins over a line that leaves by it.
    const onLine = ev.target.closest('[data-line], [data-zone-line]');
    const near = (x, y) => onLine && Math.hypot(p.x - x, p.y - y) <= 12;
    const dot = map.nodes.find((n) => !n.e.ghost && near(n.x + n.w, n.y + Math.min(n.h, HEAD_H) / 2));
    const zoneDot = map.zones.find((z) => z.yours && z.trust !== 'out-of-band' && near(z.x + z.w, z.y + z.h / 2));
    const handle = ev.target.closest('[data-handle]') || (dot && nodeEls.get(dot.id).querySelector('[data-handle]'));
    const box = ev.target.closest('[data-id]');
    const line = ev.target.closest('[data-line]');
    const area = ev.target.closest('[data-zone]');
    if (box_) {
      const [x, y] = [at(ev).x, at(ev).y];
      const draft = _s('rect', { class: 'infra-boxing', x, y, width: 0, height: 0, rx: 16 });
      world.appendChild(draft);
      hand = { kind: 'box', draft, start: { x, y }, end: { x, y } };
      svg.setPointerCapture?.(ev.pointerId);
      return;
    }
    const pull = ev.target.closest('[data-zone-handle]') || (zoneDot && !dot && zoneEls.get(zoneDot.key).querySelector('[data-zone-handle]'));
    if (pull) {
      const draft = _s('path', { class: 'infra-line infra-line-draft', 'marker-end': 'url(#infra-arrow)' });
      world.appendChild(draft);
      hand = { kind: 'zone-line', name: pull.getAttribute('data-zone-handle'), draft, start: p };
    } else if (handle) {
      const draft = _s('path', { class: 'infra-line infra-line-draft' });
      world.appendChild(draft);
      hand = { kind: 'line', id: handle.getAttribute('data-handle'), draft, start: p };
    } else if (box && node(box.getAttribute('data-id')).e.ghost) hand = { kind: 'ghost', id: box.getAttribute('data-id') };
    else if (box) hand = { kind: 'node', id: box.getAttribute('data-id'), last: p, x0: ev.clientX, y0: ev.clientY };
    else if (line) hand = { kind: 'join', id: line.getAttribute('data-line') };
    else {
      const z = area && map.zones.find((k) => k.key === area.getAttribute('data-zone'));
      const path = ev.target.closest('[data-zone-line]');
      if (path) { hand = { kind: 'zone-join', id: path.getAttribute('data-zone-line') }; svg.setPointerCapture?.(ev.pointerId); return; }
      // Its name moves a zone with all that is in it; the rest of it is the map.
      if (z && z.yours && (z.empty || p.y <= z.y + ZONE_HEAD + 8)) hand = { kind: 'zone', z, last: p, x0: ev.clientX, y0: ev.clientY };
      else hand = { kind: 'pan', x: ev.clientX, y: ev.clientY, x0: ev.clientX, y0: ev.clientY, zone: z ? z.key : null };
    }
    svg.setPointerCapture?.(ev.pointerId);
  });

  function _apart() {
    const [a, b] = [...fingers.values()];
    return { d: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY) || 1, x: (a.clientX + b.clientX) / 2, y: (a.clientY + b.clientY) / 2 };
  }

  svg.addEventListener('pointermove', (ev) => {
    if (fingers.has(ev.pointerId)) fingers.set(ev.pointerId, ev);
    if (hand) soon(() => _move(ev));
  });

  function _move(ev) {
    if (!hand) return;
    if (hand.kind === 'pinch') {
      if (fingers.size < 2) return;
      const now = _apart();
      view.x += now.x - hand.apart.x;
      view.y += now.y - hand.apart.y;
      zoomBy(now.d / hand.apart.d, now.x, now.y);
      hand.apart = now;
      return;
    }
    if (hand.kind === 'pan') {
      if (!hand.moved && Math.hypot(ev.clientX - hand.x0, ev.clientY - hand.y0) < MOVE_THRESHOLD) return;
      hand.moved = true;
      view.x += ev.clientX - hand.x;
      view.y += ev.clientY - hand.y;
      hand.x = ev.clientX;
      hand.y = ev.clientY;
      show();
      return;
    }
    const p = at(ev);
    if (hand.kind === 'box') {
      hand.end = p;
      const [x, y] = [Math.min(hand.start.x, p.x), Math.min(hand.start.y, p.y)];
      for (const [k, v] of Object.entries({ x, y, width: Math.abs(p.x - hand.start.x), height: Math.abs(p.y - hand.start.y) })) hand.draft.setAttribute(k, v);
      const held = new Set(boxed(map.nodes, hand.start, p));
      for (const [id, g] of nodeEls) g.classList.toggle('infra-drop', held.has(id));
      return;
    }
    if (hand.kind === 'line') {
      hand.moved = true;
      const over = nodeAt(map.nodes, p);
      hand.over = over && !over.e.ghost && over.id !== hand.id ? over.id : null;
      _drop(hand.over);
      hand.draft.setAttribute('d', `M${hand.start.x} ${hand.start.y}L${p.x} ${p.y}`);
    } else if (hand.kind === 'zone-line') {
      hand.moved = true;
      const net = nodeAt(map.nodes, p);
      const z = zoneAt(map.zones, p);
      hand.over = net && net.e.shown_kind === 'internet' ? 'internet' : (_overZone(z && z.name !== hand.name ? z : null) || {}).name || null;
      hand.draft.setAttribute('d', `M${hand.start.x} ${hand.start.y}L${p.x} ${p.y}`);
    } else if (hand.kind === 'zone') {
      if (!hand.moved) {
        if (Math.hypot(ev.clientX - hand.x0, ev.clientY - hand.y0) < MOVE_THRESHOLD) return;
        hand.moved = true;
        const carried = hand.z.roots.map(_carried);
        hand.with = { nodes: carried.flatMap((c) => c.nodes), lines: [...new Map(carried.flatMap((c) => c.lines))] };
        hand.by = { x: 0, y: 0 };
      }
      const [dx, dy] = [p.x - hand.last.x, p.y - hand.last.y];
      _shift(hand.with, dx, dy);
      hand.by = { x: hand.by.x + dx, y: hand.by.y + dy };
      hand.last = p;
      zoneEls.get(hand.z.key).setAttribute('transform', `translate(${hand.by.x} ${hand.by.y})`);
      for (const g of world.querySelectorAll('.infra-zone-line')) {
        const [a, b] = [g._l.a, g._l.b].map((n) => { const z = _drawnZone(n); return z.key === hand.z.key ? { ...z, x: z.x + hand.by.x, y: z.y + hand.by.y } : z; });
        const d = linePath(a, b).d;
        for (const path of g.querySelectorAll('path')) path.setAttribute('d', d);
      }
    } else if (hand.kind === 'node') {
      if (!hand.moved) {
        if (Math.hypot(ev.clientX - hand.x0, ev.clientY - hand.y0) < MOVE_THRESHOLD) return;
        hand.moved = true;
        hand.with = _carried(hand.id);
        const own = new Set(hand.with.nodes);
        hand.others = map.nodes.filter((n) => !own.has(n) && !n.e.ghost);
        for (const n of hand.with.nodes) {
          const g = nodeEls.get(n.id);
          g.classList.add('infra-moving');
          world.appendChild(g);
        }
      }
      _shift(hand.with, p.x - hand.last.x, p.y - hand.last.y);
      hand.last = p;
      const over = nodeAt(hand.others, p);
      hand.over = over ? over.id : null;
      _drop(hand.over && hand.over !== node(hand.id).e.inside ? hand.over : null);
      _overZone(hand.over ? null : _landsIn(p, hand.id));
    }
  }

  function _up(ev) {
    now();
    fingers.delete(ev.pointerId);
    const did = hand;
    clearTimeout(zoneSoon);
    if (did && did.kind === 'pinch') { if (!fingers.size) hand = null; return; }
    hand = null;
    if (!did) return;
    _drop(null);
    _overZone(null);
    if (did.kind === 'box') {
      did.draft.remove();
      nodeEls.forEach((g) => g.classList.remove('infra-drop'));
      const done = box_;
      drawBox(null);
      const [a, b] = [did.start, did.end];
      done({ x: Math.round(Math.min(a.x, b.x)), y: Math.round(Math.min(a.y, b.y)), things: boxed(map.nodes, a, b) });
      return;
    }
    if (did.kind === 'remove') {
      // Let go on it, as any button.
      if (document.elementFromPoint(ev.clientX, ev.clientY)?.closest?.('[data-remove]')) _removal(did.key)?.run();
    } else if (did.kind === 'zone-join') {
      choose(did.id);
      zoneLineEls.get(did.id)?.focus({ preventScroll: true });
      on.selectZoneLine?.(zoneLineEls.get(did.id)._l);
    } else if (did.kind === 'zone-line') {
      did.draft.remove();
      if (did.over) on.zoneLine?.(did.name, did.over);
      else if (!did.moved) _zonePressed(_drawnZone(did.name));
    } else if (did.kind === 'zone') {
      const z = did.z;
      if (!did.moved) _zonePressed(z);
      else if (z.empty) on.zoneMoved?.(z.name, [Math.round(z.x + did.by.x), Math.round(z.y + did.by.y)]);
      else on.moved(Object.assign(_places(z.roots[0]), Object.fromEntries(z.roots.map((id) => [id, [Math.round(node(id).x), Math.round(node(id).y)]]))));
    } else if (did.kind === 'line') {
      did.draft.remove();
      if (did.over) on.connected(did.id, did.over);
      else if (!did.moved) on.select(did.id);
      else if (on.connectedNowhere && !nodeAt(map.nodes, at(ev))) on.connectedNowhere(did.id, at(ev), ev);
    } else if (did.kind === 'ghost') {
      choose(null);
      on.select(null);
    } else if (did.kind === 'join') {
      choose(did.id);
      lineEls.get(did.id)?.focus({ preventScroll: true });
      on.selectLine(...did.id.split(' '));
    } else if (did.kind === 'pan') {
      const z = did.zone && map.zones.find((k) => k.key === did.zone);
      if (!did.moved && z && on.selectZone) _zonePressed(z);
      else if (!did.moved) { choose(null); on.select(null); }
    } else if (!did.moved) {
      choose(did.id);
      nodeEls.get(did.id)?.focus({ preventScroll: true });
      on.select(did.id);
    } else {
      const n = node(did.id);
      const spot = [Math.round(n.x), Math.round(n.y)];
      const parent = n.e.inside || '';
      const z = did.over || !on.putInZone ? null : _landsIn(did.last, did.id);
      if (z) on.putInZone(did.id, z.name, spot);
      else if ((did.over || '') !== parent) on.putInside(did.id, did.over || '', spot);
      else if (parent) { lay(); redraw(); }      // back in its row
      else on.moved(_places(did.id));
    }
  }
  svg.addEventListener('pointerup', _up);

  // Its details come once a second press would have: they take room from the
  // drawing, and a double press adds a thing where the pointer is.
  let zoneSoon = 0;
  function _zonePressed(z) {
    choose(z.key);
    zoneEls.get(z.key)?.focus({ preventScroll: true });
    clearTimeout(zoneSoon);
    zoneSoon = setTimeout(() => on.selectZone?.(z), 260);
  }
  svg.addEventListener('pointercancel', (ev) => {
    now();
    fingers.delete(ev.pointerId);
    hand = null;
    lay();
    redraw();
  });

  svg.addEventListener('dblclick', (ev) => {
    clearTimeout(zoneSoon);
    const box = ev.target.closest('[data-id]');
    if (box && node(box.getAttribute('data-id')).e.ghost) return;
    if (box) { on.edit(box.getAttribute('data-id')); return; }
    if (ev.target.closest('[data-line], [data-zone-line], [data-remove]')) return;
    const p = at(ev);
    on.addAt({ x: Math.round(p.x), y: Math.round(p.y) }, prefixAt(map, p));
  });

  let turned = 0;         // how far the wheel went since the last frame
  // A plain wheel scrolls Settings, as over anything else there; with Ctrl (a
  // trackpad's pinch), or once the map fills the window, it zooms.
  svg.addEventListener('wheel', (ev) => {
    if (!wheel && !ev.ctrlKey && !ev.metaKey && !host.closest('.infra-wide')) return;
    ev.preventDefault();
    turned += -ev.deltaY * (ev.ctrlKey ? 0.01 : 0.0015);
    soon(() => { const by = Math.exp(turned); turned = 0; zoomBy(by, ev.clientX, ev.clientY); });
  }, { passive: false });

  let saving = 0;
  svg.addEventListener('keydown', (ev) => {
    const id = ev.target.getAttribute?.('data-id');
    const line = ev.target.getAttribute?.('data-line');
    const across = zoneLineEls.get(ev.target.getAttribute?.('data-zone-line'))?._l;
    if (across && (ev.key === 'Enter' || ev.key === ' ')) {
      ev.preventDefault();
      choose(_zoneLineKey(across));
      on.selectZoneLine?.(across);
      return;
    }
    const z = map.zones.find((k) => k.key === ev.target.getAttribute?.('data-zone'));
    if (z && on.selectZone && (ev.key === 'Enter' || ev.key === ' ')) {
      ev.preventDefault();
      choose(z.key);
      on.selectZone(z);
      return;
    }
    if (ev.key === 'Enter' || ev.key === ' ') {
      if (!id && !line) return;
      ev.preventDefault();
      choose(id || line);
      if (id) on.select(id); else on.selectLine(...line.split(' '));
      return;
    }
    if (ev.key === 'Delete' || ev.key === 'Backspace') {
      const gone = _removal(id || line || (across && _zoneLineKey(across)) || (z && z.key));
      if (gone) { ev.preventDefault(); gone.run(); }
      return;
    }
    if (id && ev.key === 'F2') { ev.preventDefault(); on.edit(id); return; }
    const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key];
    if (!step || !id || node(id).depth) return;
    ev.preventDefault();
    _shift(_carried(id), step[0] * KEY_STEP, step[1] * KEY_STEP);
    clearTimeout(saving);
    saving = setTimeout(() => on.moved(_places(id)), 500);
  });

  /** The drawing as a PNG, whole and at twice its size, in the colors on
   *  screen: every style a class gives is written onto the copy. */
  async function picture() {
    const was = chosen;
    choose(null);
    const copy = world.cloneNode(true);
    const [from, to] = [world.querySelectorAll('*'), copy.querySelectorAll('*')];
    from.forEach((el, i) => {
      const css = getComputedStyle(el);
      for (const k of ['fill', 'stroke', 'stroke-width', 'stroke-dasharray', 'stroke-linecap', 'stroke-linejoin', 'opacity', 'font-size', 'font-weight', 'font-family', 'text-anchor', 'display']) {
        to[i].style.setProperty(k, css.getPropertyValue(k));
      }
    });
    choose(was);
    copy.querySelectorAll('.infra-handle, .infra-line-reach, .infra-x').forEach((el) => el.remove());
    copy.removeAttribute('transform');
    const b = map.bounds;
    const [w, h] = [b.w + 48, b.h + 48];
    const out = _s('svg', { xmlns: NS, width: w * 2, height: h * 2, viewBox: `${b.x - 24} ${b.y - 24} ${w} ${h}` }, [
      _s('rect', { x: b.x - 24, y: b.y - 24, width: w, height: h, fill: getComputedStyle(svg).backgroundColor }), copy]);
    const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(out)], { type: 'image/svg+xml' }));
    try {
      const img = new Image();
      await new Promise((ok, no) => { img.onload = ok; img.onerror = no; img.src = url; });
      const canvas = Object.assign(document.createElement('canvas'), { width: w * 2, height: h * 2 });
      canvas.getContext('2d').drawImage(img, 0, 0);
      return await new Promise((ok) => { canvas.toBlob(ok, 'image/png'); });
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  // ── something carried in from outside the drawing (the page's palette) ────

  /** Whether a point on the screen is on the drawing, and what is there:
   *  `{x, y, over: id | null, prefix}` in the map's own pixels, or null. The
   *  thing under it is marked, as when a box is dragged; `hover(null)` ends it. */
  function hover(ev) {
    const r = ev && svg.getBoundingClientRect();
    if (!r || ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) { _drop(null); _overZone(null); return null; }
    const p = at(ev);
    const over = nodeAt(map.nodes.filter((n) => !n.e.ghost), p);
    _drop(over ? over.id : null);
    const z = _overZone(over ? null : zoneAt(map.zones, p));
    return { x: Math.round(p.x), y: Math.round(p.y), over: over ? over.id : null, prefix: prefixAt(map, p), zone: z && z.yours ? z.name : null };
  }

  /** Where a point of the map is on the screen. */
  function screen(p) {
    const r = svg.getBoundingClientRect();
    return { x: r.left + view.x + p.x * view.zoom, y: r.top + view.y + p.y * view.zoom };
  }

  /** Move the view just enough to show a thing. */
  function reveal(id) {
    const n = node(id);
    if (!n) return;
    const r = svg.getBoundingClientRect();
    const a = { x: view.x + n.x * view.zoom, y: view.y + n.y * view.zoom, w: n.w * view.zoom, h: n.h * view.zoom };
    const pull = (from, size, room) => (from < 16 ? 16 - from : from + size > room - 16 ? Math.max(16 - from, room - 16 - from - size) : 0);
    view.x += pull(a.x, a.w, r.width);
    view.y += pull(a.y, a.h, r.height);
    show();
  }

  /** Where something put in a zone without the pointer goes: in it, under what
   *  is there. */
  const inZone = (name) => {
    const z = _drawnZone(name);
    return z ? [Math.round(z.x + ZONE_PAD), Math.round(z.empty ? z.y + ZONE_PAD + ZONE_HEAD : z.y + z.h - ZONE_PAD + GAP)] : null;
  };

  return { inZone, drawBox, zoneLineKey: _zoneLineKey, removeChosen: () => { const r = chosen && _removal(chosen); if (r) r.run(); return !!r; }, busy: () => !!hand, draw, choose, fit, zoomBy, picture, hover, screen, reveal, middle: () => {
    const r = svg.getBoundingClientRect();
    return at({ clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 });
  } };
}

export default { mountMap };
