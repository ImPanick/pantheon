// SPDX-License-Identifier: AGPL-3.0-or-later
//
// codeEditor.js — the Code surface's editor: CodeMirror 6, set up the way the
// person's settings say, coloured by the theme they chose (`code-ide` P2).
//
// The editor itself is `static/lib/codemirror/codemirror.min.js`, built from
// `scripts/codemirror/` and loaded the first time the Code window opens, so a
// person who never opens it never downloads it. Everything here takes the
// loaded module (`cm`) as an argument and touches no page: the window
// (`codeWindow.js`) owns the DOM, and the tests drive this file under node
// against the real bundle.
//
// Colours come from the theme's own variables, never from a palette of the
// editor's: `--hl-*` (the same ones every code block in the app uses), `--fg`,
// `--select-bg` and the control tokens. A theme switch recolours an open
// editor without a rebuild, because the rules name the variables, not values.
//
// Apollo points at code through `markField`: a range (by line and column, as
// a person or a model says it) becomes a mark that follows the text as it is
// edited and goes when Apollo, or the person, clears it.

import * as FL from './codeFeel.js';

export const CM_URL = '/static/lib/codemirror/codemirror.min.js';
let _loading = null;

/** The CodeMirror bundle, loaded once. */
export function loadCM() {
  if (!_loading) {
    _loading = import(CM_URL).catch((e) => { _loading = null; throw e; });
  }
  return _loading;
}

/* ───────────── languages ───────────── */

// By extension (lower case) or, for files known by name, the whole name.
// `lezer` languages parse properly (folding, sticky scroll, indent); `legacy`
// ones are the old stream modes, which colour and nothing more.
const LEZER = [
  [['js', 'mjs', 'cjs', 'jsx'], 'JavaScript', (cm) => cm.javascript({ jsx: true })],
  [['ts', 'mts', 'cts'], 'TypeScript', (cm) => cm.javascript({ typescript: true })],
  [['tsx'], 'TypeScript JSX', (cm) => cm.javascript({ typescript: true, jsx: true })],
  [['py', 'pyw', 'pyi'], 'Python', (cm) => cm.python()],
  [['html', 'htm', 'xhtml'], 'HTML', (cm) => cm.html()],
  // `code-ide` P33: languages that parse, not just colour. Vue and Svelte
  // read their own syntax (directives, blocks, `{{ }}`, a component's
  // `<Card />` closing itself); Angular's templates are found by name below.
  [['vue'], 'Vue', (cm) => cm.vue()],
  [['svelte'], 'Svelte', (cm) => cm.svelte()],
  [['cshtml', 'razor'], 'Razor', (cm) => cm.html()],
  [['css'], 'CSS', (cm) => cm.css()],
  [['scss'], 'SCSS', (cm) => cm.sass()],
  [['sass'], 'Sass', (cm) => cm.sass({ indented: true })],
  [['less'], 'Less', (cm) => cm.less()],
  [['j2', 'jinja', 'jinja2'], 'Jinja', (cm) => cm.jinja()],
  [['liquid'], 'Liquid', (cm) => cm.liquid()],
  [['json', 'jsonc', 'json5', 'webmanifest', 'ipynb'], 'JSON', (cm) => cm.json()],
  [['md', 'markdown', 'mdx'], 'Markdown', (cm) => cm.markdown()],
  [['rs'], 'Rust', (cm) => cm.rust()],
  [['c', 'h', 'cc', 'cpp', 'cxx', 'hpp', 'hh', 'hxx', 'ino'], 'C/C++', (cm) => cm.cpp()],
  [['java'], 'Java', (cm) => cm.java()],
  [['go'], 'Go', (cm) => cm.go()],
  [['php'], 'PHP', (cm) => cm.php()],
  [['sql'], 'SQL', (cm) => cm.sql()],
  [['xml', 'svg', 'xsd', 'xsl', 'plist', 'csproj', 'fsproj', 'vbproj', 'props', 'targets', 'resx'], 'XML', (cm) => cm.xml()],
  [['xaml', 'axaml'], 'XAML', (cm) => cm.xml()],
  [['yaml', 'yml'], 'YAML', (cm) => cm.yaml()],
];
const LEGACY = [
  [['sh', 'bash', 'zsh', 'ksh', 'env'], 'Shell', 'shell'],
  [['toml'], 'TOML', 'toml'],
  [['rb', 'rake', 'gemspec'], 'Ruby', 'ruby'],
  [['lua'], 'Lua', 'lua'],
  [['swift'], 'Swift', 'swift'],
  [['kt', 'kts'], 'Kotlin', 'kotlin'],
  // `code-ide` P33: C# keeps the stream mode, which colours it correctly. The
  // one MIT Lezer grammar for C# (Replit's) fails on about one line in four of
  // ordinary C# (fields of a built-in type, properties, records), so it is not
  // used; every brace language here folds by its braces instead (`braceFold`).
  [['cs', 'csx'], 'C#', 'csharp'],
  [['fs', 'fsi', 'fsx'], 'F#', 'fSharp'],
  [['vb'], 'Visual Basic', 'vb'],
  [['scala', 'sc'], 'Scala', 'scala'],
  [['dart'], 'Dart', 'dart'],
  [['ps1', 'psm1', 'psd1'], 'PowerShell', 'powerShell'],
  [['diff', 'patch'], 'Diff', 'diff'],
  [['ini', 'cfg', 'conf', 'properties'], 'Properties', 'properties'],
  [['pl', 'pm'], 'Perl', 'perl'],
  [['r'], 'R', 'r'],
  [['proto'], 'Protocol Buffers', 'protobuf'],
  [['groovy', 'gradle'], 'Groovy', 'groovy'],
];
const BY_NAME = {
  dockerfile: ['Dockerfile', 'dockerFile'],
  containerfile: ['Dockerfile', 'dockerFile'],
  'cmakelists.txt': ['CMake', 'cmake'],
  'nginx.conf': ['Nginx', 'nginx'],
  '.bashrc': ['Shell', 'shell'],
  '.profile': ['Shell', 'shell'],
  '.zshrc': ['Shell', 'shell'],
  jenkinsfile: ['Groovy', 'groovy'],
};

function _base(path) {
  const s = String(path || '');
  return s.slice(s.lastIndexOf('/') + 1);
}

/** `{ name, extension }` for a file, or `{ name: 'Plain text', extension: [] }`. */
export function languageFor(cm, path) {
  const base = _base(path).toLowerCase();
  const named = BY_NAME[base] || (base.startsWith('dockerfile.') ? BY_NAME.dockerfile : null);
  if (named) return _legacy(cm, named[0], named[1]);
  // `code-ide` P33: an Angular component's template, by Angular's own naming.
  if (/\.component\.html$/.test(base) && cm.angular) return { name: 'Angular', extension: cm.angular() };
  const dot = base.lastIndexOf('.');
  const ext = dot > 0 ? base.slice(dot + 1) : '';
  if (base === '.env' || base.startsWith('.env.')) return _legacy(cm, 'Shell', 'shell');
  for (const [exts, name, make] of LEZER) {
    if (exts.includes(ext)) return { name, extension: make(cm) };
  }
  for (const [exts, name, mode] of LEGACY) {
    if (exts.includes(ext)) return _legacy(cm, name, mode);
  }
  return { name: 'Plain text', extension: [] };
}

function _legacy(cm, name, mode) {
  const spec = cm.legacy[mode];
  if (!spec) return { name: 'Plain text', extension: [] };
  return { name, extension: [cm.language.StreamLanguage.define(spec), braceFold(cm)] };
}

/**
 * `code-ide` P33: folding for a language read by a stream mode (C#, Kotlin,
 * Swift, Dart, Scala, Groovy...), which has no tree to fold by. A line whose
 * last `{` is code, not a string or comment, folds to its matching `}` when
 * that is on a later line.
 */
export function braceFold(cm) {
  const L = cm.language;
  return L.foldService.of((state, from, to) => {
    const text = state.doc.sliceString(from, to);
    for (let i = text.lastIndexOf('{'); i >= 0; i = text.lastIndexOf('{', i - 1)) {
      const at = from + i;
      const tok = L.syntaxTree(state).resolveInner(at + 1, -1);
      if (/comment|string/i.test(tok.type.name)) continue;
      const m = L.matchBrackets(state, at, 1);
      if (!m || !m.matched || !m.end) return null;
      if (state.doc.lineAt(m.end.from).number <= state.doc.lineAt(at).number) return null;
      return { from: at + 1, to: m.end.from };
    }
    return null;
  });
}

/** Every language the editor names, for the status bar's picker. */
export function languageNames() {
  return [...new Set([...LEZER.map((l) => l[1]), ...LEGACY.map((l) => l[1]), 'Angular',
    ...Object.values(BY_NAME).map((v) => v[0])])].sort((a, b) => a.localeCompare(b));
}

/** The language a person picks by name (the status bar's picker), or plain
 *  text for a name the editor doesn't know. */
export function languageNamed(cm, name) {
  if (name === 'Angular' && cm.angular) return { name, extension: cm.angular() };
  for (const [, n, make] of LEZER) if (n === name) return { name, extension: make(cm) };
  for (const [, n, mode] of LEGACY) if (n === name) return _legacy(cm, n, mode);
  for (const [n, mode] of Object.values(BY_NAME)) if (n === name) return _legacy(cm, n, mode);
  return { name: 'Plain text', extension: [] };
}

/* ───────────── the theme ───────────── */

const _themeCache = new WeakMap();

/** The editor's look and its syntax colours, from the theme's variables. */
export function pantheonTheme(cm) {
  if (_themeCache.has(cm)) return _themeCache.get(cm);
  const { EditorView } = cm.view;
  const t = cm.highlight.tags;
  const look = EditorView.theme({
    '&': {
      color: 'var(--hl-fg, var(--fg))',
      backgroundColor: 'var(--hl-bg, var(--code-bg, var(--panel)))',
      height: '100%',
    },
    // `B2337`: the person's font, set on the editor by its `font` setting.
    '.cm-scroller': { fontFamily: 'var(--cde-font, var(--font-mono, ui-monospace, monospace))', lineHeight: '1.5' },
    '.cm-content': { caretColor: 'var(--ctl-accent)' },
    '.cm-cursor, .cm-dropCursor': { borderLeftColor: 'var(--ctl-accent)', borderLeftWidth: '2px' },
    '&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground, .cm-content ::selection':
      { backgroundColor: 'var(--select-bg, var(--ctl-tint-2))' },
    '.cm-activeLine': { backgroundColor: 'var(--ctl-tint)' },
    '.cm-gutters': {
      backgroundColor: 'var(--hl-bg, var(--code-bg, var(--panel)))',
      color: 'var(--ctl-text-3)',
      borderRight: '1px solid var(--ctl-edge)',
    },
    '.cm-activeLineGutter': { backgroundColor: 'var(--ctl-tint)', color: 'var(--ctl-text)' },
    '.cm-foldPlaceholder': { backgroundColor: 'var(--ctl-tint-2)', border: 'none', color: 'var(--ctl-text-2)' },
    '&.cm-focused .cm-matchingBracket': { backgroundColor: 'var(--ctl-tint-2)', outline: '1px solid var(--ctl-edge)' },
    '&.cm-focused .cm-nonmatchingBracket': { backgroundColor: 'color-mix(in oklab, var(--color-error) 30%, transparent)' },
    '.cm-searchMatch': { backgroundColor: 'color-mix(in oklab, var(--color-warning) 28%, transparent)' },
    '.cm-searchMatch.cm-searchMatch-selected': { backgroundColor: 'color-mix(in oklab, var(--color-warning) 50%, transparent)' },
    '.cm-selectionMatch': { backgroundColor: 'var(--ctl-tint-2)' },
    '.cm-panels': { backgroundColor: 'var(--panel)', color: 'var(--fg)' },
    '.cm-panels.cm-panels-top': { borderBottom: '1px solid var(--ctl-edge)' },
    '.cm-panels.cm-panels-bottom': { borderTop: '1px solid var(--ctl-edge)' },
    '.cm-tooltip': { backgroundColor: 'var(--panel)', color: 'var(--fg)', border: '1px solid var(--ctl-edge)' },
    '.cm-tooltip-autocomplete > ul > li[aria-selected]': { backgroundColor: 'var(--ctl-accent)', color: 'var(--ctl-on-accent)' },
    '.cm-trailingSpace': { backgroundColor: 'color-mix(in oklab, var(--color-error) 22%, transparent)' },
    '.cm-highlightSpace': { backgroundImage: 'radial-gradient(circle at 50% 55%, var(--ctl-text-3) 9%, transparent 11%)' },
    '.cm-highlightTab': { backgroundImage: 'none', borderBottom: '1px dotted var(--ctl-text-3)' },
  });
  const colours = cm.language.HighlightStyle.define([
    { tag: [t.keyword, t.controlKeyword, t.moduleKeyword, t.operatorKeyword, t.definitionKeyword, t.modifier],
      color: 'var(--hl-keyword)' },
    { tag: [t.string, t.special(t.string), t.regexp, t.character, t.attributeValue], color: 'var(--hl-string)' },
    { tag: [t.comment, t.lineComment, t.blockComment, t.docComment, t.meta], color: 'var(--hl-comment)', fontStyle: 'italic' },
    { tag: [t.function(t.variableName), t.function(t.propertyName), t.macroName], color: 'var(--hl-function)' },
    { tag: [t.number, t.integer, t.float, t.bool, t.null, t.atom, t.unit], color: 'var(--hl-number)' },
    { tag: [t.typeName, t.className, t.namespace, t.standard(t.variableName), t.self, t.tagName,
      t.special(t.variableName)], color: 'var(--hl-builtin)' },
    { tag: [t.variableName, t.propertyName, t.attributeName, t.labelName], color: 'var(--hl-variable)' },
    { tag: [t.definition(t.variableName), t.local(t.variableName)], color: 'var(--hl-params)' },
    { tag: [t.operator, t.punctuation, t.bracket, t.separator], color: 'var(--hl-fg, var(--fg))' },
    { tag: t.heading, color: 'var(--hl-keyword)', fontWeight: '700' },
    { tag: [t.link, t.url], color: 'var(--link-fg, var(--hl-function))', textDecoration: 'underline' },
    { tag: t.emphasis, fontStyle: 'italic' },
    { tag: t.strong, fontWeight: '700' },
    { tag: t.strikethrough, textDecoration: 'line-through' },
    { tag: t.inserted, color: 'var(--ctl-ok)' },
    { tag: t.deleted, color: 'var(--color-error)' },
    { tag: t.invalid, color: 'var(--color-error)' },
  ]);
  const out = [look, cm.language.syntaxHighlighting(colours)];
  _themeCache.set(cm, out);
  return out;
}

/* ───────────── Apollo's marks ───────────── */

/**
 * `{from, to}` offsets for ranges as people and models give them: a line
 * (1-based), optionally a column (1-based) and an end line and column. A
 * range with no column is the whole line. Out-of-range numbers are clamped
 * to the document, so a stale line number marks the nearest real text rather
 * than throwing. `{from, to}` passes through, clamped.
 */
export function rangesToOffsets(doc, ranges) {
  const out = [];
  const n = doc.lines;
  const clampLine = (v) => Math.min(Math.max(1, Math.floor(Number(v) || 1)), n);
  for (const r of Array.isArray(ranges) ? ranges : []) {
    if (!r || typeof r !== 'object') continue;
    if (Number.isFinite(r.from)) {
      const a = Math.min(Math.max(0, Math.floor(r.from)), doc.length);
      const b = Math.min(Math.max(0, Math.floor(Number.isFinite(r.to) ? r.to : r.from)), doc.length);
      out.push({ from: Math.min(a, b), to: Math.max(a, b) });
      continue;
    }
    if (r.line === undefined) continue;
    const a = doc.line(clampLine(r.line));
    const b = doc.line(clampLine(r.endLine !== undefined ? r.endLine : r.line));
    const hasCol = r.col !== undefined;
    const from = hasCol ? Math.min(a.from + Math.max(0, Math.floor(Number(r.col) || 1) - 1), a.to) : a.from;
    let to;
    if (r.endCol !== undefined) to = Math.min(b.from + Math.max(0, Math.floor(Number(r.endCol) || 1) - 1), b.to);
    else to = hasCol && r.endLine === undefined ? a.to : b.to;
    out.push(from <= to ? { from, to } : { from: to, to: from });
  }
  out.sort((x, y) => x.from - y.from || x.to - y.to);
  return out;
}

const _markCache = new WeakMap();

/**
 * The marks Apollo (or a search result) puts on the text. `add` takes
 * `{id, ranges: [{from, to}], note?}`; `clear` takes an id, or null for all.
 * Each range gets a mark on its text and a band on its lines.
 */
export function markField(cm) {
  if (_markCache.has(cm)) return _markCache.get(cm);
  const { StateField, StateEffect } = cm.state;
  const { Decoration, EditorView } = cm.view;
  const add = StateEffect.define({
    map: (v, ch) => ({ ...v, ranges: v.ranges.map((r) => ({ from: ch.mapPos(r.from, 1), to: ch.mapPos(r.to, -1) })) }),
  });
  const clear = StateEffect.define();
  const build = (marks, doc) => {
    const decos = [];
    for (const m of marks) {
      for (const r of m.ranges) {
        const from = Math.min(r.from, doc.length);
        const to = Math.min(Math.max(r.to, from), doc.length);
        const attrs = m.note ? { title: m.note } : undefined;
        if (to > from) {
          decos.push(Decoration.mark({ class: 'cde-mark', attributes: { 'data-mark': m.id, ...(attrs || {}) } }).range(from, to));
        }
        const first = doc.lineAt(from).number;
        const last = doc.lineAt(to).number;
        for (let l = first; l <= last && l - first < 2000; l += 1) {
          decos.push(Decoration.line({ class: 'cde-mark-line', attributes: { 'data-mark': m.id } }).range(doc.line(l).from));
        }
      }
    }
    return Decoration.set(decos, true);
  };
  const field = StateField.define({
    create: () => ({ marks: [], decos: Decoration.none }),
    update(value, tr) {
      let marks = value.marks;
      let changed = false;
      if (tr.docChanged && marks.length) {
        marks = marks.map((m) => ({
          ...m,
          ranges: m.ranges.map((r) => ({ from: tr.changes.mapPos(r.from, 1), to: tr.changes.mapPos(r.to, -1) }))
            .map((r) => (r.to < r.from ? { from: r.from, to: r.from } : r)),
        }));
        changed = true;
      }
      for (const e of tr.effects) {
        if (e.is(add)) {
          marks = [...marks.filter((m) => m.id !== e.value.id), e.value];
          changed = true;
        } else if (e.is(clear)) {
          marks = e.value == null ? [] : marks.filter((m) => m.id !== e.value);
          changed = true;
        }
      }
      if (!changed) return value;
      return { marks, decos: build(marks, tr.state.doc) };
    },
    provide: (f) => EditorView.decorations.from(f, (v) => v.decos),
  });
  const out = { field, add, clear };
  _markCache.set(cm, out);
  return out;
}

/* ───────────── git: the gutter and blame (`code-ide` P5) ───────────── */

const _gitCache = new WeakMap();

/**
 * The change gutter: each line the buffer has added, changed or removed
 * against the file's base (the index, as `/api/code/git/base` reads it),
 * worked out in the browser with `@codemirror/merge`'s `Chunk` and kept up to
 * date on every keystroke, so it shows unsaved edits too. `setBase` takes the
 * base text, or null for a file git does not track (no marks). Pressing a mark
 * puts that change back as the base has it — an edit like any other, undone
 * with Ctrl+Z. `setBlame` takes `{lines, commits}` (`/api/code/git/blame`),
 * or null; the current line then says who last changed it, until an edit.
 */
export function gitField(cm) {
  if (_gitCache.has(cm)) return _gitCache.get(cm);
  const { StateField, StateEffect, RangeSetBuilder, Text } = cm.state;
  const { GutterMarker, gutter, Decoration, WidgetType, EditorView } = cm.view;
  const setBase = StateEffect.define();
  const setBlame = StateEffect.define();
  const WORDS = { added: 'Added since the last commit', modified: 'Changed', deleted: 'Lines removed here' };
  class Mark extends GutterMarker {
    constructor(kind) { super(); this.kind = kind; }
    eq(o) { return o.kind === this.kind; }
    toDOM() {
      const d = document.createElement('div');
      d.className = `cde-git-mark cde-git-${this.kind}`;
      d.title = `${WORDS[this.kind]}. Press to put it back as it was.`;
      return d;
    }
  }
  const MARKS = { added: new Mark('added'), modified: new Mark('modified'), deleted: new Mark('deleted') };
  const marksFor = (chunks, doc) => {
    const b = new RangeSetBuilder();
    let last = 0;
    for (const c of chunks) {
      const from = Math.min(c.fromB, doc.length);
      if (c.fromB >= c.toB) {   // lines removed: one mark where they were
        const line = doc.lineAt(from);
        if (line.number > last) { b.add(line.from, line.from, MARKS.deleted); last = line.number; }
        continue;
      }
      // A chunk runs whole lines; `toB` is past the last one's line break.
      const kind = c.fromA === c.toA ? 'added' : 'modified';
      const first = doc.lineAt(from).number;
      const end = doc.lineAt(Math.max(from, Math.min(c.toB - 1, doc.length))).number;
      for (let n = Math.max(first, last + 1); n <= end; n += 1) {
        const at = doc.line(n).from;
        b.add(at, at, MARKS[kind]);
      }
      last = Math.max(last, end);
    }
    return b.finish();
  };
  const field = StateField.define({
    create: () => ({ base: null, chunks: [], marks: cm.state.RangeSet.empty }),
    update(v, tr) {
      let next = v;
      for (const e of tr.effects) {
        if (!e.is(setBase)) continue;
        const base = typeof e.value === 'string' ? Text.of(e.value.split(/\r\n|\r|\n/)) : null;
        const chunks = base ? cm.merge.Chunk.build(base, tr.state.doc) : [];
        next = { base, chunks, marks: marksFor(chunks, tr.state.doc) };
      }
      if (next === v && tr.docChanged && v.base) {
        const chunks = cm.merge.Chunk.updateB(v.chunks, v.base, tr.state.doc, tr.changes);
        next = { base: v.base, chunks, marks: marksFor(chunks, tr.state.doc) };
      }
      return next;
    },
  });
  const revert = (view, pos) => {
    const v = view.state.field(field, false);
    if (!v || !v.base) return false;
    const doc = view.state.doc;
    const line = doc.lineAt(pos);
    const c = v.chunks.find((k) => (k.fromB === k.toB ? doc.lineAt(Math.min(k.fromB, doc.length)).number === line.number
      : k.fromB <= line.to && Math.min(k.toB, doc.length + 1) > line.from));
    if (!c) return false;
    // As `@codemirror/merge`'s own `rejectChunk` puts a chunk back.
    let insert = v.base.sliceString(c.fromA, Math.max(c.fromA, c.toA - 1));
    if (c.fromA !== c.toA && c.toB <= doc.length) insert += view.state.lineBreak;
    view.dispatch({ changes: { from: c.fromB, to: Math.min(doc.length, c.toB), insert }, userEvent: 'revert.git' });
    return true;
  };
  const changeGutter = gutter({
    class: 'cde-git-gutter',
    markers: (view) => view.state.field(field).marks,
    lineMarkerChange: (u) => u.transactions.some((t) => t.effects.some((e) => e.is(setBase))),
    domEventHandlers: {
      mousedown(view, line) { return revert(view, line.from); },
    },
  });

  class BlameNote extends WidgetType {
    constructor(text, title) { super(); this.text = text; this.title = title; }
    eq(o) { return o.text === this.text; }
    toDOM() {
      const s = document.createElement('span');
      s.className = 'cde-blame';
      s.textContent = this.text;
      s.title = this.title;
      return s;
    }
    ignoreEvent() { return true; }
  }
  const blameField = StateField.define({
    create: () => ({ data: null, decos: Decoration.none }),
    update(v, tr) {
      let data = v.data;
      for (const e of tr.effects) if (e.is(setBlame)) data = e.value || null;
      if (tr.docChanged) data = null;   // the line numbers no longer hold
      if (!data) return v.data ? { data: null, decos: Decoration.none } : v;
      if (data === v.data && !tr.selection) return v;
      const line = tr.state.doc.lineAt(tr.state.selection.main.head);
      const sha = data.lines[line.number - 1];
      const c = sha ? data.commits[sha] : null;
      if (!c) return { data, decos: Decoration.none };
      const when = c.time ? new Date(c.time * 1000).toISOString().slice(0, 10) : '';
      const text = c.uncommitted ? 'Not committed yet' : `${c.author}, ${when} · ${c.summary}`;
      const deco = Decoration.widget({ widget: new BlameNote(text, c.uncommitted ? text : `${sha.slice(0, 10)} ${c.summary}`), side: 1 });
      return { data, decos: Decoration.set([deco.range(line.to)]) };
    },
    provide: (f) => EditorView.decorations.from(f, (v) => v.decos),
  });
  const out = { field, setBase, setBlame, blameField, revert, extension: [field, changeGutter, blameField] };
  _gitCache.set(cm, out);
  return out;
}

/** `[{kind, fromLine, toLine}]`: the gutter's changes in a state, for tests and the bar. */
export function gitChanges(cm, state) {
  const v = state.field(gitField(cm).field, false);
  if (!v || !v.base) return [];
  const doc = state.doc;
  return v.chunks.map((c) => {
    const kind = c.fromB >= c.toB ? 'deleted' : (c.fromA === c.toA ? 'added' : 'modified');
    const from = doc.lineAt(Math.min(c.fromB, doc.length)).number;
    const to = kind === 'deleted' ? from : doc.lineAt(Math.min(Math.max(c.fromB, c.toB - 1), doc.length)).number;
    return { kind, fromLine: from, toLine: to };
  });
}

/* ───────────── the debugger: breakpoints and where it stopped (`code-ide` P7) ───────────── */

const _debugCache = new WeakMap();

/**
 * The breakpoint gutter and the line the program stopped on. `setBreakpoints`
 * takes `[{line, condition, hitCondition, logMessage, verified}]` (the
 * project's, as `/api/code/dap/breakpoints` keeps them); the marks then move
 * with the lines they are on as the file is edited, so `breakpointsIn` reads
 * them back where they now are. `setStop` takes a line number, or null when
 * the program runs again or ends.
 */
export function debugField(cm) {
  if (_debugCache.has(cm)) return _debugCache.get(cm);
  const { StateField, StateEffect, RangeSet, MapMode } = cm.state;
  const { GutterMarker, Decoration, EditorView } = cm.view;
  const setBreakpoints = StateEffect.define();
  // A mark follows its line through an edit; a line deleted takes its mark,
  // and two lines joined keep one (the first's).
  const remap = (dots, tr) => {
    const kept = [];
    const lines = new Set();
    const it = dots.iter();
    for (; it.value; it.next()) {
      const at = tr.changes.mapPos(it.from, 1, MapMode.TrackAfter);
      if (at === null) continue;
      const line = tr.state.doc.lineAt(at);
      if (lines.has(line.number)) continue;
      lines.add(line.number);
      kept.push(it.value.range(line.from));
    }
    return RangeSet.of(kept);
  };
  const setStop = StateEffect.define();
  class Dot extends GutterMarker {
    constructor(bp) { super(); this.bp = bp; }
    eq(o) {
      return o.bp.condition === this.bp.condition && o.bp.logMessage === this.bp.logMessage
        && o.bp.hitCondition === this.bp.hitCondition && o.bp.verified === this.bp.verified;
    }
    toDOM() {
      const d = document.createElement('div');
      const b = this.bp;
      const kind = b.logMessage ? 'log' : (b.condition || b.hitCondition) ? 'cond' : 'plain';
      d.className = `cde-bp cde-bp-${kind}${b.verified === false ? ' cde-bp-off' : ''}`;
      const what = b.logMessage ? `Logpoint: ${b.logMessage}`
        : b.condition ? `Breakpoint when ${b.condition}` : b.hitCondition ? `Breakpoint on hit ${b.hitCondition}` : 'Breakpoint';
      d.title = `${what}${b.verified === false ? ` (not placed${b.message ? `: ${b.message}` : ''})` : ''}. Press to remove, right-click to edit.`;
      return d;
    }
  }
  const stopLine = Decoration.line({ class: 'cde-stop-line', attributes: { 'aria-current': 'step' } });
  const field = StateField.define({
    create: () => ({ dots: RangeSet.empty, stop: null, stopDeco: Decoration.none }),
    update(v, tr) {
      let { dots, stop, stopDeco } = v;
      if (tr.docChanged) {
        dots = remap(dots, tr);
        stopDeco = stopDeco.map(tr.changes);
      }
      for (const e of tr.effects) {
        if (e.is(setBreakpoints)) {
          const doc = tr.state.doc;
          const seen = new Set();
          const ranges = [];
          for (const b of [...(e.value || [])].sort((x, y) => x.line - y.line)) {
            if (!(b.line >= 1 && b.line <= doc.lines) || seen.has(b.line)) continue;
            seen.add(b.line);
            ranges.push(new Dot(b).range(doc.line(b.line).from));
          }
          dots = RangeSet.of(ranges);
        }
        if (e.is(setStop)) {
          const n = e.value;
          stop = n && n >= 1 && n <= tr.state.doc.lines ? n : null;
          stopDeco = stop ? Decoration.set([stopLine.range(tr.state.doc.line(stop).from)]) : Decoration.none;
        }
      }
      return dots === v.dots && stopDeco === v.stopDeco && stop === v.stop ? v : { dots, stop, stopDeco };
    },
    provide: (f) => EditorView.decorations.from(f, (v) => v.stopDeco),
  });
  const out = { field, setBreakpoints, setStop };
  _debugCache.set(cm, out);
  return out;
}

/** The breakpoints a state carries, at the lines they are on now. */
export function breakpointsIn(cm, state) {
  const v = state.field(debugField(cm).field, false);
  if (!v) return [];
  const out = [];
  const it = v.dots.iter();
  while (it.value) {
    const b = { line: state.doc.lineAt(it.from).number };
    for (const k of ['condition', 'hitCondition', 'logMessage']) if (it.value.bp[k]) b[k] = it.value.bp[k];
    out.push(b);
    it.next();
  }
  return out;
}

/**
 * The gutter for one file: pressing beside a line sets or removes a
 * breakpoint there (`bridge.toggle(line)`), and a right-click asks for its
 * condition or log message (`bridge.edit(line, x, y)`).
 */
export function debugExtensions(cm, bridge) {
  const D = debugField(cm);
  const { gutter, GutterMarker } = cm.view;
  class Spacer extends GutterMarker { toDOM() { const d = document.createElement('div'); d.className = 'cde-bp'; return d; } }
  return [
    D.field,
    gutter({
      class: 'cde-bp-gutter',
      markers: (view) => view.state.field(D.field).dots,
      initialSpacer: () => new Spacer(),
      lineMarkerChange: (u) => u.transactions.some((t) => t.effects.some((e) => e.is(D.setBreakpoints))),
      domEventHandlers: {
        mousedown(view, line, e) {
          if (e.button !== 0) return false;
          bridge.toggle(view.state.doc.lineAt(line.from).number);
          return true;
        },
        contextmenu(view, line, e) {
          e.preventDefault();
          bridge.edit(view.state.doc.lineAt(line.from).number, e.clientX, e.clientY);
          return true;
        },
      },
    }),
  ];
}

/** The marks an editor state carries now: `[{id, note, ranges}]`. */
export function marksIn(cm, state) {
  const v = state.field(markField(cm).field, false);
  return v ? v.marks : [];
}

/* ───────────── the minimap ───────────── */

const _minimaps = new WeakMap();
function _minimap(cm) {
  if (!_minimaps.has(cm)) _minimaps.set(cm, _makeMinimap(cm));
  return _minimaps.get(cm);
}

function _makeMinimap(cm) {
  const { ViewPlugin } = cm.view;
  return ViewPlugin.fromClass(class {
    constructor(view) {
      this.view = view;
      this.canvas = document.createElement('canvas');
      this.canvas.className = 'cde-minimap';
      this.canvas.setAttribute('aria-hidden', 'true');
      view.dom.appendChild(this.canvas);
      view.dom.classList.add('cde-has-minimap');
      this.frame = 0;
      this.drag = false;
      this.onDown = (e) => { this.drag = true; this.canvas.setPointerCapture?.(e.pointerId); this.jump(e); };
      this.onMove = (e) => { if (this.drag) this.jump(e); };
      this.onUp = () => { this.drag = false; };
      this.onScroll = () => this.schedule();
      this.canvas.addEventListener('pointerdown', this.onDown);
      this.canvas.addEventListener('pointermove', this.onMove);
      this.canvas.addEventListener('pointerup', this.onUp);
      view.scrollDOM.addEventListener('scroll', this.onScroll, { passive: true });
      this.schedule();
    }
    // `B2610`: the file's shape is drawn once into its own canvas and kept;
    // a scroll, a resize or a moved cursor only copies it and draws where
    // the view is. It is drawn again when the text changes, at most every
    // quarter second while a person types. Drawn whole on every update, as
    // it was, it took 10 ms of each key and each frame of a selection, and
    // its colour read made the browser work out the page's styles there.
    update(u) {
      if (u.docChanged || u.transactions.some((tr) => tr.reconfigured)) this.stale = true;
      if (u.docChanged || u.viewportChanged || u.geometryChanged) this.schedule();
    }
    schedule() {
      // Its sizes and the scroll are read in CodeMirror's own measure, with
      // the editor's other reads, so drawing never makes the browser lay the
      // page out a second time in a frame.
      if (this.frame) return;
      this.frame = 1;
      this.view.requestMeasure({
        key: this,
        read: (v) => ({ w: this.canvas.clientWidth, h: this.canvas.clientHeight,
                        top: v.scrollDOM.scrollTop, seen: v.scrollDOM.clientHeight,
                        ink: this.stale || !this.drawn ? getComputedStyle(v.contentDOM).color : '' }),
        write: (m) => { this.frame = 0; this.size = m; this.draw(m); },
      });
    }
    scale() {
      const h = (this.size && this.size.h) || this.canvas.clientHeight || 1;
      const lines = this.view.state.doc.lines;
      return Math.min(3, h / Math.max(1, lines));
    }
    jump(e) {
      const rect = this.canvas.getBoundingClientRect();
      const line = Math.floor((e.clientY - rect.top) / this.scale()) + 1;
      const doc = this.view.state.doc;
      const pos = doc.line(Math.min(Math.max(1, line), doc.lines)).from;
      this.view.dispatch({ effects: cm.view.EditorView.scrollIntoView(pos, { y: 'center' }) });
    }
    /** The file's shape, into the kept canvas. */
    shape(w, h, dpr, ink) {
      const sheet = this.sheet || (this.sheet = document.createElement('canvas'));
      if (sheet.width !== Math.round(w * dpr) || sheet.height !== Math.round(h * dpr)) {
        sheet.width = Math.round(w * dpr);
        sheet.height = Math.round(h * dpr);
      }
      const g = sheet.getContext('2d');
      if (!g) return;
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, w, h);
      if (ink) this.ink = ink;
      this.ink = this.ink || '#888';
      const doc = this.view.state.doc;
      const s = this.scale();
      const most = Math.min(doc.lines, Math.ceil(h / s));
      const cw = (w - 6) / 120;
      g.fillStyle = this.ink;
      g.globalAlpha = 0.38;
      const bar = Math.max(1, s * 0.7);
      let y = 0;
      const it = doc.iterLines(1, most + 1);
      for (let r = it.next(); !r.done; r = it.next()) {
        const text = r.value;
        const lead = text.length - text.trimStart().length;
        const len = Math.min(120, text.trimEnd().length) - Math.min(lead, 120);
        if (len > 0) g.fillRect(3 + Math.min(lead, 120) * cw, y, len * cw, bar);
        y += s;
      }
      this.drawn = { w, h, dpr };
      this.stale = false;
      this.shapedAt = performance.now();
    }
    draw(m) {
      const c = this.canvas;
      const { w, h } = m;
      if (!w || !h) return;
      const dpr = window.devicePixelRatio || 1;
      const d = this.drawn;
      const resized = !d || d.w !== w || d.h !== h || d.dpr !== dpr;
      if (this.stale && !resized) {
        // While a person types, the shape catches up four times a second.
        const wait = 250 - (performance.now() - (this.shapedAt || 0));
        if (wait > 0) {
          clearTimeout(this.catchUp);
          this.catchUp = setTimeout(() => this.schedule(), wait);
        } else this.shape(w, h, dpr, m.ink);
      } else if (resized) this.shape(w, h, dpr, m.ink);
      if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
        c.width = Math.round(w * dpr);
        c.height = Math.round(h * dpr);
      }
      const g = c.getContext('2d');
      if (!g || !this.sheet) return;
      g.setTransform(1, 0, 0, 1, 0, 0);
      g.clearRect(0, 0, c.width, c.height);
      g.drawImage(this.sheet, 0, 0);
      // The part of the file the editor shows.
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      const doc = this.view.state.doc;
      const s = this.scale();
      const top = this.view.lineBlockAtHeight(m.top).from;
      const bottom = this.view.lineBlockAtHeight(m.top + m.seen).to;
      const a = doc.lineAt(Math.min(top, doc.length)).number - 1;
      const b = doc.lineAt(Math.min(bottom, doc.length)).number;
      g.fillStyle = this.ink;
      g.globalAlpha = 0.12;
      g.fillRect(0, a * s, w, Math.max(4, (b - a) * s));
      g.globalAlpha = 1;
    }
    destroy() {
      clearTimeout(this.catchUp);
      this.view.scrollDOM.removeEventListener('scroll', this.onScroll);
      this.view.dom.classList.remove('cde-has-minimap');
      this.canvas.remove();
    }
  });
}

/* ───────────── sticky scroll ───────────── */

/** The first lines of the blocks the line at `pos` sits inside, outermost first. */
export function enclosingHeaders(cm, state, pos, most = 4) {
  const tree = cm.language.syntaxTree(state);
  const doc = state.doc;
  const here = doc.lineAt(pos).number;
  const lines = [];
  for (let node = tree.resolveInner(pos, 1); node; node = node.parent) {
    if (!node.parent) break;   // the document itself
    const first = doc.lineAt(node.from);
    if (first.number >= here) continue;
    if (doc.lineAt(node.to).number <= here) continue;
    if (lines.length && lines[lines.length - 1].number === first.number) continue;
    if (!first.text.trim()) continue;
    lines.push({ number: first.number, from: first.from, text: first.text });
  }
  const seen = new Set();
  const out = lines.reverse().filter((l) => !seen.has(l.number) && seen.add(l.number));
  return out.slice(-most);
}

const _stickies = new WeakMap();
function _sticky(cm) {
  if (!_stickies.has(cm)) _stickies.set(cm, _makeSticky(cm));
  return _stickies.get(cm);
}

function _makeSticky(cm) {
  const { showPanel, EditorView } = cm.view;
  return showPanel.of((view) => {
    const dom = document.createElement('div');
    dom.className = 'cde-sticky';
    let key = '';
    // `B2608`: where the view is scrolled is read in CodeMirror's own measure
    // cycle, with its other reads, and the header written after. Read in the
    // update, as it was, every keystroke made the browser lay the page out
    // there and then (the browser test's profile of typing in a 10 MB file
    // put 400 ms of 66 keys in this panel).
    let asked = false;
    const schedule = () => {
      if (asked) return;
      asked = true;
      view.requestMeasure({
        read: (v) => {
          asked = false;
          const st = v.scrollDOM.scrollTop;
          return { top: v.lineBlockAtHeight(st).from, scrolled: st > 2 };
        },
        write: (m) => paint(m),
      });
    };
    const paint = (m) => {
      const heads = m.scrolled ? enclosingHeaders(cm, view.state, Math.min(m.top, view.state.doc.length)) : [];
      const next = heads.map((h) => `${h.number}:${h.text}`).join('\n');
      if (next === key) return;
      key = next;
      dom.textContent = '';
      dom.hidden = !heads.length;
      for (const h of heads) {
        const row = document.createElement('button');
        row.type = 'button';
        row.className = 'cde-sticky-line';
        row.textContent = h.text;
        row.title = `Line ${h.number}`;
        row.addEventListener('click', () => {
          view.dispatch({ selection: { anchor: h.from }, effects: EditorView.scrollIntoView(h.from, { y: 'start' }) });
          view.focus();
        });
        dom.appendChild(row);
      }
    };
    const onScroll = () => schedule();
    view.scrollDOM.addEventListener('scroll', onScroll, { passive: true });
    schedule();
    return {
      top: true,
      dom,
      update(u) { if (u.docChanged || u.viewportChanged) schedule(); },
      destroy() { view.scrollDOM.removeEventListener('scroll', onScroll); },
    };
  });
}

/* ───────────── settings to extensions ───────────── */

export const DEFAULTS = Object.freeze({
  keymap: 'default', autosave: 'off', whitespace: 'none',
  word_wrap: false, minimap: true, sticky_scroll: true, line_numbers: true,
  indent_with_tabs: false, bracket_matching: true, close_brackets: true,
  highlight_active_line: true, fold_gutter: true,
  font_size: 14, tab_size: 4, follow_mode: 'alongside',
  tab_complete: true, complete_model: '', complete_delay: 400,
  font_family: 'default', editor_theme: 'app', format_on_save: false,
  screen_reader: false,
  // `B2578`: indent guides and brackets coloured by depth (`codeFeel.js`).
  indent_guides: true, bracket_colours: true,
  // `B2579`: a file opened with one press of the tree is a preview tab, which
  // the next one replaces, until it is edited or pressed twice.
  preview_tabs: true,
  // `code-ide` P39 (`codeSmarts.js`): the language server's hints, reference
  // counts, colours and fixes in the editor, and a preview before a rename or
  // a refactor that reaches other files is applied.
  inlay_hints: true, code_lens: true, semantic_colours: true, lightbulb: true,
  refactor_preview: true,
});

/**
 * `B2337`: the fonts the editor offers, each ending in the app's monospace so
 * a font that isn't installed falls back rather than breaks.
 */
const _MONO = 'var(--font-mono, ui-monospace, monospace)';
export const FONT_STACKS = Object.freeze({
  default: _MONO,
  jetbrains: `'JetBrains Mono', ${_MONO}`,
  fira: `'Fira Code', 'Fira Mono', ${_MONO}`,
  cascadia: `'Cascadia Code', 'Cascadia Mono', ${_MONO}`,
  source: `'Source Code Pro', ${_MONO}`,
  consolas: `Consolas, 'Lucida Console', ${_MONO}`,
  menlo: `Menlo, Monaco, ${_MONO}`,
  system: 'ui-monospace, SFMono-Regular, Menlo, Consolas, \'Liberation Mono\', monospace',
});

/**
 * `B2337`: the editor's own theme. "app" follows the app's theme; any other
 * name is one of the app's themes, for the editor alone. The window hands in
 * `themeVars(name)` (from `theme.js`), which returns the `--hl-*` variables for
 * that theme, or null for a name it doesn't know, which then follows the app.
 */
let _themeVars = () => null;
export function setThemeSource(fn) { _themeVars = typeof fn === 'function' ? fn : () => null; }

/**
 * `B2337`: a file big enough to make the editor's extras slow. Past any of
 * these, the minimap, sticky scroll, line wrapping, bracket matching, the
 * indent guides, the bracket colours and the
 * whitespace marks are off for that file, whatever the settings say.
 */
export const LARGE = Object.freeze({ chars: 1_000_000, lines: 50_000, line: 5_000 });
const _sizeCache = new WeakMap();

/** Is this document large (by `LARGE`)? Measured once per version of it. */
export function isLarge(doc) {
  if (!doc) return false;
  if (_sizeCache.has(doc)) return _sizeCache.get(doc);
  let big = doc.length > LARGE.chars || doc.lines > LARGE.lines;
  if (!big) {
    for (const it = doc.iterLines(); ; ) {
      const r = it.next();
      if (r.done) break;
      if (r.value.length > LARGE.line) { big = true; break; }
    }
  }
  _sizeCache.set(doc, big);
  return big;
}

/** The settings one document gets: the person's, less the extras a large one can't afford. */
export function forSize(settings, doc) {
  const s = settled(settings);
  if (!isLarge(doc)) return s;
  return { ...s, minimap: false, sticky_scroll: false, word_wrap: false, bracket_matching: false, whitespace: 'none',
    indent_guides: false, bracket_colours: false };
}

/** `B2337`: VS Code's keys that the standard set lacks. */
function _vscodeKeys(cm) {
  const C = cm.commands;
  const above = (view) => {
    const line = view.state.doc.lineAt(view.state.selection.main.head);
    const indent = /^\s*/.exec(line.text)[0];
    view.dispatch({ changes: { from: line.from, insert: `${indent}\n` },
      selection: { anchor: line.from + indent.length }, scrollIntoView: true, userEvent: 'input' });
    return true;
  };
  return cm.state.Prec.high(cm.view.keymap.of([
    { key: 'Mod-l', run: C.selectLine, preventDefault: true },
    { key: 'Shift-Mod-Enter', run: above, preventDefault: true },
    { key: 'Mod-u', run: C.undoSelection, preventDefault: true },
    { key: 'Shift-Alt-a', run: C.toggleBlockComment, preventDefault: true },
    { key: 'Shift-Alt-ArrowRight', run: C.selectParentSyntax, preventDefault: true },
    { key: 'Mod-F2', run: cm.search.selectSelectionMatches, preventDefault: true },
  ]));
}

/** The numbers' ranges, as `routes/code_routes.py` `SETTING_NUMBERS` holds them. */
export const NUMBER_RANGES = Object.freeze({
  font_size: [9, 32], tab_size: [1, 8], complete_delay: [150, 3000],
});

/** One setting's extensions. Each lives in its own compartment. */
const SLOTS = {
  keymap: (cm, s) => (s.keymap === 'vim' ? cm.state.Prec.highest(cm.vim())
    : s.keymap === 'emacs' ? cm.state.Prec.highest(cm.emacs())
    : s.keymap === 'vscode' ? _vscodeKeys(cm) : []),
  word_wrap: (cm, s) => (s.word_wrap ? cm.view.EditorView.lineWrapping : []),
  minimap: (cm, s) => (s.minimap ? _minimap(cm) : []),
  sticky_scroll: (cm, s) => (s.sticky_scroll ? _sticky(cm) : []),
  line_numbers: (cm, s) => (s.line_numbers ? [cm.view.lineNumbers(), cm.view.highlightActiveLineGutter()] : []),
  indent: (cm, s) => [
    cm.language.indentUnit.of(s.indent_with_tabs ? '\t' : ' '.repeat(s.tab_size)),
    cm.state.EditorState.tabSize.of(s.tab_size),
  ],
  bracket_matching: (cm, s) => (s.bracket_matching ? cm.language.bracketMatching() : []),
  close_brackets: (cm, s) => (s.close_brackets
    ? [cm.autocomplete.closeBrackets(), cm.view.keymap.of(cm.autocomplete.closeBracketsKeymap)] : []),
  highlight_active_line: (cm, s) => (s.highlight_active_line ? cm.view.highlightActiveLine() : []),
  indent_guides: (cm, s) => (s.indent_guides ? FL.indentGuides(cm) : []),
  bracket_colours: (cm, s) => (s.bracket_colours ? FL.bracketColours(cm) : []),
  fold_gutter: (cm, s) => (s.fold_gutter ? cm.language.foldGutter({ openText: '⌄', closedText: '›' }) : []),
  whitespace: (cm, s) => (s.whitespace === 'all' ? [cm.view.highlightWhitespace(), cm.view.highlightTrailingWhitespace()]
    : s.whitespace === 'trailing' ? cm.view.highlightTrailingWhitespace() : []),
  font: (cm, s) => [
    cm.view.EditorView.theme({ '&': { fontSize: `${s.font_size}px` } }),
    cm.view.EditorView.editorAttributes.of({ style: `--cde-font: ${FONT_STACKS[s.font_family] || FONT_STACKS.default}` }),
  ],
  // `B2337`: the editor's own theme, as the syntax variables on its root.
  theme: (cm, s) => {
    const vars = s.editor_theme && s.editor_theme !== 'app' ? _themeVars(s.editor_theme) : null;
    if (!vars) return [];
    const style = Object.entries(vars).filter(([k, v]) => /^--hl-[a-z]+$/.test(k) && typeof v === 'string')
      .map(([k, v]) => `${k}: ${v}`).join('; ');
    return style ? cm.view.EditorView.editorAttributes.of({ style, class: 'cde-own-theme' }) : [];
  },
};

/** Settings with every key present and in range; unknown keys dropped. */
export function settled(settings) {
  const s = { ...DEFAULTS };
  const v = settings && typeof settings === 'object' ? settings : {};
  for (const k of Object.keys(DEFAULTS)) {
    if (!(k in v)) continue;
    if (typeof DEFAULTS[k] === 'boolean') s[k] = v[k] === true;
    else if (typeof DEFAULTS[k] === 'number') {
      const n = Number(v[k]);
      const [lo, hi] = NUMBER_RANGES[k] || [n, n];
      if (Number.isFinite(n)) s[k] = Math.min(hi, Math.max(lo, Math.round(n)));
    } else if (typeof v[k] === 'string') s[k] = v[k];
  }
  return s;
}

/**
 * The extensions for one editor: the fixed ones, the language, and one
 * compartment per setting so `applySettings` can change any of them in place.
 * `hooks.onSave()` runs on Mod-s; `hooks.onChange(update)` on every edit;
 * `hooks.onBlur()` when the editor loses focus; `hooks.extra` is more
 * extensions for this one file (its language server's). `reuse` is `{slots, lang}`
 * from an earlier call, to share its compartments.
 */
export function buildExtensions(cm, settings, language, hooks = {}, reuse = null) {
  const { Compartment, EditorState } = cm.state;
  const { EditorView, keymap } = cm.view;
  // `B2337`: a large file (`hooks.doc`) gets fewer extras, so it stays quick.
  const s = hooks.doc ? forSize(settings, hooks.doc) : settled(settings);
  // One editor pane keeps one set of compartments for every file it shows,
  // so a setting changed on the pane reaches each file's state the same way.
  const slots = reuse ? reuse.slots : {};
  const parts = [];
  for (const [name, make] of Object.entries(SLOTS)) {
    if (!slots[name]) slots[name] = new Compartment();
    parts.push(slots[name].of(make(cm, s)));
  }
  const lang = reuse ? reuse.lang : new Compartment();
  const save = keymap.of([{ key: 'Mod-s', preventDefault: true, run: () => { hooks.onSave?.(); return true; } }]);
  const ext = [
    ...parts,
    cm.state.Prec.high(save),
    cm.view.highlightSpecialChars(),
    cm.commands.history(),
    cm.view.drawSelection(),
    cm.view.dropCursor(),
    EditorState.allowMultipleSelections.of(true),
    cm.language.indentOnInput(),
    cm.view.rectangularSelection(),
    cm.view.crosshairCursor(),
    cm.search.highlightSelectionMatches(),
    cm.search.search({ top: true }),
    cm.autocomplete.autocompletion(),
    keymap.of([
      ...cm.commands.defaultKeymap,
      ...cm.search.searchKeymap,
      ...cm.commands.historyKeymap,
      ...cm.language.foldKeymap,
      ...cm.autocomplete.completionKeymap,
      ...cm.lint.lintKeymap,
      cm.commands.indentWithTab,
    ]),
    pantheonTheme(cm),
    markField(cm).field,
    gitField(cm).extension,
    lang.of(language || []),
    EditorView.updateListener.of((u) => {
      if (u.docChanged) hooks.onChange?.(u);
      if (u.focusChanged && !u.view.hasFocus) hooks.onBlur?.();
    }),
    EditorView.contentAttributes.of({ 'aria-label': hooks.label || 'Code editor' }),
    // `code-ide` P6: the file's language server (`codeLsp.js`), where one is found.
    ...(hooks.extra || []),
  ];
  return { extensions: ext, slots, lang };
}

/** The effects that move an editor to new settings. */
export function settingsEffects(cm, slots, settings, doc = null) {
  const s = doc ? forSize(settings, doc) : settled(settings);
  return Object.entries(SLOTS).map(([name, make]) => slots[name].reconfigure(make(cm, s)));
}

/** Mark ranges on an editor and bring the first into view. */
export function markRanges(cm, view, { id, ranges, note }) {
  const at = rangesToOffsets(view.state.doc, ranges);
  if (!at.length) return null;
  const { add } = markField(cm);
  view.dispatch({
    effects: [add.of({ id, note: note ? String(note).slice(0, 300) : '', ranges: at }),
      cm.view.EditorView.scrollIntoView(at[0].from, { y: 'center' })],
  });
  return at;
}

/** Take Apollo's marks off: one by id, or all with null. */
export function clearMarks(cm, view, id = null) {
  view.dispatch({ effects: markField(cm).clear.of(id) });
}

/** "Ln 12, Col 4" and the selection's size, for the status bar. */
export function cursorLabel(state) {
  const sel = state.selection.main;
  const line = state.doc.lineAt(sel.head);
  const where = `Ln ${line.number}, Col ${sel.head - line.from + 1}`;
  const many = state.selection.ranges.length;
  if (many > 1) return `${where} · ${many} cursors`;
  if (!sel.empty) return `${where} · ${Math.abs(sel.to - sel.from)} selected`;
  return where;
}


/* ───────────── quick open and replace, without a page ───────────── */

/**
 * How well `query` matches `path` as a fuzzy file search: every character of
 * the query in order, case-insensitive. Higher is better; -1 is no match.
 * Matches in the file's own name, at the start of a word, and in a run score
 * more, and a shorter path wins a tie — so "cw" finds `codeWindow.js` before
 * `static/css/widgets.css`.
 */
export function fuzzyScore(query, path) {
  const q = String(query || '').toLowerCase().replace(/\s+/g, '');
  if (!q) return 0;
  // Leaning toward the file's name first, then letter by letter from the left
  // when leaning would leave the rest of the query unmatched.
  const best = _fuzzy(q, String(path || ''), true);
  return best >= 0 ? best : _fuzzy(q, String(path || ''), false);
}

function _fuzzy(q, p, lean) {
  const lower = p.toLowerCase();
  const nameAt = p.lastIndexOf('/') + 1;
  let score = 0;
  let at = -1;
  let run = 0;
  for (const ch of q) {
    let i = lower.indexOf(ch, at + 1);
    if (i < 0) return -1;
    if (lean && i < nameAt) {
      const inName = lower.indexOf(ch, Math.max(at + 1, nameAt));
      if (inName >= 0) i = inName;
    }
    const prev = i > 0 ? p[i - 1] : '/';
    const boundary = '/._-'.includes(prev) || (p[i] !== lower[i] && prev === prev.toLowerCase());
    run = i === at + 1 ? run + 1 : 0;
    score += 1 + (i >= nameAt ? 2 : 0) + (boundary ? 3 : 0) + run * 2;
    at = i;
  }
  if (lower.slice(nameAt).startsWith(q)) score += 8;
  return score - p.length * 0.01;
}

/** The best `limit` paths for a query, best first. */
export function fuzzyRank(query, paths, limit = 50) {
  if (!String(query || '').trim()) return paths.slice(0, limit);
  const scored = [];
  for (const p of paths) {
    const s = fuzzyScore(query, p);
    if (s >= 0) scored.push([s, p]);
  }
  scored.sort((a, b) => b[0] - a[0] || a[1].localeCompare(b[1]));
  return scored.slice(0, limit).map((x) => x[1]);
}

/** The pattern find in files used, as a JavaScript RegExp, or null if it is not one. */
export function searchPattern(query, { regex = false, caseMode = 'smart' } = {}) {
  const q = String(query || '');
  if (!q) return null;
  const sensitive = caseMode === 'sensitive' || (caseMode === 'smart' && q !== q.toLowerCase());
  try {
    return new RegExp(regex ? q : q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), sensitive ? 'g' : 'gi');
  } catch (_) {
    return null;
  }
}

/**
 * Replace every match in `text`. `$1` and the rest work as in the find's
 * own language only for a regular expression; a plain find replaces with the
 * text exactly as typed. Returns `{ text, count }`.
 */
export function replaceAllIn(text, query, replacement, opts = {}) {
  const re = searchPattern(query, opts);
  if (!re) return { text, count: 0 };
  let count = 0;
  const out = String(text).replace(re, (...args) => {
    count += 1;
    if (!opts.regex) return String(replacement);
    const m = args[0];
    return m.replace(new RegExp(re.source, re.flags.replace('g', '')), String(replacement));
  });
  return { text: out, count };
}

/**
 * `B2442`: the line ending a file uses, so a Windows file saves as Windows
 * text. The editor keeps `\n` inside; the file keeps what it had, by the
 * ending most of its lines use.
 */
export function lineEnding(text) {
  const s = String(text || '');
  const crlf = (s.match(/\r\n/g) || []).length;
  const lf = (s.match(/\n/g) || []).length;
  return crlf > 0 && crlf * 2 >= lf ? '\r\n' : '\n';
}

/** A document's text with `eol` between its lines, ready to write. */
export function textWithEnding(doc, eol) {
  if (!doc) return '';
  if (typeof doc === 'string') return eol === '\r\n' ? doc.replace(/\r?\n/g, '\r\n') : doc;
  return eol === '\r\n' ? doc.sliceString(0, doc.length, '\r\n') : doc.toString();
}

export default {
  lineEnding, textWithEnding,
  CM_URL, loadCM, languageFor, languageNames, languageNamed, pantheonTheme, rangesToOffsets, markField, marksIn,
  debugField, breakpointsIn, debugExtensions,
  enclosingHeaders, DEFAULTS, settled, buildExtensions, settingsEffects, markRanges, clearMarks, cursorLabel,
  fuzzyScore, fuzzyRank, searchPattern, replaceAllIn,
  FONT_STACKS, setThemeSource, LARGE, isLarge, forSize,
};
