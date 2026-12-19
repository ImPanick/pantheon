// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The Code page's feel (the owner, 2026-12-15: "IDE still feels clanky and
 * very basic"). What an editor shows at a glance that the page lacked, kept
 * apart from `codeWindow.js` so each piece can be driven under node against
 * the real CodeMirror bundle:
 *
 *   * `B2576` a file's kind at a glance: an icon per kind, tinted with the
 *     theme's own syntax colours, in the tree and on the tabs;
 *   * `B2577` where the cursor is: the file's folders and the symbols around
 *     the cursor (class, function, heading, key), for the breadcrumbs;
 *   * `B2578` the shape of the code: indent guides, and brackets coloured by
 *     how deep they sit.
 *
 * Nothing here reads the network or the page; the window hands in `cm`.
 */

/* ───────────── `B2576`: file icons ───────────── */

const _FILE = '<path d="M7 3.5h7l4.5 4.5v12.5H7z"/><path d="M14 3.5V8h4.5"/>';

/** The glyphs, on the 24-unit grid the window's own icons use. */
export const FILE_GLYPHS = Object.freeze({
  fileCode: `${_FILE}<path d="M10.5 12.5l-2 2.25 2 2.25M15 12.5l2 2.25-2 2.25"/>`,
  fileText: `${_FILE}<path d="M9.5 12h6M9.5 15h6M9.5 18h3.5"/>`,
  fileData: `${_FILE}<path d="M11 11.5c-1 0-1.5.5-1.5 1.5v.5c0 .5-.4 1-1 1 .6 0 1 .5 1 1v.5c0 1 .5 1.5 1.5 1.5M14.5 11.5c1 0 1.5.5 1.5 1.5v.5c0 .5.4 1 1 1-.6 0-1 .5-1 1v.5c0 1-.5 1.5-1.5 1.5"/>`,
  fileImage: `${_FILE}<circle cx="10.5" cy="12" r="1.2"/><path d="M8.5 18.5l3-3.5 2 2 1.5-1.5 2.5 3"/>`,
  fileShell: `${_FILE}<path d="M9.5 12.5l2.5 2.25-2.5 2.25M13 17.5h3.5"/>`,
  fileLock: `${_FILE}<rect x="9.75" y="14" width="6" height="4.5" rx="1"/><path d="M10.75 14v-1.25a2 2 0 014 0V14"/>`,
  fileGear: `${_FILE}<circle cx="12.75" cy="15" r="1.8"/><path d="M12.75 11.5v1.7M12.75 16.8v1.7M9.25 15h1.7M14.55 15h1.7"/>`,
  fileDb: `${_FILE}<ellipse cx="12.75" cy="12.75" rx="3.25" ry="1.25"/><path d="M9.5 12.75v4.5c0 .7 1.5 1.25 3.25 1.25s3.25-.55 3.25-1.25v-4.5"/>`,
  fileTest: `${_FILE}<path d="M9.5 15l2.25 2.25 4-4.25"/>`,
  fileArchive: `${_FILE}<path d="M11.5 6v1.5M11.5 9v1.5M11.5 12v1.5"/><rect x="10.25" y="15" width="2.5" height="3" rx=".5"/>`,
  file: _FILE,
});

/**
 * The tones a kind is tinted with: each is one of the theme's syntax
 * variables, so a theme that changes its syntax colours changes these too.
 */
export const TONES = Object.freeze(['key', 'fn', 'str', 'num', 'bi', 'var', 'dim']);

const _BY_EXT = new Map();
const _put = (glyph, tone, exts) => { for (const e of exts.split(' ')) _BY_EXT.set(e, [glyph, tone]); };
_put('fileCode', 'key', 'py pyi pyw ipynb');
_put('fileCode', 'num', 'js mjs cjs jsx');
_put('fileCode', 'fn', 'ts mts cts tsx');
_put('fileCode', 'bi', 'rs go c h cc cpp cxx hpp hh java kt kts cs fs swift rb php lua dart scala r pl pm ex exs erl hs ml zig nim v groovy gradle clj');
_put('fileCode', 'str', 'html htm vue svelte astro xhtml');
_put('fileCode', 'var', 'css scss sass less styl');
_put('fileText', 'fn', 'md mdx markdown txt rst adoc org tex log');
_put('fileData', 'num', 'json jsonc json5 yaml yml toml ini cfg conf xml csv tsv plist properties proto graphql gql');
_put('fileShell', 'str', 'sh bash zsh fish ps1 psm1 bat cmd');
_put('fileImage', 'var', 'png jpg jpeg gif webp bmp ico avif svg tif tiff');
_put('fileDb', 'key', 'sql sqlite sqlite3 db prisma');
_put('fileArchive', 'dim', 'zip tar gz tgz bz2 tbz2 xz txz 7z rar jar war whl');
_put('fileLock', 'dim', 'lock pem key crt p12');

const _BY_NAME = new Map([
  ['dockerfile', ['fileGear', 'bi']], ['containerfile', ['fileGear', 'bi']], ['makefile', ['fileGear', 'bi']],
  ['cmakelists.txt', ['fileGear', 'bi']], ['justfile', ['fileGear', 'bi']], ['procfile', ['fileGear', 'bi']],
  ['.gitignore', ['fileGear', 'dim']], ['.gitattributes', ['fileGear', 'dim']], ['.dockerignore', ['fileGear', 'dim']],
  ['.editorconfig', ['fileGear', 'dim']], ['.npmrc', ['fileGear', 'dim']], ['.prettierrc', ['fileGear', 'dim']],
  ['.eslintrc', ['fileGear', 'dim']], ['package-lock.json', ['fileLock', 'dim']], ['yarn.lock', ['fileLock', 'dim']],
  ['pnpm-lock.yaml', ['fileLock', 'dim']], ['readme', ['fileText', 'fn']], ['license', ['fileText', 'dim']],
  ['licence', ['fileText', 'dim']], ['copying', ['fileText', 'dim']], ['changelog', ['fileText', 'fn']],
]);

const _TEST = /(^test_.+\.py$|_test\.(py|go)$|\.(test|spec)\.[cm]?[jt]sx?$|_spec\.rb$|Tests?\.(cs|java|kt)$)/;

/**
 * A file's icon and tint: `{glyph, tone}`. By whole name first (Dockerfile,
 * lock files, .env), then a test file, then the ending; anything else is the
 * plain file in the quiet tone.
 */
export function fileIcon(path) {
  const base = String(path || '').slice(String(path || '').lastIndexOf('/') + 1);
  const low = base.toLowerCase();
  const named = _BY_NAME.get(low) || _BY_NAME.get(low.replace(/\.(md|txt|rst)$/, ''));
  if (named) return { glyph: named[0], tone: named[1] };
  if (low === '.env' || low.startsWith('.env.')) return { glyph: 'fileLock', tone: 'dim' };
  if (/^dockerfile\./.test(low) || /\.dockerfile$/.test(low)) return { glyph: 'fileGear', tone: 'bi' };
  if (_TEST.test(base)) return { glyph: 'fileTest', tone: 'str' };
  const dot = low.lastIndexOf('.');
  const hit = dot > 0 ? _BY_EXT.get(low.slice(dot + 1)) : null;
  if (hit) return { glyph: hit[0], tone: hit[1] };
  return { glyph: 'file', tone: 'dim' };
}

/* ───────────── `B2577`: where the cursor is ───────────── */

const _SYMBOL = /^(?:ClassDeclaration|ClassDefinition|ClassExpression|InterfaceDeclaration|TypeAliasDeclaration|EnumDeclaration|NamespaceDeclaration|ModuleDeclaration|FunctionDeclaration|FunctionDefinition|FunctionExpression|MethodDeclaration|ArrowFunction|FunctionItem|ImplItem|StructItem|EnumItem|TraitItem|ModItem|UnionItem|MacroDefinition|FunctionDecl|MethodDecl|TypeDecl|TypeSpec|ClassBody?Declaration|StructSpecifier|ClassSpecifier|NamespaceDefinition|Property|Pair|Element)$/;
const _NAME = /^(?:VariableDefinition|VariableName|PropertyDefinition|PropertyName|TypeDefinition|TypeName|TypeIdentifier|BoundIdentifier|Identifier|FieldIdentifier|DefName|Name|Key|String|TagName|NamespaceIdentifier)$/;
const _KIND = [
  [/Class|Struct|Impl|Union/, 'class'], [/Interface|Trait|TypeAlias|TypeDecl|TypeSpec/, 'type'],
  [/Enum/, 'enum'], [/Namespace|Module|ModItem/, 'module'], [/Method/, 'method'],
  [/Function|Arrow|Macro/, 'function'], [/Property|Pair/, 'key'], [/Element/, 'tag'],
];

function _kindOf(name) {
  for (const [re, kind] of _KIND) if (re.test(name)) return kind;
  return 'symbol';
}

/** A symbol node's own name: a name child, or a tag's, or the name of the
 *  variable an arrow function or class expression is assigned to. */
function _nameOf(state, node) {
  const doc = state.doc;
  const slice = (n) => doc.sliceString(n.from, Math.min(n.to, n.from + 80)).replace(/^["']|["']$/g, '');
  if (node.name === 'Element') {
    const open = node.getChild('OpenTag') || node.getChild('SelfClosingTag');
    const tag = open && open.getChild('TagName');
    return tag ? slice(tag) : '';
  }
  for (let c = node.firstChild; c; c = c.nextSibling) {
    if (_NAME.test(c.name)) return slice(c);
    if (c.name === 'Block' || c.name === 'Body' || c.name === 'ClassBody' || c.name === 'DeclarationList') break;
  }
  if (node.name === 'ArrowFunction' || node.name === 'FunctionExpression' || node.name === 'ClassExpression') {
    const p = node.parent;
    const def = p && (p.getChild('VariableDefinition') || p.getChild('PropertyDefinition'));
    if (def && def.from < node.from) return slice(def);
  }
  return '';
}

/** Markdown: the headings the cursor sits under, outermost first. */
function _headings(cm, state, pos) {
  const tree = cm.language.syntaxTree(state);
  const stack = [];
  tree.iterate({
    to: pos,
    enter(n) {
      const m = /^(?:ATX|Setext)Heading(\d)$/.exec(n.name);
      if (!m) return n.name === 'Document';
      if (n.from > pos) return false;
      const level = Number(m[1]);
      while (stack.length && stack[stack.length - 1].level >= level) stack.pop();
      const line = state.doc.lineAt(n.from).text.replace(/^#+\s*/, '').replace(/\s#+\s*$/, '').trim();
      stack.push({ level, name: line.slice(0, 80), from: n.from, kind: 'heading' });
      return false;
    },
  });
  return stack.map(({ name, from, kind }) => ({ name, from, kind }));
}

/**
 * The symbols around `pos`, outermost first: `[{name, kind, from}]`, at most
 * `most`. From the syntax tree, so it works for every language with a full
 * parser; the older line-by-line modes have no tree of symbols and give [].
 */
export function symbolChain(cm, state, pos, most = 6) {
  const lang = state.facet(cm.language.language);
  if (lang && lang.name === 'markdown') return _headings(cm, state, pos).slice(-most);
  const tree = cm.language.syntaxTree(state);
  const out = [];
  for (let node = tree.resolveInner(pos, -1); node; node = node.parent) {
    if (!_SYMBOL.test(node.name)) continue;
    const name = _nameOf(state, node);
    if (!name) continue;
    out.push({ name, kind: _kindOf(node.name), from: node.from });
  }
  return out.reverse().slice(-most);
}

/**
 * A file's place in the project as crumbs: `[{name, path}]` for each folder
 * and the file itself, where `path` is relative to the project.
 */
export function pathCrumbs(path) {
  const parts = String(path || '').split('/').filter(Boolean);
  return parts.map((name, i) => ({ name, path: parts.slice(0, i + 1).join('/') }));
}

/* ───────────── `B2578`: indent guides ───────────── */

/**
 * How many indent levels each line sits at, for the guides. A blank line
 * takes the smaller of the levels around it, so a guide runs on through it
 * rather than breaking. `lines` is the lines' text; `before`/`after` are the
 * levels of the nearest non-blank lines outside them (0 when there are none).
 */
export function indentDepths(lines, tabSize, unit, before = 0, after = 0) {
  const cols = (text) => {
    let c = 0;
    for (const ch of text) {
      if (ch === ' ') c += 1;
      else if (ch === '\t') c += tabSize - (c % tabSize);
      else return c;
    }
    return -1;   // blank
  };
  const raw = lines.map((t) => {
    const c = cols(t);
    return c < 0 ? -1 : Math.floor(c / Math.max(1, unit));
  });
  const out = raw.slice();
  let prev = before;
  for (let i = 0; i < raw.length; i += 1) {
    if (raw[i] >= 0) { prev = raw[i]; continue; }
    let j = i;
    while (j < raw.length && raw[j] < 0) j += 1;
    const next = j < raw.length ? raw[j] : after;
    const d = Math.min(prev, next);
    for (let k = i; k < j; k += 1) out[k] = d;
    i = j - 1;
  }
  return out;
}

function _unitCols(cm, state) {
  const unit = cm.language.getIndentUnit(state);
  return Math.max(1, unit || state.tabSize || 4);
}

/** The level of the nearest non-blank line from `n` going by `step`, or 0. */
function _levelNear(state, n, step, tabSize, unit, most = 200) {
  for (let i = 0; i < most; i += 1) {
    if (n < 1 || n > state.doc.lines) return 0;
    const t = state.doc.line(n).text;
    if (t.trim()) return indentDepths([t], tabSize, unit)[0];
    n += step;
  }
  return 0;
}

const _guides = new WeakMap();
/** The indent guides, as one extension per bundle. */
export function indentGuides(cm) {
  if (!_guides.has(cm)) _guides.set(cm, _makeGuides(cm));
  return _guides.get(cm);
}

function _makeGuides(cm) {
  const { ViewPlugin, Decoration } = cm.view;
  const { RangeSetBuilder } = cm.state;
  const marks = new Map();
  const mark = (d, u) => {
    const k = `${d}:${u}`;
    if (!marks.has(k)) marks.set(k, Decoration.line({ attributes: { class: 'cde-ig', style: `--cde-ig: ${d}; --cde-ig-u: ${u}` } }));
    return marks.get(k);
  };
  const build = (view) => {
    const b = new RangeSetBuilder();
    const st = view.state;
    const tab = st.tabSize;
    const unit = _unitCols(cm, st);
    for (const { from, to } of view.visibleRanges) {
      const first = st.doc.lineAt(from).number;
      const last = st.doc.lineAt(to).number;
      const texts = [];
      for (let n = first; n <= last; n += 1) texts.push(st.doc.line(n).text);
      const depths = indentDepths(texts, tab, unit,
        _levelNear(st, first - 1, -1, tab, unit), _levelNear(st, last + 1, 1, tab, unit));
      for (let i = 0; i < depths.length; i += 1) {
        if (depths[i] > 0) { const at = st.doc.line(first + i).from; b.add(at, at, mark(depths[i], unit)); }
      }
    }
    return b.finish();
  };
  return ViewPlugin.fromClass(class {
    constructor(view) { this.decorations = build(view); }
    update(u) {
      if (u.docChanged || u.viewportChanged || u.startState.tabSize !== u.state.tabSize
        || cm.language.getIndentUnit(u.startState) !== cm.language.getIndentUnit(u.state)) this.decorations = build(u.view);
    }
  }, { decorations: (p) => p.decorations });
}

/* ───────────── `B2578`: brackets by depth ───────────── */

const _OPENS = { '(': ')', '[': ']', '{': '}' };
const _CLOSES = { ')': '(', ']': '[', '}': '{' };
/** Colours cycle after this many levels, as in other editors. */
export const BRACKET_LEVELS = 3;
/** Past this many characters a file with no bracket tokens is not scanned. */
export const BRACKET_SCAN_MOST = 300_000;

function _hasBracketTokens(cm, state) {
  const lang = state.facet(cm.language.language);
  const set = lang && lang.parser && lang.parser.nodeSet;
  return !!(set && set.types.some((t) => t.name in _OPENS));
}

/**
 * The brackets between `from` and `to` with how deep each sits:
 * `[{from, depth, open}]`, depth from 0. With a full parser, from its bracket
 * tokens (so a bracket in a string or comment is never one); with an older
 * mode, by counting from the start of the file and skipping what the mode
 * calls a string or a comment. A bracket that closes nothing is left out.
 */
export function bracketDepths(cm, state, from, to) {
  const tree = cm.language.syntaxTree(state);
  const out = [];
  if (_hasBracketTokens(cm, state)) {
    tree.iterate({
      from, to,
      enter(n) {
        const ch = n.name;
        if (n.to - n.from !== 1 || !(ch in _OPENS || ch in _CLOSES)) return;
        // Depth: the bracket pairs that hold this one's own pair.
        let depth = 0;
        const own = n.node.parent;
        for (let p = own && own.parent; p; p = p.parent) {
          const f = p.firstChild;
          if (f && f.to - f.from === 1 && f.name in _OPENS) depth += 1;
        }
        out.push({ from: n.from, depth, open: ch in _OPENS });
      },
    });
    return out;
  }
  if (state.doc.length > BRACKET_SCAN_MOST) return out;
  const text = state.doc.sliceString(0, to);
  const stack = [];
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (!(ch in _OPENS) && !(ch in _CLOSES)) continue;
    const tok = tree.resolveInner(i, 1);
    if (/string|comment/i.test(tok.name) || /string|comment/i.test(tok.type.name)) continue;
    if (ch in _OPENS) {
      if (i >= from) out.push({ from: i, depth: stack.length, open: true });
      stack.push(ch);
    } else if (stack.length && stack[stack.length - 1] === _CLOSES[ch]) {
      stack.pop();
      if (i >= from) out.push({ from: i, depth: stack.length, open: false });
    }
  }
  return out;
}

const _brackets = new WeakMap();
/** Brackets coloured by depth, as one extension per bundle. */
export function bracketColours(cm) {
  if (!_brackets.has(cm)) _brackets.set(cm, _makeBrackets(cm));
  return _brackets.get(cm);
}

function _makeBrackets(cm) {
  const { ViewPlugin, Decoration } = cm.view;
  const { RangeSetBuilder } = cm.state;
  const marks = Array.from({ length: BRACKET_LEVELS }, (_, i) => Decoration.mark({ class: `cde-br cde-br-${i}` }));
  const build = (view) => {
    const b = new RangeSetBuilder();
    for (const { from, to } of view.visibleRanges) {
      for (const x of bracketDepths(cm, view.state, from, to)) b.add(x.from, x.from + 1, marks[x.depth % BRACKET_LEVELS]);
    }
    return b.finish();
  };
  return ViewPlugin.fromClass(class {
    constructor(view) { this.decorations = build(view); }
    update(u) {
      if (u.docChanged || u.viewportChanged
        || cm.language.syntaxTree(u.startState) !== cm.language.syntaxTree(u.state)) this.decorations = build(u.view);
    }
  }, { decorations: (p) => p.decorations });
}

/* ───────────── `B2581`: the status bar's words ───────────── */

/** "LF" or "CRLF", as the file came. */
export function eolLabel(eol) {
  return eol === '\r\n' ? 'CRLF' : eol === '\r' ? 'CR' : 'LF';
}

export default {
  FILE_GLYPHS, TONES, fileIcon, symbolChain, pathCrumbs, indentDepths, indentGuides,
  BRACKET_LEVELS, BRACKET_SCAN_MOST, bracketDepths, bracketColours, eolLabel,
};
