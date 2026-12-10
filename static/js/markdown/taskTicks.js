// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/markdown/taskTicks.js
//
// `B2493`. The owner, 2026-12-09, picking how far note checklists go: "Tick
// boxes in written notes". A written note already draws `- [ ] milk` as a box
// (`buildLists` in `extras.js`), but a tick on its card changed only the page
// (`chat.js` ticks any drawn box in place) and was gone on the next draw.
//
// A tick has to change one character of the note's text: the one between the
// brackets of the line that drew that box. Finding the line by reading the
// markdown again here would be a second parser, and it would drift from the
// renderer the first time the two disagree about a fence, a math block or a
// quote. So nothing here parses lists. Each line that could be a task is
// flipped in turn, the text is drawn again by the caller's own renderer, and
// the line is the one whose flip changes that box and no other. The renderer
// is the only judge of which line is which box.
//
// No DOM: importable and testable under node.

// A list line whose text starts with a task box: `- [ ] x`, `* [x] x`,
// `1. [X] x`, `2) [ ] x`, indented or not. Only a candidate: the renderer
// decides whether it is drawn as a box (it is not inside a code block).
const TASK_LINE_RE = /^([ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+\[)([ xX])(\][ \t])/;

// A box as `buildLists` draws it, in the order it draws them.
const BOX_RE = /<span class="task-check" role="checkbox"[^>]*\baria-checked="(true|false)"/g;

/** Whether a line of a note could be a task box. */
export function isTaskLine(line) {
  return TASK_LINE_RE.test(String(line ?? ''));
}

/** The line with its box ticked or unticked: the one character inside `[ ]`. */
export function flipTaskLine(line) {
  const s = String(line ?? '');
  const m = TASK_LINE_RE.exec(s);
  if (!m) return s;
  return m[1] + (m[2] === ' ' ? 'x' : ' ') + s.slice(m[1].length + 1);
}

/** Every drawn box in `html`, in order, as ticked (true) or not. */
export function boxStates(html) {
  const out = [];
  for (const m of String(html ?? '').matchAll(BOX_RE)) out.push(m[1] === 'true');
  return out;
}

/**
 * The index of the line in `src` that draws box `n` (counting from 0) when
 * `render` draws `src`, or -1 when no single line does. `render` is the
 * renderer the box was drawn with, text in and HTML out.
 */
export function lineForBox(src, n, render) {
  const text = String(src ?? '');
  const before = boxStates(render(text));
  if (!Number.isInteger(n) || n < 0 || n >= before.length) return -1;
  const lines = text.split('\n');
  const candidates = [];
  lines.forEach((line, i) => { if (isTaskLine(line)) candidates.push(i); });
  // The n-th candidate is nearly always the n-th box; try it first.
  if (n < candidates.length) candidates.unshift(candidates.splice(n, 1)[0]);
  for (const i of candidates) {
    const flipped = lines.slice();
    flipped[i] = flipTaskLine(lines[i]);
    const after = boxStates(render(flipped.join('\n')));
    if (after.length !== before.length) continue;
    const changed = after.map((v, k) => v !== before[k]);
    if (changed[n] && changed.filter(Boolean).length === 1) return i;
  }
  return -1;
}

/**
 * Tick or untick box `n` of `src`, as `render` draws it. Answers the new text,
 * the line changed and whether the box is now ticked, or null when no single
 * line draws that box (the text is left alone).
 */
export function tickBox(src, n, render) {
  const text = String(src ?? '');
  const line = lineForBox(text, n, render);
  if (line < 0) return null;
  const lines = text.split('\n');
  lines[line] = flipTaskLine(lines[line]);
  return { text: lines.join('\n'), line, done: TASK_LINE_RE.exec(lines[line])[2] !== ' ' };
}

/**
 * Tick or untick line `line` of `full`, where that line was found in `shown`,
 * the start of `full` a card drew (cut short and ended with `…`). The line
 * must read the same in both up to the cut, or nothing changes (null).
 */
export function tickLineOf(full, shown, line) {
  const fullLines = String(full ?? '').split('\n');
  const shownLines = String(shown ?? '').split('\n');
  if (!Number.isInteger(line) || line < 0 || line >= fullLines.length || line >= shownLines.length) return null;
  const seen = shownLines[line].replace(/…$/, '');
  if (!isTaskLine(fullLines[line]) || !fullLines[line].startsWith(seen) || !isTaskLine(seen)) return null;
  fullLines[line] = flipTaskLine(fullLines[line]);
  return { text: fullLines.join('\n'), line, done: TASK_LINE_RE.exec(fullLines[line])[2] !== ' ' };
}

export default { isTaskLine, flipTaskLine, boxStates, lineForBox, tickBox, tickLineOf };
