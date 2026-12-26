// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2723`. Where each thing on a person's infrastructure map stands when it is
// drawn: boxes inside boxes for what runs in what, a zone round what shares a
// network, and lines for what is connected.
//
// The owner, 2026-12-24: "Can we also provide a way to create a network infra
// map as well? Like a topographic map/layout of the network?"
//
// **Pure, on purpose**: no DOM, no fetch, no module state, so the test calls it
// under node. `infraMap.js` is the half that touches the page. The Workbench's
// `graphLayout.js` lays out a workflow, left to right along its arrows; a
// network has no such order, so only its view helpers are shared (`fitView`,
// `clampZoom`), by the module that draws.
//
// **A position a person chose is kept exactly.** Only the outermost things have
// one; what is inside a box is packed in it, and the box grows. A thing nobody
// placed goes where the layout puts it, moved down until it covers nothing.

export const LEAF_W = 176;
export const LEAF_H = 54;
export const HEAD_H = 54;      // a box's own name, above what is in it
export const PAD = 12;
export const GAP = 14;
export const TIER_GAP = 46;    // room for a line and its words
export const ZONE_PAD = 22;
export const ZONE_HEAD = 20;
export const ZONE_GAP = 56;
export const PER_ROW = 5;
export const LINE_W = 1500;    // zones wrap to a new line past this

/** What a zone nobody is in yet is drawn as (`B2801`). */
export const EMPTY_W = 230;
export const EMPTY_H = 120;

const TIERS = [['internet', 'cloud'], ['firewall', 'router'], ['switch', 'wifi']];

/** Which row of a zone a kind stands in: what faces out on top. */
export function tierOf(kind) {
  const i = TIERS.findIndex((t) => t.includes(kind));
  return i < 0 ? TIERS.length : i;
}

/** The entries as a tree, each with its box: `{e, kids, w, h}`; a kid also
 *  has `dx, dy`, where it stands in its parent. A loop in damaged data ends. */
export function treeOf(entries) {
  const byParent = new Map();
  const ids = new Set(entries.map((e) => e.id));
  for (const e of entries) {
    const p = e.inside && ids.has(e.inside) ? e.inside : null;
    if (!byParent.has(p)) byParent.set(p, []);
    byParent.get(p).push(e);
  }
  const seen = new Set();
  const build = (e) => {
    seen.add(e.id);
    const kids = (byParent.get(e.id) || []).filter((k) => !seen.has(k.id)).map(build);
    return pack({ e, kids });
  };
  const roots = (byParent.get(null) || []).map(build);
  for (const e of entries) if (!seen.has(e.id)) roots.push(build(e));
  return roots;
}

/** Set a box's size, and put what is in it in rows, wider than tall. */
export function pack(node) {
  const { kids } = node;
  if (!kids.length) return Object.assign(node, { w: LEAF_W, h: LEAF_H });
  const area = kids.reduce((n, k) => n + (k.w + GAP) * (k.h + GAP), 0);
  const widest = Math.max(...kids.map((k) => k.w));
  const room = Math.max(widest, Math.min(Math.sqrt(area * 3), PER_ROW * (LEAF_W + GAP)));
  let x = 0;
  let y = 0;
  let row = 0;
  let w = 0;
  for (const k of kids) {
    if (x && x + k.w > room + 1) { x = 0; y += row + GAP; row = 0; }
    k.dx = PAD + x;
    k.dy = HEAD_H + y;
    x += k.w + GAP;
    row = Math.max(row, k.h);
    w = Math.max(w, x - GAP);
  }
  return Object.assign(node, { w: Math.max(LEAF_W, w + PAD * 2), h: HEAD_H + y + row + PAD });
}

/** The part of the network an address is in when nobody has declared one: the
 *  first three numbers of a private IPv4 address, the first four groups of a
 *  private IPv6 one, else nothing. */
export function guessedRange(address) {
  const v4 = /^(\d+)\.(\d+)\.(\d+)\.\d+$/.exec(address || '');
  if (v4) {
    const [a, b] = [Number(v4[1]), Number(v4[2])];
    const own = a === 10 || (a === 172 && b >= 16 && b < 32) || (a === 192 && b === 168) || (a === 100 && b >= 64 && b < 128);
    return own ? `${v4[1]}.${v4[2]}.${v4[3]}.x` : '';
  }
  if (/^f[cd][0-9a-f]{2}:/i.test(address || '')) {
    const groups = address.split('::')[0].split(':').filter(Boolean).slice(0, 4);
    return `${groups.join(':')}::`;
  }
  return '';
}

/** The zone an outermost thing stands in: a network by name, a guess by its
 *  address, or none. */
export function zoneOf(e) {
  // Drawn in one its address is not in yet: it stands where the person put it.
  if (e.drawn) return { key: `n:${e.drawn}`, name: e.drawn, trust: '', declared: true };
  if (e.network && e.network.name) return { key: `n:${e.network.name}`, name: e.network.name, trust: e.network.trust, declared: true };
  const range = guessedRange(e.at);
  return range ? { key: `r:${range}`, name: range, trust: '', declared: false } : null;
}

const hits = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

/** Everything where it stands: `{nodes, zones, links, bounds}`, in map pixels.
 *  `nodes` is outermost first, so a later one is drawn on what it is in; each is
 *  `{id, e, x, y, w, h, depth, box, root}`. `networks`, as the server lists them,
 *  adds the zones that were drawn and hold nothing yet, what each is kept from,
 *  and `zoneLines`, what may talk to what (`B2801`). */
export function layoutMap(entries, { ignorePlaces = false, networks = [] } = {}) {
  const roots = treeOf(entries || []);
  const placed = [];
  const loose = [];
  for (const r of roots) {
    const has = !ignorePlaces && Number.isFinite(r.e.x) && Number.isFinite(r.e.y);
    if (has) { r.x = r.e.x; r.y = r.e.y; placed.push(r); } else loose.push(r);
  }
  _arrange(roots);
  if (placed.length) {
    for (const r of placed) { r.x = r.e.x; r.y = r.e.y; }
    const stood = [...placed];
    for (const r of loose) {
      for (let hit = stood.find((s) => hits(r, s)); hit; hit = stood.find((s) => hits(r, s))) r.y = hit.y + hit.h + GAP;
      stood.push(r);
    }
  }
  const nodes = [];
  const walk = (n, x, y, depth, root) => {
    nodes.push({ id: n.e.id, e: n.e, x, y, w: n.w, h: n.h, depth, box: n.kids.length > 0, root });
    for (const k of n.kids) walk(k, x + k.dx, y + k.dy, depth + 1, root);
  };
  for (const r of roots) walk(r, r.x, r.y, 0, r.e.id);
  const zones = _zones(roots, networks, entries || []);
  return { nodes, zones, zoneLines: zoneLines(zones, networks), links: linksOf(entries || []), bounds: boundsOfBoxes([...nodes, ...zones]) };
}

/** Put every root where the layout would: zone by zone, what faces out on top,
 *  and beside what it is connected to. */
function _arrange(roots) {
  const top = new Map();           // any entry's id → its root
  const each = (n, r) => { top.set(n.e.id, r); n.kids.forEach((k) => each(k, r)); };
  roots.forEach((r) => each(r, r));
  const near = new Map(roots.map((r) => [r, new Set()]));
  const joins = (n, r) => {
    for (const l of n.e.links || []) {
      const o = top.get(l.to);
      if (o && o !== r) { near.get(r).add(o); near.get(o).add(r); }
    }
    n.kids.forEach((k) => joins(k, r));
  };
  roots.forEach((r) => joins(r, r));

  const groups = new Map();
  for (const r of roots) {
    const z = zoneOf(r.e);
    const key = z ? z.key : '';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
  }
  // What is in no network (the internet, a cloud, a site) first, then the rest.
  const order = [...groups.keys()].sort((a, b) => (a ? 1 : 0) - (b ? 1 : 0) || a.localeCompare(b, undefined, { numeric: true }));
  let x = 0;
  let y = 0;
  let line = 0;
  for (const key of order) {
    const size = _block(groups.get(key), near);
    const head = key ? ZONE_HEAD : 0;
    if (x && x + size.w > LINE_W) { x = 0; y += line + ZONE_GAP; line = 0; }
    for (const r of groups.get(key)) { r.x += x; r.y += y + head; }
    x += size.w + ZONE_GAP;
    line = Math.max(line, size.h + head);
    if (!key) { x = 0; y += line + ZONE_GAP; line = 0; }
  }
}

/** One zone's things from (0, 0), tier under tier; its size. */
function _block(roots, near) {
  const tiers = [];
  for (const r of roots) (tiers[tierOf(r.e.shown_kind)] ||= []).push(r);
  const rows = [];
  for (const tier of tiers) {
    if (!tier) continue;
    // Under what each is connected to, where that stands already.
    const mid = (r) => {
      const xs = [...near.get(r)].filter((o) => Number.isFinite(o._mid)).map((o) => o._mid);
      return xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : Infinity;
    };
    const keyed = tier.map((r, i) => ({ r, m: mid(r), i })).sort((a, b) => (a.m - b.m) || (a.i - b.i) || 0);
    let row = [];
    let w = 0;
    for (const { r } of keyed) {
      if (row.length && (row.length >= PER_ROW || w + r.w > PER_ROW * (LEAF_W + GAP))) { rows.push({ row, w: w - GAP }); row = []; w = 0; }
      r._mid = w + r.w / 2;
      row.push(r);
      w += r.w + GAP;
    }
    rows.push({ row, w: w - GAP, last: true });
  }
  const wide = Math.max(...rows.map((r) => r.w));
  let y = 0;
  for (const { row, w, last } of rows) {
    let x = (wide - w) / 2;
    for (const r of row) { r.x = Math.round(x); r.y = y; x += r.w + GAP; }
    y += Math.max(...row.map((r) => r.h)) + (last ? TIER_GAP : GAP);
  }
  roots.forEach((r) => { delete r._mid; });
  return { w: wide, h: y - TIER_GAP };
}

function _zones(roots, networks, entries) {
  const by = new Map();
  for (const r of roots) {
    const z = zoneOf(r.e);
    if (!z) continue;
    if (!by.has(z.key)) by.set(z.key, { ...z, members: [] });
    by.get(z.key).members.push(r);
  }
  const zones = [...by.values()].map(({ members, ...z }) => {
    const b = boundsOfBoxes(members);
    return { ...z, x: b.x - ZONE_PAD, y: b.y - ZONE_PAD - ZONE_HEAD, w: b.w + ZONE_PAD * 2, h: b.h + ZONE_PAD * 2 + ZONE_HEAD,
      roots: members.map((r) => r.e.id) };
  });
  const top = new Map(roots.map((r) => [r.e.id, r.e]));
  const out = new Map(entries.map((e) => [e.id, e]));
  const outermost = (e) => { let at = e; for (let i = 0; i < 40 && !top.has(at.id); i += 1) at = out.get(at.inside) || at; return at; };
  for (const n of networks) {
    let z = zones.find((k) => k.declared && k.name === n.name);
    // What is in it but drawn inside a machine that stands elsewhere.
    const within = entries.filter((e) => !top.has(e.id) && (zoneOf(e) || {}).name === n.name
      && (zoneOf(outermost(e)) || {}).name !== n.name).map((e) => e.name);
    if (!z) {
      if (!Array.isArray(n.at) || !(n.yours || within.length)) continue;
      z = { key: `n:${n.name}`, name: n.name, trust: n.trust, declared: true, empty: true, x: n.at[0], y: n.at[1], w: EMPTY_W, h: EMPTY_H, roots: [] };
      const others = [...zones, ...roots];
      for (let hit = others.find((s) => hits(z, s)); hit; hit = others.find((s) => hits(z, s))) z.y = hit.y + hit.h + GAP;
      zones.push(z);
    }
    Object.assign(z, { trust: n.trust, stand: n.stand || '', within, apart: n.apart === true, yours: n.yours === true, cidrs: n.cidrs || [] });
  }
  return zones;
}

/** What may start a connection to what, between zones that are drawn:
 *  `{a, b, both}`, one line for a pair that may both ways. */
export function zoneLines(zones, networks) {
  const drawn = new Set(zones.filter((z) => z.declared).map((z) => z.name));
  const to = new Map(networks.map((n) => [n.name, (n.to || []).filter((t) => drawn.has(t))]));
  const out = [];
  for (const [a, all] of to) {
    if (!drawn.has(a)) continue;
    for (const b of all) {
      const both = (to.get(b) || []).includes(a);
      if (!both || a < b) out.push({ a, b, both });
    }
  }
  return out;
}

/** The zone under a point, the smallest where two overlap. */
export function zoneAt(zones, p) {
  return zones.filter((z) => p.x >= z.x && p.x <= z.x + z.w && p.y >= z.y && p.y <= z.y + z.h).sort((a, b) => a.w * a.h - b.w * b.h)[0] || null;
}

/** What is known of a zone on the real network (`B2802`), in a word or two. A
 *  drawing is never said to be so until something says that it is. */
export const STANDS = { not_yet: 'not in place yet', leaks: 'not holding', holds: 'holds', partly: 'checked in part', unchecked: 'not checked' };

/** The words after a zone's name: how it is kept, and whether it is so. */
export function keptWords(z, { long = false } = {}) {
  if (z.trust === 'untrusted') return 'untrusted';
  const kept = z.trust === 'out-of-band' ? 'out-of-band' : z.apart ? 'kept apart' : '';
  const so = STANDS[z.stand] || '';
  if (!kept) return so;
  if (!long && (z.stand === 'not_yet' || z.stand === 'leaks')) return so;
  return long || !so ? kept + (long && z.trust === 'out-of-band' ? ', highest privilege' : '') : `${kept}, ${so}`;
}

/** What a box drawn from one corner to another holds: the outermost of what has
 *  its middle in it. */
export function boxed(nodes, a, b) {
  const [x0, x1] = [Math.min(a.x, b.x), Math.max(a.x, b.x)];
  const [y0, y1] = [Math.min(a.y, b.y), Math.max(a.y, b.y)];
  const hit = nodes.filter((n) => !n.e.ghost && n.x + n.w / 2 >= x0 && n.x + n.w / 2 <= x1 && n.y + n.h / 2 >= y0 && n.y + n.h / 2 <= y1);
  const ids = new Set(hit.map((n) => n.id));
  const by = new Map(nodes.map((n) => [n.id, n]));
  const under = (n) => { for (let p = by.get(n.e.inside), i = 0; p && i < 40; p = by.get(p.e.inside), i += 1) if (ids.has(p.id)) return true; return false; };
  return hit.filter((n) => !under(n)).map((n) => n.id);
}

/** Each line once: `{a, b, label}`, though both ends carry it. */
export function linksOf(entries) {
  const out = new Map();
  const ids = new Set(entries.map((e) => e.id));
  for (const e of entries) {
    for (const l of e.links || []) {
      if (!ids.has(l.to) || l.to === e.id) continue;
      const [a, b] = [e.id, l.to].sort();
      if (!out.has(`${a} ${b}`)) out.set(`${a} ${b}`, { a, b, label: l.label || '' });
    }
  }
  return [...out.values()];
}

export function boundsOfBoxes(boxes) {
  if (!boxes.length) return { x: 0, y: 0, w: 0, h: 0 };
  const x = Math.min(...boxes.map((b) => b.x));
  const y = Math.min(...boxes.map((b) => b.y));
  return { x, y, w: Math.max(...boxes.map((b) => b.x + b.w)) - x, h: Math.max(...boxes.map((b) => b.y + b.h)) - y };
}

/** The line between two boxes, from edge to edge and squared off, and where its
 *  words go. One box in the other, or two that touch, gets a straight line
 *  between their middles. */
export function linePath(a, b) {
  const [ax, ay, bx, by] = [a.x + a.w / 2, a.y + a.h / 2, b.x + b.w / 2, b.y + b.h / 2];
  const down = by >= ay;
  const right = bx >= ax;
  const gapY = down ? b.y - (a.y + a.h) : a.y - (b.y + b.h);
  const gapX = right ? b.x - (a.x + a.w) : a.x - (b.x + b.w);
  if (gapY > 0) {
    const [y1, y2] = [down ? a.y + a.h : a.y, down ? b.y : b.y + b.h];
    const mid = (y1 + y2) / 2;
    return { d: `M${ax} ${y1}V${mid}H${bx}V${y2}`, x: (ax + bx) / 2, y: mid };
  }
  if (gapX > 0) {
    const [x1, x2] = [right ? a.x + a.w : a.x, right ? b.x : b.x + b.w];
    const mid = (x1 + x2) / 2;
    return { d: `M${x1} ${ay}H${mid}V${by}H${x2}`, x: mid, y: (ay + by) / 2 };
  }
  return { d: `M${ax} ${ay}L${bx} ${by}`, x: (ax + bx) / 2, y: (ay + by) / 2 };
}

/** The innermost node under a point, leaving out `without` and all in it. */
export function nodeAt(nodes, p, without = null) {
  const out = new Set(without ? inside(nodes, without) : []);
  let hit = null;
  for (const n of nodes) {
    if (!out.has(n.id) && p.x >= n.x && p.x <= n.x + n.w && p.y >= n.y && p.y <= n.y + n.h) hit = n;
  }
  return hit;
}

/** A node's id and every id in it. */
export function inside(nodes, id) {
  const out = [id];
  for (let grew = true; grew;) {
    grew = false;
    for (const n of nodes) {
      if (!out.includes(n.id) && out.includes(n.e.inside)) { out.push(n.id); grew = true; }
    }
  }
  return out;
}

/** The start of an address for something added at a point: what the zone's
 *  addresses share, or "". */
export function prefixAt(map, p) {
  const z = zoneAt(map.zones, p);
  if (!z) return '';
  // A range that ends on a dot says it itself, with nothing in it yet.
  const said = /^((?:\d+\.){1,3})(?:0\.?)*\/(8|16|24)$/.exec((z.cidrs || []).length === 1 ? z.cidrs[0] : '');
  if (said) return z.cidrs[0].split('.').slice(0, Number(said[2]) / 8).join('.') + '.';
  const ranges = new Set(map.nodes.filter((n) => !n.depth && (zoneOf(n.e) || {}).key === z.key).map((n) => guessedRange(n.e.at)));
  const only = ranges.size === 1 ? [...ranges][0] : '';
  return only.replace(/x$/, '');
}

/** Text cut to fit `width` at a font size, counting wide scripts as two. */
export function fitText(text, width, px) {
  const s = String(text || '');
  const size = (ch) => (/[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe6f\uff00-\uff60\uffe0-\uffe6]/.test(ch) ? 1 : 0.58) * px;
  let w = 0;
  let out = '';
  for (const ch of s) {
    w += size(ch);
    if (w > width) return `${out.trimEnd()}…`;
    out += ch;
  }
  return out;
}

export default { layoutMap, linePath, nodeAt, inside, prefixAt, fitText, linksOf, guessedRange, zoneOf, tierOf, zoneAt, zoneLines, keptWords, boxed, STANDS };
