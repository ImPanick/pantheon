// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2483`. The slash menu in a written document: type `/` at the start of a
// line (or after a space) and pick what to insert, or ask the assistant to
// work on the section the cursor is in. Everything here is worked out from
// the plain text, so Visual and Source answer the same way and the rules are
// tested under node; `document.js` draws the menu and runs the pick.

import mdRibbon from './mdRibbon.js';

/**
 * What the menu offers. `md` runs through the toolbar's own
 * `applyMdFormat`, so a pick is the same edit as the ribbon button;
 * `assist` asks the writing assistant, at the cursor or (with `section`) on
 * the whole section; `open` opens one of the ribbon's menus; `insert:
 * 'field'` puts a template's `{{Field}}` at the cursor (`B2485`), and the
 * other `insert`s one of `TEMPLATE_SNIPPETS` (`B2560`).
 */
export const SLASH_COMMANDS = [
  { id: 'h1', label: 'Heading 1', hint: 'Big section heading', md: 'style:h1', keys: 'title h1 heading' },
  { id: 'h2', label: 'Heading 2', hint: 'Section heading', md: 'style:h2', keys: 'h2 heading subtitle' },
  { id: 'h3', label: 'Heading 3', hint: 'Small heading', md: 'style:h3', keys: 'h3 heading' },
  { id: 'ul', label: 'Bulleted list', hint: 'A list with dots', md: 'ul', keys: 'bullet list unordered' },
  { id: 'ol', label: 'Numbered list', hint: 'A list with numbers', md: 'ol', keys: 'numbered list ordered' },
  { id: 'check', label: 'Checklist', hint: 'Boxes to tick', md: 'check', keys: 'todo task checkbox checklist' },
  { id: 'quote', label: 'Quote', hint: 'A quoted passage', md: 'style:quote', keys: 'quote blockquote citation' },
  { id: 'table', label: 'Table', hint: 'Three columns, two rows', md: 'table:2x3', keys: 'table grid' },
  { id: 'code', label: 'Code block', hint: 'Code, kept as typed', md: 'codeblock', keys: 'code snippet fence' },
  { id: 'math', label: 'Formula', hint: 'A typeset equation', md: 'math', keys: 'math formula equation latex' },
  { id: 'diagram', label: 'Diagram', hint: 'A flowchart to edit', md: 'diagram', keys: 'diagram mermaid chart flowchart' },
  { id: 'footnote', label: 'Footnote', hint: 'A numbered note', md: 'footnote', keys: 'footnote note reference' },
  { id: 'link', label: 'Link', hint: 'A web address', md: 'link', keys: 'link url' },
  { id: 'hr', label: 'Divider', hint: 'A line across the page', md: 'hr', keys: 'divider rule line separator hr' },
  { id: 'field', label: 'Template field', hint: 'A blank to fill in each copy', insert: 'field', keys: 'field template blank placeholder variable' },
  { id: 'seq', label: 'Invoice number', hint: 'The next number of a series, like INV-2026-0042', insert: 'seq', keys: 'invoice number sequence series numbering seq' },
  { id: 'items', label: 'Line items and totals', hint: 'Rows to add, a subtotal, tax and total', insert: 'items', keys: 'line items invoice table total tax subtotal sum' },
  { id: 'signature', label: 'Signature line', hint: 'A labelled place to sign', insert: 'signature', keys: 'signature sign signed line' },
  { id: 'continue', label: 'Continue writing', hint: 'The assistant writes the next paragraph', assist: 'continue', keys: 'ai continue write next more' },
  { id: 'ask', label: 'Ask AI…', hint: 'Tell the assistant what to write', open: 'assist', keys: 'ai ask write draft assistant' },
  { id: 'improve-section', label: 'Improve this section', hint: 'Rewrite the section the cursor is in', assist: 'improve', section: true, keys: 'ai improve rewrite section polish' },
  { id: 'fix-section', label: 'Fix this section', hint: 'Spelling and grammar only', assist: 'fix', section: true, keys: 'ai fix spelling grammar proofread section' },
  { id: 'shorter-section', label: 'Shorten this section', hint: 'About half the length', assist: 'shorter', section: true, keys: 'ai shorter shorten trim section' },
];

/**
 * `B2560`. What the template commands put in, and the words selected to type
 * over (`[from, to]` in the text). Each is read by the server's
 * `src/template_fields.py`: a series' next number, a line item with its
 * worked-out amount and totals, a place to sign.
 */
export const TEMPLATE_SNIPPETS = {
  seq: { text: '{{seq:invoice|INV-YYYY-####}}', select: [6, 13] },
  items: {
    text: '| Item | Qty | Rate | Amount |\n|---|---|---|---|\n' +
      '| {{Items.Description}} | {{number: Items.Qty}} | {{currency: Items.Rate}} | {{Items.Amount = Items.Qty * Items.Rate}} |\n\n' +
      '**Subtotal:** {{Subtotal = sum(Items.Amount)}}  \n' +
      '**Tax ({{number: Tax rate|0}}%):** {{Tax = Subtotal * Tax rate / 100}}  \n' +
      '**Total:** {{Total = Subtotal + Tax}}\n',
    block: true,
  },
  signature: { text: '{{signature: Signed by}}', select: [13, 22] },
};

// A slash starts a command at the start of a line or after a space, and the
// query after it is a word or two: a path like `/usr/bin` or a date like
// `1/2` never opens the menu, and a query that matches nothing closes it.
const QUERY = /(^|[ \t])\/([A-Za-z][\w-]{0,23})?$/;

/**
 * The slash command being typed at `pos`, as `{from, to, query}` (`from` is
 * the slash), or null. Nothing inside a code fence counts.
 */
export function slashQuery(text, pos) {
  const lineStart = text.lastIndexOf('\n', pos - 1) + 1;
  const before = text.slice(lineStart, pos);
  const m = QUERY.exec(before);
  if (!m) return null;
  if (mdRibbon.inFence(text, lineStart)) return null;
  const from = lineStart + m.index + m[1].length;
  return { from, to: pos, query: (m[2] || '').toLowerCase() };
}

/**
 * The commands that match `query`, best first: a label that starts with it,
 * then a label word that does, then a keyword. An empty query lists them all.
 */
export function filterSlash(query, commands = SLASH_COMMANDS) {
  const q = (query || '').toLowerCase();
  if (!q) return commands.slice();
  const scored = [];
  commands.forEach((c, i) => {
    const label = c.label.toLowerCase();
    const words = label.split(/[^a-z0-9]+/).filter(Boolean);
    let score = -1;
    if (label.startsWith(q)) score = 0;
    else if (words.some((w) => w.startsWith(q))) score = 1;
    else if (c.keys.split(' ').some((k) => k.startsWith(q))) score = 2;
    if (score >= 0) scored.push([score, i, c]);
  });
  scored.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  return scored.map((s) => s[2]);
}

const HEADING = /^(#{1,6})[ \t]/;

/**
 * The section the cursor is in, as `{from, to, level}`: from its heading
 * line (or the top of the document) to the next heading at the same or a
 * higher level, so a section takes its subsections with it. Trailing blank
 * lines stay out, so a rewrite does not swallow the gap before the next
 * heading. Headings inside code fences are not headings.
 */
export function sectionAt(text, pos) {
  const heads = [];
  let at = 0;
  while (at <= text.length) {
    const nl = text.indexOf('\n', at);
    const end = nl === -1 ? text.length : nl;
    const m = HEADING.exec(text.slice(at, end));
    if (m && !mdRibbon.inFence(text, at)) heads.push({ at, level: m[1].length });
    if (nl === -1) break;
    at = nl + 1;
  }
  let open = null;
  for (const h of heads) if (h.at <= pos) open = h;
  const from = open ? open.at : 0;
  const level = open ? open.level : 0;
  let to = text.length;
  for (const h of heads) {
    if (h.at > from && (level === 0 || h.level <= level)) { to = h.at; break; }
  }
  while (to > from && /\s/.test(text[to - 1])) to -= 1;
  return { from, to, level };
}

export default { SLASH_COMMANDS, TEMPLATE_SNIPPETS, slashQuery, filterSlash, sectionAt };
