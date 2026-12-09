// SPDX-License-Identifier: AGPL-3.0-or-later
//
// mdLiveEditor.js — the Visual view of a markdown document: the text itself,
// edited in CodeMirror 6, with the markup tucked away on every line the
// cursor is not on (`B2479`).
//
// Nothing here converts markdown to anything and back. The editor's document
// IS the stored text, so what a person did not touch is saved byte for byte
// as it was: a table aligned by hand, a `*` instead of a `_`, two spaces at a
// line's end. The marks (`#`, `**`, `` ` ``, `[`…`](url)`, `>`) are only
// hidden from view, and come back the moment the cursor is on their line.
//
// The textarea stays what every other part of the document window reads and
// writes (save, autosave, the toolbar, find, the agent's edits). `mirror`
// keeps the two the same in both directions while the Visual view is open.
//
// Like `codeEditor.js`, everything takes the loaded bundle (`cm`) as an
// argument and touches no page until `createMdLiveEditor` is given a parent,
// so the tests drive it under node against the real bundle.

import { loadCM, pantheonTheme } from './codeEditor.js';

export { loadCM };

/* ───────────── which lines the cursor is on ───────────── */

/** The numbers of every line a selection range touches. */
export function activeLines(state) {
  const out = new Set();
  for (const r of state.selection.ranges) {
    const a = state.doc.lineAt(r.from).number;
    const b = state.doc.lineAt(r.to).number;
    for (let n = a; n <= b && n - a < 5000; n += 1) out.add(n);
  }
  return out;
}

/* ───────────── what to tuck away ───────────── */

/**
 * The document's language: CommonMark plus GitHub's tables, task lists and
 * strikethrough (`B2489`), the three the Preview also draws. Struck words and
 * task boxes are read from the parser's nodes, so a `~~` or `[ ]` inside code
 * is never one; tables are coloured as tables, though `blockPlan` still finds
 * the ones it draws by the Preview's own rule (see there). GitHub's bare-URL
 * autolinks are left out because the Preview does not link a bare address.
 */
export function docMarkdown(cm) {
  const { Table, TaskList, Strikethrough } = cm.gfm;
  return cm.markdown({ extensions: [Table, TaskList, Strikethrough] });
}

// Inline spans, by node, and the class their text is shown with.
const SPAN_CLASS = {
  StrongEmphasis: 'cm-md-strong',
  Emphasis: 'cm-md-em',
  InlineCode: 'cm-md-code',
  Link: 'cm-md-link',
  Strikethrough: 'cm-md-strike',
};

/**
 * What the Visual view does to the text, as plain ranges (no decorations, so
 * the tests can read it): `hide` ranges are drawn as nothing, `spans` are
 * drawn with a class, `lines` give a whole line a class. `skip` is a list of
 * ranges another part of the view draws (Row B's blocks): nothing inside one
 * is touched here.
 */
export function markupPlan(cm, state, { skip = [] } = {}) {
  const doc = state.doc;
  const tree = cm.language.ensureSyntaxTree(state, doc.length, 200) || cm.language.syntaxTree(state);
  const active = activeLines(state);
  const hide = [];
  const spans = [];
  const lines = [];
  const lineOf = (pos) => doc.lineAt(pos).number;
  const isActive = (from, to) => {
    const a = lineOf(from);
    const b = lineOf(Math.max(from, to - (to > from ? 1 : 0)));
    for (let n = a; n <= b; n += 1) if (active.has(n)) return true;
    return false;
  };
  const skipped = (from, to) => skip.some((s) => from < s.to && to > s.from);
  const lineClass = (from, to, cls) => {
    const a = lineOf(from);
    const b = lineOf(Math.max(from, to - (to > from ? 1 : 0)));
    for (let n = a; n <= b; n += 1) lines.push({ line: n, from: doc.line(n).from, cls });
  };

  tree.iterate({
    enter(node) {
      const { name, from, to } = node;
      if (skipped(from, to)) return false;
      const heading = /^ATXHeading([1-6])$/.exec(name);
      if (heading) {
        lineClass(from, to, `cm-md-h${heading[1]}`);
        return true;
      }
      if (name === 'SetextHeading1' || name === 'SetextHeading2') {
        lineClass(from, to, name === 'SetextHeading1' ? 'cm-md-h1' : 'cm-md-h2');
        return true;
      }
      if (name === 'HeaderMark') {
        if (isActive(from, to)) return false;
        const parent = node.node.parent?.name || '';
        if (parent.startsWith('ATXHeading')) {
          const line = doc.lineAt(from);
          const lead = /^ */.exec(line.text)[0].length;
          if (from === line.from + lead) {
            // The opening `## ` (and any indent before it).
            const end = doc.sliceString(to, to + 1) === ' ' ? to + 1 : to;
            hide.push({ from: line.from, to: end });
          } else {
            // A closing `##`, with the spaces before it.
            let start = from;
            while (start > line.from && doc.sliceString(start - 1, start) === ' ') start -= 1;
            hide.push({ from: start, to });
          }
        } else {
          // A setext underline: the whole line of `===` or `---`.
          hide.push({ from, to });
        }
        return false;
      }
      if (name === 'Blockquote') {
        lineClass(from, to, 'cm-md-quote');
        return true;
      }
      if (name === 'QuoteMark') {
        if (isActive(from, to)) return false;
        const end = doc.sliceString(to, to + 1) === ' ' ? to + 1 : to;
        hide.push({ from, to: end });
        return false;
      }
      if (name === 'ListMark') {
        spans.push({ from, to, cls: 'cm-md-listmark' });
        return false;
      }
      if (name === 'HorizontalRule') {
        lineClass(from, to, 'cm-md-hr');
        if (!isActive(from, to)) hide.push({ from, to });
        return false;
      }
      if (name === 'FencedCode' || name === 'CodeBlock') {
        lineClass(from, to, 'cm-md-codeblock');
        // The fences stay (they say which language), dimmed.
        node.node.getChildren('CodeMark').forEach((m) => spans.push({ from: m.from, to: m.to, cls: 'cm-md-fence' }));
        const info = node.node.getChild('CodeInfo');
        if (info) spans.push({ from: info.from, to: info.to, cls: 'cm-md-fence' });
        return false;
      }
      if (SPAN_CLASS[name]) {
        spans.push({ from, to, cls: SPAN_CLASS[name] });
        if (name === 'Link') {
          if (isActive(from, to)) return true;
          // Show the link's words; tuck away `[`, `](url "title")`.
          const marks = node.node.getChildren('LinkMark');
          const close = marks.find((m) => doc.sliceString(m.from, m.to) === ']');
          const open = marks.find((m) => doc.sliceString(m.from, m.to) === '[');
          if (open && close) {
            hide.push({ from: open.from, to: open.to });
            hide.push({ from: close.from, to });
            return false;
          }
          return true;
        }
        return true;
      }
      if (name === 'EmphasisMark' || name === 'CodeMark' || name === 'StrikethroughMark') {
        if (node.node.parent && ['FencedCode', 'CodeBlock'].includes(node.node.parent.name)) return false;
        if (!isActive(from, to)) hide.push({ from, to });
        return false;
      }
      return true;
    },
  });

  const byStart = (x, y) => x.from - y.from || x.to - y.to;
  hide.sort(byStart);
  // Overlapping hides (a closing `##` that is also the heading's last mark)
  // merge, because a decoration set takes no two replaces over one character.
  const merged = [];
  for (const h of hide) {
    if (h.to <= h.from) continue;
    const last = merged[merged.length - 1];
    if (last && h.from <= last.to) last.to = Math.max(last.to, h.to);
    else merged.push({ ...h });
  }
  spans.sort(byStart);
  lines.sort((x, y) => x.line - y.line);
  return { hide: merged, spans, lines };
}

/* ───────────── the view ───────────── */

const _cache = new WeakMap();

/**
 * The extension that draws a plan: a state field (not a view plugin), so
 * Row B's blocks, which span lines, can join it. `blocks(cm, state)` gives
 * `{ decorations: [Range], skip: [{from, to}] }` for anything drawn whole.
 */
export function livePreview(cm, { blocks = null } = {}) {
  const key = blocks || livePreview;
  let byBlocks = _cache.get(cm);
  if (!byBlocks) { byBlocks = new Map(); _cache.set(cm, byBlocks); }
  if (byBlocks.has(key)) return byBlocks.get(key);
  const { StateField } = cm.state;
  const { Decoration, EditorView } = cm.view;
  const build = (state) => {
    const extra = blocks ? blocks(cm, state) : { decorations: [], skip: [] };
    const plan = markupPlan(cm, state, { skip: extra.skip });
    // `B2480`: an inline widget (a formula) owns its characters, so no mark
    // of the plan's may cut into it: two replaces over one character throw.
    const owned = extra.inline || [];
    const free = (r) => !owned.some((o) => r.from < o.to && r.to > o.from);
    const decos = [...extra.decorations];
    for (const h of plan.hide) if (free(h)) decos.push(Decoration.replace({}).range(h.from, h.to));
    for (const s of plan.spans) if (s.to > s.from && free(s)) decos.push(Decoration.mark({ class: s.cls }).range(s.from, s.to));
    for (const l of plan.lines) decos.push(Decoration.line({ class: l.cls }).range(l.from));
    return Decoration.set(decos, true);
  };
  const field = StateField.define({
    create: (state) => build(state),
    update(value, tr) {
      if (tr.docChanged || tr.selection
        || cm.language.syntaxTree(tr.state) !== cm.language.syntaxTree(tr.startState)
        || tr.effects.length) {
        return build(tr.state);
      }
      return value;
    },
    provide: (f) => EditorView.decorations.from(f),
  });
  byBlocks.set(key, field);
  return field;
}

/** How the Visual view looks: prose, not code, in the theme's own colours. */
export function liveTheme(cm) {
  const { EditorView } = cm.view;
  return EditorView.theme({
    '&': { height: '100%', fontSize: 'var(--doc-font-size, 15px)' },
    '.cm-scroller': { fontFamily: 'var(--font-body, var(--font-sans, system-ui, sans-serif))', lineHeight: '1.65' },
    '.cm-content': { padding: '18px 22px 40vh', maxWidth: '78ch' },
    '.cm-line': { padding: '0 2px' },
    '.cm-activeLine': { backgroundColor: 'transparent' },
    '.cm-md-h1': { fontSize: '1.75em', fontWeight: '700', lineHeight: '1.3', paddingTop: '0.4em' },
    '.cm-md-h2': { fontSize: '1.45em', fontWeight: '700', lineHeight: '1.3', paddingTop: '0.35em' },
    '.cm-md-h3': { fontSize: '1.2em', fontWeight: '650', paddingTop: '0.3em' },
    '.cm-md-h4, .cm-md-h5, .cm-md-h6': { fontSize: '1.05em', fontWeight: '650' },
    '.cm-md-strong': { fontWeight: '700' },
    '.cm-md-em': { fontStyle: 'italic' },
    '.cm-md-strike': { textDecoration: 'line-through' },
    '.cm-md-code': {
      fontFamily: 'var(--font-mono, ui-monospace, monospace)', fontSize: '0.9em',
      backgroundColor: 'var(--ctl-tint-2, var(--ctl-tint))', borderRadius: '4px', padding: '0 3px',
    },
    '.cm-md-link': { color: 'var(--link-fg, var(--ctl-accent))', textDecoration: 'underline' },
    '.cm-md-listmark': { color: 'var(--ctl-text-3)' },
    '.cm-md-quote': { borderLeft: '3px solid var(--ctl-edge)', paddingLeft: '12px', color: 'var(--ctl-text-2)' },
    '.cm-md-hr': { borderBottom: '1px solid var(--ctl-edge)', lineHeight: '0.8' },
    '.cm-md-codeblock': {
      fontFamily: 'var(--font-mono, ui-monospace, monospace)', fontSize: '0.9em',
      backgroundColor: 'var(--hl-bg, var(--code-bg, var(--ctl-tint)))',
    },
    '.cm-md-fence': { color: 'var(--ctl-text-3)' },
  });
}

/** Everything the Visual editor is made of, for a document of markdown. */
export function liveExtensions(cm, { onChange = null, onSelection = null, blocks = null, keys = [], extensions = [] } = {}) {
  const { EditorView, keymap, drawSelection, highlightActiveLine } = cm.view;
  const { EditorState } = cm.state;
  const c = cm.commands;
  const out = [
    // Lines are split on `\n` alone and joined with it, so whatever the text
    // holds (a stray `\r` included) comes back out exactly as it went in.
    EditorState.lineSeparator.of('\n'),
    docMarkdown(cm),
    c.history(),
    drawSelection(),
    highlightActiveLine(),
    EditorView.lineWrapping,
    // `B2480`: the document window's own shortcuts (bold, italic, link) come
    // first, so Ctrl+B in the Visual view does what it does in Source.
    keymap.of([...keys, ...c.defaultKeymap, ...c.historyKeymap, c.indentWithTab]),
    pantheonTheme(cm),
    liveTheme(cm),
    livePreview(cm, { blocks }),
    // `B2490`: what one place needs and the others don't (a note's
    // placeholder and its smaller size), last, so it can lean on the rest.
    ...extensions,
  ];
  if (onChange || onSelection) {
    out.push(EditorView.updateListener.of((u) => {
      if (u.docChanged && onChange && !u.transactions.some((t) => t.annotation(EXTERNAL_TAG(cm)))) {
        onChange(u.state.doc.toString(), u);
      }
      if ((u.selectionSet || u.docChanged) && onSelection) {
        const r = u.state.selection.main;
        onSelection(r.anchor, r.head);
      }
    }));
  }
  return out;
}

const _external = new WeakMap();
/** The mark on a change that came from the textarea, so it is not sent back. */
export function EXTERNAL_TAG(cm) {
  if (!_external.has(cm)) _external.set(cm, cm.state.Annotation.define());
  return _external.get(cm);
}

/**
 * The smallest change that turns `a` into `b`: one replaced stretch between
 * the longest shared start and end. An agent's edit to one paragraph then
 * moves the cursor only if it was inside that paragraph.
 */
export function minimalChange(a, b) {
  if (a === b) return null;
  let start = 0;
  const max = Math.min(a.length, b.length);
  while (start < max && a.charCodeAt(start) === b.charCodeAt(start)) start += 1;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a.charCodeAt(endA - 1) === b.charCodeAt(endB - 1)) { endA -= 1; endB -= 1; }
  // Never split a surrogate pair.
  if (start > 0 && /[\uD800-\uDBFF]/.test(a[start - 1])) start -= 1;
  return { from: start, to: endA + (endA < a.length && /[\uDC00-\uDFFF]/.test(a[endA]) ? 1 : 0),
    insert: b.slice(start, endB + (endA < a.length && /[\uDC00-\uDFFF]/.test(a[endA]) ? 1 : 0)) };
}

/**
 * The Visual editor, in `parent`. `text` is where it starts; `onChange(text)`
 * hears every edit the person makes (never one `setText` made); `extensions`
 * are added after the editor's own. Returns
 * `{view, getText, setText, load, select, focus, destroy}`.
 */
export function createMdLiveEditor(cm, parent, { text = '', onChange = null, onSelection = null, blocks = null, keys = [], extensions: extra = [] } = {}) {
  const { EditorView } = cm.view;
  const { EditorState } = cm.state;
  const extensions = liveExtensions(cm, { onChange, onSelection, blocks, keys, extensions: extra });
  const make = (doc) => EditorState.create({ doc, extensions });
  const view = new EditorView({ state: make(String(text ?? '')), parent });
  const tag = EXTERNAL_TAG(cm);
  return {
    view,
    getText: () => view.state.doc.toString(),
    /** Take the text from elsewhere, as one change that undo skips. */
    setText(next) {
      const ch = minimalChange(view.state.doc.toString(), String(next ?? ''));
      if (!ch) return false;
      view.dispatch({ changes: ch, annotations: [tag.of(true), cm.state.Transaction.addToHistory.of(false)] });
      return true;
    },
    /** Start over on another document: its text, an empty undo history. */
    load(next) { view.setState(make(String(next ?? ''))); },
    select(anchor, head = anchor) {
      const len = view.state.doc.length;
      const a = Math.max(0, Math.min(len, anchor | 0));
      const h = Math.max(0, Math.min(len, head | 0));
      view.dispatch({ selection: { anchor: a, head: h }, scrollIntoView: true });
    },
    /**
     * `B2480`. An edit made for the person (the toolbar's bold, a heading):
     * one change they can undo, heard by `onChange` like their typing, with
     * the selection left where `select` says.
     */
    replaceRange(from, to, insert, select = null) {
      const len = view.state.doc.length;
      const a = Math.max(0, Math.min(len, from | 0));
      const b = Math.max(a, Math.min(len, to | 0));
      const text = String(insert ?? '');
      const end = a + text.length;
      const sel = select ? { anchor: select.anchor, head: select.head ?? select.anchor } : { anchor: end };
      view.dispatch({ changes: { from: a, to: b, insert: text }, selection: sel, userEvent: 'input.format', scrollIntoView: true });
      return true;
    },
    focus() { view.focus(); },
    destroy() { view.destroy(); },
  };
}

/* ───────────── `B2480`: what is drawn as itself ─────────────
 *
 * Tables, diagrams, formulas, pictures and task boxes are drawn the way the
 * Preview draws them while the cursor is elsewhere, and turn back into their
 * text the moment the cursor (or a selection) reaches them. Nothing is
 * converted: a widget only covers the characters it stands for.
 *
 * What is found where (`blockPlan`) is pure and runs under node; how a kind
 * is drawn is `render(kind, text, el)`, handed in by the page, so the Visual
 * view draws with the same renderer as the Preview (`markdown.js`) without
 * this module importing it.
 */

// The Preview's own rule for `$…$` (`markdown.js` `mdToHtml`), so a formula
// the Visual view draws is a formula the Preview draws, and `$5 and $6` is not.
const INLINE_MATH = /(?<![$\d])\$(?!\$)(?=\S)([^$\n]+?)(?<=\S)\$(?!\$|\d)/g;
const IMAGE_LINE = /^\s*(?:!\[[^\]\n]*\]\([^)\n]+\)\s*)+$/;
const TABLE_DELIM = /^\s*\|?\s*:?-{1,}:?\s*(?:\|\s*:?-{1,}:?\s*)*\|?\s*$/;

/** Whether any selection range touches [from, to], ends included. */
function touched(state, from, to) {
  return state.selection.ranges.some((r) => r.from <= to && r.to >= from);
}

/**
 * Where the drawn things are. `blocks` cover whole lines
 * (`{kind, from, to, text}`, kind `table` | `math` | `mermaid` | `image`);
 * `inline` sit inside a line (`{kind, from, to, text}`, kind `math-inline`,
 * or `task` with `checked`). `open` says the cursor is on it, so it is shown
 * as text. Code is never read: a `$` or a `|` inside a code span or block is
 * code.
 */
export function blockPlan(cm, state) {
  const doc = state.doc;
  const tree = cm.language.ensureSyntaxTree(state, doc.length, 200) || cm.language.syntaxTree(state);
  const code = [];        // every code span and block: nothing in one is read
  const codeLines = [];   // fenced and indented blocks: their lines are code
  const blocks = [];
  const tasks = [];       // `[ ]` / `[x]` the parser found at a list item's start
  tree.iterate({
    enter(n) {
      if (n.name === 'TaskMarker') {
        const text = doc.sliceString(n.from, n.to);
        tasks.push({ kind: 'task', from: n.from, to: n.to, text, checked: text[1] !== ' ' });
        return false;
      }
      if (n.name === 'FencedCode') {
        const info = n.node.getChild('CodeInfo');
        const lang = info ? doc.sliceString(info.from, info.to).trim().toLowerCase() : '';
        const from = doc.lineAt(n.from).from;
        const to = doc.lineAt(n.to).to;
        if (lang === 'mermaid') blocks.push({ kind: 'mermaid', from, to, text: doc.sliceString(from, to) });
        code.push({ from, to });
        codeLines.push({ from, to });
        return false;
      }
      if (n.name === 'CodeBlock') {
        code.push({ from: n.from, to: n.to });
        codeLines.push({ from: doc.lineAt(n.from).from, to: doc.lineAt(n.to).to });
        return false;
      }
      if (n.name === 'InlineCode') { code.push({ from: n.from, to: n.to }); return false; }
      return true;
    },
  });
  const inCode = (a, b) => code.some((c) => a < c.to && b > c.from);
  const lineInCode = (line) => codeLines.some((c) => line.from >= c.from && line.from <= c.to);
  const taken = (a, b) => blocks.some((x) => a <= x.to && b >= x.from);

  for (let n = 1; n <= doc.lines; n += 1) {
    const line = doc.line(n);
    if (lineInCode(line) || taken(line.from, line.to)) continue;
    const t = line.text;
    // `$$` … `$$`, on one line or several.
    if (/^\s*\$\$/.test(t)) {
      const rest = t.replace(/^\s*\$\$/, '');
      if (/\$\$\s*$/.test(rest) && rest.replace(/\$\$\s*$/, '').trim()) {
        blocks.push({ kind: 'math', from: line.from, to: line.to, text: t });
        continue;
      }
      let end = 0;
      for (let k = n + 1; k <= doc.lines && k - n < 400; k += 1) {
        if (/\$\$\s*$/.test(doc.line(k).text)) { end = k; break; }
      }
      if (end) {
        const last = doc.line(end);
        blocks.push({ kind: 'math', from: line.from, to: last.to, text: doc.sliceString(line.from, last.to) });
        n = end;
      }
      continue;
    }
    // A pipe table: a header, the `---` row under it, and every row after.
    // Found on the text, by the Preview's own rule, not by the parser's
    // Table node: GitHub splits a cell at a `|` inside backticks and the
    // Preview does not, so the parser would leave as text a table the
    // Preview draws (`B2489`).
    if (t.includes('|') && n < doc.lines) {
      const delim = doc.line(n + 1);
      if (delim.text.includes('-') && TABLE_DELIM.test(delim.text) && (t.trim().startsWith('|') || delim.text.includes('|'))) {
        let end = n + 1;
        while (end < doc.lines) {
          const next = doc.line(end + 1);
          if (!next.text.trim() || !next.text.includes('|') || lineInCode(next)) break;
          end += 1;
        }
        const last = doc.line(end);
        blocks.push({ kind: 'table', from: line.from, to: last.to, text: doc.sliceString(line.from, last.to) });
        n = end;
        continue;
      }
    }
    if (IMAGE_LINE.test(t)) blocks.push({ kind: 'image', from: line.from, to: line.to, text: t });
  }

  const inline = tasks.filter((t) => !taken(t.from, t.to));
  for (let n = 1; n <= doc.lines; n += 1) {
    const line = doc.line(n);
    if (taken(line.from, line.to) || lineInCode(line)) continue;
    if (!line.text.includes('$')) continue;
    INLINE_MATH.lastIndex = 0;
    let m;
    while ((m = INLINE_MATH.exec(line.text))) {
      const from = line.from + m.index;
      const to = from + m[0].length;
      if (inCode(from, to)) continue;
      inline.push({ kind: 'math-inline', from, to, text: m[1] });
    }
  }

  const activeLine = new Set();
  for (const r of state.selection.ranges) {
    const a = doc.lineAt(r.from).number;
    const b = doc.lineAt(r.to).number;
    for (let k = a; k <= b && k - a < 5000; k += 1) activeLine.add(k);
  }
  for (const b of blocks) b.open = touched(state, b.from, b.to);
  for (const i of inline) {
    i.open = i.kind === 'task'
      ? state.selection.ranges.some((r) => r.from > i.from && r.from < i.to)
      : activeLine.has(doc.lineAt(i.from).number);
  }
  blocks.sort((x, y) => x.from - y.from);
  inline.sort((x, y) => x.from - y.from);
  return { blocks, inline };
}

const _widgetKinds = new WeakMap();
function widgetKinds(cm) {
  if (_widgetKinds.has(cm)) return _widgetKinds.get(cm);
  const { WidgetType } = cm.view;

  /** A table, a diagram, a formula or a picture, drawn by the page. */
  class Drawn extends WidgetType {
    constructor(kind, text, render) { super(); this.kind = kind; this.text = text; this.render = render; }
    eq(o) { return o.kind === this.kind && o.text === this.text; }
    toDOM(view) {
      const inline = this.kind === 'math-inline';
      const el = view.dom.ownerDocument.createElement(inline ? 'span' : 'div');
      el.className = `cm-md-drawn cm-md-drawn-${this.kind}`;
      el.setAttribute('contenteditable', 'false');
      el.title = inline ? 'Formula: click to edit' : 'Click to edit';
      el.textContent = this.text;
      try {
        const r = this.render && this.render(this.kind, this.text, el);
        if (r && typeof r.catch === 'function') r.catch(() => { el.textContent = this.text; });
      } catch (_) { el.textContent = this.text; }
      // A click opens the text it stands for: the cursor goes to its start.
      el.addEventListener('mousedown', (e) => {
        if (e.button !== 0) return;
        if (e.target && e.target.closest && e.target.closest('a[href]') && (e.ctrlKey || e.metaKey)) return;
        e.preventDefault();
        const pos = view.posAtDOM(el);
        view.dispatch({ selection: { anchor: pos }, scrollIntoView: true });
        view.focus();
      });
      return el;
    }
    ignoreEvent() { return true; }
    get estimatedHeight() { return this.kind === 'math-inline' ? -1 : 48; }
  }

  /** `- [ ]` as a box; ticking it writes the `x` (or the space) back. */
  class Box extends WidgetType {
    constructor(checked) { super(); this.checked = checked; }
    eq(o) { return o.checked === this.checked; }
    toDOM(view) {
      const box = view.dom.ownerDocument.createElement('input');
      box.type = 'checkbox';
      box.className = 'cm-md-task';
      box.checked = this.checked;
      box.setAttribute('aria-label', this.checked ? 'Done: untick' : 'To do: tick');
      box.addEventListener('mousedown', (e) => {
        e.preventDefault();
        const pos = view.posAtDOM(box);
        toggleTask(view, pos);
      });
      return box;
    }
    ignoreEvent() { return true; }
  }
  const kinds = { Drawn, Box };
  _widgetKinds.set(cm, kinds);
  return kinds;
}

/**
 * Tick or untick the task box that starts at `pos` (its `[`): one character,
 * the one inside the brackets. Answers whether it changed anything.
 */
export function toggleTask(view, pos) {
  const doc = view.state.doc;
  if (pos < 0 || pos + 3 > doc.length) return false;
  const inner = doc.sliceString(pos + 1, pos + 2);
  if (doc.sliceString(pos, pos + 1) !== '[' || doc.sliceString(pos + 2, pos + 3) !== ']' || !/^[ xX]$/.test(inner)) return false;
  view.dispatch({ changes: { from: pos + 1, to: pos + 2, insert: inner === ' ' ? 'x' : ' ' }, userEvent: 'input.task' });
  return true;
}

/**
 * The `blocks` hook `livePreview` takes: everything `blockPlan` found that the
 * cursor is not on, as widgets. Keep the function it returns: `livePreview`
 * builds one field per hook.
 */
export function liveBlocks(render) {
  return (cm, state) => {
    const { Decoration } = cm.view;
    const { Drawn, Box } = widgetKinds(cm);
    const plan = blockPlan(cm, state);
    const decorations = [];
    const skip = [];
    const inline = [];
    for (const b of plan.blocks) {
      skip.push({ from: b.from, to: b.to });
      if (b.open) continue;
      decorations.push(Decoration.replace({ widget: new Drawn(b.kind, b.text, render), block: true }).range(b.from, b.to));
    }
    for (const i of plan.inline) {
      if (i.open) continue;
      inline.push({ from: i.from, to: i.to });
      const widget = i.kind === 'task' ? new Box(i.checked) : new Drawn('math-inline', i.text, render);
      decorations.push(Decoration.replace({ widget }).range(i.from, i.to));
    }
    return { decorations, skip, inline };
  };
}

/* ───────────── the textarea, kept the same ───────────── */

/**
 * Keep `textarea` and the Visual editor `live` the same while `isOn()`:
 *   * an edit in the editor is written to the textarea and announced with
 *     the textarea's own `input` event, so save, autosave, the title and the
 *     line count run exactly as they do for typing;
 *   * anything that writes the textarea (switching documents, the agent's
 *     edits, the toolbar) is taken into the editor;
 *   * the toolbar reads and sets the textarea's selection, so the editor's
 *     selection is copied there, and `setSelectionRange` and `focus` on the
 *     textarea reach the editor.
 * `proto` is where the textarea's own `value` lives (HTMLTextAreaElement's
 * prototype in a page). Returns `{ fromEditor(text), selectionFromEditor(a, h), unhook() }`.
 */
export function mirrorTextarea(textarea, live, { isOn = () => true, proto = Object.getPrototypeOf(textarea) } = {}) {
  let p = proto;
  let desc = null;
  while (p && !(desc = Object.getOwnPropertyDescriptor(p, 'value'))) p = Object.getPrototypeOf(p);
  if (!desc || !desc.set) throw new Error('textarea has no value to mirror');
  const nativeGet = () => desc.get.call(textarea);
  const nativeSet = (v) => desc.set.call(textarea, v);
  const nativeSelect = textarea.setSelectionRange;
  const nativeFocus = textarea.focus;
  let writing = false;

  Object.defineProperty(textarea, 'value', {
    configurable: true,
    enumerable: true,
    get: nativeGet,
    set(v) {
      nativeSet(v);
      if (!writing && isOn()) live.setText(nativeGet());
    },
  });
  // `B2480`. The toolbar also sets `selectionStart` and `selectionEnd` one
  // at a time (`ta.selectionStart = a; ta.selectionEnd = b`), which reached
  // only the hidden textarea: bold in the Visual view left the cursor where
  // it was. Each setter now carries the textarea's whole selection across.
  const selProps = [];
  for (const name of ['selectionStart', 'selectionEnd']) {
    let q = proto;
    let d = null;
    while (q && !(d = Object.getOwnPropertyDescriptor(q, name))) q = Object.getPrototypeOf(q);
    if (!d || !d.set || !d.get) continue;
    selProps.push(name);
    Object.defineProperty(textarea, name, {
      configurable: true,
      enumerable: true,
      get() { return d.get.call(textarea); },
      set(v) {
        d.set.call(textarea, v);
        if (!writing && isOn()) live.select(textarea.selectionStart, textarea.selectionEnd);
      },
    });
  }
  textarea.setSelectionRange = function setSelectionRange(a, b, dir) {
    const r = nativeSelect.call(this, a, b, dir);
    if (!writing && isOn()) live.select(a, b);
    return r;
  };
  textarea.focus = function focus(opts) {
    if (isOn()) { live.focus(); return undefined; }
    return nativeFocus.call(this, opts);
  };

  return {
    fromEditor(text) {
      writing = true;
      try {
        nativeSet(text);
      } finally {
        writing = false;
      }
      const Ev = textarea.ownerDocument?.defaultView?.Event || globalThis.Event;
      if (Ev) textarea.dispatchEvent(new Ev('input', { bubbles: true }));
    },
    selectionFromEditor(anchor, head) {
      writing = true;
      try {
        nativeSelect.call(textarea, Math.min(anchor, head), Math.max(anchor, head), anchor > head ? 'backward' : 'forward');
      } catch (_) { /* a hidden textarea may refuse; the toolbar then reads the last one */ } finally {
        writing = false;
      }
    },
    unhook() {
      for (const name of selProps) delete textarea[name];
      delete textarea.value;
      delete textarea.setSelectionRange;
      delete textarea.focus;
    },
  };
}

export default { activeLines, markupPlan, blockPlan, liveBlocks, toggleTask, livePreview, liveTheme, liveExtensions, minimalChange, createMdLiveEditor, mirrorTextarea, loadCM };
