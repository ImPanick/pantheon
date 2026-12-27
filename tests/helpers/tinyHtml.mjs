// SPDX-License-Identifier: AGPL-3.0-or-later
//
// A `<template>` that parses, for a test under bare node.
//
// `markdown.js`'s `sanitizeAllowedHtml` walks a parsed fragment, and the stub
// `installMarkdownDom` gives it holds a string and no elements, so nothing the
// walk does is seen. This parses well-formed markup into the few members the
// walk uses (`tagName`, `attributes`, `childNodes`, `remove`, `replaceWith`)
// and writes it back out. It is not an HTML parser: no implied tags, no
// foreign content, no error recovery.

const VOID = new Set(['AREA', 'BASE', 'BR', 'COL', 'EMBED', 'HR', 'IMG', 'INPUT', 'LINK', 'META', 'SOURCE', 'TRACK', 'WBR']);
const TOKEN = /<!--[\s\S]*?-->|<\/([a-z][\w-]*)\s*>|<([a-z][\w-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>|[^<]+|</gi;
const ATTR = /([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;

const decode = (s) => s.replace(/&(lt|gt|quot|#39|amp);/g, (_m, n) => ({ lt: '<', gt: '>', quot: '"', '#39': "'", amp: '&' })[n]);
const text = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const value = (s) => s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

class El {
  constructor(tagName) { this.tagName = tagName; this.attributes = []; this.childNodes = []; this.parentNode = null; }
  append(n) { n.parentNode = this; this.childNodes.push(n); }
  getAttribute(name) { const a = this.attributes.find((x) => x.name === name); return a ? a.value : null; }
  setAttribute(name, v) {
    const a = this.attributes.find((x) => x.name === name);
    if (a) a.value = String(v); else this.attributes.push({ name, value: String(v) });
  }
  removeAttribute(name) { this.attributes = this.attributes.filter((x) => x.name !== name); }
  remove() { this.replaceWith(); }
  replaceWith(...nodes) {
    if (!this.parentNode) return;
    const kids = this.parentNode.childNodes;
    nodes.forEach((n) => { n.parentNode = this.parentNode; });
    kids.splice(kids.indexOf(this), 1, ...nodes);
    this.parentNode = null;
  }
  querySelectorAll() {
    return this.childNodes.flatMap((n) => (n instanceof El ? [n, ...n.querySelectorAll('*')] : []));
  }
  get innerHTML() {
    return this.childNodes.map((n) => {
      if (!(n instanceof El)) return text(n.data);
      const tag = n.tagName.toLowerCase();
      const attrs = n.attributes.map((a) => ` ${a.name}="${value(a.value)}"`).join('');
      return `<${tag}${attrs}>${VOID.has(n.tagName) ? '' : `${n.innerHTML}</${tag}>`}`;
    }).join('');
  }
}

export function parse(html) {
  const root = new El('#fragment');
  let at = root;
  for (const m of String(html).matchAll(TOKEN)) {
    if (m[1]) {
      let up = at;
      while (up !== root && up.tagName !== m[1].toUpperCase()) up = up.parentNode;
      if (up !== root) at = up.parentNode;
    } else if (m[2]) {
      const el = new El(m[2].toUpperCase());
      for (const a of m[3].matchAll(ATTR)) {
        if (el.getAttribute(a[1].toLowerCase()) === null) el.setAttribute(a[1].toLowerCase(), decode(a[2] ?? a[3] ?? a[4] ?? ''));
      }
      at.append(el);
      if (!VOID.has(el.tagName)) at = el;
    } else if (!m[0].startsWith('<!--')) {
      at.append({ data: decode(m[0]) });
    }
  }
  return root;
}

/** `document.createElement('template')`, parsing. */
export function template() {
  return {
    content: new El('#fragment'),
    set innerHTML(v) { this.content = parse(v); },
    get innerHTML() { return this.content.innerHTML; },
  };
}
