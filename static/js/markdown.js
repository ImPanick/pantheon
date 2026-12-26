// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/markdown.js

/**
 * Markdown rendering and content processing utilities
 */

import uiModule from './ui.js';
import { splitTableRow } from './markdown/tableRow.js';
import { buildLists, applyCallouts, extractFootnotes, tableAlignments, markHighlights, codeFileName, wantsLineNumbers, lineGutter } from './markdown/extras.js';
import { normalizeCodeFences, replaceFencedBlocks, dropStrayFirstLineSpace } from './markdown/fences.js';
import { applyMermaidTheme, documentScheme } from './markdown/mermaidTheme.js';
import { parseChartSpec, chartHtml } from './markdown/charts.js';
// `B1996`: KaTeX's loader and the renderer for deferred math, in a module that
// a research report page imports on its own.
import { _loadScript, ensureKatex, renderMath, KATEX_CSS, MATH_PENDING_CLASS } from './markdown/math.js';
import { replaceEmojiShortcodes, hasEmojiShortcode } from './emojiShortcodes.js';
import { playIcon } from './icons.js';
import { langIcon } from './langIcons.js';
import { quietOutsideElement } from './util/outsideHtml.js';

var escapeHtml = uiModule.esc;

// Mermaid and KaTeX are vendored under /static/lib and fetched on first use.
// Loading them from <head> cost every session ~985 KB on the wire even though
// most chats never contain a diagram or a formula. Both loaders memoise the
// *promise* rather than the resolved library, so concurrent callers share one
// fetch and a double trigger cannot start two loads. A failed load clears the
// memo so the next diagram/formula retries instead of being poisoned forever.
// KaTeX's half, `ensureKatex` and its sources, is in `markdown/math.js`.
const MERMAID_SRC = '/static/lib/mermaid.min.js';

// Code block tools (`P5-06`'s header row): wrap, download, and a fold on a
// very long block. The handlers are `chat.js`'s, by class, like copy/edit/run.
const FOLD_LINES = 40;
const CODE_WRAP_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M3 12h15a3 3 0 0 1 0 6h-4"/><polyline points="16 16 14 18 16 20"/><path d="M3 18h7"/></svg>';
const CODE_SAVE_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
// Open in the Code window: a folder with an arrow into it.
const CODE_IDE_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="12 10 15 13 12 16"/><line x1="8" y1="13" x2="15" y2="13"/></svg>';
const SNIPPET_EXT = {
  python: 'py', py: 'py', javascript: 'js', js: 'js', typescript: 'ts', ts: 'ts', jsx: 'jsx', tsx: 'tsx',
  bash: 'sh', sh: 'sh', shell: 'sh', zsh: 'sh', powershell: 'ps1', ps1: 'ps1', pwsh: 'ps1',
  html: 'html', css: 'css', scss: 'scss', json: 'json', yaml: 'yml', yml: 'yml', toml: 'toml',
  xml: 'xml', sql: 'sql', go: 'go', rust: 'rs', rs: 'rs', java: 'java', kotlin: 'kt', c: 'c',
  cpp: 'cpp', 'c++': 'cpp', csharp: 'cs', cs: 'cs', ruby: 'rb', rb: 'rb', php: 'php', swift: 'swift',
  markdown: 'md', md: 'md', diff: 'diff', dockerfile: 'Dockerfile', makefile: 'Makefile', lua: 'lua',
  r: 'r', dart: 'dart', ini: 'ini', env: 'env', mermaid: 'mmd', chart: 'json',
};

/** The file a block downloads as when its fence names none. */
export function snippetName(lang) {
  const ext = SNIPPET_EXT[String(lang || '').toLowerCase()] || 'txt';
  return /^[A-Z]/.test(ext) ? ext : `snippet.${ext}`;
}

/** A diagram's own tools: its source, copied or shown, and the drawing saved as SVG. */
function mermaidTools(raw) {
  return '<div class="mermaid-tools code-block-actions">'
    + '<button type="button" class="code-tool mermaid-show-source" aria-pressed="false" title="Show the diagram\'s source">Source</button>'
    + `<button type="button" class="code-tool copy-code" data-code="${escapeHtml(raw)}" title="Copy the diagram's source" aria-label="Copy the diagram's source">`
    + '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg></button>'
    + `<button type="button" class="code-tool mermaid-save" title="Download as SVG" aria-label="Download as SVG">${CODE_SAVE_ICON}</button>`
    + '</div>';
}

// KaTeX has no entity syntax: it reads a bare "&" as an alignment marker and
// errors out on anything that is not a valid column break, so "a &lt; b" comes
// back as a red .katex-error instead of a formula. mdToHtml escapes the whole
// string before the math pass, which leaves two spellings of the same
// character at the delimiters — a typed "<" arrives as "&lt;", while a typed
// "&lt;" arrives as "&amp;lt;" — and both have to reach KaTeX as "<".
//
// One alternation, longest form first, so nothing this writes is scanned
// again. Chained .replace() calls cannot do it: unescaping "&amp;" first lets
// the next pass eat the "&lt;" it just produced (the double-unescape CodeQL
// flags), and unescaping it last leaves the entity spelling intact and breaks
// the render. The code-block pass upstream keeps its chained order on purpose
// — Markdown does not decode entities inside code, so "&lt;" there is meant to
// stay visible.
const MATH_SOURCE_ENTITY_RE = /&amp;(?:lt|gt|amp|quot|#39);|&lt;|&gt;|&amp;/g;
const MATH_SOURCE_ENTITIES = {
  '&amp;lt;': '<',
  '&amp;gt;': '>',
  '&amp;amp;': '&',
  '&amp;quot;': '"',
  '&amp;#39;': "'",
  '&lt;': '<',
  '&gt;': '>',
  '&amp;': '&',
};

function decodeMathSource(text) {
  return String(text).replace(MATH_SOURCE_ENTITY_RE, (entity) => MATH_SOURCE_ENTITIES[entity]);
}

let _mermaidPromise = null;
// The `color-scheme` the loaded Mermaid was last themed for (`B872`).
let _mermaidScheme = null;
// `B885`. The observer that notices a palette change, the scheme it last saw,
// and the note it leaves for the next draw.
let _schemeWatcher = null;
let _watchedScheme = null;
let _schemeMoved = false;
// What a drawn diagram carries: its own source, because `mermaid.run` replaces
// the <pre>'s content with the SVG and the text is gone otherwise, and the
// scheme it was drawn in, so a re-draw touches only the diagrams that are
// actually out of date.
const MERMAID_SRC_ATTR = 'data-mermaid-src';
const MERMAID_SCHEME_ATTR = 'data-mermaid-scheme';
let _mathFlushScheduled = false;

/**
 * Load Mermaid on first use and theme it for the palette that is up.
 *
 * `B872`. This call used to be `initialize({ startOnLoad: false, theme:
 * 'dark', securityLevel: 'loose' })` with the theme name written in, once, for
 * every diagram this product draws. Four of the sixteen shipped palettes are
 * light, and on those the dark theme drew light-grey arrows onto a near-white
 * panel at 1.17-1.29:1. The decision moved to `markdown/mermaidTheme.js` so
 * that every caller gets it from one place (`Law 13`) rather than each working
 * around it with a per-diagram directive. `B872` stated a caller count, and
 * it was wrong the day it was written and again when it was corrected
 * (`B1503`), so no count is kept here: every caller draws through
 * `renderMermaid`, which is the claim that matters, and
 * `git grep "renderMermaid(" -- static/js` lists them.
 */
export function ensureMermaid() {
  return (_mermaidPromise ??= _loadScript(MERMAID_SRC)
    .then(() => {
      if (!window.mermaid) throw new Error('mermaid global missing after load');
      _themeMermaid(window.mermaid);
      return window.mermaid;
    })
    .catch((err) => {
      _mermaidPromise = null;
      throw err;
    }));
}

/**
 * Apply the current palette's Mermaid theme, at most once per palette.
 *
 * Called on load and again before every render, because a person can change
 * palette long after the bundle landed and the next diagram they draw should
 * come out in the theme they are looking at. Guarded by the scheme it last
 * applied so the steady state is no work at all: `applyMermaidTheme` costs two
 * `initialize` calls (the second carries the stroke colour read back out of
 * the first), and doing that per diagram would be two per render forever.
 *
 * `B885` made the second half of this true as well: a diagram already on the
 * page is re-drawn when the scheme moves. See `_undrawStale` and `_watchScheme`.
 */
function _themeMermaid(mermaid) {
  const scheme = documentScheme();
  if (scheme === _mermaidScheme) return;
  applyMermaidTheme(mermaid, scheme);
  _mermaidScheme = scheme;
}

/**
 * Remember what a diagram was drawn from, and which scheme it was drawn in.
 *
 * `B885`. `mermaid.run` reads the <pre>'s `innerHTML`, entity-decodes it and
 * then overwrites it with the SVG, so after the first draw the diagram's own
 * source no longer exists anywhere on the page: nothing can re-draw it. This
 * puts it back within reach for one attribute per diagram — measured on the
 * diagrams this product generates, 202 to 1685 bytes each.
 *
 * It runs here, inside `renderMermaid`, and not where the markup is built,
 * because the markup is built in two places — `mdToHtml` below and
 * `tasks.js`'s `_showWorkflowDiagram` for `P8-34`'s workflow card — and drawn
 * from callers across the frontend (`chat.js`'s `handleChatSubmit`,
 * `chatRenderer.js`'s `addMessage`, `document.js`'s
 * `_setMarkdownPreviewActive`, `group.js`'s `_streamToHolder`,
 * `slashCommands.js`'s `typewriterReply`, `_showWorkflowDiagram`, and
 * `_watchScheme` here). All of them draw through this one function
 * (`Law 13`), so this is the only place that sees every diagram exactly once.
 *
 * Defensive about `setAttribute` on purpose: `renderMermaid` is handed
 * whatever a caller's `querySelectorAll` returned, and the older tests in
 * `tests/test_markdown_lazy_lib_loading_js.py` hand it element stubs with no
 * attribute API at all. A diagram that cannot carry its source simply does not
 * get re-drawn later, which is the behaviour before this row.
 */
function _stashDiagramSource(nodes, scheme) {
  nodes.forEach((node) => {
    if (!node || typeof node.setAttribute !== 'function'
        || typeof node.getAttribute !== 'function') return;
    const held = node.getAttribute(MERMAID_SRC_ATTR);
    if (held === null || held === undefined) {
      node.setAttribute(MERMAID_SRC_ATTR, node.textContent || '');
    }
    node.setAttribute(MERMAID_SCHEME_ATTR, scheme || '');
  });
}

/**
 * The diagrams on the page that were drawn in a scheme that is no longer up.
 *
 * Filtered in JavaScript rather than folded into the selector: the scheme is
 * whatever `color-scheme` the palette wrote onto `<html>`, and interpolating
 * that into a selector string would be a selector built from a value this
 * module does not control.
 */
function _staleDiagrams(scheme) {
  const doc = typeof document !== 'undefined' ? document : null;
  if (!doc || typeof doc.querySelectorAll !== 'function') return [];
  const marked = doc.querySelectorAll(
    'pre.mermaid[data-processed][' + MERMAID_SRC_ATTR + ']'
  );
  return [...marked].filter((node) => (
    node && typeof node.getAttribute === 'function'
    && typeof node.removeAttribute === 'function'
    && node.getAttribute(MERMAID_SCHEME_ATTR) !== scheme
  ));
}

/**
 * Un-draw every diagram that is in a scheme that is no longer up.
 *
 * `B885`. `mermaid.run` skips anything carrying `data-processed`, so before
 * this a palette switch re-themed only the diagrams drawn after it: switching
 * from a dark palette to a light one left every diagram already in the
 * conversation drawing `lightgrey` arrows onto a near-white panel at
 * **1.17-1.29:1**, and switching the other way left `#666` arrows on a dark
 * panel at **2.16-3.45:1**, eight of the twelve dark palettes under the 3:1
 * floor. The text inside the boxes survives both directions (10.17:1 and
 * 18.10:1 on the node fill, 11.06:1 and 21.00:1 on an edge label's own chip)
 * because that ink sits on ink the same theme chose. The damage is exactly the
 * strokes drawn onto the panel — which is why the fix is to draw them again
 * and not to patch the panel underneath them.
 *
 * Putting the source back and clearing the mark is the whole of it: the next
 * `mermaid.run` then treats them as diagrams it has not seen.
 *
 * **What this costs, and when.** Only when the `color-scheme` moves. Twelve of
 * the sixteen palettes are dark and four are light, so 60% of the 240 ordered
 * palette switches cost nothing here at all; a cross-scheme switch re-draws N
 * diagrams. Measured on the vendored 11.17.2 bundle under node, `mermaid.parse`
 * alone — the grammar half of a draw, without layout or DOM — costs 5.68 ms for
 * a 4-node flowchart, 8.57 ms for 12 nodes and 15.67 ms for 30, so a
 * conversation holding thirty diagrams pays at least a fifth of a second on an
 * explicit settings action, and nothing at all while somebody drags a colour
 * picker within one scheme.
 *
 * The alternative was restyling the drawn SVGs in place. Mermaid emits its
 * theme as a `<style>` block inside each SVG: **575 CSS declarations across its
 * diagram stylesheets take their value from a theme variable**, drawing on 183
 * of them. Restyling in place means this repository owning a second copy of
 * that, keyed to upstream's selectors and re-checked at every bump — the ink
 * set in two places, `Law 13` with a 575-declaration price tag. Re-drawing
 * costs milliseconds and owns nothing.
 */
function _undrawStale(scheme) {
  const stale = _staleDiagrams(scheme);
  stale.forEach((node) => {
    node.textContent = node.getAttribute(MERMAID_SRC_ATTR) || '';
    node.removeAttribute('data-processed');
  });
  return stale;
}

/**
 * Notice the palette changing.
 *
 * `theme.js`'s `applyColors` and the two first-paint scripts all write `color-scheme` as
 * an INLINE declaration on `<html>` — the same fact `documentScheme()` reads,
 * which is why this watches the `style` attribute of one element rather than
 * asking every palette writer to announce itself. No new event and no second
 * list of palette writers to keep in step (`Law 14`).
 *
 * It keeps its own `_watchedScheme` rather than comparing against
 * `_mermaidScheme`: an ordinary render moves `_mermaidScheme` as a side effect
 * of drawing a NEW diagram, and a watcher that trusted it would decide the
 * switch had already been dealt with and leave every older diagram stale.
 *
 * Installed on the first draw rather than at module load: a page with no
 * diagram on it observes nothing. The callback's first act is a string compare,
 * so the inline-style writes that are not palette changes — `applyUiScale`,
 * `applyFontDensity` and `applyBgPattern` all write to the same element — cost
 * one comparison each.
 */
function _watchScheme() {
  if (_schemeWatcher || typeof MutationObserver !== 'function') return;
  const root = typeof document !== 'undefined' && document.documentElement;
  if (!root) return;
  _watchedScheme = documentScheme();
  _schemeWatcher = new MutationObserver(() => {
    const scheme = documentScheme();
    if (scheme === _watchedScheme) return;
    _watchedScheme = scheme;
    _schemeMoved = true;
    renderMermaid();
  });
  _schemeWatcher.observe(root, { attributes: true, attributeFilter: ['style'] });
}

// `B1996`. `ensureKatex` and `renderMath` are `markdown/math.js`'s; the chat's
// callers keep reaching them here.
export { ensureKatex, renderMath };

// mdToHtml() is synchronous and its callers insert the returned string into the
// DOM themselves, so the placeholders are usually not attached yet when this
// fires. Loading first and scanning afterwards covers that gap: by the time
// KaTeX is in, the caller's innerHTML assignment has long since happened.
//
// setTimeout, not requestAnimationFrame: this has nothing to do with paint, and
// rAF is throttled to a stop in a background tab (and never fires at all in a
// headless browser), which would leave math untypeset until the tab is focused.
function _scheduleMathFlush() {
  if (_mathFlushScheduled) return;
  _mathFlushScheduled = true;
  setTimeout(() => {
    _mathFlushScheduled = false;
    ensureKatex()
      .then(() => renderMath(document))
      .catch((e) => console.warn('KaTeX load error:', e));
  }, 0);
}

function safeLinkUrl(rawUrl) {
  const url = String(rawUrl || '').trim();
  if (url.startsWith('#')) {
    return /^#[A-Za-z0-9_-]*$/.test(url) ? url : '';
  }
  try {
    const parsed = new URL(url, window.location.origin);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return parsed.href;
    }
  } catch (_) {
    return '';
  }
  return '';
}

function linkHtml(text, url) {
  const safeUrl = safeLinkUrl(url);
  const safeText = escapeHtml(text);
  if (!safeUrl) return safeText;
  if (safeUrl.startsWith('#')) {
    return `<a href="${safeUrl}" class="chat-link">${safeText}</a>`;
  }
  return `<a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">${safeText}</a>`;
}

// How to treat images from hosts the user did not choose (P16-08). Fetched
// once per page from /api/img/mode; until it answers we assume `ask`, which is
// the safe direction to be wrong in.
let _remoteImageMode = 'ask';
export function setRemoteImageMode(mode) {
  if (mode === 'ask' || mode === 'proxy' || mode === 'block') _remoteImageMode = mode;
}

function _isSameOrigin(href) {
  try { return new URL(href, window.location.origin).origin === window.location.origin; }
  catch (_) { return false; }
}

/**
 * The remote address inside one of this app's own `/api/img?u=…` links, or
 * `null` when `href` is not one. The proxy is what a press on *Load image*
 * uses; a text that names it directly asks for the same remote picture, so it
 * is treated as that picture and waits for the same press.
 */
function _proxiedImageUrl(href) {
  try {
    const parsed = new URL(href, window.location.origin);
    if (parsed.origin !== new URL(window.location.origin).origin) return null;
    if (!/\/api\/img\/*$/.test(decodeURIComponent(parsed.pathname))) return null;
    return parsed.searchParams.get('u') || '';
  } catch (_) {
    return null;
  }
}

function imageHtml(alt, url, title) {
  const named = safeLinkUrl(url);
  const proxiedUrl = named ? _proxiedImageUrl(named) : null;
  const safeUrl = proxiedUrl === null ? named : safeLinkUrl(proxiedUrl);
  if (!safeUrl || safeUrl.startsWith('#')) return escapeHtml(alt || '');
  const safeAlt = escapeHtml(alt || '');
  const safeTitle = title ? ` title="${escapeHtml(title)}"` : '';

  // Our own images load as they always did.
  if (_isSameOrigin(safeUrl)) {
    return `<img src="${escapeHtml(safeUrl)}" alt="${safeAlt}"${safeTitle} loading="lazy" decoding="async">`;
  }

  // Everything else came from content the reader did not write — model output,
  // a RAG document, an email. Loading it announces, to a host nobody chose,
  // that they opened it. That is what a tracking pixel is, and mail is full of
  // them. The CSP no longer permits it directly; these two paths are the whole
  // remaining surface.
  let host = '';
  try { host = new URL(safeUrl).host; } catch (_) { host = 'another site'; }
  const proxied = '/api/img?u=' + encodeURIComponent(safeUrl);

  if (_remoteImageMode === 'block') {
    return `<span class="remote-img-blocked" title="${escapeHtml(safeUrl)}">`
      + `Image from ${escapeHtml(host)} (remote images are off)</span>`;
  }
  if (_remoteImageMode === 'proxy') {
    return `<img src="${escapeHtml(proxied)}" alt="${safeAlt}"${safeTitle} loading="lazy" decoding="async">`;
  }
  // ask — the default. Nothing leaves the machine until someone clicks.
  return `<button type="button" class="remote-img-ask" data-remote-src="${escapeHtml(proxied)}" `
    + `data-remote-alt="${safeAlt}" title="${escapeHtml(safeUrl)}">`
    + `Load image from ${escapeHtml(host)}</button>`;
}

function _isModelEndpointUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || ''), window.location.origin);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return false;
    const path = parsed.pathname.replace(/\/+$/, '');
    return path === '/v1';
  } catch (_) {
    return false;
  }
}

/**
 * Sanitize the raw-HTML fragments that mdToHtml deliberately preserves from
 * the source text — <details> blocks (collapsible agent output) and <a> tags
 * (emitted by the markdown link pass). Those fragments are later restored
 * verbatim into innerHTML, so without scrubbing them a model — or any content
 * routed through here — could smuggle in an `<img onerror=...>`, an
 * `<a href="javascript:...">`, an `onmouseover=` handler, etc. and execute
 * script in the authenticated page (DOM XSS).
 *
 * Parsing into a <template> is inert: assigning to template.innerHTML neither
 * fetches resources nor runs scripts, so we can walk the resulting tree,
 * drop script-capable elements, and strip event-handler attributes and
 * dangerous URL schemes before the (now safe) fragment is handed back.
 */
const _ALLOWED_HTML_BAD_TAGS = new Set([
  'SCRIPT', 'IFRAME', 'OBJECT', 'EMBED', 'LINK', 'META',
  'STYLE', 'BASE', 'FORM', 'NOSCRIPT', 'TEMPLATE', 'DIALOG',
  // Foreign-content roots. SVG/MathML have their own parser rules and are a
  // classic mutation-XSS vehicle — e.g. an SVG-namespaced <script>, whose
  // `tagName` is the lower-case 'script' and would slip a name check that
  // assumed HTML's upper-casing. They aren't needed in the <details>/<a>
  // fragments we preserve, so drop the whole subtree.
  'SVG', 'MATH',
]);
const _ALLOWED_HTML_URL_ATTRS = new Set([
  'href', 'src', 'srcset', 'xlink:href', 'action', 'formaction', 'background', 'poster',
]);

function _compactUrlSchemeValue(value) {
  return String(value || '').replace(/[\u0000-\u0020\u007f-\u009f]+/g, '').toLowerCase();
}

function _isDangerousUrl(value) {
  return /^(javascript|vbscript|data):/.test(_compactUrlSchemeValue(value));
}

function _isDangerousSrcset(value) {
  return String(value || '').split(',').some(candidate => _isDangerousUrl(candidate));
}

// What of a fragment's own names stays (`util/outsideHtml.js`). A class, an id
// or a `data-*` is how this page finds its own parts, and a fragment is written
// by a model, another person or a mail: it keeps the names this file and the
// mail composer write into one, no others.
const _FRAGMENT_KEEPS = Object.freeze({
  classes: (c) => /^(?:chat-link|remote-img-ask|remote-img-blocked|email-quoted-history|nohighlight|language-[\w+#.-]+|gmail_[\w-]+|task-(?:item|done|check|text)|emoji(?:-sys)?|hljs(?:-[\w-]+)?|md-(?:callout[\w-]*|chart[\w-]*|fnref|footnotes)|has-gutter|code-gutter|code-block-(?:header|lang|file|note))$/.test(c),
  attrs: Object.freeze({
    'data-remote-src': (v) => v.startsWith('/api/img?u='),
    'data-remote-alt': () => true,
    contenteditable: (v) => v === 'false',
    name: () => true,                       // an `<a>`'s, by the time it is asked
  }),
  media: new Set(['IMG', 'VIDEO', 'AUDIO', 'SOURCE']),
});

// Where a fragment stands is the page's to say, so of a style only what draws
// its own words stays: a list, as with the names above.
const _KEPT_CSS_RE = /^(?:color|background(?:-color)?|font(?:-[a-z]+)*|text-[a-z-]+|line-height|letter-spacing|word-(?:break|spacing|wrap)|overflow-wrap|white-space|vertical-align|direction|display|(?:row-|column-)?gap|justify-content|align-items|table-layout|float|box-shadow|list-style(?:-[a-z]+)*|(?:margin|padding|border)(?:-[a-z]+)*|(?:min-|max-)?(?:width|height)|--em)$/;

const _SHADOW_REACH = 64;   // px
function _keptShadow(value) {
  const lengths = value.replace(/\b(?:rgba?|hsla?|var)\([^)]*\)|#[0-9a-f]+/gi, ' ').match(/[\d.]+(?:e[+-]?\d+)?[a-z%]*/gi) || [];
  return lengths.every((n) => /^[\d.]+(?:px)?$/i.test(n) && parseFloat(n) <= _SHADOW_REACH);
}

/** The declarations of a `style` value that only change how its own text looks. */
function _keptCss(css) {
  return String(css || '').split(';').map((decl) => {
    const at = decl.indexOf(':');
    const prop = decl.slice(0, Math.max(at, 0)).trim().toLowerCase();
    const value = decl.slice(at + 1).trim();
    if (!value || !_KEPT_CSS_RE.test(prop)) return '';
    // The one `url()`: this app's own drawing of an emoji (`_emojiImg`).
    if (prop === '--em') return /^url\((['"]?)\/api\/emoji\/[0-9a-f-]+\.svg\1\)$/i.test(value) ? `${prop}:${value}` : '';
    if (/[\\{}]|\/\*/.test(value) || /\(/.test(value.replace(/\b(?:rgba?|hsla?|var)\(/gi, ''))) return '';
    // A shadow is its element's edge. One thrown further is a cover over the page.
    if (prop.endsWith('-shadow') && !_keptShadow(value)) return '';
    if (prop.startsWith('margin') && value.includes('-') && !/var\(/i.test(value)) return '';
    return `${prop}:${value}`;
  }).filter(Boolean).join(';');
}

function _cleanAllowedHtmlOnce(htmlString, attrText) {
  const tpl = document.createElement('template');
  tpl.innerHTML = htmlString;
  for (const el of Array.from(tpl.content.querySelectorAll('*'))) {
    // Upper-case the tag for comparison: HTML tagNames are upper-case, but
    // SVG/MathML elements preserve their original (lower/camel) case, so a
    // raw `Set.has(el.tagName)` would miss e.g. a namespaced <script>.
    const tag = el.tagName.toUpperCase();
    if (_ALLOWED_HTML_BAD_TAGS.has(tag)) {
      el.remove();
      continue;
    }
    for (const attr of Array.from(el.attributes)) {
      const name = attr.name.toLowerCase();
      // `<a id="part">` is where a `[link](#part)` goes. As a `name` it still
      // is, and `getElementById` no longer answers it for a part of the app.
      if (tag === 'A' && name === 'id') {
        el.removeAttribute(attr.name);
        if (attr.value) el.setAttribute('name', attr.value);
        continue;
      }
      if (attrText) {
        const text = attrText(attr.value);
        if (text !== attr.value) el.setAttribute(attr.name, text);
      }
      // Drop every inline event handler (onerror, onclick, onmouseover, ...)
      // and srcdoc (a frame-less script vector).
      if (name.startsWith('on') || name === 'srcdoc' || (name === 'name' && tag !== 'A')) {
        el.removeAttribute(attr.name);
        continue;
      }
      if (name === 'style') {
        const value = _compactUrlSchemeValue(attr.value);
        const kept = /javascript:|vbscript:|data:|expression\(/.test(value) ? '' : _keptCss(attr.value);
        if (!kept) el.removeAttribute(attr.name);
        else if (kept !== attr.value) el.setAttribute(attr.name, kept);
        continue;
      }
      // Neutralize javascript:/vbscript:/data: in URL-bearing attributes.
      // Strip control/space chars first so e.g. "java\tscript:" can't slip by.
      if (_ALLOWED_HTML_URL_ATTRS.has(name)) {
        if (name === 'srcset' ? _isDangerousSrcset(attr.value) : _isDangerousUrl(attr.value)) {
          el.removeAttribute(attr.name);
        }
      }
    }
    quietOutsideElement(el, _FRAGMENT_KEEPS);
    const src = el.getAttribute('src');
    const proxiedUrl = src === null ? null : _proxiedImageUrl(src);
    if (proxiedUrl !== null) {
      if (el.tagName === 'IMG' && _remoteImageMode !== 'proxy') {
        el.outerHTML = imageHtml(el.getAttribute('alt') || '', proxiedUrl, el.getAttribute('title') || '');
      } else if (el.tagName !== 'IMG') {
        el.removeAttribute('src');
      }
    }
  }
  return tpl.innerHTML;
}

export function sanitizeAllowedHtml(html, attrText) {
  const raw = String(html == null ? '' : html);
  // Non-browser context (e.g. a future SSR/Node import): fail closed by
  // escaping rather than trusting the markup.
  if (typeof document === 'undefined') return escapeHtml(raw);

  // Sanitize to a fixpoint. Re-parsing the serialized output can mutate the
  // tree (the basis of mutation-XSS), so re-clean until it stops changing.
  let out = raw;
  for (let i = 0; i < 4; i++) {
    const next = _cleanAllowedHtmlOnce(out, attrText);
    if (next === out) break;
    out = next;
  }
  return out;
}

/**
 * Check if text has unclosed think tag
 */
export function hasUnclosedThinkTag(text) {
  text = normalizeThinkingMarkup(text || '');
  const openCount =
    (text.match(/<(?:think(?:ing)?|thought)(?:\s+[^>]*)?>/gi) || []).length
    + (text.match(/<\|channel>thought/gi) || []).length;
  const closeCount =
    (text.match(/<\/(?:think(?:ing)?|thought)>/gi) || []).length
    + (text.match(/<channel\|>/gi) || []).length;
  return openCount > closeCount;
}

export function startsWithReasoningPrefix(text) {
  return /^\s*(?:thinking(?:\s+process)?\s*:|the user |user wants|we need |i need |i should |i will |i'll |i am going |let me (?:think|look|see|check|read|review|analyze|parse|figure|draft|write)|they are |the question |i can )/i.test(text || '');
}

export function normalizeThinkingMarkup(text) {
  if (!text) return text;
  let normalized = text;
  // MiniMax M-series can emit namespaced reasoning tags like
  // <mm:think>...</mm:think>. Normalize them into the shared thinking parser.
  normalized = normalized.replace(/<mm:think(\s+[^>]*)?>/gi, (_m, attrs = '') => `<think${attrs || ''}>`);
  normalized = normalized.replace(/<\/mm:think>/gi, '</think>');
  normalized = normalized.replace(/<thought(\s+[^>]*)?>/gi, (_m, attrs = '') => `<think${attrs || ''}>`);
  normalized = normalized.replace(/<\/thought>/gi, '</think>');
  normalized = normalized.replace(/<\|channel>thought\s*\n?([\s\S]*?)<channel\|>\s*/gi, (_m, content = '') => {
    const thought = String(content || '').trim();
    return thought ? `<think>${thought}</think>\n` : '';
  });
  normalized = normalized.replace(/<\|channel>response\s*\n?([\s\S]*?)<channel\|>/gi, (_m, content = '') => content || '');
  normalized = normalized.replace(/<\|channel>response\s*\n?/gi, '');
  normalized = normalized.replace(/<channel\|>/gi, '');
  return normalized;
}

function normalizePlainThinking(text) {
  if (!text) return text;
  text = normalizeThinkingMarkup(text);
  if (/<think/i.test(text)) return text;

  const trimmed = text.trimStart();
  if (!startsWithReasoningPrefix(trimmed)) return text;

  const replyStarts = [
    'Hey', 'Hi ', 'Hi!', 'Hello', 'Sure', 'Yes', 'No ', 'No,', 'Yo', 'OK',
    'Here', 'Absolutely', 'Of course', 'Great', 'Alright', 'Thanks', 'Welcome',
    'Good ', "I'm happy", "I'd be"
  ];
  const prefixRegex = /^(thinking(?:\s+process)?\s*:)\s*/i;
  const escapedReplyStarts = replyStarts.map((value) => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  const boundaryRegex = new RegExp(
    `^([\\s\\S]*?)(\\n\\n(?=${escapedReplyStarts.join('|')}|I |What|Let|This |As ))[\\s\\S]*$`,
    'i'
  );
  const boundaryMatch = boundaryRegex.exec(trimmed);

  if (boundaryMatch) {
    const thinkBlock = boundaryMatch[1].replace(prefixRegex, '').trim();
    const reply = trimmed.slice(boundaryMatch[1].length).trimStart();
    if (thinkBlock && reply) return `<think>${thinkBlock}</think>\n\n${reply}`;
  }

  const lines = trimmed.split('\n');
  for (let index = 1; index < lines.length; index += 1) {
    const line = lines[index].trim();
    if (!line) continue;
    if (replyStarts.some((prefix) => line.startsWith(prefix))) {
      const thinkBlock = lines.slice(0, index).join('\n').replace(prefixRegex, '').trim();
      const reply = lines.slice(index).join('\n').trim();
      if (thinkBlock && reply) return `<think>${thinkBlock}</think>\n${reply}`;
    }
  }

  const withoutPrefix = trimmed.replace(prefixRegex, '');
  for (const prefix of replyStarts) {
    const rx = new RegExp(`[.!?]\\s*(${prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`);
    const match = rx.exec(withoutPrefix);
    if (match && match.index > 20) {
      const thinkBlock = withoutPrefix.slice(0, match.index + 1).trim();
      const reply = withoutPrefix.slice(match.index + 1).trim();
      if (thinkBlock && reply) return `<think>${thinkBlock}</think>\n${reply}`;
    }
  }

  if (/^\s*(?:thinking(?:\s+process)?\s*:|the user |user wants|we need |let me (?:think|look|see|check|read|review|analyze|parse|figure|draft|write)|i need to |i should |i will |i'll |i am going )/i.test(trimmed)) {
    const thinkBlock = withoutPrefix.trim();
    if (thinkBlock) return `<think>${thinkBlock}</think>`;
  }

  return text;
}

/**
 * Extract all complete thinking blocks and remaining content
 */
export function extractThinkingBlocks(text) {
  // Handle malformed patterns: <think></think>\n...actual thinking...\n</think>
  // Some models emit an empty <think></think> then put thinking text outside,
  // closed by a second orphaned </think>.
  let normalized = normalizePlainThinking(text);
  // Collapse <think>short</think>...real thinking...</think> into one block
  // Models sometimes emit a trivial first block then continue thinking outside tags
  normalized = normalized.replace(/<think(?:ing)?(?:\s+[^>]*)?>.{0,30}<\/think(?:ing)?>\s*([\s\S]*?)<\/think(?:ing)?>/gi, (m, content) => {
    return '<think>' + content.trim() + '</think>';
  });

  // Merge consecutive <think> blocks (some models split thinking across multiple tags)
  normalized = normalized.replace(/<\/think(?:ing)?>\s*<think(?:ing)?(?:\s+[^>]*)?>/gi, '\n\n');

  // Extract thinking time attribute if present
  const timeMatch = normalized.match(/<think(?:ing)?\s+time="([\d.]+)"/i);
  const thinkingTime = timeMatch ? timeMatch[1] : null;
  // Strip time attribute for content extraction
  normalized = normalized.replace(/<think(?:ing)?\s+time="[\d.]+"/gi, '<think');

  const thinkRegex = /<think(?:ing)?(?:\s+[^>]*)?>([\s\S]*?)<\/think(?:ing)?>/gi;
  const thinkingBlocks = [];
  let match;

  // Extract all complete thinking blocks
  while ((match = thinkRegex.exec(normalized)) !== null) {
    const content = match[1].trim();
    if (content) thinkingBlocks.push(content);
  }

  // Remove all complete <think>/<thinking> blocks
  let cleanContent = normalized.replace(thinkRegex, '');

  // If there's an unclosed tag, decide between two cases:
  // (a) Stray opener at the very start with no real reply before it — typical
  //     of quantized models (MiniMax-AWQ) that emit a literal `<think>` token
  //     at the start of every reply without ever closing it. Strip just the
  //     opener and keep the body as the reply, otherwise the bubble looks
  //     blank on reload (the body was being treated as collapsed thinking).
  // (b) Cut-off mid-generation — there's already real reply text before the
  //     opener. Drop from the tag onward as before (it's truncated thinking).
  if (hasUnclosedThinkTag(normalized)) {
    const gemmaThoughtStart = cleanContent.search(/<\|channel>thought/i);
    if (gemmaThoughtStart >= 0) {
      const leakedThought = cleanContent
        .slice(gemmaThoughtStart)
        .replace(/^<\|channel>thought\s*\n?/i, '')
        .trim();
      if (gemmaThoughtStart === 0 && leakedThought) thinkingBlocks.push(leakedThought);
      cleanContent = cleanContent.slice(0, gemmaThoughtStart);
    } else {
      const strayOpener = cleanContent.match(/^\s*<think(?:ing)?(?:\s+[^>]*)?>([\s\S]*)$/i);
      if (strayOpener) {
        cleanContent = strayOpener[1];
      } else {
        cleanContent = cleanContent.replace(/<think(?:ing)?(?:\s+[^>]*)?>[\s\S]*$/gi, '');
      }
    }
  }

  // Handle orphaned </think> with no opening tag — text before it is leaked thinking
  const orphanMatch = cleanContent.match(/^([\s\S]+?)<\/think(?:ing)?>/i);
  if (orphanMatch && orphanMatch[1].trim()) {
    thinkingBlocks.push(orphanMatch[1].trim());
    cleanContent = cleanContent.slice(orphanMatch[0].length);
  }

  // Strip any remaining orphaned closing tags
  cleanContent = cleanContent.replace(/<\/think(?:ing)?>/gi, '');

  // Merge all thinking blocks into one — no reason to show multiple dropdowns
  const mergedBlocks = thinkingBlocks.length > 1
    ? [thinkingBlocks.join('\n\n')]
    : thinkingBlocks;

  return {
    thinkingBlocks: mergedBlocks,
    content: cleanContent.trim(),
    thinkingTime,
  };
}

/**
 * The reasoning fold. `P5-08`: it is `createCollapsible()` with a label and a
 * duration, not a second copy of that markup.
 *
 * The two were byte-similar and a hundred lines apart in this one file — the
 * same `.thinking-section` / `.thinking-header[data-thinking-id]` /
 * `.thinking-content` shell written twice — and they had already drifted in
 * the way `Law 14` predicts: this one shipped no `data-label`, so
 * `_setThinkingExpanded` fell through to a hard-coded `'thinking process'`
 * string that only happened to match the text above it. One builder now, so
 * the label is stated once and the fold that opens is the fold that closes.
 */
// `B1247` (fx2-chat). A fold is opened by its id (`getElementById` in the
// click handler below), and the id was the millisecond plus the block's index —
// always 0, since the blocks are merged. A reload draws every turn in one tick:
// measured under node, six folds drawn back to back had two ids between them,
// so a later turn's *View thinking process* opened an earlier turn's fold. The
// second number is a count of folds drawn now (the id keeps its shape).
let _thinkingFoldSeq = 0;
function createThinkingSection(thinkingContent, index = 0, thinkingTime = null) {
  const timeHtml = thinkingTime ? `<span style="font-size:11px;opacity:0.4;font-variant-numeric:tabular-nums;">${thinkingTime}s</span>` : '';
  return createCollapsible(thinkingContent, 'thinking process', {
    id: `thinking-${Date.now()}-${++_thinkingFoldSeq}`,
    aside: timeHtml,
  });
}

function createTaskCompletedMarker() {
  return `
    <div class="task-completed-marker" role="status" aria-label="Task completed">
      <span class="task-completed-icon" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>
      </span>
      <span>Task completed</span>
    </div>
  `;
}

/**
 * Process text and render with thinking sections
 */
// ── Emoji: the system's own colour emoji, or the line icons, or text ──
// `B2518`. An emoji in prose is the character itself, in a span that asks for
// the platform's colour emoji face (`.emoji-sys`), the way every other app on
// the machine shows it. Appearance offers two other ways: *Line-icon Emojis*
// (`body.line-emojis`), the OpenMoji line drawings tinted to the text colour
// through the same-origin /api/emoji route, and *Text-only Emojis*
// (`body.text-emojis`), which leaves the Unicode for app.js to spell out.
// Operates on rendered HTML: only touches text outside tags and skips
// <code>/<pre>.
const _EMOJI_RE = /\p{Extended_Pictographic}/u;
const _emojiSeg = (typeof Intl !== 'undefined' && Intl.Segmenter)
  ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }) : null;

function _emojiCodepoints(emoji) {
  // Twemoji filename rule: strip U+FE0F unless the sequence has a ZWJ (U+200D).
  const s = emoji.indexOf('‍') >= 0 ? emoji : emoji.replace(/️/g, '');
  const cps = [];
  for (const ch of s) { const c = ch.codePointAt(0); if (c) cps.push(c.toString(16)); }
  return cps.join('-');
}
function _emojiImg(emoji) {
  const code = _emojiCodepoints(emoji);
  if (!code) return emoji;
  // Monochrome line icon: the OpenMoji black SVG is used as a CSS mask filled
  // with the surrounding text color (currentColor), so emoji render as a single
  // theme-tinted line glyph — never colorful (project rule). If the proxy can't
  // supply the glyph it returns a transparent SVG, so the mask shows nothing.
  return `<span class="emoji" role="img" aria-label="${emoji}" style="--em:url('/api/emoji/${code}.svg')"></span>`;
}
// A character that is text unless asked otherwise (©, ™, ↔, a ❤ with no
// U+FE0F, anything with U+FE0E) stays text as the system emoji: only a
// character that is an emoji by default, or one asked to be with U+FE0F or a
// keycap, takes the emoji face.
const _EMOJI_FACE_RE = /\p{Emoji_Presentation}|\uFE0F|\u20E3/u;
const _KEYCAP_RE = /\u20E3/u;
function _systemEmoji(emoji) {
  if (emoji.indexOf('\uFE0E') >= 0 || !_EMOJI_FACE_RE.test(emoji)) return emoji;
  return `<span class="emoji-sys">${emoji}</span>`;
}
function _svgifyText(text) {
  if (!_emojiSeg) return text;
  const line = _emojiMode() === 'line';
  let out = '';
  for (const { segment } of _emojiSeg.segment(text)) {
    if (_EMOJI_RE.test(segment)) out += line ? _emojiImg(segment) : _systemEmoji(segment);
    else if (!line && _KEYCAP_RE.test(segment)) out += _systemEmoji(segment);   // 1️⃣
    else out += segment;
  }
  return out;
}
/** `'system'` (the default), `'line'` or `'text'`, from Appearance. */
function _emojiMode() {
  const cls = typeof document === 'undefined' ? null : document.body?.classList;
  if (cls?.contains('text-emojis')) return 'text';
  if (cls?.contains('line-emojis')) return 'line';
  return 'system';
}
/** When "Text-only Emojis" is on, keep Unicode in HTML so deEmojify() can strip them. */
function _useSvgEmoji() {
  return _emojiMode() !== 'text';
}

/**
 * `B2518`. Redraw the emoji already on screen under `root` the way Appearance
 * now asks (system emoji or line icons), so switching the setting changes the
 * chat in view and not only the replies after it. Text-only is app.js's
 * `deEmojify`.
 */
export function restyleEmoji(root) {
  if (!root?.querySelectorAll) return;
  const mode = _emojiMode();
  if (mode === 'text') return;
  const from = mode === 'line' ? '.emoji-sys' : '.emoji[aria-label]';
  root.querySelectorAll(from).forEach((el) => {
    const emoji = mode === 'line' ? el.textContent : el.getAttribute('aria-label');
    if (!emoji) return;
    // Built as nodes, never as markup: the text read back off the page is
    // only ever set as text or an attribute.
    const doc = el.ownerDocument;
    const span = doc.createElement('span');
    if (mode === 'line') {
      const code = _emojiCodepoints(emoji);
      if (!code) { el.replaceWith(doc.createTextNode(emoji)); return; }
      span.className = 'emoji';
      span.setAttribute('role', 'img');
      span.setAttribute('aria-label', emoji);
      span.style.setProperty('--em', `url('/api/emoji/${code}.svg')`);
    } else {
      if (emoji.indexOf('\uFE0E') >= 0 || !_EMOJI_FACE_RE.test(emoji)) {
        el.replaceWith(doc.createTextNode(emoji)); return;
      }
      span.className = 'emoji-sys';
      span.textContent = emoji;
    }
    el.replaceWith(span);
  });
}

// `opts.shortcodes` (default true) controls the issue-#345 `:name:` → emoji
// expansion. Chat passes it through as true; document/email body renderers pass
// false so author-typed `:shortcode:` text stays literal (see mdToHtml callers).
// The Unicode-emoji pass always runs regardless, so a real 😀 in a document
// is drawn the same way as in the chat.
export function svgifyEmoji(html, opts) {
  if (!_useSvgEmoji() || !html) return html;
  const allowShortcodes = !opts || opts.shortcodes !== false;
  // Two reasons to walk the HTML: real Unicode emoji to turn into SVG icons,
  // or `:shortcode:` text the model emitted instead of an emoji (issue #345).
  const hasUnicode = _EMOJI_RE.test(html) || _KEYCAP_RE.test(html);
  const hasShortcode = allowShortcodes && hasEmojiShortcode(html);
  if (!hasUnicode && !hasShortcode) return html;
  // Odd indices = tags. A `>` inside a quoted value is part of its tag.
  const parts = html.split(/(<(?:[^>"']|"[^"]*"|'[^']*')*>)/);
  let codeDepth = 0;
  for (let i = 0; i < parts.length; i++) {
    if (i % 2 === 1) {
      const t = parts[i].toLowerCase();
      if (/^<(pre|code)[\s>]/.test(t)) codeDepth++;
      else if (/^<\/(pre|code)\s*>/.test(t)) codeDepth = Math.max(0, codeDepth - 1);
      continue;
    }
    if (codeDepth !== 0) continue;
    let seg = parts[i];
    // Expand shortcodes to Unicode first, then both they and any pre-existing
    // Unicode emoji are drawn the one way Appearance asks.
    if (hasShortcode) seg = replaceEmojiShortcodes(seg);
    if (_EMOJI_RE.test(seg) || _KEYCAP_RE.test(seg)) seg = _svgifyText(seg);
    parts[i] = seg;
  }
  return parts.join('');
}
/**
 * The one collapsible section in the chat transcript.
 *
 * It reuses `.thinking-section`'s styling, its delegated toggle (any
 * `.thinking-header[data-thinking-id]`) and its content-hash persistence, so a
 * fold built here reopens itself after a refresh without its caller doing
 * anything. The label drives the "View <label>" / "Hide <label>" text through
 * `data-label`.
 *
 * `P5-08`. **This was reachable from nothing.** Its own docstring named a
 * caller — "the vision-model image description on a user's photo message" —
 * that does not exist anywhere in `static/`; that surface ships an editor
 * instead. Meanwhile `createThinkingSection` above was a second copy of this
 * markup, so the file held one orphan and one duplicate of it at the same
 * time. `createThinkingSection` now calls this, which makes it the builder for
 * every reasoning fold in the product — the busiest collapsible there is.
 *
 * @param {string} contentMarkdown  the body, rendered as markdown
 * @param {string} [label]          "View <label>" / "Hide <label>"
 * @param {object} [opts]
 * @param {string} [opts.id]        the fold's element id, if the caller needs
 *                                  a predictable one
 * @param {string} [opts.aside]     pre-rendered HTML shown in the header
 *                                  beside the chevron (the thinking duration)
 */
export function createCollapsible(contentMarkdown, label = 'details', opts = {}) {
  const id = (opts && opts.id)
    || `collapse-${Date.now()}-${Math.floor(Math.random() * 1e6)}`;
  const safeLabel = escapeHtml(label);
  const aside = (opts && opts.aside) || '';
  return `
    <div class="thinking-section">
      <div class="thinking-header" data-thinking-id="${id}">
        <div class="thinking-header-left"><span data-label="${safeLabel}">View ${safeLabel}</span></div>
        <div style="display:flex;align-items:center;gap:6px;">${aside}<span class="thinking-toggle" id="${id}-toggle"></span></div>
      </div>
      <div class="thinking-content" id="${id}"><div class="thinking-content-inner">${mdToHtml(contentMarkdown)}</div></div>
    </div>`;
}

export function processWithThinking(text) {
  const { thinkingBlocks, content, thinkingTime } = extractThinkingBlocks(text);

  let html = '';
  let visibleContent = content || '';
  const doneOnly = /^\s*\[DONE\]\s*$/i.test(visibleContent);
  const hadTrailingDone = !doneOnly && /(?:^|\n)\s*\[DONE\]\s*$/i.test(visibleContent);

  // Add thinking sections (collapsed by default)
  thinkingBlocks.forEach((block, index) => {
    html += createThinkingSection(block, index, thinkingTime);
  });

  // Add the actual content
  if (doneOnly) {
    html += createTaskCompletedMarker();
  } else {
    if (hadTrailingDone) visibleContent = visibleContent.replace(/\n?\s*\[DONE\]\s*$/i, '').trimEnd();
    if (visibleContent) html += mdToHtml(visibleContent);
    if (hadTrailingDone) html += createTaskCompletedMarker();
  }

  return _useSvgEmoji() ? svgifyEmoji(html) : html;
}

/** Eight letters nothing written before this call can hold. */
function _holdTag() {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(8));
  return Array.from(bytes, (b) => String.fromCharCode(65 + (b % 26))).join('');
}

/**
 * Convert markdown to HTML
 */
export function mdToHtml(src, opts) {
  const allowedHtmlBlocks = [];
  const codeBlocks = [];
  const inlineCodeBlocks = [];
  const mermaidBlocks = [];
  // A finished block waits as a placeholder until the end. Its name carries
  // letters drawn for this call, so text that spells a placeholder out is
  // text. `heldText` is for a real placeholder inside what becomes an
  // attribute (code in a link's address): there it is the code's words, or
  // nothing.
  const tag = _holdTag();
  const held = (kind, index) => `___${kind}_${tag}_${index}___`;
  const heldRe = new RegExp(`___(ALLOWED_HTML|CODE_BLOCK|MERMAID_BLOCK|INLINE_CODE)_${tag}_(\\d+)___`, 'g');
  const inlineCodeWords = [];
  const heldText = (text) => String(text || '').replace(heldRe,
    (_m, kind, index) => (kind === 'INLINE_CODE' ? inlineCodeWords[index] : ''));
  const holdHtml = (html) => {
    allowedHtmlBlocks.push(html);
    return held('ALLOWED_HTML', allowedHtmlBlocks.length - 1);
  };
  let s = (src ?? '');

  // Extract fenced code blocks before any markdown/HTML preservation passes.
  // Otherwise placeholders from the allowed-HTML sanitizer (e.g.
  // ___ALLOWED_HTML_0___) can leak into quoted HTML/JS samples, because the
  // placeholder gets captured as literal code content and never restored inside
  // the final <pre><code> block.
  //
  // Fences are put on lines of their own first (`markdown/fences.js`): a model
  // that glues code to the language tag (```pythonimport), an opener to a
  // sentence or a closer to the last code line used to invert the pairing, so
  // code read as prose and the text between two blocks went into a box. A
  // fence still open at the end is closed, so a cut-off or streaming block is
  // still a box. Pairing is by line, as the normalizer pairs them, so a ```
  // inside a code line (a string literal) no longer closes the block.
  s = replaceFencedBlocks(normalizeCodeFences(s), (lang, code, info) => {
    const cleaned = dropStrayFirstLineSpace(code
      .replace(/\r\n/g, '\n')
      .replace(/[ \t]+$/gm, '')
      .replace(/^\s*\n+/, '')
      .replace(/\n+\s*$/g, ''));

    // Mermaid diagrams: render as diagram instead of code block
    if (lang && lang.toLowerCase() === 'mermaid') {
      const mermaidId = 'mermaid-' + Date.now() + '-' + mermaidBlocks.length;
      const raw = cleaned.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
      const placeholder = held('MERMAID_BLOCK', mermaidBlocks.length);
      mermaidBlocks.push(`<div class="mermaid-container">${mermaidTools(raw)}<pre class="mermaid" id="${mermaidId}">${escapeHtml(raw)}</pre>`
        + `<pre class="mermaid-source" hidden><code class="nohighlight" data-lang="mermaid">${escapeHtml(raw)}</code></pre></div>`);
      return placeholder;
    }

    // A ```chart block holding a JSON spec draws as a chart
    // (`markdown/charts.js`). JSON that does not parse yet is a block still
    // arriving, or one written wrong: either way it shows as the code it is.
    // JSON that parses but is not a chart says why, in the block's header.
    let chartNote = '';
    if (lang && lang.toLowerCase() === 'chart') {
      const source = cleaned.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
      const parsed = parseChartSpec(source);
      if (parsed.spec) {
        const placeholder = held('CODE_BLOCK', codeBlocks.length);
        codeBlocks.push(chartHtml(parsed.spec));
        return placeholder;
      }
      if (!/valid JSON/.test(parsed.error)) chartNote = parsed.error;
    }

    const escaped = cleaned.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
    const placeholder = held('CODE_BLOCK', codeBlocks.length);

    const langClass = lang ? ` class="language-${lang}"` : '';
    const runnableLangs = ['python','py','javascript','js','html','bash','sh','shell','zsh'];
    const runBtn = (lang && runnableLangs.includes(lang.toLowerCase()))
      ? `<button type="button" class="run-code" data-code="${escapeHtml(escaped)}" data-lang="${lang}" title="Run code">${playIcon({ size: 14, outline: true })}</button>`
      : '';
    const editBtn = `<button type="button" class="edit-code" title="Edit"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg></button>`;
    const copyBtn = `<button type="button" class="copy-code" data-code="${escapeHtml(escaped)}" title="Copy code" aria-label="Copy code"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg></button>`;
    // `P5-06`. The code block's header — both halves of it already existed and
    // had never met.
    //
    //   * `data-lang` has been written onto every `<code>` this builder emits
    //     since the builder was written, and nothing ever displayed it. A
    //     reader could not tell `sh` from `python` except by reading the code.
    //   * `langIcons.js` has held a drawn glyph per language the whole time,
    //     imported by `document.js` and `documentLibrary.js` and **never by
    //     chat** — so the document library named its languages and the place
    //     people actually read code did not.
    //
    // The header is also where copy/edit/run go, and that is the other half of
    // the row: those three were `position: absolute` over the first line of the
    // block. On a phone they sat on top of the code, which is why `chat.js`
    // grew a tap-to-hide toggle and a top/bottom repositioner, and why
    // `.pre-compact` reserved 200px of right padding on a one-line block. In a
    // header they cover nothing, and all three workarounds go with them.
    //
    // It stays INSIDE the `<pre>`: `closest('pre')` is how the copy, edit and
    // run handlers find their code element, `_markCompactPre` reads
    // `pre.querySelector('code')`, and the hljs sweep matches `pre code`. A
    // wrapper `<div>` around the block would have been a quieter-looking change
    // that broke all four.
    const headerLang = lang
      ? `<span class="code-block-lang">${langIcon(lang, 13)}<span>${escapeHtml(lang)}</span></span>`
      : '<span class="code-block-lang"></span>';
    // The file the fence names (```py app.py, title="app.py"), beside the
    // language, and line numbers on a long block (`markdown/extras.js`).
    const fileName = codeFileName(info);
    const headerFile = fileName ? `<span class="code-block-file" title="${escapeHtml(fileName)}">${escapeHtml(fileName)}</span>` : '';
    const headerNote = chartNote ? `<span class="code-block-note">Chart not drawn: ${escapeHtml(chartNote)}</span>` : '';
    // Wrap long lines, and save the block as a file named for it.
    const wrapBtn = `<button type="button" class="code-tool wrap-code" title="Wrap long lines" aria-label="Wrap long lines" aria-pressed="false">${CODE_WRAP_ICON}</button>`;
    const saveBtn = `<button type="button" class="code-tool save-code" data-file="${escapeHtml(fileName || snippetName(lang))}" title="Download" aria-label="Download">${CODE_SAVE_ICON}</button>`;
    // Open in the Code window, in the project the reply's turn ran in. Hidden
    // until `revealOpenInIde` finds that turn had one; the server reads the
    // project from the reply itself (`POST /api/code/from-chat`).
    const ideBtn = `<button type="button" class="code-tool open-ide" hidden data-file="${escapeHtml(fileName || snippetName(lang))}" title="Open in Code, in this chat's project" aria-label="Open in Code, in this chat's project">${CODE_IDE_ICON}</button>`;
    const header = `<div class="code-block-header">${headerLang}${headerFile}${headerNote}`
      + `<span class="code-block-actions">${runBtn}${editBtn}${wrapBtn}${saveBtn}${ideBtn}${copyBtn}</span></div>`;
    const lineCount = cleaned ? cleaned.split('\n').length : 0;
    const gutter = wantsLineNumbers(info, lineCount) ? lineGutter(lineCount) : '';
    // A very long block opens folded to its first lines, with a button for the rest.
    const folded = lineCount > FOLD_LINES;
    const classes = [gutter ? 'has-gutter' : '', folded ? 'is-folded' : ''].filter(Boolean).join(' ');
    const unfold = folded
      ? `<button type="button" class="code-unfold" aria-expanded="false" data-lines="${lineCount}">Show all ${lineCount} lines</button>`
      : '';
    codeBlocks.push(`<pre${classes ? ` class="${classes}"` : ''}>${header}${gutter}<code${langClass} data-lang="${lang || ''}">${escapeHtml(escaped)}</code>${unfold}</pre>`);

    return placeholder;
  });

  // Extract inline code spans before the link/autolink/HTML passes, mirroring
  // the fenced-block handling above. A URL inside `inline code` (e.g.
  // `irm http://127.0.0.1:3000/x`) is preceded by a space, so the bare-URL
  // autolink matches it, wraps it in an <a> tag, and swaps that for an
  // ___ALLOWED_HTML_ placeholder — corrupting the command. The old inline-code
  // pass ran after those passes, too late to protect it.
  s = s.replace(/`([^`]+?)`/g, (match, code) => {
    if (code.startsWith(`___CODE_BLOCK_${tag}_`) || code.startsWith(`___MERMAID_BLOCK_${tag}_`)) return match;
    const placeholder = held('INLINE_CODE', inlineCodeBlocks.length);
    inlineCodeBlocks.push(`<code>${escapeHtml(code)}</code>`);
    inlineCodeWords.push(code);
    return placeholder;
  });

  // Repair common ways the agent mangles the entity-anchor convention
  // (`[Name](#kind-<id>)`). Models reliably get the single-link case
  // right but slip into other formats when listing many in a table.
  // These regexes upgrade the broken forms to proper markdown links so
  // the standard `[text](url)` handler below picks them up.
  const ANCHOR_KIND = '(?:session|document|note|image|email|event|task|skill|research)';
  // Case A: `[Name] [#kind-id]` — agent put the URL in brackets, often
  // in a table cell next to the label. Pair them.
  s = s.replace(
    new RegExp(`\\[([^\\]\\n]+?)\\]\\s*\\[#(${ANCHOR_KIND}-[A-Za-z0-9_-]+)\\]`, 'g'),
    '[$1](#$2)',
  );
  // Case B: bare `[#kind-id]` with no preceding label — give it a
  // generic "→ open" link text so it still renders as a button.
  s = s.replace(
    new RegExp(`\\[#(${ANCHOR_KIND}-[A-Za-z0-9_-]+)\\]`, 'g'),
    '[→ open](#$1)',
  );
  // Case C: bare `#kind-id` in plain text — only when it's word-
  // boundary delimited and NOT already inside a markdown link or
  // anchor syntax. Use a lookbehind for `](` or `[` to skip those.
  s = s.replace(
    new RegExp(`(^|[^\\[(])#(${ANCHOR_KIND}-[A-Za-z0-9_-]+)\\b`, 'g'),
    '$1[#$2](#$2)',
  );
  // Legacy search_chats output used bare session hashes (`#<uuid>`). Upgrade
  // those too so old answers and model summaries remain clickable.
  s = s.replace(
    /(^|[^\[(])#([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b/gi,
    '$1[#session-$2](#session-$2)',
  );

  // Convert markdown images before links so ![alt](url) does not become
  // literal "!" plus a normal link.
  s = s.replace(/!\[([^\]\n]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)/g, (match, alt, url, title) => {
    return holdHtml(imageHtml(heldText(alt), heldText(url), heldText(title)));
  });

  // Convert markdown links [text](url) to clickable links
  // Internal #hash links navigate in-page; external links open in new tab
  s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (match, text, url) => {
    return linkHtml(text, heldText(url));
  });

  // Autolink bare URLs (http/https). Skips URLs already inside <a> tags
  // (placed by markdown link replacement above) and URLs in backticks.
  s = s.replace(
    /(^|[\s(<])(https?:\/\/[^\s<>"'`\]]+[^\s<>"'`\].,;:!?])/g,
    (match, prefix, url) => `${prefix}${linkHtml(url, heldText(url))}`
  );

  // Autolink scheme-less domains the model often emits as plain text
  // (e.g. "techcrunch.com/ai", "perplexity.ai", "www.wired.com"). The TLD
  // allowlist keeps it from matching file names / versions ("package.json",
  // "node.js", "v1.2.3"); the required start/[\s(<] prefix means domains
  // already inside an http link (preceded by "//") or an email ("@") are
  // skipped. Require the TLD to end at a real domain boundary so dotted code
  // identifiers like `sklearn.metrics` do not link `sklearn.me` and leave
  // placeholder fragments in the remaining text.
  s = s.replace(
    /(^|[\s(<])((?:www\.)?[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|ai|co|dev|app|gov|edu|news|info|tech|xyz|me)(?=$|[\/\s<>"'`\]).,;:!?])(?:\/[^\s<>"'`\])]*)?)/gi,
    (match, prefix, domain) => {
      const trail = (domain.match(/[.,;:!?)]+$/) || [''])[0];
      const core = trail ? domain.slice(0, -trail.length) : domain;
      return `${prefix}${linkHtml(core, 'https://' + heldText(core))}${trail}`;
    }
  );

  // Extract <details>...</details> blocks and replace with placeholders
  // Default to open so agent output is visible
  s = s.replace(/<details>([\s\S]*?)<\/details>/gi, (match) => {
    return holdHtml(sanitizeAllowedHtml(match.replace(/<details>/i, '<details open>'), heldText));
  });

  // ALSO preserve <a>/<img> tags the same way (they're now in the HTML from
  // markdown conversion)
  s = s.replace(/<(?:a\s+[^>]*>.*?<\/a|img\s+[^>]*?)>/gi, (match) => {
    return holdHtml(sanitizeAllowedHtml(match, heldText));
  });

  // Now escape everything else
  s = s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

  s = s.replace(/\n{3,}/g, '\n\n');

  // KaTeX math rendering (after code blocks are extracted, so math in code is safe)
  const mathBlocks = [];
  let sawPendingMath = false;

  // Typeset straight away when KaTeX is already in, otherwise bank the source in
  // an inert placeholder for renderMath() to swap once the library lands.
  const pushMath = (math, displayMode) => {
    const raw = decodeMathSource(math).trim();
    const placeholder = held('MATH_BLOCK', mathBlocks.length);
    if (window.katex) {
      mathBlocks.push(katex.renderToString(raw, { displayMode, throwOnError: false }));
    } else {
      sawPendingMath = true;
      mathBlocks.push(`<span class="${MATH_PENDING_CLASS}" data-display="${displayMode}">${escapeHtml(raw)}</span>`);
    }
    return placeholder;
  };

  // Display math: \[ ... \]  — GPT-style delimiter (gpt-5.x, Claude, etc.).
  // Handle before $$/$ so all common delimiters render.
  s = s.replace(/\\\[([\s\S]*?)\\\]/g, (match, math) => {
    try { return pushMath(math, true); } catch (e) { return match; }
  });
  // Inline math: \( ... \)  — GPT-style inline delimiter. Single-line only
  // ([^\n]) so a stray escaped paren in prose can't swallow across lines.
  s = s.replace(/\\\(([^\n]*?)\\\)/g, (match, math) => {
    try { return pushMath(math, false); } catch (e) { return match; }
  });
  // Display math: $$...$$
  s = s.replace(/\$\$([\s\S]*?)\$\$/g, (match, math) => {
    try { return pushMath(math, true); } catch (e) { return match; }
  });
  // Inline math: $...$ — single line only, and Pandoc-style delimiter rules so
  // currency doesn't render as math ("$5 to $10"): the opening $ must be
  // immediately followed by a non-space, the closing $ must be immediately
  // preceded by a non-space and not followed by a digit.
  s = s.replace(/(?<![\$\d])\$(?!\$)(?=\S)([^\$\n]+?)(?<=\S)\$(?!\$|\d)/g, (match, math) => {
    try { return pushMath(math, false); } catch (e) { return match; }
  });

  if (sawPendingMath) _scheduleMathFlush();

  // Footnotes, `[^1]` and `[^1]: …` (`markdown/extras.js`): the notes leave the
  // body for a list at its end. After math, so a note's formula is a placeholder.
  s = extractFootnotes(s);

  // Handle pipe tables
  s = s.replace(/(?:^|\n)([^\n]*\|[^\n]*\|[^\n]*)(?:\n([^\n]*\|[^\n]*\|[^\n]*))*/g, (table) => {
    if (table.includes('___CODE_BLOCK_') || table.includes('___ALLOWED_HTML_')) return table;

    const rows = table.trim().split('\n');
    if (rows.length < 2) return table;

    let html = '<table style="border-collapse: collapse; width: 100%; margin: 10px 0;">';

    // A column of sentences keeps a readable width, and the table scrolls
    // sideways instead (Panick, 2026-11-02: on a phone, a four-column plan
    // squeezed each column to a word or two and the last one was cut off).
    // The longest cell in each column decides: `md-col-mid` and
    // `md-col-wide` set a floor in style.css; short columns stay tight.
    const rowCells = rows.map((row, idx) => (idx === 1 && /^[\s|:\-]+$/.test(row)) ? null : splitTableRow(row));
    // `|:---|:---:|---:|` sets each column's alignment.
    const aligns = /^[\s|:\-]+$/.test(rows[1] || '') ? tableAlignments(splitTableRow(rows[1])) : [];
    const colLen = [];
    rowCells.forEach(cells => (cells || []).forEach((cell, c) => {
      const n = cell.replace(/<[^>]*>|___[A-Z_]+_\d+___|[*_`~]/g, '').trim().length;
      colLen[c] = Math.max(colLen[c] || 0, n);
    }));
    const colClass = (c) => (colLen[c] >= 48 ? ' class="md-col-wide"' : colLen[c] >= 20 ? ' class="md-col-mid"' : '');

    rows.forEach((row, idx) => {
      if (idx === 1 && /^[\s|:\-]+$/.test(row)) {
        html += '<tbody>';
        return;
      }
      const cells = rowCells[idx];
      if (cells.length === 0) return;

      html += '<tr>';

      cells.forEach((cell, c) => {
        const tag = idx === 0 ? 'th' : 'td';
        html += `<${tag}${colClass(c)} style="padding: 8px; text-align: ${aligns[c] || 'left'}; border-bottom: 1px solid var(--border);">${cell.trim()}</${tag}>`;
      });

      html += '</tr>';
    });

    html += '</tbody></table>';
    return html;
  });

  // Horizontal rules (must come before bold/italic to avoid * conflicts)
  s = s.replace(/^(?:---|\*\*\*|___)\s*$/gm, '<hr>');

  // Bold, italic, strikethrough
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>').replace(/\*([^*]+)\*/g, '<em>$1</em>');
  s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  s = markHighlights(s);
  // A few HTML tags a model writes for meaning, not layout: keys, sub- and
  // superscripts, a mark, and a line break in a table cell. Only these, only
  // bare, only around plain text, so no attribute and no other tag gets in.
  s = s.replace(/&lt;(kbd|sub|sup|mark|ins)&gt;((?:(?!&lt;)[^\n]){1,80}?)&lt;\/\1&gt;/gi,
    (_m, tag, text) => `<${tag.toLowerCase()}>${text}</${tag.toLowerCase()}>`);
  s = s.replace(/&lt;br\s*\/?&gt;/gi, '<br>');

  // Headers
  s = s.replace(/^###### (.*)$/gm, '<h6>$1</h6>')
       .replace(/^##### (.*)$/gm, '<h5>$1</h5>')
       .replace(/^#### (.*)$/gm, '<h4>$1</h4>')
       .replace(/^### (.*)$/gm, '<h3>$1</h3>')
       .replace(/^## (.*)$/gm, '<h2>$1</h2>')
       .replace(/^# (.*)$/gm, '<h1>$1</h1>');

  // Lists: bullets (-, *, +), numbers (1. or 1)), task items (- [ ] / - [x]),
  // nested by indentation, one line of HTML per list (`markdown/extras.js`).
  // Plan mode's checklist is the task items' `li.task-item` markup, unchanged.
  s = buildLists(s);

  // Blockquotes
  // A bare `>` line keeps the quote going (callouts are written with them).
  s = s.replace(/^&gt;(?: (.*))?$/gm, (_m, text) => `<bq>${text || ''}</bq>`);
  s = s.replace(/(?:^|\n)(<bq>[\s\S]*?)(?=\n(?!<bq>)|$)/g, m =>
    `<blockquote>${m.trim().replace(/\n/g, '').replace(/<\/?bq>/g, (t) => t === '<bq>' ? '<p>' : '</p>')}</blockquote>`);
  // A quote is one line, so the paragraph pass below does not wrap its second
  // and later lines in a second <p>. `> [!NOTE]` and its siblings are callouts.
  s = applyCallouts(s);

  // Paragraphs - but NOT for code block placeholders or allowed HTML
  s = s.replace(/^(?!<h\d|<ul[\s>]|<ol[\s>]|<li|<oli>|<\/li>|<pre>|<blockquote[\s>]|<details[\s>]|<bq>|<hr>|<section |<table[\s>]|___CODE_BLOCK_|___ALLOWED_HTML_|___MATH_BLOCK_|___MERMAID_BLOCK_)([^\n]+)$/gm, '<p>$1</p>');

  // Line breaks within paragraphs
  s = s.replace(/<p>([\s\S]*?)<\/p>/g, (match, content) => {
    if (content.includes('___CODE_BLOCK_') || content.includes('___ALLOWED_HTML_') || content.includes('___MATH_BLOCK_') || content.includes('___MERMAID_BLOCK_')) return match;
    const withLineBreaks = content.replace(/\n{2,}/g, '</p><p>').replace(/\n/g, '<br>');
    return `<p>${withLineBreaks}</p>`;
  });

  // Remove empty paragraphs
  s = s.replace(/<p><\/p>/g, '');

  // Every restore below passes a function replacer rather than the block string
  // itself. With a string replacement, `String.replace` reads `$&`, `` $` ``,
  // `$'` and `$$` in the *replacement* as substitution patterns, so a restored
  // block containing them is corrupted: `$&` re-inserts the placeholder, `` $` ``
  // and `$'` splice in the surrounding document, and `$$` collapses to `$`. Those
  // sequences are ordinary content in fenced code (`perl -pe 's/x/$& y/'`,
  // `echo "$$USD"`). A function replacer inserts its return value verbatim.

  // CRITICAL: Restore allowed HTML blocks first, the last one held first: a
  // later one may wrap an earlier one (a picture inside a link).
  for (let index = allowedHtmlBlocks.length - 1; index >= 0; index -= 1) {
    s = s.replace(held('ALLOWED_HTML', index), () => allowedHtmlBlocks[index]);
  }

  // Restore math blocks
  mathBlocks.forEach((block, index) => {
    s = s.replace(held('MATH_BLOCK', index), () => block);
  });

  // Restore mermaid diagram blocks
  mermaidBlocks.forEach((block, index) => {
    s = s.replace(held('MERMAID_BLOCK', index), () => block);
  });

  // CRITICAL: Restore code blocks at the end
  codeBlocks.forEach((block, index) => {
    s = s.replace(held('CODE_BLOCK', index), () => block);
  });

  // Restore inline code spans last, so placeholders carried inside restored
  // <a>/allowed-HTML blocks are resolved too.
  inlineCodeBlocks.forEach((block, index) => {
    s = s.replace(held('INLINE_CODE', index), () => block);
  });

  return _useSvgEmoji() ? svgifyEmoji(s, opts) : s;
}

/**
 * Reduce excessive whitespace outside of code blocks
 */
export function squashOutsideCode(s) {
  if (!s) return "";
  const parts = String(s).split(/```/);
  for (let i = 0; i < parts.length; i += 2) {
    parts[i] = parts[i]
      .replace(/\r\n/g, '\n')
      .replace(/[ \t]+\n/g, '\n')
      .replace(/\n{3,}/g, '\n\n');
  }
  return parts.join('```');
}

/**
 * Render content that may be text or array of content blocks
 */
export function renderContent(content) {
  if (Array.isArray(content)) {
    const texts = [];
    for (const blk of content) {
      if (blk.type === 'text') texts.push(blk.text);
      else if (blk.type === 'image_url') texts.push('[image]');
    }
    return texts.join('\n');
  }
  return content;
}

/**
 * Initialize any unprocessed Mermaid diagrams in a container (or whole document).
 * Returns a promise so callers can await the (lazy) library load if they need to.
 */
/** Show the Open in Code button under each reply whose turn ran in a
 *  workstation project: the person's message that started the turn carries
 *  it (`data-project`, from `user_message_saved` live or the message's
 *  metadata on a reload). Rounds and tool cards of one turn sit between that
 *  message and the reply, so the nearest person's message before it decides.
 *  A turn with none keeps the button hidden: there is no project of its own. */
export function revealOpenInIde(root) {
  if (!root || typeof root.querySelectorAll !== 'function') return 0;
  let shown = 0;
  for (const btn of root.querySelectorAll('.open-ide[hidden]')) {
    let msg = btn.closest('.msg');
    let prev = msg ? msg.previousElementSibling : null;
    while (prev && !(prev.classList && prev.classList.contains('msg-user'))) prev = prev.previousElementSibling;
    if (prev && prev.dataset && prev.dataset.project) { btn.hidden = false; shown++; }
  }
  return shown;
}

export function renderMermaid(container) {
  const target = container || document;
  if (!target || typeof target.querySelectorAll !== 'function') return Promise.resolve();
  // `B885`. Read the watcher's note once, here, and clear it: two palette
  // clicks in a row start two passes and both must sweep, or the second one
  // finds the flag already cleared and leaves the page drawn in the palette
  // that was up when the first one started.
  const sweep = _schemeMoved;
  _schemeMoved = false;
  // Cheap pre-check: no fence on the page means Mermaid is never fetched. A
  // pending sweep is the other reason to go on — by then every diagram on the
  // page is `data-processed` and this query answers nothing.
  if (!sweep
      && target.querySelectorAll('pre.mermaid:not([data-processed])').length === 0) {
    return Promise.resolve();
  }
  return ensureMermaid()
    .then((mermaid) => {
      // `B872`. A palette switched after the bundle loaded still gets the
      // right theme on the next diagram. No-op unless the scheme moved.
      _themeMermaid(mermaid);
      // Re-query after the load: during streaming the renderer replaces the
      // message body repeatedly, so the nodes seen before the fetch are stale.
      // `B885` puts the out-of-date diagrams back into that same list, so a
      // sweep is an ordinary draw rather than a second path through mermaid.
      const nodes = [...target.querySelectorAll('pre.mermaid:not([data-processed])')]
        .filter((node) => node.isConnected)
        .concat(sweep ? _undrawStale(_mermaidScheme) : []);
      if (nodes.length === 0) return;
      // `B885`. Each diagram carries its own source and the scheme it was
      // drawn in, so a later palette switch can draw it again; and once there
      // is a diagram on the page, watch for that switch.
      _stashDiagramSource(nodes, _mermaidScheme);
      _watchScheme();
      return Promise.resolve(mermaid.run({ nodes })).then(() => _keepDiagramWidth(nodes))
        .then(() => _linkDiagram(nodes));
    })
    .catch((e) => { console.warn('Mermaid render error:', e); });
}

/**
 * A drawn diagram keeps its own width and its frame scrolls sideways, like a
 * wide table (Panick, 2026-11-02). Mermaid caps each SVG at its own width and
 * otherwise shrinks it to the column, so on a phone a left-to-right flowchart
 * came out with 8px labels. The floor is the width Mermaid drew it at, never
 * more than 560px: a small diagram is not blown up, a large one is drawn at a
 * readable scale with a short scroll, and a desktop column (wider than the
 * floor) shows every diagram exactly as before.
 */
const _DIAGRAM_MAX_FLOOR = 560;
function _keepDiagramWidth(nodes) {
  nodes.forEach((node) => {
    const svg = node && node.querySelector && node.querySelector('svg');
    const box = svg && svg.viewBox && svg.viewBox.baseVal;
    if (!box || !(box.width > 0)) return;
    svg.style.minWidth = Math.round(Math.min(box.width, _DIAGRAM_MAX_FLOOR)) + 'px';
  });
}

/** A diagram's own links open like every other link in a reply, in a new tab:
 *  `securityLevel: 'strict'` takes the `target` its writer gave them. */
function _linkDiagram(nodes) {
  nodes.forEach((node) => {
    if (!node || typeof node.querySelectorAll !== 'function') return;
    node.querySelectorAll('svg a').forEach((a) => {
      a.setAttribute('target', '_blank');
      a.setAttribute('rel', 'noopener noreferrer');
    });
  });
}

/**
 * `B2480`, shared by `B2490`. How the Visual editor (`mdLiveEditor.js`) draws
 * a table, a diagram, a formula or a picture, for documents and notes alike:
 * with the Preview's own renderer, so the two never disagree. A formula on
 * its own is typeset straight from KaTeX; a block goes through `mdToHtml`,
 * then the math and Mermaid passes the Preview runs.
 */
export function drawLiveBlock(kind, text, el) {
  if (kind === 'math-inline') {
    return ensureKatex().then((katex) => {
      el.innerHTML = katex.renderToString(text, { displayMode: false, throwOnError: false });
    });
  }
  el.innerHTML = mdToHtml(text);
  return Promise.all([renderMath(el), renderMermaid(el)]);
}

const markdownModule = {
  escapeHtml,
  mdToHtml,
  sanitizeAllowedHtml,
  squashOutsideCode,
  renderContent,
  processWithThinking,
  createCollapsible,
  hasUnclosedThinkTag,
  extractThinkingBlocks,
  normalizeThinkingMarkup,
  startsWithReasoningPrefix,
  renderMermaid,
  revealOpenInIde,
  renderMath,
  ensureMermaid,
  ensureKatex,
  drawLiveBlock,
  restyleEmoji,
  // `B1675`: where KaTeX's sheet is, for the export that has to keep it.
  KATEX_CSS,
};

export default markdownModule;

// Persist which thinking sections were expanded across page refreshes.
// IDs are render-generated (Date.now-based) so we key by a stable hash of
// the inner text content instead — same content reproduces the same hash on
// reload. LocalStorage holds a Set of expanded hashes; we observe the chat
// history and re-expand matching sections as they're inserted.
const THINK_EXPANDED_KEY = 'pantheon-thinking-expanded';
function _loadExpandedSet() {
  try { return new Set(JSON.parse(localStorage.getItem(THINK_EXPANDED_KEY) || '[]')); }
  catch { return new Set(); }
}
function _saveExpandedSet(set) {
  try {
    const arr = [...set];
    // Bound storage growth — keep the most recent 200 entries.
    if (arr.length > 200) arr.splice(0, arr.length - 200);
    localStorage.setItem(THINK_EXPANDED_KEY, JSON.stringify(arr));
  } catch {}
}
function _hashThinkingContent(el) {
  if (!el) return '';
  const text = (el.textContent || '').trim();
  if (!text) return '';
  let h = 0;
  for (let i = 0; i < text.length; i++) {
    h = (h * 31 + text.charCodeAt(i)) | 0;
  }
  return String(h);
}
function _setThinkingExpanded(content, toggle, header, expanded) {
  if (!content || !toggle) return;
  content.classList.toggle('expanded', expanded);
  toggle.classList.toggle('expanded', expanded);
  const label_el = header?.querySelector('.thinking-header-left span');
  if (label_el) {
    const label = label_el.dataset.label || 'thinking process';
    label_el.textContent = expanded ? `Hide ${label}` : `View ${label}`;
  }
}

// Click-to-load for remote images (P16-08). Delegated, because these are
// rendered into message HTML long after this file runs.
document.addEventListener('click', function (e) {
  const btn = e.target.closest('.remote-img-ask[data-remote-src]');
  if (!btn) return;
  e.preventDefault();                       // a picture that is itself a link
  const img = document.createElement('img');
  img.src = btn.dataset.remoteSrc;          // already /api/img?u=… — same origin
  img.alt = btn.dataset.remoteAlt || '';
  img.loading = 'lazy';
  img.decoding = 'async';
  img.className = 'remote-img-loaded';
  img.addEventListener('error', () => {
    const failed = document.createElement('span');
    failed.className = 'remote-img-blocked';
    failed.textContent = 'That image could not be loaded.';
    img.replaceWith(failed);
  });
  btn.replaceWith(img);
});

// Ask the server how remote images should be treated. Until this answers, the
// renderer assumes `ask`, which is the safe direction to be wrong in.
(async function _loadRemoteImageMode() {
  try {
    const res = await fetch('/api/img/mode', { credentials: 'same-origin' });
    if (!res.ok) return;
    const data = await res.json();
    if (data && data.mode) setRemoteImageMode(data.mode);
  } catch (_e) { /* keep the safe default */ }
})();

// Delegated click handler for thinking toggle (CSP-safe, no inline onclick)
document.addEventListener('click', function(e) {
  const header = e.target.closest('.thinking-header[data-thinking-id]');
  if (!header) return;
  const id = header.dataset.thinkingId;
  const content = document.getElementById(id);
  const toggle = document.getElementById(id + '-toggle');
  if (!content || !toggle) return;

  const willExpand = !content.classList.contains('expanded');
  _setThinkingExpanded(content, toggle, header, willExpand);

  // Persist by content hash so the choice survives a refresh.
  const hash = _hashThinkingContent(content);
  if (!hash) return;
  const set = _loadExpandedSet();
  if (willExpand) set.add(hash);
  else set.delete(hash);
  _saveExpandedSet(set);
});

// Watch the chat history; whenever a thinking section appears, expand it if
// its hash matches one the user previously expanded.
(function _watchThinking() {
  if (window._thinkingWatcherWired) return;
  window._thinkingWatcherWired = true;
  const _apply = (root) => {
    if (!root || !root.querySelectorAll) return;
    const sections = root.matches?.('.thinking-section')
      ? [root]
      : [...root.querySelectorAll('.thinking-section')];
    if (!sections.length) return;
    const set = _loadExpandedSet();
    if (!set.size) return;
    for (const sec of sections) {
      const content = sec.querySelector('.thinking-content');
      if (!content) continue;
      if (content.classList.contains('expanded')) continue;
      const hash = _hashThinkingContent(content);
      if (!hash || !set.has(hash)) continue;
      const header = sec.querySelector('.thinking-header[data-thinking-id]');
      const id = header?.dataset.thinkingId;
      const toggle = id ? document.getElementById(id + '-toggle') : null;
      _setThinkingExpanded(content, toggle, header, true);
    }
  };
  const start = () => {
    const root = document.body;
    if (!root) return;
    _apply(root);
    new MutationObserver((mutations) => {
      for (const m of mutations) {
        for (const node of m.addedNodes) {
          if (node.nodeType === 1) _apply(node);
        }
      }
    }).observe(root, { childList: true, subtree: true });
  };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start, { once: true });
  } else {
    start();
  }
})();

function _endpointNameFromUrl(url) {
  try {
    const parsed = new URL(url, window.location.origin);
    return parsed.host || parsed.hostname || 'Model endpoint';
  } catch (_) {
    return 'Model endpoint';
  }
}

function _appendEndpointAddButtons(root) {
  if (!root || !root.querySelectorAll) return;
  const anchors = root.matches?.('a[href]')
    ? [root]
    : [...root.querySelectorAll('a[href]')];
  for (const anchor of anchors) {
    if (anchor.dataset.endpointAddChecked === '1') continue;
    anchor.dataset.endpointAddChecked = '1';
    const href = anchor.getAttribute('href') || '';
    if (!_isModelEndpointUrl(href)) continue;
    if (anchor.nextElementSibling?.classList?.contains('model-endpoint-add-btn')) continue;

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'model-endpoint-add-btn';
    btn.dataset.endpointUrl = new URL(href, window.location.origin).href.replace(/\/+$/, '');
    btn.title = 'Add this OpenAI-compatible endpoint to the model picker';
    btn.innerHTML = '<span aria-hidden="true">+</span><span>Add to model picker</span>';
    anchor.insertAdjacentElement('afterend', btn);
  }
}

async function _registerEndpointFromButton(btn) {
  const baseUrl = String(btn?.dataset?.endpointUrl || '').trim();
  if (!baseUrl || !_isModelEndpointUrl(baseUrl)) return;
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span aria-hidden="true">...</span><span>Adding</span>';
  try {
    const existingRes = await fetch('/api/model-endpoints', { credentials: 'same-origin' });
    if (existingRes.ok) {
      const endpoints = await existingRes.json();
      const existing = Array.isArray(endpoints)
        ? endpoints.find((ep) => String(ep.base_url || '').replace(/\/+$/, '') === baseUrl)
        : null;
      if (existing) {
        btn.classList.add('added');
        btn.innerHTML = '<span aria-hidden="true">✓</span><span>Already added</span>';
        window.dispatchEvent(new CustomEvent('ge:model-endpoints-updated', { detail: { baseUrl } }));
        if (window.modelsModule?.refreshModels) window.modelsModule.refreshModels(true);
        if (window.sessionModule?.updateModelPicker) window.sessionModule.updateModelPicker();
        uiModule.showToast?.(`Already in model picker: ${existing.name || _endpointNameFromUrl(baseUrl)}`);
        return;
      }
    }

    const parsed = new URL(baseUrl, window.location.origin);
    const fd = new FormData();
    fd.append('base_url', baseUrl);
    fd.append('name', _endpointNameFromUrl(baseUrl));
    fd.append('model_type', 'llm');
    fd.append('endpoint_kind', 'auto');
    fd.append('skip_probe', 'true');
    if (/^(localhost|127\.0\.0\.1|0\.0\.0\.0)$/i.test(parsed.hostname)) {
      fd.append('container_local', 'true');
    }
    const res = await fetch('/api/model-endpoints', {
      method: 'POST',
      credentials: 'same-origin',
      body: fd,
    });
    if (!res.ok) {
      const body = await res.text().catch(() => '');
      throw new Error(`HTTP ${res.status}${body ? ': ' + body.slice(0, 160) : ''}`);
    }
    btn.classList.add('added');
    btn.innerHTML = '<span aria-hidden="true">✓</span><span>Added</span>';
    window.dispatchEvent(new CustomEvent('ge:model-endpoints-updated', { detail: { baseUrl } }));
    if (window.modelsModule?.refreshModels) await window.modelsModule.refreshModels(true);
    if (window.sessionModule?.updateModelPicker) window.sessionModule.updateModelPicker();
    uiModule.showToast?.(`Model endpoint added: ${_endpointNameFromUrl(baseUrl)}`);
  } catch (err) {
    btn.disabled = false;
    btn.innerHTML = original;
    uiModule.showError?.(`Add endpoint failed: ${err.message || err}`);
  }
}

(function _watchModelEndpointLinks() {
  if (window._modelEndpointLinkWatcherWired) return;
  window._modelEndpointLinkWatcherWired = true;

  document.addEventListener('click', (e) => {
    const btn = e.target.closest?.('.model-endpoint-add-btn');
    if (!btn) return;
    e.preventDefault();
    e.stopPropagation();
    _registerEndpointFromButton(btn);
  });

  const start = () => {
    const root = document.body;
    if (!root) return;
    _appendEndpointAddButtons(root);
    new MutationObserver((mutations) => {
      for (const m of mutations) {
        for (const node of m.addedNodes) {
          if (node.nodeType === 1) _appendEndpointAddButtons(node);
        }
      }
    }).observe(root, { childList: true, subtree: true });
  };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start, { once: true });
  } else {
    start();
  }
})();
