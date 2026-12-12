// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/mentions.js — `B2555`. Name someone in a comment with "@".
//
// Typing "@" and a few letters in a comment box offers the people whose name
// or username starts that way (the people directory, `GET /api/people`, as the
// share boxes use it). Picking one writes "@username", which is what the
// server reads (`src/mentions.py`): a person named in a card comment or a
// design note who can open that card or design hears about it in their inbox.
// A name that is not a person, or a person who cannot open the item, is plain
// text and tells nobody.

import { findPeople, personLabel } from './peoplePicker.js';

// The same shape the server reads: "@" not inside a word or an address.
const TYPING = /(?:^|[^\w@.])@([a-z0-9][a-z0-9._-]{0,63}|)$/i;

/** The "@word" being typed just before *caret*, or `null`. */
export function mentionAt(text, caret) {
  const before = String(text || '').slice(0, caret);
  const m = TYPING.exec(before);
  if (!m) return null;
  return { query: m[1], start: caret - m[1].length - 1, end: caret };
}

/** *text* with the "@word" at *at* replaced by "@username ". */
export function insertMention(text, at, username) {
  const s = String(text || '');
  const put = `@${username} `;
  const rest = s.slice(at.end).replace(/^[a-z0-9._-]*/i, '').replace(/^ /, '');
  return { text: s.slice(0, at.start) + put + rest, caret: at.start + put.length };
}

let _seq = 0;

/** Offer people as "@name" is typed in *box*. Idempotent per box. */
export function offerMentions(box) {
  if (!box || box.dataset.mentions) return;
  box.dataset.mentions = '1';
  const list = document.createElement('ul');
  list.className = 'mention-list';
  list.id = `mention-list-${++_seq}`;
  list.setAttribute('role', 'listbox');
  list.hidden = true;
  box.insertAdjacentElement('afterend', list);
  box.setAttribute('aria-autocomplete', 'list');
  box.setAttribute('aria-controls', list.id);
  let people = [];
  let pick = 0;
  let at = null;
  let asked = 0;

  const close = () => { list.hidden = true; people = []; at = null; box.removeAttribute('aria-activedescendant'); };
  const mark = () => {
    [...list.children].forEach((li, i) => li.setAttribute('aria-selected', String(i === pick)));
    const on = list.children[pick];
    if (on) box.setAttribute('aria-activedescendant', on.id);
  };
  const choose = (p) => {
    if (!at || !p) return;
    const put = insertMention(box.value, at, p.username);
    box.value = put.text;
    box.setSelectionRange(put.caret, put.caret);
    box.dispatchEvent(new Event('input', { bubbles: true }));
    close();
    box.focus();
  };
  const draw = () => {
    list.replaceChildren();
    people.forEach((p, i) => {
      const li = document.createElement('li');
      li.id = `${list.id}-${i}`;
      li.setAttribute('role', 'option');
      const who = document.createElement('strong');
      who.textContent = `@${p.username}`;
      li.appendChild(who);
      const label = personLabel(p);
      if (label) li.appendChild(document.createTextNode(` ${label}`));
      li.addEventListener('mousedown', (e) => { e.preventDefault(); choose(p); });
      list.appendChild(li);
    });
    list.hidden = !people.length;
    pick = 0;
    mark();
  };
  const look = async () => {
    at = mentionAt(box.value, box.selectionStart);
    if (!at) { close(); return; }
    const seq = ++asked;
    const found = await findPeople(at.query, { limit: 6 });
    if (seq !== asked) return;   // typed on meanwhile
    people = found;
    draw();
  };
  box.addEventListener('input', (e) => { if (e.isTrusted !== false) look(); });
  box.addEventListener('keydown', (e) => {
    if (list.hidden || !people.length) return;
    if (e.key === 'ArrowDown') { pick = (pick + 1) % people.length; mark(); e.preventDefault(); }
    else if (e.key === 'ArrowUp') { pick = (pick + people.length - 1) % people.length; mark(); e.preventDefault(); }
    else if (e.key === 'Enter' || e.key === 'Tab') { choose(people[pick]); e.preventDefault(); }
    else if (e.key === 'Escape') { close(); e.preventDefault(); e.stopPropagation(); }
  });
  box.addEventListener('blur', () => setTimeout(close, 120));
}
