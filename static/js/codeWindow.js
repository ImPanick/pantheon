// SPDX-License-Identifier: AGPL-3.0-or-later
//
// codeWindow.js — the Code window: a project's files, tabs of CodeMirror 6
// editors in one or two groups, find in files, quick open and a command
// palette (`code-ide` P2; `code-ide/plan.md`).
//
// Everything is the person's own workstation: `/api/code/*`
// (`routes/code_routes.py`) reads and writes a project folder in their
// workstation home through its daemon, so two people never see each other's
// files and nothing here touches the host. A save carries the fingerprint
// the file was opened at; if a terminal, the agent or another window changed
// the file since, the server refuses and the window offers to compare, keep
// one or take the other — never a silent overwrite either way.
//
// The window floats, docks in the workspace column (`cockpitWorkspace.js`)
// and is a full-screen sheet at phone width. Apollo points at code through
// `window.pantheonCode` (open, reveal, highlight, clear): it opens a file,
// marks lines, and hands back where on screen they are so the orb can go
// there; `project` (P11) opens a project and binds one of the person's goals
// to it, so the goal's leads work there.
//
// No server string is parsed as HTML: markup is built with `createElement`
// and text goes in as `textContent`. The one exception is a Markdown
// preview, which is the app's own renderer (`markdown.js`), the same one
// every chat message goes through.

import * as Modals from './modalManager.js?v=20261009census';
import { makeWindowDraggable } from './windowDrag.js';
import uiModule from './ui.js';
import * as E from './codeEditor.js';
import { createTerminalPanel } from './codeTerminal.js';
import { createCodeLanes } from './codeLanes.js';   // `B2438`: several agent chats, each a `codeChat.js`
import { createReviewPane } from './codeReview.js';
import { createTryIt } from './codeTry.js';
import { createScmPane, branchLabel } from './codeScm.js';
import { createDebugPane } from './codeDebug.js';
import { createAttemptsView } from './codeAttempts.js';   // `code-ide` P41: parallel attempts
import { createPacksPane } from './codePacks.js';   // `code-ide` P34: language packs, new projects
import { createPresence } from './codePresence.js';
import { codePage, isCodeRoute } from './codePage.js';
import * as LV from './codeLive.js';
import { createCodeWorkspace } from './codeWorkspace.js';
import * as LS from './codeLsp.js';
import * as PD from './codePending.js';
import * as FL from './codeFeel.js';
import * as SM from './codeSmarts.js';
import { createFollow, takesOver } from './codeFollow.js';
import * as IN from './codeInline.js';
import * as CC from './codeComplete.js';
import * as DM from './codeDesignModel.js';   // `code-ide` P32: the web designer
import { designView } from './codeDesign.js';
import { winformsView } from './codeWinForms.js';   // `code-ide` P36: the WinForms designer
import { getAuthStatus, getSettings, invalidateSettings } from './appConfig.js';
import { syntaxVarsFor, themeChoices } from './theme.js';
import { PLAY_GLYPH, STOP_GLYPH } from './icons.js';

export const MODAL_ID = 'code-ide-modal';
const PREF = '/api/prefs/code_editor';
const WATCH_WAIT_MS = 25000;
const TABS_LS = 'pantheon-code-tabs:';
/** `code-ide` P25 (`B2439`): the folders a project had open in the tree, by project. */
const DIRS_LS = 'pantheon-code-dirs:';
const CHAT_LS = 'pantheon-code-chat-shown';
// `code-ide` P12: whether the tree shows dotfiles and what .gitignore hides.
const ALL_LS = 'pantheon-code-tree-all';
const IMAGE_EXT = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'ico', 'avif', 'svg'];
const PHONE = '(max-width: 768px)';

const SVG = {
  team: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 19a6.5 6.5 0 0113 0M16 5a3 3 0 010 6M17 13.5a5.5 5.5 0 014.5 5.5"/>',
  monitor: '<rect x="2.5" y="4" width="19" height="13.5" rx="2"/><path d="M8 21h8m-4 0v-3.5"/>',
  globe: '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
  mobile: '<rect x="6" y="2.5" width="12" height="19" rx="2"/><path d="M11 18.5h2"/>',
  chat: '<path d="M4 4h16v13H9l-5 4z"/>',
  // `code-ide` P34: the Languages tab, a package.
  packs: '<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M4 7.5l8 4.5 8-4.5M12 12v9"/>',
  code: '<path d="M8.5 7.5L4 12l4.5 4.5M15.5 7.5L20 12l-4.5 4.5M13.5 5l-3 14"/>',
  // `code-ide` P32: the Design tab, a page laid out in blocks.
  design: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M3.5 9h17M10 9v10.5"/>',
  folder: '<path d="M3.5 7.5a2 2 0 012-2h4l2 2h7a2 2 0 012 2v8a2 2 0 01-2 2h-13a2 2 0 01-2-2z"/>',
  file: '<path d="M7 3.5h7l4.5 4.5v12.5H7z"/><path d="M14 3.5V8h4.5"/>',
  chev: '<path d="M9.5 6.5L15 12l-5.5 5.5"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2"/>',
  files: '<path d="M8 3.5h6l4 4V17H8z"/><path d="M5.5 7v13.5H15"/>',
  newFile: '<path d="M7 3.5h7l4.5 4.5v12.5H7z"/><path d="M12.5 11v6M9.5 14h6"/>',
  newFolder: '<path d="M3.5 7.5a2 2 0 012-2h4l2 2h7a2 2 0 012 2v8a2 2 0 01-2 2h-13a2 2 0 01-2-2z"/><path d="M12 11v5M9.5 13.5h5"/>',
  refresh: '<path d="M19.5 12a7.5 7.5 0 11-2.2-5.3M19.5 4.5v4h-4"/>',
  // `code-ide` P7: the debugger's controls.
  play: PLAY_GLYPH,
  pause: '<path d="M9 5.5v13M15 5.5v13"/>',
  stepOver: '<path d="M4.5 13a7.5 7.5 0 0115 0"/><path d="M19.5 8.5V13H15"/><circle cx="12" cy="18.5" r="1.6"/>',
  stepIn: '<path d="M12 3.5v10M8 10l4 4 4-4"/><circle cx="12" cy="19" r="1.6"/>',
  stepOut: '<path d="M12 14.5v-10M8 8l4-4 4 4"/><circle cx="12" cy="19" r="1.6"/>',
  runCursor: '<path d="M5 5.5v13l7-6.5z"/><path d="M15.5 5.5v13M19 5.5v13"/>',
  restart: '<path d="M4.5 12a7.5 7.5 0 102.2-5.3M4.5 4.5v4h4"/>',
  stop: STOP_GLYPH,
  attach: '<path d="M9.5 14.5l5-5"/><path d="M11 7l1.8-1.8a3.5 3.5 0 015 5L16 12M13 17l-1.8 1.8a3.5 3.5 0 01-5-5L8 12"/>',
  tasks: '<path d="M9.5 6.5h10M9.5 12h10M9.5 17.5h10"/><path d="M4.5 6.5l1 1 2-2M4.5 12l1 1 2-2M4.5 17.5l1 1 2-2"/>',
  bug: '<rect x="7.5" y="8" width="9" height="11" rx="4.5"/><path d="M9.5 8a2.5 2.5 0 015 0M12 11v8M4.5 10.5l3 1.5M19.5 10.5l-3 1.5M4.5 17l3-1.5M19.5 17l-3-1.5"/>',
  collapse: '<path d="M7 9.5l5-4 5 4M7 18.5l5-4 5 4"/>',
  split: '<rect x="3.5" y="5" width="17" height="14" rx="1.5"/><path d="M12 5v14"/>',
  save: '<path d="M5.5 4.5h10l3 3v11a1 1 0 01-1 1h-12a1 1 0 01-1-1v-13a1 1 0 011-1z"/><path d="M8 4.5v4.5h7V4.5M8 19.5v-5.5h8v5.5"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 3.5v2.5M12 18v2.5M3.5 12H6M18 12h2.5M6 6l1.8 1.8M16.2 16.2L18 18M6 18l1.8-1.8M16.2 7.8L18 6"/>',
  project: '<path d="M3.5 7.5a2 2 0 012-2h4l2 2h7a2 2 0 012 2v8a2 2 0 01-2 2h-13a2 2 0 01-2-2z"/><path d="M8 13h8"/>',
  menu: '<path d="M4.5 7h15M4.5 12h15M4.5 17h15"/>',
  back: '<path d="M14.5 6l-6 6 6 6"/>',
  preview: '<path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12s-3.5 6.5-9.5 6.5S2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.5"/>',
  x: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
  terminal: '<rect x="3.5" y="5" width="17" height="14" rx="1.5"/><path d="M7.5 10l3 2.5-3 2.5M12.5 15.5h4"/>',
  plus: '<path d="M12 5.5v13M5.5 12h13"/>',
  trash: '<path d="M5 7h14M9.5 7V5h5v2M7 7l1 12.5h8L17 7"/>',
  maximize: '<path d="M8.5 4.5h-4v4M15.5 4.5h4v4M8.5 19.5h-4v-4M15.5 19.5h4v-4"/>',
  chevDown: '<path d="M6.5 9.5L12 15l5.5-5.5"/>',
  agent: '<path d="M12 3.5l1.9 4.6 4.6 1.9-4.6 1.9L12 16.5l-1.9-4.6L5.5 10l4.6-1.9z"/><path d="M18.5 15.5l.8 1.9 1.9.8-1.9.8-.8 1.9-.8-1.9-1.9-.8 1.9-.8z"/>',
  undo: '<path d="M9 7.5L4.5 12 9 16.5"/><path d="M4.5 12H15a4.5 4.5 0 010 9h-2"/>',
  redo: '<path d="M15 7.5l4.5 4.5-4.5 4.5"/><path d="M19.5 12H9a4.5 4.5 0 000 9h2"/>',
  review: '<path d="M6 3.5v17M18 3.5v17"/><path d="M9.5 8h-7M14.5 16h7M12 5v14"/>',
  minus: '<path d="M5.5 12h13"/>',
  // `code-ide` P12: the page, the tree's "show everything" and "reveal".
  page: '<rect x="3.5" y="4.5" width="17" height="15" rx="1.5"/><path d="M3.5 8.5h17M8.5 8.5v11"/>',
  dock: '<rect x="3.5" y="4.5" width="17" height="15" rx="1.5"/><path d="M13.5 4.5v15"/><path d="M16 10l2 2-2 2"/>',
  eyeOff: '<path d="M2.5 12s3.5-6.5 9.5-6.5c1.6 0 3 .4 4.2 1M21.5 12s-3.5 6.5-9.5 6.5c-1.6 0-3-.4-4.2-1"/><path d="M4.5 19.5l15-15"/>',
  sweep: '<path d="M14.5 3.5l-5 9M7 12.5h7l2.5 8h-12z"/><path d="M8.5 16.5l-.5 4M12 16.5v4"/>',
  locate: '<circle cx="12" cy="12" r="6.5"/><circle cx="12" cy="12" r="1.6"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3"/>',
  // `code-ide` P18: the side bar's Problems and Testing tabs.
  problems: '<path d="M12 4 3 19.5h18z"/><path d="M12 10v4.5M12 17v.01"/>',
  flask: '<path d="M9.5 3.5h5M10.5 3.5v6L5 18.5a1.5 1.5 0 001.3 2h11.4a1.5 1.5 0 001.3-2L13.5 9.5v-6"/><path d="M7.5 15h9"/>',
  // `B2582`: a file's local timeline, opened as a tab.
  history: '<path d="M4.5 12a7.5 7.5 0 102.2-5.3M4.5 4.5v4h4"/><path d="M12 8v4.5l3 2"/>',
  // `B2586`: the open file's outline, as a side bar tab.
  outline: '<path d="M4.5 6h4M4.5 12h4M4.5 18h4"/><path d="M11.5 6h8M13.5 12h6M13.5 18h6"/>',
  branch: '<circle cx="7" cy="5.5" r="2"/><circle cx="7" cy="18.5" r="2"/><circle cx="17" cy="8.5" r="2"/><path d="M7 7.5v9M17 10.5c0 4-10 2.5-10 6"/>',
};
// `B2576`: each kind of file has its own icon (`codeFeel.js`), and an open folder looks open.
Object.assign(SVG, FL.FILE_GLYPHS, {
  folderOpen: '<path d="M3.5 17.5v-10a2 2 0 012-2h4l2 2h6a2 2 0 012 2v1"/><path d="M3.5 17.5l2.6-6.2a1.5 1.5 0 011.4-1h12.2a1 1 0 01.9 1.4l-2.5 6a2 2 0 01-1.8 1.3H5.5a2 2 0 01-2-1.5z"/>',
});
/** A file's icon, tinted for its kind; the tint is the theme's own syntax colour. */
function _fileIcon(path, size = 15) {
  const { glyph, tone } = FL.fileIcon(path);
  const icon = _svg(glyph, size);
  icon.classList.add('cde-fi', `cde-fi-${tone}`);
  return icon;
}
function _svg(name, size = 16) {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('width', String(size));
  s.setAttribute('height', String(size));
  s.setAttribute('viewBox', '0 0 24 24');
  s.setAttribute('fill', 'none');
  s.setAttribute('stroke', 'currentColor');
  s.setAttribute('stroke-width', '1.8');
  s.setAttribute('stroke-linecap', 'round');
  s.setAttribute('stroke-linejoin', 'round');
  s.setAttribute('aria-hidden', 'true');
  s.innerHTML = SVG[name];   // a constant above, never server text
  return s;
}

/* ───────────── state ───────────── */

let _cm = null;          // the CodeMirror bundle
/** `B2337`: rows a folder draws at a time in the tree. */
const TREE_PAGE = 500;
// `B2337`: the editor can wear one of the app's themes while the app wears another.
E.setThemeSource(syntaxVarsFor);
let _win = null;         // the built window's parts
let _gen = 0;            // a loop or load started before a reopen is dropped
let _project = '';       // the project folder, absolute, in the workstation
let _settings = { ...E.DEFAULTS, recent_projects: [] };
let _settingsGen = 0;
const _docs = new Map(); // path → doc
let _groups = [];        // the editor groups, one or two
let _focus = 0;          // the group last used
const _tree = new Map(); // folder ('' is the project) → { entries, truncated, open }
let _sel = '';           // the tree's selected path
let _files = null;       // quick open's list, until a file is made or removed
let _sync = null;        // the annotation a change copied between groups carries
let _autosave = 0;
let _searchState = { query: '', replace: '', regex: false, sensitive: false, globs: '', results: null };
let _marks = 0;
let _term = null;        // the terminal panel (`codeTerminal.js`, P3)
let _projectRoot = '';   // `B2524`: the open project as it really is in the workstation
let _chat = null;        // the agent (`codeChat.js`, P4), in lanes side by side (`codeLanes.js`, P24)
let _review = null;      // the review pane (`codeReview.js`, P4)
let _try = null;         // Run → Try the app (`codeTry.js`, P10)
let _scm = null;         // the Source Control view (`codeScm.js`, P5)
let _debug = null;       // Run and Debug, and Testing (`codeDebug.js`, P7)
let _packs = null;       // Languages: packs and new projects (`codePacks.js`, P34)
let _presence = null;    // who is working where (`codePresence.js`, P11)
let _showAll = false;    // the tree shows dotfiles and ignored files (P12)
try { _showAll = localStorage.getItem(ALL_LS) === '1'; } catch (_) { /* private mode */ }
let _stopAt = null;      // where the program is paused: {path, line}
// `code-ide` P6: the file endings a language server was found for in this
// project (null until asked), and what the servers say, for the Problems tab.
let _lspEnds = null;
let _lspNames = new Map();   // `B2581`: a file ending → its server's name
let _branch = '';            // `B2581`: "main ↑2", for the status bar
let _problems = { files: {}, seq: 0, servers: [] };
// `code-ide` P14 (`B2334`): what agents wrote that waits for the person's Accept
// or Deny (`src/code_pending.py`): path → {base, base_sha, agents, names…}.
let _pending = { files: new Map(), mine: [], asks: [] };
let _pendingTimer = 0;
// `code-ide` P26 (`B2440`): a list read that started before an accept would
// put the accepted file back; every change the window makes bumps this.
const _pendingGuard = PD.loadGuard();
let _follow = null;      // alongside or watching the agent (`codeFollow.js`, P15)
let _completeInfo = null;   // the admin's default completion model and today's allowance (P16)
let _completeSaid = '';     // the last completion refusal said, so it is said once
let _problemsSaid = null;   // `B2522`: the problem count last said aloud
let _treeGroupN = 0;        // `B2522`: ids for the tree's open folders' lists
const _inlineAsks = new Map();   // path -> the last thing Ctrl+K was asked there

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

function _ibtn(icon, label, onClick, cls = '') {
  const b = _el('button', `cde-ibtn ${cls}`.trim());
  b.type = 'button';
  b.title = label;
  b.setAttribute('aria-label', label);
  b.appendChild(_svg(icon));
  b.addEventListener('click', (e) => { e.preventDefault(); onClick(e); });
  return b;
}

/** A side bar tab (`code-ide` P18): its icon, its name and, for some, a count. */
function _sideTab(icon, name, title, counted) {
  const b = _el('button', 'cde-side-tab');
  b.title = title;
  b.appendChild(_svg(icon, 16));
  b.appendChild(_el('span', 'cde-side-tab-l', name));
  if (counted) b.appendChild(_el('span', 'cde-side-count', ''));
  return b;
}

function _btn(text, onClick, cls = '') {
  const b = _el('button', `cde-btn ${cls}`.trim(), text);
  b.type = 'button';
  b.addEventListener('click', (e) => { e.preventDefault(); onClick(e); });
  return b;
}

/** `B2337`: tell a screen reader something the page shows only by sight. */
function _announce(text) {
  if (!_win || !_win.said) return;
  _win.said.textContent = '';
  setTimeout(() => { if (_win && _win.said) _win.said.textContent = String(text || ''); }, 30);
}

function _say(msg) {
  try { uiModule.showToast(msg); } catch (_) { /* no toast host */ }
}

/** `B2605`: write a property, an attribute or `hidden` only when it changes.
 *  The bars are repainted on every keystroke, and a write of the same text
 *  still replaces the node and makes the browser lay the page out again: the
 *  Code page's first run in a real browser (`tests/test_the_code_page_in_a_browser.py`)
 *  spent most of each key there. */
function _put(el, text) {
  const t = String(text ?? '');
  if (el && el.textContent !== t) el.textContent = t;
}
function _prop(el, name, value) {
  if (el && el[name] !== value) el[name] = value;
}
function _attr(el, name, value) {
  if (el && el.getAttribute(name) !== value) el.setAttribute(name, value);
}

function _status(text, tone = '') {
  if (!_win) return;
  const el = _win.status;
  const was = el.textContent;
  const cls = `cde-status${tone ? ` cde-tone-${tone}` : ''}`;
  if (text === was && el.className.replace(' is-new', '') === cls) return;
  _put(el, text || '');
  el.className = cls;
  // `B2581`: a new message fades in where it sits, rather than appearing with a jolt.
  // `B2605`: started on the next frame, not by reading the layout now, which made
  // the browser lay the page out in the middle of a keystroke.
  if (text && text !== was) requestAnimationFrame(() => { if (el.textContent === text) el.classList.add('is-new'); });
}

class ApiError extends Error {
  constructor(message, status, detail) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

async function _api(path, { method = 'GET', body, signal } = {}) {
  const opts = { method, credentials: 'same-origin', headers: {}, cache: 'no-store' };
  if (signal) opts.signal = signal;
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok) {
    const d = data ? data.detail : null;
    const why = typeof d === 'string' ? d : (d && typeof d.message === 'string' ? d.message
      : `The Code window could not do that (${res.status}).`);
    throw new ApiError(why, res.status, d);
  }
  return data;
}

const _q = (v) => encodeURIComponent(v);
const _base = (p) => String(p).slice(String(p).lastIndexOf('/') + 1);
const _dir = (p) => (String(p).includes('/') ? String(p).slice(0, String(p).lastIndexOf('/')) : '');
const _ext = (p) => { const b = _base(p).toLowerCase(); const i = b.lastIndexOf('.'); return i > 0 ? b.slice(i + 1) : ''; };
const _phone = () => window.matchMedia && window.matchMedia(PHONE).matches;
/** A tab that is not a file: a Markdown preview, a file's timeline (`B2582`), or a refactor's preview (`B2588`). */
const _pseudo = (p) => /^(preview|timeline|refactor|design|attempts):/.test(String(p));

/* ───────────── building ───────────── */

function _build() {
  const modal = _el('div', 'modal cde-modal');
  modal.id = 'code-ide-modal';  // MODAL_ID, written out so check-wiring sees the window made
  const content = _el('div', 'modal-content cde-content');
  const header = _el('div', 'modal-header cde-header');
  const h = _el('h4', 'cde-heading');
  const icon = _el('span', 'cde-icon');
  icon.appendChild(_svg('code'));
  h.appendChild(icon);
  h.appendChild(_el('span', 'cde-title', 'Code'));
  const file = _el('span', 'cde-heading-file');
  h.appendChild(file);
  const acts = _el('div', 'cde-header-acts');
  const sideBtn = _ibtn('menu', 'Show or hide the files', () => _toggleSide(), 'cde-side-toggle');
  sideBtn.setAttribute('aria-expanded', 'true');
  // `code-ide` P25 (`B2439`): the project in the header is the switcher, the
  // same list Ctrl+Alt+O opens (recent projects, those in the workstation,
  // then Browse); it was the bare folder browser, so moving between two
  // projects took a walk through folders every time.
  const projectBtn = _el('button', 'cde-btn cde-project');
  projectBtn.type = 'button';
  projectBtn.title = 'Switch project (Ctrl+Alt+O)';
  projectBtn.setAttribute('aria-haspopup', 'listbox');
  projectBtn.appendChild(_svg('project', 14));
  projectBtn.appendChild(_el('span', 'cde-project-label', 'Open project'));
  const projectChev = _svg('chev', 12);
  projectChev.classList.add('cde-project-chev');
  projectBtn.appendChild(projectChev);
  projectBtn.addEventListener('click', (e) => { e.preventDefault(); _switchProject(); });
  acts.appendChild(sideBtn);
  acts.appendChild(projectBtn);
  acts.appendChild(_ibtn('agent', 'Show or hide the agent (Ctrl+Alt+I)', () => _chat && _chat.toggle(), 'cde-agent-toggle'));
  acts.appendChild(_ibtn('gear', 'Editor settings', () => _openSettings()));
  const pageBtn = _ibtn('page', 'Open Code as its own page', () => _togglePage(), 'cde-page-toggle');
  acts.appendChild(pageBtn);
  const close = _el('button', 'close-btn');
  close.type = 'button';
  close.title = 'Close';
  close.setAttribute('aria-label', 'Close');
  close.textContent = '✖';
  close.addEventListener('click', (e) => { e.preventDefault(); closeCode(); });
  header.appendChild(h);
  header.appendChild(acts);
  header.appendChild(close);

  // The dock's pane header reads it (by its class, anywhere in the window).
  // `B2581`: it sits in the status bar, beside the cursor's place, so a
  // message coming and going ("Opening…", "Saved") no longer pushes the
  // whole editor down and back up again.
  const status = _el('p', 'cde-status', '');
  status.setAttribute('aria-live', 'polite');

  const main = _el('div', 'cde-main');
  const side = _el('aside', 'cde-side');
  side.setAttribute('aria-label', 'Project');
  const sideTabs = _el('div', 'cde-side-tabs');
  sideTabs.setAttribute('role', 'tablist');
  // `code-ide` P18: six named tabs did not fit a 260px side bar ("Testing"
  // ran past its edge). Each tab is its icon, and the open one also shows
  // its name while the bar is wide enough; every tab keeps its name for a
  // screen reader and a tooltip.
  const filesTab = _sideTab('files', 'Files', 'Files', false);
  filesTab.classList.add('is-on');
  const outlineTab = _sideTab('outline', 'Outline', 'The open file’s classes, functions and headings', false);
  const searchTab = _sideTab('search', 'Search', 'Find in files (Ctrl+Shift+F)', false);
  const scmTab = _sideTab('branch', 'Git', 'Source control (Ctrl+Shift+G)', true);
  const problemsTab = _sideTab('problems', 'Problems', 'What the language servers report (Ctrl+Shift+M)', true);
  const runTab = _sideTab('play', 'Run', 'Run and Debug (Ctrl+Shift+D)', false);
  const testsTab = _sideTab('flask', 'Testing', 'The project\'s tests', true);
  const langsTab = _sideTab('packs', 'Languages', 'Language packs: toolchains, language servers, debuggers and formatters', false);
  for (const [b, which] of [[filesTab, 'files'], [outlineTab, 'outline'], [searchTab, 'search'], [scmTab, 'scm'], [problemsTab, 'problems'],
    [runTab, 'run'], [testsTab, 'tests'], [langsTab, 'langs']]) {
    b.type = 'button';
    b.setAttribute('role', 'tab');
    // `B2522`: the open tab is said from the start, and is the strip's one tab stop.
    b.setAttribute('aria-selected', String(which === 'files'));
    b.tabIndex = which === 'files' ? 0 : -1;
    b.addEventListener('click', () => _sidePane(which));
    sideTabs.appendChild(b);
  }
  // Arrow keys move along the strip and open the tab, as a tab list does.
  sideTabs.addEventListener('keydown', (e) => {
    const tabs = [...sideTabs.querySelectorAll('[role="tab"]')];
    const at = tabs.indexOf(document.activeElement);
    if (at === -1) return;
    let to = null;
    if (e.key === 'ArrowDown' || e.key === 'ArrowRight') to = (at + 1) % tabs.length;
    else if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') to = (at - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') to = 0;
    else if (e.key === 'End') to = tabs.length - 1;
    if (to === null) return;
    e.preventDefault();
    tabs[to].click();
    tabs[to].focus();
  });
  const files = _el('div', 'cde-files');
  const filesBar = _el('div', 'cde-files-bar');
  // The header hides when the window docks, so the project and the
  // settings are reachable from the files bar and the status bar too.
  // `code-ide` P19 (`B2433`): with a project open there was no way back to
  // the list of projects. The arrow closes it and shows them.
  const backBtn = _ibtn('back', 'All projects', () => _closeProject(), 'cde-project-back');
  backBtn.hidden = true;
  filesBar.appendChild(backBtn);
  const projectName = _btn('No project', () => _switchProject(), 'cde-project-name');
  projectName.title = 'Switch project';
  filesBar.appendChild(projectName);
  filesBar.appendChild(_ibtn('newFile', 'New file', () => _newEntry('new_file')));
  filesBar.appendChild(_ibtn('newFolder', 'New folder', () => _newEntry('new_folder')));
  filesBar.appendChild(_ibtn('refresh', 'Read the folder again', () => _refreshTree()));
  filesBar.appendChild(_ibtn('collapse', 'Collapse folders', () => { for (const [k, v] of _tree) if (k) v.open = false; _renderTree(); _saveDirs(); }));
  filesBar.appendChild(_ibtn('locate', 'Reveal the open file in the tree', () => revealInTree()));
  filesBar.appendChild(_ibtn('sweep', 'Clean up build and test output', () => _cleanUp()));
  const allBtn = _ibtn('eyeOff', '', () => _setShowAll(!_showAll), 'cde-tree-all');
  filesBar.appendChild(allBtn);
  const tree = _el('ul', 'cde-tree');
  tree.setAttribute('role', 'tree');
  tree.setAttribute('aria-label', 'Files');
  tree.addEventListener('keydown', _treeKey);
  tree.addEventListener('contextmenu', (e) => {
    const row = e.target.closest('.cde-row');
    if (!row) return;
    e.preventDefault();
    _sel = row.dataset.path;
    _renderTree();
    _rowMenu(row.dataset.path, row.dataset.type, e.clientX, e.clientY);
  });
  files.appendChild(filesBar);
  files.appendChild(tree);
  const search = _el('div', 'cde-search');
  search.hidden = true;
  const problems = _el('div', 'cde-problems');
  problems.hidden = true;
  // `B2586`: the open file's symbols, following the cursor.
  const outline = _el('div', 'cde-outline');
  outline.hidden = true;
  const outlineFind = _el('input', 'cde-outline-find');
  outlineFind.type = 'search';
  outlineFind.placeholder = 'Filter the outline';
  outlineFind.setAttribute('aria-label', 'Filter the outline');
  outlineFind.addEventListener('input', () => _paintOutline());
  const outlineList = _el('ul', 'cde-outline-list');
  outlineList.setAttribute('role', 'tree');
  outlineList.setAttribute('aria-label', 'Outline');
  outline.append(outlineFind, outlineList);
  // `B2522`: each pane is the panel of its tab.
  for (const [pane, name] of [[files, 'Files'], [outline, 'Outline'], [search, 'Find in files'], [problems, 'Problems']]) {
    pane.setAttribute('role', 'tabpanel');
    pane.setAttribute('aria-label', name);
  }
  side.appendChild(sideTabs);
  side.appendChild(files);
  side.appendChild(outline);
  side.appendChild(search);
  side.appendChild(problems);

  const groups = _el('div', 'cde-groups');
  // The editors over the terminal panel (P3), which `openCode` adds.
  const center = _el('div', 'cde-center');
  center.appendChild(groups);
  main.appendChild(side);
  main.appendChild(center);

  const bar = _el('footer', 'cde-bar');
  const cursor = _el('span', 'cde-bar-item cde-cursor', '');
  const lang = _btn('', () => _pickLanguage(), 'cde-bar-item cde-bar-btn');
  const indent = _btn('', () => _openSettings(), 'cde-bar-item cde-bar-btn');
  const keys = _el('span', 'cde-bar-item cde-keys', '');
  const enc = _el('span', 'cde-bar-item', 'UTF-8');
  // `B2581`: what a status bar is read for at a glance: the branch, the
  // problems, the file's language server, and its line endings.
  const branch = _btn('', () => _sidePane('scm'), 'cde-bar-item cde-bar-btn cde-bar-branch');
  branch.appendChild(_svg('branch', 14));
  branch.appendChild(_el('span', 'cde-bar-branch-name', ''));
  branch.title = 'Source control (Ctrl+Shift+G)';
  branch.hidden = true;
  const problemsBtn = _btn('', () => _sidePane('problems'), 'cde-bar-item cde-bar-btn cde-bar-problems');
  problemsBtn.appendChild(_svg('problems', 14));
  problemsBtn.appendChild(_el('span', 'cde-bar-problems-n', ''));
  problemsBtn.title = 'Problems (Ctrl+Shift+M)';
  problemsBtn.hidden = true;
  const server = _el('span', 'cde-bar-item cde-bar-server', '');
  server.hidden = true;
  const eol = _el('span', 'cde-bar-item cde-bar-eol', '');
  eol.hidden = true;
  const grow = _el('span', 'cde-bar-grow');
  bar.appendChild(_ibtn('menu', 'Show or hide the files', () => _toggleSide(), 'cde-bar-ibtn'));
  const termBtn = _btn('', () => _term && _term.toggle(), 'cde-bar-item cde-bar-btn cde-term-btn');
  termBtn.appendChild(_svg('terminal', 14));
  termBtn.appendChild(_el('span', 'cde-term-count', ''));
  termBtn.title = 'Terminal (Ctrl+`)';
  termBtn.setAttribute('aria-label', 'Show or hide the terminal');
  bar.appendChild(termBtn);
  const agentBtn = _btn('', () => _chat && _chat.toggle(), 'cde-bar-item cde-bar-btn cde-agent-btn');
  agentBtn.appendChild(_svg('agent', 14));
  agentBtn.appendChild(_el('span', '', 'Agent'));
  agentBtn.title = 'Agent (Ctrl+Alt+I)';
  agentBtn.setAttribute('aria-label', 'Show or hide the agent');
  bar.appendChild(agentBtn);
  // `code-ide` P15: work alongside the agent, or watch it and follow it.
  const modeBtn = _btn('', () => _flipMode(), 'cde-bar-item cde-bar-btn cde-mode-btn');
  modeBtn.setAttribute('aria-pressed', 'false');
  bar.appendChild(modeBtn);
  bar.appendChild(branch);
  bar.appendChild(problemsBtn);
  bar.appendChild(cursor);
  bar.appendChild(status);
  bar.appendChild(grow);
  bar.appendChild(keys);
  bar.appendChild(server);
  bar.appendChild(indent);
  bar.appendChild(eol);
  bar.appendChild(enc);
  bar.appendChild(lang);
  bar.appendChild(_ibtn('gear', 'Editor settings', () => _openSettings(), 'cde-bar-ibtn'));
  // The header hides when the window docks, so the page is a press away here too.
  const barPage = _ibtn('page', 'Open Code as its own page', () => _togglePage(), 'cde-bar-ibtn cde-page-toggle');
  bar.appendChild(barPage);

  const layer = _el('div', 'cde-layer');
  layer.hidden = true;

  content.appendChild(header);
  // `B2337`: what a screen reader hears that the page doesn't paint (a Tab completion).
  const said = _el('p', 'a11y-visually-hidden');
  said.setAttribute('aria-live', 'polite');
  content.appendChild(said);
  content.appendChild(main);
  content.appendChild(bar);
  content.appendChild(layer);
  modal.appendChild(content);
  content.addEventListener('keydown', _keys, true);
  return {
    modal, content, header, status, said, file, main, side, sideTabs: { files: filesTab, outline: outlineTab, search: searchTab, scm: scmTab, problems: problemsTab, run: runTab, tests: testsTab, langs: langsTab },
    files, tree, search, problems, outline, outlineFind, outlineList, groups, center, bar, cursor, lang, indent, keys, layer, projectBtn, projectName, backBtn,
    branch, problemsBtn, server, eol,
    termBtn, agentBtn, modeBtn, allBtn, pageBtns: [pageBtn, barPage],
  };
}

function _toggleSide(force) {
  if (!_win) return;
  const hide = force === undefined ? !_win.main.classList.contains('cde-side-off') : !force;
  _win.main.classList.toggle('cde-side-off', hide);
  _win.main.classList.toggle('cde-side-shown', !hide);
  _win.header.querySelector('.cde-side-toggle')?.setAttribute('aria-expanded', String(!hide));
  _win.workspace?.sideChanged(!hide);
}

function _sidePane(which) {
  if (!_win) return;
  _win.files.hidden = which !== 'files';
  _win.search.hidden = which !== 'search';
  _win.problems.hidden = which !== 'problems';
  if (which === 'problems') _renderProblems();
  _win.outline.hidden = which !== 'outline';
  if (which === 'outline') _renderOutline();
  for (const [name, tab] of Object.entries(_win.sideTabs)) {
    tab.classList.toggle('is-on', which === name);
    tab.setAttribute('aria-selected', String(which === name));
    tab.tabIndex = which === name ? 0 : -1;
  }
  if (_scm) { if (which === 'scm') _scm.show(); else _scm.hide(); }
  if (_debug) {
    _debug.node.hidden = which !== 'run';
    const firstTests = which === 'tests' && _debug.testNode.hidden;
    _debug.testNode.hidden = which !== 'tests';
    if (firstTests) _debug.loadTests();
  }
  if (which === 'run' && _try) _try.refresh();
  if (_packs) { if (which === 'langs') _packs.show(); else _packs.hide(); }
  if (which === 'search') {
    _renderSearch();
    _win.search.querySelector('input')?.focus();
  }
  _toggleSide(true);
}

/* ───────────── groups and tabs ───────────── */

function _makeGroup() {
  const el = _el('section', 'cde-group');
  const tabs = _el('div', 'cde-tabs');
  tabs.setAttribute('role', 'tablist');
  tabs.setAttribute('aria-label', 'Open files');
  // `B2522`: Left and Right move along the open files; Home and End to the ends.
  tabs.addEventListener('keydown', (e) => {
    const list = [...tabs.querySelectorAll('[role="tab"]')];
    const at = list.indexOf(document.activeElement);
    if (at === -1) return;
    let to = null;
    if (e.key === 'ArrowRight') to = (at + 1) % list.length;
    else if (e.key === 'ArrowLeft') to = (at - 1 + list.length) % list.length;
    else if (e.key === 'Home') to = 0;
    else if (e.key === 'End') to = list.length - 1;
    else if (e.key === 'Delete') { e.preventDefault(); list[at].parentElement.querySelector('.cde-tab-x')?.click(); return; }
    if (to === null) return;
    e.preventDefault();
    list[to].click();
    // The strip was redrawn by the click: focus the tab now in that place.
    tabs.querySelectorAll('[role="tab"]')[to]?.focus();
  });
  const host = _el('div', 'cde-host');
  const other = _el('div', 'cde-other');
  other.hidden = true;
  host.appendChild(other);
  // `B2577`: where the file sits and where the cursor is in it.
  const crumbs = _el('nav', 'cde-crumbs');
  crumbs.setAttribute('aria-label', 'Breadcrumbs');
  crumbs.hidden = true;
  el.appendChild(tabs);
  el.appendChild(crumbs);
  el.appendChild(host);
  const g = { el, tabs, crumbs, crumbKey: '', host, other, view: null, paths: [], active: '', peek: '', reuse: null };
  el.addEventListener('focusin', () => { _focus = _groups.indexOf(g); _syncBar(); });
  el.addEventListener('pointerdown', () => { _focus = _groups.indexOf(g); });
  return g;
}

function _ensureGroups(n) {
  while (_groups.length < n) {
    const g = _makeGroup();
    _groups.push(g);
    _win.groups.appendChild(g.el);
  }
  _win.groups.classList.toggle('cde-split', _groups.length > 1);
}

function _split() {
  if (!_win || _phone()) return;
  if (_groups.length > 1) { _join(_focus); return; }
  const from = _groups[0];
  // `B2529`: a side with nothing in it is only a welcome page beside a
  // welcome page, and a way into a split that is hard to get out of.
  if (!from.active) { _status('Open a file first: the split shows it on both sides.', 'warn'); return; }
  _ensureGroups(2);
  _show(1, from.active);
}

/**
 * `B2529`: back to one editor. Every file open on either side stays open,
 * and the file shown is the one on the side `keep` (0 or 1), so closing a
 * side or joining from it leaves on screen what was being worked on.
 */
function _join(keep = 0) {
  if (!_win || _groups.length < 2) return;
  const [a, b] = _groups;
  const wanted = (keep === 1 ? b.active : a.active) || a.active || b.active;
  _leave(a);
  _leave(b);
  for (const p of b.paths) if (!a.paths.includes(p)) a.paths.push(p);
  for (const doc of _docs.values()) {
    if (!doc.ed[1]) continue;
    // Built with the second group's compartments, so not kept: the first
    // group makes its own from the same text.
    if (!doc.ed[0]) doc.initial = doc.ed[1].state.doc;
    doc.ed[1] = null;
  }
  if (b.view) b.view.destroy();
  b.el.remove();
  _groups = [a];
  _focus = 0;
  _win.groups.classList.remove('cde-split');
  if (wanted && wanted !== a.active) _show(0, wanted);
  else _renderTabs(a);
  _syncBar();
  _syncTitle();
  _saveTabs();
  _syncShown();
}

/** Store what a group shows before it shows something else. */
function _leave(g) {
  const doc = _docs.get(g.active);
  const gi = _groups.indexOf(g);
  if (doc && g.view && doc.ed[gi] && doc.kind === 'text') doc.ed[gi].state = g.view.state;
}

function _docLabel(doc) {
  if (doc.kind === 'timeline') return `Timeline of ${_base(doc.of)}`;
  if (doc.kind === 'refactor') return `Preview: ${doc.label}`;
  if (doc.kind === 'attempts') return 'Attempts';
  return doc.preview ? `Preview ${_base(doc.of)}` : _base(doc.path);
}

/** `B2443`: the Save button shows whether the file has changes not on disk. */
function _paintSave(btn, doc) {
  const dirty = _dirty(doc);
  btn.classList.toggle('is-dirty', dirty);
  const label = dirty ? `Save ${_base(doc.path)} (Ctrl+S)` : `${_base(doc.path)} is saved`;
  btn.title = label;
  btn.setAttribute('aria-label', label);
}

function _renderTabs(g) {
  // `B2522`: the strip is redrawn on every presence poll; whatever had focus
  // in it keeps it.
  const had = g.tabs.contains(document.activeElement) ? document.activeElement.dataset.focus || '' : '';
  _drawTabs(g);
  if (had) {
    const again = [...g.tabs.querySelectorAll('[data-focus]')].find((b) => b.dataset.focus === had);
    if (again) again.focus();
  }
  _paintCrumbs(g);
}

/* ───────────── `B2577`: breadcrumbs ───────────── */

/**
 * Over each editor: the file's folders (a press shows one in the files) and
 * the symbols around the cursor (a press goes to it). Drawn again only when
 * the file or the chain of symbols changes, not on every move of the cursor.
 */
function _paintCrumbs(g) {
  if (!g || !g.crumbs) return;
  const doc = _docs.get(g.active);
  if (!doc || _pseudo(g.active)) { g.crumbs.hidden = true; g.crumbKey = ''; return; }
  const view = doc.kind === 'text' && g.view && !g.view.dom.hidden ? g.view : null;
  const syms = view ? FL.symbolChain(_cm, view.state, view.state.selection.main.head) : [];
  const key = `${doc.path}\n${syms.map((x) => `${x.kind}:${x.name}:${x.from}`).join('\n')}`;
  g.crumbs.hidden = false;
  if (key === g.crumbKey) return;
  g.crumbKey = key;
  g.crumbs.textContent = '';
  const list = _el('ol', 'cde-crumbs-list');
  const sep = () => {
    const c = _svg('chev', 12);
    c.classList.add('cde-crumb-sep');
    c.setAttribute('aria-hidden', 'true');
    return c;
  };
  const parts = FL.pathCrumbs(doc.path);
  parts.forEach((c, i) => {
    const last = i === parts.length - 1;
    const li = _el('li', last ? 'cde-crumb cde-crumb-file' : 'cde-crumb');
    if (i) li.appendChild(sep());
    const b = _btn('', () => { _sidePane('files'); revealInTree(c.path); }, 'cde-crumb-btn');
    if (last) b.appendChild(_fileIcon(c.path, 14));
    b.appendChild(_el('span', 'cde-crumb-name', c.name));
    b.title = `Show ${c.path} in the files`;
    li.appendChild(b);
    list.appendChild(li);
  });
  for (const x of syms) {
    const li = _el('li', `cde-crumb cde-crumb-sym cde-crumb-${x.kind}`);
    li.appendChild(sep());
    const b = _btn('', () => {
      if (!g.view) return;
      g.view.dispatch({ selection: { anchor: x.from }, effects: _cm.view.EditorView.scrollIntoView(x.from, { y: 'center' }) });
      g.view.focus();
    }, 'cde-crumb-btn');
    b.appendChild(_el('span', 'cde-crumb-name', x.name));
    b.title = `Go to the ${x.kind} ${x.name}`;
    li.appendChild(b);
    list.appendChild(li);
  }
  g.crumbs.appendChild(list);
}

function _drawTabs(g) {
  g.tabs.textContent = '';
  const gi = _groups.indexOf(g);
  for (const path of g.paths) {
    const doc = _docs.get(path);
    if (!doc) continue;
    const tab = _el('div', 'cde-tab');
    // `B2522`: the name is the tab (it is what takes focus); the box around it is not.
    tab.setAttribute('role', 'presentation');
    tab.classList.toggle('is-on', path === g.active);
    tab.classList.toggle('is-dirty', _dirty(doc));
    tab.classList.toggle('is-gone', !!doc.gone);
    tab.title = doc.kind === 'timeline' ? `Timeline of ${doc.of}` : doc.kind === 'refactor' ? `Preview: ${doc.label}`
      : doc.kind === 'design' ? `Design of ${doc.of}` : doc.preview ? `Preview of ${doc.of}` : path;
    // `B2331`: an agent is writing this file now.
    const writer = _presence && !doc.pseudo ? _presence.writer(path) : '';
    tab.classList.toggle('is-agent', !!writer);
    if (writer) tab.title = `${path}: ${writer} is changing it`;
    const name = _el('button', 'cde-tab-name');
    name.type = 'button';
    // `B2576`: the file's kind at a glance, as in the tree.
    if (!_pseudo(path)) name.appendChild(_fileIcon(path, 14));
    else name.appendChild(_svg(doc.kind === 'timeline' ? 'history' : doc.kind === 'refactor' || doc.kind === 'attempts' ? 'review' : doc.kind === 'design' ? 'design' : 'preview', 14));
    name.appendChild(_el('span', 'cde-tab-label', _docLabel(doc)));
    // `B2579`: the side's preview tab, which the next file opened from the tree replaces.
    const peek = g.peek === path;
    tab.classList.toggle('is-peek', peek);
    if (peek) name.addEventListener('dblclick', () => _pin(path));
    name.setAttribute('role', 'tab');
    name.setAttribute('aria-selected', String(path === g.active));
    name.tabIndex = path === g.active ? 0 : -1;
    name.dataset.focus = `tab:${path}`;
    // What the dot, the strike-through and the badge show, in words.
    const state = [peek ? 'preview' : '', _dirty(doc) ? 'unsaved' : '', doc.gone ? 'deleted' : '', writer ? `${writer} is changing it` : ''].filter(Boolean);
    name.setAttribute('aria-label', [_docLabel(doc), ...state].join(', '));
    name.addEventListener('click', () => _show(gi, path));
    name.addEventListener('auxclick', (e) => { if (e.button === 1) { e.preventDefault(); _closeTab(gi, path); } });
    const x = _el('button', 'cde-tab-x');
    x.type = 'button';
    x.setAttribute('aria-label', `Close ${_docLabel(doc)}`);
    x.title = _dirty(doc) ? 'Unsaved changes. Close' : 'Close';
    x.appendChild(_svg('x', 12));
    x.dataset.focus = `x:${path}`;
    x.addEventListener('click', (e) => { e.stopPropagation(); _closeTab(gi, path); });
    tab.appendChild(name);
    if (writer) {
      const badge = _el('span', 'cde-tab-agent', writer);
      badge.setAttribute('aria-label', `${writer} is changing this file`);
      tab.appendChild(badge);
    }
    // `B2333`: who else is in this file now.
    const others = LV.peerNames((doc.peers || []).filter((p) => p.kind === 'person'));
    if (others.length) {
      const here = _el('span', 'cde-tab-peers', String(others.length));
      here.title = `Also editing: ${others.join(', ')}`;
      here.setAttribute('aria-label', here.title);
      tab.appendChild(here);
    }
    // `B2334`: changes an agent made here that wait for Accept or Deny.
    // `B2527`: it reads as the lines it takes out and puts in (`-23 / +459`),
    // as the tree does, not as a count like an unread badge.
    const waiting = doc.kind === 'text' && _pending.files.has(path) ? _pendingCount(doc) : 0;
    if (waiting) {
      const lines = _lineCounts(path);
      const pend = _el('span', 'cde-tab-pending', lines ? PD.countLabel(lines) : String(waiting));
      pend.title = `${waiting} change${waiting === 1 ? '' : 's'} to accept or deny`
        + (lines ? `: ${lines.removed} line${lines.removed === 1 ? '' : 's'} removed, ${lines.added} added` : '');
      pend.setAttribute('aria-label', pend.title);
      tab.appendChild(pend);
    }
    tab.appendChild(x);
    g.tabs.appendChild(tab);
  }
  // `B2443`: Save, beside the tabs, says whether the file on screen is saved.
  const act = _docs.get(g.active);
  if (act && act.kind === 'text') {
    const sv = _ibtn('save', 'Save (Ctrl+S)', () => { const d = _docs.get(g.active); if (d) _save(d); }, 'cde-tab-act cde-tab-save');
    sv.dataset.focus = 'save';
    _paintSave(sv, act);
    g.tabs.appendChild(sv);
  }
  if (_docs.get(g.active)?.kind === 'text' && _ext(g.active) === 'md') {
    const pv = _ibtn('preview', 'Preview Markdown', () => _preview(g.active), 'cde-tab-act');
    g.tabs.appendChild(pv);
  }
  if (_docs.get(g.active)?.kind === 'text' && DM.designable(g.active)) {
    const dz = _ibtn('design', 'Design: draw this page beside the code', () => _design(g.active), 'cde-tab-act');
    dz.dataset.focus = 'design';
    g.tabs.appendChild(dz);
  }
  if (!_phone()) {
    if (_groups.length > 1) {
      // `B2529`: each side says how to be rid of it, on its own strip, and
      // the label names the side so the two buttons read apart.
      const side = gi === 0 ? 'left' : 'right';
      const cl = _ibtn('x', `Close the ${side} side (its files move to the other side)`, () => _join(gi === 0 ? 1 : 0), 'cde-tab-act cde-group-close');
      cl.dataset.focus = 'close-side';
      g.tabs.appendChild(cl);
    } else {
      const sp = _ibtn('split', 'Split the editor (Ctrl+\\)', () => _split(), 'cde-tab-act');
      sp.dataset.focus = 'split';
      g.tabs.appendChild(sp);
    }
  }
  if (!g.paths.length) _emptyPane(g);
}

/** `B2529`: what an editor with no file shows. Alone, the welcome page; as
 *  one side of a split, a line that says so and the way to close the side. */
function _emptyPane(g) {
  if (_groups.length < 2) { _emptyHost(g); return; }
  if (g.view) g.view.dom.hidden = true;
  g.other.hidden = false;
  g.other.textContent = '';
  const gi = _groups.indexOf(g);
  const box = _el('div', 'cde-empty cde-side-empty');
  box.appendChild(_el('p', 'cde-empty-t', 'Nothing open on this side.'));
  box.appendChild(_btn('Close this side', () => _join(gi === 0 ? 1 : 0), 'cde-btn-primary'));
  g.other.appendChild(box);
}

/**
 * The welcome page (`B2337`): what shows where no file is open. Recent
 * projects, the ways in (open a folder, a file, a new file, every command),
 * the keys that matter most and where the editor's settings are.
 */
function _emptyHost(g) {
  if (g.view) g.view.dom.hidden = true;
  g.other.hidden = false;
  g.other.textContent = '';
  const box = _el('div', 'cde-empty cde-welcome');
  box.setAttribute('role', 'region');
  box.setAttribute('aria-label', 'Welcome');
  box.appendChild(_el('p', 'cde-empty-t', _project ? `${_base(_project)}: no file open.` : 'Open a project to start.'));
  if (!_project) {
    box.appendChild(_el('p', 'cde-empty-s', 'A project is a folder in your workstation home. The terminal, the agent and this editor all see the same files.'));
  }
  const start = _el('div', 'cde-welcome-acts');
  start.appendChild(_btn(_project ? 'Open another folder…' : 'Open folder…', () => _pickProject(), _project ? '' : 'cde-btn-primary'));
  // `B2545`: a project in from an archive, and back out as one.
  start.appendChild(_btn('Import .zip or tarball…', () => _importArchive()));
  // `code-ide` P34: a project from a language's own generator.
  start.appendChild(_btn('New project…', () => _newProject()));
  if (_project) {
    start.appendChild(_btn('Open file…', () => _quickOpen(), 'cde-btn-primary'));
    start.appendChild(_btn('New file…', () => _newEntry('new_file')));
    start.appendChild(_btn('Export project…', () => _exportArchive()));
  }
  start.appendChild(_btn('Every command', () => _palette('>')));
  box.appendChild(start);
  const recent = (_settings.recent_projects || []).filter((p) => p !== _project && !_isHolder(p)).slice(0, 8);
  if (recent.length) box.appendChild(_projectList('Recent projects', recent));
  // `code-ide` P18: with no project and nothing recent, the middle of the page
  // was one line and a button; it lists the folders the workstation already
  // holds, so the first project is a press away.
  // `B2564`: the projects shared with the person, and their own they shared.
  if (!_project) {
    const shared = _el('div', 'cde-welcome-found');
    box.appendChild(shared);
    _readProjects().then(() => {
      const paths = _sharedProjects.map((s) => s.path).filter((p) => !recent.includes(p));
      if (paths.length && shared.isConnected) shared.replaceWith(_projectList('Shared projects', paths, _sharedNames()));
    }).catch(() => { /* the folders below still open */ });
  }
  if (!_project && recent.length < 8) {
    const slot = _el('div', 'cde-welcome-found');
    box.appendChild(slot);
    _readProjects().then((projects) => {
      const have = new Set(recent);
      const more = projects.map((p) => p.path).filter((p) => p && !have.has(p)).slice(0, 8 - recent.length);
      if (more.length && slot.isConnected) slot.replaceWith(_projectList('In your workstation', more));
    }).catch(() => { /* the button above still opens any folder */ });
  }
  if (_project) {
    const keys = _el('ul', 'cde-empty-keys');
    for (const [k, what] of [['Ctrl+P', 'Open a file by name'], ['Ctrl+Shift+P', 'Every command'],
      ['Ctrl+Shift+F', 'Find in files'], ['Ctrl+K', 'Edit the selection with the model'],
      ['Ctrl+Alt+I', 'Show or hide the agent'], ['Ctrl+\\', 'Split the editor or join it']]) {
      const li = _el('li');
      li.appendChild(_el('kbd', '', k));
      li.appendChild(_el('span', '', what));
      keys.appendChild(li);
    }
    box.appendChild(keys);
  }
  const keymap = { default: 'Standard', vscode: 'VS Code', vim: 'Vim', emacs: 'Emacs' }[_settings.keymap] || 'Standard';
  box.appendChild(_btn(`Editor settings (keys: ${keymap})`, () => _openSettings(), 'cde-welcome-set'));
  g.other.appendChild(box);
}

/* `code-ide` P19 (`B2433`). The owner, 2026-12-05: "Pantheon's system routing
   was displayed instead of just the project". Handed the folder that holds
   the person's projects (their projects folder, or the home), the window
   opened it and showed every project and Pantheon's own folders in it. The
   home and the projects folders hold projects and are never one: given one,
   the window opens the project the file named is in, or nothing. */

let _holders = null;   // the home and the projects folders, from the server

async function _holdersNow() {
  if (_holders) return _holders;
  try {
    await _readProjects();
  } catch (_) {
    return [];
  }
  return _holders;
}

function _isHolder(path) {
  return !!_holders && _holders.includes(String(path || '').replace(/\/+$/, ''));
}

/** The project to open for `project`, given a file `path` in it (absolute, or
 *  from `project`): `project` itself, or for a holder the folder in it that
 *  the file is in, or '' when there is none. */
async function _realProject(project, path = '') {
  if (!project) return '';
  await _holdersNow();
  if (!_isHolder(project)) return project;
  const base = String(project).replace(/\/+$/, '');
  let file = String(path || '');
  if (file && !file.startsWith('/')) file = `${base}/${file.replace(/^\.\//, '')}`;
  if (file.startsWith(`${base}/`)) {
    const first = file.slice(base.length + 1).split('/')[0];
    if (first && !first.startsWith('.')) return `${base}/${first}`;
  }
  _status('That folder holds your projects. Pick one of them to open.', 'warn');
  return '';
}

/** A welcome page list of projects to open, under its heading. */
function _projectList(heading, paths, names = null) {
  const wrap = _el('div', 'cde-welcome-list');
  wrap.appendChild(_el('p', 'cde-welcome-h', heading));
  const ul = _el('ul', 'cde-welcome-recent');
  for (const p of paths) {
    const li = _el('li');
    const b = _btn('', () => _setProject(p), 'cde-welcome-proj');
    const name = (names && names.get(p)) || _base(p);   // `B2564`: a shared project by its own name
    b.appendChild(_el('span', 'cde-welcome-name', name));
    b.appendChild(_el('span', 'cde-welcome-path', p));
    b.setAttribute('aria-label', `Open ${name}, ${p}`);
    li.appendChild(b);
    ul.appendChild(li);
  }
  wrap.appendChild(ul);
  return wrap;
}

function _textState(doc) {
  for (let i = 0; i < _groups.length; i += 1) {
    const g = _groups[i];
    if (g.active === doc.path && g.view && doc.ed[i]) return g.view.state;
  }
  for (const e of doc.ed) if (e) return e.state;
  return null;
}

function _dirty(doc) {
  if (doc.kind !== 'text') return false;
  // `B2333`, `B2443`: typed here or by someone else in the file, and not on disk yet.
  if (doc.live && doc.live.isLive()) return doc.live.unsaved();
  const st = _textState(doc);
  return !!(st && doc.saved && !st.doc.eq(doc.saved));
}

function _anyDirty() {
  for (const d of _docs.values()) if (_dirty(d)) return true;
  return false;
}

function _onBeforeUnload(e) {
  if (_anyDirty()) { e.preventDefault(); e.returnValue = ''; }
}

/** The state of `doc` for group `gi`, made the first time it is shown there. */
function _edFor(doc, gi) {
  if (doc.ed[gi]) return doc.ed[gi];
  const g = _groups[gi];
  const source = doc.ed.find((x) => x);
  const text = source ? source.state.doc : doc.initial;
  const lang = doc.langOverride || E.languageFor(_cm, doc.path);
  // `B2337`: measured once, so a large file is built without the extras it can't afford.
  const sized = typeof text === 'string' ? _cm.state.Text.of(text.split(/\r\n|\r|\n/)) : text;
  if (E.isLarge(sized) && !doc.saidLarge) {
    doc.saidLarge = true;
    _status(`${_base(doc.path)} is large, so the minimap, sticky scroll, wrapping and bracket matching are off for it`, 'warn');
  }
  const built = E.buildExtensions(_cm, _settings, lang.extension, {
    doc: sized,
    label: `${_readsOnly() ? 'Reading' : 'Editing'} ${doc.path}`,
    onChange: (u) => _changed(doc, gi, u),
    onSave: () => _save(doc),
    onBlur: () => { if (_settings.autosave === 'focus' && _dirty(doc)) _save(doc); },
    extra: [
      ...(_lspFor(doc.path) ? LS.lspExtensions(_cm, _lspBridge(doc)) : []),
      // `code-ide` P39: inlay hints, reference counts, semantic colours, the fix lightbulb.
      ...(_lspFor(doc.path) ? SM.smartsExtensions(_cm, _lspBridge(doc)) : []),
      // `B2565`: a viewer of a shared project reads it as the others type.
      ...(_readsOnly() ? [_cm.state.EditorState.readOnly.of(true)] : []),
      // `code-ide` P13: the others in the file, and where this person is.
      LV.peersField(_cm).field,
      LV.peersField(_cm).proposalField,
      _cm.view.EditorView.updateListener.of((u) => {
        if (u.selectionSet && doc.live) { const r = u.state.selection.main; doc.live.select(r.anchor, r.head); }
        // `code-ide` P32: a Design tab of this file follows its text and its cursor.
        if ((u.docChanged || u.selectionSet) && _docs.has(`design:${doc.path}`)) _designFollow(doc.path, u);
      }),
      // `code-ide` P14: the agent's pending hunks, inline, and the person's own lines.
      PD.kit(_cm).comp.of(_pendingExt(doc)),
      PD.kit(_cm).mineField,
      _cm.view.EditorView.updateListener.of((u) => _pendingUpdate(doc, gi, u)),
      // `code-ide` P15: Ctrl+K edits the picked lines with the model.
      _cm.state.Prec.high(_cm.view.keymap.of([{ key: 'Mod-k', run: (view) => { _inlineAt(doc, view); return true; } }])),
      // `code-ide` P16: Tab completions from the person's own model.
      CC.completeExtension(_cm, {
        enabled: () => _completeOn(),
        delay: () => _settings.complete_delay,
        ask: (ctx, signal) => _completeAsk(doc, ctx, signal),
        announce: (text) => _announce(`Suggestion: ${text.split('\n')[0].slice(0, 80)}. Tab puts it in.`),
        // `code-ide` P31: next-edit jumps. The editor's own guess needs no model.
        nextEnabled: () => !!(_project && _settings.tab_complete),
        askNext: (ctx, signal) => _nextAsk(doc, ctx, signal),
        announceJump: (line, text) => _announce(`Next edit on line ${line}: ${text.split('\n')[0].slice(0, 60)}. Tab goes there.`),
      }),
      // `code-ide` P7: the breakpoint gutter and the paused line.
      ...E.debugExtensions(_cm, {
        toggle: (line) => _debug && _debug.toggleBreakpoint(doc.path, line),
        edit: (line) => _debug && _debug.editBreakpoint(doc.path, line),
      }),
    ],
  }, g.reuse);
  g.reuse = { slots: built.slots, lang: built.lang };
  let state = _cm.state.EditorState.create({ doc: sized, extensions: built.extensions });
  if (doc.base !== undefined) state = state.update({ effects: E.gitField(_cm).setBase.of(doc.base) }).state;
  const dbg = E.debugField(_cm);
  state = state.update({ effects: [
    dbg.setBreakpoints.of(_debug ? _debug.breakpointsFor(doc.path) : []),
    dbg.setStop.of(_stopAt && _stopAt.path === doc.path ? _stopAt.line : null),
  ] }).state;
  if (doc.ed.every((x) => !x)) {
    const mine = PD.mineRanges(state.doc.toString(), _pending.mine, doc.path);
    if (mine.length) state = state.update({ effects: PD.kit(_cm).setMine.of(mine) }).state;
  }
  doc.ed[gi] = { state, settingsGen: _settingsGen };
  return doc.ed[gi];
}

function _changed(doc, gi, u) {
  const synced = u.transactions.some((tr) => tr.annotation(_sync));
  if (!synced) {
    if (doc.live) doc.live.local(u.changes);   // `B2333`: to everyone else in the file
    // The same file in the other group follows; a change that is not the
    // person's typing (Ctrl+K's, `B2335`) stays pending there too.
    const ann = [_sync.of(true)];
    if (u.transactions.some((tr) => tr.annotation(PD.kit(_cm).notTyped))) ann.push(PD.kit(_cm).notTyped.of(true));
    for (let h = 0; h < _groups.length; h += 1) {
      if (h === gi || !doc.ed[h]) continue;
      const g = _groups[h];
      if (g.active === doc.path && g.view) g.view.dispatch({ changes: u.changes, annotations: ann });
      else doc.ed[h].state = doc.ed[h].state.update({ changes: u.changes, annotations: ann }).state;
    }
    clearTimeout(doc.previewTimer);
    doc.previewTimer = setTimeout(() => _refreshPreviews(doc.path), 300);
    // Breakpoints move with the lines they are on; the project's list follows.
    clearTimeout(doc.bpTimer);
    doc.bpTimer = setTimeout(() => {
      const ed = _groups[gi] && _groups[gi].view && _groups[gi].active === doc.path ? _groups[gi].view.state : null;
      if (ed && _debug) _debug.linesMoved(doc.path, E.breakpointsIn(_cm, ed));
    }, 800);
    if (_settings.autosave === 'delay') {
      clearTimeout(_autosave);
      _autosave = setTimeout(() => { if (_dirty(doc)) _save(doc); }, 1000);
    }
    // `B2579`: typing in a preview tab keeps it.
    if (u.transactions.some((tr) => tr.isUserEvent('input') || tr.isUserEvent('delete') || tr.isUserEvent('move'))) _pin(doc.path);
  }
  // A real remote change updates the editor without choosing its address.
  // Synced user edits in another split are still ordinary user actions.
  const remote = u.transactions.length > 0 && u.transactions.every((tr) => tr.annotation(_cm.state.Transaction.remote));
  _paintDirty(doc, { statusOnly: remote });
}

// Save and collaborative status can finish after a new file was requested.
// Status follows only a settled address; selection and edits follow normally.
function _paintDirty(doc, { statusOnly = false } = {}) {
  for (const g of _groups) {
    if (!g.paths.includes(doc.path)) continue;
    const i = g.paths.indexOf(doc.path);
    const tab = g.tabs.children[i];
    if (tab) tab.classList.toggle('is-dirty', _dirty(doc));
    const x = tab ? tab.querySelector('.cde-tab-x') : null;
    if (x) x.title = _dirty(doc) ? 'Unsaved changes. Close' : 'Close';
    const sv = g.active === doc.path ? g.tabs.querySelector('.cde-tab-save') : null;
    if (sv) _paintSave(sv, doc);
  }
  _syncTitle({ statusOnly });
}

function _show(gi, path) {
  _ensureGroups(gi + 1);
  const g = _groups[gi];
  const doc = _docs.get(path);
  if (!doc) return;
  // `B2606`: what the group shows is stored first even when it is this file.
  // Shown again (hot exit reopening the files it kept, a link to the open
  // file), the view was set back to the state stored when the file was first
  // shown, and everything typed or merged in since left the screen: the Code
  // page's browser test watched restored text vanish 40 ms after it came back.
  _leave(g);
  if (!g.paths.includes(path)) g.paths.push(path);
  g.active = path;
  _focus = gi;
  if (doc.kind === 'text') {
    const ed = _edFor(doc, gi);
    if (!g.view) {
      g.view = new _cm.view.EditorView({ state: ed.state, parent: g.host });
      _vimSave();
    } else if (g.view.state !== ed.state) {
      g.view.setState(ed.state);
    }
    if (ed.settingsGen !== _settingsGen) {
      g.view.dispatch({ effects: E.settingsEffects(_cm, g.reuse.slots, _settings, g.view.state.doc) });
      ed.settingsGen = _settingsGen;
    }
    g.view.dom.hidden = false;
    g.other.hidden = true;
  } else {
    if (g.view) g.view.dom.hidden = true;
    g.other.hidden = false;
    g.other.textContent = '';
    g.other.appendChild(_otherView(doc));
  }
  _renderTabs(g);
  _syncBar();
  _syncTitle();
  _saveTabs();
  _syncShown();
}

/**
 * `B2539`: only a file on screen keeps a pull waiting on the server; one in a
 * tab behind asks briefly every few seconds. A browser holds six connections
 * to a server, and with a waiting pull for every open tab (twelve came back
 * with a project) the read of the next file opened waited for one to end.
 */
function _syncShown() {
  const on = new Set(_groups.map((g) => g.active).filter(Boolean));
  for (const doc of _docs.values()) if (doc.live) doc.live.setShown(on.has(doc.path));
}

function _otherView(doc) {
  const box = _el('div', 'cde-other-in');
  if (doc.kind === 'image') {
    const img = _el('img', 'cde-image');
    img.alt = _base(doc.path);
    img.src = doc.blob;
    box.appendChild(img);
    box.appendChild(_el('p', 'cde-other-s', `${doc.path} · ${doc.size.toLocaleString()} bytes`));
  } else if (doc.kind === 'pdf') {
    const frame = _el('iframe', 'cde-pdf');
    frame.title = doc.path;
    frame.src = doc.blob;
    box.appendChild(frame);
  } else if (doc.kind === 'preview') {
    box.classList.add('cde-md');
    _paintPreview(doc, box);
  } else if (doc.kind === 'design') {
    box.classList.add('cde-design-tab');
    box.appendChild(_designerOf(doc).node);
  } else if (doc.kind === 'timeline') {
    box.classList.add('cde-timeline-tab');
    _paintTimeline(doc, box);
  } else if (doc.kind === 'refactor') {
    box.classList.add('cde-refactor-tab');
    _paintRefactor(doc, box);
  } else if (doc.kind === 'attempts') {
    box.classList.add('cde-att-tab');
    const v = _attemptsView();
    box.appendChild(v.node);
    v.load();
  } else {
    box.appendChild(_el('p', 'cde-empty-t', doc.kind === 'large'
      ? `${_base(doc.path)} is too large for the editor.` : `${_base(doc.path)} is not text.`));
    box.appendChild(_el('p', 'cde-empty-s', doc.kind === 'large'
      ? `It is ${doc.size.toLocaleString()} bytes; the editor opens files up to 5,000,000. The terminal can read it.`
      : `It is ${doc.size.toLocaleString()} bytes of something other than UTF-8 text.`));
  }
  return box;
}

async function _paintPreview(doc, box) {
  const source = _docs.get(doc.of);
  const st = source && _textState(source);
  const text = st ? st.doc.toString() : '';
  try {
    const md = await import('./markdown.js');
    const render = md.default && md.default.mdToHtml ? md.default.mdToHtml : md.mdToHtml;
    box.innerHTML = render(text);   // the app's own renderer, which every chat message uses
  } catch (_) {
    box.textContent = text;
  }
}

function _preview(path) {
  const key = `preview:${path}`;
  if (!_docs.has(key)) _docs.set(key, { path: key, of: path, kind: 'preview', preview: true, pseudo: true, ed: [], size: 0 });
  const gi = _phone() ? 0 : 1;
  if (!_phone()) _ensureGroups(2);
  _show(gi, key);
}

/* ───────────── `code-ide` P32: the Design tab ───────────── */

/** The view of a page's design, beside its code (the code on the left). */
function _design(path) {
  if (!DM.designable(path)) return;
  const key = `design:${path}`;
  if (!_docs.has(key)) _docs.set(key, { path: key, of: path, kind: 'design', design: true, pseudo: true, ed: [], size: 0 });
  if (_phone()) { _show(0, key); return; }
  _ensureGroups(2);
  if (_groups[0].active !== path) _show(0, path);
  _show(1, key);
}

/** The editor view of `path` on screen, the one the designer changes. */
function _sourceView(path) {
  for (const g of _groups) if (g.active === path && g.view && !g.view.dom.hidden) return g.view;
  return null;
}

/** One designer per Design tab, kept while the tab is open. */
function _designerOf(doc) {
  if (!doc.designer) {
    const source = _docs.get(doc.of);
    // `code-ide` P36: a WinForms Form.Designer.cs has a designer of its own.
    const make = DM.kindOf(doc.of) === 'winforms' ? winformsView : designView;
    doc.designer = make({
      cm: _cm, path: doc.of, project: _project,
      source: () => _sourceView(doc.of),
      api: (p, o) => _api(p, o),
      ask: (view) => { if (source) _inlineAt(source, view); },
      files: () => _fileList(),
      ui: { el: _el, btn: (t, f, c) => _btn(t, f, c), ibtn: (i, l, f, c) => _ibtn(i, l, f, c) },
      announce: _announce,
      // `code-ide` P35: a XAML file's app, run in the terminal.
      run: (cmd) => (_term ? _term.run(cmd) : false),
    });
  }
  return doc.designer;
}

/** The source changed or its cursor moved: the designs of it follow. */
function _designFollow(path, u) {
  const d = _docs.get(`design:${path}`);
  if (!d || !d.designer) return;
  if (u.docChanged) d.designer.update();
  if (u.selectionSet && !u.transactions.some((tr) => tr.isUserEvent('select.design'))) d.designer.follow(u.state);
}

function _refreshPreviews(path) {
  for (const g of _groups) {
    const doc = _docs.get(g.active);
    if (doc && doc.preview && doc.of === path) {
      g.other.textContent = '';
      g.other.appendChild(_otherView(doc));
    }
  }
}

async function _closeTab(gi, path) {
  const g = _groups[gi];
  const doc = _docs.get(path);
  if (!g || !doc) return;
  const elsewhere = _groups.some((o, i) => i !== gi && o.paths.includes(path));
  if (!elsewhere && _dirty(doc)) {
    const got = await _dialog({
      title: `Save ${_base(path)}?`,
      text: 'It has changes that are not saved.',
      buttons: [{ id: 'save', label: 'Save', primary: true }, { id: 'drop', label: 'Don’t save', danger: true }, { id: 'cancel', label: 'Cancel' }],
    });
    if (!got || got.button === 'cancel') return;
    if (got.button === 'save' && !(await _save(doc))) return;
    if (got.button === 'drop') doc.discard = true;   // `B2443`: the file stays as it is on disk
  }
  const i = g.paths.indexOf(path);
  g.paths.splice(i, 1);
  doc.ed[gi] = null;
  if (g.active === path) {
    g.active = '';
    const next = g.paths[Math.min(i, g.paths.length - 1)];
    if (next) _show(gi, next);
    else if (_groups.length < 2) _renderTabs(g);
  } else {
    _renderTabs(g);
  }
  // `B2529`: the last file closed on one side of a split closes that side,
  // rather than leaving a welcome page beside the other.
  let left = g;
  if (!g.paths.length && _groups.length > 1) {
    _join(gi === 0 ? 1 : 0);
    left = _groups[0];
  }
  if (!_groups.some((o) => o.paths.includes(path))) _dropDoc(path);
  _syncBar();
  _syncTitle();
  _saveTabs();
  _syncShown();
  // `B2522`: closing from the strip leaves focus on the next tab, or the
  // editor, never nowhere.
  if (!document.activeElement || document.activeElement === document.body) {
    const tab = left.tabs.querySelector('[role="tab"][aria-selected="true"]');
    if (tab) tab.focus();
    else if (left.view) left.view.focus();
  }
}

function _dropDoc(path) {
  const doc = _docs.get(path);
  if (!doc) return;
  if (doc.blob) URL.revokeObjectURL(doc.blob);
  if (doc.mv) { doc.mv.destroy(); doc.mv = null; }   // `B2582`: a timeline's comparison
  if (doc.designer) { doc.designer.dispose(); doc.designer = null; }   // `code-ide` P32
  for (const mv of doc.mvs || []) mv.destroy();      // `B2588`: a refactor preview's
  if (doc.mvs) doc.mvs = [];
  if (doc.baseTimer) { clearTimeout(doc.baseTimer); doc.baseTimer = 0; _postBase(doc); }
  // `B2333`: what's typed goes first. `B2443`: unless they said Don't save, or
  // autosave is off and they didn't save it.
  if (doc.live) { doc.live.leave({ save: !doc.discard && _settings.autosave !== 'off' }); doc.live = null; }
  // The server's copy goes back to the file on disk (the agent may still ask).
  if (doc.kind === 'text' && _project && _lspFor(path)) {
    _api('/api/code/lsp/closed', { method: 'POST', body: { project: _project, path } }).catch(() => {});
  }
  _docs.delete(path);
}

/* ───────────── opening and saving ───────────── */

async function _fetchFile(path) {
  return _api(`/api/code/file?project=${_q(_project)}&path=${_q(path)}`);
}

async function _fetchBytes(path) {
  const got = await _api(`/api/code/file?project=${_q(_project)}&path=${_q(path)}&as=bytes`);
  const raw = atob(got.data_b64 || '');
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
  return { bytes, size: got.size };
}

/** Open a file in the focused group (or `gi`), loading it first if needed. */
async function _open(path, gi = _focus, opts = {}) {
  if (!_project || !path) return null;
  const gen = _gen;
  let doc = _docs.get(path);
  if (!doc) {
    _status(`Opening ${_base(path)}…`);
    let got;
    try {
      got = await _fetchFile(path);
    } catch (e) {
      if (gen === _gen) _status(e.message, 'error');
      return null;
    }
    if (gen !== _gen) return null;
    doc = { path, ed: [null, null], size: got.size, sha: got.sha256, gone: false, stale: false };
    if (got.too_large) {
      doc.kind = 'large';
    } else if (got.binary) {
      const ext = _ext(path);
      if (IMAGE_EXT.includes(ext) || ext === 'pdf') {
        try {
          const b = await _fetchBytes(path);
          doc.blob = URL.createObjectURL(new Blob([b.bytes], { type: ext === 'pdf' ? 'application/pdf' : (ext === 'svg' ? 'image/svg+xml' : `image/${ext === 'jpg' ? 'jpeg' : ext}`) }));
          doc.kind = ext === 'pdf' ? 'pdf' : 'image';
        } catch (e) {
          doc.kind = 'binary';
        }
      } else {
        doc.kind = 'binary';
      }
    } else {
      doc.kind = 'text';
      doc.initial = got.text;
      doc.eol = E.lineEnding(got.text);   // `B2442`: saved back with the endings it came with
      doc.saved = _cm.state.Text.of(String(got.text).split(/\r\n|\r|\n/));
    }
    if (_docs.has(path)) doc = _docs.get(path);   // opened meanwhile
    else { _docs.set(path, doc); if (doc.kind === 'text') { _loadBase(doc); _goLive(doc); } }
    _status('');
  }
  const at = Math.min(gi, Math.max(0, _groups.length - 1));
  if (opts.peek) _peekInto(at, path);
  else if (_groups[at]) _unpeek(_groups[at], path);   // opened on purpose: kept
  _show(at, path);
  return doc;
}

/* ───────────── `B2579`: preview tabs ───────────── */

/**
 * One press of the tree opens a file as the side's preview tab (its name in
 * italics): the next file opened that way takes its place, so looking through
 * a folder does not leave a tab per file. Typing in it, saving it, or a second
 * press makes it an ordinary tab. A preview with unsaved text is never
 * replaced: it is kept as an ordinary tab instead.
 */
function _peekInto(gi, path) {
  _ensureGroups(gi + 1);
  const g = _groups[gi];
  if (!_settings.preview_tabs) { g.peek = ''; return; }
  if (g.paths.includes(path)) return;   // already open, as preview or not
  const was = g.peek;
  const old = was && _docs.get(was);
  if (old && g.paths.includes(was) && !_dirty(old) && !_groups.some((o, i) => i !== gi && o.paths.includes(was))) {
    const i = g.paths.indexOf(was);
    if (g.active === was) { _leave(g); g.active = ''; }
    g.paths.splice(i, 0, path);
    g.paths.splice(i + 1, 1);
    old.ed[gi] = null;
    _dropDoc(was);
  }
  g.peek = path;
}

/** Opened another way than one press of the tree: that file is kept. */
function _unpeek(g, path) {
  if (g.peek === path) g.peek = '';
}

/** Make a preview tab an ordinary one, wherever it is. */
function _pin(path) {
  for (const g of _groups) {
    if (g.peek !== path) continue;
    g.peek = '';
    _renderTabs(g);
  }
}

async function _save(doc) {
  if (!doc || doc.kind !== 'text') return false;
  if (_readsOnly()) { _status(READ_ONLY_WORDS, 'warn'); return false; }   // `B2564`
  if (!_textState(doc)) return false;
  // `B2337`: format on save, by the file's language server, before it is written.
  if (_settings.format_on_save) await _formatForSave(doc);
  const st = _textState(doc);
  if (doc.live && doc.live.isLive()) return _saveLive(doc);
  const text = E.textWithEnding(st.doc, doc.eol);
  _status(`Saving ${_base(doc.path)}…`);
  try {
    const got = await _api('/api/code/file', { method: 'POST', body: { project: _project, path: doc.path, text, base: doc.gone ? null : doc.sha } });
    doc.sha = got.sha256;
    doc.saved = st.doc;
    doc.gone = false;
    doc.stale = false;
    _status(`Saved ${_base(doc.path)}`, 'ok');
    _pin(doc.path);   // `B2579`: a saved preview is kept
    if (_scm) _scm.changed();
    if (_lspFor(doc.path)) _api('/api/code/lsp/saved', { method: 'POST', body: { project: _project, path: doc.path } }).catch(() => {});
    _paintDirty(doc, { statusOnly: true });
    _refreshPreviews(doc.path);
    for (const g of _groups) if (g.paths.includes(doc.path)) _renderTabs(g);
    return true;
  } catch (e) {
    if (e.status === 409 && e.detail && typeof e.detail === 'object') return _conflict(doc, e.detail);
    _status(e.message, 'error');
    return false;
  }
}

/**
 * `B2337`: format a file as it saves, where its language server can. A file no
 * server reads is saved as it is; the status line says so once per file, so the
 * setting is never quietly doing nothing.
 */
async function _formatForSave(doc) {
  if (!_lspFor(doc.path)) {
    if (!doc.saidNoFormat) { doc.saidNoFormat = true; _say(`No language server formats ${_base(doc.path)}, so it saves as it is`); }
    return;
  }
  const g = _groups.find((x) => x.active === doc.path && x.view);
  if (!g) return _formatOffScreen(doc);
  const view = g.view;
  const was = view.state.doc;
  const got = await _lspAsk(view, 'format', doc, 0);
  if (!got || !(got.edits || []).length || view.state.doc !== was) return;   // the person typed meanwhile: save what they see
  try { view.dispatch({ changes: LS.changesFor(view.state.doc, got.edits), userEvent: 'input.format' }); } catch (e) { _status(e.message, 'error'); }
}

/**
 * `B2442`: a file saved while it isn't on screen (Save all, autosave on focus
 * change) is formatted too, against its own text in every group that has it.
 */
async function _formatOffScreen(doc) {
  const st = _textState(doc);
  if (!st) return;
  const was = st.doc;
  const got = await _lspAsk({ state: st }, 'format', doc, 0);
  const now = _textState(doc);
  if (!got || !(got.edits || []).length || !now || now.doc !== was) return;   // changed meanwhile
  let changes;
  try { changes = now.update({ changes: LS.changesFor(was, got.edits) }).changes; } catch (e) { _status(e.message, 'error'); return; }
  const shown = _groups.find((x) => x.active === doc.path && x.view);
  if (shown) { shown.view.dispatch({ changes, userEvent: 'input.format' }); return; }   // on screen now: the view tells the rest
  _toEveryGroup(doc, { changes, annotations: _sync.of(true) });
  if (doc.live) doc.live.local(changes);
}

async function _saveAll() {
  let ok = true;
  for (const d of [..._docs.values()]) if (_dirty(d)) ok = (await _save(d)) && ok;
  return ok;
}

/** Replace a file's text in every group, as one change each, marked saved. */
function _replaceText(doc, text, sha) {
  for (let i = 0; i < _groups.length; i += 1) {
    const e = doc.ed[i];
    if (!e) continue;
    const g = _groups[i];
    const live = g.active === doc.path && g.view;
    const st = live ? g.view.state : e.state;
    const spec = { changes: { from: 0, to: st.doc.length, insert: text }, annotations: [_sync.of(true), PD.kit(_cm).notTyped.of(true)] };
    if (live) g.view.dispatch(spec);
    else e.state = st.update(spec).state;
  }
  const st = _textState(doc);
  if (st) doc.saved = st.doc;
  else { doc.initial = text; doc.saved = _cm.state.Text.of(text.split(/\r\n|\r|\n/)); }
  doc.sha = sha;
  doc.stale = false;
  doc.gone = false;
  _paintDirty(doc);
  _refreshPreviews(doc.path);
}

/* ───────────── accept or deny what an agent wrote (`code-ide` P14, `B2334`) ───────────── */

/** The merge view a pending file's editors carry, or nothing. */
function _pendingExt(doc) {
  const entry = _pending.files.get(doc.path);
  doc.pendingSha = entry ? entry.base_sha : '';
  if (!entry) return [];
  return PD.mergeExtension(_cm, entry.base, {
    controls: (type, action) => {
      const b = _el('button', `cde-hunk-btn cde-hunk-${type === 'accept' ? 'accept' : 'deny'}`, type === 'accept' ? 'Accept' : 'Deny…');
      b.type = 'button';
      // `B2522`: the mouse acts on press (so the editor keeps its selection);
      // Enter and Space on a focused button act too, through its click
      // (a click from the keyboard has no pointer, `detail` 0).
      const onKey = (run) => b.addEventListener('click', (e) => { if (e.detail === 0) { e.preventDefault(); run(e); } });
      if (type === 'accept') {
        b.title = 'Keep this change (Ctrl+Alt+Y)';
        b.addEventListener('mousedown', (e) => { e.preventDefault(); action(e); });
        onKey(action);
      } else {
        b.title = 'Say what’s wrong with it. Nothing is removed unless you choose to (Ctrl+Alt+N)';
        const deny = () => {
          const view = _cm.view.EditorView.findFromDOM(b);
          if (!view) return;
          const host = b.closest('.cm-deletedChunk') || b;
          _denyAt(doc, view, view.posAtDOM(host), b.getBoundingClientRect());
        };
        b.addEventListener('mousedown', (e) => { e.preventDefault(); deny(); });
        onKey(deny);
      }
      return b;
    },
    keys: { accept: (view) => _acceptAt(doc, view), deny: (view) => _denyAt(doc, view) },
  });
}

/** `B2527`. The lines `path`'s pending change removes and adds: from its
 *  editor while it is open (so an accepted hunk leaves the count at once),
 *  else as the server last counted them. `null` when nothing waits. */
function _lineCounts(path) {
  const entry = _pending.files.get(path);
  if (!entry) return null;
  const doc = _docs.get(path);
  const st = doc && doc.kind === 'text' ? _textState(doc) : null;
  const live = st ? PD.lineCounts(_cm, st) : null;
  const c = live || (Number.isFinite(entry.removed) && Number.isFinite(entry.added)
    ? { removed: entry.removed, added: entry.added } : null);
  return c && (c.removed || c.added) ? c : null;
}

/** `B2527`. Beside each file with changes waiting for review, the lines they
 *  remove and add (`-23 / +459`); beside a closed folder, its files' sum.
 *  Nothing beside a file means nothing waits in it. The owner, 2026-12-12:
 *  *"Nothing by the files to the left - mean there are no changes."* */
function _paintTreeCounts() {
  if (!_win || !_win.tree) return;
  const files = new Map();
  for (const path of _pending.files.keys()) {
    const c = _lineCounts(path);
    if (c) files.set(path, c);
  }
  const dirs = PD.folderCounts(files);
  for (const row of _win.tree.querySelectorAll('.cde-row')) {
    const path = row.dataset.path;
    const dir = row.dataset.type === 'dir';
    const c = dir ? (row.getAttribute('aria-expanded') === 'true' ? null : dirs.get(path)) : files.get(path);
    let tag = row.querySelector('.cde-row-diff');
    if (!c) { if (tag) tag.remove(); continue; }
    if (!tag) {
      tag = _el('span', 'cde-row-diff');
      tag.append(_el('span', 'cde-row-del'), _el('span', 'cde-row-sep', ' / '), _el('span', 'cde-row-add'));
      row.appendChild(tag);
    }
    tag.children[0].textContent = `-${c.removed}`;
    tag.children[2].textContent = `+${c.added}`;
    const words = `${c.removed} line${c.removed === 1 ? '' : 's'} removed and ${c.added} added, waiting for review`;
    tag.title = dir ? `In this folder: ${words}` : words;
    tag.setAttribute('aria-label', tag.title);
  }
}

/** How many hunks wait in `doc`. */
function _pendingCount(doc) {
  const st = _textState(doc);
  return st ? PD.count(_cm, st) : 0;
}

/** Read the list again soon (an agent wrote, a turn ended). */
function _pendingSoon() {
  clearTimeout(_pendingTimer);
  _pendingTimer = setTimeout(() => { _loadPending(); }, 500);
}

async function _loadPending() {
  if (!_project || !_win) return;
  const gen = _gen;
  const token = _pendingGuard.begin();
  let got;
  try {
    got = await _api(`/api/code/pending?project=${_q(_project)}`);
  } catch (_) { return; }   // no workstation: no pending list, the review pane still shows changes
  if (gen !== _gen) return;
  // The window changed the list while this read was out: it may hold a file
  // just accepted. Read it again rather than put that file back.
  if (!_pendingGuard.fresh(token)) { _pendingSoon(); return; }
  const before = new Set(_pending.files.keys());
  _pending = { files: new Map((got.files || []).map((f) => [f.path, f])), mine: got.mine || [], asks: got.asks || [] };
  for (const doc of _docs.values()) if (doc.kind === 'text') _applyPending(doc);
  const fresh = [..._pending.files.values()].filter((f) => !before.has(f.path));
  if (fresh.length) {
    const who = (fresh[0].by || [])[0] || 'The agent';
    _status(fresh.length === 1 ? `${who} changed ${_base(fresh[0].path)}: accept or deny each change`
      : `${who} changed ${fresh.length} files: accept or deny each change`);
  }
  _paintPending();
}

/** Put `doc`'s editors on the list's base for it (or off the list). */
function _applyPending(doc, force = false) {
  if (!doc.ed.some((e) => e)) return;
  const entry = _pending.files.get(doc.path);
  const K = PD.kit(_cm);
  if (!doc.baseTimer && !doc.basePosting && (force || (entry ? entry.base_sha : '') !== doc.pendingSha)) {
    _toEveryGroup(doc, { effects: K.comp.reconfigure(_pendingExt(doc)), annotations: K.fromServer.of(true) });
  }
  const st = _textState(doc);
  if (st) _toEveryGroup(doc, { effects: K.setMine.of(PD.mineRanges(st.doc.toString(), _pending.mine, doc.path)), annotations: K.fromServer.of(true) });
}

function _paintPending() {
  for (const g of _groups) _renderTabs(g);
  _paintTreeCounts();
  if (_review) _review.pendingChanged();
  if (_chat && _chat.pendingChanged) _chat.pendingChanged(new Set(_pending.files.keys()));
}

/** An editor's update: a base that moved (accepted, or typing folded in) is saved. */
function _pendingUpdate(doc, gi, u) {
  const K = PD.kit(_cm);
  if (!_cm.merge.getChunks(u.startState) || !_cm.merge.getChunks(u.state)) return;
  if (u.transactions.some((tr) => tr.annotation(K.fromServer))) return;
  const was = _cm.merge.getOriginalDoc(u.startState);
  const now = _cm.merge.getOriginalDoc(u.state);
  const accepted = u.transactions.filter((tr) => tr.isUserEvent('accept') && !tr.annotation(_sync));
  for (const tr of accepted) {
    // The same file in the other group takes the same accept.
    const effects = tr.effects.filter((e) => e.is(_cm.merge.updateOriginalDoc));
    for (let h = 0; h < _groups.length; h += 1) {
      if (h === gi || !doc.ed[h]) continue;
      const g = _groups[h];
      const spec = { effects, annotations: _sync.of(true) };
      if (g.active === doc.path && g.view) g.view.dispatch(spec);
      else doc.ed[h].state = doc.ed[h].state.update(spec).state;
    }
  }
  if (was !== now && !now.eq(was)) {
    clearTimeout(doc.baseTimer);
    doc.baseTimer = setTimeout(() => { doc.baseTimer = 0; _postBase(doc); }, accepted.length ? 0 : 700);
  }
  if (accepted.length || u.docChanged) {
    for (const g of _groups) if (g.paths.includes(doc.path)) _renderTabs(g);
    _paintTreeCounts();
  }
}

/** Save `doc`'s base as its editor holds it now. */
async function _postBase(doc) {
  const entry = _pending.files.get(doc.path);
  const st = _textState(doc);
  if (!entry || !st || !_cm.merge.getChunks(st) || !_project) {
    // Accepted meanwhile (Accept all, the review pane): nothing to save, and
    // the editor leaves its merge view (`B2440`).
    if (!entry && doc.pendingSha) _applyPending(doc, true);
    return;
  }
  const base = _cm.merge.getOriginalDoc(st).toString();
  const left = PD.count(_cm, st);
  doc.basePosting = true;
  _pendingGuard.bump();
  try {
    // `done`: no hunk is left, so the file leaves the list though the editor
    // may hold typing not saved yet (`B2440`).
    const got = await _api('/api/code/pending/base', { method: 'POST', body: { project: _project, path: doc.path, base, expect: entry.base_sha, done: !left } });
    _pendingGuard.bump();
    entry.base = base;
    if (got.base_sha) entry.base_sha = got.base_sha;
    doc.pendingSha = entry.base_sha;
    if (!got.pending || !left) _pending.files.delete(doc.path);
  } catch (e) {
    doc.basePosting = false;
    if (e.status === 409) { _loadPending(); return; }
    _status(`What you accepted in ${_base(doc.path)} was not saved: ${e.message}`, 'warn');
    return;
  }
  doc.basePosting = false;
  if (!_pending.files.has(doc.path)) _applyPending(doc, true);
  _paintPending();
}

function _acceptAt(doc, view) {
  const chunk = PD.chunkAt(_cm, view.state);
  if (!chunk) { _status('No pending change at the cursor.', 'warn'); return true; }
  view.dispatch(PD.acceptSpec(_cm, view.state, chunk));
  return true;
}

function _whoWrote(doc) {
  const entry = _pending.files.get(doc.path) || {};
  return {
    agent: (entry.agents || []).slice(-1)[0] || '',
    who: (entry.names || []).slice(-1)[0] || 'the agent',
  };
}

/** What a Deny that went to a goal's lead says: taken at its next step, or
 *  not, when the lead already has as many messages waiting as it takes. */
function _toLead(d) {
  return d.accepted
    ? `Sent to ${d.to}, which revises it at its next step. The lines stay as they are until then.`
    : `${d.to} already has messages waiting, so this one wasn't sent. Deny it again in a moment.`;
}

function _lineWords(r) {
  return r.from === r.to ? `line ${r.from}` : `lines ${r.from}–${r.to}`;
}

/** A deny's message to the chat that wrote the lines (`B2441`): the lane
 *  whose chat wrote them, or the chat in front when no lane here did (a
 *  goal's lead, a sub-task), which then revises them in its own turn. */
function _handBack(doc, message) {
  const entry = _pending.files.get(doc.path) || {};
  if (_chat.handOverTo) _chat.handOverTo(entry.session || '', message);
  else _chat.handOver(message);
}

/** Deny the hunk at `pos` (or the cursor): ask why; never delete unless asked. */
function _denyAt(doc, view, pos, rect) {
  const chunk = PD.chunkAt(_cm, view.state, pos);
  if (!chunk) { _status('No pending change at the cursor.', 'warn'); return true; }
  const lines = PD.chunkLines(_cm, view.state, chunk);
  const { agent, who } = _whoWrote(doc);
  let at = rect ? { left: rect.left, top: rect.bottom + 4 } : null;
  if (!at) { const c = view.coordsAtPos(chunk.fromB) || { left: 80, bottom: 120 }; at = { left: c.left, top: c.bottom + 4 }; }
  const where = _lineWords(lines);
  const again = () => {
    const c = PD.chunkAt(_cm, view.state, Math.min(chunk.fromB, view.state.doc.length));
    if (!c) throw new Error('That change is no longer pending.');
    return c;
  };
  PD.openDenyBox({
    host: _win.content,
    at, who, canKeep: lines.added, lines: `${_base(doc.path)}, ${where}`,
    on: {
      send: async (reason) => {
        if (agent.startsWith(INLINE_BY)) { await _inlineRevise(doc, view, again(), reason, agent); return; }
        const got = await _api('/api/code/pending/deny', { method: 'POST', body: {
          project: _project, path: doc.path, reason, lines: { from: lines.from, to: lines.to }, removed: lines.removed, agent,
        } });
        _pending.asks.push(got.ask);
        if (got.delivered) _status(_toLead(got.delivered), got.delivered.accepted ? 'ok' : 'warn');
        else {
          if (!_chat) throw new Error('The agent is not open in this window.');
          _handBack(doc, got.message);
          _status(`Sent to ${who}. The lines stay as they are until it revises them.`, 'ok');
        }
        _paintPending();
      },
      mine: async (reason) => {
        const c = again();
        const now = PD.chunkLines(_cm, view.state, c);
        const got = await _api('/api/code/pending/mine', { method: 'POST', body: {
          project: _project, path: doc.path, lines: { from: now.from, to: now.to }, note: reason,
        } });
        _pending.mine.push(got.mine);
        view.dispatch(PD.acceptSpec(_cm, view.state, c));
        _applyPending(doc);
        _status(`Kept ${_lineWords(now)} for you to fix. ${who} leaves them alone.`, 'ok');
        _paintPending();
      },
      revert: async () => {
        view.dispatch(PD.revertSpec(_cm, view.state, again()));
        _status(`Put the old lines back in ${_base(doc.path)}.`, 'ok');
      },
    },
  });
  return true;
}

/** Deny every hunk in `doc` with one reason. */
function _denyAll(doc, view) {
  const got = _cm.merge.getChunks(view.state);
  if (!got || !got.chunks.length) { _status(`Nothing in ${_base(doc.path)} waits for you.`); return; }
  const all = got.chunks.map((c) => PD.chunkLines(_cm, view.state, c));
  const { agent, who } = _whoWrote(doc);
  const c0 = view.coordsAtPos(got.chunks[0].fromB) || { left: 80, bottom: 120 };
  PD.openDenyBox({
    host: _win.content,
    at: { left: c0.left, top: c0.bottom + 4 }, who, canKeep: all.some((r) => r.added),
    lines: `every change in ${_base(doc.path)} (${all.length})`,
    on: {
      send: async (reason) => {
        if (agent.startsWith(INLINE_BY)) {
          // Last first, so each change's place holds while the others are revised.
          const chunks = (_cm.merge.getChunks(view.state) || { chunks: [] }).chunks.slice().reverse();
          for (const c of chunks) await _inlineRevise(doc, view, c, reason, agent);
          return;
        }
        const res = await _api('/api/code/pending/deny', { method: 'POST', body: {
          project: _project, path: doc.path, reason, agent,
          lines: all.map((r) => ({ from: r.from, to: r.to })), removed: all.map((r) => r.removed).join('\n'),
        } });
        _pending.asks.push(res.ask);
        if (res.delivered) _status(_toLead(res.delivered), res.delivered.accepted ? 'ok' : 'warn');
        else {
          if (!_chat) throw new Error('The agent is not open in this window.');
          _handBack(doc, res.message);
          _status(`Sent to ${who}. The lines stay as they are until it revises them.`, 'ok');
        }
        _paintPending();
      },
      mine: async (reason) => {
        for (const r of all.filter((x) => x.added)) {
          const res = await _api('/api/code/pending/mine', { method: 'POST', body: {
            project: _project, path: doc.path, lines: { from: r.from, to: r.to }, note: reason,
          } });
          _pending.mine.push(res.mine);
        }
        view.dispatch(PD.acceptAllSpec(_cm, view.state));
        _applyPending(doc);
        _status(`Kept every change in ${_base(doc.path)} for you to fix.`, 'ok');
        _paintPending();
      },
      revert: async () => {
        // From the last hunk up, so the earlier ones stay where they are.
        const now = _cm.merge.getChunks(view.state);
        for (const c of [...(now ? now.chunks : [])].reverse()) view.dispatch(PD.revertSpec(_cm, view.state, c));
        _status(`Put the old lines back everywhere in ${_base(doc.path)}.`, 'ok');
      },
    },
  });
}

/** Accept every hunk in `paths`, as the files are now. */
async function _acceptFiles(paths) {
  const want = (paths || []).filter((p) => _pending.files.has(p));
  if (!want.length || !_project) return;
  _pendingGuard.bump();
  try {
    await _api('/api/code/pending/accept', { method: 'POST', body: { project: _project, paths: want } });
  } catch (e) {
    _status(e.message, 'error');
    return;
  }
  _pendingGuard.bump();
  for (const p of want) {
    _pending.files.delete(p);
    const doc = _docs.get(p);
    if (!doc) continue;
    // Typing not yet folded into the base is the person's own and accepted
    // with the rest: nothing is left to post, so the merge view goes now.
    clearTimeout(doc.baseTimer);
    doc.baseTimer = 0;
    _applyPending(doc, true);
  }
  _status(want.length === 1 ? `Accepted every change in ${_base(want[0])}` : `Accepted every change in ${want.length} files`, 'ok');
  _paintPending();
}

async function _clearMine(ids) {
  try {
    await _api('/api/code/pending/mine/clear', { method: 'POST', body: { project: _project, ids } });
  } catch (e) {
    _status(e.message, 'error');
    return;
  }
  _pending.mine = _pending.mine.filter((r) => !ids.includes(r.id));
  for (const doc of _docs.values()) if (doc.kind === 'text') _applyPending(doc);
  _paintPending();
}

/* ───────────── live editing together (`code-ide` P13, `B2333`) ───────────── */

/** Every editor's state of `doc`, given `spec` (a change made elsewhere, or an effect). */
function _toEveryGroup(doc, spec) {
  for (let i = 0; i < _groups.length; i += 1) {
    const e = doc.ed[i];
    if (!e) continue;
    const g = _groups[i];
    if (g.active === doc.path && g.view) g.view.dispatch(spec);
    else e.state = e.state.update(spec).state;
  }
}

/** Join the file's live document. A file that can't be shared live stays as before. */
async function _goLive(doc) {
  const gen = _gen;
  const live = LV.createLive({
    cm: _cm,
    api: _api,
    project: _project,
    path: doc.path,
    shown: _groups.some((g) => g.active === doc.path),   // `B2539`
    // `B2443`: the server writes on its own only when autosave after typing is on.
    autosave: () => _settings.autosave === 'delay',
    onSaved: () => { if (doc.live === live) _paintDirty(doc, { statusOnly: true }); },
    onActivity: (activity) => {
      if (doc.live !== live) return;
      const hint = activity?.proposals?.[0] || activity?.drafts?.[0] || null;
      doc.activity = activity;
      const key = JSON.stringify(hint);
      if (key !== doc.hintKey) {
        doc.hintKey = key;
        _toEveryGroup(doc, { effects: LV.peersField(_cm).setProposal.of(hint) });
      }
      _win?.workspace?.schedule();
    },
    onRemote: (changes, names) => {
      if (doc.live !== live) return;
      const T = _cm.state.Transaction;
      if (!doc.ed.some((e) => e)) doc.initial = changes.apply(_cm.state.Text.of(String(doc.initial).split('\n'))).toString();
      const agents = names.filter((n) => n && (n.startsWith('agent:') || n === 'your workstation'));
      // `B2334`: a person's typing elsewhere folds into the base, as this
      // person's does; an agent's change shows as its pending hunk.
      const ann = [_sync.of(true), T.remote.of(true), T.addToHistory.of(false)];
      if (agents.length) ann.push(PD.kit(_cm).notTyped.of(true));
      _toEveryGroup(doc, { changes, annotations: ann });
      _paintDirty(doc, { statusOnly: true });
      clearTimeout(doc.previewTimer);
      doc.previewTimer = setTimeout(() => _refreshPreviews(doc.path), 300);
      if (agents.length) _pendingSoon();
      if (agents.length) {
        const who = _livePeerName(doc, agents[0]);
        _status(`${who} changed ${_base(doc.path)}`);
        // `B2335`: watching, the view goes to what the agent just wrote.
        let at = -1;
        changes.iterChangedRanges((_fa, _ta, _fb, tb) => { at = tb; });
        if (_follow && at >= 0) _follow.agentWrote(doc.path, at);
      }
    },
    onPeers: (peers) => {
      if (doc.live !== live) return;
      // A caret motion must not rebuild every tab or take focus.
      const roster = JSON.stringify(peers.map(p => [p.id, p.name, p.kind, p.color]));
      const changed = doc.roster !== roster;
      doc.roster = roster;
      _win?.workspace?.schedule();
      const previous = new Map((doc.peers || []).map(p => [p.id, p]));
      // A second keystroke on the same line must restart the pulse, even
      // when CodeMirror reuses the DOM node. A cursor move isn't typing.
      for (const peer of peers) {
        const last = previous.get(peer.id);
        if (peer.typed >= 0 && peer.typed !== last?.typed && (last || peer.kind === 'agent')) {
          peer.pulse = last?.pulse === 'a' ? 'b' : 'a';
        } else if (peer.sel?.head === last?.sel?.head) peer.pulse = last?.pulse;
      }
      doc.peers = peers;
      _toEveryGroup(doc, { effects: LV.peersField(_cm).setPeers.of(peers) });
      if (_follow) _follow.peersMoved(doc.path, peers);
      if (changed) for (const g of _groups) if (g.paths.includes(doc.path)) _renderTabs(g);
    },
    onReset: (text) => {
      if (doc.live !== live) return;
      const st = _textState(doc);
      const T = _cm.state.Transaction;
      if (st) _toEveryGroup(doc, { changes: { from: 0, to: st.doc.length, insert: text },
        annotations: [_sync.of(true), T.remote.of(true), T.addToHistory.of(false), PD.kit(_cm).notTyped.of(true)] });
      _paintDirty(doc, { statusOnly: true });
    },
    onLost: () => {
      if (doc.live !== live) return;
      doc.live = null;
      doc.peers = [];
      doc.activity = doc.hintKey = doc.roster = null;
      _toEveryGroup(doc, { effects: [LV.peersField(_cm).setPeers.of([]), LV.peersField(_cm).setProposal.of(null)] });
      _win?.workspace?.schedule();
      const st = _textState(doc);
      if (st) doc.saved = st.doc;   // the server wrote what it had
      _paintDirty(doc, { statusOnly: true });
      _status(`${_base(doc.path)} is no longer shared live; saving works as before.`, 'warn');
    },
  });
  doc.live = live;
  let got;
  try {
    // `B2619`: the text the editor showed when it asked, so what is typed
    // while the join is on its way is kept, not replaced by the server's.
    const asked = _textState(doc);
    got = await live.start(asked ? asked.doc.toString() : (typeof doc.initial === 'string' ? doc.initial.replace(/\r\n?/g, '\n') : undefined));
  } catch (_) {
    if (doc.live === live) doc.live = null;   // too big, not text, or no workstation: as before
    return;
  }
  if (gen !== _gen || doc.live !== live) { live.leave(); return; }
  // What the editor shows becomes the shared text (someone else may have it open already).
  const st = _textState(doc);
  const shared = String(got.text);
  if (st && got.typed) {
    // Typed meanwhile: the server's difference goes over the typing.
    if (!got.typed.empty) {
      const T = _cm.state.Transaction;
      _toEveryGroup(doc, { changes: got.typed,
        annotations: [_sync.of(true), T.remote.of(true), T.addToHistory.of(false), PD.kit(_cm).notTyped.of(true)] });
    }
  } else if (st && st.doc.toString() !== shared) {
    const T = _cm.state.Transaction;
    _toEveryGroup(doc, { changes: { from: 0, to: st.doc.length, insert: shared },
      annotations: [_sync.of(true), T.remote.of(true), T.addToHistory.of(false), PD.kit(_cm).notTyped.of(true)] });
  } else if (!st) {
    doc.initial = shared;
  }
  // `B2573`: unsaved text (someone's, or kept through a restart) is marked
  // against what the file holds, not taken for saved.
  const disk = got.unsaved && typeof got.disk === 'string' ? got.disk : shared;
  doc.saved = _cm.state.Text.of(disk.split('\n'));
  _paintDirty(doc, { statusOnly: true });
  const cursor = _textState(doc)?.selection.main;
  if (cursor && _activeDoc()?.doc === doc) live.select(cursor.anchor, cursor.head);
  _win?.workspace?.schedule();
  if (got.restored) _saidRestored(doc, got.restored);
}

/** `B2573`: hot exit. Unsaved text that outlived a restart is back, unsaved,
 *  for the person to save or throw away. */
function _saidRestored(doc, r) {
  const when = new Date(Number(r.at) * 1000);
  const at = Number.isNaN(when.getTime()) ? '' : ` from ${when.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}`;
  _status(`Brought back your unsaved changes to ${_base(doc.path)}${at}`
    + (r.merged ? ', with what changed in the file since merged in. ' : '. ')
    + 'Save to keep them.', 'warn');
}

/** `B2573`: open the files whose unsaved text was kept through a restart, so
 *  nothing typed waits unseen behind a closed tab. */
async function _openKept(gen) {
  let got;
  try { got = await _api(`/api/code/live/kept?project=${_q(_project)}`); } catch (_) { return; }
  if (gen !== _gen || !got || !Array.isArray(got.files)) return;
  const open = new Set(_groups.flatMap((g) => g.paths));
  for (const f of got.files.slice(0, 12)) {
    if (gen !== _gen) return;
    if (f && typeof f.path === 'string' && f.path && !open.has(f.path)) await _open(f.path, 0);
  }
}

/** What an agent's or the workstation's change is called on the status line. */
function _livePeerName(doc, who) {
  const want = who === 'your workstation' ? 'workstation' : 'agent';
  const hit = (doc.peers || []).find((p) => p.kind === want);
  if (hit) return hit.name;
  return who === 'your workstation' ? 'Your workstation' : who.replace(/^agent:/, '');
}

async function _saveLive(doc) {
  _status(`Saving ${_base(doc.path)}…`);
  try {
    const got = await doc.live.save();
    const st = _textState(doc);
    if (st) doc.saved = st.doc;
    doc.sha = got.sha256;
    doc.gone = false;
    doc.stale = false;
    _status(`Saved ${_base(doc.path)}`, 'ok');
    _pin(doc.path);   // `B2579`: a saved preview is kept
    if (_scm) _scm.changed();
    if (_lspFor(doc.path)) _api('/api/code/lsp/saved', { method: 'POST', body: { project: _project, path: doc.path } }).catch(() => {});
    _paintDirty(doc, { statusOnly: true });
    _refreshPreviews(doc.path);
    return true;
  } catch (e) {
    _status(e.message, 'error');
    return false;
  }
}

/** The server refused a save because the file changed under it. */
async function _conflict(doc, detail) {
  doc.stale = true;
  _status(`${_base(doc.path)} changed in your workstation since you opened it.`, 'warn');
  const got = await _dialog({
    title: `${_base(doc.path)} changed`,
    text: detail.gone
      ? 'It was deleted or moved in your workstation after you opened it. Saving puts your version back.'
      : String(detail.message || 'It changed in your workstation after you opened it.'),
    buttons: [
      ...(detail.gone ? [] : [{ id: 'compare', label: 'Compare', primary: true }]),
      { id: 'mine', label: detail.gone ? 'Save mine' : 'Keep mine', primary: !!detail.gone },
      ...(detail.gone ? [] : [{ id: 'theirs', label: 'Take theirs' }]),
      { id: 'cancel', label: 'Not now' },
    ],
  });
  if (!got || got.button === 'cancel') return false;
  if (got.button === 'mine') {
    doc.sha = detail.sha256 || doc.sha;
    if (detail.gone) doc.gone = true;
    return _save(doc);
  }
  let theirs;
  try {
    theirs = await _fetchFile(doc.path);
  } catch (e) {
    _status(e.message, 'error');
    return false;
  }
  if (theirs.binary || theirs.too_large) {
    _status('The file in your workstation is no longer text the editor can show.', 'error');
    return false;
  }
  if (got.button === 'theirs') {
    _replaceText(doc, theirs.text, theirs.sha256);
    _status(`Took the workstation's ${_base(doc.path)}`, 'ok');
    return true;
  }
  return _compare(doc, theirs);
}

/** Theirs on the left, yours on the right; pull changes across, then save. */
async function _compare(doc, theirs) {
  const mine = _textState(doc).doc.toString();
  const host = _el('div', 'cde-merge');
  const lang = (doc.langOverride || E.languageFor(_cm, doc.path)).extension;
  const common = [E.pantheonTheme(_cm), lang, _cm.view.lineNumbers(), _cm.view.EditorView.lineWrapping];
  const asked = _dialog({
    title: `Compare ${_base(doc.path)}`,
    text: 'Left: the file in your workstation now. Right: yours. The arrows copy a change from the left into yours.',
    node: host,
    wide: true,
    buttons: [{ id: 'save', label: 'Save the right side', primary: true }, { id: 'theirs', label: 'Take the left side' }, { id: 'cancel', label: 'Not now' }],
  });
  const mv = new _cm.merge.MergeView({
    a: { doc: theirs.text, extensions: [...common, _cm.state.EditorState.readOnly.of(true), _cm.view.EditorView.editable.of(false)] },
    b: { doc: mine, extensions: [...common, _cm.commands.history(), _cm.view.keymap.of([..._cm.commands.defaultKeymap, ..._cm.commands.historyKeymap])] },
    parent: host,
    revertControls: 'a-to-b',
    highlightChanges: true,
    gutter: true,
    collapseUnchanged: { margin: 3, minSize: 6 },
  });
  const got = await asked;
  const merged = mv.b.state.doc.toString();
  mv.destroy();
  if (!got || got.button === 'cancel') return false;
  if (got.button === 'theirs') {
    _replaceText(doc, theirs.text, theirs.sha256);
    return true;
  }
  // The right side becomes the editor's text, then saves over theirs.
  _replaceText(doc, merged, theirs.sha256);
  doc.saved = _cm.state.Text.of(theirs.text.split(/\r\n|\r|\n/));
  _paintDirty(doc);
  return _save(doc);
}

/* ───────────── the file tree ───────────── */

async function _loadDir(dir) {
  const project = _project;
  const got = await _api(`/api/code/tree?project=${_q(project)}&path=${_q(dir)}${_showAll ? '&all=1' : ''}`);
  // `B2439`: an answer for a project left meanwhile is not this tree's.
  if (project !== _project) return got;
  const prev = _tree.get(dir);
  _tree.set(dir, { entries: got.entries || [], truncated: !!got.truncated, open: prev ? prev.open : dir === '',
    shown: prev ? prev.shown : undefined });
  return got;
}

/** `code-ide` P25 (`B2439`): which folders are open, kept per project on this
 *  device, so a project opens with its tree as it was left. */
function _saveDirs() {
  if (!_project) return;
  const open = [..._tree.entries()].filter(([k, v]) => k && v.open).map(([k]) => k);
  try { localStorage.setItem(DIRS_LS + _project, JSON.stringify(open.slice(0, 64))); } catch (_) { /* private mode */ }
}

function _savedDirs(project) {
  let dirs = [];
  try { dirs = JSON.parse(localStorage.getItem(DIRS_LS + project) || '[]'); } catch (_) { dirs = []; }
  return Array.isArray(dirs) ? dirs.filter((d) => typeof d === 'string' && d && !d.startsWith('/') && !d.split('/').includes('..')) : [];
}

/** Open the folders this project had open, all asked for at once. A folder
 *  that has gone is dropped from the list. */
async function _restoreDirs(gen) {
  const dirs = _savedDirs(_project);
  if (!dirs.length) return;
  await Promise.all(dirs.map((d) => _loadDir(d).then(() => {
    if (gen === _gen && _tree.has(d)) _tree.get(d).open = true;
  }).catch(() => { /* gone since */ })));
  if (gen !== _gen) return;
  // A folder shows only under an open parent; one whose parent is gone stays
  // loaded but out of sight.
  _renderTree();
  _saveDirs();
}

// `B2439`: a refresh asked for while one runs is folded into one more run
// after it, so an agent writing ten files does not set ten reloads going.
let _treeRun = null;
let _treeAgain = false;

async function _refreshTree() {
  if (!_project) return;
  if (_treeRun) { _treeAgain = true; return _treeRun; }
  _treeRun = (async () => {
    try {
      do {
        _treeAgain = false;
        const dirs = [..._tree.keys()].filter((d) => d === '' || _tree.get(d).open);
        // A closed folder keeps what it last held, so opening it again draws
        // at once; it is read again as it opens.
        await Promise.all(dirs.map((d) => _loadDir(d).catch(() => { _tree.delete(d); })));
        _renderTree();
      } while (_treeAgain && _project);
    } finally {
      _treeRun = null;
    }
  })();
  return _treeRun;
}

function _renderTree() {
  if (!_win) return;
  const ul = _win.tree;
  const focused = document.activeElement && ul.contains(document.activeElement) ? document.activeElement.dataset.path : null;
  ul.textContent = '';
  const root = _tree.get('');
  if (!_project) {
    const li = _el('li', 'cde-tree-empty');
    li.appendChild(_btn('Open project', () => _pickProject(), 'cde-btn-primary'));
    ul.appendChild(li);
    return;
  }
  if (!root) return;
  const add = (dir, depth, parent) => {
    const node = _tree.get(dir);
    if (!node) return;
    if (node.loading) {
      const li = _el('li', 'cde-tree-more cde-tree-loading', 'Loading…');
      li.style.paddingLeft = `${6 + depth * 14 + 18}px`;
      parent.appendChild(li);
      return;
    }
    // `B2337`: a folder of thousands draws a page of rows at a time, so the
    // tree stays quick; the rest are a press away, and Quick open finds any.
    const page = node.entries.slice(0, node.shown || TREE_PAGE);
    for (let i = 0; i < page.length; i += 1) {
      const e = page[i];
      const path = dir ? `${dir}/${e.name}` : e.name;
      const li = _el('li', 'cde-tree-item');
      // `B2522`: the row that takes focus is the tree item, so a screen
      // reader hears its level, place, and whether it is open or picked.
      li.setAttribute('role', 'none');
      const row = _el('button', 'cde-row');
      row.type = 'button';
      row.setAttribute('role', 'treeitem');
      row.setAttribute('aria-level', String(depth + 1));
      row.setAttribute('aria-setsize', String(node.entries.length));
      row.setAttribute('aria-posinset', String(i + 1));
      row.setAttribute('aria-selected', String(path === _sel));
      row.dataset.path = path;
      row.dataset.type = e.type;
      row.style.paddingLeft = `${6 + depth * 14}px`;
      row.tabIndex = path === _sel || (!_sel && parent === ul && !ul.querySelector('.cde-row')) ? 0 : -1;
      row.classList.toggle('is-sel', path === _sel);
      if (e.hidden) row.classList.add('is-hidden');
      const open = e.type === 'dir' && _tree.get(path)?.open;
      if (e.type === 'dir') {
        row.setAttribute('aria-expanded', String(!!open));
        const chev = _svg('chev', 12);
        chev.classList.add('cde-chev');
        if (open) chev.classList.add('is-open');
        row.appendChild(chev);
        const folder = _svg(open ? 'folderOpen' : 'folder', 15);
        folder.classList.add('cde-fi', 'cde-fi-folder');
        row.appendChild(folder);
      } else {
        row.appendChild(_el('span', 'cde-chev-pad'));
        row.appendChild(_fileIcon(path));
        const d = _docs.get(path);
        if (d && _dirty(d)) row.classList.add('is-dirty');
      }
      row.appendChild(_el('span', 'cde-row-name', e.name));
      if (row.classList.contains('is-dirty')) row.appendChild(_el('span', 'a11y-visually-hidden', ', unsaved'));
      row.title = path;
      row.addEventListener('click', () => _activate(path, e.type, { peek: true }));
      // `B2579`: a second press keeps the file open as an ordinary tab.
      if (e.type !== 'dir') row.addEventListener('dblclick', () => _pin(path));
      li.appendChild(row);
      parent.appendChild(li);
      if (open) {
        const sub = _el('ul', 'cde-tree-sub');
        sub.setAttribute('role', 'group');
        // The open folder's row owns its list of children.
        _treeGroupN += 1;
        sub.id = `cde-tg-${_treeGroupN}`;
        row.setAttribute('aria-owns', sub.id);
        li.appendChild(sub);
        add(path, depth + 1, sub);
      }
    }
    if (page.length < node.entries.length) {
      const li = _el('li', 'cde-tree-more');
      const left = node.entries.length - page.length;
      const more = _btn(`Show ${Math.min(left, TREE_PAGE).toLocaleString()} more (${left.toLocaleString()} not shown)`, () => {
        node.shown = page.length + TREE_PAGE;
        _renderTree();
      }, 'cde-tree-more-btn');
      more.style.marginLeft = `${6 + depth * 14}px`;
      li.appendChild(more);
      parent.appendChild(li);
    }
    if (node.truncated) parent.appendChild(_el('li', 'cde-tree-more', 'More files than the tree lists. Quick open (Ctrl+P) finds them all.'));
  };
  add('', 0, ul);
  if (!ul.querySelector('.cde-row[tabindex="0"]')) ul.querySelector('.cde-row')?.setAttribute('tabindex', '0');
  if (focused) ul.querySelector(`.cde-row[data-path="${CSS.escape(focused)}"]`)?.focus();
  if (!root.entries.length) ul.appendChild(_el('li', 'cde-tree-more', 'This folder is empty. Make a file with the + above.'));
  _paintTreeCounts();
}

async function _activate(path, type, opts = {}) {
  _sel = path;
  if (type === 'dir') {
    const node = _tree.get(path);
    if (node && node.open) {
      node.open = false;
      _renderTree();
      _saveDirs();
      return;
    }
    // `code-ide` P25 (`B2439`): a folder seen before opens at once with what
    // it held, and is read again behind it; one never seen shows that it is
    // loading, so a press is never met with nothing.
    if (node) node.open = true;
    else _tree.set(path, { entries: [], truncated: false, open: true, loading: true });
    _renderTree();
    try {
      await _loadDir(path);
    } catch (e) {
      const n = _tree.get(path);
      if (n && n.loading) _tree.delete(path);
      _status(e.message, 'error');
    }
    _renderTree();
    _saveDirs();
    return;
  }
  _renderTree();
  await _open(path, _focus, { peek: !!opts.peek });
  if (_phone() || _win?.workspace?.narrow()) _toggleSide(false);
}

function _treeKey(e) {
  const rows = [..._win.tree.querySelectorAll('.cde-row')];
  const at = rows.indexOf(document.activeElement);
  if (at < 0) return;
  const row = rows[at];
  const go = (i) => { const r = rows[Math.max(0, Math.min(rows.length - 1, i))]; if (r) { rows.forEach((x) => { x.tabIndex = -1; }); r.tabIndex = 0; r.focus(); } };
  const { path, type } = row.dataset;
  if (e.key === 'ArrowDown') { e.preventDefault(); go(at + 1); }
  else if (e.key === 'ArrowUp') { e.preventDefault(); go(at - 1); }
  else if (e.key === 'Home') { e.preventDefault(); go(0); }
  else if (e.key === 'End') { e.preventDefault(); go(rows.length - 1); }
  else if (e.key === 'ArrowRight' && type === 'dir' && !_tree.get(path)?.open) { e.preventDefault(); _activate(path, 'dir'); }
  // `B2522`: on an open folder, Right goes to its first child, as in a tree.
  else if (e.key === 'ArrowRight' && type === 'dir') { e.preventDefault(); if (rows[at + 1] && _dir(rows[at + 1].dataset.path) === path) go(at + 1); }
  // Type-ahead: a letter goes to the next row whose name starts with it.
  else if (e.key.length === 1 && /\S/.test(e.key) && !e.ctrlKey && !e.metaKey && !e.altKey) {
    const ch = e.key.toLowerCase();
    const name = (r) => (r.dataset.path.split('/').pop() || '').toLowerCase();
    for (let n = 1; n <= rows.length; n += 1) {
      const i = (at + n) % rows.length;
      if (name(rows[i]).startsWith(ch)) { e.preventDefault(); go(i); break; }
    }
  }
  else if (e.key === 'ArrowLeft') {
    e.preventDefault();
    if (type === 'dir' && _tree.get(path)?.open) _activate(path, 'dir');
    else { const up = _dir(path); const r = rows.find((x) => x.dataset.path === up); if (r) r.focus(); }
  } else if (e.key === 'F2') { e.preventDefault(); _rename(path); }
  else if (e.key === 'Delete') { e.preventDefault(); _delete(path, type); }
  else if (e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10')) {
    e.preventDefault();
    const r = row.getBoundingClientRect();
    _rowMenu(path, type, r.left + 24, r.bottom);
  }
}

function _rowMenu(path, type, x, y) {
  const items = [
    ...(type === 'file' ? [['Open', () => _open(path)], ['Open to the side', () => { _ensureGroups(2); _open(path, 1); }]] : []),
    ['New file here', () => _newEntry('new_file', type === 'dir' ? path : _dir(path))],
    ['New folder here', () => _newEntry('new_folder', type === 'dir' ? path : _dir(path))],
    ['Rename…', () => _rename(path)],
    ['Delete…', () => _delete(path, type)],
    ['Copy path', () => { uiModule.copyToClipboard(`${_project}/${path}`); }],
    [_showAll ? 'Hide ignored files and dotfiles' : 'Show ignored files and dotfiles', () => _setShowAll(!_showAll)],
  ];
  _menu(items, x, y);
}

function _menu(items, x, y) {
  _closeLayer();
  const layer = _win.layer;
  _openLayer(layer);
  layer.classList.add('cde-layer-menu');
  const m = _el('div', 'cde-menu');
  m.setAttribute('role', 'menu');
  for (const [label, run] of items) {
    const b = _el('button', 'cde-menu-item', label);
    b.type = 'button';
    b.setAttribute('role', 'menuitem');
    b.addEventListener('click', () => { _closeLayer(); run(); });
    m.appendChild(b);
  }
  const box = _win.content.getBoundingClientRect();
  m.style.left = `${Math.max(4, Math.min(x - box.left, box.width - 200))}px`;
  m.style.top = `${Math.max(4, Math.min(y - box.top, box.height - 40 * items.length))}px`;
  layer.appendChild(m);
  layer.onpointerdown = (e) => { if (!m.contains(e.target)) _closeLayer(); };
  m.addEventListener('keydown', (e) => {
    const bs = [...m.querySelectorAll('button')];
    const i = bs.indexOf(document.activeElement);
    if (e.key === 'ArrowDown') { e.preventDefault(); bs[(i + 1) % bs.length].focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); bs[(i - 1 + bs.length) % bs.length].focus(); }
    else if (e.key === 'Escape') { e.preventDefault(); _closeLayer(); }
  });
  m.querySelector('button')?.focus();
}

async function _entry(body) {
  return _api('/api/code/entry', { method: 'POST', body: { project: _project, ...body } });
}

async function _newEntry(action, inDir) {
  if (!_project) return _pickProject();
  const dir = inDir !== undefined ? inDir : (_tree.has(_sel) ? _sel : _dir(_sel));
  const got = await _dialog({
    title: action === 'new_file' ? 'New file' : 'New folder',
    fields: [{ name: 'name', label: dir ? `In ${dir}/` : 'In the project folder', value: '', placeholder: action === 'new_file' ? 'name.py, or src/name.py' : 'folder, or a/b/c' }],
    buttons: [{ id: 'ok', label: 'Make it', primary: true }, { id: 'cancel', label: 'Cancel' }],
  });
  const name = got && got.button === 'ok' ? String(got.values.name || '').trim().replace(/^\/+/, '') : '';
  if (!name) return null;
  const path = dir ? `${dir}/${name}` : name;
  try {
    await _entry({ action, path });
  } catch (e) {
    _status(e.message, 'error');
    return null;
  }
  _files = null;
  for (let d = _dir(path); ; d = _dir(d)) {
    if (!_tree.has(d) || !_tree.get(d).open) { try { await _loadDir(d); } catch (_) { break; } }
    _tree.get(d).open = true;
    if (!d) break;
  }
  await _loadDir(_dir(path)).catch(() => {});
  _sel = path;
  _renderTree();
  _saveDirs();
  if (action === 'new_file') await _open(path);
  return path;
}

async function _rename(path) {
  const got = await _dialog({
    title: `Rename ${_base(path)}`,
    fields: [{ name: 'to', label: 'New path, from the project folder', value: path }],
    buttons: [{ id: 'ok', label: 'Rename', primary: true }, { id: 'cancel', label: 'Cancel' }],
  });
  const to = got && got.button === 'ok' ? String(got.values.to || '').trim().replace(/^\/+/, '') : '';
  if (!to || to === path) return;
  try {
    await _entry({ action: 'rename', path, to });
  } catch (e) {
    _status(e.message, 'error');
    return;
  }
  _files = null;
  // Open files under the old name follow it.
  for (const [p, doc] of [..._docs]) {
    if (doc.pseudo) continue;
    if (p !== path && !p.startsWith(`${path}/`)) continue;
    const np = to + p.slice(path.length);
    _docs.delete(p);
    doc.path = np;
    _docs.set(np, doc);
    for (const g of _groups) {
      g.paths = g.paths.map((x) => (x === p ? np : x));
      if (g.active === p) g.active = np;
    }
  }
  for (const k of [..._tree.keys()]) if (k === path || k.startsWith(`${path}/`)) _tree.delete(k);
  _sel = to;
  await Promise.all([_loadDir(_dir(path)).catch(() => {}), _loadDir(_dir(to)).catch(() => {})]);
  _renderTree();
  for (const g of _groups) _renderTabs(g);
  _syncTitle();
  _status(`Renamed to ${to}`, 'ok');
}

async function _delete(path, type) {
  const open = [..._docs.keys()].filter((p) => p === path || p.startsWith(`${path}/`));
  const got = await _dialog({
    title: `Delete ${_base(path)}?`,
    text: type === 'dir'
      ? `The folder ${path} and everything in it is deleted from your workstation. There is no undo.`
      : `${path} is deleted from your workstation. There is no undo.`,
    buttons: [{ id: 'del', label: 'Delete', danger: true }, { id: 'cancel', label: 'Cancel', primary: true }],
  });
  if (!got || got.button !== 'del') return;
  try {
    await _entry({ action: 'delete', path });
  } catch (e) {
    _status(e.message, 'error');
    return;
  }
  _files = null;
  for (const p of open) {
    for (const g of _groups) {
      const i = g.paths.indexOf(p);
      if (i < 0) continue;
      g.paths.splice(i, 1);
      if (g.active === p) { g.active = ''; if (g.paths.length) _show(_groups.indexOf(g), g.paths[Math.max(0, i - 1)]); }
      _renderTabs(g);
    }
    const gone = _docs.get(p);
    if (gone) gone.discard = true;   // `B2443`: writing it out would bring the file back
    _dropDoc(p);
  }
  for (const k of [..._tree.keys()]) if (k === path || k.startsWith(`${path}/`)) _tree.delete(k);
  await _loadDir(_dir(path)).catch(() => {});
  _sel = '';
  _renderTree();
  _syncTitle();
  _status(`Deleted ${path}`, 'ok');
}

/* ───────────── watching the workstation ───────────── */

async function _watchLoop(gen) {
  let since = null;
  let quiet = 0;
  while (gen === _gen && _project) {
    let got;
    try {
      got = await _api('/api/code/watch', { method: 'POST', body: { project: _project, since, wait_ms: WATCH_WAIT_MS } });
    } catch (_) {
      if (gen !== _gen) return;
      quiet = Math.min(30000, quiet ? quiet * 2 : 2000);
      await new Promise((r) => setTimeout(r, quiet));
      continue;
    }
    quiet = 0;
    if (gen !== _gen) return;
    if (!got || got.available === false) return;   // no inotify: the tree is read when shown
    if (since !== null && (got.overflow || (got.events || []).length)) await _changedOutside(got.events || [], !!got.overflow);
    since = got.next;
    // `B2442`: a job the agent started in the background shows as a terminal
    // tab while the window is open, not only when it was first opened.
    if (_term && Date.now() - _jobsAskedAt > JOBS_EVERY_MS) { _jobsAskedAt = Date.now(); _term.attachAll(); }
  }
}

const JOBS_EVERY_MS = 5000;
let _jobsAskedAt = 0;

async function _changedOutside(events, overflow) {
  if (_scm) _scm.changed();
  const dirs = new Set();
  const paths = new Set();
  for (const ev of events) {
    const p = String(ev.path || '');
    if (!p) continue;
    paths.add(p);
    dirs.add(_dir(p));
    if (ev.kind !== 'modified') _files = null;
    if (ev.kind === 'deleted') for (const k of [..._tree.keys()]) if (k === p || k.startsWith(`${p}/`)) _tree.delete(k);
  }
  if (overflow) { _files = null; await _refreshTree(); }
  else {
    const loaded = [...dirs].filter((d) => _tree.has(d));
    await Promise.all(loaded.map((d) => _loadDir(d).catch(() => { _tree.delete(d); })));
    if (loaded.length) _renderTree();
  }
  for (const doc of [..._docs.values()]) {
    if (doc.pseudo || (!overflow && !paths.has(doc.path))) continue;
    await _recheck(doc);
  }
}

/** A file open here changed in the workstation: reload it, or say so. */
async function _recheck(doc) {
  let got;
  try {
    got = await _fetchFile(doc.path);
  } catch (e) {
    if (e.status === 404 || e.status === 400) {
      doc.gone = true;
      for (const g of _groups) if (g.paths.includes(doc.path)) _renderTabs(g);
      _status(`${_base(doc.path)} was deleted or moved in your workstation. Saving puts it back.`, 'warn');
    }
    return;
  }
  doc.gone = false;
  if (doc.kind !== 'text' || got.binary || got.too_large || got.sha256 === doc.sha) return;
  // `B2333`: a live file's outside change is merged into it by the server,
  // and arrives as a change like anyone's.
  if (doc.live && doc.live.isLive()) { doc.sha = got.sha256; return; }
  // `B2331`: the agent whose tool wrote it, when its checkpoint names one.
  const who = _presence ? _presence.writer(doc.path) || _presence.writer(_relPath(doc.path))
    || ((await _presence.refresh()) && _presence.writer(doc.path)) : '';
  const what = who ? `${who} changed ${_base(doc.path)}` : `${_base(doc.path)} changed in your workstation`;
  if (!_dirty(doc)) {
    _replaceText(doc, got.text, got.sha256);
    _status(`${what} and it was reloaded`);
  } else {
    doc.stale = true;
    _status(`${what}. Saving will ask what to keep.`, 'warn');
  }
}

/* ───────────── find in files ───────────── */

function _renderSearch() {
  const box = _win.search;
  if (box.dataset.built) { _renderResults(); return; }
  box.dataset.built = '1';
  const form = _el('form', 'cde-search-form');
  const q = _el('input', 'cde-input');
  q.type = 'search';
  q.placeholder = 'Find in files';
  q.setAttribute('aria-label', 'Find in files');
  q.value = _searchState.query;
  const row = _el('div', 'cde-search-opts');
  const mk = (label, key) => {
    const l = _el('label', 'cde-check');
    const c = _el('input');
    c.type = 'checkbox';
    c.checked = !!_searchState[key];
    c.addEventListener('change', () => { _searchState[key] = c.checked; });
    l.appendChild(c);
    l.appendChild(_el('span', '', label));
    return l;
  };
  row.appendChild(mk('Match case', 'sensitive'));
  row.appendChild(mk('Regular expression', 'regex'));
  const globs = _el('input', 'cde-input');
  globs.type = 'text';
  globs.placeholder = 'Files to include, e.g. *.py, !tests/**';
  globs.setAttribute('aria-label', 'Files to include');
  globs.value = _searchState.globs;
  const rep = _el('input', 'cde-input');
  rep.type = 'text';
  rep.placeholder = 'Replace with';
  rep.setAttribute('aria-label', 'Replace with');
  rep.value = _searchState.replace;
  const acts = _el('div', 'cde-search-acts');
  const go = _el('button', 'cde-btn cde-btn-primary', 'Find');
  go.type = 'submit';
  acts.appendChild(go);
  acts.appendChild(_btn('Replace all', () => { _searchState.replace = rep.value; _replaceInFiles(); }));
  form.appendChild(q);
  form.appendChild(row);
  form.appendChild(globs);
  form.appendChild(rep);
  form.appendChild(acts);
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    _searchState.query = q.value;
    _searchState.globs = globs.value;
    _searchState.replace = rep.value;
    _findInFiles();
  });
  // `B2522`: not a live region: only the count is said (in `_renderResults`),
  // not every hit.
  const results = _el('div', 'cde-results');
  box.appendChild(form);
  box.appendChild(results);
  _renderResults();
}

function _globs() {
  return _searchState.globs.split(',').map((s) => s.trim()).filter(Boolean).slice(0, 50);
}

async function _findInFiles() {
  if (!_project || !_searchState.query) return;
  const box = _win.search.querySelector('.cde-results');
  box.textContent = 'Searching…';
  try {
    _searchState.results = await _api('/api/code/search', {
      method: 'POST',
      body: { project: _project, action: 'text', query: _searchState.query, regex: _searchState.regex,
        case: _searchState.sensitive ? 'sensitive' : 'smart', globs: _globs() },
    });
  } catch (e) {
    _searchState.results = null;
    box.textContent = e.message;
    return;
  }
  _renderResults();
}

function _renderResults() {
  const box = _win.search.querySelector('.cde-results');
  if (!box) return;
  box.textContent = '';
  const r = _searchState.results;
  if (!r) return;
  const by = new Map();
  for (const m of r.matches || []) {
    if (!by.has(m.path)) by.set(m.path, []);
    by.get(m.path).push(m);
  }
  const n = (r.matches || []).length;
  let head = n ? `${n.toLocaleString()} ${n === 1 ? 'result' : 'results'} in ${by.size} ${by.size === 1 ? 'file' : 'files'}` : 'No results.';
  if (r.truncated) head += ' (the first ones; narrow the search for the rest)';
  box.appendChild(_el('p', 'cde-results-h', head));
  _announce(head);
  if (r.engine === 'walk') box.appendChild(_el('p', 'cde-results-note', 'Searched without the project’s ignore rules: ripgrep and git were not found in the workstation.'));
  const re = E.searchPattern(_searchState.query, { regex: _searchState.regex, caseMode: _searchState.sensitive ? 'sensitive' : 'smart' });
  for (const [path, list] of by) {
    const det = _el('details', 'cde-hit-file');
    det.open = true;
    const sum = _el('summary', 'cde-hit-path');
    sum.appendChild(_el('span', 'cde-hit-name', _base(path)));
    sum.appendChild(_el('span', 'cde-hit-dir', _dir(path)));
    sum.appendChild(_el('span', 'cde-hit-n', String(list.length)));
    det.appendChild(sum);
    for (const m of list) {
      const b = _el('button', 'cde-hit');
      b.type = 'button';
      b.appendChild(_el('span', 'cde-hit-line', String(m.line)));
      const t = _el('span', 'cde-hit-text');
      const text = String(m.text || '');
      let len = 0;
      if (re) { re.lastIndex = 0; const hit = re.exec(text.slice(Math.max(0, m.col - 1))); if (hit && hit.index === 0) len = hit[0].length; }
      const at = Math.max(0, m.col - 1);
      t.appendChild(document.createTextNode(text.slice(Math.max(0, at - 40), at)));
      t.appendChild(_el('mark', '', text.slice(at, at + Math.max(len, 1))));
      t.appendChild(document.createTextNode(text.slice(at + Math.max(len, 1))));
      b.appendChild(t);
      b.setAttribute('aria-label', `${path}, line ${m.line}: ${text.trim().slice(0, 120)}`);
      b.addEventListener('click', async () => {
        const doc = await _open(path);
        if (!doc || doc.kind !== 'text') return;
        const g = _groups[_focus];
        if (!g || !g.view) return;
        const marked = E.markRanges(_cm, g.view, { id: 'search', ranges: [{ line: m.line, col: m.col, endLine: m.line, endCol: m.col + Math.max(len, 1) }] });
        if (marked) g.view.dispatch({ selection: { anchor: marked[0].from, head: marked[0].to } });
        g.view.focus();
      });
      det.appendChild(b);
    }
    box.appendChild(det);
  }
}

async function _replaceInFiles() {
  const r = _searchState.results;
  if (!_project || !_searchState.query || !r || !(r.matches || []).length) {
    _status('Find first, then replace what it found.', 'warn');
    return;
  }
  const paths = [...new Set(r.matches.map((m) => m.path))];
  const got = await _dialog({
    title: 'Replace in files?',
    text: `Every “${_searchState.query}” in ${paths.length} ${paths.length === 1 ? 'file' : 'files'} becomes “${_searchState.replace}”. Files open here change in the editor and wait for you to save; the rest are saved now.`,
    buttons: [{ id: 'go', label: 'Replace all', primary: true }, { id: 'cancel', label: 'Cancel' }],
  });
  if (!got || got.button !== 'go') return;
  const opts = { regex: _searchState.regex, caseMode: _searchState.sensitive ? 'sensitive' : 'smart' };
  let count = 0;
  let saved = 0;
  let held = 0;
  const failed = [];
  for (const path of paths) {
    const doc = _docs.get(path);
    if (doc && doc.kind === 'text') {
      const st = _textState(doc);
      const out = E.replaceAllIn(st.doc.toString(), _searchState.query, _searchState.replace, opts);
      if (!out.count) continue;
      const gi = _groups.findIndex((g) => g.active === path && g.view);
      const spec = { changes: { from: 0, to: st.doc.length, insert: out.text } };
      if (gi >= 0) _groups[gi].view.dispatch(spec);
      else {
        const i = doc.ed.findIndex((x) => x);
        const tr = doc.ed[i].state.update(spec);
        doc.ed[i].state = tr.state;
        _changed(doc, i, { transactions: [tr], changes: tr.changes });
      }
      count += out.count;
      held += 1;
      continue;
    }
    try {
      const f = await _fetchFile(path);
      if (f.binary || f.too_large) continue;
      const out = E.replaceAllIn(f.text, _searchState.query, _searchState.replace, opts);
      if (!out.count) continue;
      await _api('/api/code/file', { method: 'POST', body: { project: _project, path, text: out.text, base: f.sha256 } });
      count += out.count;
      saved += 1;
    } catch (e) {
      failed.push(path);
    }
  }
  let msg = `Replaced ${count.toLocaleString()} in ${saved + held} ${saved + held === 1 ? 'file' : 'files'}`;
  if (held) msg += `; ${held} open ${held === 1 ? 'file waits' : 'files wait'} for you to save`;
  if (failed.length) msg += `; ${failed.length} could not be changed (${failed.slice(0, 3).join(', ')})`;
  _status(msg, failed.length ? 'warn' : 'ok');
  _findInFiles();
}

/* ───────────── palette: quick open, commands, go to line ───────────── */

async function _fileList() {
  if (_files) return _files;
  // `B2603`: the workstation's whole cap (`SEARCH_MAX_FILES`), so every file of a
  // 100,000-file project can be found by name, not the first 50,000.
  const got = await _api('/api/code/search', { method: 'POST', body: { project: _project, action: 'files', max_results: 200000 } });
  _files = got.files || [];
  return _files;
}

/** The focused editor's file and selected lines, for "ask about selection". */
function _selection() {
  const g = _groups[_focus];
  const doc = g && _docs.get(g.active);
  if (!g || !g.view || !doc || doc.kind !== 'text') return null;
  const { from, to } = g.view.state.selection.main;
  const a = g.view.state.doc.lineAt(from).number;
  // A selection that ends at a line's start does not take that line.
  const endLine = g.view.state.doc.lineAt(to);
  const b = to > from && endLine.from === to ? Math.max(a, endLine.number - 1) : endLine.number;
  return { path: doc.path, from: a, to: b, empty: from === to };
}

/** The agent (or a restore) changed files: the tree, the quick-open list and
 *  every open file that is not being edited follow. `paths` null is "any". */
async function _changedByAgent(paths) {
  if (!_win || !_project) return;
  if (_follow && paths && paths.length) _follow.agentWrote(_relPath(paths[paths.length - 1]));
  _files = null;
  if (_scm) _scm.changed();
  _pendingSoon();
  if (_term) _term.attachAll();   // `B2442`: a background job it started shows as a tab
  try { await _refreshTree(); } catch (_) { /* the watch loop catches up */ }
  for (const doc of [..._docs.values()]) {
    if (doc.kind !== 'text') continue;
    if (paths && !paths.includes(doc.path)) continue;
    await _recheck(doc);
  }
}

/* ───────────── alongside or watching, and Ctrl+K (`code-ide` P15) ───────────── */

/** A Ctrl+K edit's writer on the pending list, before the model's name. */
const INLINE_BY = 'inline:';

/** Work alongside the agent, or watch it and follow its changes. */
function _setMode(mode) {
  if (_follow) {
    if (_follow.mode() === mode && mode === 'watch') _follow.resume();
    else _follow.setMode(mode);
  }
  if (_settings.follow_mode !== mode) _saveSettings({ ..._settings, follow_mode: mode });
}

function _flipMode() {
  const now = _follow ? _follow.mode() : _settings.follow_mode;
  _setMode(now === 'watch' ? 'alongside' : 'watch');
}

function _paintMode() {
  const b = _win && _win.modeBtn;
  if (!b) return;
  const watch = _follow ? _follow.mode() === 'watch' : _settings.follow_mode === 'watch';
  const on = !!(_follow && _follow.following());
  _put(b, watch ? (on ? 'Watching' : 'Watching, paused') : 'Alongside');
  _attr(b, 'aria-pressed', String(watch));
  if (b.classList.contains('is-on') !== watch) b.classList.toggle('is-on', watch);
  const title = watch
    ? (on ? 'Watching the agent: the editor follows its changes. Type to take over. Click to work alongside.'
      : 'You typed, so the editor stopped following. Ctrl+Alt+F follows again. Click to work alongside.')
    : 'Working alongside the agent: its changes wait for you where they land. Click to watch it instead.';
  _prop(b, 'title', title);
}

/** The model Ctrl+K uses: the one picked in the Code chat. */
function _inlineModel() {
  const m = _chat && _chat.model ? _chat.model() : null;
  return m && m.model && m.endpoint_id ? m : null;
}

function _inlineHere() {
  const g = _groups[_focus];
  const doc = g && _docs.get(g.active);
  if (!doc || doc.kind !== 'text' || !g.view) { _status('Open a file to edit it with the model.', 'warn'); return; }
  _inlineAt(doc, g.view);
}

/** Ctrl+K: ask the model to change the picked lines (or write new ones at the cursor). */
function _inlineAt(doc, view) {
  if (!_project) return true;
  const m = _inlineModel();
  if (!m) { _status('Pick a model in the agent panel first (Ctrl+Alt+I): Ctrl+K uses it.', 'warn'); return true; }
  const range = IN.pickRange(view.state);
  const ctx = IN.context(view.state, range);
  const st = view.state.doc;
  const la = st.lineAt(range.from).number;
  const lb = st.lineAt(range.to).number;
  const name = _base(doc.path);
  const lines = range.empty ? `New code at line ${la} of ${name}` : la === lb ? `Line ${la} of ${name}` : `Lines ${la}–${lb} of ${name}`;
  const c = view.coordsAtPos(range.from) || { left: 80, bottom: 120 };
  IN.openAskBox({
    host: _win.content,
    at: { left: c.left, top: c.bottom + 4 },
    model: m.model,
    lines,
    on: {
      send: async (ask) => {
        const got = await _api('/api/code/inline', { method: 'POST', body: {
          project: _project, path: doc.path, endpoint_id: m.endpoint_id, model: m.model, ask, ...ctx,
        } });
        _inlineAsks.set(doc.path, ask);
        await _inlinePut(doc, view, range, ctx.text, got);
      },
    },
  });
  return true;
}

/** Put the model's text in as a pending change over the file as it was. */
async function _inlinePut(doc, view, range, was, got) {
  const base = view.state.doc.toString();
  const at = IN.findAgain(view.state, range, was);
  if (!at) throw new Error('Those lines changed while the model worked. Press Ctrl+K again.');
  let text = String(got.text || '');
  if (was.endsWith('\n') && !text.endsWith('\n')) text += '\n';
  if (text === was) { _status(`${got.model} left the lines as they were.`); return; }
  view.dispatch(IN.applySpec(_cm, at, text));
  if (doc.live) await doc.live.save();
  else await _save(doc);
  await _api('/api/code/pending/inline', { method: 'POST', body: { project: _project, path: doc.path, base, model: got.model } });
  await _loadPending();
  _status(`${got.model} changed ${_base(doc.path)}: accept it (Ctrl+Alt+Y) or deny it and say why (Ctrl+Alt+N).`, 'ok');
}

/** A Ctrl+K change denied with a reason: the model writes those lines again. */
async function _inlineRevise(doc, view, chunk, reason, agent) {
  const m = _inlineModel();
  if (!m) throw new Error('Pick a model in the agent panel first: the reason goes back to it.');
  const lines = PD.chunkLines(_cm, view.state, chunk);
  const res = await _api('/api/code/pending/deny', { method: 'POST', body: {
    project: _project, path: doc.path, reason, lines: { from: lines.from, to: lines.to }, removed: lines.removed, agent,
  } });
  _pending.asks.push(res.ask);
  const range = { from: chunk.fromB, to: Math.min(chunk.toB, view.state.doc.length) };
  const denied = view.state.sliceDoc(range.from, range.to);
  const ctx = IN.context(view.state, range);
  const got = await _api('/api/code/inline', { method: 'POST', body: {
    project: _project, path: doc.path, endpoint_id: m.endpoint_id, model: m.model,
    ask: _inlineAsks.get(doc.path) || 'Write this part again so it does what the file needs here.',
    text: lines.removed, before: ctx.before, after: ctx.after, denied, reason,
  } });
  await _inlinePut(doc, view, range, denied, got);
  _paintPending();
}

/* ───────────── git: the gutter's base and blame (P5) ───────────── */

/** The file as the index has it, for the change gutter; null when git does not track it. */
async function _loadBase(doc) {
  if (!_project || doc.kind !== 'text') return;
  const gen = _gen;
  let base = null;
  try {
    base = (await _api(`/api/code/git/base?project=${_q(_project)}&path=${_q(doc.path)}`)).base;
  } catch (_) { base = null; }   // no repository, or the workstation away: no marks
  if (gen !== _gen || _docs.get(doc.path) !== doc) return;
  doc.base = typeof base === 'string' ? base : null;
  const effects = E.gitField(_cm).setBase.of(doc.base);
  for (let i = 0; i < _groups.length; i += 1) {
    const e = doc.ed[i];
    if (!e) continue;
    const g = _groups[i];
    if (g.active === doc.path && g.view) g.view.dispatch({ effects });
    else e.state = e.state.update({ effects }).state;
  }
}

/** A stage, unstage or commit moved the index: the gutter compares against it again. */
function _indexChanged(paths) {
  for (const doc of _docs.values()) if (doc.kind === 'text' && (!paths || paths.includes(doc.path))) _loadBase(doc);
}

/** Who last changed the cursor's line, beside it, until the next edit. */
async function _toggleBlame() {
  const g = _groups[_focus];
  const doc = g && _docs.get(g.active);
  if (!g || !g.view || !doc || doc.kind !== 'text') { _status('Open a file to blame first.', 'warn'); return; }
  const F = E.gitField(_cm);
  if (g.view.state.field(F.blameField).data) { g.view.dispatch({ effects: F.setBlame.of(null) }); return; }
  if (_dirty(doc)) { _status('Save the file first: blame reads it as it is saved.', 'warn'); return; }
  try {
    const got = await _api(`/api/code/git/blame?project=${_q(_project)}&path=${_q(doc.path)}`);
    if (g.active === doc.path && g.view) g.view.dispatch({ effects: F.setBlame.of(got) });
    _status('Blame is on: the current line says who last changed it. Typing turns it off.');
  } catch (e) {
    _status(e.message, 'error');
  }
}

async function _checkpointNow() {
  if (!_project) { _status('Open a project first.', 'warn'); return; }
  try {
    const got = await _api('/api/code/checkpoints', { method: 'POST', body: { project: _project, label: 'saved by you' } });
    _status(got.unchanged ? 'Nothing changed since the last checkpoint.' : 'Checkpoint recorded. Review changes lists it.', 'ok');
  } catch (e) {
    _status(e.message, 'error');
  }
}

// ── language servers (`code-ide` P6) ────────────────────────────────────────
// One server per project and language runs in the workstation
// (`src/code_lsp.py`); the agent's `lsp` tool asks the same one, so the
// editor's squiggles and what the agent is told agree. The server never
// writes a file: a rename or a fix comes back as edits, applied here to the
// open documents (undoable) and through `/lsp/apply` (with a checkpoint) to
// the closed ones.

/** Whether a found server reads this file, by its name or ending. */
/** `B2581`: the name of the language server a file gets, for the status bar. */
function _lspName(path) {
  const base = _base(path);
  const dot = base.lastIndexOf('.');
  return _lspNames.get(base) || (dot > 0 ? _lspNames.get(base.slice(dot).toLowerCase()) : '') || '';
}

function _lspFor(path) {
  if (!_lspEnds || !path) return false;
  const base = _base(path);
  const dot = base.lastIndexOf('.');
  return _lspEnds.has(base) || (dot > 0 && _lspEnds.has(base.slice(dot).toLowerCase()));
}

async function _loadLsp(gen) {
  try {
    const got = await _api(`/api/code/lsp/servers?project=${_q(_project)}`);
    if (gen !== _gen) return;
    const ends = new Set();
    _lspNames = new Map();
    for (const s of got.servers || []) if (s.found) for (const e of s.extensions || []) { ends.add(e); _lspNames.set(e, s.name); }
    _lspEnds = ends;
  } catch (_) {
    if (gen === _gen) _lspEnds = new Set();
  }
}

/** Lay `effects(doc)` on every editor state the file has, shown or not. */
function _dispatchToDoc(path, effects) {
  const doc = _docs.get(path);
  if (!doc || doc.kind !== 'text') return;
  for (let gi = 0; gi < _groups.length; gi += 1) {
    if (!doc.ed[gi]) continue;
    const g = _groups[gi];
    if (g.active === path && g.view) g.view.dispatch({ effects });
    else doc.ed[gi].state = doc.ed[gi].state.update({ effects }).state;
  }
}

function _paintBreakpoints(path, list) {
  _dispatchToDoc(path, [E.debugField(_cm).setBreakpoints.of(list || [])]);
}

function _paintStop(path, line) {
  const was = _stopAt;
  _stopAt = path ? { path, line } : null;
  if (was && (!path || was.path !== path)) _dispatchToDoc(was.path, [E.debugField(_cm).setStop.of(null)]);
  if (path) _dispatchToDoc(path, [E.debugField(_cm).setStop.of(line)]);
}

function _cursorAt() {
  const g = _groups[_focus];
  const doc = g && _docs.get(g.active);
  if (!g || !g.view || !doc || doc.kind !== 'text') return null;
  return { path: doc.path, line: g.view.state.doc.lineAt(g.view.state.selection.main.head).number };
}

function _lspBridge(doc) {
  const ask = (action, body = {}) => _api('/api/code/lsp/request', {
    method: 'POST', body: { project: _project, path: doc.path, action, ...body },
  });
  return {
    ask,
    sync: (text) => _api('/api/code/lsp/sync', { method: 'POST', body: { project: _project, path: doc.path, text } }),
    definition: (view, at, kind = 'definition') => _lspAct(view, kind, doc, at),
    references: (view, at) => _lspAct(view, 'references', doc, at),
    rename: (view, at) => _lspAct(view, 'rename', doc, at),
    format: (view) => _lspAct(view, 'format', doc),
    quickFix: (view, at) => _lspAct(view, 'quickFix', doc, at),
    // `code-ide` P39: a smart is drawn while its setting is on; the two that
    // cover a whole screen of text are left off for a file too large for the extras.
    on: (feature) => !!_settings[feature]
      && !(doc.saidLarge && (feature === 'semantic_colours' || feature === 'inlay_hints')),
  };
}

function _activeDoc() {
  const g = _groups[_focus];
  const doc = g && _docs.get(g.active);
  return doc && doc.kind === 'text' ? { doc, view: g.view } : null;
}

/** Design edits the visible source file too: keep its shared-file controls
 *  when focus moves from the source into the palette or properties. */
function _workspaceDoc() {
  const active = _activeDoc();
  if (active) return active;
  const design = _docs.get(_groups[_focus]?.active);
  if (design?.kind !== 'design') return null;
  const doc = _docs.get(design.of), view = _sourceView(design.of);
  return doc?.kind === 'text' && view ? { doc, view } : null;
}

/** Ask the server about the place at the cursor, or say why it cannot. */
async function _lspAsk(view, action, doc, at, extra = {}) {
  if (!_lspFor(doc.path)) {
    _status(`No language server reads ${_base(doc.path)} in this workstation (open Problems for the list)`, 'warn');
    return null;
  }
  const pos = at === undefined ? view.state.selection.main.head : at;
  try {
    return await _api('/api/code/lsp/request', { method: 'POST', body: {
      project: _project, path: doc.path, action, text: view.state.doc.toString(),
      position: LS.toPosition(view.state.doc, pos), ...extra,
    } });
  } catch (e) {
    _status(e.message, 'error');
    return null;
  }
}

async function _lspAct(view, action, doc = null, at = undefined) {
  if (!doc) {
    const a = _activeDoc();
    if (!a) return;
    doc = a.doc;
    view = view || a.view;
  }
  // The keys hand in `{text, position}`; the window's own callers an offset.
  if (at && typeof at === 'object') at = LS.toOffset(view.state.doc, at.position);
  if (action === 'rename') return _lspRename(view, doc, at);
  if (action === 'quickFix') return _lspQuickFix(view, doc, at);
  if (action === 'format') {
    const got = await _lspAsk(view, 'format', doc, 0);
    if (!got) return;
    try { view.dispatch({ changes: LS.changesFor(view.state.doc, got.edits || []) }); } catch (e) { _status(e.message, 'error'); return; }
    _status((got.edits || []).length ? `Formatted by ${got.server}` : `${got.server} changed nothing`, 'ok');
    return;
  }
  const got = await _lspAsk(view, action, doc, at);
  if (!got) return;
  const what = LIST_WORDS[action] || action.replace(/_/g, ' ');
  const locs = action.endsWith('_calls') ? (got.calls || []) : action.endsWith('types') ? (got.types || [])
    : (got.locations || []);
  if (!locs.length) { _status(`${got.server} found no ${what}`, ''); return; }
  // A list is a list even of one: the person asked who calls it, not to be taken there.
  if (locs.length === 1 && !LIST_WORDS[action]) { _lspGoto(locs[0]); return; }
  _palette('', async (q) => locs
    .filter((l) => !q || `${l.name || ''} ${l.path}`.toLowerCase().includes(q.toLowerCase()))
    .map((l) => ({ label: l.name ? `${l.name}  ${_base(l.path)}` : _base(l.path),
      detail: `${l.inside === false ? '(outside the project) ' : ''}${l.path}:${((l.range || {}).start || {}).line + 1}`,
      run: () => _lspGoto(l) })), `${locs.length} ${what} — type to narrow`);
}

/** What a list of the server's answers is called (`code-ide` P39: calls made, and the type tree). */
const LIST_WORDS = { references: 'references', incoming_calls: 'callers', outgoing_calls: 'calls made',
  supertypes: 'supertypes', subtypes: 'subtypes' };

/** Open a location the server gave, at its place. */
async function _lspGoto(loc) {
  if (loc.inside === false) { _status(`${loc.path} is outside the project, so it does not open here`, 'warn'); return; }
  const got = await _viewFor(loc.path);
  if (!got) return;
  const at = LS.toOffset(got.view.state.doc, (loc.range || {}).start);
  got.view.dispatch({ selection: { anchor: at }, effects: _cm.view.EditorView.scrollIntoView(at, { y: 'center' }) });
  got.view.focus();
}

/** Apply a server's edits to one open document, as one undoable change. */
function _editOpen(doc, edits) {
  const st = _textState(doc);
  if (!st) return false;
  const changes = LS.changesFor(st.doc, edits);
  for (let i = 0; i < _groups.length; i += 1) {
    const g = _groups[i];
    if (g.active === doc.path && g.view && doc.ed[i]) { g.view.dispatch({ changes }); return true; }
  }
  for (let h = 0; h < doc.ed.length; h += 1) {
    if (doc.ed[h]) doc.ed[h].state = doc.ed[h].state.update({ changes, annotations: _sync.of(true) }).state;
  }
  _paintDirty(doc);
  return true;
}

/** A WorkspaceEdit (`{files, skipped}`): open files edited in place, the
 * others written in the workstation behind one checkpoint. */
async function _applyEdit(edit, label) {
  const files = edit.files || {};
  const closed = {};
  let open = 0;
  for (const [path, edits] of Object.entries(files)) {
    const doc = _docs.get(path);
    if (doc && doc.kind === 'text') { _editOpen(doc, edits); open += 1; } else closed[path] = edits;
  }
  let written = 0;
  if (Object.keys(closed).length) {
    const got = await _api('/api/code/lsp/apply', { method: 'POST', body: { project: _project, files: closed, label } });
    written = (got.changed || []).length;
    if (_scm) _scm.changed();
  }
  const skipped = (edit.skipped || []).length;
  const parts = [];
  if (open) parts.push(`${open} open file${open === 1 ? '' : 's'} changed (unsaved)`);
  if (written) parts.push(`${written} other file${written === 1 ? '' : 's'} written, with a checkpoint`);
  if (skipped) parts.push(`${skipped} change${skipped === 1 ? '' : 's'} outside the project left alone`);
  return parts.join('; ');
}

async function _lspRename(view, doc, at) {
  const pos = at === undefined ? view.state.selection.main.head : at;
  const word = view.state.wordAt(pos);
  const old = word ? view.state.sliceDoc(word.from, word.to) : '';
  const answer = await _dialog({
    title: 'Rename symbol', text: old ? `Every use of ${old} the language server knows of is renamed.` : '',
    fields: [{ name: 'to', label: 'New name', value: old }],
    buttons: [{ id: 'ok', label: 'Rename', primary: true }, { id: 'no', label: 'Cancel' }],
  });
  if (!answer || answer.button !== 'ok' || !answer.values.to.trim() || answer.values.to.trim() === old) { view.focus(); return; }
  const got = await _lspAsk(view, 'rename', doc, pos, { new_name: answer.values.to.trim() });
  if (!got) return;
  if (!Object.keys(got.files || {}).length) { _status(`${got.server} found nothing to rename there`, 'warn'); return; }
  const label = `rename ${old || 'symbol'} to ${answer.values.to.trim()}`;
  if (_settings.refactor_preview) { await _previewEdit(got, label, 'Renamed'); return; }
  try {
    const said = await _applyEdit(got, label);
    _status(`Renamed: ${said}`, 'ok');
  } catch (e) { _status(e.message, 'error'); }
  view.focus();
}

async function _lspQuickFix(view, doc, at) {
  const sel = view.state.selection.main;
  const from = at === undefined ? sel.from : at;
  const to = at === undefined ? sel.to : at;
  const got = await _lspAsk(view, 'code_actions', doc, from, {
    range: { start: LS.toPosition(view.state.doc, from), end: LS.toPosition(view.state.doc, to) },
  });
  if (!got) return;
  const acts = (got.actions || []).filter((a) => Object.keys(a.files || {}).length);
  if (!acts.length) { _status(`${got.server} has no fix to offer there`, ''); return; }
  acts.sort((a, b) => Number(b.preferred) - Number(a.preferred));
  _palette('', async (q) => acts
    .filter((a) => !q || a.title.toLowerCase().includes(q.toLowerCase()))
    .map((a) => ({ label: a.title, detail: a.preferred ? 'preferred' : (a.kind || ''), run: async () => {
      // `B2588`: a refactor, or a fix that reaches other files, is read before it is applied.
      if (_settings.refactor_preview && SM.wantsPreview(a, doc.path)) { await _previewEdit(a, a.title, a.title); return; }
      try { _status(`${a.title}: ${await _applyEdit(a, a.title)}`, 'ok'); } catch (e) { _status(e.message, 'error'); }
    } })), 'Quick fix — type to narrow');
}

/* ───────────── the refactor preview (`code-ide` P39, `B2588`) ───────────── */

let _refactorN = 0;

/** Open a tab with each file `edit` changes, before and after; nothing changes until Apply. */
async function _previewEdit(edit, label, done) {
  const texts = {};
  for (const path of Object.keys(edit.files || {})) {
    const d = _docs.get(path);
    const st = d && d.kind === 'text' ? _textState(d) : null;
    if (st) { texts[path] = st.doc.toString(); continue; }
    try {
      const got = await _fetchFile(path);
      if (!got.binary && !got.too_large) texts[path] = String(got.text);
    } catch (_) { /* said in the preview: "Could not be read." */ }
  }
  _refactorN += 1;
  const key = `refactor:${_refactorN}`;
  _docs.set(key, { path: key, kind: 'refactor', pseudo: true, ed: [], size: 0, edit, label, done,
    files: SM.previewFiles(edit, texts), mvs: [] });
  _show(_focus, key);
}

function _paintRefactor(rdoc, box) {
  for (const mv of rdoc.mvs) mv.destroy();
  rdoc.mvs = [];
  const files = rdoc.files;
  const broken = files.filter((f) => f.error);
  const head = _el('div', 'cde-refactor-head');
  head.appendChild(_el('p', 'cde-refactor-note', `${rdoc.label}: ${SM.previewSummary(files)}.`
    + (broken.length ? ` ${broken.length} file${broken.length === 1 ? '' : 's'} could not be worked out, so nothing can be applied.`
      : ' Left: the file now. Right: after. Open files change unsaved, so Ctrl+Z takes it back; the others are written with a checkpoint.')));
  const apply = _btn('Apply', () => _applyPreview(rdoc), 'cde-btn-primary cde-refactor-apply');
  apply.disabled = !!broken.length || !files.length || !!rdoc.applied;
  const cancel = _btn(rdoc.applied ? 'Close' : 'Cancel', () => _closePseudo(rdoc.path), 'cde-refactor-cancel');
  head.append(apply, cancel);
  box.appendChild(head);
  const list = _el('div', 'cde-refactor-files');
  const ro = [E.pantheonTheme(_cm), _cm.view.lineNumbers(), _cm.state.EditorState.readOnly.of(true),
    _cm.view.EditorView.editable.of(false)];
  for (const f of files) {
    const sec = _el('details', 'cde-refactor-file');
    sec.open = files.length <= 6;
    const sum = _el('summary', 'cde-refactor-sum');
    sum.append(_fileIcon(f.path, 14), _el('span', 'cde-refactor-path', f.path),
      _el('span', 'cde-refactor-n', f.error || `${f.edits} change${f.edits === 1 ? '' : 's'}`));
    sec.appendChild(sum);
    const host = _el('div', 'cde-merge cde-refactor-diff');
    sec.appendChild(host);
    const draw = () => {
      if (host.firstChild || f.error) return;
      const lang = E.languageFor(_cm, f.path).extension;
      rdoc.mvs.push(new _cm.merge.MergeView({
        a: { doc: f.before, extensions: [...ro, lang] }, b: { doc: f.after, extensions: [...ro, lang] },
        parent: host, highlightChanges: true, gutter: true, collapseUnchanged: { margin: 2, minSize: 5 },
      }));
    };
    // Drawn when opened: a rename across a hundred files builds only what is read.
    sec.addEventListener('toggle', () => { if (sec.open) draw(); });
    if (sec.open) draw();
    list.appendChild(sec);
  }
  box.appendChild(list);
}

/** Close a tab that is not a file, in every group that shows it. */
async function _closePseudo(path) {
  for (let gi = _groups.length - 1; gi >= 0; gi -= 1) if (_groups[gi] && _groups[gi].paths.includes(path)) await _closeTab(gi, path);
}

/** Apply a preview's edits, if no file it covers changed since it was drawn. */
async function _applyPreview(rdoc) {
  if (rdoc.applied) return;
  for (const f of rdoc.files) {
    const d = _docs.get(f.path);
    const st = d && d.kind === 'text' ? _textState(d) : null;
    if (st && st.doc.toString() !== f.before) {
      _status(`${_base(f.path)} changed since the preview, so nothing was applied; ask again`, 'error');
      return;
    }
  }
  try {
    const said = await _applyEdit(rdoc.edit, rdoc.label);
    rdoc.applied = true;
    _status(`${rdoc.done}: ${said}`, 'ok');
    _closePseudo(rdoc.path);
  } catch (e) { _status(e.message, 'error'); }
}

/** The file's symbols (`@` in the palette) or the project's (`#`), as palette items. */
let _symCache = null;
async function _symbolItems(kind, q) {
  const a = _activeDoc();
  if (kind === 'file') {
    if (!a) return [{ label: 'Open a file first', detail: '', run: () => {} }];
    const key = `${a.doc.path}\u0000${a.view.state.doc.length}`;
    if (!_symCache || _symCache.key !== key) {
      const got = await _lspAsk(a.view, 'symbols', a.doc, 0);
      if (!got) return [{ label: `No language server reads ${_base(a.doc.path)}`, detail: '', run: () => {} }];
      _symCache = { key, syms: got.symbols || [] };
    }
    return _symCache.syms
      .filter((s) => !q || s.name.toLowerCase().includes(q.toLowerCase()) || E.fuzzyScore(q, s.name) >= 0)
      .map((s) => ({ label: `${'\u00a0\u00a0'.repeat(s.depth || 0)}${s.name}`, detail: s.kind,
        run: () => _lspGoto({ path: a.doc.path, range: s.range }) }));
  }
  if (!_project) return [{ label: 'Open a project first', detail: '', run: () => _pickProject() }];
  const path = a && _lspFor(a.doc.path) ? a.doc.path : [..._docs.keys()].find((p) => _lspFor(p)) || '';
  if (!path) return [{ label: 'Open a file a language server reads; the search goes to its server', detail: '', run: () => {} }];
  if (!q) return [{ label: 'Type part of a name', detail: '', run: () => {} }];
  await new Promise((r) => setTimeout(r, 180));     // typing settles before the server is asked
  try {
    const got = await _api('/api/code/lsp/request', { method: 'POST', body: { project: _project, path, action: 'workspace_symbols', query: q } });
    return (got.symbols || []).slice(0, 200).map((s) => ({ label: s.name,
      detail: `${s.kind} · ${s.path || ''}${s.container ? ` · ${s.container}` : ''}`,
      run: () => _lspGoto(s) }));
  } catch (e) { return [{ label: e.message, detail: '', run: () => {} }]; }
}

function _symbolsInFile() { _symCache = null; return _palette('@'); }
function _symbolsInProject() { return _palette('#'); }

async function _restartLsp() {
  if (!_project) return;
  try {
    await _api('/api/code/lsp/restart', { method: 'POST', body: { project: _project } });
    _lspEnds = null;
    await _loadLsp(_gen);
    _refreshSmarts();
    _status('Language servers restarted; they start again as files are opened', 'ok');
  } catch (e) { _status(e.message, 'error'); }
}

/** What the servers report, as it changes, for the Problems tab. */
async function _problemsLoop(gen) {
  let since = 0;
  let quiet = 0;
  while (gen === _gen && _project) {
    let got;
    try {
      got = await _api(`/api/code/lsp/problems?project=${_q(_project)}&since=${since}&wait_ms=20000`);
    } catch (_) {
      if (gen !== _gen) return;
      quiet = Math.min(60000, quiet ? quiet * 2 : 3000);
      await new Promise((r) => setTimeout(r, quiet));
      continue;
    }
    quiet = 0;
    if (gen !== _gen) return;
    if ((got.seq || 0) !== since || since === 0) {
      _problems = { files: got.files || {}, seq: got.seq || 0, servers: got.servers || [] };
      _renderProblems();
    }
    // Nothing running yet: ask again later rather than at once.
    if (!(got.servers || []).length) await new Promise((r) => setTimeout(r, 5000));
    since = got.seq || 0;
  }
}

function _renderProblems() {
  if (!_win) return;
  const count = LS.problemCount(_problems.files);
  const tab = _win.sideTabs.problems;
  tab.lastChild.textContent = count.errors + count.warnings ? String(count.errors + count.warnings) : '';
  _paintBarProblems();   // `B2581`
  _paintServer(_activeDoc()?.doc.path || '');
  tab.classList.toggle('has-errors', count.errors > 0);
  // `B2522`: the count is said when it changes, and the tab's name carries it
  // (the red is not the only sign of an error).
  const said = `${count.errors} ${count.errors === 1 ? 'error' : 'errors'}, ${count.warnings} ${count.warnings === 1 ? 'warning' : 'warnings'}`;
  tab.setAttribute('aria-label', `Problems: ${said}`);
  if (_problemsSaid !== null && _problemsSaid !== said) _announce(`Problems: ${said}`);
  _problemsSaid = said;
  const box = _win.problems;
  if (box.hidden) return;
  box.textContent = '';
  const head = _el('div', 'cde-problems-head');
  const servers = (_problems.servers || []).map((s) => s.name).join(', ');
  head.appendChild(_el('span', '', count.label || (servers ? 'No problems' : 'No language server is running')));
  if (servers) head.appendChild(_el('span', 'cde-problems-servers', servers));
  box.appendChild(head);
  const rows = LS.problemRows(_problems.files);
  if (!rows.length) {
    box.appendChild(_el('p', 'cde-problems-empty', servers
      ? 'The language servers report nothing in the files they have read.'
      : 'Open a file: its language server starts and reports here. A server is found in the workstation’s PATH or the project’s node_modules.'));
    return;
  }
  const list = _el('ul', 'cde-problems-list');
  list.setAttribute('role', 'list');
  for (const r of rows.slice(0, 1000)) {
    const li = _el('li', r.kind === 'file' ? 'cde-problems-file' : `cde-problem cde-problem-${r.severity}`);
    if (r.kind === 'file') {
      li.appendChild(_el('span', 'cde-problems-name', _base(r.path)));
      li.appendChild(_el('span', 'cde-problems-dir', _dir(r.path)));
      li.title = r.path;
    } else {
      const b = _el('button', 'cde-problem-btn');
      b.type = 'button';
      b.appendChild(_el('span', 'cde-problem-sev', r.severity));
      b.appendChild(_el('span', 'cde-problem-msg', r.message));
      b.appendChild(_el('span', 'cde-problem-at', `${r.source ? `${r.source} ` : ''}${r.line}:${r.column}`));
      b.addEventListener('click', () => _lspGoto({ path: r.path, range: { start: r.start } }));
      li.appendChild(b);
    }
    list.appendChild(li);
  }
  box.appendChild(list);
}

function _commands() {
  const g = () => _groups[_focus];
  const v = () => g() && g().view && _docs.get(g().active)?.kind === 'text' ? g().view : null;
  const run = (fn) => () => { const view = v(); if (view) { fn(view); view.focus(); } };
  const flip = (key) => async () => { await _saveSettings({ ..._settings, [key]: !_settings[key] }); };
  return [
    ['Every command', 'Ctrl+Shift+P, F1', () => _palette('>')],
    ['Open file…', 'Ctrl+P', () => _quickOpen()],
    ['Find in files', 'Ctrl+Shift+F', () => _sidePane('search')],
    ['Go to line…', 'Ctrl+G', () => _goToLine()],
    ['Save', 'Ctrl+S', () => { const d = _docs.get(g()?.active); if (d) _save(d); }],
    ['Save all', 'Ctrl+Alt+S', () => _saveAll()],
    ['Close editor', 'Ctrl+Alt+W', () => { if (g()?.active) _closeTab(_focus, g().active); }],
    ['Split the editor', 'Ctrl+\\', () => { if (_groups.length < 2) _split(); }],
    // `B2529`: one command, by its own name, out of a split from anywhere.
    ['Join the editors (close the split)', 'Ctrl+Alt+\\', () => _join(_focus)],
    ['Show or hide the files', 'Ctrl+B', () => _toggleSide()],
    ['Open project…', '', () => _pickProject()],
    ['New project…', '', () => _newProject()],   // `code-ide` P34
    ['Try several ways (parallel attempts)…', '', () => _openAttempts(true)],   // `code-ide` P41
    ['Attempts: compare and take', '', () => _openAttempts(false)],   // `code-ide` P41
    ['Language packs', '', () => _sidePane('langs')],   // `code-ide` P34
    ['Share this project…', '', () => _shareProject()],   // `B2564`
    ['Ask someone to review…', '', () => _askReview()],   // `B2566`
    ['Review requests…', '', () => _reviewRequests()],   // `B2566`
    ['Switch project…', 'Ctrl+Alt+O', () => _switchProject()],
    ['Close project (back to all projects)', '', () => _closeProject()],
    ['Reveal in tree', 'Ctrl+Alt+R', () => revealInTree()],
    ['Show or hide ignored files and dotfiles', '', () => _setShowAll(!_showAll)],
    ['Code as its own page / beside the chat', '', () => _togglePage()],
    ['Editor settings…', 'Ctrl+,', () => _openSettings()],
    ['Change language mode…', '', () => _pickLanguage()],
    ['Toggle word wrap', 'Alt+Z', flip('word_wrap')],
    ['Toggle minimap', '', flip('minimap')],
    ['Toggle sticky scroll', '', flip('sticky_scroll')],
    // `B2337`: every editor setting, from the palette as well as the dialog.
    ['Keys: Standard, VS Code, Vim or Emacs…', '', () => _pickSetting('keymap')],
    ['Editor colours…', '', () => _pickSetting('editor_theme')],
    ['Editor font…', '', () => _pickSetting('font_family')],
    ['Font size…', '', () => _pickSetting('font_size')],
    ['Tab width…', '', () => _pickSetting('tab_size')],
    ['Show whitespace…', '', () => _pickSetting('whitespace')],
    ['Save automatically…', '', () => _pickSetting('autosave')],
    ['Pause before a completion…', '', () => _pickSetting('complete_delay')],
    ['Toggle format on save', '', flip('format_on_save')],
    ['Toggle line numbers', '', flip('line_numbers')],
    ['Toggle screen reader support', '', flip('screen_reader')],
    ['Toggle folding arrows', '', flip('fold_gutter')],
    ['Toggle the current line’s highlight', '', flip('highlight_active_line')],
    ['Toggle indent guides', '', flip('indent_guides')],
    ['Toggle bracket colours', '', flip('bracket_colours')],
    ['Toggle preview tabs', '', flip('preview_tabs')],
    ['Toggle inlay hints', '', flip('inlay_hints')],
    ['Toggle reference counts (code lens)', '', flip('code_lens')],
    ['Toggle semantic colours', '', flip('semantic_colours')],
    ['Toggle the fix lightbulb', '', flip('lightbulb')],
    ['Toggle the refactor preview', '', flip('refactor_preview')],
    ['Toggle bracket matching', '', flip('bracket_matching')],
    ['Toggle closing brackets and quotes', '', flip('close_brackets')],
    ['Toggle indenting with tabs', '', flip('indent_with_tabs')],
    ['Fold here', 'Ctrl+Shift+[', run((view) => _cm.language.foldCode(view))],
    ['Unfold here', 'Ctrl+Shift+]', run((view) => _cm.language.unfoldCode(view))],
    ['Select the line', 'Alt+L', run((view) => _cm.commands.selectLine(view))],
    ['Add the next match to the selection', 'Ctrl+D', run((view) => _cm.search.selectNextOccurrence(view))],
    ['Select every match', 'Ctrl+Shift+L', run((view) => _cm.search.selectSelectionMatches(view))],
    ['Add a cursor above', 'Ctrl+Alt+Up', run((view) => _cm.commands.addCursorAbove(view))],
    ['Add a cursor below', 'Ctrl+Alt+Down', run((view) => _cm.commands.addCursorBelow(view))],
    ['Move the line up', 'Alt+Up', run((view) => _cm.commands.moveLineUp(view))],
    ['Move the line down', 'Alt+Down', run((view) => _cm.commands.moveLineDown(view))],
    ['Copy the line down', 'Shift+Alt+Down', run((view) => _cm.commands.copyLineDown(view))],
    ['Delete the line', 'Ctrl+Shift+K', run((view) => _cm.commands.deleteLine(view))],
    ['Go to the matching bracket', 'Ctrl+Shift+\\', run((view) => _cm.commands.cursorMatchingBracket(view))],
    ['Undo', 'Ctrl+Z', run((view) => _cm.commands.undo(view))],
    ['Redo', 'Ctrl+Shift+Z', run((view) => _cm.commands.redo(view))],
    ['Next problem', 'F8', run((view) => _cm.lint.nextDiagnostic(view))],
    ['Markdown preview', '', () => { if (_ext(g()?.active || '') === 'md') _preview(g().active); }],
    ['Design view of this page', '', () => { if (DM.designable(g()?.active || '')) _design(g().active); }],
    ['Find in file', 'Ctrl+F', run((view) => _cm.search.openSearchPanel(view))],
    ['Toggle comment', 'Ctrl+/', run((view) => _cm.commands.toggleComment(view))],
    ['Fold all', 'Ctrl+Alt+[', run((view) => _cm.language.foldAll(view))],
    ['Unfold all', 'Ctrl+Alt+]', run((view) => _cm.language.unfoldAll(view))],
    ['Format: indent selection', '', run((view) => _cm.commands.indentSelection(view))],
    ['Reload from the workstation', '', async () => { const d = _docs.get(g()?.active); if (d) { d.sha = ''; await _recheck(d); } }],
    ['New file…', '', () => _newEntry('new_file')],
    ['New folder…', '', () => _newEntry('new_folder')],
    ['Clear the marks Apollo made', '', () => clearMarks(null)],
    ['Toggle terminal', 'Ctrl+`', () => _term && _term.toggle()],
    ['New terminal', 'Ctrl+Shift+`', () => _term && _term.newTerminal()],
    ['Focus the next region', 'F6', () => _nextRegion(1)],
    ['Clean up build and test output', '', () => _cleanUp()],
    ['Show this file’s timeline (local history)…', '', () => _showTimeline()],
    ['Import a project from a .zip or tarball…', '', () => _importArchive()],
    ['Export the project as a .zip or tarball…', '', () => _exportArchive()],
    ['Focus the previous region', 'Shift+F6', () => _nextRegion(-1)],
    ['Toggle agent', 'Ctrl+Alt+I', () => _chat && _chat.toggle()],
    ['Ask the agent about the selection', 'Ctrl+Alt+L', () => _chat && _chat.askAboutSelection()],
    ['New agent chat beside this one', '', () => _chat && _chat.newLane()],
    ['Edit the selection with the model…', 'Ctrl+K, Ctrl+Alt+K', () => _inlineHere()],
    ['Work alongside the agent', '', () => _setMode('alongside')],
    ['Watch the agent work (follow it)', '', () => _setMode('watch')],
    ['Follow the agent again', 'Ctrl+Alt+F', () => _follow && _follow.resume()],
    ['Turn Tab completions on or off', '', () => _toggleComplete()],
    ['Review changes', '', () => _review && _review.show('')],
    ['Next pending change', 'Alt+F5', run((view) => _cm.merge.goToNextChunk(view))],
    ['Previous pending change', 'Shift+Alt+F5', run((view) => _cm.merge.goToPreviousChunk(view))],
    ['Accept the change at the cursor', 'Ctrl+Alt+Y', () => { const d = _docs.get(g()?.active); if (d && g().view) _acceptAt(d, g().view); }],
    ['Deny the change at the cursor…', 'Ctrl+Alt+N', () => { const d = _docs.get(g()?.active); if (d && g().view) _denyAt(d, g().view); }],
    ['Accept every change in this file', '', () => { const d = _docs.get(g()?.active); if (d) _acceptFiles([d.path]); }],
    ['Deny every change in this file…', '', () => { const d = _docs.get(g()?.active); if (d && g().view) _denyAll(d, g().view); }],
    ['Accept every pending change', '', () => _acceptFiles([..._pending.files.keys()])],
    ['Pending changes and lines yours to fix', '', () => _review && _review.show('')],
    ['Undo the agent’s last changes', '', () => _chat && _chat.undo()],
    ['Redo the agent’s changes', '', () => _chat && _chat.redo()],
    ['Checkpoint the project now', '', () => _checkpointNow()],
    ['Source control', 'Ctrl+Shift+G', () => _sidePane('scm')],
    ['Toggle blame for the current line', 'Ctrl+Alt+G', () => _toggleBlame()],
    ['Put the change at the cursor back as committed', '', run((view) => E.gitField(_cm).revert(view, view.state.selection.main.head))],
    ['Go to definition', 'F12', run((view) => _lspAct(view, 'definition'))],
    ['Go to implementation', 'Ctrl+F12', run((view) => _lspAct(view, 'implementation'))],
    ['Go to type definition', '', run((view) => _lspAct(view, 'type_definition'))],
    ['Find all references', 'Shift+F12', run((view) => _lspAct(view, 'references'))],
    ['Rename symbol', 'F2', run((view) => _lspAct(view, 'rename'))],
    ['Format document', 'Shift+Alt+F', run((view) => _lspAct(view, 'format'))],
    ['Quick fix…', 'Ctrl+.', run((view) => _lspAct(view, 'quickFix'))],
    ['Show callers', '', run((view) => _lspAct(view, 'incoming_calls'))],
    // `B2586`: the rest of the call and type hierarchy.
    ['Show calls made', '', run((view) => _lspAct(view, 'outgoing_calls'))],
    ['Show supertypes (what this type extends)', '', run((view) => _lspAct(view, 'supertypes'))],
    ['Show subtypes (what extends this type)', '', run((view) => _lspAct(view, 'subtypes'))],
    ['Outline of this file', '', () => _sidePane('outline')],
    ['Go to symbol in file…', 'Ctrl+Shift+O', () => _symbolsInFile()],
    ['Go to symbol in project…', 'Ctrl+Alt+T', () => _symbolsInProject()],
    ['Problems', 'Ctrl+Shift+M', () => _sidePane('problems')],
    ['Restart the language servers', '', () => _restartLsp()],
    ['Run and Debug', 'Ctrl+Shift+D', () => _sidePane('run')],
    ['Start debugging', 'F5', () => _debug && _debug.start()],
    ['Stop debugging', 'Shift+F5', () => _debug && _debug.stop()],
    ['Restart debugging', 'Ctrl+Shift+F5', () => _debug && _debug.restart()],
    ['Toggle breakpoint', 'F9', () => { const h = _cursorAt(); if (h && _debug) _debug.toggleBreakpoint(h.path, h.line); }],
    ['Edit breakpoint…', '', () => { const h = _cursorAt(); if (h && _debug) _debug.editBreakpoint(h.path, h.line); }],
    ['Run to the cursor', 'Ctrl+F10', () => _debug && _debug.runToCursor()],
    ['Attach to a process…', '', () => _debug && _debug.attach()],
    ['Run task…', '', () => _debug && _debug.runTask()],
    ['Run all tests', '', () => { _sidePane('tests'); if (_debug) _debug.runTests({}); }],
    ['Run the tests in this file', '', () => { const h = _cursorAt(); if (h && _debug) { _sidePane('tests'); _debug.runTests({ files: [h.path] }); } }],
    ['Testing', '', () => _sidePane('tests')],
  ].map(([label, keys, fn]) => ({ label, detail: keys, run: fn }));
}

/**
 * `B2337`: one editor setting from the palette: its choices (or numbers), the
 * one in use marked, and the pick saved as the dialog would save it.
 */
function _pickSetting(key) {
  const row = SETTING_FORM.find((r) => r[0] === key);
  if (!row) return null;
  const [, title, spec] = row;
  let choices = [];
  if (Array.isArray(spec) && typeof spec[0] === 'number') {
    const [lo, hi] = spec;
    const steps = hi - lo <= 40 ? Array.from({ length: hi - lo + 1 }, (_, i) => lo + i)
      : [lo, 250, 400, 600, 800, 1200, 2000, hi].filter((n) => n >= lo && n <= hi);
    choices = steps.map((n) => [n, String(n)]);
  } else if (Array.isArray(spec)) {
    choices = spec;
  }
  return _palette('', async (q) => choices
    .filter(([, t]) => !q || t.toLowerCase().includes(q.toLowerCase()))
    .map(([v, t]) => ({ label: t, detail: _settings[key] === v ? 'in use' : '',
      run: () => _saveSettings({ ..._settings, [key]: v }) })), title);
}

async function _quickOpen() { return _palette(''); }
async function _goToLine() { return _palette(':'); }

/** The palette: a name opens a file, ">" runs a command, ":" goes to a line. */
async function _palette(prefix, source = null, placeholder = '') {
  if (!_win) return;
  _closeLayer();
  const layer = _win.layer;
  _openLayer(layer);
  const box = _el('div', 'cde-palette');
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-label', 'Command palette');
  const input = _el('input', 'cde-input cde-palette-in');
  input.type = 'text';
  input.setAttribute('role', 'combobox');
  input.setAttribute('aria-expanded', 'true');
  input.setAttribute('aria-controls', 'cde-palette-list');
  input.value = prefix;
  input.placeholder = placeholder || 'Type a file name, > for commands, : for a line, @ for a symbol here, # in the project';
  // `B2522`: the box itself is named (a placeholder is not a name), and its list too.
  input.setAttribute('aria-label', placeholder || 'Command palette: a file name, > for commands, : for a line, @ for a symbol');
  input.setAttribute('aria-autocomplete', 'list');
  const list = _el('ul', 'cde-palette-list');
  list.id = 'cde-palette-list';
  list.setAttribute('role', 'listbox');
  list.setAttribute('aria-label', 'Matches');
  box.appendChild(input);
  box.appendChild(list);
  layer.appendChild(box);
  layer.onpointerdown = (e) => { if (!box.contains(e.target)) _closeLayer(); };
  let items = [];
  let at = 0;
  let files = null;
  const paint = () => {
    list.textContent = '';
    items.forEach((it, i) => {
      const li = _el('li', `cde-palette-item${i === at ? ' is-on' : ''}`);
      li.setAttribute('role', 'option');
      li.setAttribute('aria-selected', String(i === at));
      li.id = `cde-pi-${i}`;
      li.appendChild(_el('span', 'cde-pi-label', it.label));
      if (it.detail) li.appendChild(_el('span', 'cde-pi-detail', it.detail));
      li.addEventListener('pointerdown', (e) => { e.preventDefault(); at = i; choose(); });
      list.appendChild(li);
    });
    if (items[at]) input.setAttribute('aria-activedescendant', `cde-pi-${at}`);
    list.querySelector('.is-on')?.scrollIntoView({ block: 'nearest' });
  };
  const refill = async () => {
    const v = input.value;
    at = 0;
    if (source) {
      items = await source(v.trim());
      if (input.value !== v) return;
      if (!items.length) items = [{ label: 'Nothing matches', detail: '', run: () => {} }];
    } else if (v.startsWith('@') || v.startsWith('#')) {
      items = await _symbolItems(v.startsWith('@') ? 'file' : 'project', v.slice(1).trim());
      if (input.value !== v) return;
      if (!items.length) items = [{ label: 'No symbol by that name', detail: '', run: () => {} }];
    } else if (v.startsWith('>')) {
      const q = v.slice(1).trim().toLowerCase();
      items = _commands().filter((c) => !q || c.label.toLowerCase().includes(q) || E.fuzzyScore(q, c.label) >= 0)
        .sort((a, b) => (E.fuzzyScore(q, b.label) - E.fuzzyScore(q, a.label)));
    } else if (v.startsWith(':')) {
      const view = _groups[_focus]?.view;
      const n = parseInt(v.slice(1), 10);
      items = view && Number.isFinite(n) ? [{ label: `Go to line ${n}`, detail: `of ${view.state.doc.lines}`, run: () => {
        const line = view.state.doc.line(Math.min(Math.max(1, n), view.state.doc.lines));
        view.dispatch({ selection: { anchor: line.from }, effects: _cm.view.EditorView.scrollIntoView(line.from, { y: 'center' }) });
        view.focus();
      } }] : [{ label: 'Type a line number', detail: '', run: () => {} }];
    } else {
      if (!_project) { items = [{ label: 'Open a project first', detail: '', run: () => _pickProject() }]; paint(); return; }
      if (!files) {
        items = [{ label: 'Listing the project…', detail: '', run: () => {} }];
        paint();
        try { files = await _fileList(); } catch (e) { items = [{ label: e.message, detail: '', run: () => {} }]; paint(); return; }
        if (input.value !== v) return;
      }
      items = E.fuzzyRank(v, files, 60).map((p) => ({ label: _base(p), detail: _dir(p), run: () => _open(p) }));
      if (!items.length) items = [{ label: 'No file by that name', detail: '', run: () => {} }];
    }
    paint();
  };
  const choose = () => { const it = items[at]; _closeLayer(); if (it) it.run(); };
  input.addEventListener('input', refill);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); at = Math.min(items.length - 1, at + 1); paint(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); at = Math.max(0, at - 1); paint(); }
    else if (e.key === 'Enter') { e.preventDefault(); choose(); }
    else if (e.key === 'Escape') { e.preventDefault(); _closeLayer(); }
    // `B2522`: Tab does not wander behind the palette; it closes it, as Escape does.
    else if (e.key === 'Tab') { e.preventDefault(); _closeLayer(); }
  });
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
  refill();
}

function _pickLanguage() {
  const g = _groups[_focus];
  const doc = g && _docs.get(g.active);
  if (!doc || doc.kind !== 'text') return;
  const names = ['Plain text', ...E.languageNames()];
  _palette('', (q) => names
    .filter((n) => !q || n.toLowerCase().includes(q.toLowerCase()))
    .map((n) => ({ label: n, detail: '', run: () => _setLanguage(doc, n) })), 'Language for this file');
}

function _setLanguage(doc, name) {
  doc.langOverride = E.languageNamed(_cm, name);   // `code-ide` P33: every language the picker lists
  for (let i = 0; i < _groups.length; i += 1) {
    const e = doc.ed[i];
    const g = _groups[i];
    if (!e || !g.reuse) continue;
    const eff = g.reuse.lang.reconfigure(doc.langOverride.extension);
    if (g.active === doc.path && g.view) g.view.dispatch({ effects: eff });
    else e.state = e.state.update({ effects: eff }).state;
  }
  _syncBar();
}

/* ───────────── dialogs ───────────── */

function _closeLayer() {
  if (!_win) return;
  const layer = _win.layer;
  if (layer._resolve) { const r = layer._resolve; layer._resolve = null; r(null); }
  // `B2337`: focus goes back where it was before the palette, menu or dialog
  // opened, not to the page's top, so a keyboard user carries on from there.
  const had = !layer.hidden && (layer.contains(document.activeElement) || document.activeElement === document.body);
  const back = layer._back;
  layer._back = null;
  layer.textContent = '';
  layer.hidden = true;
  layer.className = 'cde-layer';
  layer.onpointerdown = null;
  if (had && back && back.isConnected && typeof back.focus === 'function') back.focus({ preventScroll: true });
}

/** Show the window's layer (a palette, a menu, a dialog), keeping where focus was. */
function _openLayer(layer) {
  const at = document.activeElement;
  layer._back = at && at !== document.body && !layer.contains(at) ? at : null;
  layer.hidden = false;
}

/**
 * A small dialog inside the window. Resolves `{button, values}` or null when
 * dismissed. `buttons` are `{id, label, primary?, danger?}`; `fields` are
 * `{name, label, value, placeholder}` text inputs; `node` is any element to
 * show (the compare view).
 */
/** `B2522`: Tab and Shift+Tab go round a dialog's own controls, never behind it. */
function _trapTab(box, e) {
  if (e.key !== 'Tab') return;
  const f = [...box.querySelectorAll('button, input, select, textarea, a[href], [tabindex="0"]')]
    .filter((x) => !x.disabled && !x.hidden && x.getClientRects().length > 0);
  if (!f.length) return;
  const i = f.indexOf(document.activeElement);
  if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
  else if (!e.shiftKey && (i === f.length - 1 || i === -1)) { e.preventDefault(); f[0].focus(); }
}

function _dialog({ title, text, fields = [], node = null, buttons, wide = false }) {
  if (!_win) return Promise.resolve(null);
  _closeLayer();
  const layer = _win.layer;
  _openLayer(layer);
  layer.classList.add('cde-layer-dim');
  const box = _el('div', `cde-dialog${wide ? ' cde-dialog-wide' : ''}`);
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-modal', 'true');
  const h = _el('h5', 'cde-dialog-t', title);
  h.id = 'cde-dialog-t';
  box.setAttribute('aria-labelledby', h.id);
  box.appendChild(h);
  if (text) {
    // `B2522`: the sentence is read with the title, not skipped for the first button.
    const p = _el('p', 'cde-dialog-s', text);
    p.id = 'cde-dialog-s';
    box.setAttribute('aria-describedby', p.id);
    box.appendChild(p);
  }
  const inputs = {};
  const form = _el('form', 'cde-dialog-f');
  for (const f of fields) {
    const l = _el('label', 'cde-field');
    l.appendChild(_el('span', 'cde-field-l', f.label));
    const i = _el('input', 'cde-input');
    i.type = 'text';
    i.value = f.value || '';
    if (f.placeholder) i.placeholder = f.placeholder;
    i.spellcheck = false;
    i.autocomplete = 'off';
    l.appendChild(i);
    inputs[f.name] = i;
    form.appendChild(l);
  }
  if (node) form.appendChild(node);
  const acts = _el('div', 'cde-dialog-acts');
  form.appendChild(acts);
  box.appendChild(form);
  layer.appendChild(box);
  return new Promise((resolve) => {
    layer._resolve = resolve;
    const done = (button) => {
      const values = {};
      for (const [k, i] of Object.entries(inputs)) values[k] = i.value;
      layer._resolve = null;
      _closeLayer();
      resolve({ button, values });
    };
    let first = null;
    for (const b of buttons) {
      const el = _el('button', `cde-btn${b.primary ? ' cde-btn-primary' : ''}${b.danger ? ' cde-btn-danger' : ''}`, b.label);
      el.type = b.primary ? 'submit' : 'button';
      el.dataset.id = b.id;
      if (!b.primary) el.addEventListener('click', (e) => { e.preventDefault(); done(b.id); });
      acts.appendChild(el);
      if (b.primary && !first) first = el;
    }
    form.addEventListener('submit', (e) => { e.preventDefault(); done(first ? first.dataset.id : buttons[0].id); });
    box.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); _closeLayer(); }
      _trapTab(box, e);
    });
    const focusFirst = Object.values(inputs)[0] || first || acts.querySelector('button');
    focusFirst?.focus();
    if (focusFirst && focusFirst.tagName === 'INPUT') {
      const v = focusFirst.value;
      const dot = v.lastIndexOf('.');
      const slash = v.lastIndexOf('/');
      focusFirst.setSelectionRange(slash + 1, dot > slash + 1 ? dot : v.length);
    }
  });
}

/* ───────────── clean-up ───────────── */

function _size(bytes) {
  const u = ['B', 'KB', 'MB', 'GB'];
  let n = Number(bytes) || 0;
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i += 1; }
  return `${n >= 10 || i === 0 ? Math.round(n) : n.toFixed(1)} ${u[i]}`;
}

/** `code-ide` P29 (`B2447`): the project's stale build and test output,
 *  listed with counts and sizes; only what the person ticks and confirms is
 *  removed. `node_modules` is listed unticked, since it needs an install. */
async function _cleanUp() {
  if (!_project) { _status('Open a project first.', 'error'); return; }
  const project = _project;
  _status('Looking for build and test output…');
  let got;
  try { got = await _api(`/api/code/project/cleanup?project=${encodeURIComponent(project)}`); } catch (e) { _status(e.message, 'error'); return; }
  _status('');
  const items = (got && got.items) || [];
  if (!items.length) { _status('Nothing to clean up: no build or test output found.'); return; }
  const KIND = { cache: 'cache', build: 'build output', deps: 'dependencies, needs an install to come back' };
  const list = _el('ul', 'cde-clean');
  const boxes = [];
  for (const it of items) {
    const li = _el('li', 'cde-clean-row');
    const l = _el('label', 'cde-clean-l');
    const c = _el('input');
    c.type = 'checkbox';
    c.checked = !!it.ticked;
    c.dataset.path = it.path;
    boxes.push([c, it]);
    l.append(c, _el('span', 'cde-clean-p', it.path),
      _el('span', 'cde-clean-n', `${Number(it.files).toLocaleString()} files · ${_size(it.bytes)} · ${KIND[it.kind] || it.kind}`));
    li.appendChild(l);
    list.appendChild(li);
  }
  const res = await _dialog({
    title: 'Clean up build and test output',
    text: 'Builds, test runs and installs make these again. Nothing git tracks is listed. Only what you tick is removed, and it can’t be undone.',
    node: list,
    wide: true,
    buttons: [{ id: 'remove', label: 'Remove ticked', primary: true, danger: true }, { id: 'cancel', label: 'Cancel' }],
  });
  if (!res || res.button !== 'remove' || project !== _project) return;
  const picked = boxes.filter(([c]) => c.checked).map(([, it]) => it);
  if (!picked.length) { _status('Nothing ticked, so nothing removed.'); return; }
  _status(`Removing ${picked.length} folder${picked.length === 1 ? '' : 's'}…`);
  try {
    const done = await _api('/api/code/project/cleanup', { method: 'POST', body: { project, paths: picked.map((x) => x.path), confirm: true } });
    const n = (done.removed || []).length;
    const kept = (done.refused || []).length;
    _status(`Removed ${n} folder${n === 1 ? '' : 's'}, ${Number(done.files || 0).toLocaleString()} files, ${_size(done.bytes)}.`
      + (kept ? ` Left ${kept} that changed since the list was made.` : ''));
    await _refreshTree();
  } catch (e) {
    _status(e.message, 'error');
  }
}

/* ───────────── the outline (`code-ide` P39, `B2586`) ───────────── */

/** What the outline shows: `{path, doc, rows, said}`; `doc` is the text it was read from. */
let _outline = null;
let _outlineTimer = 0;

/** The pane's rows for the active file, read again when the file changed since. */
async function _renderOutline() {
  if (!_win) return;
  const a = _activeDoc();
  if (!a || !a.view) { _outline = null; _paintOutline('Open a file to see its outline.'); return; }
  const { doc, view } = a;
  if (_outline && _outline.path === doc.path && _outline.doc === view.state.doc) { _outlineFollow(); return; }
  const text = view.state.doc;
  const want = { path: doc.path, doc: text, rows: [], said: '' };
  if (_lspFor(doc.path)) {
    if (!_outline || _outline.path !== doc.path) _paintOutline('Reading the outline…');
    try {
      const got = await _api('/api/code/lsp/request', { method: 'POST', body: {
        project: _project, path: doc.path, action: 'symbols', text: text.toString() } });
      want.rows = (got && got.symbols) || [];
      if (!want.rows.length) want.said = `${got.server} found no symbols in ${_base(doc.path)}.`;
    } catch (e) { want.said = e.message; }
  } else if (/\.(md|markdown|mdx)$/i.test(doc.path)) {
    want.rows = SM.headingSymbols(text.toString());
    if (!want.rows.length) want.said = `${_base(doc.path)} has no headings.`;
  } else {
    want.said = `No language server reads ${_base(doc.path)} in this workstation.`;
  }
  const now = _activeDoc();
  if (!now || now.doc.path !== doc.path) return;     // another file was opened meanwhile
  _outline = want;
  _paintOutline();
}

/** Called as the cursor moves or the file changes: follow, or read again after a pause. */
function _outlineTick() {
  const a = _activeDoc();
  if (_outline && a && a.view && _outline.path === a.doc.path && _outline.doc !== a.view.state.doc) {
    clearTimeout(_outlineTimer);
    _outlineTimer = setTimeout(() => _renderOutline(), 700);
    _outlineFollow();
    return;
  }
  if (!_outline || !a || _outline.path !== a.doc.path) { clearTimeout(_outlineTimer); _outlineTimer = setTimeout(() => _renderOutline(), 50); return; }
  _outlineFollow();
}

function _paintOutline(said) {
  if (!_win) return;
  const list = _win.outlineList;
  list.textContent = '';
  const o = _outline;
  const msg = said || (o && o.said);
  if (msg || !o) { list.appendChild(_el('li', 'cde-outline-none', msg || '')); return; }
  const q = _win.outlineFind.value.trim().toLowerCase();
  o.rows.forEach((s, i) => {
    if (q && !s.name.toLowerCase().includes(q) && E.fuzzyScore(q, s.name) < 0) return;
    const li = _el('li', 'cde-outline-row');
    li.setAttribute('role', 'treeitem');
    li.dataset.i = String(i);
    li.style.setProperty('--d', String(q ? 0 : s.depth || 0));
    const b = _el('button', 'cde-outline-btn');
    b.type = 'button';
    b.append(_el('span', `cde-outline-kind cde-ok-${OUTLINE_TONE[s.kind] || 'dim'}`, s.kind === 'heading' ? 'H' : (s.kind || '?').slice(0, 1).toUpperCase()),
      _el('span', 'cde-outline-name', s.name), _el('span', 'cde-outline-what', s.kind || ''));
    b.title = `${s.kind || 'symbol'} ${s.name}, line ${(((s.range || {}).start || {}).line || 0) + 1}`;
    b.addEventListener('click', () => _outlineGo(s));
    li.appendChild(b);
    list.appendChild(li);
  });
  if (!list.children.length) list.appendChild(_el('li', 'cde-outline-none', 'Nothing in the outline matches.'));
  _outlineFollow();
}

/** The theme tone each kind of symbol is marked with (the file icons' tones, `codeFeel.js`). */
const OUTLINE_TONE = { class: 'bi', interface: 'bi', struct: 'bi', enum: 'bi', module: 'key', namespace: 'key',
  function: 'fn', method: 'fn', constructor: 'fn', variable: 'var', field: 'var', property: 'var',
  constant: 'num', 'enum member': 'num', heading: 'str', key: 'str' };

async function _outlineGo(s) {
  if (!_outline) return;
  await _lspGoto({ path: _outline.path, range: s.range });
}

/** Mark the row the cursor sits in, and keep it in sight. */
function _outlineFollow() {
  const a = _activeDoc();
  if (!_win || !_outline || !a || !a.view || a.doc.path !== _outline.path) return;
  const line = a.view.state.doc.lineAt(a.view.state.selection.main.head).number - 1;
  const at = SM.symbolAt(_outline.rows, line);
  for (const li of _win.outlineList.querySelectorAll('.cde-outline-row')) {
    const here = Number(li.dataset.i) === at;
    li.classList.toggle('is-here', here);
    li.setAttribute('aria-selected', String(here));
    if (here) li.scrollIntoView({ block: 'nearest' });
  }
}

/* ───────────── each file's local timeline (`code-ide` P37, `B2574`) ───────────── */

const TIMELINE_KINDS = { before: 'Before the first save', save: 'Saved', auto: 'Autosaved', agent: 'Written by' };

/** Every save, autosave and agent write of the open file, kept in the
 *  workstation apart from git. Pick one to see it against the file now, and
 *  put it back as an ordinary edit: unsaved, and Ctrl+Z takes it away.
 *  `B2582`: it opens as a tab beside the file rather than a box over it, so
 *  the file stays a click away while the versions are compared. */
async function _showTimeline() {
  const active = _activeDoc();
  if (!active) { _status('Open a file to see its timeline.', 'error'); return; }
  const { doc } = active;
  const key = `timeline:${doc.path}`;
  if (!_docs.has(key)) _docs.set(key, { path: key, of: doc.path, kind: 'timeline', pseudo: true, ed: [], size: 0 });
  else _docs.get(key).versions = null;   // asked again: read the versions again
  _show(_focus, key);
}

async function _paintTimeline(tdoc, box) {
  const project = _project;
  const path = tdoc.of;
  if (tdoc.mv) { tdoc.mv.destroy(); tdoc.mv = null; }
  const head = _el('div', 'cde-timeline-head');
  head.appendChild(_el('p', 'cde-timeline-note', 'Left: the version you picked. Right: the file in the editor now. '
    + 'Putting a version back is an ordinary edit, so Ctrl+Z takes it away and nothing is saved until you save.'));
  const back = _btn('Put this version back', () => {
    if (tdoc.chosen && project === _project) _putBack(_docs.get(path) || { path }, tdoc.chosen.text, tdoc.chosen.v);
  }, 'cde-btn-primary cde-timeline-back');
  back.disabled = true;
  head.appendChild(back);
  const body = _el('div', 'cde-timeline');
  const list = _el('ul', 'cde-timeline-list');
  list.setAttribute('aria-label', 'Versions, newest first');
  const host = _el('div', 'cde-merge cde-timeline-diff');
  body.append(list, host);
  box.append(head, body);
  let versions = tdoc.versions;
  if (!versions) {
    list.appendChild(_el('li', 'cde-timeline-row cde-tree-loading', 'Reading the versions…'));
    try {
      const got = await _api(`/api/code/history?project=${_q(project)}&path=${_q(path)}`);
      versions = (got && got.versions) || [];
    } catch (e) { list.textContent = ''; list.appendChild(_el('li', 'cde-timeline-row', e.message)); return; }
    if (project !== _project) return;
    tdoc.versions = versions;
    list.textContent = '';
  }
  if (!versions.length) {
    list.appendChild(_el('li', 'cde-timeline-row', `${_base(path)} has no timeline yet: it starts with the next save.`));
    return;
  }
  const source = _docs.get(path);
  const lang = (source && source.langOverride ? source.langOverride : E.languageFor(_cm, path)).extension;
  const ro = [E.pantheonTheme(_cm), lang, _cm.view.lineNumbers(), _cm.view.EditorView.lineWrapping,
    _cm.state.EditorState.readOnly.of(true), _cm.view.EditorView.editable.of(false)];
  const show = async (v, btn) => {
    let got;
    try {
      got = await _api(`/api/code/history/version?project=${_q(project)}&path=${_q(path)}&id=${_q(v.id)}`);
    } catch (e) { _status(e.message, 'error'); return; }
    if (!box.isConnected) return;
    tdoc.chosen = { v, text: String(got.text) };
    tdoc.picked = v.id;
    back.disabled = false;
    for (const b of list.querySelectorAll('button')) b.setAttribute('aria-pressed', String(b === btn));
    if (tdoc.mv) tdoc.mv.destroy();
    const now = _docs.get(path);
    const st = now && _textState(now);
    tdoc.mv = new _cm.merge.MergeView({
      a: { doc: tdoc.chosen.text, extensions: ro },
      b: { doc: st ? st.doc.toString() : '', extensions: ro },
      parent: host,
      highlightChanges: true,
      gutter: true,
      collapseUnchanged: { margin: 3, minSize: 6 },
    });
  };
  let first = null;
  for (const v of versions) {
    const li = _el('li', 'cde-timeline-row');
    const when = new Date(Number(v.at) * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
    const what = v.kind === 'agent' ? `${TIMELINE_KINDS.agent} ${v.who || 'an agent'}` : TIMELINE_KINDS[v.kind] || v.kind;
    const btn = _el('button', 'cde-timeline-pick');
    btn.type = 'button';
    btn.append(_el('span', 'cde-timeline-when', when), _el('span', 'cde-timeline-what', what));
    btn.addEventListener('click', () => show(v, btn));
    li.appendChild(btn);
    list.appendChild(li);
    if (!first || v.id === tdoc.picked) first = [v, btn];
  }
  if (first) await show(first[0], first[1]);
}

async function _putBack(doc, text, v) {
  await _open(doc.path, _focus);
  const g = _groups.find((o) => o.active === doc.path && o.view);
  if (!g) return;
  const len = g.view.state.doc.length;
  if (g.view.state.doc.toString() === text) { _status(`${_base(doc.path)} already reads like that version.`, 'ok'); return; }
  // Typed, not synced: it goes to everyone in the file and into undo like any edit.
  g.view.dispatch({ changes: { from: 0, to: len, insert: text }, userEvent: 'input.restore', scrollIntoView: true });
  g.view.focus();
  const when = new Date(Number(v.at) * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
  _status(`Put back ${_base(doc.path)} as it was ${when}. Save to keep it; Ctrl+Z takes it away.`, 'ok');
}

/* ───────────── a project in and out as an archive ───────────── */

/** `B2545`. The owner: "bring a zip/tarball/etc - extract and work... then
 *  re-zip... and download". The server checks the archive and unpacks only
 *  what is safe into a new project (`src/code_archive.py`); what it left out
 *  is shown with why. */
const ARCHIVE_ACCEPT = '.zip,.tar,.tgz,.gz,.tar.gz,.tbz2,.bz2,.tar.bz2,.txz,.xz,.tar.xz';

function _importArchive() {
  if (!_win) return;
  const pick = _el('input');
  pick.type = 'file';
  pick.accept = ARCHIVE_ACCEPT;
  pick.hidden = true;
  pick.addEventListener('change', () => {
    const f = pick.files && pick.files[0];
    pick.remove();
    if (f) _uploadArchive(f);
  });
  _win.layer.parentNode.appendChild(pick);
  pick.click();
}

function _uploadArchive(file) {
  const form = new FormData();
  form.append('file', file, file.name);
  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/code/project/import');
  xhr.withCredentials = true;
  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) _status(`Uploading ${file.name}: ${Math.round((e.loaded / e.total) * 100)}%`);
  };
  xhr.upload.onload = () => _status(`Checking and unpacking ${file.name}…`);
  xhr.onerror = () => _status(`${file.name} didn’t upload: the connection dropped.`, 'error');
  xhr.onload = async () => {
    let body = null;
    try { body = JSON.parse(xhr.responseText); } catch (_) { body = null; }
    if (xhr.status < 200 || xhr.status >= 300) {
      const d = body && body.detail;
      _status(typeof d === 'string' ? d : `${file.name} couldn’t be imported (${xhr.status}).`, 'error');
      return;
    }
    const n = Number(body.files || 0);
    const left = Number(body.skipped_count || 0);
    _status(`Imported ${body.name}: ${n.toLocaleString()} file${n === 1 ? '' : 's'}, ${_size(body.bytes)}`
      + (left ? `. Left out ${left}.` : '.'));
    await _setProject(body.project);
    if (left) _showLeftOut(body);
  };
  _status(`Uploading ${file.name}…`);
  xhr.send(form);
}

function _showLeftOut(body) {
  const list = _el('ul', 'cde-clean');
  for (const s of body.skipped || []) {
    const li = _el('li', 'cde-clean-row');
    li.append(_el('span', 'cde-clean-p', s.name), _el('span', 'cde-clean-n', s.why));
    list.appendChild(li);
  }
  const more = Number(body.skipped_count || 0) - (body.skipped || []).length;
  if (more > 0) list.appendChild(_el('li', 'cde-clean-row', `and ${more.toLocaleString()} more`));
  _dialog({
    title: `${Number(body.skipped_count).toLocaleString()} left out of ${body.name}`,
    text: 'These were in the archive but are not in the project, so nothing in it could reach outside the project folder.',
    node: list,
    wide: true,
    buttons: [{ id: 'ok', label: 'OK', primary: true }],
  });
}

async function _exportArchive() {
  if (!_project) { _status('Open a project first.', 'error'); return; }
  const project = _project;
  const box = _el('div', 'cde-export');
  const FORMATS = [['zip', '.zip'], ['tar.gz', '.tar.gz'], ['tar.xz', '.tar.xz'], ['tar', '.tar']];
  const group = _el('div', 'cde-export-f');
  group.setAttribute('role', 'radiogroup');
  group.setAttribute('aria-label', 'Format');
  for (const [v, label] of FORMATS) {
    const l = _el('label', 'cde-export-opt');
    const r = _el('input');
    r.type = 'radio';
    r.name = 'cde-export-format';
    r.value = v;
    r.checked = v === 'zip';
    l.append(r, _el('span', '', label));
    group.appendChild(l);
  }
  const depsL = _el('label', 'cde-export-opt');
  const deps = _el('input');
  deps.type = 'checkbox';
  depsL.append(deps, _el('span', '', 'Include dependency and cache folders (node_modules, .venv…)'));
  box.append(group, depsL);
  const res = await _dialog({
    title: `Export ${_base(project)}`,
    text: 'The project folder, packed as one file to download. Its modes are kept, so scripts stay executable.',
    node: box,
    buttons: [{ id: 'export', label: 'Download', primary: true }, { id: 'cancel', label: 'Cancel' }],
  });
  if (!res || res.button !== 'export') return;
  const fmt = (group.querySelector('input:checked') || {}).value || 'zip';
  _status(`Packing ${_base(project)}… the download starts when it’s ready.`);
  const url = `/api/code/project/export?project=${_q(project)}&format=${_q(fmt)}${deps.checked ? '&deps=true' : ''}`;
  try {
    const got = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
    if (!got.ok) {
      let d = null;
      try { d = (await got.json()).detail; } catch (_) { d = null; }
      _status(typeof d === 'string' ? d : `The export failed (${got.status}).`, 'error');
      return;
    }
    const blob = await got.blob();
    const a = _el('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${_base(project)}.${fmt}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    _status(`Downloaded ${_base(project)}.${fmt}, ${_size(blob.size)}.`);
  } catch (e) {
    _status(`The export failed: ${e.message}`, 'error');
  }
}

/* ───────────── settings ───────────── */

const SETTING_FORM = [
  ['keymap', 'Keys', [['default', 'Standard'], ['vscode', 'VS Code'], ['vim', 'Vim'], ['emacs', 'Emacs']]],
  // `B2337`: the editor's colours and font, and formatting as it saves.
  ['editor_theme', 'Colours', [['app', 'The app’s theme'], ...themeChoices()]],
  ['font_family', 'Font', [['default', 'The app’s monospace'], ['jetbrains', 'JetBrains Mono'], ['fira', 'Fira Code'],
    ['cascadia', 'Cascadia Code'], ['source', 'Source Code Pro'], ['consolas', 'Consolas'], ['menlo', 'Menlo'], ['system', 'The system’s monospace']]],
  ['autosave', 'Save automatically', [['off', 'Off'], ['focus', 'When the editor loses focus'], ['delay', 'A second after typing stops']]],
  ['whitespace', 'Show whitespace', [['none', 'No'], ['trailing', 'Trailing spaces'], ['all', 'All']]],
  ['font_size', 'Font size', [9, 32]],
  ['tab_size', 'Tab width', [1, 8]],
  ['format_on_save', 'Format on save (by the file’s language server)'],
  ['indent_with_tabs', 'Indent with tabs'],
  ['word_wrap', 'Wrap long lines'],
  ['line_numbers', 'Line numbers'],
  ['fold_gutter', 'Folding arrows'],
  ['minimap', 'Minimap'],
  ['sticky_scroll', 'Sticky scroll (the enclosing lines stay on top)'],
  ['highlight_active_line', 'Highlight the current line'],
  ['bracket_matching', 'Match brackets'],
  // `B2578`, `B2579`
  ['indent_guides', 'Indent guides'],
  ['bracket_colours', 'Colour brackets by depth'],
  ['preview_tabs', 'Preview tabs (one press of the tree opens a file the next one replaces)'],
  // `code-ide` P39: what the language server adds to the editor.
  ['inlay_hints', 'Inlay hints (the types and parameter names the language server infers)'],
  ['code_lens', 'Reference counts over classes and functions'],
  ['semantic_colours', 'Colour names by what the language server says they are'],
  ['lightbulb', 'A lightbulb where the language server has a fix'],
  ['refactor_preview', 'Preview a rename or a refactor before it is applied'],
  ['close_brackets', 'Close brackets and quotes as you type'],
  // `code-ide` P16: Tab completions.
  ['tab_complete', 'Tab completions (grey text at the cursor; Tab puts it in)'],
  ['complete_model', 'Completion model', 'models'],
  ['complete_delay', 'Pause before a completion (ms)', [150, 3000]],
  // `B2522`: for NVDA, VoiceOver and the rest.
  ['screen_reader', 'Screen reader support (terminals keep a text copy it can read)'],
];

async function _openSettings() {
  if (!_win) return;
  _closeLayer();
  const layer = _win.layer;
  _openLayer(layer);
  layer.classList.add('cde-layer-dim');
  const box = _el('div', 'cde-dialog cde-settings');
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-modal', 'true');
  box.setAttribute('aria-label', 'Editor settings');
  box.appendChild(_el('h5', 'cde-dialog-t', 'Editor settings'));
  box.appendChild(_el('p', 'cde-dialog-s', 'Yours alone, on every device you sign in on. A font you pick is used where it is installed.'));
  const form = _el('form', 'cde-dialog-f cde-settings-f');
  const read = {};
  for (const [key, label, spec] of SETTING_FORM) {
    if (spec === 'models') {
      const { node, value } = _completeModelField(label);
      form.appendChild(node);
      read[key] = value;
      continue;
    }
    const l = _el('label', Array.isArray(spec) && typeof spec[0] !== 'number' ? 'cde-field' : (spec ? 'cde-field cde-field-row' : 'cde-check'));
    if (!spec) {
      const c = _el('input');
      c.type = 'checkbox';
      c.checked = !!_settings[key];
      l.appendChild(c);
      l.appendChild(_el('span', '', label));
      read[key] = () => c.checked;
    } else if (typeof spec[0] === 'number') {
      l.appendChild(_el('span', 'cde-field-l', label));
      const n = _el('input', 'cde-input cde-num');
      n.type = 'number';
      n.min = String(spec[0]);
      n.max = String(spec[1]);
      n.step = '1';
      n.value = String(_settings[key]);
      l.appendChild(n);
      read[key] = () => Math.min(spec[1], Math.max(spec[0], Math.round(Number(n.value) || _settings[key])));
    } else {
      l.appendChild(_el('span', 'cde-field-l', label));
      const s = _el('select', 'cde-input');
      for (const [v, t] of spec) {
        const o = _el('option', '', t);
        o.value = v;
        if (_settings[key] === v) o.selected = true;
        s.appendChild(o);
      }
      l.appendChild(s);
      read[key] = () => s.value;
    }
    form.appendChild(l);
  }
  const admin = await _completeAdminFields();
  if (admin) form.appendChild(admin.node);
  const acts = _el('div', 'cde-dialog-acts');
  const ok = _el('button', 'cde-btn cde-btn-primary', 'Save');
  ok.type = 'submit';
  acts.appendChild(ok);
  acts.appendChild(_btn('Cancel', () => _closeLayer()));
  form.appendChild(acts);
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const next = { ..._settings };
    for (const [k, f] of Object.entries(read)) next[k] = f();
    if (admin && !(await admin.save())) return;   // the dialog stays open on a refusal
    _closeLayer();
    await _saveSettings(next);
    await _loadCompleteInfo();
  });
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); _closeLayer(); }
    _trapTab(box, e);   // `B2522`: Tab stays in the settings while they are open
  });
  box.appendChild(form);
  layer.appendChild(box);
  form.querySelector('select, input')?.focus();
}

/** The completion model: "Default" (the admin's, when there is one) or one of the person's models. */
function _completeModelField(label) {
  const l = _el('label', 'cde-field');
  l.appendChild(_el('span', 'cde-field-l', label));
  const s = _el('select', 'cde-input');
  const def = _completeInfo && _completeInfo.default;
  const first = _el('option', '', def ? `Default for everyone (${def.split('|').slice(1).join('|')})` : 'None picked: completions are off');
  first.value = '';
  s.appendChild(first);
  const models = _chat && _chat.models ? _chat.models() : [];
  let found = !_settings.complete_model;
  for (const m of models) {
    const v = `${m.endpoint_id}|${m.model}`;
    const o = _el('option', '', m.label);
    o.value = v;
    if (v === _settings.complete_model) { o.selected = true; found = true; }
    s.appendChild(o);
  }
  if (!found) {   // a model that is unreachable now keeps its place
    const o = _el('option', '', `${_settings.complete_model.split('|').slice(1).join('|')} (not reachable now)`);
    o.value = _settings.complete_model;
    o.selected = true;
    s.appendChild(o);
  }
  l.appendChild(s);
  const info = _completeInfo;
  if (info && info.cap) {
    l.appendChild(_el('span', 'cde-field-hint',
      `Paid models: ${Number(info.spent_today || 0).toLocaleString()} of your ${Number(info.cap).toLocaleString()} tokens used today (Ctrl+K and completions). Local models have no cap.`));
  }
  return { node: l, value: () => s.value };
}

/** An admin also sets everyone's default completion model and the daily allowance on paid models. */
async function _completeAdminFields() {
  let status = null;
  try { status = await getAuthStatus(); } catch (_) { return null; }
  if (!status || !status.is_admin) return null;
  let current = {};
  try { current = (await getSettings()) || {}; } catch (_) { return null; }
  const box = _el('fieldset', 'cde-settings-admin');
  box.appendChild(_el('legend', '', 'For everyone (admin)'));
  const l1 = _el('label', 'cde-field');
  l1.appendChild(_el('span', 'cde-field-l', 'Default completion model (a shared endpoint)'));
  const sel = _el('select', 'cde-input');
  const none = _el('option', '', 'None: each person picks their own');
  none.value = '';
  sel.appendChild(none);
  const was = String(current.code_complete_default || '');
  let found = !was;
  for (const m of (_chat && _chat.models ? _chat.models() : [])) {
    const v = `${m.endpoint_id}|${m.model}`;
    const o = _el('option', '', m.label);
    o.value = v;
    if (v === was) { o.selected = true; found = true; }
    sel.appendChild(o);
  }
  if (!found) { const o = _el('option', '', was); o.value = was; o.selected = true; sel.appendChild(o); }
  l1.appendChild(sel);
  box.appendChild(l1);
  const l2 = _el('label', 'cde-field cde-field-row');
  l2.appendChild(_el('span', 'cde-field-l', 'Daily tokens on paid models, per person (0: no cap)'));
  const cap = _el('input', 'cde-input cde-num');
  cap.type = 'number';
  cap.min = '0';
  cap.step = '1000';
  cap.value = String(current.code_assist_daily_token_cap ?? 500000);
  l2.appendChild(cap);
  box.appendChild(l2);
  const note = _el('p', 'cde-field-hint');
  note.setAttribute('aria-live', 'polite');
  box.appendChild(note);
  return {
    node: box,
    async save() {
      const body = { code_complete_default: sel.value, code_assist_daily_token_cap: Math.max(0, Math.round(Number(cap.value) || 0)) };
      if (body.code_complete_default === was && body.code_assist_daily_token_cap === current.code_assist_daily_token_cap) return true;
      try {
        await _api('/api/auth/settings', { method: 'POST', body });
        invalidateSettings();
        return true;
      } catch (e) {
        note.textContent = e.message;
        return false;
      }
    },
  };
}

async function _saveSettings(next) {
  try {
    const got = await _api(PREF, { method: 'PUT', body: { value: next } });
    _applySettings(got.value);
  } catch (e) {
    _status(e.message, 'error');
  }
}

/** `code-ide` P39: every shown editor asks its server again (a setting or a server changed). */
function _refreshSmarts() {
  if (!_cm) return;
  for (const g of _groups) if (g.view) g.view.dispatch({ effects: SM.refreshEffects(_cm) });
}

const SMART_SETTINGS = ['inlay_hints', 'code_lens', 'semantic_colours', 'lightbulb'];

function _applySettings(value) {
  const followWas = _settings ? _settings.follow_mode : undefined;
  const smartsWas = _settings ? SMART_SETTINGS.map((k) => _settings[k]).join() : '';
  _settings = { ...E.DEFAULTS, recent_projects: [], ...(value && typeof value === 'object' ? value : {}) };
  _settingsGen += 1;
  for (const g of _groups) {
    if (!g.view || !g.reuse) continue;
    const doc = _docs.get(g.active);
    if (!doc || doc.kind !== 'text') continue;
    g.view.dispatch({ effects: E.settingsEffects(_cm, g.reuse.slots, _settings, g.view.state.doc) });
    if (doc.ed[_groups.indexOf(g)]) doc.ed[_groups.indexOf(g)].settingsGen = _settingsGen;
  }
  if (_term) { _term.restyle(); _term.setScreenReader(!!_settings.screen_reader); }
  for (const g of _groups) if (!g.paths.length && g.other) _emptyPane(g);   // the welcome page's recents and keys
  // `B2441`: only a change of the saved mode moves the window's. Any other
  // save (the recent projects, word wrap) left Watch, which the Apollo page
  // turns on for a goal without saving it, switched straight back off.
  if (_follow && _settings.follow_mode !== followWas && _follow.mode() !== _settings.follow_mode) {
    _follow.setMode(_settings.follow_mode, { quiet: true });
  }
  if (_cm && SMART_SETTINGS.map((k) => _settings[k]).join() !== smartsWas) _refreshSmarts();
  _syncBar();
}

async function _loadSettings() {
  try {
    const got = await _api(PREF);
    _applySettings(got && got.value ? got.value : null);
  } catch (_) {
    _applySettings(null);
  }
  await _loadCompleteInfo();
}

/* ───────────── Tab completions (`code-ide` P16, `B2336`) ───────────── */

async function _loadCompleteInfo() {
  try { _completeInfo = await _api('/api/code/complete/info'); } catch (_) { _completeInfo = null; }
}

async function _toggleComplete() {
  const on = !_settings.tab_complete;
  await _saveSettings({ ..._settings, tab_complete: on });
  if (on && !_completePick()) _status('Tab completions are on: pick a model for them in the editor settings.', 'warn');
  else _status(on ? 'Tab completions are on.' : 'Tab completions are off.', 'ok');
}

/** The model completions use: the person's pick, or the admin's default. */
function _completePick() {
  return _settings.complete_model || (_completeInfo && _completeInfo.default) || '';
}

/** Off until a model is picked, and whenever the person switches them off. */
function _completeOn() {
  return !!(_project && _settings.tab_complete && _completePick());
}

async function _completeAsk(doc, ctx, signal) {
  try {
    const got = await _api('/api/code/complete', { method: 'POST', signal, body: {
      project: _project, path: doc.path, pick: _settings.complete_model, ...ctx,
    } });
    _completeSaid = '';
    return got && typeof got.text === 'string' ? got.text : '';
  } catch (e) {
    if (e && e.name === 'AbortError') return '';
    // Said once, not at every pause: a model that is down or an allowance
    // used up would otherwise speak on every keystroke.
    const why = e && e.message ? e.message : String(e);
    if (e && e.status === 409) { if (_completeInfo) _completeInfo.default = ''; }
    else if (why !== _completeSaid) { _completeSaid = why; _status(`Tab completions: ${why}`, 'warn'); }
    return '';
  }
}

/** `B2521`: the model's next edit, asked only with a model picked; a failure shows nothing. */
async function _nextAsk(doc, ctx, signal) {
  if (!_completeOn()) return null;
  try {
    const got = await _api('/api/code/next_edit', { method: 'POST', signal, body: {
      project: _project, path: doc.path, pick: _settings.complete_model,
      first: ctx.first, cursor: ctx.cursor, lines: ctx.lines, edits: ctx.edits,
    } });
    return got && got.jump ? got.jump : null;
  } catch (_e) {
    return null;   // the completion's own message already says what is wrong
  }
}

/** `:w` in Vim saves, as it does everywhere else. */
let _vimReady = false;
function _vimSave() {
  if (_vimReady || !_cm.Vim) return;
  _vimReady = true;
  const find = (adapter) => {
    const view = adapter && adapter.cm6;
    const g = _groups.find((x) => x.view === view);
    return g ? _docs.get(g.active) : null;
  };
  _cm.Vim.defineEx('write', 'w', (adapter) => { const d = find(adapter); if (d) _save(d); });
  _cm.Vim.defineEx('wall', 'wa', () => { _saveAll(); });
}

/* ───────────── the project ───────────── */

async function _pickProject() {
  if (!_win) return;
  let where = '';
  let listing = null;
  const recent = (_settings.recent_projects || []).filter((p) => p !== _project);
  const body = _el('div', 'cde-picker');
  const paint = async () => {
    body.textContent = '';
    if (recent.length && !where) {
      body.appendChild(_el('p', 'cde-field-l', 'Recent'));
      const ul = _el('ul', 'cde-picker-list');
      for (const p of recent) {
        const li = _el('li');
        const b = _btn(_base(p), () => { _closeLayer(); _setProject(p); }, 'cde-picker-item');
        b.title = p;
        b.appendChild(_el('span', 'cde-pi-detail', p));
        li.appendChild(b);
        ul.appendChild(li);
      }
      body.appendChild(ul);
    }
    try {
      listing = await _api(`/api/workspace/browse${where ? `?path=${_q(where)}` : ''}`);
    } catch (e) {
      body.appendChild(_el('p', 'cde-dialog-s', e.message));
      return;
    }
    where = listing.path;
    const head = _el('div', 'cde-picker-head');
    if (listing.parent) head.appendChild(_btn('Up', () => { where = listing.parent; paint(); }));
    head.appendChild(_el('span', 'cde-picker-path', listing.path));
    body.appendChild(head);
    if (listing.where !== 'workstation') {
      body.appendChild(_el('p', 'cde-dialog-s', 'The Code window opens folders in your workstation. Turn your workstation on in Settings first.'));
      return;
    }
    const ul = _el('ul', 'cde-picker-list');
    for (const d of listing.dirs || []) {
      const li = _el('li');
      const b = _btn(d.name, () => { where = d.path; paint(); }, 'cde-picker-item');
      b.prepend(_svg('folder', 15));
      li.appendChild(b);
      ul.appendChild(li);
    }
    if (!(listing.dirs || []).length) ul.appendChild(_el('li', 'cde-dialog-s', 'No folders in here.'));
    body.appendChild(ul);
    const open = _btn('Open this folder', () => { _closeLayer(); _setProject(listing.path); }, 'cde-btn-primary');
    open.disabled = !listing.selectable;
    if (!listing.selectable) open.title = 'This folder holds your sign-ins or settings; pick a folder inside it.';
    body.appendChild(open);
  };
  const p = _dialog({
    title: 'Open project',
    text: 'A folder in your workstation home. New projects usually go in projects/.',
    node: body,
    buttons: [{ id: 'cancel', label: 'Cancel' }],
  });
  paint();
  await p;
}

/** Whether the open project may be left: true with nothing unsaved, or once
 *  the person saved or dropped their changes. */
async function _mayLeave() {
  if (!_anyDirty()) return true;
  const got = await _dialog({
    title: 'Save your changes first?',
    text: 'Files in this project have changes that are not saved.',
    buttons: [{ id: 'save', label: 'Save all', primary: true }, { id: 'drop', label: 'Don’t save', danger: true }, { id: 'cancel', label: 'Cancel' }],
  });
  if (!got || got.button === 'cancel') return false;
  if (got.button === 'save' && !(await _saveAll())) return false;
  if (got.button === 'drop') _discardAll();
  return true;
}

/** `B2443`: Don't save for every open file: none is written as it closes. */
function _discardAll() {
  for (const d of _docs.values()) if (_dirty(d)) d.discard = true;
}

/* ───────────── `code-ide` P41 (`B2652`): parallel attempts ───────────── */

let _attempts = null;

/** The Attempts tab's one view, kept across its tab's redraws. */
function _attemptsView() {
  if (!_attempts) {
    _attempts = createAttemptsView({
      api: _api,
      project: () => _project,
      ui: { el: _el, btn: (t, f, c) => _btn(t, f, c) },
      status: _status,
      dialog: _dialog,
      confirm: async ({ title, text, yes, danger }) => {
        const got = await _dialog({ title, text, buttons: [{ id: 'yes', label: yes, primary: true, danger: !!danger }, { id: 'no', label: 'Cancel' }] });
        return !!got && got.button === 'yes';
      },
      models: () => (_chat ? _chat.models() : []),
      model: () => (_chat ? _chat.model() : null),
      leadSession: (task) => _leadSession(task),
      open: (path) => open({ path }),
      // The files the take wrote come back into the tree and any open editor.
      changed: () => { _refreshTree(); _changedByAgent(null); },
    });
  }
  return _attempts;
}

/** A chat of its own to lead a set of attempts: their reports come back to it. */
async function _leadSession(task) {
  const m = _chat ? _chat.model() : null;
  if (!m || !m.model) throw new Error('Pick a model for the agent first.');
  const fd = new FormData();
  fd.append('name', `Attempts: ${String(task).slice(0, 60)}`);
  fd.append('endpoint_url', m.url || '');
  fd.append('model', m.model);
  fd.append('skip_validation', 'true');
  if (m.endpoint_id) fd.append('endpoint_id', m.endpoint_id);
  const res = await fetch('/api/session', { method: 'POST', credentials: 'same-origin', body: fd });
  let out = null;
  try { out = await res.json(); } catch (_) { out = null; }
  if (!res.ok || !out || !out.id) throw new Error((out && typeof out.detail === 'string' && out.detail) || 'A chat to lead the attempts could not be started.');
  return out.id;
}

/** The Attempts tab, and with `ask` the dialog that starts a set. */
function _openAttempts(ask) {
  if (!_project) { _status('Open a project first.', 'error'); return; }
  const key = 'attempts:';
  if (!_docs.has(key)) _docs.set(key, { path: key, kind: 'attempts', pseudo: true, ed: [], size: 0 });
  _show(_focus, key);
  if (ask) _attemptsView().start();
}

/** `code-ide` P34 (`B2644`): a new project from a language's own
 *  generator, opened once it is made. */
async function _newProject() {
  // Unsaved changes are asked about as the new project opens (`_setProject`).
  if (_packs) await _packs.newProject();
}

/** `code-ide` P19 (`B2433`): close the project and show the welcome page's
 *  list of projects, the person's recent ones and those in their workstation. */
async function _closeProject() {
  if (!_project || !(await _mayLeave())) return;
  ++_gen;
  _reset();
  _project = '';
  // `B2441`, `B2442`: the agent, source control, the debugger and the review
  // leave the project too, so nothing on the welcome page acts in the one
  // just closed.
  if (_chat) _chat.setProject('');
  // `B2524`: the terminal leaves with it; the project's shells keep running.
  _projectRoot = '';
  if (_term) _term.setProject('', '');
  if (_scm) _scm.refresh();
  if (_debug) _debug.setProject();
  if (_review && _review.isShown()) _review.hide();
  _hideSwitch();
  _status('');
  _renderTree();
  for (const g of _groups) _renderTabs(g);
  _syncTitle();
}

async function _setProject(path) {
  if (!path || path === _project) return;
  // `B2442`: a folder that holds projects (home, the projects folder) is
  // never opened as one, whichever way it was picked.
  await _holdersNow();
  if (_isHolder(path)) { _status('That folder holds your projects. Pick one of them to open.', 'warn'); return; }
  if (!(await _mayLeave())) return;
  const gen = ++_gen;
  _reset();
  _project = path;
  _status(`Opening ${_base(path)}…`);
  let top = null;
  try {
    top = await _loadDir('');
  } catch (e) {
    if (gen !== _gen) return;
    _project = '';
    _projectRoot = '';
    if (_term) _term.setProject('', '');
    _status(e.message, 'error');
    _renderTree();
    for (const g of _groups) _renderTabs(g);
    _syncTitle();
    return;
  }
  if (gen !== _gen) return;
  _status('');
  // `B2524`: where the project really is (a link in the home resolves into the
  // projects folder). The terminal follows the project, and the recent list
  // keeps one entry for one folder however it was reached.
  _projectRoot = (top && typeof top.project === 'string' && top.project) || path;
  if (_term) _term.setProject(path, _projectRoot);
  // `B2564`: a shared project the person may only read says so.
  _readProjects().then(() => { if (gen === _gen && _readsOnly()) _status(READ_ONLY_WORDS, 'warn'); }).catch(() => {});
  // `code-ide` P27 (`B2444`): the project gets AGENTS.md and notes.md, kept
  // out of git, where it has none; the tree shows them once they're made.
  _api('/api/code/project/notes', { method: 'POST', body: { project: path } }).then((got) => {
    if (gen === _gen && got && got.made && got.made.length) _loadDir('').then(() => _renderTree()).catch(() => {});
  }).catch(() => { /* a project that can't take them opens as before */ });
  const recent = [_projectRoot, ...(_settings.recent_projects || []).filter((p) => p !== path && p !== _projectRoot)].slice(0, 10);
  if (JSON.stringify(recent) !== JSON.stringify(_settings.recent_projects || [])) _saveSettings({ ..._settings, recent_projects: recent });
  _renderTree();
  for (const g of _groups) _renderTabs(g);
  _syncTitle();
  _watchLoop(gen);
  _problemsLoop(gen);
  if (_presence) _presence.start();
  // `code-ide` P25 (`B2439`): the folders it had open, the agent, source
  // control and what waits for review all start now, side by side; none of
  // them waits for the language servers any more.
  _restoreDirs(gen);
  if (_chat) _chat.setProject(path);
  if (_scm) _scm.refresh();
  if (_debug) _debug.setProject();
  if (_review && _review.isShown()) _review.hide();
  const pending = _loadPending();
  // Which files have a language server here, before the tabs open, so each
  // opens with its own; a slow answer does not hold the tabs up for long.
  await Promise.race([_loadLsp(gen), new Promise((r) => setTimeout(r, 3000))]);
  await pending;
  if (gen !== _gen) return;
  // The tabs this project had open last time on this device.
  let tabs = [];
  try { tabs = JSON.parse(localStorage.getItem(TABS_LS + path) || '[]'); } catch (_) { tabs = []; }
  if (Array.isArray(tabs)) for (const t of tabs.slice(0, 12)) if (typeof t === 'string' && gen === _gen) await _open(t, 0);
  if (gen === _gen) await _openKept(gen);
}

function _saveTabs() {
  if (!_project) return;
  const open = [...new Set(_groups.flatMap((g) => g.paths))].filter((p) => !_pseudo(p));
  try { localStorage.setItem(TABS_LS + _project, JSON.stringify(open.slice(0, 12))); } catch (_) { /* private mode */ }
}

function _reset() {
  for (const g of _groups) {
    if (g.view) g.view.destroy();
    g.el.remove();
  }
  _groups = [];
  for (const p of [..._docs.keys()]) _dropDoc(p);
  _tree.clear();
  _files = null;
  _sel = '';
  _focus = 0;
  _searchState.results = null;
  _lspEnds = null;
  _lspNames = new Map();
  _branch = '';
  _outline = null;          // `B2586`
  _problems = { files: {}, seq: 0, servers: [] };
  clearTimeout(_pendingTimer);
  _pending = { files: new Map(), mine: [], asks: [] };
  _pendingGuard.bump();      // a read still out belongs to the project left
  _inlineAsks.clear();       // `B2441`: a Ctrl+K ask is one project's
  _stopAt = null;            // `B2442`: a paused line is one project's too
  if (_win) {
    _ensureGroups(1);
    _renderResults();
    _renderProblems();
  }
}

/* ───────────── the bars ───────────── */

function _syncBar() {
  if (!_win) return;
  _win.workspace?.schedule();
  if (!_win.outline.hidden) _outlineTick();
  const g = _groups[_focus];
  const doc = g && _docs.get(g.active);
  const text = doc && doc.kind === 'text' && g.view;
  // `B2605`: each written only when it changes (`_put`), since this runs on every key.
  _put(_win.cursor, text ? E.cursorLabel(g.view.state) : '');
  _put(_win.lang, text ? (doc.langOverride || E.languageFor(_cm, doc.path)).name : '');
  _prop(_win.lang, 'hidden', !text);
  _put(_win.indent, `${_settings.indent_with_tabs ? 'Tabs' : 'Spaces'}: ${_settings.tab_size}`);
  _put(_win.keys, _settings.keymap === 'vim' ? 'Vim' : _settings.keymap === 'emacs' ? 'Emacs' : '');
  _prop(_win.keys, 'hidden', !_win.keys.textContent);
  // `B2581`
  _put(_win.eol, text ? FL.eolLabel(doc.eol) : '');
  _prop(_win.eol, 'title', text ? `Line endings: ${FL.eolLabel(doc.eol)}. The file is saved with the endings it came with.` : '');
  _prop(_win.eol, 'hidden', !text);
  _paintServer(text ? doc.path : '');
  _paintBranch();
  _paintBarProblems();
  _paintMode();
  if (g) _paintCrumbs(g);
}

/** `B2581`: the file's language server, and whether it is running yet. */
function _paintServer(path) {
  const el = _win && _win.server;
  if (!el) return;
  const name = path && _lspFor(path) ? _lspName(path) : '';
  _prop(el, 'hidden', !name);
  if (!name) return;
  const running = (_problems.servers || []).some((x) => x.name === name);
  _put(el, name);
  if (el.classList.contains('is-on') !== running) el.classList.toggle('is-on', running);
  _prop(el, 'title', running ? `Language server: ${name}, running` : `Language server: ${name}, starting`);
  _attr(el, 'aria-label', el.title);
}

function _paintBranch() {
  const el = _win && _win.branch;
  if (!el) return;
  _prop(el, 'hidden', !_branch);
  _put(el.querySelector('.cde-bar-branch-name'), _branch);
  _attr(el, 'aria-label', _branch ? `Branch ${_branch}. Open source control` : 'Source control');
}

function _paintBarProblems() {
  const el = _win && _win.problemsBtn;
  if (!el) return;
  const count = LS.problemCount(_problems.files);
  const any = count.errors + count.warnings > 0;
  _prop(el, 'hidden', !any && !(_problems.servers || []).length);
  _put(el.querySelector('.cde-bar-problems-n'), count.label || 'No problems');
  if (el.classList.contains('has-errors') !== count.errors > 0) el.classList.toggle('has-errors', count.errors > 0);
  _attr(el, 'aria-label', `${count.label || 'No problems'}. Open Problems`);
}

function _syncTitle({ statusOnly = false } = {}) {
  if (!_win) return;
  const g = _groups[_focus];
  const doc = g && _docs.get(g.active);
  _put(_win.file, doc ? _docLabel(doc) : '');
  _put(_win.projectName, _project ? _base(_project) : 'No project');
  _prop(_win.projectName, 'title', _project ? `${_project}: switch project` : 'Open a project');
  _prop(_win.backBtn, 'hidden', !_project);
  _put(_win.projectBtn.querySelector('.cde-project-label'), _project ? _base(_project) : 'Open project');
  codePage().follow({ project: _project, path: g && g.active && !_pseudo(g.active) ? g.active : '', statusOnly });
  const dirty = [..._docs.values()].filter(_dirty).length;
  if (dirty && !_win.status.classList.contains('cde-tone-error') && !_win.status.classList.contains('cde-tone-warn')) {
    _status(`${dirty} ${dirty === 1 ? 'file has' : 'files have'} unsaved changes`);
  } else if (!dirty && /unsaved changes$/.test(_win.status.textContent)) {
    _status('All saved', 'ok');
  }
}

/** `B2522`: the regions F6 moves between, in order, each as [name, element]; only shown ones. */
function _regions() {
  if (!_win) return [];
  const out = [];
  const shown = (el) => el && !el.closest('[hidden], [inert]') && el.getClientRects().length > 0;
  if (!_win.main.classList.contains('cde-side-off')) {
    const pane = [..._win.side.children].find((c) => c.getAttribute('role') !== 'tablist' && shown(c)) || _win.side;
    if (shown(pane)) out.push(['Side bar', pane]);
  }
  for (const g of _groups) if (g.view && shown(g.view.dom)) out.push(['Editor', g.view.dom]);
  if (_term && shown(_term.node)) out.push(['Terminal', _term.node]);
  const conversation = _win.workspace?.region() || (_chat && ['Agent', _chat.node.querySelector('.cde-chat:not([hidden])')]);
  if (conversation && shown(conversation[1])) out.push(conversation);
  const bar = _win.status && _win.status.closest('.cde-bar');
  if (shown(bar)) out.push(['Status bar', bar]);
  return out;
}

/** Focus the first sensible thing in a region: the editor's text, the
 *  terminal's input, the tree's current row, the agent's box, a button. */
function _focusIn(el) {
  // Other conversations stay mounted with their drafts. Do not stop on
  // an invisible editor, a disabled viewer input, or a closed drawer.
  for (const selector of ['.cm-content', '.xterm-helper-textarea', '#message', '.cde-chat-input',
    '.cde-team-write textarea:not([disabled])',
    '[role="treeitem"][tabindex="0"], .cde-row[tabindex="0"]',
    'textarea:not([disabled]), input:not([disabled]):not([type="hidden"])',
    'button:not([disabled]), [tabindex="0"], a[href], select']) {
    for (const pick of el.querySelectorAll(selector)) {
      if (!pick.getClientRects().length || pick.closest('[hidden], [inert]')) continue;
      pick.focus();
      if (document.activeElement === pick) return true;
    }
  }
  return false;
}

function _nextRegion(step) {
  const list = _regions();
  if (!list.length) return;
  const at = list.findIndex(([, el]) => el.contains(document.activeElement));
  for (let i = 1; i <= list.length; i += 1) {
    const [name, el] = list[(((at === -1 ? (step > 0 ? -1 : 0) : at) + step * i) % list.length + list.length) % list.length];
    if (_focusIn(el)) { _announce(name); return; }
  }
}

function _keys(e) {
  const mod = e.ctrlKey || e.metaKey;
  const k = e.key.toLowerCase();
  // `B2335`: typing in the editor takes over from the agent being followed.
  if (_follow && e.target && e.target.closest && e.target.closest('.cm-editor') && takesOver(e)) _follow.typed();
  // Ctrl+` (the key left of 1, whatever it prints) shows the terminal.
  const tick = e.code === 'Backquote' || e.key === '`';
  if (e.ctrlKey && tick) {
    e.preventDefault();
    e.stopPropagation();
    if (_term) { if (e.shiftKey) _term.newTerminal(); else _term.toggle(); }
    return;
  }
  // `B2522`: F6 and Shift+F6 move between the window's regions (files, editor,
  // terminal, agent, status bar), as in other editors; while something is
  // being debugged F6 pauses it instead. It works from inside the terminal
  // too, so the shell is never a trap for the keyboard.
  if (e.key === 'F6' && !mod && !e.altKey && !(_debug && _debug.running())) {
    e.preventDefault();
    e.stopPropagation();
    _nextRegion(e.shiftKey ? -1 : 1);
    return;
  }
  // Inside a terminal every other key is the shell's (Ctrl+P, B, G and the
  // rest), except the command palette.
  if (e.target && e.target.closest && e.target.closest('.cde-term-host')) {
    if (!((mod && e.shiftKey && k === 'p') || e.key === 'F1')) return;
  }
  // In the agent's box, keys are typing, except the window's own chords.
  if (e.target && e.target.closest && e.target.closest('.cde-chat-form')
      && !((mod && e.shiftKey && k === 'p') || e.key === 'F1' || (e.ctrlKey && e.altKey))) return;
  // In Emacs keys, Ctrl+B, P and G move and cancel inside the editor.
  if (_settings.keymap === 'emacs' && e.ctrlKey && !e.shiftKey && !e.altKey && 'bpg'.includes(k)
      && e.target.closest && e.target.closest('.cm-editor')) return;
  let act = null;
  if (mod && e.shiftKey && k === 'p') act = () => _palette('>');
  else if (e.key === 'F1') act = () => _palette('>');
  else if (mod && !e.shiftKey && !e.altKey && k === 'p') act = () => _quickOpen();
  else if (mod && e.shiftKey && k === 'f') act = () => _sidePane('search');
  else if (mod && e.shiftKey && k === 'g') act = () => _sidePane('scm');
  else if (mod && e.shiftKey && k === 'm') act = () => _sidePane('problems');
  else if (mod && e.shiftKey && k === 'o') act = () => _symbolsInFile();
  else if (e.ctrlKey && e.altKey && k === 't') act = () => _symbolsInProject();
  else if (e.ctrlKey && e.altKey && k === 'g') act = () => _toggleBlame();
  else if (e.ctrlKey && e.altKey && k === 'o') act = () => _switchProject();
  else if (e.ctrlKey && e.altKey && k === 'r') act = () => revealInTree();
  else if (mod && !e.shiftKey && !e.altKey && k === 'g') act = () => _goToLine();
  else if (mod && !e.shiftKey && k === 'b') act = () => _toggleSide();
  // `B2529`: by the key's place, not its character, so AltGr+ß (a backslash
  // on a German keyboard, which reads as Ctrl+Alt) still types one.
  else if (e.ctrlKey && e.altKey && !e.shiftKey && e.code === 'Backslash') act = () => _join(_focus);
  else if (mod && !e.altKey && e.key === '\\') act = () => _split();
  else if (mod && e.altKey && k === 's') act = () => _saveAll();
  else if (mod && e.altKey && k === 'w') act = () => { const g = _groups[_focus]; if (g?.active) _closeTab(_focus, g.active); };
  else if (mod && e.key === ',') act = () => _openSettings();
  else if (e.ctrlKey && e.altKey && k === 'i') act = () => _chat && _chat.toggle();
  else if (e.ctrlKey && e.altKey && k === 'l') act = () => _chat && _chat.askAboutSelection();
  else if (e.ctrlKey && e.altKey && k === 'f') act = () => _follow && _follow.resume();
  else if (e.ctrlKey && e.altKey && k === 'k') act = () => _inlineHere();
  else if (e.altKey && !mod && k === 'z') act = () => _saveSettings({ ..._settings, word_wrap: !_settings.word_wrap });
  else if (mod && e.shiftKey && k === 'd') act = () => _sidePane('run');
  else if (_debug && /^F(5|6|9|10|11)$/.test(e.key) && !e.altKey && !e.metaKey
           && !(e.target && e.target.closest && e.target.closest('.cde-tree'))) act = () => _debug.key(e);
  if (!act) {
    if (!e.altKey && !mod) queueMicrotask(_syncBar);
    return;
  }
  e.preventDefault();
  e.stopPropagation();
  act();
}

/* ───────────── open and close ───────────── */

function _teardown() {
  if (!_win) return;
  ++_gen;
  clearTimeout(_autosave);
  window.removeEventListener('beforeunload', _onBeforeUnload);
  document.removeEventListener('selectionchange', _syncBarSoon);
  for (const g of _groups) if (g.view) g.view.destroy();
  _groups = [];
  _win.workspace?.destroy();
  if (_term) { _term.destroy(); _term = null; }
  if (_chat) { _chat.destroy(); _chat = null; }
  if (_review) { _review.destroy(); _review = null; }
  _try = null;
  _scm = null;
  if (_debug) { _debug.destroy(); _debug = null; }
  if (_presence) { _presence.destroy(); _presence = null; }
  _follow = null;
  _stopAt = null;
  for (const p of [..._docs.keys()]) _dropDoc(p);
  _tree.clear();
  _files = null;
  _project = '';
  const modal = _win.modal;
  _win = null;
  if (modal.parentNode) modal.parentNode.removeChild(modal);
  // Closed on the page: the chat comes back where the page was.
  if (modal.classList.contains('cde-paged')) codePage().dock();
}

let _barFrame = 0;
function _syncBarSoon() {
  if (_barFrame) return;
  _barFrame = requestAnimationFrame(() => { _barFrame = 0; _syncBar(); });
}

/**
 * Open the Code window, or bring it forward. `opts.project` opens that
 * folder (absolute, in the workstation); otherwise the last one.
 */
export async function openCode(opts = {}) {
  if (_win && Modals.isRegistered(MODAL_ID)) {
    if (Modals.isMinimized(MODAL_ID)) Modals.restore(MODAL_ID);
    else Modals.showWindow(MODAL_ID);
    const want = await _realProject(opts.project, opts.path);
    if (want && want !== _project) await _setProject(want);
    return true;
  }
  if (_win) _teardown();
  try {
    _cm = await E.loadCM();
  } catch (e) {
    _say('The editor could not load. Reload the page and try again.');
    return false;
  }
  if (!_sync) _sync = _cm.state.Annotation.define();
  if (_win) return true;   // opened while the editor loaded
  _win = _build();
  _paintShowAll();
  _readProjects().catch(() => { /* the switcher asks again */ });   // `B2439`
  placed('dock');
  _term = createTerminalPanel({
    api: _api,
    project: () => _project,
    ibtn: _ibtn,
    say: _say,
    status: _status,
    fontSize: () => _settings.font_size,
    screenReader: () => !!_settings.screen_reader,
    leave: () => { const g = _groups[_focus]; if (g && g.view) g.view.focus(); },
    onChange: _syncTermBtn,
  });
  _win.center.appendChild(_term.node);
  if (_project) _term.setProject(_project, _projectRoot);   // `B2524`
  _review = createReviewPane({
    cm: _cm, E, api: _api,
    project: () => _project,
    btn: _btn, ibtn: _ibtn, status: _status,
    confirm: async ({ title, text, yes }) => {
      const got = await _dialog({ title, text, buttons: [{ id: 'yes', label: yes, primary: true, danger: true }, { id: 'no', label: 'Not now' }] });
      return !!got && got.button === 'yes';
    },
    onSaved: (path) => _changedByAgent([path]),
    open: (path, line) => open({ path, line }),
    onShown: (on) => { if (_win) _win.center.classList.toggle('cde-reviewing', on); },
    // `code-ide` P14: what waits for Accept or Deny, and the person's own lines.
    pending: {
      state: () => _pending,
      accept: (paths) => _acceptFiles(paths),
      deny: async (path) => { const got = await _viewFor(path); if (got) _denyAll(got.doc, got.view); },
      clearMine: (ids) => _clearMine(ids),
    },
  });
  _win.center.insertBefore(_review.node, _win.groups);
  _scm = createScmPane({
    api: _api,
    project: () => _project,
    btn: _btn, ibtn: _ibtn, status: _status, announce: _announce,
    confirm: async ({ title, text, yes }) => {
      const got = await _dialog({ title, text, buttons: [{ id: 'yes', label: yes, danger: true }, { id: 'no', label: 'Cancel', primary: true }] });
      return !!got && got.button === 'yes';
    },
    ask: async ({ title, text, fields }) => {
      const got = await _dialog({ title, text, fields, buttons: [{ id: 'ok', label: 'Make it', primary: true }, { id: 'no', label: 'Cancel' }] });
      return got && got.button === 'ok' ? got.values : null;
    },
    open: (path, line) => open({ path, line }),
    openProject: (path) => _setProject(path),
    indexChanged: _indexChanged,
    filesChanged: (paths) => _changedByAgent(paths),
    onCount: (n) => { if (_win) _win.sideTabs.scm.lastChild.textContent = n ? String(n) : ''; },
    // `B2581`: the branch, for the status bar.
    onState: (st) => { _branch = branchLabel(st); _paintBranch(); },
  });
  _win.side.appendChild(_scm.node);
  _debug = createDebugPane({
    api: _api,
    project: () => _project,
    btn: _btn, ibtn: _ibtn, status: _status,
    ask: async ({ title, text, fields }) => {
      const got = await _dialog({ title, text, fields, buttons: [{ id: 'ok', label: 'Keep', primary: true }, { id: 'no', label: 'Cancel' }] });
      return got && got.button === 'ok' ? got.values : null;
    },
    pick: (source, placeholder) => _palette('', async (q) => source(q), placeholder),
    open: (path, line) => open({ path, line }),
    cursor: _cursorAt,
    paintBreakpoints: _paintBreakpoints,
    paintStop: _paintStop,
    runInTerminal: (cmd) => (_term ? _term.run(cmd) : false),
    handOver: (text) => _chat && _chat.handOver(text),
    show: () => _sidePane('run'),
    showRun: () => _sidePane('run'),
    onTestFailures: (n) => { if (_win) _win.sideTabs.tests.lastChild.textContent = n ? String(n) : ''; },
  });
  _win.side.appendChild(_debug.node);
  _win.side.appendChild(_debug.testNode);
  // `code-ide` P34 (`B2643`): what each language needs, installed on a press.
  _packs = createPacksPane({
    api: _api,
    btn: _btn, status: _status,
    dialog: _dialog,
    confirm: async ({ title, text, yes, danger }) => {
      const got = await _dialog({ title, text, buttons: [{ id: 'yes', label: yes, primary: true, danger: !!danger }, { id: 'no', label: 'Cancel' }] });
      return !!got && got.button === 'yes';
    },
    show: () => _sidePane('langs'),
    openProject: (path) => _setProject(path),
  });
  _win.side.appendChild(_packs.node);
  // `B2330`: try the app — its dev server, or its Android build — in the Run pane.
  _try = createTryIt({
    api: _api,
    project: () => _project,
    btn: _btn, status: _status,
    ask: async ({ title, text, fields }) => {
      const got = await _dialog({ title, text, fields, buttons: [{ id: 'ok', label: 'Start', primary: true }, { id: 'no', label: 'Cancel' }] });
      return got && got.button === 'ok' ? got.values : null;
    },
    confirm: async ({ title, text, yes }) => {
      const got = await _dialog({ title, text, buttons: [{ id: 'yes', label: yes, primary: true }, { id: 'no', label: 'Cancel' }] });
      return !!got && got.button === 'yes';
    },
    runInTerminal: (cmd) => (_term ? _term.run(cmd) : false),
    handOver: (text) => _chat && _chat.handOver(text),
    showPage: (shot) => { if (!_review) return; if (!_review.isShown()) _review.show(); _review.showPage(shot); },
  });
  _debug.node.insertBefore(_try.node, _debug.node.querySelector('.cde-debug-sec'));
  _chat = createCodeLanes({
    api: _api,
    project: () => _project,
    ibtn: _ibtn, btn: _btn, status: _status,
    choose: async (spec) => { const got = await _dialog(spec); return got ? got.button : null; },
    files: () => _fileList(),
    readFile: async (path) => {
      const got = await _fetchFile(path);
      if (got.binary || got.too_large || typeof got.text !== 'string') throw new Error('it is not a text file the editor can read');
      return got.text;
    },
    selection: _selection,
    runInTerminal: (cmd) => (_term ? _term.run(cmd) : false),
    review: (base, words) => _review && _review.show(base, words),
    // Relative to the project (an outside agent's `wrote`), or null for any.
    filesChanged: (paths) => _changedByAgent(Array.isArray(paths) ? paths : null),
    open: (path, line) => open({ path, line }),
    onShown: (on) => {
      if (!_win) return;
      _win.main.classList.toggle('cde-chat-on', on);
      _win.workspace?.agentShown(on);
      _win.agentBtn.classList.toggle('is-on', on);
      _win.agentBtn.setAttribute('aria-pressed', String(on));
      try { localStorage.setItem(CHAT_LS, on ? '1' : '0'); } catch (_) { /* private mode */ }
    },
  });
  _win.main.appendChild(_chat.node);
  // `B2331`: who is working in the project, under the status line.
  // `B2335`: alongside the agent, or watching it.
  _follow = createFollow({
    open: (path) => _open(path, _focus),
    reveal: (path, pos) => {
      const g = _groups[_focus];
      if (!g || g.active !== path || !g.view) return;
      const at = Math.min(pos, g.view.state.doc.length);
      g.view.dispatch({ effects: _cm.view.EditorView.scrollIntoView(at, { y: 'center' }) });
    },
    current: () => (_groups[_focus] ? _groups[_focus].active : ''),
    status: _status,
  });
  _follow.setMode(_settings.follow_mode, { quiet: true });
  _follow.onChange(_paintMode);
  _presence = createPresence({
    api: _api,
    project: () => _project,
    status: _status,
    dialog: _dialog,
    onChange: (got) => { _win?.workspace?.presence(got); for (const g of _groups) _renderTabs(g); _pendingSoon(); if (_follow) _follow.presence(got); },
  });
  _win.content.insertBefore(_presence.node, _win.main);
  // `code-ide` P19 (`B2433`): the offer to follow an agent to its project.
  _win.switchBar = _el('div', 'cde-switch');
  _win.switchBar.hidden = true;
  _win.switchBar.setAttribute('role', 'status');
  _win.content.insertBefore(_win.switchBar, _win.main);
  _win.workspace = createCodeWorkspace({
    win: _win, chat: _chat, cm: _cm, page: codePage(), el: _el, btn: _btn, ibtn: _ibtn, svg: _svg,
    active: _workspaceDoc, viewer: _readsOnly, role: () => _sharedOf(_project)?.role,
    split: _split, two: () => _groups.length > 1, dialog: _dialog, status: _status,
    save: _save, share: _shareProject, base: _base, project: () => _project, open: path => _open(_relPath(path)),
    quick: _quickOpen, keys: _keys, side: _toggleSide,
  });
  document.body.appendChild(_win.modal);
  Modals.register(MODAL_ID, { restoreFn: () => _syncBar(), closeFn: _teardown });
  Modals.injectMinimizeButton(_win.modal, MODAL_ID);
  makeWindowDraggable(_win.modal, {
    content: _win.content, header: _win.header,
    skipSelector: 'button, input, textarea, select, label, form', minWidth: 520, minHeight: 360,
  });
  window.addEventListener('beforeunload', _onBeforeUnload);
  document.addEventListener('selectionchange', _syncBarSoon);
  if (_phone()) _toggleSide(false);
  _ensureGroups(1);
  _renderTabs(_groups[0]);
  _renderTree();
  await _loadSettings();
  _syncBar();
  // `code-ide` P19 (`B2433`): a folder that holds projects (the home, the
  // projects folder) is never opened as one, from a caller or from recents.
  await _holdersNow();
  const start = opts.project ? await _realProject(opts.project, opts.path)
    : (_settings.recent_projects || []).find((p) => !_isHolder(p));
  if (start) await _setProject(start);
  else _pickProject();
  // Terminals from before a reload, or another tab, carry on where they were.
  if (_term) _term.attachAll();
  // Opening a project from a conversation keeps that conversation beside
  // it. An explicitly chosen project-agent lane still reopens as before.
  let chatOn = !_phone() && !isCodeRoute(window.location.hash);
  try { const v = localStorage.getItem(CHAT_LS); if (v !== null) chatOn = v === '1'; } catch (_) { /* private mode */ }
  if (_chat && chatOn && !_phone() && window.innerWidth >= 1024
    && !document.documentElement.classList.contains('apollo-view')) _chat.show();
  _focusLoop(_win);
  return true;
}

/* ───────────── following an agent to its project (`code-ide` P19, `B2433`) ───────────── */

// The owner, 2026-12-05: "when an agent is in-work it should auto populate in
// the IDE", and with another project in view, "Would you like to switch to the
// new Project {project name}". The server keeps the project each agent of the
// person's last worked in (`src/code_focus.py`); this asks for it.

let _focusSeq = 0;                    // the newest record already acted on
const _focusDeclined = new Set();     // projects the person said "Not now" to
const FOCUS_POLL_MS = 4000;

async function _focusLoop(win) {
  while (_win === win) {
    if (!document.hidden) {
      let got = null;
      try { got = (await _api(`/api/code/focus?since=${_focusSeq}`)).focus; } catch (_) { got = null; }
      if (_win !== win) return;
      if (got && got.seq > _focusSeq) {
        _focusSeq = got.seq;
        await _followTo(got);
      }
    }
    await new Promise((r) => setTimeout(r, FOCUS_POLL_MS));
  }
}

async function _followTo(got) {
  if (!_win || !got.project) return;
  if (got.project === _project) { _hideSwitch(); return; }
  if (!_project) {
    // Nothing open: the agent's project opens, with the file it touched.
    _closeLayer();
    await _setProject(got.project);
    if (_project !== got.project) return;
    _status(`Opened ${got.name}: ${got.agent_name} is working in it.`, 'ok');
    if (got.path) _open(got.path).catch(() => {});
    return;
  }
  if (_focusDeclined.has(got.project)) return;
  _offerSwitch(got);
}

function _offerSwitch(got) {
  const bar = _win.switchBar;
  bar.textContent = '';
  const icon = _el('span', 'cde-switch-i');
  icon.appendChild(_svg('project', 16));
  bar.appendChild(icon);
  bar.appendChild(_el('span', 'cde-switch-t',
    `${got.agent_name} started working in ${got.name}. Would you like to switch to the new project ${got.name}?`));
  bar.appendChild(_btn('Switch', async () => {
    _hideSwitch();
    await _setProject(got.project);
    if (_project === got.project && got.path) _open(got.path).catch(() => {});
  }, 'cde-btn-primary'));
  bar.appendChild(_btn('Not now', () => { _focusDeclined.add(got.project); _hideSwitch(); }));
  bar.hidden = false;
}

function _hideSwitch() {
  if (_win && _win.switchBar) _win.switchBar.hidden = true;
}

function _syncTermBtn() {
  if (!_win || !_term) return;
  const n = _term.count();
  _win.termBtn.lastChild.textContent = n ? String(n) : '';
  _win.termBtn.classList.toggle('is-on', _term.isShown());
  _win.termBtn.setAttribute('aria-pressed', String(_term.isShown()));
}

/** Close the window, asking first when files have unsaved changes. */
export async function closeCode() {
  if (_win && _anyDirty()) {
    const got = await _dialog({
      title: 'Save your changes?',
      text: 'Some files have changes that are not saved.',
      buttons: [{ id: 'save', label: 'Save all', primary: true }, { id: 'drop', label: 'Don’t save', danger: true }, { id: 'cancel', label: 'Cancel' }],
    });
    if (!got || got.button === 'cancel') return false;
    if (got.button === 'save' && !(await _saveAll())) return false;
    if (got.button === 'drop') _discardAll();
  }
  if (Modals.isRegistered(MODAL_ID)) Modals.close(MODAL_ID);
  else _teardown();
  return true;
}

export function isCodeOpen() { return !!_win; }

/* ───────────── the page, and the whole tree (`code-ide` P12) ───────────── */

/** The window's own node, which the page (`codePage.js`) and the workspace
 *  column seat; null while the window is closed. */
export function windowNode() { return _win ? _win.modal : null; }

/** Where the window now sits, `page` or `dock`: its two page buttons say what
 *  a press does next. */
export function placed(where) {
  if (!_win) return;
  const paged = where === 'page';
  _win.workspace?.placed();
  // Returning via the Workstation button may keep the same active editor.
  // There is no tab change to put its project and file back in the URL.
  if (paged && window.location.hash === '#/code') _syncTitle();
  for (const b of _win.pageBtns) {
    const label = paged ? 'Put Code back beside the chat' : 'Open Code as its own page';
    b.title = label;
    b.setAttribute('aria-label', label);
    b.setAttribute('aria-pressed', String(paged));
    b.replaceChildren(_svg(paged ? 'dock' : 'page', b.classList.contains('cde-bar-ibtn') ? 14 : 16));
  }
  // Moving between hosts changes the editors' size; each measures again.
  requestAnimationFrame(() => { for (const g of _groups) if (g.view) g.view.requestMeasure(); });
}

/** On a phone, to its chip: there is nowhere beside the chat to stand. */
export function putAway() {
  if (_win && window.matchMedia('(max-width: 768px)').matches) Modals.minimize(MODAL_ID);
}

function _togglePage() {
  const page = codePage();
  if (page.isShown()) return page.dock();
  const g = _groups[_focus];
  return page.go({ project: _project, path: g && g.active && !_pseudo(g.active) ? g.active : '' });
}

function _paintShowAll() {
  if (!_win) return;
  const b = _win.allBtn;
  const label = _showAll ? 'Hide ignored files and dotfiles' : 'Show ignored files and dotfiles';
  b.title = label;
  b.setAttribute('aria-label', label);
  b.setAttribute('aria-pressed', String(_showAll));
  b.replaceChildren(_svg(_showAll ? 'preview' : 'eyeOff'));
  _win.tree.classList.toggle('cde-tree-showing-all', _showAll);
}

/** Show or hide dotfiles and what `.gitignore` hides, remembered on this device. */
async function _setShowAll(on) {
  _showAll = !!on;
  try { localStorage.setItem(ALL_LS, _showAll ? '1' : '0'); } catch (_) { /* private mode */ }
  _paintShowAll();
  // `B2439`: a closed folder kept from before was read under the other setting.
  for (const [k, v] of [..._tree]) if (k && !v.open) _tree.delete(k);
  await _refreshTree();
}

/**
 * Show a file in the tree: its folders opened, the row selected and scrolled
 * to, the Files tab in front. A file the tree hides (a dotfile, an ignored
 * one) turns on "show everything" first. With no path, the file in front.
 */
export async function revealInTree(path = '') {
  if (!_win || !_project) return false;
  const g = _groups[_focus];
  const want = String(path || (g && g.active) || '');
  if (!want || _pseudo(want)) return false;
  const parts = want.split('/').filter(Boolean);
  const name = parts[parts.length - 1];
  const dirs = parts.slice(0, -1).map((_p, i) => parts.slice(0, i + 1).join('/'));
  if (!_showAll && parts.some((p) => p.startsWith('.'))) await _setShowAll(true);
  const load = async () => {
    if (!_tree.has('')) await _loadDir('');
    for (const d of dirs) {
      if (!_tree.has(d) || !_tree.get(d).open) await _loadDir(d);   // `B2439`: a closed one may be old
      _tree.get(d).open = true;
    }
    _saveDirs();
  };
  try {
    await load();
    const parent = _tree.get(dirs.length ? dirs[dirs.length - 1] : '');
    const listed = (n, d) => !!(n && n.entries.some((e) => e.name === d));
    let hiddenSomewhere = !listed(parent, name);
    for (let i = 0; i < dirs.length && !hiddenSomewhere; i += 1) {
      hiddenSomewhere = !listed(_tree.get(i ? dirs[i - 1] : ''), parts[i]);
    }
    if (hiddenSomewhere && !_showAll) { await _setShowAll(true); await load(); }
  } catch (e) {
    _status(e.message, 'error');
    return false;
  }
  _sel = want;
  _sidePane('files');
  _toggleSide(true);
  _renderTree();
  const row = _win.tree.querySelector(`.cde-row[data-path="${CSS.escape(want)}"]`);
  if (row) { row.scrollIntoView({ block: 'center' }); row.focus(); }
  return !!row;
}

/** The project switcher: recent projects, then every folder in the person's
 *  projects folders in their workstation; "Browse…" opens the folder picker. */
// `code-ide` P25 (`B2439`): the workstation's projects, as last read. The
// switcher shows these at once and reads the list again behind them.
let _knownProjects = null;

// ── shared projects (`B2564`, team collaboration plan phase 8) ──────────────

/** The shared projects the person owns or can open: `{id, name, path, role, owner}`. */
let _sharedProjects = [];
const READ_ONLY_WORDS = 'You can read this project, and only the people who edit it change it. Its owner can make you an editor.';

function _sharedOf(path) {
  const p = String(path || '');
  return _sharedProjects.find((s) => p === s.path || p.startsWith(`${s.path}/`)) || null;
}

function _sharedNames() {
  return new Map(_sharedProjects.map((s) => [s.path, s.name]));
}

function _readsOnly() {
  const s = _sharedOf(_project);
  return !!(s && s.role === 'viewer');
}

/** Share the open project: the first time, it moves to a shared folder of its
 *  own (the person is asked first); then the share dialog. */
async function _shareProject() {
  if (!_project) return _pickProject();
  await _readProjects().catch(() => []);
  let s = _sharedOf(_project);
  if (s && s.role !== 'owner') { _status(`${s.owner} shares this project; only they share it on.`, 'warn'); return; }
  if (!s) {
    const got = await _dialog({
      title: `Share ${_base(_project)}?`,
      text: 'Sharing moves this project out of your own projects folder into a shared folder of its own, where the people you share it with work on it from their own workstations. Its files, history and settings move with it.',
      buttons: [{ id: 'move', label: 'Move and share', primary: true }, { id: 'cancel', label: 'Cancel' }],
    });
    if (!got || got.button !== 'move') return;
    if (!(await _mayLeave())) return;
    _status(`Moving ${_base(_project)} to a shared folder…`);
    let moved;
    try {
      moved = await _api('/api/code/projects/share', { method: 'POST', body: { project: _project } });
    } catch (e) {
      _status(e.message, 'error');
      return;
    }
    await _readProjects().catch(() => []);
    _project = '';
    await _setProject(moved.path);
    if (moved.partly) _status('Some files were not yours to give to the shared folder\'s group; the people you share with may not change those.', 'warn');
    s = _sharedOf(moved.path) || { id: moved.id, name: moved.name, path: moved.path, role: 'owner' };
  }
  const { openShareDialog } = await import('./shareDialog.js');
  openShareDialog({
    url: `/api/code/projects/${encodeURIComponent(s.id)}/shares`,
    oneUrl: (id) => `/api/code/projects/${encodeURIComponent(s.id)}/shares/${encodeURIComponent(id)}`,
    title: `Share “${s.name}” with people`,
    lead: 'An editor works on it from their own workstation, as themselves: their own terminal, agents and commits. A viewer reads it.',
    roles: ['viewer', 'editor'],
    roleWords: { viewer: 'Can read', editor: 'Can edit' },
  });
}

// ── review requests between people (`B2566`, plan phase 8) ─────────────────

const REVIEW_NEEDS_SHARE = 'Review requests are for shared projects. Share this project first, with the person you want to ask.';
const REVIEW_STATE_WORDS = { open: 'waiting', approved: 'approved', changes: 'changes asked', withdrawn: 'withdrawn' };

/** Ask someone who can open the shared project to look at the changed files. */
async function _askReview() {
  if (!_project) return _pickProject();
  await _readProjects().catch(() => []);
  const s = _sharedOf(_project);
  if (!s) { _status(REVIEW_NEEDS_SHARE, 'warn'); return; }
  if (s.role === 'viewer') { _status(READ_ONLY_WORDS, 'warn'); return; }
  let changed = [];
  try {
    const st = await _api(`/api/code/git/status?project=${_q(_project)}`);
    changed = (st.files || []).map((f) => f.path);
  } catch { /* no repository: the open files stand in */ }
  if (!changed.length) changed = [..._docs.keys()].filter((p) => _docs.get(p)?.kind === 'text');
  if (!changed.length) { _status('Nothing to review yet: change or open a file first.', 'warn'); return; }
  const list = _el('fieldset', 'cde-review-files');
  list.appendChild(_el('legend', 'cde-field-l', 'Files to review'));
  const boxes = changed.slice(0, 200).map((path) => {
    const l = _el('label', 'cde-check');
    const box = _el('input');
    box.type = 'checkbox';
    box.checked = true;
    box.value = path;
    l.appendChild(box);
    l.appendChild(_el('span', '', path));
    list.appendChild(l);
    return box;
  });
  const got = await _dialog({
    title: `Ask for a review of ${s.name}`,
    text: 'They hear of it in their inbox and answer here: approve, or ask for changes.',
    fields: [
      { name: 'reviewer', label: 'Their user name', placeholder: 'someone you share this project with' },
      { name: 'note', label: 'A note for them (optional)', placeholder: 'What to look at' },
    ],
    node: list,
    buttons: [{ id: 'ask', label: 'Ask', primary: true }, { id: 'cancel', label: 'Cancel' }],
    wide: true,
  });
  if (!got || got.button !== 'ask') return;
  const files = boxes.filter((b) => b.checked).map((b) => b.value);
  try {
    await _api('/api/code/reviews', { method: 'POST', body: { project: s.path, reviewer: got.values.reviewer, files, note: got.values.note } });
    _status(`Asked ${got.values.reviewer.trim()} to review ${files.length === 1 ? files[0] : `${files.length} files`}.`);
  } catch (e) {
    _status(e.message, 'error');
  }
}

/** The requests the person asked or was asked in this project, and their answers. */
async function _reviewRequests() {
  if (!_project) return _pickProject();
  await _readProjects().catch(() => []);
  const s = _sharedOf(_project);
  if (!s) { _status(REVIEW_NEEDS_SHARE, 'warn'); return; }
  let reviews;
  try {
    reviews = (await _api(`/api/code/reviews?project=${_q(s.path)}`)).reviews || [];
  } catch (e) {
    _status(e.message, 'error');
    return;
  }
  if (!reviews.length) { _status('No review requests in this project yet.'); return; }
  const source = async (q) => {
    const needle = q.toLowerCase();
    return reviews
      .filter((r) => !needle || `${r.by} ${r.reviewer} ${r.files.join(' ')} ${r.note}`.toLowerCase().includes(needle))
      .map((r) => ({
        label: r.for_me ? `${r.by} asks you: ${r.files.length === 1 ? r.files[0] : `${r.files.length} files`}` : `You asked ${r.reviewer}: ${r.files.length === 1 ? r.files[0] : `${r.files.length} files`}`,
        detail: `${REVIEW_STATE_WORDS[r.state] || r.state}${r.note ? `. ${r.note}` : ''}${r.answer ? `. Answer: ${r.answer}` : ''}`,
        run: () => _reviewOne(r, s),
      }));
  };
  return _palette('', source, 'Review requests: type to filter');
}

async function _reviewOne(r, s) {
  const buttons = [];
  if (r.for_me && r.state === 'open') {
    buttons.push({ id: 'approve', label: 'Approve', primary: true }, { id: 'changes', label: 'Ask for changes' });
  }
  if (r.mine && r.state === 'open') buttons.push({ id: 'withdraw', label: 'Withdraw' });
  if (r.files.length) buttons.push({ id: 'open', label: r.files.length === 1 ? 'Open the file' : 'Open the files' });
  buttons.push({ id: 'cancel', label: 'Close' });
  const words = [
    r.for_me ? `${r.by} asked you to review this.` : `You asked ${r.reviewer} to review this.`,
    r.note ? `Note: ${r.note}` : '',
    r.state !== 'open' ? `It is ${REVIEW_STATE_WORDS[r.state] || r.state}.${r.answer ? ` ${r.answer}` : ''}` : '',
  ].filter(Boolean).join(' ');
  const answering = r.for_me && r.state === 'open';
  const got = await _dialog({
    title: r.files.length === 1 ? `Review of ${r.files[0]}` : `Review of ${r.files.length} files`,
    text: words,
    fields: answering ? [{ name: 'text', label: 'Your answer (needed to ask for changes)', placeholder: 'What to change, or a word of thanks' }] : [],
    node: _el('p', 'cde-dialog-s', r.files.join(', ')),
    buttons,
  });
  if (!got || got.button === 'cancel') return;
  try {
    if (got.button === 'approve' || got.button === 'changes') {
      await _api(`/api/code/reviews/${encodeURIComponent(r.id)}/answer`, { method: 'POST', body: { verdict: got.button === 'approve' ? 'approve' : 'changes', text: got.values.text } });
      _status(got.button === 'approve' ? `Approved. ${r.by} hears of it in their inbox.` : `Asked ${r.by} for changes.`);
    } else if (got.button === 'withdraw') {
      await _api(`/api/code/reviews/${encodeURIComponent(r.id)}/withdraw`, { method: 'POST' });
      _status('Withdrawn.');
    } else if (got.button === 'open') {
      if (_project !== s.path) await _setProject(s.path);
      for (const f of r.files.slice(0, 10)) await _open(f);
    }
  } catch (e) {
    _status(e.message, 'error');
  }
}

// The welcome lists, switcher and project roots open at the same time.
// Their first request may also provision a new Workstation home. Share the
// in-flight read only, so subsequent opens and permissions still refresh.
let _loadingProjects = null;

function _readProjects() {
  if (_loadingProjects) return _loadingProjects;
  _loadingProjects = _api('/api/code/projects').then((got) => {
    _holders = [got.home, ...(got.roots || [])].filter(Boolean).map((p) => p.replace(/\/+$/, ''));
    _knownProjects = got.projects || [];
    _sharedProjects = Array.isArray(got.shared) ? got.shared : [];   // `B2564`
    return _knownProjects;
  }).finally(() => { _loadingProjects = null; });
  return _loadingProjects;
}

async function _switchProject() {
  if (!_win) return;
  let found = _knownProjects;
  const fresh = _readProjects().catch((e) => { if (!found) _status(e.message, 'error'); return found || []; });
  const source = async (q) => {
    if (!found) found = await fresh;
    const recent = (_settings.recent_projects || []);
    const seen = new Set();
    const all = [];
    for (const p of recent) { if (!seen.has(p)) { seen.add(p); all.push({ name: _base(p), path: p, recent: true }); } }
    for (const p of found) { if (!seen.has(p.path)) { seen.add(p.path); all.push({ name: p.name, path: p.path, recent: false }); } }
    const needle = q.toLowerCase();
    const items = all.filter((p) => !needle || p.name.toLowerCase().includes(needle) || p.path.toLowerCase().includes(needle))
      .map((p) => ({
        label: p.path === _project ? `${p.name} (open)` : p.name,
        detail: p.recent ? `${p.path}, recent` : p.path,
        run: () => (p.path === _project ? null : _setProject(p.path)),
      }));
    items.push({ label: 'Browse for a folder…', detail: 'Any folder in your workstation home', run: () => _pickProject() });
    return items;
  };
  return _palette('', source, 'Switch project: type a name');
}

/* ───────────── what Apollo uses ───────────── */

function _relPath(path) {
  const p = String(path || '');
  if (_project && p.startsWith(`${_project}/`)) return p.slice(_project.length + 1);
  return p.replace(/^\.\//, '');
}

async function _viewFor(path, project) {
  if (project) project = await _realProject(project, path);
  if (!_win) await openCode(project ? { project } : {});
  else if (project && project !== _project) await _setProject(project);
  if (!_project) return null;
  const rel = _relPath(path);
  const doc = await _open(rel);
  if (!doc || doc.kind !== 'text') return null;
  const gi = _groups.findIndex((g) => g.active === rel && g.view);
  return gi >= 0 ? { view: _groups[gi].view, doc, gi } : null;
}

const _frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));

async function _rectOf(view, from, to) {
  await _frame();
  const a = view.coordsAtPos(from, 1);
  const b = view.coordsAtPos(to, -1) || a;
  if (!a) return null;
  const box = view.contentDOM.getBoundingClientRect();
  const multi = b.top > a.top + 2;
  const left = multi ? box.left : a.left;
  const right = multi ? box.right : Math.max(b.right, a.left + 8);
  return { x: Math.round(left), y: Math.round(a.top), width: Math.round(right - left), height: Math.round(Math.max(b.bottom, a.bottom) - a.top) };
}

/** Open a file (path from the project folder, or absolute inside it), optionally at a line. */
export async function open({ path, project, line, col } = {}) {
  const got = await _viewFor(path, project);
  if (!got) return false;
  if (line !== undefined) {
    const at = E.rangesToOffsets(got.view.state.doc, [{ line, col: col || 1, endCol: col || 1 }])[0];
    got.view.dispatch({ selection: { anchor: at.from }, effects: _cm.view.EditorView.scrollIntoView(at.from, { y: 'center' }) });
  }
  got.view.focus();
  return true;
}

/** Bring lines into view and say where on screen they are, for the orb. */
export async function reveal({ path, project, line, col, endLine, endCol } = {}) {
  const got = await _viewFor(path, project);
  if (!got) return null;
  const at = E.rangesToOffsets(got.view.state.doc, [{ line, col, endLine, endCol }])[0];
  if (!at) return null;
  got.view.dispatch({ effects: _cm.view.EditorView.scrollIntoView(at.from, { y: 'center' }) });
  return _rectOf(got.view, at.from, at.to);
}

/**
 * Mark ranges of a file: `ranges` are `{line, col?, endLine?, endCol?}`
 * (1-based) or `{from, to}`. Returns a handle `{id, path, rect}` to clear
 * them with, or null when the file cannot be shown.
 */
export async function highlight({ path, project, ranges, note, id } = {}) {
  const got = await _viewFor(path, project);
  if (!got) return null;
  const mark = String(id || `apollo-${++_marks}`).slice(0, 80);
  const at = E.markRanges(_cm, got.view, { id: mark, ranges, note });
  if (!at) return null;
  // The same marks on the file in the other group, if it is open there.
  for (let i = 0; i < _groups.length; i += 1) {
    if (i === got.gi || !got.doc.ed[i]) continue;
    const eff = E.markField(_cm).add.of({ id: mark, note: note ? String(note).slice(0, 300) : '', ranges: at });
    const g = _groups[i];
    if (g.active === got.doc.path && g.view) g.view.dispatch({ effects: eff });
    else got.doc.ed[i].state = got.doc.ed[i].state.update({ effects: eff }).state;
  }
  return { id: mark, path: got.doc.path, rect: await _rectOf(got.view, at[0].from, at[at.length - 1].to) };
}

/** Take marks off: one by id (or handle), or every one with no argument. */
export function clearMarks(which = null) {
  if (!_cm) return;
  const id = which && typeof which === 'object' ? which.id : which;
  const eff = E.markField(_cm).clear.of(id || null);
  for (const doc of _docs.values()) {
    if (doc.kind !== 'text') continue;
    for (let i = 0; i < _groups.length; i += 1) {
      const e = doc.ed[i];
      if (!e) continue;
      const g = _groups[i];
      if (g.active === doc.path && g.view) g.view.dispatch({ effects: eff });
      else e.state = e.state.update({ effects: eff }).state;
    }
  }
}

/** Where the window stands: the project, the open files, the file in front. */
export function state() {
  const g = _groups[_focus];
  return {
    open: !!_win,
    project: _project,
    files: [...new Set(_groups.flatMap((x) => x.paths))].filter((p) => !_pseudo(p)),
    active: g ? g.active : '',
    unsaved: [..._docs.values()].filter(_dirty).map((d) => d.path),
  };
}

/**
 * `code-ide` P11 (`B2331`). Open a project in the Code window and, with
 * `goal`, bind that Apollo goal of the person's to it, so its leads and
 * teammates work there and each change they make is a checkpoint the window
 * reviews and undoes. What Apollo's "work on this in Code" calls. Answers
 * `{ project, goal }` (goal null when none was bound), or null when the
 * window could not open the project.
 */
export async function project({ name, path, goal } = {}) {
  const where = String(path || name || '');
  const ok = await openCode(where ? { project: where } : {});
  if (!ok || !_project || (where && _project !== where)) return null;
  let bound = null;
  if (goal) {
    try {
      bound = await _api('/api/code/goals/bind', { method: 'POST', body: { goal: String(goal), project: _project } });
      _status(`“${bound.title}” now works in this project.`, 'ok');
      if (_presence) _presence.refresh();
    } catch (e) {
      _status(e.message, 'error');
    }
  }
  return { project: _project, goal: bound ? bound.goal : null };
}

/**
 * Follow the agent in this window (Watch) for now, without changing the
 * person's saved choice: what the Apollo page asks when a goal that writes
 * code starts in a project, so each file opens as the agent writes it.
 */
export function watch() {
  if (!_follow) return false;
  if (_follow.mode() === 'watch') _follow.resume();
  else _follow.setMode('watch');
  return true;
}

window.pantheonCode = Object.freeze({ open, reveal, highlight, clear: clearMarks, state, project, watch, openWindow: openCode, revealInTree });

export default { openCode, closeCode, isCodeOpen, open, reveal, highlight, clearMarks, state, project, watch, windowNode, placed, revealInTree, MODAL_ID };
