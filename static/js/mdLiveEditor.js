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

// Inline spans, by node, and the class their text is shown with.
const SPAN_CLASS = {
  StrongEmphasis: 'cm-md-strong',
  Emphasis: 'cm-md-em',
  InlineCode: 'cm-md-code',
  Link: 'cm-md-link',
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
      if (name === 'EmphasisMark' || name === 'CodeMark') {
        if (node.node.parent && ['FencedCode', 'CodeBlock'].includes(node.node.parent.name)) return false;
        if (!isActive(from, to)) hide.push({ from, to });
        return false;
      }
      return true;
    },
  });

  // `~~struck~~` is GitHub's, not CommonMark's, so the parser has no node
  // for it: found on the text of each paragraph line, outside code.
  const codeRanges = [];
  tree.iterate({
    enter(n) {
      if (['InlineCode', 'FencedCode', 'CodeBlock'].includes(n.name)) { codeRanges.push({ from: n.from, to: n.to }); return false; }
      return true;
    },
  });
  const inCode = (a, b) => codeRanges.some((c) => a < c.to && b > c.from);
  const strike = /~~(?=\S)([^~\n]*?\S)~~/g;
  for (let n = 1; n <= doc.lines; n += 1) {
    const line = doc.line(n);
    if (!line.text.includes('~~')) continue;
    strike.lastIndex = 0;
    let m;
    while ((m = strike.exec(line.text))) {
      const from = line.from + m.index;
      const to = from + m[0].length;
      if (inCode(from, to) || skipped(from, to)) continue;
      spans.push({ from, to, cls: 'cm-md-strike' });
      if (!active.has(n)) {
        hide.push({ from, to: from + 2 });
        hide.push({ from: to - 2, to });
      }
    }
  }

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
    const decos = [...extra.decorations];
    for (const h of plan.hide) decos.push(Decoration.replace({}).range(h.from, h.to));
    for (const s of plan.spans) if (s.to > s.from) decos.push(Decoration.mark({ class: s.cls }).range(s.from, s.to));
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
export function liveExtensions(cm, { onChange = null, onSelection = null, blocks = null } = {}) {
  const { EditorView, keymap, drawSelection, highlightActiveLine } = cm.view;
  const { EditorState } = cm.state;
  const c = cm.commands;
  const out = [
    // Lines are split on `\n` alone and joined with it, so whatever the text
    // holds (a stray `\r` included) comes back out exactly as it went in.
    EditorState.lineSeparator.of('\n'),
    cm.markdown(),
    c.history(),
    drawSelection(),
    highlightActiveLine(),
    EditorView.lineWrapping,
    keymap.of([...c.defaultKeymap, ...c.historyKeymap, c.indentWithTab]),
    pantheonTheme(cm),
    liveTheme(cm),
    livePreview(cm, { blocks }),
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
 * hears every edit the person makes (never one `setText` made). Returns
 * `{view, getText, setText, load, select, focus, destroy}`.
 */
export function createMdLiveEditor(cm, parent, { text = '', onChange = null, onSelection = null, blocks = null } = {}) {
  const { EditorView } = cm.view;
  const { EditorState } = cm.state;
  const extensions = liveExtensions(cm, { onChange, onSelection, blocks });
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
    focus() { view.focus(); },
    destroy() { view.destroy(); },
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
      delete textarea.value;
      delete textarea.setSelectionRange;
      delete textarea.focus;
    },
  };
}

export default { activeLines, markupPlan, livePreview, liveTheme, liveExtensions, minimalChange, createMdLiveEditor, mirrorTextarea, loadCM };
