// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/markdown/extras.js
//
// The owner, 2026-12-08: "a light expansion of the Markdown capabilities...
// Maximize what's available for... beautiful markdown." What `mdToHtml` did not
// draw before this, each as a pure string pass it calls at the right point:
//
//   * nested lists, `+` bullets, `1)` numbers, and a numbered list that starts
//     where it says (`buildLists`) — an indented item used to print as text;
//   * GitHub callouts, `> [!NOTE]` and its four siblings, folded with
//     `> [!NOTE]-` (`applyCallouts`);
//   * footnotes, `[^1]` and `[^1]: text` (`extractFootnotes`);
//   * table columns aligned by their `:---:` row (`tableAlignments`);
//   * `==highlighted==` text (`markHighlights`);
//   * a file name on a code block, ```` ```py app.py ```` or `title="app.py"`
//     (`codeFileName`), and line numbers on a long block (`lineGutter`).
//
// Every pass runs on text `mdToHtml` has already escaped, after the code
// blocks and inline code are out of it, so none of them can reach code.
// No DOM: importable and testable under node.

// ── Lists ────────────────────────────────────────────────────────────────────

const LIST_LINE_RE = /^([ \t]*)(?:([-*+])|(\d{1,9})([.)]))[ \t]+(.*)$/;

function _indentOf(ws) {
  return ws.replace(/\t/g, '    ').length;
}

function _parseListLine(line) {
  const m = LIST_LINE_RE.exec(line);
  if (!m) return null;
  return {
    indent: _indentOf(m[1]),
    ordered: !m[2],
    num: m[3] ? parseInt(m[3], 10) : 1,
    text: m[5],
  };
}

function _itemHtml(text) {
  const task = /^\[([ xX])\][ \t]+(.*)$/.exec(text);
  if (task) {
    const done = task[1].toLowerCase() === 'x';
    // A box a reader can tick in place (`chat.js`), by click or Space.
    return `<li class="task-item${done ? ' task-done' : ''}"><span class="task-check" role="checkbox" tabindex="0" aria-checked="${done}" aria-label="Done"></span><span class="task-text">${task[2]}</span>`;
  }
  return `<li>${text}`;
}

function _openList(item) {
  if (!item.ordered) return '<ul>';
  return item.num !== 1 ? `<ol start="${item.num}">` : '<ol>';
}

function _renderList(items) {
  let out = '';
  const stack = [];
  for (const it of items) {
    const tag = it.ordered ? 'ol' : 'ul';
    if (!stack.length) {
      out += _openList(it);
      stack.push({ indent: it.indent, tag });
    } else if (it.indent > stack[stack.length - 1].indent) {
      // A deeper item opens a list inside the item above it, still open.
      out += _openList(it);
      stack.push({ indent: it.indent, tag });
    } else {
      while (stack.length > 1 && it.indent < stack[stack.length - 1].indent) {
        out += `</li></${stack.pop().tag}>`;
      }
      const cur = stack[stack.length - 1];
      out += '</li>';
      if (cur.tag !== tag) {
        out += `</${cur.tag}>` + _openList(it);
        cur.tag = tag;
      }
    }
    out += _itemHtml(it.text);
  }
  while (stack.length) out += `</li></${stack.pop().tag}>`;
  return out;
}

/**
 * Every run of list lines becomes one list, nested by indentation. A blank
 * line ends a list, as it always has here: the streaming renderer freezes a
 * block at a blank line, so a list that reached across one would draw
 * differently mid-stream and at the end. A numbered list that starts at 3
 * keeps its 3 (`<ol start>`), so items split by a blank line count on.
 * Each list is one line of HTML, so the paragraph pass leaves it alone.
 */
export function buildLists(src) {
  const lines = String(src == null ? '' : src).split('\n');
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    const first = _parseListLine(lines[i]);
    if (!first) { out.push(lines[i]); continue; }
    const items = [first];
    let j = i + 1;
    for (; j < lines.length; j++) {
      const it = _parseListLine(lines[j]);
      if (it) { items.push(it); continue; }
      // A wrapped line indented under an item belongs to that item.
      if (/^[ \t]+\S/.test(lines[j]) && _indentOf(/^[ \t]*/.exec(lines[j])[0]) > items[items.length - 1].indent) {
        items[items.length - 1].text += '<br>' + lines[j].trim();
        continue;
      }
      break;
    }
    // Items indented less than the first are its siblings.
    const base = Math.min(...items.map((it) => it.indent));
    items.forEach((it) => { it.indent -= base; });
    out.push(_renderList(items));
    i = j - 1;
  }
  return out.join('\n');
}

// ── Callouts ─────────────────────────────────────────────────────────────────

const CALLOUTS = {
  note: { title: 'Note', icon: '<path d="M12 16v-4"/><path d="M12 8h.01"/><circle cx="12" cy="12" r="10"/>' },
  tip: { title: 'Tip', icon: '<path d="M9 18h6"/><path d="M10 22h4"/><path d="M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2z"/>' },
  important: { title: 'Important', icon: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/><path d="M12 7v4"/><path d="M12 14h.01"/>' },
  warning: { title: 'Warning', icon: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4"/><path d="M12 17h.01"/>' },
  caution: { title: 'Caution', icon: '<polygon points="7.9 2 16.1 2 22 7.9 22 16.1 16.1 22 7.9 22 2 16.1 2 7.9"/><path d="M12 8v4"/><path d="M12 16h.01"/>' },
};

/**
 * `> [!WARNING]` as the first line of a quote makes it a callout, as on
 * GitHub. Text after the marker on that line replaces the title. Runs on the
 * `<blockquote><p>…</p>…</blockquote>` the quote pass draws, one quote a line.
 *
 * `> [!NOTE]-` folds the callout shut behind its title, and `> [!NOTE]+`
 * folds it but opens it, as in Obsidian: a `<details>` that keeps its look.
 */
export function applyCallouts(html) {
  return String(html).replace(
    /^<blockquote><p>\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]([+-]?)[ \t]*([^<]*)<\/p>(.*)<\/blockquote>$/gim,
    (_m, kind, fold, title, rest) => {
      const k = kind.toLowerCase();
      const c = CALLOUTS[k];
      const icon = `<span class="md-callout-icon"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${c.icon}</svg></span>`;
      const name = title.trim() || c.title;
      if (fold) {
        return `<details class="md-callout md-callout-${k} md-callout-fold"${fold === '+' ? ' open' : ''}>`
          + `<summary class="md-callout-title">${icon}${name}</summary>${rest}</details>`;
      }
      return `<blockquote class="md-callout md-callout-${k}"><p class="md-callout-title">${icon}${name}</p>${rest}</blockquote>`;
    },
  );
}

// ── Footnotes ────────────────────────────────────────────────────────────────

const FOOTNOTE_DEF_RE = /^\[\^([^\]\s]{1,40})\]:[ \t]+(.*)$/;

function _plain(text) {
  return text
    .replace(/___[A-Z_]+_\d+___/g, '')
    .replace(/[*_~`=]/g, '')
    .replace(/"/g, '&quot;')
    .trim();
}

/**
 * `[^x]: text` lines come out of the body and are listed at its end, numbered
 * in the order the body first cites them; each `[^x]` becomes that number,
 * raised, with the note's text as its tooltip. No in-page links: a chat holds
 * many replies, and an id or `#hash` here would collide or move the page.
 * A reference with no note, or a note never cited, is left as written.
 */
export function extractFootnotes(src) {
  const text = String(src == null ? '' : src);
  if (text.indexOf('[^') < 0) return text;
  const defs = new Map();
  const body = [];
  for (const line of text.split('\n')) {
    const m = FOOTNOTE_DEF_RE.exec(line);
    if (m && !defs.has(m[1])) { defs.set(m[1], m[2].trim()); continue; }
    body.push(line);
  }
  if (!defs.size) return text;
  const order = [];
  let joined = body.join('\n').replace(/\[\^([^\]\s]{1,40})\]/g, (whole, id) => {
    if (!defs.has(id)) return whole;
    let n = order.indexOf(id) + 1;
    if (!n) { order.push(id); n = order.length; }
    return `<sup class="md-fnref" title="${_plain(defs.get(id))}">${n}</sup>`;
  });
  const unused = [...defs.keys()].filter((id) => !order.includes(id));
  if (!order.length) return text;
  const items = order.map((id) => `<li>${defs.get(id)}</li>`).join('');
  joined = joined.replace(/\n+$/, '');
  const leftover = unused.map((id) => `[^${id}]: ${defs.get(id)}`).join('\n');
  return `${joined}${leftover ? '\n' + leftover : ''}\n\n<section class="md-footnotes"><ol>${items}</ol></section>`;
}

// ── Tables ───────────────────────────────────────────────────────────────────

/** `left`, `center`, `right` or `''` for each cell of a `|:---|:---:|---:|` row. */
export function tableAlignments(cells) {
  return (cells || []).map((cell) => {
    const c = String(cell).trim();
    const left = c.startsWith(':');
    const right = c.endsWith(':') && c.length > 1;
    if (left && right) return 'center';
    if (right) return 'right';
    if (left) return 'left';
    return '';
  });
}

// ── Highlight ────────────────────────────────────────────────────────────────

/** `==text==` → `<mark>`. Not `a == b`: the text must touch both markers. */
export function markHighlights(html) {
  return String(html).replace(/(?<![=\w])==(?=\S)([^=\n]+?)(?<=\S)==(?![=\w])/g, '<mark>$1</mark>');
}

// ── Code blocks ──────────────────────────────────────────────────────────────

const FILE_ATTR_RE = /\b(?:title|file|filename)=(?:"([^"]+)"|'([^']+)'|(\S+))/i;
const FILE_NAME_RE = /^[\w./-]*\w\.\w{1,10}$/;

/**
 * The file a fence's info string names: ```` ```py app.py ````,
 * ```` ```py title="app.py" ```` or `filename=app.py`. `''` when it names none.
 */
export function codeFileName(info) {
  const rest = String(info == null ? '' : info).trim().replace(/^[A-Za-z0-9_+#.-]+/, '').trim();
  if (!rest) return '';
  const attr = FILE_ATTR_RE.exec(rest);
  if (attr) return (attr[1] || attr[2] || attr[3] || '').trim();
  const first = rest.split(/\s+/)[0].replace(/^[{(]|[})]$/g, '');
  return FILE_NAME_RE.test(first) ? first : '';
}

/** Whether a block shows line numbers: asked for, or long enough to need them. */
export function wantsLineNumbers(info, lineCount) {
  const i = String(info || '');
  if (/\b(?:no-?line-?numbers|nolinenums)\b/i.test(i)) return false;
  if (/\b(?:showLineNumbers|linenums|line-?numbers|numberLines)\b/i.test(i)) return true;
  return lineCount >= 12;
}

/**
 * The numbers beside a block, as their own column. They are not in the
 * `<code>`: copy, edit and run read the code alone, and the highlighter
 * rewrites the `<code>`'s contents, which would take numbers inside it along.
 */
export function lineGutter(lineCount) {
  let nums = '';
  for (let n = 1; n <= lineCount; n++) nums += (n > 1 ? '\n' : '') + n;
  return `<span class="code-gutter" aria-hidden="true">${nums}</span>`;
}
