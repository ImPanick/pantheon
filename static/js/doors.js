// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/doors.js
//
// `B3020`. The three doors. Pantheon has about twenty ways to start a job, and
// no page said which to use. The owner, 2026-12-26: "refinement", then "Three
// doors". Nothing is taken away: three ways come first, and each says in a line
// when it is the one to use.
//
//   Ask       Apollo   it should happen now
//   Schedule  Tasks    it repeats, or something sets it off
//   Track     Boards   it has several pieces, or several people
//
// This file holds when to use each, for its page, and the menu of ways it opens
// onto. The words on the tiles are in the markup (`index.html`). A way in the menu
// is a door that already exists, pressed as a person would press it, so a tool
// that is switched off is off here too (`ui_visibility.js`, the one table).

import { bindMenuDismiss } from './escMenuStack.js';
import { toolShown } from './ui_visibility.js';
import { topPortalZ } from './toolWindowZOrder.js';

const _press = (id) => () => { document.getElementById(id)?.click(); };

/** The doors, in order. `page` is what the page has always been called. */
export const DOORS = Object.freeze({
  ask: Object.freeze({ word: 'Ask', page: 'Apollo', when: 'For something you want done now.' }),
  schedule: Object.freeze({ word: 'Schedule', page: 'Tasks', when: 'For work that repeats, or that something sets off.' }),
  track: Object.freeze({ word: 'Track', page: 'Boards', when: 'For work with several pieces or several people.' }),
});

/** What each door opens onto: `{ tool, label, hint, open }`. `tool` is its row
 *  in `TOOL_VISIBILITY`, or null for a way with no switch of its own. */
export const WAYS = Object.freeze({
  ask: Object.freeze([
    { tool: 'agents', label: 'Agents', hint: 'Type @ in the box to use one here', open: _press('tool-agents-btn') },
    { tool: 'brain', label: 'Skills', hint: 'Type / in the box to run one here',
      open: () => import('./skills.js').then((m) => m.openSkillsWindow('browse')) },
    { tool: 'research', label: 'Deep Research', hint: 'A long answer with its sources', open: _press('tool-research-btn') },
    { tool: 'network', label: 'Network', hint: 'Draw a change and get a plan for it', open: _press('tool-network-btn') },
    { tool: null, label: 'Host playbooks', hint: 'Named fixes for your machines',
      open: () => { window.settingsModule?.open('hosts'); } },
  ]),
  schedule: Object.freeze([
    { tool: 'agents', label: 'Agents', hint: 'Every agent, and the ones you summoned', open: _press('tool-agents-btn') },
    { tool: 'workbench', label: 'Workbench', hint: 'The same tasks, drawn as steps', open: _press('tool-workbench-btn') },
  ]),
});

/** The ways of a door this person can use now. */
export function waysOf(door, shown = toolShown) {
  return (WAYS[door] || []).filter((w) => !w.tool || shown(w.tool));
}

/** The line under a page's name that says when it is the one to use. */
export function whenLine(words, cls = '') {
  const p = document.createElement('p');
  p.className = `door-when ${cls}`.trim();
  p.textContent = words;
  return p;
}

let _open = null;

function _menu(anchor, door) {
  if (_open) { const was = _open; _open = null; was.close(); if (was.anchor === anchor) return; }
  const menu = document.createElement('div');
  menu.className = 'door-menu';
  menu.setAttribute('role', 'menu');
  menu.setAttribute('aria-label', `More ways to ${DOORS[door].word.toLowerCase()}`);
  let close = () => {};
  for (const way of waysOf(door)) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'door-way';
    b.setAttribute('role', 'menuitem');
    const name = document.createElement('span');
    name.className = 'door-way-name';
    name.textContent = way.label;
    const hint = document.createElement('span');
    hint.className = 'door-way-hint';
    hint.textContent = way.hint;
    b.append(name, hint);
    b.addEventListener('click', () => { close(); way.open(); });
    menu.appendChild(b);
  }
  document.body.appendChild(menu);
  menu.style.zIndex = String(topPortalZ());
  const at = anchor.getBoundingClientRect();
  const left = Math.max(8, Math.min(at.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - 8));
  let top = at.bottom + 6;
  if (top + menu.offsetHeight > window.innerHeight - 8) top = Math.max(8, at.top - menu.offsetHeight - 6);
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
  anchor.setAttribute('aria-expanded', 'true');
  close = bindMenuDismiss(menu, () => {
    menu.remove();
    anchor.setAttribute('aria-expanded', 'false');
    if (_open && _open.menu === menu) _open = null;
  }, (ev) => !menu.contains(ev.target) && !anchor.contains(ev.target));
  _open = { menu, anchor, close };
}

/** *More ways*: the button on a door's own page that opens its menu. */
export function waysButton(door, cls = '') {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = `door-more ${cls}`.trim();
  b.textContent = 'More ways';
  b.setAttribute('aria-haspopup', 'menu');
  b.setAttribute('aria-expanded', 'false');
  b.addEventListener('click', () => _menu(b, door));
  return b;
}

export default { DOORS, WAYS, waysOf, whenLine, waysButton };
