// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2487`. The outline of a written document: its headings in order, each
// with the section it heads, so the writer can see the shape of a long piece,
// jump to a part, and move a whole section up or down past its neighbour.
// Worked out from the plain text (a `#` inside a code fence is code), so
// Visual and Source answer the same way and the rules are tested under node;
// `document.js` draws the menu and makes the edit.

import mdRibbon from './mdRibbon.js';

const HEADING = /^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$/;

/**
 * Every heading: `{level, text, from, to}`. `from` is where its line starts;
 * `to` is where its section ends (the next heading at its level or above, or
 * the end of the text), so a section holds its subsections.
 */
export function outlineOf(text) {
  const src = String(text ?? '');
  const heads = [];
  let at = 0;
  while (at <= src.length) {
    const nl = src.indexOf('\n', at);
    const end = nl === -1 ? src.length : nl;
    const m = HEADING.exec(src.slice(at, end));
    if (m && !mdRibbon.inFence(src, at)) {
      heads.push({ level: m[1].length, text: m[2].replace(/[*_`~]/g, '').trim() || 'Untitled section', from: at });
    }
    if (nl === -1) break;
    at = nl + 1;
  }
  heads.forEach((h, i) => {
    const next = heads.slice(i + 1).find((o) => o.level <= h.level);
    h.to = next ? next.from : src.length;
  });
  return heads;
}

/** The index of the heading whose section holds `pos` most closely, or -1. */
export function currentHeading(outline, pos) {
  let at = -1;
  outline.forEach((h, i) => { if (h.from <= pos) at = i; });
  return at;
}

/**
 * Move section `index` past its neighbour at the same level, up (`dir` -1)
 * or down (+1), its subsections with it. Answers the edit as
 * `{from, to, insert, selFrom}` (the swapped span and where the moved heading
 * now starts), or null when there is no neighbour to pass.
 */
export function moveSection(text, outline, index, dir) {
  const src = String(text ?? '');
  const h = outline[index];
  if (!h) return null;
  // The neighbour: the nearest heading at the same level, with no heading
  // above that level between them (it would be in another parent section).
  let j = index + dir;
  while (j >= 0 && j < outline.length) {
    if (outline[j].level < h.level) return null;
    if (outline[j].level === h.level) break;
    j += dir;
  }
  if (j < 0 || j >= outline.length) return null;
  const [a, b] = dir < 0 ? [outline[j], h] : [h, outline[j]];
  // The two swap and the space between them stays where it was, so the
  // blank line after the first section still separates the two.
  const first = src.slice(a.from, a.to);
  const second = src.slice(b.from, b.to);
  const gap = first.match(/\s*$/)[0];
  const trail = second.match(/\s*$/)[0];
  const A = first.slice(0, first.length - gap.length);
  const B = second.slice(0, second.length - trail.length);
  const insert = B + gap + A + trail;
  const moved = dir < 0 ? 0 : B.length + gap.length;
  return { from: a.from, to: b.to, insert, selFrom: a.from + moved };
}

export default { outlineOf, currentHeading, moveSection };
