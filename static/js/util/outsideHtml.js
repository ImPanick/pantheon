// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/util/outsideHtml.js
//
// What markup somebody else wrote may keep once it is drawn inside this page:
// a received mail (`emailLibrary/utils.js`) and the raw HTML a reply, a note
// or a mail draft holds (`markdown.js` `sanitizeAllowedHtml`).
//
// Both sanitisers drop script-capable tags, handlers and URLs themselves. This
// is the rest: the sender's markup stays the sender's. The page finds its own
// parts by class, id and `data-*`, so what is kept is a list: attributes that
// say how text looks, and nothing that names, targets, layers or loads.
//
// One rule for both callers, in a file that imports nothing.

/** Presentation and meaning. No name, no hook, no layer, no request. */
const KEPT_ATTRS = new Set([
  'abbr', 'align', 'alt', 'axis', 'bgcolor', 'border', 'cellpadding', 'cellspacing', 'char',
  'charoff', 'checked', 'cite', 'clear', 'color', 'cols', 'colspan', 'compact', 'controls',
  'coords', 'datetime', 'decoding', 'dir', 'disabled', 'download', 'face', 'frame', 'headers', 'height',
  'hidden', 'href', 'hreflang', 'hspace', 'lang', 'loading', 'noshade', 'nowrap', 'open',
  'placeholder', 'readonly', 'rel', 'reversed', 'role', 'rowspan', 'rows', 'rules', 'scope',
  'shape', 'size', 'sizes', 'span', 'start', 'style', 'summary', 'target', 'title', 'type',
  'valign', 'value', 'vspace', 'width', 'x-apple-data-detectors',
]);

/** Out of the flow, over whatever is there. */
const LAYER_PROPS = new Set(['position', 'z-index']);

// A declaration that loads something (`url(…)` and the functions that take the
// same), or that is spelled so a reader of its text cannot say what it is: a
// CSS escape or a comment inside a property's name is still that property.
const UNREADABLE_OR_LOADS = /\\|\/\*|(?:url|image|image-set|cross-fade|src|element)\(/i;

/**
 * An inline style without the declarations that lift an element out of the
 * text, load something, or hide what they are. `drop` names more properties
 * the caller takes out.
 */
export function outsideStyle(style, drop = []) {
  return String(style || '').split(';').map((d) => d.trim()).filter((decl) => {
    if (!decl || UNREADABLE_OR_LOADS.test(decl)) return false;
    const prop = decl.split(':', 1)[0].trim().toLowerCase();
    return !LAYER_PROPS.has(prop) && !drop.includes(prop);
  }).join('; ');
}

/**
 * The value attribute `name` keeps on an outside element, or `null` when it
 * goes. `opts.classes` says which class names the caller has a use for
 * (`(token) => boolean`), `opts.attrs` which attributes beyond the list
 * (`{name: (value) => boolean}`), and `opts.media` the tags that may name the
 * file they show (a `Set` of upper-case tag names).
 */
export function outsideAttribute(tagName, name, value, opts = {}) {
  const n = String(name).toLowerCase();
  const extra = opts.attrs && Object.prototype.hasOwnProperty.call(opts.attrs, n) ? opts.attrs[n] : null;
  if (extra) return extra(String(value)) ? value : null;
  if (n === 'class') {
    const kept = String(value).split(/\s+/).filter((c) => c && opts.classes && opts.classes(c));
    return kept.length ? kept.join(' ') : null;
  }
  if (n === 'src') {
    return opts.media && opts.media.has(String(tagName).toUpperCase()) ? value : null;
  }
  return KEPT_ATTRS.has(n) || n.startsWith('aria-') ? value : null;
}

/** Apply `outsideAttribute` to every attribute of one parsed element. */
export function quietOutsideElement(el, opts = {}) {
  for (const attr of [...el.attributes]) {
    const kept = outsideAttribute(el.tagName, attr.name, attr.value, opts);
    if (kept === null) el.removeAttribute(attr.name);
    else if (kept !== attr.value) el.setAttribute(attr.name, kept);
  }
}
