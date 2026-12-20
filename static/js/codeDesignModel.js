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
//     (`move` as a change set).

export const DESIGNABLE = /\.(html?|xhtml|vue|svelte)$/i;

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

/** One element, read off an `Element` node. */
function _read(state, node) {
  const doc = state.doc;
  const open = node.getChild('OpenTag') || node.getChild('SelfClosingTag');
  if (!open) return null;
  const nameNode = open.getChild('TagName');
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
    attrs,
  };
}

/** Every element of the page, in document order. */
export function elements(cm, state) {
  const out = [];
  _tree(cm, state).iterate({
    enter: (n) => {
      if (n.name !== 'Element') return;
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
      if (n.name === 'Element' && n.from === from) { found = _read(state, n.node); return false; }
      return undefined;
    },
  });
  return found;
}

/** The innermost element `pos` sits in, or null. */
export function elementAt(cm, state, pos) {
  for (let n = _tree(cm, state).resolveInner(pos, -1); n; n = n.parent) {
    if (n.name === 'Element') return _read(state, n);
  }
  for (let n = _tree(cm, state).resolveInner(pos, 1); n; n = n.parent) {
    if (n.name === 'Element') return _read(state, n);
  }
  return null;
}

/** The value of `name` on `el`, or null when it has none. */
export function attr(el, name) {
  const a = el && el.attrs.find((x) => x.name.toLowerCase() === String(name).toLowerCase());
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
  const n = attrName(name);
  if (!el || !n) return null;
  const at = el.attrs.find((a) => a.name.toLowerCase() === n.toLowerCase());
  if (value == null) {
    if (!at) return null;
    return { from: at.from - 1 >= el.nameTo ? at.from - 1 : at.from, to: at.to, insert: '' };
  }
  const text = `${n}="${_escAttr(value)}"`;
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
  const map = parseStyle(attr(el, 'style'));
  if (value == null || value === '') delete map[p];
  else map[p] = String(value).replace(/[;"<>{}]/g, '');
  const text = _styleText(map);
  return setAttr(el, 'style', text ? text : null);
}

/** Whether `el` holds only text, so the panel can edit it as text. */
export function textOnly(state, el) {
  if (!el || !el.closed || el.selfClosing || isVoid(el.tag)) return false;
  const inner = state.doc.sliceString(el.innerFrom, el.innerTo);
  return !/<[a-zA-Z!]/.test(inner);
}

/** The element's text, as the panel shows it. */
export function textOf(state, el) {
  return textOnly(state, el) ? state.doc.sliceString(el.innerFrom, el.innerTo)
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&') : null;
}

/** The change that sets a text-only element's text. */
export function setText(state, el, text) {
  if (!textOnly(state, el)) return null;
  return { from: el.innerFrom, to: el.innerTo, insert: _escText(text) };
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

/**
 * The text the canvas draws: each element marked by where it starts in the
 * file (`data-pd`). A Vue file shows its `<template>`'s content, a Svelte file
 * its markup; their scripts and the page's own `on…` handlers stay out, since
 * the canvas draws, it does not run the component.
 */
export function canvasHtml(cm, state, path) {
  const doc = state.doc;
  const text = doc.toString();
  const kind = /\.vue$/i.test(path) ? 'vue' : /\.svelte$/i.test(path) ? 'svelte' : 'html';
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
  const marks = [];
  for (const e of els) {
    if (e.from < range[0] || e.to > range[1]) continue;
    if (drop.some(([a, b]) => e.from >= a && e.to <= b)) continue;
    marks.push([e.nameTo, ` data-pd="${e.from}"`]);
  }
  let out = '';
  let at = range[0];
  const cuts = [...marks.map(([p, s]) => ({ p, s })), ...drop.map(([a, b]) => ({ p: a, to: b }))]
    .sort((x, y) => x.p - y.p);
  for (const c of cuts) {
    if (c.p < at) continue;
    out += text.slice(at, c.p);
    if (c.to != null) at = c.to;
    else { out += c.s; at = c.p; }
  }
  out += text.slice(at, range[1]);
  if (kind === 'vue' || kind === 'svelte') {
    const styles = els.filter((e) => e.tag === 'style').map((e) => text.slice(e.from, e.to)).join('\n');
    out = `<!doctype html><html><head><meta charset="utf-8">${kind === 'vue' ? styles : ''}</head><body>${out}</body></html>`;
  }
  return out;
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
    }
  }
  return out;
}
