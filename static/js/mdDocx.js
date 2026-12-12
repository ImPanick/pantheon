// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2486`. A written document as a Word file that looks like what the writer
// wrote: headings at every level, paragraphs (one Enter is a line break, as
// the preview shows it), bold, italic, strikethrough, code, links, bulleted,
// numbered and nested lists, checklists, quotes, code blocks, tables with
// their column alignment, dividers, formulas, footnotes and images.
//
// Two halves. `parseMarkdown` and `parseInline` turn the text into plain
// blocks and runs, with no DOM and no library, so the rules are tested under
// node. `buildDocument` hands those to the `docx` library the page loads
// (`static/lib/docx.umd.min.js`, passed in as `docx`). `exportAsDocx` in
// `document.js` calls it; `loadImage` is how it gets a picture's bytes.

import { splitTableRow } from './markdown/tableRow.js';

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/;
const HEADING = /^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$/;
const RULE = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
const QUOTE = /^ {0,3}> ?(.*)$/;
const ITEM = /^([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+(.*)$/;
const TASK = /^\[([ xX])\][ \t]+(.*)$/;
const DELIM = /^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$/;
const FOOTDEF = /^ {0,3}\[\^([^\]\s]+)\]:[ \t]?(.*)$/;

const _indent = (s) => s.replace(/\t/g, '    ').length;

function _startsBlock(line) {
  return FENCE.test(line) || HEADING.test(line) || RULE.test(line) || QUOTE.test(line)
    || ITEM.test(line) || /^ {0,3}\$\$/.test(line);
}

/**
 * The document as blocks:
 *   {type:'heading', level, text} · {type:'para', lines} · {type:'code', lang, text}
 *   {type:'math', tex} · {type:'rule'} · {type:'quote', blocks}
 *   {type:'list', items:[{level, ordered, start, check, lines}]}
 *   {type:'table', align, head, rows}
 * and `footnotes`, label → lines, for every `[^label]: note`.
 */
export function parseMarkdown(src) {
  const all = String(src ?? '').replace(/\r\n?/g, '\n').split('\n');
  // Footnote definitions come out first, wherever they are, with their
  // indented lines; a `[^x]:` inside a code block stays code.
  const footnotes = new Map();
  const lines = [];
  let fence = '';
  for (let i = 0; i < all.length; i += 1) {
    const line = all[i];
    const f = line.match(FENCE);
    if (f) {
      if (!fence) fence = f[1][0].repeat(3);
      else if (f[1].startsWith(fence) && !f[2]) fence = '';
      lines.push(line);
      continue;
    }
    const d = !fence && line.match(FOOTDEF);
    if (d) {
      const note = [d[2]];
      while (i + 1 < all.length && /^(?: {2,}|\t)\S/.test(all[i + 1])) note.push(all[(i += 1)].trim());
      if (!footnotes.has(d[1])) footnotes.set(d[1], note.filter((l, k) => k === 0 || l));
      continue;
    }
    lines.push(line);
  }
  return { blocks: _blocks(lines), footnotes };
}

function _blocks(lines) {
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }

    const f = line.match(FENCE);
    if (f) {
      const close = new RegExp(`^ {0,3}\\${f[1][0]}{${f[1].length},}\\s*$`);
      const body = [];
      i += 1;
      while (i < lines.length && !close.test(lines[i])) {
        body.push(lines[i]);
        i += 1;
      }
      i += 1;
      out.push({ type: 'code', lang: (f[2] || '').toLowerCase(), text: body.join('\n') });
      continue;
    }

    const m1 = line.match(/^ {0,3}\$\$(.*?)\$\$\s*$/);
    if (m1) { out.push({ type: 'math', tex: m1[1].trim() }); i += 1; continue; }
    if (/^ {0,3}\$\$/.test(line)) {
      const body = [line.replace(/^ {0,3}\$\$/, '')];
      i += 1;
      while (i < lines.length && !/\$\$\s*$/.test(lines[i])) { body.push(lines[i]); i += 1; }
      if (i < lines.length) body.push(lines[i].replace(/\$\$\s*$/, ''));
      i += 1;
      out.push({ type: 'math', tex: body.join('\n').trim() });
      continue;
    }

    const h = line.match(HEADING);
    if (h) { out.push({ type: 'heading', level: h[1].length, text: (h[2] || '').trim() }); i += 1; continue; }

    if (RULE.test(line)) { out.push({ type: 'rule' }); i += 1; continue; }

    if (QUOTE.test(line)) {
      const inner = [];
      while (i < lines.length && lines[i].trim()) {
        const q = lines[i].match(QUOTE);
        inner.push(q ? q[1] : lines[i]);
        i += 1;
      }
      out.push({ type: 'quote', blocks: _blocks(inner) });
      continue;
    }

    if (line.includes('|') && i + 1 < lines.length && DELIM.test(lines[i + 1]) && lines[i + 1].includes('-')) {
      const head = splitTableRow(line);
      const align = splitTableRow(lines[i + 1]).map((c) => (
        c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : c.startsWith(':') ? 'left' : ''));
      const rows = [];
      i += 2;
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        const cells = splitTableRow(lines[i]);
        rows.push(head.map((_, k) => cells[k] ?? ''));
        i += 1;
      }
      out.push({ type: 'table', align: head.map((_, k) => align[k] || ''), head, rows });
      continue;
    }

    if (ITEM.test(line)) {
      const items = [];
      const stack = [];   // the indents of the open levels
      while (i < lines.length) {
        const cur = lines[i];
        const it = cur.match(ITEM);
        if (it && !RULE.test(cur)) {
          const ind = _indent(it[1]);
          while (stack.length && ind < stack[stack.length - 1]) stack.pop();
          if (!stack.length || ind > stack[stack.length - 1] + 1) stack.push(ind);
          else stack[stack.length - 1] = Math.min(stack[stack.length - 1], ind);
          const ordered = /\d/.test(it[2]);
          const t = it[3].match(TASK);
          items.push({
            level: Math.min(stack.length - 1, 8),
            ordered,
            start: ordered ? parseInt(it[2], 10) : 1,
            check: t ? t[1] !== ' ' : null,
            lines: [t ? t[2] : it[3]],
          });
          i += 1;
          continue;
        }
        if (!cur.trim()) {
          // A blank line ends the list unless the next line carries it on.
          const next = lines[i + 1];
          if (next !== undefined && (ITEM.test(next) || /^(?: {2,}|\t)\S/.test(next))) { i += 1; continue; }
          break;
        }
        if (_startsBlock(cur) && !/^(?: {2,}|\t)/.test(cur)) break;
        items[items.length - 1].lines.push(cur.trim());
        i += 1;
      }
      out.push({ type: 'list', items });
      continue;
    }

    const para = [];
    while (i < lines.length && lines[i].trim() && !(para.length && _startsBlock(lines[i]))) {
      if (para.length && lines[i].includes('|') && DELIM.test(lines[i + 1] || '') && (lines[i + 1] || '').includes('-')) break;
      para.push(lines[i].replace(/^[ \t]+/, '').replace(/(?: {2,}|\\)$/, ''));
      i += 1;
    }
    out.push({ type: 'para', lines: para });
  }
  return out;
}

// ── Inline ──

const SAFE_LINK = /^(?:https?:|mailto:)/i;

function _closer(text, from, delim) {
  for (let k = from; k <= text.length - delim.length; k += 1) {
    if (text[k] === '\\') { k += 1; continue; }
    if (text[k] === '`') {
      const n = text.slice(k).match(/^`+/)[0].length;
      const end = text.indexOf('`'.repeat(n), k + n);
      if (end !== -1) { k = end + n - 1; continue; }
    }
    if (text.startsWith(delim, k) && text[k - 1] !== ' ' && text[k - 1] !== '\t'
      && !(delim.length === 1 && (text[k + 1] === delim || text[k - 1] === delim))
      && !(delim[0] === '_' && /\w/.test(text[k + delim.length] || ''))) return k;
  }
  return -1;
}

/**
 * One line's runs: `{text, bold, italics, strike, code, math, href}`, and
 * `{footnote: label}` and `{image: {alt, src}}`. Marks nest; a code span or a
 * formula holds no markup.
 */
export function parseInline(text, marks = {}) {
  const out = [];
  let buf = '';
  const flush = () => { if (buf) { out.push({ ...marks, text: buf }); buf = ''; } };
  const s = String(text ?? '');
  let k = 0;
  while (k < s.length) {
    const c = s[k];
    const rest = s.slice(k);
    if (c === '\\' && /[\\`*_{}[\]()#+\-.!|~$<>]/.test(s[k + 1] || '')) { buf += s[k + 1]; k += 2; continue; }
    if (c === '`') {
      const n = rest.match(/^`+/)[0].length;
      const end = s.indexOf('`'.repeat(n), k + n);
      if (end !== -1) {
        flush();
        out.push({ ...marks, code: true, text: s.slice(k + n, end).replace(/^ (.*) $/, '$1') });
        k = end + n;
        continue;
      }
    }
    let m = rest.match(/^\[\^([^\]\s]+)\]/);
    if (m) { flush(); out.push({ footnote: m[1] }); k += m[0].length; continue; }
    m = rest.match(/^!\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)/);
    if (m) { flush(); out.push({ image: { alt: m[1], src: m[2] } }); k += m[0].length; continue; }
    m = rest.match(/^\[((?:\\.|[^\]\\])+)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)/);
    if (m) {
      flush();
      const href = SAFE_LINK.test(m[2]) ? m[2] : null;
      out.push(...parseInline(m[1], href ? { ...marks, href } : marks));
      k += m[0].length;
      continue;
    }
    m = rest.match(/^<((?:https?:|mailto:)[^>\s]+)>/i);
    if (m) { flush(); out.push({ ...marks, href: m[1], text: m[1].replace(/^mailto:/i, '') }); k += m[0].length; continue; }
    m = rest.match(/^\\\((.+?)\\\)/);
    if (m) { flush(); out.push({ ...marks, math: true, text: m[1].trim() }); k += m[0].length; continue; }
    if (c === '$' && s[k + 1] !== '$' && !/[$\d]/.test(s[k - 1] || '')) {
      m = rest.match(/^\$(?=\S)([^$\n]+?)(?<=\S)\$(?![$\d])/);
      if (m) { flush(); out.push({ ...marks, math: true, text: m[1] }); k += m[0].length; continue; }
    }
    const delim = ['***', '___', '**', '__', '~~', '*', '_'].find((d) => s.startsWith(d, k));
    if (delim && /\S/.test(s[k + delim.length] || '') && !(delim[0] === '_' && /\w/.test(s[k - 1] || ''))) {
      const end = _closer(s, k + delim.length + 1, delim);
      if (end !== -1) {
        flush();
        const inner = s.slice(k + delim.length, end);
        const add = delim.length === 3 ? { bold: true, italics: true }
          : delim === '~~' ? { strike: true }
            : delim.length === 2 ? { bold: true } : { italics: true };
        out.push(...parseInline(inner, { ...marks, ...add }));
        k = end + delim.length;
        continue;
      }
    }
    buf += c;
    k += 1;
  }
  flush();
  return out;
}

/** Letter paper where it is the custom (the Americas' letter countries and the Philippines), A4 elsewhere. */
export function pageSizeFor(locale) {
  const region = (String(locale || '').match(/[-_]([A-Za-z]{2})\b/) || [])[1];
  return ['US', 'CA', 'MX', 'PH', 'CL', 'CO', 'VE', 'GT', 'CR', 'PA', 'PR', 'DO', 'SV', 'NI']
    .includes((region || '').toUpperCase()) ? 'letter' : 'a4';
}

const PAGE = {
  letter: { width: 12240, height: 15840 },
  a4: { width: 11906, height: 16838 },
  legal: { width: 12240, height: 20160 },   // `B2558`
};
const twip = (mm) => Math.round((Number(mm) || 0) * 1440 / 25.4);
const MONO = 'Consolas';
const CODE_FILL = 'F2F2F2';
const MAX_IMAGE_WIDTH = 600;   // pixels: the text width at one-inch margins

/**
 * The Word document for `md`. `docx` is the library; `title` goes in the
 * file's properties; `locale` picks the paper; `code` (a language name) sets
 * a document that is code, not prose, in a code font throughout;
 * `loadImage(src)` answers `{data, type, width, height}` or null.
 *
 * `layout` (`B2558`, `src/page_layout.py`) is the document's page setup: the
 * paper and which way round, the margins, a header and footer (a different
 * pair on the first page) and page numbers. Without one the paper comes from
 * the locale and Word's own margins apply, as before.
 */
export async function buildDocument(docx, md, { title = '', locale = '', code = '', loadImage = null, layout = null } = {}) {
  const {
    Document, Paragraph, TextRun, HeadingLevel, ExternalHyperlink, FootnoteReferenceRun,
    Table, TableRow, TableCell, WidthType, ShadingType, BorderStyle, ImageRun, AlignmentType,
    LevelFormat, Header, Footer, PageNumber, PageOrientation,
  } = docx;

  const { blocks, footnotes } = code ? { blocks: [], footnotes: new Map() } : parseMarkdown(md);
  const noteNumber = new Map();   // label → Word's footnote number, in order of first mention
  const notes = {};
  const images = new Map();
  const numbering = [];
  const numberingRefs = new Set();
  let listCount = 0;

  const listRef = (ordered, start) => {
    const ref = ordered ? `pantheon-ol-${start}` : 'pantheon-ul';
    if (!numberingRefs.has(ref)) {
      numberingRefs.add(ref);
      const bullets = ['•', '◦', '▪'];
      numbering.push({
        reference: ref,
        levels: Array.from({ length: 9 }, (_, lvl) => ({
          level: lvl,
          format: ordered ? [LevelFormat.DECIMAL, LevelFormat.LOWER_LETTER, LevelFormat.LOWER_ROMAN][lvl % 3] : LevelFormat.BULLET,
          text: ordered ? `%${lvl + 1}.` : bullets[lvl % 3],
          start: lvl === 0 ? start : 1,
          alignment: AlignmentType.LEFT,
          style: { paragraph: { indent: { left: 720 * (lvl + 1), hanging: 360 } } },
        })),
      });
    }
    return ref;
  };

  const runsOf = async (line, base = {}) => {
    const kids = [];
    for (const r of parseInline(line)) {
      if (r.footnote !== undefined) {
        const def = footnotes.get(r.footnote);
        if (!def) { kids.push(new TextRun({ ...base, text: `[^${r.footnote}]` })); continue; }
        if (!noteNumber.has(r.footnote)) {
          const n = noteNumber.size + 1;
          noteNumber.set(r.footnote, n);
          notes[n] = { children: [new Paragraph({ style: 'FootnoteText', children: await runsOfLines(def) })] };
        }
        kids.push(new FootnoteReferenceRun(noteNumber.get(r.footnote)));
        continue;
      }
      if (r.image) { kids.push(...(await imageRuns(r.image, base))); continue; }
      const opts = {
        ...base,
        text: r.text,
        bold: r.bold || base.bold || undefined,
        italics: r.italics || base.italics || undefined,
        strike: r.strike || undefined,
      };
      if (r.code) Object.assign(opts, { font: MONO, size: 20, shading: { type: ShadingType.CLEAR, color: 'auto', fill: CODE_FILL } });
      if (r.math) Object.assign(opts, { font: 'Cambria Math', italics: true });
      if (r.href) {
        kids.push(new ExternalHyperlink({ link: r.href, children: [new TextRun({ ...opts, style: 'Hyperlink' })] }));
      } else {
        kids.push(new TextRun(opts));
      }
    }
    return kids;
  };

  const runsOfLines = async (lines, base = {}) => {
    const kids = [];
    for (let n = 0; n < lines.length; n += 1) {
      if (n) kids.push(new TextRun({ break: 1 }));
      kids.push(...(await runsOf(lines[n], base)));
    }
    return kids;
  };

  const imageRuns = async ({ alt, src }, base) => {
    let img = images.get(src);
    if (img === undefined) {
      try { img = loadImage ? await loadImage(src) : null; } catch (_) { img = null; }
      images.set(src, img);
    }
    if (!img || !img.data) {
      return [new TextRun({ ...base, text: alt ? `[${alt}]` : '[image]', italics: true })];
    }
    const scale = Math.min(1, MAX_IMAGE_WIDTH / (img.width || MAX_IMAGE_WIDTH));
    return [new ImageRun({
      type: img.type,
      data: img.data,
      transformation: { width: Math.round((img.width || MAX_IMAGE_WIDTH) * scale), height: Math.round((img.height || 300) * scale) },
      altText: alt ? { name: alt.slice(0, 80), description: alt, title: alt.slice(0, 80) } : undefined,
    })];
  };

  const HEADINGS = [HeadingLevel.HEADING_1, HeadingLevel.HEADING_2, HeadingLevel.HEADING_3,
    HeadingLevel.HEADING_4, HeadingLevel.HEADING_5, HeadingLevel.HEADING_6];

  const render = async (list, ctx = {}) => {
    const out = [];
    for (const b of list) {
      const quoteIndent = ctx.quote ? { left: 720 * ctx.quote } : undefined;
      const quoteBorder = ctx.quote
        ? { left: { style: BorderStyle.SINGLE, size: 12, color: 'BFBFBF', space: 12 } } : undefined;
      if (b.type === 'heading') {
        out.push(new Paragraph({ heading: HEADINGS[b.level - 1], children: await runsOf(b.text), indent: quoteIndent }));
      } else if (b.type === 'para') {
        out.push(new Paragraph({
          children: await runsOfLines(b.lines, ctx.quote ? { italics: true } : {}),
          indent: quoteIndent, border: quoteBorder,
        }));
      } else if (b.type === 'code') {
        out.push(new Paragraph({
          children: _lineRuns(b.text.split('\n'), (t) => new TextRun({ text: t, font: MONO, size: 20 }), TextRun),
          shading: { type: ShadingType.CLEAR, color: 'auto', fill: CODE_FILL },
          spacing: { before: 120, after: 120 },
          keepLines: true,
          indent: quoteIndent,
        }));
      } else if (b.type === 'math') {
        out.push(new Paragraph({
          alignment: AlignmentType.CENTER,
          children: _lineRuns(b.tex.split('\n'), (t) => new TextRun({ text: t, font: 'Cambria Math', italics: true }), TextRun),
        }));
      } else if (b.type === 'rule') {
        out.push(new Paragraph({
          children: [],
          border: { bottom: { style: BorderStyle.SINGLE, size: 6, color: 'BFBFBF', space: 1 } },
        }));
      } else if (b.type === 'quote') {
        out.push(...(await render(b.blocks, { quote: (ctx.quote || 0) + 1 })));
      } else if (b.type === 'list') {
        listCount += 1;
        // Each run of items at a level counts from its own start: a new
        // instance of the numbering whenever a numbered level begins again.
        const instances = [];
        let prevLevel = -1;
        for (const it of b.items) {
          if (it.check !== null) {
            out.push(new Paragraph({
              indent: { left: 720 * (it.level + 1) + (quoteIndent?.left || 0), hanging: 360 },
              children: [new TextRun({ text: it.check ? '☒\t' : '☐\t' }),
                ...(await runsOfLines(it.lines, it.check ? { strike: false } : {}))],
              tabStops: [{ type: 'left', position: 720 * (it.level + 1) + (quoteIndent?.left || 0) }],
            }));
            prevLevel = it.level;
            continue;
          }
          if (it.level > prevLevel || !instances[it.level] || instances[it.level].ordered !== it.ordered) {
            instances[it.level] = { ordered: it.ordered, start: it.start, id: listCount * 100 + it.level + (it.ordered ? 0 : 50) };
            instances.length = it.level + 1;
          }
          prevLevel = it.level;
          out.push(new Paragraph({
            numbering: { reference: listRef(it.ordered, it.ordered ? instances[it.level].start : 1), level: it.level, instance: instances[it.level].id },
            children: await runsOfLines(it.lines),
            indent: quoteIndent ? { left: 720 * (it.level + 1) + quoteIndent.left, hanging: 360 } : undefined,
          }));
        }
      } else if (b.type === 'table') {
        const align = (a) => (a === 'center' ? AlignmentType.CENTER : a === 'right' ? AlignmentType.RIGHT : AlignmentType.LEFT);
        const border = { style: BorderStyle.SINGLE, size: 4, color: 'BFBFBF' };
        const cell = async (text, k, head) => new TableCell({
          children: [new Paragraph({ alignment: align(b.align[k]), children: await runsOf(text, head ? { bold: true } : {}) })],
          shading: head ? { type: ShadingType.CLEAR, color: 'auto', fill: 'F2F2F2' } : undefined,
          margins: { top: 60, bottom: 60, left: 100, right: 100 },
        });
        // One cell at a time, so footnotes are numbered in reading order.
        const rowOf = async (cells, head) => {
          const kids = [];
          for (let k = 0; k < cells.length; k += 1) kids.push(await cell(cells[k], k, head));
          return new TableRow({ tableHeader: head || undefined, children: kids });
        };
        const rows = [await rowOf(b.head, true)];
        for (const r of b.rows) rows.push(await rowOf(r, false));
        out.push(new Table({
          rows,
          width: { size: 100, type: WidthType.PERCENTAGE },
          borders: { top: border, bottom: border, left: border, right: border, insideHorizontal: border, insideVertical: border },
        }));
        out.push(new Paragraph({ children: [] }));
      }
    }
    return out;
  };

  // `B2558`. The section: the page, and the header and footer drawn by the
  // same renderer as the body, so a logo or a bold name comes out as written.
  const sectionOf = async (children) => {
    const size = { ...PAGE[(layout && PAGE[layout.size]) ? layout.size : pageSizeFor(locale)] };
    if (layout && layout.orientation === 'landscape') size.orientation = PageOrientation.LANDSCAPE;
    const properties = { page: { size } };
    if (!layout) return { properties, children };
    const m = layout.margins || {};
    properties.page.margin = { top: twip(m.top), right: twip(m.right), bottom: twip(m.bottom), left: twip(m.left) };
    const first = !!layout.different_first;
    if (first) properties.titlePage = true;
    const at = layout.number_at || 'footer-center';
    const numbers = layout.page_numbers === 'n' ? [PageNumber.CURRENT]
      : layout.page_numbers === 'n_of_m' ? ['Page ', PageNumber.CURRENT, ' of ', PageNumber.TOTAL_PAGES] : null;
    const ALIGN = { left: AlignmentType.LEFT, center: AlignmentType.CENTER, right: AlignmentType.RIGHT };
    // A letterhead's first page carries no number, as Word's own "different
    // first page" leaves it.
    const part = async (text, place, onFirst) => {
      const kids = text ? await render(parseMarkdown(text).blocks) : [];
      if (numbers && !onFirst && at.startsWith(place)) {
        kids.push(new Paragraph({ alignment: ALIGN[at.split('-')[1]], children: [new TextRun({ children: numbers })] }));
      }
      return kids;
    };
    const out = { properties, children };
    for (const [place, Part, key] of [['header', Header, 'headers'], ['footer', Footer, 'footers']]) {
      const parts = {};
      const main = await part(layout[place], place, false);
      if (main.length) parts.default = new Part({ children: main });
      if (first) {
        const opening = await part(layout[`first_${place}`], place, true);
        parts.first = new Part({ children: opening.length ? opening : [new Paragraph({ children: [] })] });
      }
      if (Object.keys(parts).length) out[key] = parts;
    }
    return out;
  };

  if (code) {
    const lines = String(md ?? '').split('\n');
    return new Document({
      title: title || undefined,
      sections: [await sectionOf(
        [new Paragraph({ children: _lineRuns(lines, (t) => new TextRun({ text: t, font: MONO, size: 20 }), TextRun) })])],
    });
  }

  const children = await render(blocks);
  const section = await sectionOf(children);
  return new Document({
    title: title || undefined,
    numbering: { config: numbering },
    footnotes: notes,
    styles: { default: wordStyles(layout) },
    sections: [section],
  });
}

/** The document's default styles: Calibri as before, or a brand kit's fonts
 *  and colours (`B2559`) for the body and the headings. */
export function wordStyles(layout) {
  const s = (layout && layout.style) || {};
  const hex = (v) => (/^#[0-9a-fA-F]{6}$/.test(v || '') ? v.slice(1).toUpperCase() : '');
  const run = { font: s.font || 'Calibri', size: 22 };
  if (hex(s.color)) run.color = hex(s.color);
  const out = { document: { run, paragraph: { spacing: { after: 160, line: 276 } } } };
  const head = {};
  if (s.heading_font) head.font = s.heading_font;
  if (hex(s.accent || s.color)) head.color = hex(s.accent || s.color);
  if (Object.keys(head).length) {
    for (const level of ['heading1', 'heading2', 'heading3', 'heading4', 'heading5', 'heading6']) {
      out[level] = { run: { ...head } };
    }
  }
  return out;
}

function _lineRuns(lines, make, TextRun) {
  const kids = [];
  lines.forEach((t, n) => {
    if (n) kids.push(new TextRun({ break: 1 }));
    kids.push(make(t));
  });
  return kids;
}

export default { parseMarkdown, parseInline, pageSizeFor, buildDocument, wordStyles };
