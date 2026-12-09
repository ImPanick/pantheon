// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2481`. The ribbon over a written document: the controls a writer reaches
// for, in labelled groups, and the plain-text work each one does.
//
// Everything here is pure: it reads the document's text and a position and
// says what the text should become. `document.js` draws the ribbon from
// `RIBBON_GROUPS`, sends each press to `applyMdFormat`, and applies the edit
// through the same `_replaceRange` the toolbar uses, so an edit made in the
// Visual view is one step its undo takes back, and the stored markdown is
// exactly what the writer would have typed.

const svg = (body, size = 14) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;

const ICON = {
  code: svg('<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>'),
  clear: svg('<path d="M4 7V4h16v3"/><path d="M5 20h6"/><path d="M13 4 8 20"/><line x1="15" y1="15" x2="21" y2="21"/><line x1="21" y1="15" x2="15" y2="21"/>'),
  ul: svg('<line x1="9" y1="6" x2="20" y2="6"/><line x1="9" y1="12" x2="20" y2="12"/><line x1="9" y1="18" x2="20" y2="18"/><circle cx="4.5" cy="6" r="1"/><circle cx="4.5" cy="12" r="1"/><circle cx="4.5" cy="18" r="1"/>'),
  ol: svg('<line x1="10" y1="6" x2="21" y2="6"/><line x1="10" y1="12" x2="21" y2="12"/><line x1="10" y1="18" x2="21" y2="18"/><path d="M4 6h1v4"/><path d="M4 10h2"/><path d="M6 18H4c0-1 2-2 2-3s-1-1.5-2-1"/>'),
  check: svg('<rect x="3" y="5" width="6" height="6" rx="1"/><path d="m3.5 17 2 2 4-4"/><line x1="13" y1="8" x2="21" y2="8"/><line x1="13" y1="17" x2="21" y2="17"/>'),
  quote: svg('<path d="M3 21c3 0 7-1 7-8V5c0-1.25-.76-2-2-2H4c-1.25 0-2 .75-2 2v6c0 1.25.75 2 2 2 1 0 1 0 1 1v1c0 1-1 2-2 2s-1 .01-1 1.03V20c0 1 0 1 1 1z"/><path d="M15 21c3 0 7-1 7-8V5c0-1.25-.76-2-2-2h-4c-1.25 0-2 .75-2 2v6c0 1.25.75 2 2 2h.75c0 2.25.25 4-2.75 4v3c0 1 0 1 1 1z"/>'),
  outdent: svg('<polyline points="7 8 3 12 7 16"/><line x1="21" y1="12" x2="11" y2="12"/><line x1="21" y1="6" x2="11" y2="6"/><line x1="21" y1="18" x2="11" y2="18"/>'),
  indent: svg('<polyline points="3 8 7 12 3 16"/><line x1="21" y1="12" x2="11" y2="12"/><line x1="21" y1="6" x2="11" y2="6"/><line x1="21" y1="18" x2="11" y2="18"/>'),
  link: svg('<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>'),
  image: svg('<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.09-3.09a2 2 0 0 0-2.82 0L6 21"/>'),
  table: svg('<rect x="3" y="3" width="18" height="18" rx="2"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="3" y1="15" x2="21" y2="15"/><line x1="12" y1="3" x2="12" y2="21"/>'),
  codeblock: svg('<rect x="3" y="4" width="18" height="16" rx="2"/><polyline points="10 10 8 12 10 14"/><polyline points="14 10 16 12 14 14"/>'),
  math: svg('<path d="M18 5H7l5 7-5 7h11"/>'),
  diagram: svg('<rect x="3" y="3" width="7" height="5" rx="1"/><rect x="14" y="16" width="7" height="5" rx="1"/><path d="M6.5 8v4.5h11V16"/>'),
  footnote: svg('<path d="M4 6h9"/><path d="M8.5 6v13"/><path d="M16 4h3v6"/><path d="M16 10h6"/>'),
  hr: svg('<line x1="3" y1="12" x2="21" y2="12"/><line x1="8" y1="6" x2="16" y2="6" opacity=".4"/><line x1="8" y1="18" x2="16" y2="18" opacity=".4"/>'),
  find: svg('<circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>'),
  comment: svg('<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/><line x1="8" y1="9" x2="16" y2="9"/><line x1="8" y1="13" x2="13" y2="13"/>'),
  outline: svg('<line x1="4" y1="6" x2="20" y2="6"/><line x1="8" y1="12" x2="20" y2="12"/><line x1="8" y1="18" x2="20" y2="18"/><circle cx="4.5" cy="12" r=".5"/><circle cx="4.5" cy="18" r=".5"/>'),
  spark: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 0L14.59 8.41L23 12L14.59 15.59L12 24L9.41 15.59L1 12L9.41 8.41Z"/></svg>',
};

/**
 * The ribbon, group by group. `md` is the action `applyMdFormat` runs; `dd`
 * opens one of the toolbar's dropdowns; `act` is a control `document.js`
 * handles itself (a picker, the image chooser, Find). Bold, italic and
 * strikethrough carry their own letters as their faces, as in the toolbar.
 */
export const RIBBON_GROUPS = [
  { name: 'Style', items: [
    { dd: 'style', label: 'Paragraph style', face: '<span class="md-ribbon-style-name">Normal text</span>', wide: true },
  ] },
  { name: 'Text', items: [
    { md: 'bold', label: 'Bold (Ctrl+B)', face: '<b>B</b>' },
    { md: 'italic', label: 'Italic (Ctrl+I)', face: '<i>I</i>' },
    { md: 'strike', label: 'Strikethrough', face: '<s>S</s>' },
    { md: 'code', label: 'Inline code', face: ICON.code },
    { md: 'clear', label: 'Clear formatting from the selection', face: ICON.clear },
  ] },
  { name: 'Paragraph', items: [
    { md: 'ul', label: 'Bullet list', face: ICON.ul },
    { md: 'ol', label: 'Numbered list', face: ICON.ol },
    { md: 'check', label: 'Task list', face: ICON.check },
    { md: 'quote', label: 'Quote', face: ICON.quote },
    { md: 'outdent', label: 'Decrease indent', face: ICON.outdent },
    { md: 'indent', label: 'Increase indent', face: ICON.indent },
  ] },
  { name: 'Insert', items: [
    { md: 'link', label: 'Link (Ctrl+K)', face: ICON.link },
    { act: 'image', label: 'Image', face: ICON.image },
    { dd: 'table', label: 'Table', face: ICON.table },
    { md: 'codeblock', label: 'Code block', face: ICON.codeblock },
    { md: 'math', label: 'Formula', face: ICON.math },
    { md: 'diagram', label: 'Diagram', face: ICON.diagram },
    { md: 'footnote', label: 'Footnote', face: ICON.footnote },
    { md: 'hr', label: 'Divider', face: ICON.hr },
  ] },
  { name: 'Assist', items: [
    { dd: 'assist', label: 'Ask the writing assistant (Ctrl+J)', face: `${ICON.spark}<span>Ask AI</span>`, wide: false },
  ] },
  { name: 'Review', items: [
    { act: 'find', label: 'Find in this document (Ctrl+F)', face: ICON.find },
    { dd: 'outline', label: 'Outline: jump to or move a section', face: ICON.outline },   // `B2487`
    { dd: 'comments', label: 'Comments: add one on the selection, or read them', face: ICON.comment },   // `B2488`
  ] },
];

/** The paragraph styles the Style menu offers: action, name, short face. */
/**
 * `B2482`. What the writing assistant offers on a selection. The action
 * names are the server's (`src/document_assist.py`); `needs` says the action
 * works on selected words, so it waits until there are some.
 */
export const ASSIST_ACTIONS = [
  { action: 'improve', label: 'Improve writing', needs: true },
  { action: 'fix', label: 'Fix spelling and grammar', needs: true },
  { action: 'shorter', label: 'Make shorter', needs: true },
  { action: 'longer', label: 'Make longer', needs: true },
  { action: 'simplify', label: 'Simplify', needs: true },
  { action: 'summarize', label: 'Summarize', needs: true },
  { action: 'outline', label: 'Turn into an outline', needs: true },
  { action: 'continue', label: 'Continue writing', needs: false },
];
// `B2484`: the bar that floats over a selection: the three asks a writer
// reaches for most, then the whole menu.
export const SELECTION_BAR = [
  { action: 'improve', label: 'Improve' },
  { action: 'fix', label: 'Fix' },
  { action: 'shorter', label: 'Shorter' },
];
export const ASSIST_TONES = ['professional', 'friendly', 'confident', 'casual', 'formal', 'persuasive', 'empathetic'];
export const ASSIST_LANGUAGES = ['English', 'Spanish', 'French', 'German', 'Portuguese', 'Italian', 'Dutch', 'Polish', 'Russian', 'Ukrainian', 'Arabic', 'Hindi', 'Japanese', 'Korean', 'Chinese (Simplified)', 'Chinese (Traditional)'];

export const STYLES = [
  ['style:p', 'Normal text', 'T'],
  ['style:h1', 'Title', 'H1'],
  ['style:h2', 'Heading', 'H2'],
  ['style:h3', 'Subheading', 'H3'],
  ['style:h4', 'Small heading', 'H4'],
  ['style:quote', 'Quote', '“'],
];

const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');

/** The ribbon's markup. Every control is a plain button with a name. */
export function ribbonHtml(chevron = '') {
  return RIBBON_GROUPS.map((g) => {
    const items = g.items.map((it) => {
      const cls = ['md-ribbon-btn'];
      if (it.dd) cls.push('md-dd-toggle');
      if (it.wide) cls.push('md-ribbon-wide');
      const attr = it.md ? `data-md="${esc(it.md)}"` : it.dd ? `data-dd="${esc(it.dd)}"` : `data-ribbon="${esc(it.act)}"`;
      const face = it.dd ? `${it.face}${chevron}` : it.face;
      return `<button type="button" class="${cls.join(' ')}" ${attr} title="${esc(it.label)}" aria-label="${esc(it.label)}">${face}</button>`;
    }).join('');
    return `<div class="md-ribbon-group" role="group" aria-label="${esc(g.name)}"><div class="md-ribbon-row">${items}</div><div class="md-ribbon-caption">${esc(g.name)}</div></div>`;
  }).join('');
}

// ── Lines ──

/** The whole lines that `from`..`to` touch, as offsets into `text`. */
export function lineSpan(text, from, to = from) {
  const a = Math.max(0, Math.min(from, to));
  let b = Math.min(text.length, Math.max(from, to));
  // A selection that ends at the start of a line does not take that line.
  if (b > a && text[b - 1] === '\n') b -= 1;
  const start = text.lastIndexOf('\n', a - 1) + 1;
  const nl = text.indexOf('\n', b);
  return { start, end: nl === -1 ? text.length : nl };
}

/** Whether `pos` sits inside a fenced code block. */
export function inFence(text, pos) {
  let open = null;
  let i = 0;
  for (const line of text.split('\n')) {
    if (i > pos) break;
    const m = /^\s{0,3}(`{3,}|~{3,})/.exec(line);
    if (m) {
      if (!open) open = m[1];
      else if (m[1][0] === open[0] && m[1].length >= open.length && /^\s{0,3}[`~]+\s*$/.test(line)) open = null;
    }
    i += line.length + 1;
  }
  return !!open;
}

const HEADING = /^(\s{0,3})(#{1,6})\s+/;
const QUOTE = /^(\s{0,3})>\s?/;
const TASK = /^(\s*)[-*+]\s+\[[ xX]\]\s/;
const BULLET = /^(\s*)[-*+]\s/;
const NUMBER = /^(\s*)\d{1,9}[.)]\s/;

/** The kind of paragraph the line holding `pos` is. */
export function blockStyleAt(text, pos) {
  if (inFence(text, pos)) return 'code';
  const { start, end } = lineSpan(text, pos);
  const line = text.slice(start, end);
  const h = HEADING.exec(line);
  if (h) return 'h' + h[2].length;
  if (QUOTE.test(line)) return 'quote';
  if (TASK.test(line)) return 'check';
  if (BULLET.test(line)) return 'ul';
  if (NUMBER.test(line)) return 'ol';
  return 'p';
}

/** What the Style menu shows for a block kind. */
export function styleName(kind) {
  const hit = STYLES.find(([a]) => a === 'style:' + kind);
  if (hit) return hit[1];
  return { h5: 'Small heading', h6: 'Small heading', code: 'Code', ul: 'Bullet list', ol: 'Numbered list', check: 'Task list' }[kind] || 'Normal text';
}

/**
 * Give every line in `from`..`to` the paragraph style `style` (`p`, `h1`..`h4`
 * or `quote`). A heading or quote marker already there is replaced, never
 * stacked; blank lines stay blank. Returns the edit, or null when the text
 * already has that style.
 */
export function setBlockStyle(text, from, to, style) {
  const { start, end } = lineSpan(text, from, to);
  const lines = text.slice(start, end).split('\n');
  const prefix = style === 'quote' ? '> ' : /^h[1-6]$/.test(style) ? '#'.repeat(Number(style[1])) + ' ' : '';
  const out = lines.map((line) => {
    if (!line.trim()) return line;
    const bare = line.replace(HEADING, '$1').replace(QUOTE, '$1');
    return bare.replace(/^(\s{0,3})/, `$1${prefix}`);
  });
  const insert = out.join('\n');
  if (insert === text.slice(start, end)) return null;
  // Keep the cursor at the same spot in the words.
  const shift = (p) => {
    const lineIdx = text.slice(start, Math.max(start, p)).split('\n').length - 1;
    const delta = out.slice(0, lineIdx + 1).join('\n').length - lines.slice(0, lineIdx + 1).join('\n').length;
    return Math.max(start, p + delta);
  };
  return { from: start, to: end, insert, selFrom: shift(from), selTo: shift(to) };
}

/** How far a list line moves for one step of indent: under its own text. */
function indentUnit(line) {
  const n = NUMBER.exec(line.trimStart() ? line.replace(/^\s*/, '') : '');
  return n ? n[0].length : 2;
}

/**
 * Indent (`dir` 1) or outdent (`dir` -1) the lines in `from`..`to`. A list
 * item moves by its marker's width, so a nested numbered list lines up under
 * its parent's words; other lines move two spaces. Returns the edit, or null.
 */
export function shiftIndent(text, from, to, dir) {
  const { start, end } = lineSpan(text, from, to);
  const lines = text.slice(start, end).split('\n');
  const out = lines.map((line) => {
    if (!line.trim()) return line;
    const unit = indentUnit(line);
    if (dir > 0) return ' '.repeat(unit) + line;
    const lead = /^ */.exec(line)[0].length;
    return line.slice(Math.min(lead, unit));
  });
  const insert = out.join('\n');
  if (insert === text.slice(start, end)) return null;
  const firstDelta = out[0].length - lines[0].length;
  return {
    from: start, to: end, insert,
    selFrom: Math.max(start, from + firstDelta),
    selTo: Math.max(start, to + (insert.length - (end - start))),
  };
}

// ── Inline ──

/** The selection's words with their emphasis, code and link markup taken off. */
export function clearInline(sel) {
  let s = sel;
  let prev;
  do {
    prev = s;
    s = s
      .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, '$1')
      .replace(/__(?=\S)([\s\S]*?\S)__/g, '$1')
      .replace(/~~(?=\S)([\s\S]*?\S)~~/g, '$1')
      .replace(/`([^`\n]+)`/g, '$1')
      .replace(/(?<![\w*])\*(?=\S)([^*\n]*?\S)\*(?![\w*])/g, '$1')
      .replace(/(?<![\w_])_(?=\S)([^_\n]*?\S)_(?![\w_])/g, '$1')
      .replace(/(?<!!)\[([^\]\n]+)\]\([^)\n]*\)/g, '$1');
  } while (s !== prev);
  return s;
}

/**
 * Which inline marks wrap `pos` on its line: `bold`, `italic`, `strike`,
 * `code`. Read from the markup itself, so the ribbon lights the same buttons
 * in the Visual view and in Source.
 */
export function inlineMarksAt(text, pos) {
  const { start, end } = lineSpan(text, pos);
  const line = text.slice(start, end);
  const at = pos - start;
  const marks = new Set();
  const inside = (re, name) => {
    re.lastIndex = 0;
    let m;
    while ((m = re.exec(line))) {
      if (at > m.index && at < m.index + m[0].length) marks.add(name);
      if (m[0].length === 0) re.lastIndex += 1;
    }
  };
  // Code first: markup inside a code span is not markup.
  inside(/`[^`]+`/g, 'code');
  if (marks.has('code')) return marks;
  inside(/\*\*(?=\S)[^\n]*?\S\*\*|__(?=\S)[^\n]*?\S__/g, 'bold');
  inside(/~~(?=\S)[^\n]*?\S~~/g, 'strike');
  // A single star or underscore that is not half of a double one.
  inside(/(?<![*\w])\*(?![*\s])(?:\*\*[^*\n]+\*\*|[^*\n])*?(?<![\s*])\*(?![*\w])|(?<![_\w])_(?![_\s])[^_\n]*?(?<!\s)_(?![_\w])/g, 'italic');
  inside(/\*\*\*(?=\S)[^\n]*?\S\*\*\*/g, 'italic');
  return marks;
}

// ── Inserting blocks ──

/**
 * Put `block` at `pos` as a paragraph of its own: a blank line before and
 * after it unless one is already there. `caret` is where the cursor goes,
 * counted inside `block`.
 */
export function insertBlock(text, pos, block, caret = block.length) {
  const before = text.slice(0, pos);
  const after = text.slice(pos);
  const lead = !before ? '' : before.endsWith('\n\n') ? '' : before.endsWith('\n') ? '\n' : '\n\n';
  const tail = !after ? '\n' : after.startsWith('\n\n') ? '' : after.startsWith('\n') ? '\n' : '\n\n';
  const insert = lead + block + tail;
  const at = pos + lead.length + caret;
  return { from: pos, to: pos, insert, selFrom: at, selTo: at };
}

/** A blank table: a header row of column names, then `rows` empty rows. */
export function tableMarkdown(rows, cols) {
  const r = Math.max(1, Math.min(20, rows | 0));
  const c = Math.max(1, Math.min(12, cols | 0));
  const head = Array.from({ length: c }, (_, i) => `Column ${i + 1}`);
  const line = (cells) => `| ${cells.join(' | ')} |`;
  const body = Array.from({ length: r }, () => line(Array.from({ length: c }, () => ' ')));
  return [line(head), line(head.map(() => '---')), ...body].join('\n');
}

/** The table edit: the cursor lands on the first header cell, selected. */
export function insertTable(text, pos, rows, cols) {
  const md = tableMarkdown(rows, cols);
  const ed = insertBlock(text, pos, md, 2);
  return { ...ed, selTo: ed.selFrom + 'Column 1'.length };
}

/** A formula block, with the cursor on its empty middle line. */
export function insertMath(text, pos, sel = '') {
  return insertBlock(text, pos, `$$\n${sel}\n$$`, 3 + sel.length);
}

/** A diagram to start from, its first node's name selected. */
export function insertDiagram(text, pos) {
  const block = '```mermaid\nflowchart TD\n  A[Start] --> B[Next step]\n```';
  const ed = insertBlock(text, pos, block, block.indexOf('Start'));
  return { ...ed, selTo: ed.selFrom + 'Start'.length };
}

/** The smallest footnote number the text does not use yet. */
export function nextFootnote(text) {
  const used = new Set();
  for (const m of text.matchAll(/\[\^(\d+)\]/g)) used.add(Number(m[1]));
  let n = 1;
  while (used.has(n)) n += 1;
  return n;
}

/**
 * A footnote: its mark at `pos` and its note at the end of the document, as
 * one edit, so one undo takes both back. The cursor goes to the note.
 */
export function insertFootnote(text, pos) {
  const n = nextFootnote(text);
  const mark = `[^${n}]`;
  const rest = text.slice(pos);
  const joined = text.slice(0, pos) + mark + rest;
  const gap = !joined ? '' : joined.endsWith('\n\n') ? '' : joined.endsWith('\n') ? '\n' : '\n\n';
  const note = `${gap}[^${n}]: `;
  const insert = mark + rest + note;
  const at = pos + insert.length;
  return { from: pos, to: text.length, insert, selFrom: at, selTo: at };
}

// ── Counting ──

/** Words, characters and minutes to read, for the ribbon's count. */
export function countWords(text) {
  const words = (String(text).match(/[\p{L}\p{N}]+(?:['’.-][\p{L}\p{N}]+)*/gu) || []).length;
  const chars = [...String(text)].length;
  return { words, chars, minutes: words ? Math.max(1, Math.round(words / 230)) : 0 };
}

export default {
  SELECTION_BAR,
  RIBBON_GROUPS, STYLES, ASSIST_ACTIONS, ASSIST_TONES, ASSIST_LANGUAGES, ribbonHtml, lineSpan, inFence, blockStyleAt, styleName,
  setBlockStyle, shiftIndent, clearInline, inlineMarksAt, insertBlock,
  tableMarkdown, insertTable, insertMath, insertDiagram, nextFootnote,
  insertFootnote, countWords,
};
