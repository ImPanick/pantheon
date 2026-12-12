// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/pageLayout.js — `B2558`. A document's page setup, on paper.
//
// The layout is the dict `src/page_layout.py` keeps on a document or a
// template: paper, which way round, margins, a header and footer (a
// different pair on the first page) and page numbers. *Export as Word* reads
// it in `mdDocx.js`; this draws it for *Print as PDF* as the `@page` rules of
// the printed page. A printed header or footer is a page-margin box, which
// holds words, a picture and the page counter, not a whole Markdown block, so
// the header's Markdown is read for its words (`parseInline`, the same reader
// as the Word export) and its first picture, such as a logo.

import { parseInline, pageSizeFor } from './mdDocx.js';

/** Paper in millimetres, portrait. */
export const PAPER_MM = {
  letter: [215.9, 279.4],
  a4: [210, 297],
  legal: [215.9, 355.6],
};

export const PAPER_WORDS = { '': 'Your usual paper', letter: 'Letter', a4: 'A4', legal: 'Legal' };
export const PLACE_WORDS = {
  'header-left': 'Top left', 'header-center': 'Top centre', 'header-right': 'Top right',
  'footer-left': 'Bottom left', 'footer-center': 'Bottom centre', 'footer-right': 'Bottom right',
};

/** What a header or footer prints as: its words, line by line, and the first
 *  picture in it (only one on this server or on the web over https). */
export function regionText(md) {
  let image = null;
  const lines = [];
  for (const raw of String(md || '').split('\n')) {
    const line = raw.replace(/^\s{0,3}(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)/, '');
    let text = '';
    for (const r of parseInline(line)) {
      if (r.image) {
        if (!image && /^(\/(?!\/)|https:\/\/)/.test(r.image.src || '')) image = r.image.src;
        continue;
      }
      if (r.text) text += r.text;
    }
    if (text.trim() || lines.length) lines.push(text.trimEnd());
  }
  while (lines.length && !lines[lines.length - 1]) lines.pop();
  return { image, text: lines.join('\n') };
}

/** A CSS string literal that cannot end its string, its rule or the
 *  `<style>` element it is printed in. */
export function cssString(text) {
  return '"' + String(text)
    .replace(/\\/g, '\\\\')
    .replace(/"/g, '\\"')
    .replace(/</g, '\\3C ')
    .replace(/>/g, '\\3E ')
    .replace(/\r?\n/g, '\\A ')
    .replace(/[\u0000-\u001F\u007F]/g, ' ') + '"';
}

const BOX = { 'header-left': 'top-left', 'header-center': 'top-center', 'header-right': 'top-right',
  'footer-left': 'bottom-left', 'footer-center': 'bottom-center', 'footer-right': 'bottom-right' };

function _boxes(layout, onFirst) {
  const boxes = {};
  const add = (box, tokens) => { boxes[box] = (boxes[box] ? boxes[box].concat(['"  "']) : []).concat(tokens); };
  for (const place of ['header', 'footer']) {
    const md = onFirst ? layout[`first_${place}`] : layout[place];
    const { image, text } = regionText(md);
    const tokens = [];
    if (image) tokens.push(`url(${cssString(image)})`);
    if (text) tokens.push(cssString((image ? '\n' : '') + text));
    if (tokens.length) add(place === 'header' ? 'top-left' : 'bottom-left', tokens);
  }
  // A letterhead's first page carries no number (as the Word export).
  if (!onFirst && layout.page_numbers && layout.page_numbers !== 'none') {
    const at = BOX[layout.number_at] || 'bottom-center';
    add(at, layout.page_numbers === 'n_of_m'
      ? ['"Page "', 'counter(page)', '" of "', 'counter(pages)'] : ['counter(page)']);
  }
  return boxes;
}

function _boxRules(boxes, all) {
  return all.map((box) => {
    const content = boxes[box] ? boxes[box].join(' ') : 'none';
    const v = box.startsWith('top') ? 'bottom' : 'top';
    return `@${box}{content:${content};white-space:pre-wrap;vertical-align:${v};`
      + `font:9pt/1.3 sans-serif;color:#444;text-align:${box.split('-')[1]}}`;
  }).join('');
}

/**
 * The print rules for `layout`: `@page` with the paper, the margins and the
 * header, footer and page number in its margin boxes, and `@page :first`
 * when the first page differs. `locale` picks the paper when the layout
 * leaves it to "your usual paper".
 */
/** `B2559`. A brand kit's look on the printed page: the body font and
 *  colour, and the headings' font and accent. Nothing without a style. */
export function styleCss(layout) {
  const s = (layout && layout.style) || {};
  const hex = (v) => (/^#[0-9a-fA-F]{6}$/.test(v || '') ? v : '');
  let css = '';
  const body = [s.font ? `font-family:${cssString(s.font)},sans-serif` : '', hex(s.color) ? `color:${s.color}` : '']
    .filter(Boolean).join(';');
  if (body) css += `body{${body}}`;
  const heads = [s.heading_font ? `font-family:${cssString(s.heading_font)},serif` : '',
    hex(s.accent || s.color) ? `color:${s.accent || s.color}` : ''].filter(Boolean).join(';');
  if (heads) css += `h1,h2,h3,h4,h5,h6{${heads}}`;
  return css;
}

export function printCss(layout, { locale = '' } = {}) {
  if (!layout) return '@page{margin:14mm}';
  const size = PAPER_MM[layout.size] ? layout.size : pageSizeFor(locale);
  let [w, h] = PAPER_MM[size];
  if (layout.orientation === 'landscape') [w, h] = [h, w];
  const m = layout.margins || {};
  const mm = (v) => `${Number(v) || 0}mm`;
  const main = _boxes(layout, false);
  const all = Object.values(BOX);
  let css = `@page{size:${w}mm ${h}mm;margin:${mm(m.top)} ${mm(m.right)} ${mm(m.bottom)} ${mm(m.left)};`
    + _boxRules(main, all.filter((b) => main[b])) + '}';
  if (layout.different_first) {
    css += '@page :first{' + _boxRules(_boxes(layout, true), all) + '}';
  }
  return css + styleCss(layout);
}

export default { PAPER_MM, PAPER_WORDS, PLACE_WORDS, regionText, cssString, printCss, styleCss };
