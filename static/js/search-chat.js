// SPDX-License-Identifier: AGPL-3.0-or-later
// Search Chat Module — the Ctrl+K search overlay, which is also the command
// palette (`P9-01`): chats, tools, Settings panels and slash commands in one box.
//
// `P9-01`. **Extended, not rebuilt.** The markup has said "Ctrl+K command
// palette" since before the fork and this module has always owned
// `#search-overlay`, `#search-input` and `#search-results` (FORBIDDEN.md Part
// 1), so the palette is this overlay learning to find more than chat messages
// — not a second overlay beside it (`Law 14`). Its callers are unchanged:
// the rail and sidebar Search buttons and `init` in `app.js`, the Escape chain
// in `app.js`, and the `search` keybind (Ctrl+K) in `keyboard-shortcuts.js`.
// `/find` is not one of them and never was: it calls `/api/search` itself and
// replies in the chat (`slashCommands.js:_cmdSearch`).
//
// **Every source is a registry that already existed, read, never copied:**
//   * Tools — `_AUTO_WIRE` and `_LABELS` in `modalManager.js`, through
//     `listWindows()`; opened by `showWindow()`, which presses the door a
//     person would press (`openClosedWindow`, `P9-11`) or restores/raises a
//     window that is already up. Settings and Skills have no button to
//     press, and open through `settingsModule.open` and `openSkillsWindow`.
//   * Settings — `SETTINGS_PANELS` and its own `searchSettingsPanels`, with the
//     same harvested control text and the same admin filter the Settings
//     finder uses; opened by `settingsModule.open(panel)`, the door
//     `/settings <tab>` and `adminModule.open` go through.
//   * Commands — the slash catalogue the composer's autocomplete shows
//     (`slashCatalog()`); chosen commands are **put in the message box**, never
//     run from here (see `_fillComposer`).
//   * Chats — `/api/search`, as before (see `_searchChats`), and since `B1249`
//     the chats whose *name* holds the words (`chats=1`), drawn first.
//
// **The palette changes nothing itself.** It opens windows through their own
// doors, opens Settings through `settingsModule.open`, and hands commands to
// the composer, whose submit path is the only thing that runs one. So there is
// no approval, `require_admin` check or setting it could route around: it has
// no path of its own to any of them.
//
// **The route table the row names is `app.js:_routeOpen`** — eight URL paths
// that open a tool on page load (`/calendar`, `/email`, …). It is read here as
// a premise and deliberately NOT as a source: it is a closure inside
// `initializeEventListeners`, its seven windows are ones `_AUTO_WIRE` already
// names, and its openers are page-load deep links — `/email` presses
// `#rail-new-session` first, so pointing the palette at it would make "Email"
// start a new chat.

import sessionModule from './sessions.js';
import { labelBadges } from './chatLabels.js';   // `B2415`
import settingsModule from './settings.js?v=20261009census';
import { doorShown, isMinimized, listWindows, showWindow } from './modalManager.js?v=20261009census';
import { openSkillsWindow } from './skills.js';
import { slashCatalog, insertSlashToken, loadSkillEntries, mergeSkillEntries } from './slashAutocomplete.js';
import { toolKeyFor, toolShown, toolGuide, viewerIsAdmin, viewerRunsInstance } from './ui_visibility.js';
import { searchSettingsPanels, settingsGroupHeading } from './settings/registry.js';
import { controlTextFor } from './settings/search.js';
import { topPortalZ } from './toolWindowZOrder.js';
import { KEYBIND_DEFAULTS, KEYBIND_TOOL_DOORS, ariaKeyshortcuts, formatKeybind } from './keyboard-shortcuts.js';

let API_BASE = '';
let debounceTimer = null;

// The chat lane's answer, and which query it answers. `_chatSeq` moves on every
// keystroke and on close, so a response for a query that is no longer typed is
// dropped instead of drawn over the newer one — the old handler drew whichever
// answer arrived last.
let _chatSeq = 0;
let _chat = { query: '', state: 'idle', results: [], chats: [], error: '' };

let _options = [];      // [{ el, entry }] in listbox order
let _active = -1;       // index into _options, mirrored by aria-activedescendant
let _returnFocus = null; // what had focus before the overlay opened
let _choiceNote = '';    // a reason to stay here survives the chat reply until the next edit
let _catalog = null;    // the slash catalogue, read once; filtered per query (`P23-03`)
let _seq = 0;           // ids for options and group headings

// Per-group caps, so commands never crowd the chat hits off the screen. The
// chat lane keeps its own `limit=20`.
const CAPS = { tools: 5, settings: 5, commands: 6 };

function el(id) { return document.getElementById(id); }

function _inside(node, root) {
  for (let n = node; n; n = n.parentNode) if (n === root) return true;
  return false;
}

function hideMobileSidebarForSearch() {
  if (window.innerWidth >= 768) return;
  const sidebar = el('sidebar');
  const rail = el('icon-rail');
  const backdrop = el('sidebar-backdrop');
  let changed = false;
  if (sidebar && !sidebar.classList.contains('hidden')) {
    sidebar.classList.add('hidden');
    changed = true;
  }
  if (rail && rail.classList.contains('mobile-mini')) {
    rail.classList.remove('mobile-mini');
    rail.style.cssText = '';
    changed = true;
  }
  if (backdrop) backdrop.classList.remove('visible');
  if (changed && typeof window.syncRailSide === 'function') {
    try { window.syncRailSide(); } catch (_) {}
  }
}

export function openSearch() {
  // Hiding the drawer can move focus to body before we remember its button.
  const was = document.activeElement;
  hideMobileSidebarForSearch();
  const overlay = el('search-overlay');
  if (!overlay) return;
  // Remember where the person was, so Escape can take them back there. Measured
  // before `P9-01`: Escape left focus on <body> — the composer the person had
  // been typing in lost its caret every time they looked something up.
  if (was && !_inside(was, overlay)) _returnFocus = was;
  // `P9-01`, measured: the stylesheet pins this overlay at z-index 300, and
  // both counters that raise tool windows start above that — `ui.js` promotes
  // every visible `.modal` from 1000 (`_zCounter`), `modalManager` from 300
  // (`_modalTopZ`). So any open window was drawn over the search: with Calendar
  // open (z 1001), Ctrl+K put the caret in a box hidden behind the calendar —
  // `elementFromPoint` at the input's centre answered `#cal-quickadd`. Read the
  // live stack instead, the answer `P3-18` gave every portaled popover.
  overlay.style.zIndex = String(topPortalZ());
  overlay.classList.remove('hidden');
  const input = el('search-input');
  if (input) {
    input.value = '';
    input.focus();
  }
  _reset();
  _draw();
  _refreshSkillCommands();
}

/**
 * `B947` (a). Published skills as commands, as the composer's `/` popup has
 * them (`loadSkillEntries` / `mergeSkillEntries`, its own loader and merge).
 * Read each time the palette opens, so a skill published a minute ago is
 * offered; until the answer arrives the built-in catalogue stands alone.
 */
function _refreshSkillCommands() {
  let base;
  try { base = slashCatalog(); } catch (_) { base = []; }
  Promise.resolve(loadSkillEntries()).then((skills) => {
    if (!Array.isArray(skills) || !skills.length) return;
    _catalog = mergeSkillEntries(base, skills);
    if (isOpen()) _draw();
  }).catch(() => {});
}

/** Dismiss — Escape, Ctrl+K again, or a click on the backdrop. Hands focus back. */
export function closeSearch() {
  const wasOpen = isOpen();
  _hide();
  if (wasOpen) _returnFocusHome();
}

export function isOpen() {
  const overlay = el('search-overlay');
  return !!overlay && !overlay.classList.contains('hidden');
}

function _reset() {
  _choiceNote = '';
  if (debounceTimer) { clearTimeout(debounceTimer); debounceTimer = null; }
  _chatSeq += 1;
  _chat = { query: '', state: 'idle', results: [], chats: [], error: '' };
  _options = [];
  _active = -1;
}

function _hide() {
  const overlay = el('search-overlay');
  if (!overlay) return;
  overlay.classList.add('hidden');
  _reset();
  const container = el('search-results');
  if (container) container.replaceChildren();
  // Clears `aria-activedescendant` too: left pointing at a row this just
  // removed, the box would name an option that no longer exists.
  _setActive(-1);
  _syncInput();
  _say('');
}

function _returnFocusHome() {
  let target = _returnFocus;
  _returnFocus = null;
  // A drawer closed by openSearch has only one visible way back in.
  // Never summon the phone keyboard just to dismiss a search.
  if (target && _SEARCH_DOORS.includes(target.id) && target.getClientRects?.().length === 0) {
    const menu = el('hamburger-btn');
    if (menu && menu.getClientRects().length) target = menu;
  }
  if (!target || target === document.body || typeof target.focus !== 'function') return;
  if (target.isConnected === false) return;
  try { target.focus(); } catch (_) { /* gone, or not focusable any more */ }
}

// ── the commands ────────────────────────────────────────────────────────────

function _norm(s) {
  return String(s == null ? '' : s).trim().toLowerCase().replace(/\s+/g, ' ');
}

/** Lower-case words, split on anything that is not a letter or a digit. */
function _words(s) {
  return _norm(s).split(/[^\p{L}\p{N}]+/u).filter(Boolean);
}

/**
 * Every typed word starts some word of the entry. Tools and commands match
 * this way; measured with plain substrings first, "cal" offered `/setup` and
 * `/usage` because their help text says "local". Settings keeps its own
 * registry's matcher, so the palette and the Settings finder always agree
 * about which panels a word finds.
 */
function _wordsMatch(terms, text) {
  const words = _words(text);
  return terms.every((t) => words.some((w) => w.startsWith(t)));
}

/** Exact beats prefix beats a word that starts with the first term; ties keep registry order. */
function _rank(entries, q) {
  const typed = q.replace(/^\//, '');
  const first = _words(q)[0] || '';
  const score = (entry) => {
    const label = _norm(entry.label);
    const bare = label.replace(/^\//, '');
    if (label === q || bare === typed) return 3;
    if (label.startsWith(q) || bare.startsWith(typed)) return 2;
    return first && _words(label).some((w) => w.startsWith(first)) ? 1 : 0;
  };
  return entries
    .map((entry, i) => ({ entry, i, s: score(entry) }))
    .sort((a, b) => (b.s - a.s) || (a.i - b.i))
    .map((x) => x.entry);
}

/**
 * The two windows `_AUTO_WIRE` names with no button to press, and the one
 * function every other way in already calls. The palette calls the same one.
 *
 *   * Settings — the rail gear and the cog both call `settingsModule.open()`.
 *     (Its entry named `tool-settings-btn`, which no template renders, until
 *     `B943` corrected it to those two; the function stays the one way in when
 *     Customize UI has hidden both.)
 *   * Skills (`P9-06`) — `{ rail: null, sidebar: null }` by design; the Brain's
 *     launcher card, `[data-open-skills]` and a chat's skills pill all go
 *     through `openSkillsWindow`, which restores a minimized window and raises
 *     an open one itself. Never the Brain's button: that opens the Brain.
 */
const _DOOR_FUNCTIONS = {
  'settings-modal': () => settingsModule.open(),
  'skills-modal': () => openSkillsWindow('browse'),
  // `P20-05`. The workstation screen window — the function its tool-card and
  // Settings doors call. Imported when chosen: `app.js` has already loaded it
  // for those doors, so this is the same module, not a second copy.
  'workstation-screen-modal': () => import('./workstationScreen.js')
    .then((m) => m.openWorkstationScreen()),
  // `P25-06`. The agent browser's window, loaded by `app.js` for its doors.
  'agent-browser-modal': () => import('./browserWindow.js')
    .then((m) => m.openAgentBrowser()),
  // `B1751`. The phone's window, loaded by `app.js` for its doors.
  'phone-modal': () => import('./phoneWindow.js')
    .then((m) => m.openPhone()),
  // `P26-04`. The Design window.
  'design-modal': () => import('./design/designWindow.js')
    .then((m) => m.openDesign()),
  // `B947` (b). Email has no `_AUTO_WIRE` door, on purpose (it keeps its own
  // unread dot), so the palette reached it only as `/email`, one extra Enter.
  // Its door is the one `/email` presses (`slashCommands.js`): the rail's
  // button, else the sidebar section's title — which also marks the inbox
  // seen, as opening it by hand does.
  'email-lib-modal': () => {
    const btn = el('rail-email') || el('email-section-title');
    if (btn) btn.click();
  },
};

/**
 * `B947` (b). Whether a window with a door function may be offered. Settings,
 * Skills and the workstation screen always may (`P9-01`); Email only while
 * Customize UI shows it — it hides `#email-section` and `#rail-email`, and a
 * tool the person switched off is not offered back to them here.
 */
const _DOOR_SHOWN = {
  'email-lib-modal': () => doorShown(el('rail-email')) || doorShown(el('email-section')),
};

/** `B947` (d). The key that opens this window, from the keybind table, if bound. */
function _toolKey(w) {
  const live = window._pantheonKeybinds || KEYBIND_DEFAULTS;
  for (const [action, btnId] of Object.entries(KEYBIND_TOOL_DOORS)) {
    if ((w.doors || []).includes(btnId) && live[action]) return formatKeybind(live[action]);
  }
  return '';
}

/** `B947` (e). What a row says about where its window is. */
const _STATE_WORDS = { open: 'Open', minimized: 'Minimized' };

/** `B3020`. Apollo and Boards are pages, not windows, so `_toolEntries` has
 *  neither: found by their name and by the word on their tile. */
function _pageEntries(terms) {
  return [
    ['assistant', 'rail-assistant', 'Apollo', 'Ask for something now'],
    ['boards', 'rail-boards', 'Boards', 'Track several pieces or people'],
  ].filter(([tool, tile, label, detail]) => toolShown(tool) && el(tile) && _wordsMatch(terms, `${label} ${detail}`))
    .map(([, tile, label, detail]) => ({
      kind: 'tool', key: 'tool:' + tile, label, detail, run: () => el(tile).click(), blocked: null,
    }));
}

function _toolEntries(terms) {
  // `B3020`, `B3022`. Other words a person may look a window up by.
  const _ALSO_FINDS = {
    'tasks-modal': 'schedule check-ins briefings',
    'agents-modal': 'playbook runbook',
    'workbench-modal': 'workflow automations',
  };
  const out = [];
  for (const w of listWindows()) {
    const door = _DOOR_FUNCTIONS[w.id];
    // `P23-03`. A window whose tool is switched off is not offered — Skills
    // with the Brain taken away, Email hidden in this browser — whatever its
    // door function would do (`ui_visibility.js`, the one table). Asked before
    // the shown-door test below (`B1194`): a switched-off tool's doors are
    // hidden, so that test skipped it before what it keeps could be offered.
    const tool = toolKeyFor({ window: w.id });
    if (tool && !toolShown(tool)) {
      // `B1194`. What the switches leave standing is still offered, by its own
      // name and where it lives: "library" or "archive" finds *Archived chats*
      // with the Library switched off, and opens the archive.
      const kept = toolGuide(tool);
      if (kept && _wordsMatch(terms, `${w.label} ${kept.label} ${w.id.split('-')[0]}`)) {
        out.push({ kind: 'tool', key: 'tool:' + w.id + ':kept', label: kept.label,
          detail: kept.where, run: kept.open, blocked: null });
      }
      continue;
    }
    if (!w.door && !door) continue;
    if (!w.door && _DOOR_SHOWN[w.id] && !_DOOR_SHOWN[w.id]()) continue;
    // The id's first word as well as the label, so the names people learned
    // still find the tool: "cookbook" finds Forge, "memory" finds Brain.
    if (!_wordsMatch(terms, `${w.label} ${w.id.split('-')[0]} ${_ALSO_FINDS[w.id] || ''}`)) continue;
    // `B943`. A door function opens a closed window; a minimized one is
    // restored the way its dock chip and its buttons restore it. Opening a
    // minimized Settings through `settingsModule.open()` showed the window and
    // left it marked minimized, with its chip still in the dock.
    const open = door ? (() => (isMinimized(w.id) ? showWindow(w.id) : door())) : (() => showWindow(w.id));
    // `B947` (d)(e). The row says whether the window is already up and the
    // key that opens it — which teaches the fast path without a tutorial.
    const detail = [_STATE_WORDS[w.state], _toolKey(w)].filter(Boolean).join(' · ');
    out.push({
      kind: 'tool', key: 'tool:' + w.id, label: w.label, detail, run: open,
      blocked: w.id === 'compare-model-overlay' ? _compareIsOn : null,
    });
  }
  return out;
}

/**
 * `B947` (c). Compare is a mode, not a window: its button turns an active
 * comparison OFF (`app.js`), so pressing it from here — the palette's rule is
 * "open, never toggle shut" — would end the comparison the person asked to
 * see. While one is on and its picker is not up, choosing Compare keeps the
 * palette open and says so; the button stays the way to turn it off.
 */
function _compareIsOn() {
  const cmp = window.compareModule;
  if (!cmp || typeof cmp.isActive !== 'function' || !cmp.isActive()) return '';
  if (el('compare-model-overlay')) return '';   // the picker is up: raised as a window
  return 'Compare is already on. Its button in the sidebar turns it off.';
}

function _settingsEntries(q) {
  const modal = el('settings-modal');
  let panels = [];
  try {
    const viewer = {
      isAdmin: viewerIsAdmin(),   // `P23-03`; `B1523`/`B1271`: a viewer the status called a non-admin is one
      runsInstance: viewerRunsInstance(),   // `B1563`: an operator finds what their nav shows
    };
    panels = searchSettingsPanels(q, {
      ...viewer,
      // `B1570`: only the words of the cards this viewer is shown.
      controlText: modal ? controlTextFor(modal, viewer) : {},
    });
  } catch (_) { panels = []; }
  return panels.map((panel) => ({
    kind: 'settings', key: 'settings:' + panel.id, label: panel.label,
    // `SET-U-13`: a group the viewer's nav hides is not named to them.
    // `B1206`: and a group is named by the heading the nav draws, or not at
    // all — *Models & AI* and its three siblings were hints here that the
    // Settings window never shows.
    detail: settingsGroupHeading(panel, { isAdmin: viewerIsAdmin(), runsInstance: viewerRunsInstance() }),
    run: () => settingsModule.open(panel.id),
  }));
}

function _commandEntries(terms) {
  if (!_catalog) {
    try { _catalog = slashCatalog(); } catch (_) { _catalog = []; }
  }
  return _catalog
    // `P23-03`. The catalogue is read once, and a tool can be switched off
    // after that (live, on an admin's page): its commands are asked again here.
    .filter((c) => {
      const tool = toolKeyFor({ slash: String(c.token || '').replace(/^\//, '').split(' ')[0] });
      return !tool || toolShown(tool);
    })
    .filter((c) => _wordsMatch(terms, [c.token, ...(c.aliases || []), c.help, c.category].join(' ')))
    .map((c) => ({
      kind: 'command', key: 'command:' + c.token, label: c.token, detail: c.help || '',
      token: c.token,
    }));
}

/**
 * The command half of the list for `query`, as `[{ label, entries }]` groups in
 * the order they are drawn: Tools, Settings, Commands. Chats follow them.
 *
 * Commands come first because they are known at once and the chats arrive
 * after the debounce: drawn the other way round, every chat answer would push
 * the highlighted row down under the person's finger.
 */
export function commandGroups(query) {
  const q = _norm(query);
  if (!q) return [];
  const terms = _words(q);
  const groups = [];
  // A bare "/" names no tool and no panel; it asks for the commands.
  if (terms.length) {
    const tools = _rank([..._toolEntries(terms), ..._pageEntries(terms)], q).slice(0, CAPS.tools);
    if (tools.length) groups.push({ label: 'Tools', entries: tools });
    const settings = _rank(_settingsEntries(q), q).slice(0, CAPS.settings);
    if (settings.length) groups.push({ label: 'Settings', entries: settings });
  }
  const commands = _rank(_commandEntries(terms), q).slice(0, CAPS.commands);
  if (commands.length) groups.push({ label: 'Commands', entries: commands });
  return groups;
}

// ── the chats ───────────────────────────────────────────────────────────────

/**
 * `B1249`. The chats found by their name, as one group above the message hits.
 * The message search reads only what was said in a chat, so its own title —
 * the name a person or the auto-namer gave it — found nothing: Ctrl+K *What
 * the survey says* answered no rows. Asked of the server (`chats=1`), not
 * filtered from the sidebar's list, because that list is one page of chats.
 */
function _titleEntries(chats) {
  return (Array.isArray(chats) ? chats : []).map((c) => {
    const sid = String((c && c.session_id) || '');
    return {
      kind: 'chat', title: true,
      key: 'chat-title:' + sid,
      label: (c && c.session_name) || 'Untitled chat',
      labels: (c && c.labels) || null,   // `B2415`
      sessionId: sid,
      timestamp: c && c.last_active,
      run: () => (sessionModule && sessionModule.selectSession
        ? sessionModule.selectSession(sid) : undefined),
    };
  }).filter((e) => e.sessionId);
}

function _chatGroups(results) {
  const groups = [];
  const bySession = new Map();
  results.forEach((r, i) => {
    const sid = String((r && r.session_id) || '');
    if (!bySession.has(sid)) {
      const group = { label: (r && r.session_name) || 'Untitled chat', entries: [] };
      bySession.set(sid, group);
      groups.push(group);
    }
    bySession.get(sid).entries.push({
      kind: 'chat',
      key: 'chat:' + ((r && r.message_id) || `${sid}:${i}`),
      label: (r && r.session_name) || '',
      sessionId: sid,
      role: r && r.role,
      snippet: (r && r.content_snippet) || '',
      timestamp: r && r.timestamp,
      // `P9-15c`: how it was found — `keyword`, `meaning` or `both`.
      match: (r && r.match) || 'keyword',
      run: () => (sessionModule && sessionModule.selectSession
        ? sessionModule.selectSession(sid) : undefined),
    });
  });
  return groups;
}

/**
 * The chat lane: what `/api/search` answers for `query`, exactly as this
 * overlay has always asked it (same URL, same `limit=20`, same 300 ms debounce).
 *
 * `P9-15c` — keyword and meaning in one box — is a change to what the server
 * answers, not to what this asks: the same rows come back, each tagged with how
 * it was found (`match`), and `meaning` says whether the search looked by
 * meaning — the status line repeats its sentence when it could not.
 */
function _searchChats(query) {
  const seq = _chatSeq;
  debounceTimer = setTimeout(async () => {
    debounceTimer = null;
    if (seq !== _chatSeq || !isOpen()) return;
    // Wait for the existing debounce. Keep local options interactive and
    // their active descendant stable while the chat lane is outstanding.
    _chat.state = 'searching';
    _report(query);
    let next;
    try {
      const res = await fetch(`${API_BASE}/api/search?q=${encodeURIComponent(query)}&limit=20&chats=1`);
      if (!res.ok) {
        next = { state: 'error', results: [], chats: [], error: `${res.status}${res.statusText ? ' ' + res.statusText : ''}` };
      } else {
        const data = await res.json();
        // A plain list is what a server from before `B1249` answers.
        next = Array.isArray(data)
          ? { state: 'done', results: data, chats: [], error: '', meaning: null }
          : { state: 'done', results: (data && data.results) || [], chats: (data && data.chats) || [],
              error: '', meaning: (data && data.meaning) || null };
      }
    } catch (err) {
      next = { state: 'error', results: [], chats: [], error: (err && err.message) || 'no answer' };
    }
    if (seq !== _chatSeq || !isOpen()) return;
    _chat = { query, ...next };
    _draw();
  }, 300);
}

// ── drawing ─────────────────────────────────────────────────────────────────
//
// Every string below reaches the page through `textContent` or a text node —
// chat titles, message snippets and the words the registries carry. The old
// renderer built this list as an `innerHTML` template and escaped each value;
// there is no template left to get wrong.

function formatTimestamp(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  const now = new Date();
  const diff = now - d;
  if (diff < 86400000) {
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }
  if (diff < 604800000) {
    return d.toLocaleDateString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' });
  }
  return d.toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' });
}

/**
 * The snippet with every occurrence of the query marked — built from text
 * nodes. The old version ran its regex over the ESCAPED snippet, so a query of
 * "amp" or "lt" matched inside `&amp;` and `&lt;` and the row printed the
 * entity's letters.
 */
function _highlight(node, text, query) {
  const s = String(text == null ? '' : text);
  if (!query) { node.textContent = s; return; }
  const re = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
  let at = 0;
  let m;
  while ((m = re.exec(s)) !== null) {
    if (!m[0]) { re.lastIndex += 1; continue; }
    if (m.index > at) node.appendChild(document.createTextNode(s.slice(at, m.index)));
    const mark = document.createElement('mark');
    mark.className = 'search-highlight';
    mark.textContent = m[0];
    node.appendChild(mark);
    at = m.index + m[0].length;
  }
  if (at < s.length) node.appendChild(document.createTextNode(s.slice(at)));
}

function _optionNode(entry, query) {
  const row = document.createElement('div');
  row.id = 'search-opt-' + (++_seq);
  row.setAttribute('role', 'option');
  row.setAttribute('aria-selected', 'false');
  row.dataset.paletteKind = entry.kind;
  if (entry.kind === 'chat' && entry.title) {
    // `B1249`: a chat by its name — the name, the words found marked, and when
    // it was last used.
    row.className = 'search-result-item search-palette-row';
    row.dataset.session = entry.sessionId;
    // `B2415`: a labeled chat's labels, with their lock, before its name.
    const badges = labelBadges({ labels: entry.labels });
    if (badges) row.appendChild(badges);
    const label = document.createElement('span');
    label.className = 'search-palette-label';
    _highlight(label, entry.label, query);
    row.appendChild(label);
    const when = formatTimestamp(entry.timestamp);
    if (when) {
      const detail = document.createElement('span');
      detail.className = 'search-palette-detail';
      detail.textContent = when;
      row.appendChild(detail);
    }
  } else if (entry.kind === 'chat') {
    row.className = 'search-result-item';
    row.dataset.session = entry.sessionId;
    const who = document.createElement('div');
    who.className = 'search-result-role';
    who.textContent = entry.role === 'user' ? 'You' : 'AI';
    // `P9-15c`. A message found by meaning holds none of the words typed, so
    // nothing in its snippet is marked; the row says why it is here.
    if (entry.match === 'meaning') {
      const how = document.createElement('span');
      how.className = 'search-result-match';
      how.textContent = ' · by meaning';
      who.appendChild(how);
    }
    const snippet = document.createElement('div');
    snippet.className = 'search-result-snippet';
    _highlight(snippet, entry.snippet, query);
    const when = document.createElement('div');
    when.className = 'search-result-time';
    when.textContent = formatTimestamp(entry.timestamp);
    row.appendChild(who);
    row.appendChild(snippet);
    row.appendChild(when);
  } else {
    row.className = 'search-result-item search-palette-row';
    const label = document.createElement('span');
    label.className = 'search-palette-label';
    label.textContent = entry.label;
    row.appendChild(label);
    if (entry.detail) {
      const detail = document.createElement('span');
      detail.className = 'search-palette-detail';
      detail.textContent = entry.detail;
      row.appendChild(detail);
    }
  }
  const index = _options.length;
  _options.push({ el: row, entry });
  // Keep the caret in the box while a row is pressed: the box owns the
  // keyboard, and a click that blurred it would strand focus on <body>.
  row.addEventListener('mousedown', (e) => { if (e && e.preventDefault) e.preventDefault(); });
  row.addEventListener('click', () => { _setActive(index); _activate(entry, 'pointer'); });
  return row;
}

function _groupNode(label, entries, query) {
  const group = document.createElement('div');
  group.className = 'search-palette-group';
  group.setAttribute('role', 'group');
  const head = document.createElement('div');
  head.className = 'search-group-header';
  head.id = 'search-grp-' + (++_seq);
  // Named by the heading, which is hidden from the tree itself so a listbox
  // holds groups of options and nothing else.
  head.setAttribute('aria-hidden', 'true');
  head.textContent = label;
  group.setAttribute('aria-labelledby', head.id);
  group.appendChild(head);
  for (const entry of entries) group.appendChild(_optionNode(entry, query));
  return group;
}

function _draw() {
  const container = el('search-results');
  if (!container) return;
  const input = el('search-input');
  const query = input ? String(input.value || '').trim() : '';
  const keep = _active >= 0 && _options[_active] ? _options[_active].entry.key : null;
  _options = [];
  _active = -1;
  const frag = document.createDocumentFragment();
  if (query) {
    for (const group of commandGroups(query)) {
      frag.appendChild(_groupNode(group.label, group.entries, ''));
    }
    if (_chat.query === query && _chat.state === 'done') {
      // `B1249`: a chat found by its name first, and not again below under
      // its message hits — each of them opens the same chat.
      const named = _titleEntries(_chat.chats);
      if (named.length) frag.appendChild(_groupNode('Chats', named, query));
      const shown = new Set(named.map((e) => e.sessionId));
      const said = shown.size
        ? _chat.results.filter((r) => !shown.has(String((r && r.session_id) || '')))
        : _chat.results;
      for (const group of _chatGroups(said)) {
        frag.appendChild(_groupNode(group.label, group.entries, query));
      }
    }
  }
  container.replaceChildren(frag);
  // The highlighted row survives a redraw — the chats arriving must not move it.
  const kept = keep ? _options.findIndex((o) => o.entry.key === keep) : -1;
  // A longer status (for instance an error) can take a second line. Fit
  // the selected row into the space left after that change.
  _report(query);
  _setActive(kept >= 0 ? kept : (_options.length ? 0 : -1));
  _syncInput();
}

function _setActive(i) {
  _active = i;
  _options.forEach((o, n) => {
    const on = n === i;
    o.el.classList.toggle('selected', on);
    o.el.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const input = el('search-input');
  if (input) {
    if (i >= 0 && _options[i]) input.setAttribute('aria-activedescendant', _options[i].el.id);
    else input.removeAttribute('aria-activedescendant');
  }
  const row = i >= 0 && _options[i] ? _options[i].el : null;
  if (row && typeof row.scrollIntoView === 'function') row.scrollIntoView({ block: 'nearest' });
}

function _syncInput() {
  const input = el('search-input');
  if (input) input.setAttribute('aria-expanded', _options.length ? 'true' : 'false');
}

/** The status line under the list: seen, and read out (`role="status"`). */
function _say(text, state = '') {
  const status = el('search-status');
  if (!status) return;
  status.dataset.state = state;
  if (status.textContent !== text) status.textContent = text;
}

function _report(query) {
  if (_choiceNote) _say(_choiceNote);
  else _say(_statusText(query), _chat.state);
}

function _explain(text) {
  _choiceNote = text;
  _say(text);
}

function _statusText(query) {
  if (!query) return '';
  const n = _options.length;
  // `P23-04` (§ 5): the count, once. The keys are the list's own (a listbox
  // announces arrow keys); the sentence describing them was read out on
  // every keystroke.
  const found = n ? `${n} ${n === 1 ? 'result' : 'results'}` : '';
  if (_chat.query === query && _chat.state === 'searching') {
    // The list already announces its count. Fill only a silent lookup.
    return found || 'Searching chats…';
  }
  if (_chat.query === query && _chat.state === 'error') {
    return `Couldn't search your chats (${_chat.error}).${found ? ' ' + found : ''}`;
  }
  // `P9-15c`: a search that could not look by meaning says so, and why.
  const keywordOnly = _chat.query === query && _chat.state === 'done' && _chat.meaning
    && _chat.meaning.meaning === false && _chat.meaning.sentence ? ' ' + _chat.meaning.sentence : '';
  if (found) return found + (keywordOnly ? '.' + keywordOnly : '');
  // Nothing yet, and the chats have not answered: say nothing rather than
  // "nothing matches" a moment before they do.
  if (_chat.query !== query || _chat.state !== 'done') return '';
  return `Nothing matches “${query}”.${keywordOnly}`;
}

// ── choosing ────────────────────────────────────────────────────────────────

function _activate(entry, how) {
  if (!entry) return;
  if (entry.kind === 'command') { _fillComposer(entry); return; }
  // `B947` (c). A choice that would undo what the person asked for stays in
  // the palette and says why — the shape the draft guard has below.
  const why = typeof entry.blocked === 'function' ? entry.blocked() : '';
  if (why) { _explain(why); return; }
  // `B947` (f). A tool window chosen from the keyboard takes the focus, the
  // way one opened with Enter on its rail button does (`P10-06`, `a11y.js`):
  // the palette tells `a11y.js` the press was a launch from where the focus
  // is about to return, and that module hands the window its move handle — and
  // gives the focus back there when the window closes. Chosen with the mouse,
  // a window is left as one opened with the mouse always is.
  if (how === 'keyboard' && entry.kind === 'tool' && _returnFocus) {
    document.dispatchEvent(new CustomEvent('pantheon:window-launch', { detail: { from: _returnFocus } }));
  }
  _hide();
  try {
    Promise.resolve(entry.run()).catch((err) => console.error('Search: could not open', entry.label, err));
  } catch (err) {
    console.error('Search: could not open', entry.label, err);
  }
  // Hand focus back unless what just opened took it.
  const now = document.activeElement;
  if (!now || now === document.body || _inside(now, el('search-overlay'))) _focusAfterChoice(entry);
  else _returnFocus = null;
}

/**
 * `B1204` (CHAT-U-25). Where the focus goes once a choice is made. Back where
 * it was — the message box, a window's control — as Escape takes it, except
 * to one of the two Search doors: the door's work is done, and focused by the
 * keyboard's Enter the sidebar's *Search* row stayed lit (`:focus-visible`)
 * beside the chat the palette had just opened, a highlight for a place the
 * person had left. A chat goes on in its message box (not on a phone, where
 * focusing it would push the keyboard up unasked); anything else keeps the
 * focus it took, or none.
 */
function _focusAfterChoice(entry) {
  const back = _returnFocus;
  if (!back || !_SEARCH_DOORS.includes(back.id)) { _returnFocusHome(); return; }
  _returnFocus = null;
  if (entry && entry.kind === 'chat' && (window.innerWidth || 0) >= 768) {
    const box = el('message');
    if (box && typeof box.focus === 'function') { try { box.focus(); } catch (_) { /* gone */ } }
    return;
  }
  // Off the door, whatever else happens: a focused door is a lit door.
  if (document.activeElement === back && typeof back.blur === 'function') {
    try { back.blur(); } catch (_) { /* gone */ }
  }
}

/**
 * A slash command goes into the message box, ready for its arguments — the
 * same thing picking it from the composer's own `/` popup does
 * (`insertSlashToken`). It is not run from here: the person presses Enter and
 * the composer's submit path runs it, with every check that path makes. A
 * palette calling `handleSlashCommand` directly would skip them.
 *
 * A draft is never overwritten. Something typed that is not already a command
 * is the person's writing, and replacing it to save them a keystroke would be
 * the palette destroying work.
 */
function _fillComposer(entry) {
  const box = el('message');
  if (!box) { _explain('There is no message box to put the command in.'); return; }
  const draft = String(box.value || '').trim();
  if (draft && !/^[/!]/.test(draft)) {
    _explain(`Your message box has a draft. Send or clear it, then choose ${entry.token} again.`);
    return;
  }
  _hide();
  _returnFocus = null;
  insertSlashToken(box, entry.token);
}

// ── keys ────────────────────────────────────────────────────────────────────

function handleKeydown(e) {
  if (!isOpen()) return;
  const n = _options.length;
  if (e.key === 'ArrowDown') {
    e.preventDefault();
    if (n) _setActive(_active < 0 ? 0 : Math.min(_active + 1, n - 1));
  } else if (e.key === 'ArrowUp') {
    e.preventDefault();
    if (n) _setActive(Math.max(_active - 1, 0));
  } else if (e.key === 'Enter') {
    if (e.isComposing) return;
    e.preventDefault();
    if (_active >= 0 && _options[_active]) _activate(_options[_active].entry, 'keyboard');
  } else if (e.key === 'Escape') {
    // Handled here and kept here. Bubbling on, it reached `cancel: 'escape'`
    // in `keyboard-shortcuts.js` — `abortCurrentRequest()` — so closing the
    // search also stopped a reply that was streaming behind it; and a calendar
    // open underneath took the same Escape as its own.
    e.preventDefault();
    e.stopPropagation();
    closeSearch();
  } else if (e.key === 'Tab') {
    // The box is the one stop in this dialog — the options are reached with
    // the arrows — so Tab stays here instead of walking into the page behind.
    e.preventDefault();
  }
}

function handleInput(e) {
  _choiceNote = '';
  const query = String((e && e.target ? e.target.value : '') || '').trim();
  if (debounceTimer) { clearTimeout(debounceTimer); debounceTimer = null; }
  _chatSeq += 1;
  _chat = query
    ? { query, state: 'pending', results: [], chats: [], error: '' }
    : { query: '', state: 'idle', results: [], chats: [], error: '' };
  _draw();
  if (query) _searchChats(query);
}

/**
 * `B946`. The two Search buttons name the key that opens this box, read from
 * the live keybind table — the one the Shortcuts panel edits — rather than a
 * "Ctrl+K" written into the markup, which was wrong for anyone who rebinds it.
 * Re-read on hover and focus, the way the Plan button does (`B948`), because
 * the saved binds arrive after first paint and Settings can change them.
 */
const _SEARCH_DOORS = ['rail-search-btn', 'sidebar-search-btn'];

export function syncSearchDoorTitles() {
  const live = window._pantheonKeybinds;
  const combo = (live && typeof live.search === 'string' ? live.search : KEYBIND_DEFAULTS.search) || '';
  for (const id of _SEARCH_DOORS) {
    const btn = el(id);
    if (!btn) continue;
    btn.title = 'Search chats and commands' + (combo ? ` (${formatKeybind(combo)})` : '');
    if (combo) btn.setAttribute('aria-keyshortcuts', ariaKeyshortcuts(combo));
    else btn.removeAttribute('aria-keyshortcuts');
  }
}

export function init(apiBase) {
  API_BASE = apiBase || '';

  syncSearchDoorTitles();
  for (const id of _SEARCH_DOORS) {
    const btn = el(id);
    if (!btn) continue;
    btn.addEventListener('pointerenter', syncSearchDoorTitles);
    btn.addEventListener('focus', syncSearchDoorTitles);
  }

  const input = el('search-input');
  if (input) {
    input.addEventListener('input', handleInput);
    input.addEventListener('keydown', handleKeydown);
  }

  // Close on overlay click (not popup click)
  const overlay = el('search-overlay');
  if (overlay) {
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay) closeSearch();
    });
  }
}

const searchChatModule = {
  init,
  openSearch,
  closeSearch,
  isOpen,
  commandGroups,
};

export default searchChatModule;
