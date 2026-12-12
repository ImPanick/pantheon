// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/pageSetupDialog.js — `B2558`. Page setup for a document.
//
// The paper and which way round, the margins, a header and a footer (a
// different pair on the first page, as a letterhead has), and page numbers.
// *Print as PDF* and *Export as Word* both read what is set here
// (`pageLayout.js`, `mdDocx.js`). The caller saves it: a document through
// `PUT /api/document/{id}/layout`, which checks and keeps it
// (`src/page_layout.py`); a refusal is shown in its own words. A header or
// footer is Markdown, so a template's `{{Field}}` and a logo picture work
// there as in the text.

import { PAPER_WORDS, PLACE_WORDS } from './pageLayout.js';

const DEFAULT_MARGIN = 25;

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function _labelled(text, control) {
  const l = _el('label', 'page-dlg-field');
  l.appendChild(_el('span', 'page-dlg-label', text));
  l.appendChild(control);
  return l;
}

function _select(options, value) {
  const s = _el('select', 'page-dlg-input');
  for (const [v, words] of options) s.appendChild(new Option(words, v));
  s.value = value;
  return s;
}

function _area(value, placeholder) {
  const t = _el('textarea', 'page-dlg-input page-dlg-area');
  t.rows = 2;
  t.maxLength = 2000;
  t.value = value || '';
  t.placeholder = placeholder;
  return t;
}

/** The layout the dialog's controls say, as `src/page_layout.py` reads it.
 *  A brand kit's look (`style`, `B2559`) has no control here and is kept. */
export function layoutFrom(c, base = null) {
  return {
    ...(base && base.style ? { style: base.style } : {}),
    size: c.size.value,
    orientation: c.orientation.value,
    margins: Object.fromEntries(Object.entries(c.margins).map(([side, i]) => [side, Number(i.value)])),
    header: c.header.value,
    footer: c.footer.value,
    different_first: c.differentFirst.checked,
    first_header: c.differentFirst.checked ? c.firstHeader.value : '',
    first_footer: c.differentFirst.checked ? c.firstFooter.value : '',
    page_numbers: c.pageNumbers.value,
    number_at: c.numberAt.value,
  };
}

/**
 * Open page setup.
 *
 *   layout  the current layout, or null for none
 *   title   the dialog's heading
 *   save    `async (layout | null) => void`; throws an Error whose message
 *           is shown. Null clears the setup back to the defaults.
 *   locked  `B2559`: the parts a document's template keeps as they are
 *           (`header`, `footer`, `layout`), shown and not offered to change
 */
export const LOCK_WORDS = { header: 'header', footer: 'footer', layout: 'paper, margins and page numbers' };

/** The sentence under the heading when a template locks parts of the page. */
export function lockedSentence(locked) {
  const words = (locked || []).map((p) => LOCK_WORDS[p]).filter(Boolean);
  return words.length ? `The template this document was made from keeps its ${words.join(' and ')} as they are.` : '';
}

export function openPageSetup({ layout = null, title = 'Page setup', save, locked = [] } = {}) {
  const L = layout || {};
  const m = L.margins || {};
  const dlg = _el('dialog', 'share-dlg page-dlg');
  dlg.setAttribute('aria-label', title);
  const head = _el('header', 'share-dlg-h');
  head.appendChild(_el('h3', 'share-dlg-t', title));
  const x = _el('button', 'share-dlg-x', '×');
  x.type = 'button';
  x.setAttribute('aria-label', 'Close');
  x.addEventListener('click', () => dlg.close());
  head.appendChild(x);
  dlg.appendChild(head);
  dlg.appendChild(_el('p', 'share-dlg-lead',
    'Print as PDF and Export as Word use this. A header or footer can hold a picture, such as a logo, and template fields.'));
  if (lockedSentence(locked)) dlg.appendChild(_el('p', 'share-dlg-lead page-dlg-locked', lockedSentence(locked)));

  const form = _el('form', 'page-dlg-form');
  const c = {
    size: _select(Object.entries(PAPER_WORDS), L.size || ''),
    orientation: _select([['portrait', 'Portrait'], ['landscape', 'Landscape']], L.orientation || 'portrait'),
    margins: {},
    header: _area(L.header, 'Top of every page'),
    footer: _area(L.footer, 'Bottom of every page'),
    differentFirst: _el('input'),
    firstHeader: _area(L.first_header, 'Top of the first page'),
    firstFooter: _area(L.first_footer, 'Bottom of the first page'),
    pageNumbers: _select([['none', 'None'], ['n', '1, 2, 3'], ['n_of_m', 'Page 1 of 3']], L.page_numbers || 'none'),
    numberAt: _select(Object.entries(PLACE_WORDS), L.number_at || 'footer-center'),
  };

  const paper = _el('div', 'page-dlg-row');
  paper.append(_labelled('Paper', c.size), _labelled('Orientation', c.orientation));
  form.appendChild(paper);

  const margins = _el('fieldset', 'page-dlg-margins');
  margins.appendChild(_el('legend', 'page-dlg-label', 'Margins (mm)'));
  for (const [side, words] of [['top', 'Top'], ['right', 'Right'], ['bottom', 'Bottom'], ['left', 'Left']]) {
    const i = _el('input', 'page-dlg-input');
    i.type = 'number';
    i.min = '5';
    i.max = '60';
    i.step = '1';
    i.value = String(m[side] ?? DEFAULT_MARGIN);
    c.margins[side] = i;
    margins.appendChild(_labelled(words, i));
  }
  form.appendChild(margins);

  form.appendChild(_labelled('Header', c.header));
  form.appendChild(_labelled('Footer', c.footer));

  c.differentFirst.type = 'checkbox';
  c.differentFirst.checked = !!L.different_first;
  const firstToggle = _el('label', 'page-dlg-check');
  firstToggle.append(c.differentFirst, _el('span', null, 'Different first page'));
  form.appendChild(firstToggle);
  const firstBox = _el('div', 'page-dlg-first');
  firstBox.append(_labelled('First page header', c.firstHeader), _labelled('First page footer', c.firstFooter));
  firstBox.hidden = !c.differentFirst.checked;
  c.differentFirst.addEventListener('change', () => { firstBox.hidden = !c.differentFirst.checked; });
  form.appendChild(firstBox);

  const numbers = _el('div', 'page-dlg-row');
  numbers.append(_labelled('Page numbers', c.pageNumbers), _labelled('Where', c.numberAt));
  form.appendChild(numbers);

  const problem = _el('p', 'share-dlg-problem');
  problem.setAttribute('role', 'alert');
  problem.hidden = true;
  const say = (err) => { problem.textContent = err ? err.message : ''; problem.hidden = !err; };

  const actions = _el('div', 'page-dlg-actions');
  const reset = _el('button', 'share-dlg-remove', 'Use the defaults');
  reset.type = 'button';
  // `B2559`. What the template keeps stays readable and is not offered.
  const keeps = new Set(locked || []);
  const off = [];
  if (keeps.has('header')) off.push(c.header, c.firstHeader);
  if (keeps.has('footer')) off.push(c.footer, c.firstFooter);
  if (keeps.has('layout')) off.push(c.size, c.orientation, ...Object.values(c.margins), c.differentFirst, c.pageNumbers, c.numberAt);
  for (const control of off) control.disabled = true;
  if (keeps.size) reset.hidden = true;
  const go = _el('button', 'share-dlg-go', 'Save');
  go.type = 'submit';
  actions.append(reset, go);
  form.appendChild(actions);
  form.appendChild(problem);
  dlg.appendChild(form);

  const run = async (next) => {
    go.disabled = reset.disabled = true;
    try {
      await save(next);
      dlg.close();
    } catch (err) { say(err); } finally { go.disabled = reset.disabled = false; }
  };
  form.addEventListener('submit', (ev) => { ev.preventDefault(); run(layoutFrom(c, L)); });
  reset.addEventListener('click', () => run(null));

  dlg.addEventListener('close', () => dlg.remove());
  document.body.appendChild(dlg);
  try { dlg.showModal(); } catch (_) { dlg.setAttribute('open', ''); }
  c.size.focus();
  return dlg;
}

export default { openPageSetup, layoutFrom, lockedSentence };
