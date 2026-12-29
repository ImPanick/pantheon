// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/agents/agentsWindow.js
//
// `P24-12` / `P24-13` / `P24-14` (first cut). The Agents hall: a scrolling
// roster of pre-configured agents, each a job done end to end — find one, read
// what it will do, hire it in two clicks, and watch it work.
//
// Laid out the way PandaOS lays out its board (the owner's screenshots of
// 2026-10-22, the plan's § 4), top to bottom:
//
//   * **Your agents** — a card per hire, with a count and *Show less*;
//   * a search box over the whole catalogue (*Search 18 agents…*);
//   * a row of chips, one per section with its count;
//   * the catalogue, one titled section per chip, cards in a grid with
//     *Show more*; a hired agent stays in place with **Hired** across it.
//
// Three views in one window, with a `← Agents` back line inside it: the hall,
// an agent's page (what it does, when it starts, what it may do without asking,
// the tools it will lack for this person, its runbook, and the hire form), and
// a hire's own page (*Run now*, *Pause*, *Fire*, the update offer, its runs and
// their reports, its notebook).
//
// **Every rule is the server's** (`routes/agent_routes.py`): who may see which
// hire, what a hire may be given, what an effect may be set to. A refusal is
// shown in the server's sentence (`agentsApi.js`). The markup is built with
// `createElement` and `textContent`, so no server string is parsed as HTML —
// a manifest is a file a person may have written.
//
// A tool window like the workstation screen's (`workstationScreen.js`):
// `modalManager` for the dock, `windowDrag` for moving it, the back stack for
// Escape and Back, `/agents` for its URL.

import * as Modals from '../modalManager.js?v=20261009census';
import { makeWindowDraggable } from '../windowDrag.js';
import * as Api from './agentsApi.js';
import * as Lens from './agentsLens.js';
import { accessAsk, givenFirst } from '../accessAsk.js';

export const MODAL_ID = 'agents-modal';

/** How many cards a section shows before *Show more* — the board's one row. */
export const SECTION_PREVIEW = 6;
/** How many hires the strip shows before *Show more*. */
export const STRIP_PREVIEW = 7;
/** `B2701`. How many rows a group shows before *Show more* in the list view,
 *  and how many cards the one list of *No groups* shows. */
export const LIST_PREVIEW = 10;
export const FLAT_PREVIEW = 24;
/** `B2702`. Where the hall's sort, grouping, view and quick filters are kept
 *  between visits, on this browser only. */
export const LENS_KEY = 'pantheon-agents-lens';

export const AGENT_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" '
  + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" '
  + 'aria-hidden="true"><rect x="4" y="8" width="16" height="12" rx="3"/>'
  + '<path d="M12 4v4"/><circle cx="12" cy="3" r="1"/><path d="M9 13h.01M15 13h.01M9.5 16.5h5"/></svg>';

/** What each effect means, in the words a person reads. The keys are
 *  `ToolEffect`'s values (`src/tool_capabilities.py`). */
export const EFFECT_WORDS = {
  read_public: 'read public pages',
  read_workspace: 'read files in your projects',
  read_private: 'read your mail, notes, calendar and documents',
  // `B1656`: `web_fetch` carries this too, and it is the row a web reader's
  // reading is drawn by (`read_public` is only the agent browser's looking),
  // so it names reading as well as searching.
  brokered_network_read: 'search and read the web',
  user_interaction: 'ask you a question',
  write_workspace: 'write files in your projects',
  write_private: 'write to your documents, notes, contacts and calendar',
  execute_code: 'run commands',
  network_egress: 'reach other sites and machines',
  external_side_effect: 'send mail or act outside Pantheon',
  ui_side_effect: "change what Pantheon's screen shows",
  admin_change: "change Pantheon's settings",
  // `B1660`: a `write_file` over a file that was there is one too (and a
  // shell's `mv` over one, `B1622`), so the row names overwriting as the
  // approval card does ("Can permanently delete or overwrite").
  destructive: 'delete or overwrite things',
};
export const RULE_WORDS = { allow: 'without asking', ask: 'asks you first', never: 'never' };
export const STATUS_WORDS = { on: 'On', paused: 'Paused', attention: 'Needs you', trial: 'Trial' };
/** How many teams the row shows before *Show more* — the board's one row. */
export const TEAMS_PREVIEW = 6;
const RUN_WORDS = {
  queued: 'Queued', running: 'Running', success: 'Done', error: 'Failed', skipped: 'Skipped',
  aborted: 'Stopped', waiting: 'Waiting for you',
};

// ── state ───────────────────────────────────────────────────────────────────

let _win = null;
let _data = null;           // the last GET /api/agents
let _view = { kind: 'hall' };
let _query = '';
let _section = '';          // '' = All
let _expanded = new Set();  // section ids showing every card
let _stripAll = false;
let _teamsAll = false;
let _everyone = false;
let _busy = false;
// `B2700`–`B2703`. How the hall is looked at (`agentsLens.js`), the facts each
// agent is sorted by (worked out once per answer from the server, never per
// keystroke), *Shuffle*'s seed, and the one lens menu that is open.
let _lens = _readLens();
let _index = null;
let _seed = (Date.now() >>> 0) || 1;
let _openMenu = null;

// ── small builders ──────────────────────────────────────────────────────────

function _el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null && text !== '') node.textContent = String(text);
  return node;
}

function _button(cls, text, onClick, { title } = {}) {
  const b = _el('button', cls, text);
  b.type = 'button';
  if (title) b.title = title;
  b.addEventListener('click', (e) => { e.preventDefault(); onClick(e); });
  return b;
}

function _clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); }

function _readLens() {
  try {
    const raw = globalThis.localStorage && globalThis.localStorage.getItem(LENS_KEY);
    return Lens.cleanLens(raw ? JSON.parse(raw) : null);
  } catch (_) { return Lens.cleanLens(null); }
}

function _saveLens() {
  try {
    if (globalThis.localStorage) globalThis.localStorage.setItem(LENS_KEY, JSON.stringify(_lens));
  } catch (_) { /* a private window refuses storage; the lens still holds for this visit */ }
}

function _say(text, { error = false } = {}) {
  if (!_win) return;
  _win.note.textContent = text || '';
  _win.note.hidden = !text;
  _win.note.classList.toggle('agents-note-error', !!error);
}

function _when(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleString(undefined, { weekday: 'short', day: 'numeric', month: 'short',
    hour: '2-digit', minute: '2-digit' });
}

function _tz() {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (_) { return ''; }
}

/** The initial on a card's face: the agent's own first letter, so two cards
 *  side by side are told apart without an icon set to keep in step. */
function _initial(name) {
  const s = String(name || '?').trim();
  return (s[0] || '?').toUpperCase();
}

// ── the pure parts (exported for the tests) ──────────────────────────────────

/** Which agents a query, a chip and the quick filters leave, in the
 *  catalogue's own order. `B2703`: every word of the query has to appear
 *  somewhere in the agent (`agentsLens.findAgents`), so *"weekly sales"* finds
 *  a weekly sales report whose tagline puts the words the other way round. */
export function filterAgents(agents, query, section, facets = [], index = null) {
  return Lens.findAgents(agents, { query, section, facets, index });
}

/** Sections in the hall's order, each with the agents a filter left — empty
 *  sections are left out, so a chip never opens on nothing. */
export function groupBySection(sections, agents) {
  const out = [];
  for (const s of sections || []) {
    const inIt = (agents || []).filter((a) => a.section === s.id);
    if (inIt.length) out.push({ ...s, agents: inIt });
  }
  return out;
}

/** What a hire form's values are, read off its fields, for `POST …/hire`. */
export function readInputs(specs, form) {
  const out = {};
  for (const spec of specs || []) {
    const field = form.querySelector(`[data-input="${spec.key}"]`);
    if (!field) continue;
    if (spec.kind === 'boolean') { out[spec.key] = !!field.checked; continue; }
    const raw = String(field.value || '').trim();
    if (!raw) continue;
    if (spec.kind === 'number') { out[spec.key] = Number(raw); continue; }
    if (spec.kind === 'list') {
      out[spec.key] = raw.split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
      continue;
    }
    out[spec.key] = raw;
  }
  return out;
}

// ── the window ──────────────────────────────────────────────────────────────

function _build() {
  const modal = _el('div', 'modal agents-modal');
  modal.id = MODAL_ID;
  const content = _el('div', 'modal-content agents-content');
  content.setAttribute('role', 'dialog');
  content.setAttribute('aria-label', 'Agents');
  const header = _el('div', 'modal-header');
  const title = _el('h4', 'agents-title');
  const icon = _el('span', 'agents-title-icon');
  icon.innerHTML = AGENT_ICON;   // a constant above, never server text
  title.appendChild(icon);
  title.appendChild(document.createTextNode('Agents'));
  const close = _el('button', 'close-btn');
  close.type = 'button';
  close.title = 'Close';
  close.setAttribute('aria-label', 'Close');
  close.textContent = '✖';
  close.addEventListener('click', (e) => { e.preventDefault(); closeAgents(); });
  header.appendChild(title);
  header.appendChild(close);
  const note = _el('p', 'agents-note');
  note.setAttribute('role', 'status');
  note.setAttribute('aria-live', 'polite');
  note.hidden = true;
  const body = _el('div', 'modal-body agents-body');
  content.appendChild(header);
  content.appendChild(note);
  content.appendChild(body);
  modal.appendChild(content);
  return { modal, content, header, note, body };
}

async function _load() {
  const res = await Api.listAgents({ everyone: _everyone });
  if (!_win) return false;
  if (!res.ok) { _say(res.refusal.sentence, { error: true }); return false; }
  _data = res.data;
  _index = Lens.indexAgents(_data);
  return true;
}

function _render() {
  if (!_win) return;
  _closeMenu();
  _clear(_win.body);
  if (!_data) {
    _win.body.appendChild(_el('p', 'agents-empty', 'Reading the hall…'));
    return;
  }
  if (_view.kind === 'agent') _renderAgent(_view.agent);
  else if (_view.kind === 'hire') _renderHire(_view.hire);
  else if (_view.kind === 'team') _renderTeam(_view.team);
  else if (_view.kind === 'workshop') _renderWorkshop(_view);
  else _renderHall();
}

function _back(onto = 'hall') {
  return _button('agents-back', '← Agents', () => { _view = { kind: onto }; _say(''); _render(); });
}

// ── the hall ────────────────────────────────────────────────────────────────

function _renderHall() {
  const body = _win.body;
  const hires = _data.hires || [];
  const agents = _data.agents || [];

  // `B3020`. When this is the page to use (`doors.js` has the three doors').
  body.appendChild(_el('p', 'door-when',
    'For a job one agent does over and over. Summon it here, or type @ in a chat to borrow it once.'));

  // `P24-10`. Said where the agents are, not only in Settings.
  if (_data.ceilings && _data.ceilings.paused) {
    body.appendChild(_el('p', 'agents-attention agents-paused-all',
      'An admin has paused all agents: nothing runs until they are switched back on'
      + (_data.is_admin ? ' in Settings → Agents.' : '.')));
  }

  // Your agents
  const strip = _el('section', 'agents-strip');
  const head = _el('div', 'agents-strip-head');
  head.appendChild(_el('h5', 'agents-h', _everyone ? "Everyone's agents" : 'Your agents'));
  const right = _el('div', 'agents-strip-right');
  right.appendChild(_el('span', 'agents-count', `${hires.length} summoned`));
  // `B2702`. The strip in the order a person asks for.
  if (hires.length > 1) {
    right.appendChild(_lensMenu({
      key: 'hire-sort', label: 'Order', options: Lens.HIRE_SORTS, value: () => _lens.hireSort,
      onPick: (id) => { _lens = { ..._lens, hireSort: id }; _saveLens(); _render(); },
    }));
  }
  if (hires.length > STRIP_PREVIEW) {
    right.appendChild(_button('agents-link', _stripAll ? 'Show less' : `Show more (${hires.length - STRIP_PREVIEW})`,
      () => { _stripAll = !_stripAll; _render(); }));
  }
  if (_data.is_admin) {
    const lab = _el('label', 'agents-everyone');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = _everyone;
    box.addEventListener('change', async () => { _everyone = box.checked; await _load(); _render(); });
    lab.appendChild(box);
    lab.appendChild(document.createTextNode(' Everyone'));
    right.appendChild(lab);
  }
  head.appendChild(right);
  strip.appendChild(head);
  if (!hires.length) {
    strip.appendChild(_el('p', 'agents-empty',
      'No agents summoned yet. Pick one below — it works on its own schedule and reports back.'));
  } else {
    const grid = _el('div', 'agents-grid');
    const ordered = Lens.sortHires(hires, _lens.hireSort);
    (_stripAll ? ordered : ordered.slice(0, STRIP_PREVIEW)).forEach((h) => grid.appendChild(_hireCard(h)));
    strip.appendChild(grid);
  }
  body.appendChild(strip);

  // `P24-21`. Teams: bundles hired in one go.
  const teams = _data.teams || [];
  if (teams.length && !_everyone) {
    const row = _el('section', 'agents-teams');
    const th = _el('div', 'agents-section-head');
    th.appendChild(_el('h5', 'agents-h', 'Teams'));
    if (teams.length > TEAMS_PREVIEW) {
      th.appendChild(_button('agents-link', _teamsAll ? 'Show less' : `Show more (${teams.length - TEAMS_PREVIEW})`,
        () => { _teamsAll = !_teamsAll; _render(); }));
    }
    row.appendChild(th);
    const grid = _el('div', 'agents-grid');
    (_teamsAll ? teams : teams.slice(0, TEAMS_PREVIEW)).forEach((t) => grid.appendChild(_teamCard(t)));
    row.appendChild(grid);
    body.appendChild(row);
  }

  // Search and chips
  const tools = _el('div', 'agents-tools');
  const search = document.createElement('input');
  search.type = 'search';
  search.className = 'agents-search';
  search.placeholder = `Search ${agents.length} agents…`;
  search.setAttribute('aria-label', 'Search the agents');
  search.value = _query;
  search.addEventListener('input', () => { _query = search.value; _renderCatalogue(); });
  tools.appendChild(search);
  if (!_everyone) {
    tools.appendChild(_button('agents-btn agents-new', '+ New agent', () => openWorkshop({ text: null })));
  }
  body.appendChild(tools);
  body.appendChild(_lensBar());
  const chips = _el('div', 'agents-chips');
  chips.setAttribute('role', 'tablist');
  chips.setAttribute('aria-label', 'Sections');
  const addChip = (id, label, count) => {
    const chip = _button('agents-chip', `${label} ${count}`, () => { _section = id; _render(); });
    chip.setAttribute('role', 'tab');
    chip.setAttribute('aria-selected', String(_section === id));
    chip.dataset.section = id;
    chips.appendChild(chip);
  };
  addChip('', 'All', agents.length);
  (_data.sections || []).filter((s) => s.count > 0).forEach((s) => addChip(s.id, s.label, s.count));
  body.appendChild(chips);

  const cat = _el('div', 'agents-catalogue');
  _win.catalogue = cat;
  body.appendChild(cat);
  _renderCatalogue();

  if ((_data.broken || []).length) {
    const broken = _el('details', 'agents-broken');
    broken.appendChild(_el('summary', '', `${_data.broken.length} agent file${_data.broken.length === 1 ? '' : 's'} could not be read`));
    _data.broken.forEach((b) => broken.appendChild(_el('p', '', `${b.folder}: ${b.sentence}`)));
    body.appendChild(broken);
  }
}

function _renderCatalogue() {
  const cat = _win && _win.catalogue;
  if (!cat) return;
  _clear(cat);
  // **Hired** on a card is this person's own hire, also in an admin's Everyone view.
  const hiredIds = new Set((_data.hires || []).filter((h) => h.owner === _data.me)
    .map((h) => h.agent_id));
  const all = _data.agents || [];
  // `B2700`–`B2703`: found, then sorted, then grouped — each step reads the
  // facts `indexAgents` worked out when the hall was read.
  const left = filterAgents(all, _query, _section, _lens.facets, _index);
  const sorted = Lens.sortAgents(left, _lens.sort, { index: _index, seed: _seed });
  const groups = Lens.groupAgents(sorted, _lens.group,
    { sections: _data.sections, families: _data.families, index: _index });
  const narrowed = !!(_query.trim() || _section || _lens.facets.length);
  if (narrowed && all.length) {
    const sum = _el('p', 'agents-lens-summary');
    sum.setAttribute('role', 'status');
    sum.appendChild(_el('span', '', `Showing ${left.length} of ${all.length} agents`));
    sum.appendChild(_button('agents-link', 'Clear', () => {
      _query = ''; _section = ''; _lens = { ..._lens, facets: [] }; _saveLens(); _render();
    }, { title: 'Clear the search, the section and the quick filters' }));
    cat.appendChild(sum);
  }
  if (!groups.length) {
    cat.appendChild(_el('p', 'agents-empty', _lens.facets.length && !_query.trim()
      ? 'No agent passes every filter you ticked. Untick one.'
      : 'No agent matches that. Try fewer words.'));
    return;
  }
  const list = _lens.view === 'list';
  const flat = _lens.group === 'none';
  const preview = flat ? FLAT_PREVIEW : (list ? LIST_PREVIEW : SECTION_PREVIEW);
  for (const g of groups) {
    const sec = _el('section', `agents-section${flat ? ' agents-section-flat' : ''}`);
    if (_lens.group === 'section') sec.dataset.section = g.id;
    sec.dataset.group = g.id;
    const head = _el('div', 'agents-section-head');
    const h = _el('h5', 'agents-h', g.label);
    h.appendChild(_el('span', 'agents-section-count', String(g.agents.length)));
    head.appendChild(h);
    const key = `${_lens.group}:${g.id}`;
    const open = _expanded.has(key) || !!_query;
    if (g.agents.length > preview && !_query) {
      head.appendChild(_button('agents-link', open ? 'Show less' : `Show more (${g.agents.length - preview})`,
        () => { if (open) _expanded.delete(key); else _expanded.add(key); _renderCatalogue(); }));
    }
    sec.appendChild(head);
    const grid = _el('div', list ? 'agents-grid agents-list' : 'agents-grid');
    (open ? g.agents : g.agents.slice(0, preview))
      .forEach((a) => grid.appendChild(_agentCard(a, hiredIds.has(a.id), _lensNote(a))));
    sec.appendChild(grid);
    cat.appendChild(sec);
  }
}

/** `B2700`. The one fact a sort orders by, on the card, so a person can see
 *  why the order is what it is. Nothing for a sort the card already shows. */
function _lensNote(a) {
  const f = _index && _index.get(a.id);
  if (!f) return '';
  switch (_lens.sort) {
    case 'newest': return `Wave ${f.wave}`;
    case 'recent':
      if (!f.hired) return 'Not summoned';
      return f.lastRun ? `Ran ${_when(new Date(f.lastRun).toISOString())}` : 'Not run yet';
    case 'cautious':
    case 'handsoff':
      return f.allowed ? `${f.allowed} thing${f.allowed === 1 ? '' : 's'} without asking` : 'Asks before everything';
    case 'quick': return `Up to ${f.minutes} min a run`;
    case 'toolkit': return `${f.tools} tool${f.tools === 1 ? '' : 's'}`;
    default: return '';
  }
}

// ── the lens bar (`B2700`–`B2702`) ───────────────────────────────────────────

const LENS_ICONS = {
  sort: '<path d="M7 4v16M3 8l4-4 4 4M17 20V4M13 16l4 4 4-4"/>',
  group: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>'
    + '<rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  filter: '<path d="M3 5h18l-7 8v6l-4 2v-8z"/>',
  shuffle: '<path d="M16 3h5v5M4 20 21 3M21 16v5h-5M15 15l6 6M4 4l5 5"/>',
  cards: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>'
    + '<rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
};

function _icon(name) {
  const span = _el('span', 'agents-lens-icon');
  span.setAttribute('aria-hidden', 'true');
  // Constants above, never server text.
  span.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    + `stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${LENS_ICONS[name] || ''}</svg>`;
  return span;
}

function _closeMenu({ focus = false } = {}) {
  const m = _openMenu;
  if (!m) return;
  _openMenu = null;
  if (typeof document.removeEventListener === 'function') document.removeEventListener('click', m.away, true);
  if (m.menu.parentNode) m.menu.parentNode.removeChild(m.menu);
  m.trigger.setAttribute('aria-expanded', 'false');
  m.wrap.classList.remove('agents-lens-open');
  if (focus && typeof m.trigger.focus === 'function') m.trigger.focus();
}

/** A trigger that names what it sets and its value, and opens a menu of
 *  choices each with a line saying what it does. `multi` ticks several and
 *  stays open. Escape closes it and gives the focus back to its trigger. */
function _lensMenu({ key, label, options, value, onPick, multi = false, icon = '', count = null }) {
  const wrap = _el('span', 'agents-lens');
  wrap.dataset.lens = key;
  const trigger = _el('button', 'agents-lens-btn');
  trigger.type = 'button';
  // The Escape arbiter (`ui.js` `peelInnerLayer`) hides an open
  // `[data-popover-open]` and un-expands the `…Btn` its `…Menu` id names.
  const stem = `agentsLens${key.replace(/(^|-)(\w)/g, (_m, _d, c) => c.toUpperCase())}`;
  trigger.id = `${stem}Btn`;
  trigger.setAttribute('aria-haspopup', 'menu');
  trigger.setAttribute('aria-expanded', 'false');
  if (icon) trigger.appendChild(_icon(icon));
  trigger.appendChild(_el('span', 'agents-lens-k', label));
  const shown = _el('span', 'agents-lens-v');
  trigger.appendChild(shown);
  const badge = _el('span', 'agents-lens-n');
  if (multi) trigger.appendChild(badge);
  trigger.appendChild(_el('span', 'agents-lens-caret', '▾'));
  const paint = () => {
    if (multi) {
      const n = count ? count() : 0;
      shown.textContent = n ? '' : 'Everything';
      badge.textContent = n ? String(n) : '';
      badge.hidden = !n;
      trigger.title = n ? `${label}: ${n} quick filter${n === 1 ? '' : 's'} on` : `${label}: everything`;
    } else {
      const opt = options.find((o) => o.id === value()) || options[0];
      shown.textContent = opt.label;
      badge.hidden = true;
      trigger.title = `${label}: ${opt.label}`;
    }
  };
  paint();
  const open = () => {
    _closeMenu();
    const menu = _el('div', 'agents-lens-menu');
    menu.id = `${stem}Menu`;
    menu.dataset.popoverOpen = '1';
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-label', label);
    const opts = [];
    const tick = () => opts.forEach(({ node, id }) => {
      const on = multi ? (value() || []).includes(id) : value() === id;
      node.setAttribute('aria-checked', String(on));
      node.classList.toggle('agents-lens-on', on);
    });
    for (const o of options) {
      const node = _el('button', 'agents-lens-opt');
      node.type = 'button';
      node.setAttribute('role', multi ? 'menuitemcheckbox' : 'menuitemradio');
      node.dataset.option = o.id;
      node.appendChild(_el('span', 'agents-lens-check', '✓'));
      const words = _el('span', 'agents-lens-words');
      words.appendChild(_el('span', 'agents-lens-opt-label', o.label));
      if (o.hint) words.appendChild(_el('span', 'agents-lens-opt-hint', o.hint));
      node.appendChild(words);
      node.addEventListener('click', (e) => {
        e.preventDefault();
        if (e.stopPropagation) e.stopPropagation();
        onPick(o.id);
        paint();
        if (multi) tick(); else _closeMenu({ focus: true });
      });
      opts.push({ node, id: o.id });
      menu.appendChild(node);
    }
    if (multi && (value() || []).length) {
      menu.appendChild(_button('agents-link agents-lens-clear', 'Untick all', () => {
        onPick(null); tick(); paint();
      }));
    }
    tick();
    menu.addEventListener('keydown', (e) => {
      const items = opts.map((o) => o.node);
      const at = items.indexOf(document.activeElement);
      if (e.key === 'Escape') {
        e.preventDefault();
        if (e.stopPropagation) e.stopPropagation();
        _closeMenu({ focus: true });
      } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        const step = e.key === 'ArrowDown' ? 1 : -1;
        const next = items[(at + step + items.length) % items.length];
        if (next && next.focus) next.focus();
      }
    });
    const away = (e) => {
      const t = e && e.target;
      if (t && typeof wrap.contains === 'function' && wrap.contains(t)) return;
      _closeMenu();
    };
    wrap.appendChild(menu);
    wrap.classList.add('agents-lens-open');
    trigger.setAttribute('aria-expanded', 'true');
    _openMenu = { wrap, trigger, menu, away };
    if (typeof document.addEventListener === 'function') document.addEventListener('click', away, true);
    const first = opts.find((o) => o.node.getAttribute('aria-checked') === 'true') || opts[0];
    if (first && first.node.focus) first.node.focus();
  };
  trigger.addEventListener('click', (e) => {
    e.preventDefault();
    const isOpen = _openMenu && _openMenu.wrap === wrap && _openMenu.menu.style.display !== 'none';
    if (isOpen) _closeMenu({ focus: true });
    else open();
  });
  wrap.appendChild(trigger);
  return wrap;
}

/** Sort, Group and Show, the Cards/List switch, and *Shuffle* — one row under
 *  the search box. Each pick redraws the catalogue alone; the search box,
 *  the chips and the strip stay as they are. */
function _lensBar() {
  const bar = _el('div', 'agents-lens-bar');
  bar.setAttribute('role', 'toolbar');
  bar.setAttribute('aria-label', 'Sort and filter the agents');
  const sortMenu = _lensMenu({
    key: 'sort', label: 'Sort', icon: 'sort', options: Lens.SORTS, value: () => _lens.sort,
    onPick: (id) => { _lens = { ..._lens, sort: id }; _saveLens(); _renderCatalogue(); },
  });
  bar.appendChild(sortMenu);
  bar.appendChild(_lensMenu({
    key: 'group', label: 'Group', icon: 'group', options: Lens.GROUPS, value: () => _lens.group,
    onPick: (id) => { _lens = { ..._lens, group: id }; _saveLens(); _renderCatalogue(); },
  }));
  bar.appendChild(_lensMenu({
    key: 'show', label: 'Show', icon: 'filter', options: Lens.FACETS, multi: true,
    value: () => _lens.facets, count: () => _lens.facets.length,
    onPick: (id) => {
      _lens = { ..._lens, facets: id === null ? [] : Lens.toggleFacet(_lens.facets, id) };
      _saveLens(); _renderCatalogue();
    },
  }));
  const seg = _el('div', 'agents-lens-seg');
  seg.setAttribute('role', 'group');
  seg.setAttribute('aria-label', 'Layout');
  for (const [id, words] of [['cards', 'Cards'], ['list', 'List']]) {
    const b = _button('agents-lens-seg-btn', '', () => {
      _lens = { ..._lens, view: id }; _saveLens();
      seg.querySelectorAll('.agents-lens-seg-btn').forEach((x) => x.setAttribute('aria-pressed', String(x.dataset.view === id)));
      _renderCatalogue();
    }, { title: id === 'cards' ? 'Show the agents as cards' : 'Show the agents as a compact list' });
    b.dataset.view = id;
    b.setAttribute('aria-pressed', String(_lens.view === id));
    b.appendChild(_icon(id));
    b.appendChild(_el('span', '', words));
    seg.appendChild(b);
  }
  bar.appendChild(seg);
  const dice = _button('agents-lens-btn agents-lens-shuffle', '', () => {
    _seed = ((_seed * 1103515245 + 12345) >>> 0) || 1;
    _lens = { ..._lens, sort: 'shuffle' }; _saveLens();
    const v = sortMenu.querySelector('.agents-lens-v');
    if (v) v.textContent = 'Shuffle';
    _renderCatalogue();
  }, { title: 'Shuffle the hall into a fresh order, to come across agents you have not seen' });
  dice.appendChild(_icon('shuffle'));
  dice.appendChild(_el('span', 'agents-lens-k', 'Shuffle'));
  bar.appendChild(dice);
  return bar;
}

function _agentCard(a, hired, note = '') {
  const card = _button('agents-card', '', () => _openAgent(a.id));
  card.dataset.agent = a.id;
  card.setAttribute('aria-label', `${a.name}${hired ? ', summoned' : ''}. ${a.tagline}`);
  const top = _el('div', 'agents-card-top');
  top.appendChild(_el('span', 'agents-avatar', _initial(a.name)));
  if (a.starred) top.appendChild(_el('span', 'agents-star', '★'));
  if (a.source === 'own') top.appendChild(_el('span', 'agents-own', 'Yours'));
  else if (a.source === 'platform') top.appendChild(_el('span', 'agents-own agents-platform', 'Made here'));
  else if (a.source === 'group') top.appendChild(_el('span', 'agents-own agents-group', 'From your group'));   // `B2568`
  if (hired) top.appendChild(_el('span', 'agents-hired', 'Summoned'));
  card.appendChild(top);
  card.appendChild(_el('span', 'agents-card-name', a.name));
  card.appendChild(_el('span', 'agents-card-tag', a.tagline));
  card.appendChild(_el('span', 'agents-card-when', a.starts_on));
  if (note) card.appendChild(_el('span', 'agents-card-lens', note));
  if (a.fit) card.appendChild(_fitBadge(a.fit));
  // `B1448`. A mark on the card when this person's model lacks what it needs;
  // the detail page says what.
  if (a.needs_check && (a.needs_check.short || []).length) {
    const m = _el('span', 'agents-needs-mark', 'Needs more');
    m.title = a.needs_check.short.join(' ');
    card.appendChild(m);
  }
  return card;
}

/** `P24-18`. What was measured on the model this person's hires run on —
 *  or that nothing was. Never a claim. */
function _fitBadge(fit) {
  const b = _el('span', `agents-fit agents-fit-${fit.badge}`, fit.words);
  if (fit.model) b.title = `Measured on ${fit.model}`;
  return b;
}

/** What a team card says it will do when pressed, in the board's words. */
export function teamAction(team) {
  const total = (team.members || []).length;
  if (team.hired >= total) return 'All summoned';
  if (team.hired > 0) return `+${total - team.hired}`;
  return 'Summon all';
}

function _teamCard(t) {
  const card = _button('agents-card agents-team-card', '', () => { _view = { kind: 'team', team: t }; _say(''); _render(); });
  card.dataset.team = t.id;
  const top = _el('div', 'agents-card-top');
  const faces = _el('span', 'agents-faces');
  (t.members || []).slice(0, 3).forEach((m) => faces.appendChild(_el('span', 'agents-avatar agents-avatar-small', _initial(m.name))));
  if ((t.members || []).length > 3) faces.appendChild(_el('span', 'agents-more', `+${t.members.length - 3}`));
  top.appendChild(faces);
  card.appendChild(top);
  card.appendChild(_el('span', 'agents-card-name', t.name));
  card.appendChild(_el('span', 'agents-card-tag', t.tagline));
  const foot = _el('span', 'agents-card-when', `${(t.members || []).length} agents · `);
  foot.appendChild(_el('span', 'agents-team-action', teamAction(t)));
  card.appendChild(foot);
  return card;
}

function _projectField(value, projects = (_data && _data.projects) || []) {
  if (!projects.length) return null;
  const row = _el('label', 'agents-field');
  row.appendChild(_el('span', 'agents-field-label', 'Project (optional)'));
  const sel = document.createElement('select');
  sel.className = 'agents-input';
  sel.dataset.project = '1';
  const none = document.createElement('option');
  none.value = '';
  none.textContent = 'None — your whole projects folder';
  sel.appendChild(none);
  projects.forEach((p) => {
    const o = document.createElement('option');
    o.value = p;
    o.textContent = p;
    sel.appendChild(o);
  });
  sel.value = value || '';
  row.appendChild(sel);
  return row;
}

function _readProject(form) {
  const sel = form.querySelector('[data-project]');
  return sel ? (sel.value || null) : undefined;
}

function _renderTeam(t) {
  const body = _win.body;
  body.appendChild(_back());
  const page = _el('article', 'agents-page');
  const head = _el('div', 'agents-page-head');
  const words = _el('div', 'agents-page-words');
  words.appendChild(_el('h3', 'agents-page-name', t.name));
  words.appendChild(_el('p', 'agents-page-tag', t.tagline));
  if (t.about) words.appendChild(_el('p', 'agents-page-meta', t.about));
  head.appendChild(words);
  page.appendChild(head);
  page.appendChild(_el('h5', 'agents-h', 'Its agents'));
  const list = _el('div', 'agents-grid');
  (t.members || []).forEach((m) => {
    const a = (_data.agents || []).find((x) => x.id === m.id);
    if (a) list.appendChild(_agentCard(a, m.hired));
  });
  page.appendChild(list);
  page.appendChild(_el('p', 'agents-small',
    'Summon all calls up each agent you have not summoned, each with its own settings and reports. '
    + 'They do not hand work to each other.'));
  const left = (t.members || []).filter((m) => !m.hired).length;
  if (!left) {
    page.appendChild(_el('p', 'agents-empty', 'You have summoned every agent in this team.'));
    body.appendChild(page);
    return;
  }
  const form = _el('form', 'agents-form');
  form.appendChild(_el('h5', 'agents-h', `Summon ${left === (t.members || []).length ? 'all' : `the other ${left}`}`));
  (t.inputs || []).forEach((spec) => form.appendChild(_inputField(spec)));
  const proj = _projectField();
  if (proj) form.appendChild(proj);
  const tz = _tz();
  if (tz) form.appendChild(_el('p', 'agents-small', `Times are in ${tz}.`));
  const go = _el('button', 'agents-primary', 'Summon all');
  go.type = 'submit';
  form.appendChild(go);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (_busy) return;
    _busy = true;
    go.disabled = true;
    const res = await Api.hireTeam(t.id, { inputs: readInputs(t.inputs, form), tz_name: tz || null,
      project: _readProject(form) || null });
    _busy = false;
    go.disabled = false;
    if (!_win) return;
    if (!res.ok) { _say(res.refusal.sentence, { error: true }); return; }
    await _load();
    const n = (res.data.hired || []).length;
    _say(`${t.name}: ${n} agent${n === 1 ? '' : 's'} summoned.`);
    _view = { kind: 'hall' };
    _render();
  });
  page.appendChild(form);
  body.appendChild(page);
}

function _hireCard(h) {
  const card = _button('agents-card agents-hire-card', '', () => _openHire(h.id));
  card.dataset.hire = h.id;
  card.dataset.status = h.status;
  const top = _el('div', 'agents-card-top');
  top.appendChild(_el('span', 'agents-avatar', _initial(h.name)));
  top.appendChild(_el('span', `agents-status agents-status-${h.status}`, STATUS_WORDS[h.status] || h.status));
  card.appendChild(top);
  card.appendChild(_el('span', 'agents-card-name', h.name));
  if (_everyone && h.owner) card.appendChild(_el('span', 'agents-card-tag', h.owner));
  card.appendChild(_el('span', 'agents-card-when',
    h.status === 'attention' ? (h.attention || '') :
      h.next_run ? `Next: ${_when(h.next_run)}` : h.starts_on || ''));
  return card;
}

// ── an agent's page and the hire form ───────────────────────────────────────

async function _openAgent(agentId) {
  _say('');
  const res = await Api.getAgent(agentId);
  if (!_win) return;
  if (!res.ok) { _say(res.refusal.sentence, { error: true }); return; }
  _view = { kind: 'agent', agent: res.data };
  _render();
}

function _effectsList(effects) {
  const ul = _el('ul', 'agents-effects');
  Object.entries(effects || {}).forEach(([eff, rule]) => {
    const li = _el('li', `agents-effect agents-rule-${rule}`);
    li.appendChild(_el('span', 'agents-effect-what', EFFECT_WORDS[eff] || eff));
    li.appendChild(_el('span', 'agents-effect-rule', RULE_WORDS[rule] || rule));
    ul.appendChild(li);
  });
  return ul;
}

/**
 * `B1703` / `D-2026-10-30-01`. The hire form's warning and its control, added
 * to `form`: the server's words (`hires.ALLOWED_AFTER_OUTSIDE`, naming what the
 * hire would run unasked after outside content) and *Proceed to
 * auto-approve*, unticked — the server's label too. Nothing when the server
 * offers nothing: a person without `can_auto_approve`, an agent with nothing
 * to lift. The browser holds no copy of either (`Law 7`).
 */
function _autoApproveField(form, offer) {
  if (!offer || !offer.warning || !offer.id || !offer.proceed_label) return;
  const warn = _el('p', 'agents-small agents-after-outside', offer.warning);
  warn.setAttribute('role', 'note');
  form.appendChild(warn);
  const row = _el('label', 'agents-field agents-auto-accept');
  const tick = document.createElement('input');
  tick.type = 'checkbox';
  tick.className = 'agents-input agents-auto-accept-tick';
  row.appendChild(tick);
  row.appendChild(_el('span', 'agents-field-label', offer.proceed_label));
  form.appendChild(row);
}

/** `B1703`. `{accept_warning}` for the hire request when the person ticked
 *  *Proceed to auto-approve*, `{}` otherwise — then the hire lifts nothing. */
function _acceptedWarning(form, offer) {
  if (!offer || !offer.id) return {};
  const tick = form.querySelector('.agents-auto-accept-tick');
  return tick && tick.checked ? { accept_warning: offer.id } : {};
}

/**
 * `B1703`. A hire's auto-approve, on its page: whether its person accepted the
 * warning (who, when), and the act either way — *Proceed to auto-approve*
 * under the warning when they have not (the hire's effects changed, it was
 * made before acceptances were recorded, its person was granted
 * `can_auto_approve` after), *Stop auto-approving* when they have. Stopping
 * never asks: it puts a gate back. The acts are its person's; anyone else
 * reading the page sees the state only.
 */
function _autoApproveOnHire(h, mine) {
  const state = h.auto_approve;
  if (!state || !state.warning) return null;
  const box = _el('section', 'agents-auto-approve');
  box.appendChild(_el('h5', 'agents-h', 'Auto-approve after outside content'));
  const accepted = state.accepted;
  if (accepted) {
    box.appendChild(_el('p', 'agents-small agents-auto-approve-state',
      `On — accepted by ${accepted.by}${accepted.at ? `, ${_when(accepted.at)}` : ''}.`));
  } else {
    box.appendChild(_el('p', 'agents-small agents-auto-approve-state',
      'Off — its runs ask you after it reads something from outside.'));
  }
  const warn = _el('p', 'agents-small agents-after-outside', state.warning);
  warn.setAttribute('role', 'note');
  box.appendChild(warn);
  if (mine) {
    const bar = _el('div', 'agents-actions');
    if (accepted) {
      bar.appendChild(_button('agents-btn', 'Stop auto-approving', () => _act(
        () => Api.changeHire(h.id, { auto_approve: 'off' }),
        { sentence: `${h.name} asks you again after it reads something from outside.` })));
    } else {
      bar.appendChild(_button('agents-btn agents-danger', state.proceed_label, () => _act(
        () => Api.changeHire(h.id, { accept_warning: state.id }),
        { sentence: `Auto-approve is on for ${h.name}.` })));
    }
    box.appendChild(bar);
  }
  return box;
}

function _inputField(spec, value) {
  const row = _el('label', 'agents-field');
  row.appendChild(_el('span', 'agents-field-label', spec.label + (spec.optional ? ' (optional)' : '')));
  let field;
  const v = value !== undefined && value !== null ? value : spec.default;
  if (spec.kind === 'long_text') {
    field = document.createElement('textarea');
    field.rows = 4;
  } else if (spec.kind === 'list') {
    field = document.createElement('textarea');
    field.rows = 3;
    field.placeholder = 'One per line';
  } else if (spec.kind === 'choice') {
    field = document.createElement('select');
    (spec.choices || []).forEach((c) => {
      const o = document.createElement('option');
      o.value = c;
      o.textContent = c;
      field.appendChild(o);
    });
  } else if (spec.kind === 'boolean') {
    field = document.createElement('input');
    field.type = 'checkbox';
    field.checked = !!v;
  } else {
    field = document.createElement('input');
    field.type = spec.kind === 'number' ? 'number' : spec.kind === 'time' ? 'time'
      : spec.kind === 'url' ? 'url' : 'text';
    if (spec.kind === 'email_account') field.placeholder = 'The account as Mail names it';
    if (spec.kind === 'folder') field.placeholder = 'A folder in your projects folder';
  }
  field.className = 'agents-input';
  field.dataset.input = spec.key;
  if (spec.kind !== 'boolean' && v !== undefined && v !== null) {
    field.value = Array.isArray(v) ? v.join('\n') : String(v);
  }
  if (spec.help) field.title = spec.help;
  row.appendChild(field);
  return row;
}

/**
 * `B3021`. The form that summons one agent: what it asks for, its project, the
 * auto-approve warning, *Summon* and *Try it once*. The hall's page for an
 * agent draws it, and so does the Tasks form (`tasks/scheduleKinds.js`), so an
 * agent is put on a schedule by one form wherever a person starts.
 * `summoned(hire)` and `tried(hire)` are told what the server made; `say` is
 * told its refusals; `alive()` is false once the caller has gone.
 */
export function buildSummonForm(a, { projects = [], alive = () => true, say = () => {}, summoned = () => {}, tried = () => {} } = {}) {
  const form = _el('form', 'agents-form');
  form.appendChild(_el('h5', 'agents-h', `Summon ${a.name}`));
  (a.inputs || []).forEach((spec) => form.appendChild(_inputField(spec)));
  const proj = _projectField(undefined, projects);
  if (proj) form.appendChild(proj);
  const tz = _tz();
  if (tz) form.appendChild(_el('p', 'agents-small', `Times are in ${tz}.`));
  // `D-2026-10-29-01` §1 (`B1605`). Before the hire, in the server's words:
  // what is set to *without asking* runs after the agent has read the web.
  // Only for a person whose hire it is true of (`can_auto_approve`).
  // `B1703` / `D-2026-10-30-01`: a warning to accept, not only to read — the
  // hire lifts the gate only when *Proceed to auto-approve* is ticked, and
  // its id goes with the hire (`accept_warning`). Unticked, the hire is made
  // and its runs ask after outside content, as they always did.
  _autoApproveField(form, a.auto_approve);
  const accepted = () => _acceptedWarning(form, a.auto_approve);
  const buttons = _el('div', 'agents-actions');
  const go = _el('button', 'agents-primary', 'Summon');
  go.type = 'submit';
  buttons.appendChild(go);
  // `P24-13`. Try it once: hired as a trial, run now, its schedule off until
  // the person chooses Hire.
  const tryBtn = _button('agents-btn agents-try', 'Try it once', async () => {
    if (_busy) return;
    _busy = true;
    tryBtn.disabled = true;
    const res = await Api.tryAgent(a.id, { inputs: readInputs(a.inputs, form), tz_name: tz || null,
      project: _readProject(form) || null, ...accepted() });
    _busy = false;
    tryBtn.disabled = false;
    if (!alive()) return;
    if (!res.ok) { say(res.refusal.sentence, { error: true }); return; }
    await tried(res.data);
  });
  buttons.appendChild(tryBtn);
  form.appendChild(buttons);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (_busy) return;
    _busy = true;
    go.disabled = true;
    const res = await Api.hireAgent(a.id, { inputs: readInputs(a.inputs, form), tz_name: tz || null,
      project: _readProject(form) || null, ...accepted() });
    _busy = false;
    go.disabled = false;
    if (!alive()) return;
    if (!res.ok) { say(res.refusal.sentence, { error: true }); return; }
    await summoned(res.data);
  });
  return form;
}

/** What an agent may do, as a list: said wherever it can be summoned. */
export function whatItMayDo(a) { return _effectsList(a.effects); }

function _renderAgent(a) {
  const body = _win.body;
  body.appendChild(_back());
  const page = _el('article', 'agents-page');
  const head = _el('div', 'agents-page-head');
  head.appendChild(_el('span', 'agents-avatar agents-avatar-big', _initial(a.name)));
  const words = _el('div', 'agents-page-words');
  const h = _el('h3', 'agents-page-name', a.name);
  if (a.starred) h.appendChild(_el('span', 'agents-star', ' ★'));
  words.appendChild(h);
  words.appendChild(_el('p', 'agents-page-tag', a.tagline));
  words.appendChild(_el('p', 'agents-page-meta',
    `${a.section_label} · starts on ${a.starts_on} · version ${a.version}${a.source === 'own' ? ' · your own' : (a.source === 'platform' ? ' · made on this server, approved by an admin' : (a.source === 'group' ? ' · from a group you are in, approved by its managers' : ''))}`));
  head.appendChild(words);
  page.appendChild(head);

  page.appendChild(_el('h5', 'agents-h', 'What it may do'));
  page.appendChild(_effectsList(a.effects));
  // `B1663`. A tool a never in its own file takes away (`hires.kit`) is in
  // none of its runs, anyone's — a file kept before `B1662`, which refuses
  // one on save. The server names it with that never (`lacking[].never`); it
  // is left off *Tools:* and said apart from what this person's account
  // lacks, which other people's runs do have. No shipped agent has one.
  const taken = (a.lacking || []).filter((x) => x.never);
  const lacking = (a.lacking || []).filter((x) => !x.never);
  const kept = (a.tools || []).filter((t) => !taken.some((x) => x.tool === t));
  page.appendChild(_el('p', 'agents-small', `Tools: ${kept.join(', ') || 'none'}`));
  if (taken.length) {
    const box = _el('div', 'agents-lacking agents-taken');
    box.setAttribute('role', 'note');
    const one = taken.length === 1;
    const oneNever = new Set(taken.map((x) => x.never)).size === 1;
    const which = oneNever ? 'A never in its file takes' : 'Nevers in its file take';
    box.appendChild(_el('p', '', kept.length
      ? `${which} ${one ? 'this tool' : 'these tools'} away, so its runs never get ${one ? 'it' : 'them'}:`
      : `${which} away every tool it lists, so its runs get none and it can only talk:`));
    const ul = _el('ul');
    taken.forEach((x) => ul.appendChild(_el('li', '', `${x.tool} — ${x.reason}`)));
    box.appendChild(ul);
    if (a.source === 'own') {
      box.appendChild(_el('p', '', `Edit your file: make ${oneNever ? 'that never' : 'those nevers'} ask, `
        + `or take ${one ? 'the tool' : 'the tools'} out.`));
    }
    page.appendChild(box);
  }
  if (lacking.length) {
    const lack = _el('div', 'agents-lacking');
    lack.appendChild(_el('p', '', `Your runs of it will not have ${lacking.length === 1 ? 'this tool' : 'these tools'}, so it may not finish every step:`));
    const ul = _el('ul');
    lacking.forEach((x) => ul.appendChild(_el('li', '', `${x.tool} — ${x.reason}`)));
    lack.appendChild(ul);
    page.appendChild(lack);
  }
  const rb = _el('details', 'agents-runbook');
  rb.appendChild(_el('summary', '', 'Read its playbook: every word the model is told'));
  rb.appendChild(_el('pre', 'agents-pre', a.runbook));
  page.appendChild(rb);

  // `P24-20`. Customise: its file in the workshop, kept as this person's own.
  const own = _el('div', 'agents-actions agents-own-actions');
  own.appendChild(_button('agents-btn', a.source === 'own' ? 'Edit your file' : 'Customise',
    () => customise(a.id)));
  if (a.source === 'own') {
    own.appendChild(_button('agents-btn agents-danger', 'Remove my copy', () => _act(
      () => Api.removeOwnAgent(a.id), {
        reload: false,
        sentence: (d) => (d.back_to_shipped
          ? `Your copy is removed; ${a.name} is the shipped one again.`
          : `${a.name} is removed from your hall.`),
      }).then(() => { if (_win) { _view = { kind: 'hall' }; _render(); } })));
  }
  page.appendChild(own);

  // `P24-18` / `P24-17`. How it measures, and what a run leaves.
  if (a.fit) {
    const fitLine = _el('p', 'agents-small agents-fit-line');
    fitLine.appendChild(_fitBadge(a.fit));
    const row = a.fit.row;
    fitLine.appendChild(document.createTextNode(row
      ? ` on ${row.model}: ${Math.round((row.pass_rate || 0) * 100)}% of ${row.runs} runs passed, median ${row.median_minutes} min.`
      : (a.eval_cases ? ` on this model yet. Its ${a.eval_cases} evaluation cases run with a proof run.`
        : ' on this model yet.')));
    page.appendChild(fitLine);
  }
  // `P24-30`. What it asks of the model before any model is looked at — it
  // must see, think or hear — said on its page in the owner's words.
  const requires = (a.needs_check && a.needs_check.requires) || [];
  if (requires.length) {
    const req = _el('div', 'agents-requires');
    req.setAttribute('role', 'note');
    requires.forEach((line) => req.appendChild(_el('p', 'agents-small', line)));
    page.appendChild(req);
  }
  // `B1448`. What it declared it needs and this person's model lacks — a
  // warning, not a lock: Summon still works.
  const short = (a.needs_check && a.needs_check.short) || [];
  if (short.length) {
    const warn = _el('div', 'agents-needs-warn');
    warn.setAttribute('role', 'note');
    warn.appendChild(_el('strong', '', `On ${a.needs_check.model || 'your model'}:`));
    short.forEach((line) => warn.appendChild(_el('p', 'agents-small', line)));
    page.appendChild(warn);
  }
  if (a.sample) {
    const sd = _el('details', 'agents-sample');
    sd.appendChild(_el('summary', '', `A sample report (${a.sample.from})`));
    if ((a.sample.read || []).length) sd.appendChild(_el('p', 'agents-small', `Read with: ${a.sample.read.join(', ')}`));
    if ((a.sample.wrote || []).length) sd.appendChild(_el('p', 'agents-small', `Wrote with: ${a.sample.wrote.join(', ')}`));
    sd.appendChild(_el('pre', 'agents-pre', a.sample.answer || ''));
    // `B1604`. A document agent's answer only names what it delivers; the
    // document it wrote is the sample of its work, so it is shown too.
    (a.sample.documents || []).forEach((d) => {
      sd.appendChild(_el('p', 'agents-small agents-sample-doc', `The document it wrote: “${d.title || 'Untitled'}”`));
      sd.appendChild(_el('pre', 'agents-pre', d.content || ''));
    });
    page.appendChild(sd);
  }

  page.appendChild(buildSummonForm(a, {
    projects: (_data && _data.projects) || [], alive: () => !!_win, say: _say,
    summoned: async (hire) => {
      await _load();
      _say(`${hire.name} is summoned. ${hire.starts_on ? `It starts on ${hire.starts_on}.` : ''}`);
      _openHire(hire.id, { keepNote: true });
    },
    tried: async (hire) => {
      await _load();
      _say(`Trying ${hire.name} once. Its report appears below when it finishes; `
        + 'nothing runs on a schedule until you choose Summon.');
      _openHire(hire.id, { keepNote: true });
    },
  }));
  body.appendChild(page);
}

// ── `P24-20` · the workshop: New agent, Describe it, Customise ─────────────

/** Open the workshop on a file (`text: null` — the server's template, one
 *  spelling of it: `workshop.TEMPLATE`). */
export function openWorkshop({ text = null, from = null, mode = null, seed = '' } = {}) {
  _say('');
  // `P25-08`. A new agent starts as a conversation; a customised one, and a
  // file handed in, start on the file.
  const start = mode || ((text || from) ? 'file' : 'talk');
  _view = { kind: 'workshop', text: text || (_data && _data.template) || '', from, mode: start,
    talk: { messages: [], seed: String(seed || ''), proposal: null, busy: false, started: false } };
  _render();
  if (start === 'talk' && seed) _talk(_view, { kickoff: true });
}

// ── `P25-08` · build it by talking ──────────────────────────────────────────

const EFFECT_PHRASE = (e) => EFFECT_WORDS[e] || e.replace(/_/g, ' ');

/** One turn: the person's words (if any) to the model; its reply, and a
 *  proposal once it has enough. */
async function _talk(v, { text = '', kickoff = false, buildNow = false } = {}) {
  const t = v.talk;
  if (t.busy) return;
  if (text) t.messages.push({ role: 'user', content: text });
  t.busy = true;
  t.started = true;
  if (_win && _view === v) _render();
  const res = await Api.interview({ messages: t.messages, seed: t.seed, build_now: buildNow });
  t.busy = false;
  if (!_win || _view !== v) return;
  if (!res.ok) {
    _say(res.refusal.sentence, { error: true });
  } else {
    const d = res.data;
    t.messages.push({ role: 'assistant', content: d.reply });
    if (d.proposal) {
      t.proposal = d.proposal;
      v.text = d.proposal.text;
      if (!d.proposal.ok) _say(d.proposal.sentence, { error: true });
    }
  }
  _render();
  void kickoff;
}

function _proposalCard(v) {
  const p = v.talk.proposal;
  const s = p.summary || {};
  const card = _el('section', 'agents-proposal');
  card.setAttribute('aria-label', 'Agent construction');
  card.appendChild(_el('h5', 'agents-h', 'Agent construction'));
  const nameRow = _el('label', 'agents-field');
  nameRow.appendChild(_el('span', 'agents-field-label', 'Name'));
  const name = document.createElement('input');
  name.type = 'text';
  name.className = 'agents-input agents-proposal-name';
  name.maxLength = 48;
  name.value = s.name || '';
  nameRow.appendChild(name);
  card.appendChild(nameRow);
  if (s.tagline) card.appendChild(_el('p', 'agents-page-tag', s.tagline));
  const facts = _el('ul', 'agents-proposal-facts');
  const fact = (k, val) => { if (val) { const li = _el('li'); li.appendChild(_el('strong', '', `${k} `)); li.appendChild(document.createTextNode(val)); facts.appendChild(li); } };
  fact('Starts:', s.starts_on);
  fact('Asks you for:', (s.inputs || []).join(', '));
  fact('Uses:', (s.tools || []).join(', '));
  fact('Delivers:', (s.delivers || []).join(', '));
  fact('Asks first before it may:', (s.asks_before || []).map(EFFECT_PHRASE).join(', '));
  fact('Never:', (s.never || []).map(EFFECT_PHRASE).join(', '));
  card.appendChild(facts);
  if (!p.ok) card.appendChild(_el('p', 'agents-attention', p.sentence));
  const bar = _el('div', 'agents-actions');
  const build = _button('agents-primary', 'Build it', async () => {
    if (_busy) return;
    _busy = true;
    build.disabled = true;
    const res = await Api.saveOwnAgent(v.text, { name: name.value });
    _busy = false;
    build.disabled = false;
    if (!_win) return;
    if (!res.ok) { _say(res.refusal.sentence, { error: true }); return; }
    await _load();
    _openAgent(res.data.id).then(() => _say(res.data.sentence));
  });
  build.disabled = !p.ok;
  bar.appendChild(build);
  bar.appendChild(_button('agents-btn', 'Not yet', () => {
    v.talk.proposal = null;
    _render();
    const box = _win && _win.body.querySelector('.agents-talk-input');
    if (box) { box.value = 'Not yet — '; try { box.focus(); } catch (_) {} }
  }));
  bar.appendChild(_button('agents-btn', 'Open the file', () => { v.mode = 'file'; _render(); }));
  card.appendChild(bar);
  return card;
}

function _talkPanel(v) {
  const t = v.talk;
  const panel = _el('section', 'agents-talk');
  const log = _el('div', 'agents-talk-log');
  log.setAttribute('role', 'log');
  log.setAttribute('aria-live', 'polite');
  if (!t.messages.length) {
    log.appendChild(_el('p', 'agents-talk-msg agents-talk-them', t.seed
      ? 'Reading your chat to see what agent it calls for…'
      : 'What job should your agent do? Say it the way you would brief a person — I will ask about anything missing.'));
  }
  t.messages.forEach((m) => {
    const row = _el('p', `agents-talk-msg ${m.role === 'user' ? 'agents-talk-you' : 'agents-talk-them'}`, m.content);
    log.appendChild(row);
  });
  if (t.busy) log.appendChild(_el('p', 'agents-talk-msg agents-talk-them agents-talk-busy', 'Thinking…'));
  panel.appendChild(log);
  if (t.proposal) panel.appendChild(_proposalCard(v));
  const form = _el('form', 'agents-talk-form');
  const box = document.createElement('textarea');
  box.className = 'agents-input agents-talk-input';
  box.rows = 2;
  box.maxLength = 4000;
  box.placeholder = t.messages.length ? 'Answer, or add anything…' : 'Every weekday at 8, read my mail and draft replies to clients…';
  box.setAttribute('aria-label', 'Talk about the agent');
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.dispatchEvent(new Event('submit', { cancelable: true })); }
  });
  form.appendChild(box);
  const send = _el('button', 'agents-primary', 'Send');
  send.type = 'submit';
  send.disabled = t.busy;
  form.appendChild(send);
  const now = _button('agents-btn', 'Build it now', () => _talk(v, { buildNow: true }));
  now.disabled = t.busy || !t.started;
  form.appendChild(now);
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const text = box.value.trim();
    if (!text || t.busy) return;
    box.value = '';
    _talk(v, { text });
  });
  panel.appendChild(form);
  return panel;
}

async function customise(agentId) {
  const res = await Api.agentSource(agentId);
  if (!_win) return;
  if (!res.ok) { _say(res.refusal.sentence, { error: true }); return; }
  openWorkshop({ text: res.data.text, from: res.data.id });
  _say(res.data.source === 'own'
    ? 'Your own file. Save keeps your changes.'
    : 'A copy of the shipped file. Saved, it is yours alone — everyone else keeps the shipped one.');
}

function _renderWorkshop(v) {
  const body = _win.body;
  body.appendChild(_back());
  const page = _el('article', 'agents-page agents-workshop');
  page.appendChild(_el('h3', 'agents-page-name', v.from ? `Customise ${v.from}` : 'New agent'));
  // `P25-08`. Three ways in, one file at the end.
  const modes = _el('div', 'agents-chips agents-workshop-modes');
  modes.setAttribute('role', 'tablist');
  [['talk', 'Talk it through'], ['describe', 'Describe it'], ['file', 'Its file']].forEach(([id, label]) => {
    const b = _button('agents-chip', label, () => { v.mode = id; _render(); });
    b.setAttribute('role', 'tab');
    b.setAttribute('aria-selected', String((v.mode || 'file') === id));
    b.dataset.mode = id;
    modes.appendChild(b);
  });
  page.appendChild(modes);
  if (v.mode === 'talk') {
    page.appendChild(_talkPanel(v));
    body.appendChild(page);
    const log = page.querySelector('.agents-talk-log');
    if (log) log.scrollTop = log.scrollHeight;
    return;
  }

  // Describe it.
  const desc = _el('div', 'agents-describe');
  desc.hidden = v.mode !== 'describe';
  desc.appendChild(_el('h5', 'agents-h', 'Describe it'));
  const say = document.createElement('textarea');
  say.className = 'agents-input agents-describe-text';
  say.rows = 3;
  say.maxLength = 2000;
  say.placeholder = 'Every weekday at 8, read my unread mail and draft replies to anything from a client…';
  say.setAttribute('aria-label', 'Describe the agent');
  desc.appendChild(say);
  const draftBtn = _button('agents-btn', 'Draft it', async () => {
    if (_busy) return;
    _busy = true;
    draftBtn.disabled = true;
    _say('Drafting…');
    const res = await Api.draftAgent(say.value);
    _busy = false;
    draftBtn.disabled = false;
    if (!_win) return;
    if (!res.ok) { _say(res.refusal.sentence, { error: true }); return; }
    if (res.data.text) { editor.value = res.data.text; v.text = res.data.text; }
    _say(res.data.sentence, { error: !res.data.ok });
  });
  desc.appendChild(draftBtn);
  page.appendChild(desc);

  // The file — under *Describe it* too, where a draft lands.
  page.appendChild(_el('h5', 'agents-h', 'Its file'));
  page.appendChild(_el('p', 'agents-small',
    'One file is the whole agent: the frontmatter is what it may do, the numbered steps are what the model is told.'));
  const editor = document.createElement('textarea');
  editor.className = 'agents-input agents-editor';
  editor.rows = 22;
  editor.spellcheck = false;
  editor.setAttribute('aria-label', "The agent's file");
  editor.value = v.text;
  editor.addEventListener('input', () => { v.text = editor.value; });
  page.appendChild(editor);

  const bar = _el('div', 'agents-actions');
  bar.appendChild(_button('agents-btn', 'Check', async () => {
    const res = await Api.saveOwnAgent(editor.value, { dry: true });
    if (!_win) return;
    _say(res.ok ? res.data.sentence : res.refusal.sentence, { error: !res.ok });
  }));
  const save = _button('agents-primary', 'Save', async () => {
    if (_busy) return;
    _busy = true;
    save.disabled = true;
    const res = await Api.saveOwnAgent(editor.value);
    _busy = false;
    save.disabled = false;
    if (!_win) return;
    if (!res.ok) { _say(res.refusal.sentence, { error: true }); return; }
    await _load();
    _say(res.data.sentence);
    _openAgent(res.data.id).then(() => _say(res.data.sentence));
  });
  bar.appendChild(save);
  page.appendChild(bar);
  body.appendChild(page);
}

// ── a hire's page ───────────────────────────────────────────────────────────

function _waitingRow(q) {
  const row = _el('div', 'agents-question');
  const card = q.approval || {};
  const action = card.action || {};
  row.appendChild(_el('p', 'agents-question-what',
    `It wants to use ${q.tool_label || action.tool || q.label || 'a tool'}.`));
  if (card.description) row.appendChild(_el('p', 'agents-small', card.description));
  if (action.display || action.content) {
    row.appendChild(_el('pre', 'agents-pre', String(action.display || action.content).slice(0, 2000)));
  }
  if (!card.approval_id) {
    row.appendChild(_el('p', 'agents-small', 'This question cannot be answered any more; the run will end.'));
    return row;
  }
  const more = accessAsk(card.approval_id, card.summary, 'agents');     // `B3040`
  if (more) row.appendChild(more.el);
  const bar = _el('div', 'agents-actions');
  const answer = async (decision) => (!more || await givenFirst(more, decision)) && _act(() => Api.answer(q.task_id, q.run_id, card.approval_id, decision),
    { sentence: (d) => (d && d.sentence) || (decision === 'deny' ? 'Denied.' : 'Allowed once.') });
  bar.appendChild(_button('agents-primary', 'Allow once', () => answer('approve_task')));
  bar.appendChild(_button('agents-btn', 'Deny', () => answer('deny')));
  row.appendChild(bar);
  return row;
}

/** How often a hire's page asks again while one of its runs is going. */
export const RUN_POLL_MS = 3000;
let _pollTimer = null;

function _stopPoll() { if (_pollTimer) { clearTimeout(_pollTimer); _pollTimer = null; } }

async function _openHire(hireId, { keepNote = false } = {}) {
  if (!keepNote) _say('');
  _stopPoll();
  const res = await Api.getHire(hireId);
  if (!_win) return;
  if (!res.ok) { _say(res.refusal.sentence, { error: true }); return; }
  // `P24-14`. The questions its runs wait on, from the task engine's own list
  // (`GET /api/tasks/waiting`), answered in place.
  const ids = new Set((res.data.tasks || []).map((t) => t.id));
  const waiting = await Api.waiting();
  if (!_win) return;
  res.data.waiting = waiting.ok ? ((waiting.data && waiting.data.waiting) || [])
    .filter((q) => ids.has(q.task_id)) : [];
  _view = { kind: 'hire', hire: res.data };
  _render();
  const going = (res.data.runs || []).some((r) => r.status === 'running' || r.status === 'queued')
    || (res.data.status === 'trial' && !(res.data.runs || []).length);
  if (going) {
    _pollTimer = setTimeout(() => {
      _pollTimer = null;
      if (_win && _view.kind === 'hire' && _view.hire.id === hireId) _openHire(hireId, { keepNote: true });
    }, RUN_POLL_MS);
  }
}

async function _act(fn, { reload = true, sentence } = {}) {
  if (_busy) return;
  _busy = true;
  const res = await fn();
  _busy = false;
  if (!_win) return;
  if (!res.ok) { _say(res.refusal.sentence, { error: true }); return; }
  if (sentence) _say(typeof sentence === 'function' ? sentence(res.data) : sentence);
  await _load();
  if (reload && _view.kind === 'hire') await _openHire(_view.hire.id, { keepNote: true });
  else _render();
}

function _runRow(run) {
  const row = _el('details', `agents-run agents-run-${run.status}`);
  const sum = _el('summary', 'agents-run-head');
  sum.appendChild(_el('span', 'agents-run-status', RUN_WORDS[run.status] || run.status));
  sum.appendChild(_el('span', 'agents-run-when', _when(run.started_at)));
  if (run.report && run.report.summary) {
    sum.appendChild(_el('span', 'agents-run-line', run.report.summary.split('\n')[0].replace(/^[-*]\s*/, '')));
  } else if (run.error || run.said) {
    sum.appendChild(_el('span', 'agents-run-line', run.error || run.said));
  }
  row.appendChild(sum);
  const r = run.report;
  if (r) {
    if (r.read && r.read.length) row.appendChild(_el('p', 'agents-small', `Read with: ${r.read.join(', ')}`));
    if (r.wrote && r.wrote.length) row.appendChild(_el('p', 'agents-small', `Wrote with: ${r.wrote.join(', ')}`));
    // `D-2026-10-29-01` §1 (`B1605`). The steps that ran after outside content
    // with nobody asked, because the hire allows them — said, not hidden.
    if (r.unasked && r.unasked.length) {
      row.appendChild(_el('p', 'agents-small agents-unasked',
        `Ran without asking after it read something from outside, as its hire allows: ${r.unasked.join(', ')}`));
    }
    (r.refused || []).forEach((x) => row.appendChild(_el('p', 'agents-small agents-refused',
      `Refused ${x.tool}: ${x.reason}`)));
    if ((r.checks || []).length) {
      // `P24-09`. What it had to leave behind, checked by code.
      const ul = _el('ul', 'agents-checks');
      // `P24-09`: the judge's reading sits beside them, by its verdict — an
      // `unread` is neither a ✓ nor a ✗, and says that only the code counted.
      r.checks.forEach((c) => {
        const unread = c.verdict === 'unread';
        const cls = unread ? 'agents-check-unread' : (c.ok ? 'agents-check-ok' : 'agents-check-failed');
        ul.appendChild(_el('li', cls, `${unread ? '–' : (c.ok ? '✓' : '✗')} ${c.detail}`));
      });
      row.appendChild(ul);
      if (r.repaired) row.appendChild(_el('p', 'agents-small', 'It took one more try to deliver.'));
    }
    row.appendChild(_el('pre', 'agents-pre', r.answer || ''));
  } else if (run.error || run.said) {
    row.appendChild(_el('p', 'agents-small', run.error || run.said));
  } else {
    row.appendChild(_el('p', 'agents-small', 'No report: the run has not finished, or it left none.'));
  }
  return row;
}

function _renderHire(h) {
  const body = _win.body;
  body.appendChild(_back());
  const page = _el('article', 'agents-page');
  const head = _el('div', 'agents-page-head');
  head.appendChild(_el('span', 'agents-avatar agents-avatar-big', _initial(h.name)));
  const words = _el('div', 'agents-page-words');
  const name = _el('h3', 'agents-page-name', h.name);
  name.appendChild(_el('span', `agents-status agents-status-${h.status}`, STATUS_WORDS[h.status] || h.status));
  words.appendChild(name);
  words.appendChild(_el('p', 'agents-page-meta',
    [h.starts_on && `Starts on ${h.starts_on}`, h.next_run && `next ${_when(h.next_run)}`,
      `version ${h.version}`, h.owner && _everyone ? `summoned by ${h.owner}` : '']
      .filter(Boolean).join(' · ')));
  head.appendChild(words);
  page.appendChild(head);
  if (h.attention) page.appendChild(_el('p', 'agents-attention', h.attention));
  if (h.missing) page.appendChild(_el('p', 'agents-attention', "This agent's file is gone or broken. Dismiss it, or put the file back."));

  const bar = _el('div', 'agents-actions');
  const firstTask = (h.tasks || [])[0];
  // A paused hire's task does not run (the engine records it skipped), so
  // *Run now* is offered only where it would run.
  if (firstTask && !h.missing && (h.status === 'on' || h.status === 'trial')) {
    bar.appendChild(_button('agents-primary', 'Run now', () => _act(() => Api.runNow(firstTask.id),
      { sentence: `${h.name} is running. Its report appears below when it finishes.` })));
  }
  if (h.status === 'trial') {
    bar.appendChild(_button('agents-btn', 'Summon', () => _act(() => Api.setHireStatus(h.id, 'on'),
      { sentence: `${h.name} is summoned. ${h.starts_on ? `It starts on ${h.starts_on}.` : ''}` })));
  }
  if (h.update_to) {
    bar.appendChild(_button('agents-btn', `Update to ${h.update_to}`, () => _act(
      () => Api.changeHire(h.id, { update: true }), { sentence: `Updated to ${h.update_to}.` })));
  }
  if (h.status === 'trial') {
    // Hire is above; a trial is neither on nor paused.
  } else if (h.status === 'on') {
    bar.appendChild(_button('agents-btn', 'Pause', () => _act(() => Api.setHireStatus(h.id, 'paused'),
      { sentence: `${h.name} is paused. Nothing runs until you switch it back on.` })));
  } else if (!h.missing) {
    bar.appendChild(_button('agents-btn', 'Switch on', () => _act(() => Api.setHireStatus(h.id, 'on'),
      { sentence: `${h.name} is on.` })));
  }
  const trial = h.status === 'trial';
  bar.appendChild(_button('agents-btn agents-danger', trial ? 'Discard…' : 'Dismiss…', async () => {
    // The app's own question (`ui.js`'s default export, as `workstation.js`
    // asks it); a page where it cannot load asks nothing and fires nothing.
    let ok = false;
    try {
      const uiMod = await import('../ui.js');
      const ui = uiMod.default || uiMod;
      ok = await ui.styledConfirm(trial
        ? `Discard the trial of ${h.name}? Its run and report go with it.`
        : `Dismiss ${h.name}? Its tasks, runs and reports go with it.`,
      { title: trial ? 'Discard this trial' : 'Dismiss this agent', confirmText: trial ? 'Discard' : 'Dismiss',
        danger: true });
    } catch (_) { ok = false; }
    if (ok !== true) return;
    const res = await Api.fireHire(h.id);
    if (!_win) return;
    if (!res.ok) { _say(res.refusal.sentence, { error: true }); return; }
    _say(trial ? `The trial of ${res.data.fired} is discarded.`
      : `${res.data.fired} is dismissed; ${res.data.tasks_removed} task${res.data.tasks_removed === 1 ? '' : 's'} removed.`);
    await _load();
    _view = { kind: 'hall' };
    _render();
  }));
  page.appendChild(bar);

  if ((h.waiting || []).length) {
    const box = _el('section', 'agents-waiting');
    box.appendChild(_el('h5', 'agents-h', 'Waiting for you'));
    h.waiting.forEach((q) => box.appendChild(_waitingRow(q)));
    page.appendChild(box);
  }

  const hooks = (h.tasks || []).filter((t) => t.trigger_type === 'webhook' && t.webhook_token);
  if (hooks.length) {
    const url = `${location.origin}/api/tasks/${hooks[0].id}/webhook/${hooks[0].webhook_token}`;
    const p = _el('p', 'agents-small', 'Starts when something POSTs to: ');
    p.appendChild(_el('code', 'agents-code', url));
    page.appendChild(p);
  }

  if (h.effects) {
    page.appendChild(_el('h5', 'agents-h', 'What it may do'));
    page.appendChild(_effectsList(h.effects));
  }
  // `B1703` / `D-2026-10-30-01`. Under the rows it is about.
  const auto = _autoApproveOnHire(h, !_everyone && h.owner === (_data && _data.me));
  if (auto) page.appendChild(auto);
  if ((h.lacking || []).length) {
    page.appendChild(_el('p', 'agents-small agents-refused',
      `Its runs lack: ${h.lacking.map((x) => x.tool).join(', ')}.`));
  }

  const ownProjects = (_data && _data.projects) || [];
  if (h.agent && ((h.agent.inputs || []).length || ownProjects.length) && !_everyone && h.owner === _data.me) {
    const form = _el('details', 'agents-settings');
    form.appendChild(_el('summary', '', 'Settings'));
    const f = _el('form', 'agents-form');
    (h.agent.inputs || []).forEach((spec) => f.appendChild(_inputField(spec, (h.inputs || {})[spec.key])));
    const proj = _projectField(h.project);
    if (proj) f.appendChild(proj);
    const save = _el('button', 'agents-btn', 'Save');
    save.type = 'submit';
    f.appendChild(save);
    f.addEventListener('submit', (e) => {
      e.preventDefault();
      const change = { inputs: readInputs(h.agent.inputs, f) };
      const project = _readProject(f);
      if (project !== undefined) change.project = project;
      _act(() => Api.changeHire(h.id, change), { sentence: 'Saved.' });
    });
    form.appendChild(f);
    page.appendChild(form);
  }

  if (h.notebook) {
    const nb = _el('details', 'agents-notebook');
    nb.appendChild(_el('summary', '', 'Its notebook — what it carries to the next run'));
    nb.appendChild(_el('pre', 'agents-pre', h.notebook));
    page.appendChild(nb);
  }

  page.appendChild(_el('h5', 'agents-h', 'Runs'));
  const runs = h.runs || [];
  if (!runs.length) page.appendChild(_el('p', 'agents-empty', 'No runs yet.'));
  runs.forEach((r) => page.appendChild(_runRow(r)));
  body.appendChild(page);
}

// ── open, close ─────────────────────────────────────────────────────────────

function _teardown() {
  _stopPoll();
  if (!_win) return;
  const modal = _win.modal;
  _closeMenu();
  _win = null;
  _view = { kind: 'hall' };
  _busy = false;
  if (modal.parentNode) modal.parentNode.removeChild(modal);
}

async function _refresh() {
  if (!_win) return;
  if (await _load()) {
    if (_view.kind === 'hire') await _openHire(_view.hire.id, { keepNote: true });
    else _render();
  }
}

/** Open the hall, or bring it forward: restored from the dock when minimized,
 *  raised when already open, built when closed. `agent` opens on one agent's
 *  page, `hire` on one hire's. */
export async function openAgents({ agent, hire } = {}) {
  if (_win && Modals.isRegistered(MODAL_ID)) {
    if (Modals.isMinimized(MODAL_ID)) Modals.restore(MODAL_ID);
    else Modals.showWindow(MODAL_ID);
  } else {
    if (_win) _teardown();
    _win = _build();
    document.body.appendChild(_win.modal);
    Modals.register(MODAL_ID, { restoreFn: _refresh, closeFn: _teardown });
    Modals.injectMinimizeButton(_win.modal, MODAL_ID);
    makeWindowDraggable(_win.modal, {
      content: _win.content, header: _win.header,
      skipSelector: 'button, input, select, textarea, label, summary', minWidth: 360, minHeight: 320,
    });
    _render();
    await _load();
  }
  if (agent) await _openAgent(agent);
  else if (hire) await _openHire(hire);
  else _render();
  return true;
}

export function closeAgents() {
  if (Modals.isRegistered(MODAL_ID)) Modals.close(MODAL_ID);
  else _teardown();
}

export function isAgentsOpen() { return !!_win; }

export const _test = {
  win: () => _win,
  state: () => ({ view: _view.kind, query: _query, section: _section, everyone: _everyone,
    data: _data, lens: { ..._lens } }),
  openAgent: _openAgent,
  openHire: _openHire,
  stopPoll: () => _stopPoll(),
  reset: () => {
    _query = ''; _section = ''; _expanded = new Set(); _stripAll = false; _everyone = false;
    _lens = Lens.cleanLens(null);
  },
};

export default { openAgents, closeAgents, isAgentsOpen, MODAL_ID };
