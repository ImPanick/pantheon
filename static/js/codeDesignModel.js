// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `code-ide` P32: the web designer's model. The file is the source of truth
// (plan § 13): nothing here keeps a second copy of the page. Every element the
// Design tab shows is found in the editor's own syntax tree, the canvas is
// drawn from the editor's text, and every drag, drop and property change is an
// ordinary change to that text, so undo, checkpoints, live co-editing, review
// and the agent all see it.
//
// Pure: it takes CodeMirror's bundle (`cm`) and an editor state, touches no
// page and no network, and is driven under node against the real bundle
// (`tests/test_the_web_designer_edits_the_file_js.py`).
//
//   * `elements` / `elementAt`: the page's elements, read off the HTML tree,
//     each with its tag, attributes and where its open tag and content are;
//   * `canvasHtml`: the text with each element marked by where it starts
//     (`data-pd`), for the sandboxed canvas; a Vue file shows its template and
//     a Svelte file its markup, drawn as written, without their scripts;
//   * `setAttr`, `setStyle`, `setText`, `insert`, `remove`, `move`: the
//     changes a property, a drop or a delete makes, as CodeMirror change specs
//     (`move` as a change set);
//   * JSX (`.jsx`, `.tsx`): read off the JavaScript tree's JSX nodes, written
//     back as JSX (`className`, `style={{ … }}`), and drawn as the markup its
//     components return, without running them;
//   * `components` / `withImport`: the project's own components for the
//     palette, and the import a drop of one adds to the file.

// `code-ide` P35 and P36: and XAML (`codeXamlModel.js` draws it) and a
// WinForms `Form.Designer.cs` (`codeWinForms.js`).
export const DESIGNABLE = /(\.(html?|xhtml|vue|svelte|jsx|tsx|xaml|axaml)|\.designer\.cs)$/i;

/** `html`, `vue`, `svelte`, `jsx` (for `.jsx` and `.tsx`), `xaml` or `winforms`. */
export function kindOf(path) {
  const p = String(path || '');
  return /\.vue$/i.test(p) ? 'vue' : /\.svelte$/i.test(p) ? 'svelte' : /\.[jt]sx$/i.test(p) ? 'jsx'
    : /\.a?xaml$/i.test(p) ? 'xaml' : /\.designer\.cs$/i.test(p) ? 'winforms' : 'html';
}

/** Whether the Design tab can draw `path`. */
export function designable(path) {
  return DESIGNABLE.test(String(path || ''));
}

const VOID = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta',
  'source', 'track', 'wbr']);

/** Void elements: a drop goes beside them, never inside. */
export function isVoid(tag) {
  return VOID.has(String(tag || '').toLowerCase());
}

function _tree(cm, state) {
  return cm.language.ensureSyntaxTree(state, state.doc.length, 400) || cm.language.syntaxTree(state);
}

function _unquote(v) {
  const s = String(v || '');
  return (s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'")) ? s.slice(1, -1) : s;
}

const JSX_NAMES = new Set(['JSXBuiltin', 'JSXIdentifier', 'JSXMemberExpression', 'JSXNamespacedName']);

/** Whether a tree node is an element, in HTML or in JSX. */
function _isEl(name) {
  return name === 'Element' || name === 'JSXElement';
}

/** Whether a tag names a component (`Card`, `ui.Card`) rather than an element. */
function _component(tag) {
  return /^[A-Z]/.test(tag) || tag.includes('.');
}

/** One JSX element, read off a `JSXElement` node; a fragment (`<>`) is none. */
function _readJsx(state, node) {
  const doc = state.doc;
  const open = node.getChild('JSXOpenTag') || node.getChild('JSXSelfClosingTag');
  if (!open) return null;
  let nameNode = null;
  for (let c = open.firstChild; c; c = c.nextSibling) if (JSX_NAMES.has(c.name)) { nameNode = c; break; }
  if (!nameNode) return null;
  const close = node.getChild('JSXCloseTag');
  const attrs = [];
  for (let a = open.firstChild; a; a = a.nextSibling) {
    if (a.name !== 'JSXAttribute') continue;
    const n = a.firstChild;
    if (!n) continue;
    const v = a.getChild('JSXAttributeValue');
    const x = a.getChild('JSXEscape');
    const at = v || x;
    attrs.push({
      name: doc.sliceString(n.from, n.to), from: a.from, to: a.to,
      value: v ? _unquote(doc.sliceString(v.from, v.to)) : x ? doc.sliceString(x.from, x.to) : '',
      expr: !!x, bare: !at,
      valueFrom: at ? at.from : -1, valueTo: at ? at.to : -1,
    });
  }
  const tag = doc.sliceString(nameNode.from, nameNode.to);
  const self = open.name === 'JSXSelfClosingTag';
  return {
    from: node.from, to: node.to, tag: _component(tag) ? tag : tag.toLowerCase(), rawTag: tag,
    openFrom: open.from, openTo: open.to, nameTo: nameNode.to,
    selfClosing: self,
    innerFrom: open.to, innerTo: close ? close.from : (self ? open.to : node.to),
    closed: !!close || self,
    attrs, jsx: true, component: _component(tag),
  };
}

/** One element, read off an `Element` (HTML) or `JSXElement` node. */
function _read(state, node) {
  if (node.name === 'JSXElement') return _readJsx(state, node);
  const doc = state.doc;
  const open = node.getChild('OpenTag') || node.getChild('SelfClosingTag');
  if (!open) return null;
  // Svelte's parser names a component's tag `ComponentName` (`code-ide` P33).
  const nameNode = open.getChild('TagName') || open.getChild('ComponentName');
  if (!nameNode) return null;
  const close = node.getChild('CloseTag');
  const attrs = [];
  for (let a = open.firstChild; a; a = a.nextSibling) {
    if (a.name !== 'Attribute') continue;
    const n = a.getChild('AttributeName');
    const v = a.getChild('AttributeValue') || a.getChild('UnquotedAttributeValue');
    if (!n) continue;
    attrs.push({
      name: doc.sliceString(n.from, n.to), from: a.from, to: a.to,
      value: v ? _unquote(doc.sliceString(v.from, v.to)) : '',
      valueFrom: v ? v.from : -1, valueTo: v ? v.to : -1,
    });
  }
  const tag = doc.sliceString(nameNode.from, nameNode.to);
  return {
    from: node.from, to: node.to, tag: tag.toLowerCase(), rawTag: tag,
    openFrom: open.from, openTo: open.to, nameTo: nameNode.to,
    selfClosing: open.name === 'SelfClosingTag',
    innerFrom: open.to, innerTo: close ? close.from : (open.name === 'SelfClosingTag' ? open.to : node.to),
    closed: !!close || open.name === 'SelfClosingTag',
    attrs, jsx: false, component: /^[A-Z]/.test(tag),
  };
}

/** Every element of the page, in document order. */
export function elements(cm, state) {
  const out = [];
  _tree(cm, state).iterate({
    enter: (n) => {
      if (!_isEl(n.name)) return;
      const el = _read(state, n.node);
      if (el) out.push(el);
    },
  });
  return out;
}

/** The element that starts at `from` (as the canvas names it), or null. */
export function elementFrom(cm, state, from) {
  let found = null;
  _tree(cm, state).iterate({
    from, to: from + 1,
    enter: (n) => {
      if (found) return false;
      if (_isEl(n.name) && n.from === from) { found = _read(state, n.node); if (found) return false; }
      return undefined;
    },
  });
  return found;
}

/** The innermost element `pos` sits in, or null. */
export function elementAt(cm, state, pos) {
  for (const side of [-1, 1]) {
    for (let n = _tree(cm, state).resolveInner(pos, side); n; n = n.parent) {
      const el = _isEl(n.name) ? _read(state, n) : null;
      if (el) return el;
    }
  }
  return null;
}

/** The name an attribute has on `el`: `className` and `htmlFor` in JSX. */
function _named(el, name) {
  const n = String(name);
  if (!el || !el.jsx) return n;
  const low = n.toLowerCase();
  return low === 'class' ? 'className' : low === 'for' ? 'htmlFor' : n;
}

/** The value of `name` on `el`, or null when it has none. A JSX value worked
 *  out in code reads as its braces, `{styles.card}`. */
export function attr(el, name) {
  const want = _named(el, name).toLowerCase();
  const a = el && el.attrs.find((x) => x.name.toLowerCase() === want);
  return a ? a.value : null;
}

/** `style="a: b; c: d"` as `{a: 'b', c: 'd'}`, in order. */
export function parseStyle(text) {
  const out = {};
  for (const part of String(text || '').split(';')) {
    const i = part.indexOf(':');
    if (i < 0) continue;
    const k = part.slice(0, i).trim().toLowerCase();
    const v = part.slice(i + 1).trim();
    if (k) out[k] = v;
  }
  return out;
}

/** A CSS property as a React style key: `background-color` is `backgroundColor`. */
function _camel(prop) {
  if (prop.startsWith('--')) return `'${prop}'`;
  return prop.replace(/^-(webkit|moz|ms)-/, (m, v) => `${v[0].toUpperCase()}${v.slice(1)}-`)
    .replace(/-([a-z])/g, (m, c) => c.toUpperCase());
}

/** A React style key as a CSS property: `backgroundColor` is `background-color`. */
function _kebab(key) {
  const k = _unquote(key.trim());
  if (k.startsWith('--')) return k;
  return k.replace(/^(Webkit|Moz|ms)(?=[A-Z])/, (v) => `-${v.toLowerCase()}`)
    .replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);
}

/**
 * A JSX style object, `{{ padding: 16, backgroundColor: 'red' }}`, as CSS
 * properties; null when it is worked out in code (a variable, a spread, a
 * call), which the panel then leaves to the code.
 */
export function jsxStyle(text) {
  const t = String(text || '').trim();
  const m = /^\{\s*\{([\s\S]*)\}\s*\}$/.exec(t);
  if (!m) return null;
  const out = {};
  const body = m[1].trim();
  if (!body) return out;
  for (const part of body.split(',')) {
    if (!part.trim()) continue;
    const kv = /^\s*([A-Za-z_$][\w$]*|'[^']*'|"[^"]*")\s*:\s*(-?\d+(?:\.\d+)?|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")\s*$/.exec(part);
    if (!kv) return null;
    out[_kebab(kv[1])] = _unquote(kv[2]).replace(/\\(.)/g, '$1');
  }
  return out;
}

/** CSS properties as a JSX style object's text, `{ padding: 16, color: 'red' }`. */
function _jsxObject(map) {
  const parts = Object.entries(map).filter(([, v]) => v !== '' && v != null)
    .map(([k, v]) => `${_camel(k)}: ${/^-?\d+(\.\d+)?$/.test(v) ? v : `'${String(v).replace(/\\/g, '\\\\').replace(/'/g, "\\'")}'`}`);
  return parts.length ? `{ ${parts.join(', ')} }` : '';
}

/** `el`'s style as CSS properties; null when it is worked out in code. */
export function styleOf(el) {
  if (!el) return null;
  if (!el.jsx) return parseStyle(attr(el, 'style'));
  const a = el.attrs.find((x) => x.name === 'style');
  if (!a) return {};
  return a.expr ? jsxStyle(a.value) : null;
}

function _styleText(map) {
  return Object.entries(map).filter(([, v]) => v !== '' && v != null).map(([k, v]) => `${k}: ${v}`).join('; ');
}

function _escAttr(v) {
  return String(v).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
}

function _escText(v) {
  return String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/** A safe attribute name, or null (the properties panel takes any the person types). */
export function attrName(name) {
  const n = String(name || '').trim();
  return /^[A-Za-z_:@#][-A-Za-z0-9_:.@#]*$/.test(n) && !/^on/i.test(n) ? n : null;
}

/**
 * The change that sets `name` to `value` on `el` (`null` takes it off). An
 * existing attribute keeps its place; a new one goes at the end of the tag.
 */
export function setAttr(el, name, value) {
  const n = el && attrName(name) ? _named(el, attrName(name)) : null;
  if (!el || !n) return null;
  const at = el.attrs.find((a) => a.name.toLowerCase() === n.toLowerCase());
  if (value == null) {
    if (!at) return null;
    return { from: at.from - 1 >= el.nameTo ? at.from - 1 : at.from, to: at.to, insert: '' };
  }
  // In JSX a value in braces is code, written as it was typed.
  const text = el.jsx && /^\{[\s\S]*\}$/.test(String(value).trim())
    ? `${n}=${String(value).trim()}` : `${n}="${_escAttr(value)}"`;
  if (at) return { from: at.from, to: at.to, insert: text };
  return { from: el.nameTo + _tail(el), to: el.nameTo + _tail(el), insert: ` ${text}` };
}

/** Where a new attribute goes: after the last one, or the tag's name. */
function _tail(el) {
  const last = el.attrs[el.attrs.length - 1];
  return last ? last.to - el.nameTo : 0;
}

/** The change that sets one CSS property in `el`'s style attribute. */
export function setStyle(el, prop, value) {
  const p = String(prop || '').trim().toLowerCase();
  if (!el || !/^-?-?[a-z][a-z0-9-]*$/.test(p)) return null;
  const map = styleOf(el);
  if (!map) return null;
  if (value == null || value === '') delete map[p];
  else map[p] = String(value).replace(/[;"<>{}]/g, '');
  if (el.jsx) {
    const obj = _jsxObject(map);
    return setAttr(el, 'style', obj ? `{${obj}}` : null);
  }
  const text = _styleText(map);
  return setAttr(el, 'style', text ? text : null);
}

/** Whether `el` holds only text, so the panel can edit it as text. */
export function textOnly(state, el) {
  if (!el || !el.closed || el.selfClosing || isVoid(el.tag)) return false;
  const inner = state.doc.sliceString(el.innerFrom, el.innerTo);
  return el.jsx ? !/[<{]/.test(inner) : !/<[a-zA-Z!]/.test(inner);
}

/** The element's text, as the panel shows it. */
export function textOf(state, el) {
  return textOnly(state, el) ? state.doc.sliceString(el.innerFrom, el.innerTo)
    .replace(/&#123;/g, '{').replace(/&#125;/g, '}')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&') : null;
}

/** The change that sets a text-only element's text. */
export function setText(state, el, text) {
  if (!textOnly(state, el)) return null;
  let t = _escText(text);
  if (el.jsx) t = t.replace(/\{/g, '&#123;').replace(/\}/g, '&#125;');
  return { from: el.innerFrom, to: el.innerTo, insert: t };
}

/** The leading spaces of the line `pos` is on. */
function _indentAt(state, pos) {
  const line = state.doc.lineAt(pos);
  return /^[ \t]*/.exec(line.text)[0];
}

/** One level of indent: what the line above a new child already uses, or two spaces. */
function _unit(state, el) {
  const own = _indentAt(state, el.from);
  const first = state.doc.sliceString(el.innerFrom, el.innerTo).split('\n').slice(1)
    .find((l) => l.trim());
  const child = first ? /^[ \t]*/.exec(first)[0] : '';
  return child.length > own.length && child.startsWith(own) ? child.slice(own.length) : '  ';
}

/** `snippet`, indented to sit at `indent`, its own lines kept in shape. */
function _indented(snippet, indent) {
  return String(snippet).trim().split('\n').map((l, i) => (i ? indent + l : l)).join('\n');
}

/**
 * The change that puts `snippet` before, after or inside (at the end of)
 * `target`, on its own line at the right depth. `{changes, anchor}`, where
 * `anchor` is where the new element starts.
 */
export function insert(state, target, place, snippet) {
  if (!target || !snippet) return null;
  const inside = place === 'inside' && target.closed && !target.selfClosing && !isVoid(target.tag);
  const where = inside ? 'inside' : (place === 'before' ? 'before' : 'after');
  const base = _indentAt(state, target.from);
  if (where === 'before') {
    const text = _indented(snippet, base);
    return { changes: { from: target.from, insert: `${text}\n${base}` }, anchor: target.from };
  }
  if (where === 'after') {
    const text = _indented(snippet, base);
    const at = target.to;
    return { changes: { from: at, insert: `\n${base}${text}` }, anchor: at + 1 + base.length };
  }
  // Inside, at the end: on its own line, one step deeper than the element.
  const deeper = base + _unit(state, target);
  const text = _indented(snippet, deeper);
  const innerText = state.doc.sliceString(target.innerFrom, target.innerTo);
  const trimmedEnd = innerText.replace(/\s+$/, '');
  const at = target.innerFrom + trimmedEnd.length;
  const insertText = `\n${deeper}${text}\n${base}`;
  return { changes: { from: at, to: target.innerTo, insert: insertText }, anchor: at + 1 + deeper.length };
}

/** The change that takes `el` out, with the line it leaves empty. */
export function remove(state, el) {
  if (!el) return null;
  const a = state.doc.lineAt(el.from);
  const b = state.doc.lineAt(el.to);
  const alone = !a.text.slice(0, el.from - a.from).trim() && !b.text.slice(el.to - b.from).trim();
  if (alone) return { from: a.from, to: Math.min(b.to + 1, state.doc.length), insert: '' };
  return { from: el.from, to: el.to, insert: '' };
}

/**
 * The change that moves `el` before, after or into `target`, as one change
 * set over the present text, with `anchor` where it lands; null when the move
 * would put it inside itself.
 */
export function move(cm, state, el, target, place) {
  if (!el || !target) return null;
  if (target.from >= el.from && target.to <= el.to) return null;
  const text = state.doc.sliceString(el.from, el.to);
  const gone = remove(state, el);
  if (!gone) return null;
  const first = state.update({ changes: gone });
  const after = first.state;
  const moved = elementFrom(cm, after, first.changes.mapPos(target.from, 1));
  const put = moved && insert(after, moved, place, _dedent(text));
  if (!put) return null;
  const second = cm.state.ChangeSet.of(put.changes, after.doc.length);
  return { changes: first.changes.compose(second), anchor: put.anchor };
}

function _dedent(text) {
  const lines = String(text).split('\n');
  const rest = lines.slice(1).filter((l) => l.trim());
  const cut = rest.length ? Math.min(...rest.map((l) => /^[ \t]*/.exec(l)[0].length)) : 0;
  return [lines[0], ...lines.slice(1).map((l) => l.slice(Math.min(cut, /^[ \t]*/.exec(l)[0].length)))].join('\n');
}

/** How a component, and code the canvas cannot work out, are drawn. */
const CANVAS_CSS = '<style data-pd-css>[data-pd-component]{display:block;border:1px dashed GrayText;'
  + 'border-radius:4px;padding:6px 8px;margin:4px 0;min-height:20px}'
  + '[data-pd-component]::before{content:"<" attr(data-pd-component) ">";display:block;'
  + 'font:600 11px system-ui,sans-serif;color:GrayText;margin-bottom:4px}'
  + '[data-pd-expr]{color:GrayText;font-family:ui-monospace,monospace;font-size:.9em}</style>';

/**
 * The text the canvas draws: each element marked by where it starts in the
 * file (`data-pd`). A Vue file shows its `<template>`'s content, a Svelte file
 * its markup; their scripts and the page's own `on…` handlers stay out, since
 * the canvas draws, it does not run the component. A component (`<Card />`)
 * is drawn as a labelled box around what it was given; a JSX file as the
 * markup it returns.
 */
export function canvasHtml(cm, state, path) {
  const kind = kindOf(path);
  if (kind === 'jsx') return _jsxCanvas(cm, state);
  const doc = state.doc;
  const text = doc.toString();
  const els = elements(cm, state);
  let range = [0, text.length];
  const drop = [];
  if (kind === 'vue') {
    const tpl = els.find((e) => e.tag === 'template');
    if (tpl) range = [tpl.innerFrom, tpl.innerTo];
  }
  if (kind !== 'html') {
    for (const e of els) if (e.tag === 'script' && e.from >= range[0] && e.to <= range[1]) drop.push([e.from, e.to]);
  }
  const cuts = drop.map(([p, to]) => ({ p, to }));
  for (const e of els) {
    if (e.from < range[0] || e.to > range[1]) continue;
    if (drop.some(([x, y]) => e.from >= x && e.to <= y)) continue;
    cuts.push({ p: e.nameTo, s: ` data-pd="${e.from}"${e.component && kind !== 'html' ? ` data-pd-component="${_escAttr(e.rawTag)}"` : ''}` });
    // A page's parser closes only void elements by `/>`: close the rest.
    if (e.selfClosing && !isVoid(e.tag) && text.slice(e.openTo - 2, e.openTo) === '/>') {
      cuts.push({ p: e.openTo - 2, to: e.openTo, s: `></${e.rawTag}>` });
    }
  }
  cuts.sort((x, y) => x.p - y.p);
  let out = '';
  let at = range[0];
  for (const c of cuts) {
    if (c.p < at) continue;
    out += text.slice(at, c.p);
    if (c.s) out += c.s;
    at = c.to != null ? c.to : c.p;
  }
  out += text.slice(at, range[1]);
  if (kind === 'vue' || kind === 'svelte') {
    const styles = els.filter((e) => e.tag === 'style').map((e) => text.slice(e.from, e.to)).join('\n');
    out = `<!doctype html><html><head><meta charset="utf-8">${CANVAS_CSS}${kind === 'vue' ? styles : ''}</head><body>${out}</body></html>`;
  }
  return out;
}

const UNITLESS = /^(opacity|z-index|flex|flex-grow|flex-shrink|font-weight|line-height|order|zoom|orphans|widows|columns|column-count|tab-size|grid-(row|column)(-start|-end)?|aspect-ratio|scale)$/;
const SKIP_PROPS = new Set(['key', 'ref', 'dangerouslySetInnerHTML', 'children']);

/** A JSX file as the page its markup makes: every outermost element, drawn in
 *  order, with the stylesheets it imports linked so the server puts them inline. */
function _jsxCanvas(cm, state) {
  const doc = state.doc;
  const text = doc.toString();
  const tree = _tree(cm, state);
  const roots = [];
  tree.iterate({
    enter: (n) => {
      if (n.name !== 'JSXElement') return undefined;
      roots.push(n.node);
      return false;
    },
  });
  const links = [...text.matchAll(/^\s*import\s+(?:[^'";]*?\s+from\s+)?['"](\.{1,2}\/[^'"]+\.css)['"]/gm)]
    .map((m) => `<link rel="stylesheet" href="${_escAttr(m[1])}">`).join('');
  const body = roots.map((n) => _jsxDraw(state, n)).join('\n');
  return `<!doctype html><html><head><meta charset="utf-8">${CANVAS_CSS}${links}</head><body>${body}</body></html>`;
}

/** The outermost JSX elements under `node`. */
function _outerJsx(node, out) {
  for (let c = node.firstChild; c; c = c.nextSibling) {
    if (c.name === 'JSXElement') out.push(c);
    else _outerJsx(c, out);
  }
  return out;
}

/** One JSX node as HTML. */
function _jsxDraw(state, node) {
  const doc = state.doc;
  if (node.name === 'JSXText') return doc.sliceString(node.from, node.to);
  if (node.name === 'JSXEscape') {
    // `{items.map((i) => <li>{i}</li>)}` draws its markup once; other code
    // shows as itself.
    const inner = _outerJsx(node, []);
    if (inner.length) return inner.map((n) => _jsxDraw(state, n)).join('');
    const code = doc.sliceString(node.from, node.to);
    if (/^\{\s*\/\*[\s\S]*\*\/\s*\}$/.test(code)) return '';
    return `<span data-pd-expr>${_escText(code)}</span>`;
  }
  if (node.name !== 'JSXElement') return '';
  const el = _readJsx(state, node);
  const kids = [];
  for (let c = node.firstChild; c; c = c.nextSibling) {
    if (/^JSX(OpenTag|SelfClosingTag|CloseTag|FragmentTag)$/.test(c.name)) continue;
    kids.push(_jsxDraw(state, c));
  }
  if (!el) return kids.join('');
  if (el.component) {
    return `<div data-pd="${el.from}" data-pd-component="${_escAttr(el.rawTag)}">${kids.join('')}</div>`;
  }
  let attrs = '';
  for (const a of el.attrs) {
    if (SKIP_PROPS.has(a.name) || /^on[A-Z]/.test(a.name)) continue;
    const name = a.name === 'className' ? 'class' : a.name === 'htmlFor' ? 'for' : a.name;
    if (!attrName(name)) continue;
    if (name === 'style') {
      const st = a.expr ? jsxStyle(a.value) : null;
      if (st) {
        // React writes a bare number as pixels, but for the few unitless properties.
        for (const k of Object.keys(st)) if (/^-?\d*\.?\d+$/.test(st[k]) && +st[k] !== 0 && !UNITLESS.test(k)) st[k] += 'px';
        attrs += ` style="${_escAttr(_styleText(st))}"`;
      }
      continue;
    }
    if (a.bare) { attrs += ` ${name}`; continue; }
    if (a.expr) continue;
    attrs += ` ${name}="${a.value.replace(/"/g, '&quot;').replace(/</g, '&lt;')}"`;
  }
  const open = `<${el.tag} data-pd="${el.from}"${attrs}>`;
  return isVoid(el.tag) ? open : `${open}${kids.join('')}</${el.tag}>`;
}

/** The palette: what can be dragged onto the canvas, by group. */
export const PALETTE = Object.freeze([
  { group: 'Layout', items: [
    { id: 'section', label: 'Section', html: '<section>\n  <h2>Section title</h2>\n  <p>Text for this section.</p>\n</section>' },
    { id: 'row', label: 'Row', html: '<div style="display: flex; gap: 16px; align-items: center">\n  <div>First</div>\n  <div>Second</div>\n</div>' },
    { id: 'grid', label: 'Grid', html: '<div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px">\n  <div>One</div>\n  <div>Two</div>\n  <div>Three</div>\n</div>' },
    { id: 'card', label: 'Card', html: '<article style="padding: 16px; border: 1px solid #d0d7de; border-radius: 8px">\n  <h3>Card title</h3>\n  <p>A short description.</p>\n</article>' },
    { id: 'box', label: 'Box', html: '<div>Content</div>' },
  ] },
  { group: 'Text', items: [
    { id: 'h1', label: 'Heading 1', html: '<h1>Heading</h1>' },
    { id: 'h2', label: 'Heading 2', html: '<h2>Heading</h2>' },
    { id: 'p', label: 'Paragraph', html: '<p>A paragraph of text.</p>' },
    { id: 'a', label: 'Link', html: '<a href="#">A link</a>' },
    { id: 'ul', label: 'List', html: '<ul>\n  <li>First item</li>\n  <li>Second item</li>\n</ul>' },
  ] },
  { group: 'Form', items: [
    { id: 'button', label: 'Button', html: '<button type="button">Button</button>' },
    { id: 'input', label: 'Text field', html: '<label>Name <input type="text" name="name"></label>' },
    { id: 'textarea', label: 'Text area', html: '<label>Message <textarea name="message" rows="4"></textarea></label>' },
    { id: 'select', label: 'Choice', html: '<label>Choose <select name="choice">\n  <option>One</option>\n  <option>Two</option>\n</select></label>' },
    { id: 'checkbox', label: 'Checkbox', html: '<label><input type="checkbox" name="agree"> I agree</label>' },
    { id: 'form', label: 'Form', html: '<form>\n  <label>Email <input type="email" name="email"></label>\n  <button type="submit">Send</button>\n</form>' },
  ] },
  { group: 'Media', items: [
    { id: 'img', label: 'Image', html: '<img src="" alt="Describe the image" width="320">' },
    { id: 'video', label: 'Video', html: '<video src="" controls width="320"></video>' },
    { id: 'figure', label: 'Figure', html: '<figure>\n  <img src="" alt="Describe the image" width="320">\n  <figcaption>A caption</figcaption>\n</figure>' },
  ] },
]);

/** A palette item by id. */
export function paletteItem(id) {
  for (const g of PALETTE) for (const it of g.items) if (it.id === id) return it;
  return null;
}

/** The properties the panel offers, by group; each a CSS property. */
export const STYLE_GROUPS = Object.freeze([
  { group: 'Box', props: ['width', 'height', 'margin', 'padding', 'border', 'border-radius', 'background'] },
  { group: 'Layout', props: ['display', 'flex-direction', 'justify-content', 'align-items', 'gap', 'grid-template-columns'] },
  { group: 'Type', props: ['color', 'font-size', 'font-weight', 'line-height', 'text-align'] },
]);

/** Choices for a property beyond what the person types. */
export const KEYWORDS = Object.freeze({
  display: ['block', 'flex', 'grid', 'inline', 'inline-block', 'none'],
  'flex-direction': ['row', 'column'],
  'justify-content': ['flex-start', 'center', 'flex-end', 'space-between', 'space-around'],
  'align-items': ['stretch', 'flex-start', 'center', 'flex-end'],
  'font-weight': ['400', '500', '600', '700'],
  'text-align': ['left', 'center', 'right'],
});

/** The canvas widths a person can pick, in CSS pixels; 0 is the pane's own. */
export const WIDTHS = Object.freeze([
  { id: 'phone', label: 'Phone', px: 390 },
  { id: 'tablet', label: 'Tablet', px: 820 },
  { id: 'desktop', label: 'Desktop', px: 1280 },
  { id: 'fit', label: 'Fit', px: 0 },
]);

/**
 * Colours and sizes a project offers: CSS custom properties from its own
 * stylesheets (`--name: value`), and a Tailwind config's `colors` (named
 * hex values), so the panel can offer them before raw values.
 */
export function projectTokens(files) {
  const out = { colors: [], sizes: [] };
  const seen = new Set();
  for (const [name, text] of Object.entries(files || {})) {
    const src = String(text || '');
    if (/\.css$/i.test(name)) {
      for (const m of src.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;}{]+)/gi)) {
        const v = m[2].trim();
        if (seen.has(m[1])) continue;
        seen.add(m[1]);
        if (/^(#[0-9a-f]{3,8}|rgba?\(|hsla?\(|oklch\()/i.test(v)) out.colors.push({ name: m[1], value: `var(${m[1]})`, shows: v });
        else if (/^-?[\d.]+(px|rem|em)$/.test(v)) out.sizes.push({ name: m[1], value: `var(${m[1]})`, shows: v });
      }
    } else if (/tailwind\.config\.(js|cjs|mjs|ts)$/i.test(name)) {
      for (const m of src.matchAll(/['"]?([a-z][a-z0-9-]*)['"]?\s*:\s*['"](#[0-9a-f]{3,8})['"]/gi)) {
        const key = `tw:${m[1]}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.colors.push({ name: m[1], value: m[2], shows: m[2] });
      }
      for (const m of src.matchAll(/['"]?([a-z0-9][a-z0-9.-]*)['"]?\s*:\s*['"](-?[\d.]+(?:px|rem|em))['"]/gi)) {
        const key = `tw-size:${m[1]}`;
        if (seen.has(key)) continue;
        seen.add(key);
        out.sizes.push({ name: m[1], value: m[2], shows: m[2] });
      }
    }
  }
  return out;
}

/**
 * Markup as JSX: `class` as `className`, `for` as `htmlFor`, a style string
 * as a style object, a void element closed by `/>`, comments out. For the
 * palette's own snippets and a model's draft of a picture, which are plain
 * markup with no code in them.
 */
export function toJsx(html) {
  // Comments out, again until none is left (one cut can join two halves into
  // a new one), and an unclosed opener written as text.
  let text = String(html || '');
  for (let prev = null; prev !== text;) { prev = text; text = text.replace(/<!--[\s\S]*?-->/g, ''); }
  text = text.replace(/<!--/g, '&lt;!--');
  return text
    .replace(/<([a-zA-Z][\w-]*)((?:\s+[^\s=<>/"']+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'<>=`]+))?)*)\s*(\/?)>/g,
      (m, tag, attrs, slash) => {
        const a = attrs
          .replace(/(\s)class\s*=/g, '$1className=')
          .replace(/(\s)for\s*=/g, '$1htmlFor=')
          .replace(/(\s)style\s*=\s*"([^"]*)"/g, (x, sp, css) => {
            const obj = _jsxObject(parseStyle(css));
            return obj ? `${sp}style={${obj}}` : '';
          });
        return slash || isVoid(tag) ? `<${tag}${a} />` : `<${tag}${a}>`;
      });
}

/** A palette snippet as the file's kind writes it. */
export function snippetFor(html, kind) {
  return kind === 'jsx' ? toJsx(html) : String(html || '');
}

const SKIP_DIRS = /(^|\/)(node_modules|dist|build|out|coverage|vendor|\.[^/]+)\//;

function _pascal(name) {
  return String(name).split(/[^A-Za-z0-9]+/).filter(Boolean)
    .map((w) => w[0].toUpperCase() + w.slice(1)).join('');
}

/**
 * The project's own components a file of `kind` can use: every `.vue` file
 * for Vue, `.svelte` for Svelte, and every `.jsx` or `.tsx` file whose name
 * starts with a capital for React, named as the file is, at most `most`.
 * `files` are project-relative paths; `path` is the file being designed.
 */
export function components(files, path, kind, most = 40) {
  if (kind === 'html') return [];
  const want = kind === 'vue' ? /\.vue$/i : kind === 'svelte' ? /\.svelte$/i : /\.[jt]sx$/i;
  const seen = new Map();
  const list = (files || []).map(String).filter((f) => want.test(f) && f !== path && !SKIP_DIRS.test(f)
    && !/\.(test|spec|stories)\.[^.]+$/i.test(f))
    .sort((x, y) => x.split('/').length - y.split('/').length || x.localeCompare(y));
  for (const f of list) {
    const base = f.split('/').pop().replace(/\.[^.]+$/, '');
    if (kind === 'jsx' && !/^[A-Z]/.test(base)) continue;
    const name = kind === 'jsx' ? base : _pascal(base);
    if (!/^[A-Z][A-Za-z0-9]*$/.test(name) || seen.has(name)) continue;
    seen.set(name, { name, path: f });
  }
  return [...seen.values()].sort((x, y) => x.name.localeCompare(y.name)).slice(0, most);
}

/** The path `to` as an import from the file `from`: `./ui/Card.vue`; a JSX
 *  component without its extension, as bundlers take it. */
export function relImport(from, to, kind) {
  const a = String(from).split('/').slice(0, -1);
  const b = String(to).split('/');
  let i = 0;
  while (i < a.length && i < b.length - 1 && a[i] === b[i]) i += 1;
  const up = a.length - i;
  let rel = [...Array(up).fill('..'), ...b.slice(i)].join('/');
  if (!up) rel = `./${rel}`;
  return kind === 'jsx' ? rel.replace(/\.[jt]sx$/i, '') : rel;
}

/**
 * The drop of a project component (`put`, from `insert`) with the import it
 * needs added to the file, as one change: in a Vue file's `<script setup>`
 * (one is added when there is none), a Svelte file's instance script (the
 * same), or after a JSX file's last import. Nothing is added when the file
 * imports the name already.
 */
export function withImport(cm, state, kind, path, comp, put) {
  if (!put || !comp) return put;
  const text = state.doc.toString();
  if (new RegExp(`\\bimport\\s+${comp.name}\\b`).test(text)) return put;
  const line = `import ${comp.name} from '${relImport(path, comp.path, kind)}';`;
  let add = null;
  if (kind === 'vue' || kind === 'svelte') {
    const scripts = elements(cm, state).filter((e) => e.tag === 'script');
    const own = kind === 'vue' ? scripts.find((e) => e.attrs.some((a) => a.name === 'setup'))
      : scripts.find((e) => !/module/.test(attr(e, 'context') || '') && attr(e, 'context') == null);
    if (own) add = { from: own.openTo, insert: `\n${kind === 'svelte' ? '  ' : ''}${line}` };
    else add = { from: 0, insert: `<script${kind === 'vue' ? ' setup' : ''}>\n${kind === 'svelte' ? '  ' : ''}${line}\n</script>\n\n` };
  } else if (kind === 'jsx') {
    let last = null;
    for (let c = _tree(cm, state).topNode.firstChild; c; c = c.nextSibling) if (c.name === 'ImportDeclaration') last = c;
    add = last ? { from: last.to, insert: `\n${line}` } : { from: 0, insert: `${line}\n` };
  }
  if (!add) return put;
  // Both refer to the text as it is: a Vue file's script often comes after
  // its template, so the import can land after the drop.
  const rest = Array.isArray(put.changes) ? put.changes : [put.changes];
  const changes = [add, ...rest].sort((x, y) => x.from - y.from);
  return { changes, anchor: put.anchor + (add.from <= put.anchor ? add.insert.length : 0) };
}
