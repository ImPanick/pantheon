// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/ui_visibility.js
//
// Per-item visibility for the sidebar and collapsed icon rail. Drives the
// Settings → Appearance ("Customize UI") checkboxes, persisted in localStorage
// under `pantheon-ui-visibility` (loaded/saved by app.js).
//
// Each key maps to the CSS selector(s) it controls. Tool/section selectors pair
// the full-sidebar element with its #rail-* launcher so a tab hidden in the
// full view also hides when the sidebar is minimized to the icon rail (id
// mapping mirrors _railToolMap in app.js; #tool-library-btn ↔ #rail-archive).
//
// `P23-03` (C-VIS) adds the one table every door reads — `TOOL_VISIBILITY` —
// and the one applier, below `resolveVisibility`.

// Selector map: UI customization key → CSS selector(s) for its target(s).
export const UI_VIS_MAP = {
  'sidebar-brand':       '.sidebar-brand-title',
  'sidebar-new-chat':    '#sidebar-new-chat-btn',
  'sidebar-search':      '#sidebar-search-btn',
  'sessions-section':   '#sessions-section',
  'email-section':       '#email-section, #rail-email',
  'tools-section':       '#tools-section',
  // Per-tool entries pair the sidebar button with its rail launcher.
  'tool-agents':         '#tool-agents-btn, #rail-agents',         // P24-12
  'tool-assistant':      '#tool-assistant-btn, #rail-assistant',   // B1044
  'tool-boards':         '#boards-section, #rail-boards',          // B2465
  'tool-calendar':       '#tool-calendar-btn, #rail-calendar',
  'tool-code':           '#tool-code-btn, #rail-code',             // code-ide P12
  'tool-network':        '#tool-network-btn, #rail-network',       // B2724
  'tool-compare':        '#tool-compare-btn, #rail-compare',
  'tool-cookbook':       '#tool-cookbook-btn, #rail-cookbook',
  'tool-research':       '#tool-research-btn, #rail-research',
  'tool-gallery':        '#tool-gallery-btn, #rail-gallery',
  'tool-library':        '#tool-library-btn, #rail-archive',
  'tool-memory':         '#tool-memory-btn, #rail-memory',
  'tool-notes':          '#tool-notes-btn, #rail-notes',
  'tool-tasks':          '#tool-tasks-btn, #rail-tasks',
  'tool-theme':          '#tool-theme-btn, #rail-theme',
  'tool-workbench':      '#tool-workbench-btn, #rail-workbench',   // P22-02
  'user-bar':            '#user-bar-profile',
  'sidebar-settings-btn':'#user-bar-settings',
  'chat-meta':           '.chat-meta-overlay',
  'welcome-text':        '.welcome-name, .welcome-sub, #welcome-tip, .welcome-scenery',
  'incognito-btn':       '.incognito-btn',
  'web-toggle-btn':      '#web-toggle-btn',
  'doc-toggle-btn':      '#overflow-doc-btn',
  'rag-toggle-btn':      '#overflow-rag-btn',
  'bash-toggle-btn':     '#bash-toggle-btn',
  'overflow-plus-btn':   '.overflow-wrapper',
  'mode-toggle':         '.mode-toggle',
  'preset-mini-btn':     '#overflow-preset-btn',
  'attach-btn':          '#overflow-attach-btn',
  'rail-new-chat':       '#rail-new-session',
};

// Keys hidden by default on first run (no localStorage yet).
export const UI_VIS_DEFAULT_OFF = new Set(['rag-toggle-btn', 'text-emojis', 'line-emojis', 'chat-fullwidth']);

/**
 * Resolve every UI_VIS_MAP selector to visible (true) or hidden (false) for the
 * given saved state. Pure: no DOM, no localStorage — app.js applies the result.
 *
 * A key is visible when its stored value is not `false`, defaulting to on
 * unless it is in UI_VIS_DEFAULT_OFF. Per-tool entries also require the Tools
 * section to be on: hiding Tools hides every tool, mirroring the full sidebar
 * where the #tools-section container already hides them (the rail has no
 * container, so this rule keeps it in sync).
 *
 * @param {Record<string, boolean>} state
 * @returns {Record<string, boolean>} selector → visible
 */
export const resolveVisibility = (state = {}) => {
  const toolsOn = state['tools-section'] !== false;
  const out = {};
  for (const [key, selector] of Object.entries(UI_VIS_MAP)) {
    let visible = key in state ? state[key] !== false : !UI_VIS_DEFAULT_OFF.has(key);
    if (!toolsOn && key.startsWith('tool-')) visible = false;
    out[selector] = visible;
  }
  return out;
};

/* ═══════════════════════════════════════════════════════════════════════════
   `P23-03` — ONE VISIBILITY TABLE FOR THE TOOLS (contract C-VIS).

   The owner's rule: a tool switched off disappears from Tools on the main
   screen and from every other door, and comes back when switched on. Before
   this there were five switch sets, two appliers with different selector sets
   (`init.js`, `app.js`), a four-key feature map, and no door that obeyed all
   of them (audit: SET-M-1…5, SET-M-9, SET-M-15 — a privilege hid the sidebar
   row and left the rail; `/gallery` typed or linked opened a Gallery its admin
   had switched off; the Web chip came back on every mode change).

   THREE COLUMNS, AND SEMANTICS. A tool is shown when
       everyone   — Settings → Agent Tools → *Switched on for everyone* (admin)
     ∧ this person — Settings → Users → *Can use* (admin), and admin-only tools
     ∧ this browser — Settings → Appearance → *Show in this browser* (anyone)
   are all on. An admin's off outranks a browser's on: the browser column can
   only take a tool away. Unknown (before `/api/auth/features` or
   `/api/auth/status` answer) is on, the rule `src/feature_gate.py` follows —
   the server refuses whatever the page offers too early.

   EVERY DOOR. Hidden is hidden at the sidebar row and its rail twin (the
   applier), the Ctrl+K rows (`search-chat.js` reads `toolKeyFor({window})`),
   the slash catalogue and dispatcher (`slashAutocomplete.js`,
   `slashCommands.js`), the URL (`guardRouteOpener`), the `open_*` shortcuts
   and every other button a module presses programmatically (one capture-phase
   click guard, `installToolDoorGuard`), and the cross-window doors
   (`openSkillsWindow`, `openWorkbench`, both `openLibrary`s call
   `window.pantheonToolDoor`). A door refused says why, in the sentence the
   server would have said (`toolRefusal`).
   ═══════════════════════════════════════════════════════════════════════════ */

function _tool(def) {
  return Object.freeze({
    label: '',
    // Door elements: the sidebar row and the rail twin (and Email's section).
    doors: [],
    // Composer controls the tool owns — hidden and shown with it.
    composer: [],
    // Indicators other code shows and hides by state (`display:none` in the
    // markup until something turns them on). Hidden when the tool is off;
    // never re-shown by the applier — their owner shows them when they apply.
    quiet: [],
    windows: [],
    slash: [],
    routes: [],
    shortcut: null,
    feature: null,
    privilege: null,
    adminOnly: false,
    ui: null,
    // A composer control rather than a Tools entry: hidden with its switches,
    // but no door of its own to guard.
    chip: false,
    // What "Off hides …" names when it is not the whole tool (the Library's
    // switches take its documents, `B1194`). `null`: the label.
    hides: null,
    // What a tool's switches leave standing in its window, and the way to it:
    // `{ tabs, label, where, say, door, open }` — the window's tabs that still
    // open, the name of what stays, where it lives, the line that says so, the
    // label of the button that goes there, and the function that does.
    // `null`: nothing.
    keeps: null,
    ...def,
  });
}

// `B1194`. Where the chat archive's own door is, by the labels a person reads:
// the Chats section's *manage* button (`#chats-library-btn`).
const _ARCHIVE_WHERE = 'Chats → manage';

/**
 * The table. One row per Tools entry (the audit's § 3 rows, lower-case keys),
 * then the composer chips. `feature` is a key of `DEFAULT_FEATURES`
 * (`src/settings.py`), `privilege` a key of `DEFAULT_PRIVILEGES`
 * (`core/auth.py`) or a function of the state for the one that is not a plain
 * key, `ui` a key of `UI_VIS_MAP` above.
 */
export const TOOL_VISIBILITY = Object.freeze({
  // `B1191` (`D-2026-10-26-01` §5): the eight entries below with a
  // `privilege:` got their person's switch; `src/tool_privileges.py` refuses
  // their routes and holds their background work while it is off.
  // `B1488`: and each a switch for everyone (`feature:`, `TOOL_FEATURES` there),
  // the column `toolOff` reads first.
  assistant: _tool({
    label: 'Apollo', doors: ['tool-assistant-btn', 'rail-assistant'],
    feature: 'assistant', privilege: 'can_use_assistant', ui: 'tool-assistant',
  }),
  // Pantheon Boards (`B2465`): inside Apollo first, so behind Apollo's own
  // switch and privilege (`routes/board_routes.py` gates the same way).
  boards: _tool({
    label: 'Boards', doors: ['boards-section', 'rail-boards'],
    feature: 'assistant', privilege: 'can_use_assistant', ui: 'tool-boards',
  }),
  brain: _tool({
    label: 'Brain', doors: ['tool-memory-btn', 'rail-memory'],
    windows: ['memory-modal', 'skills-modal'],
    slash: ['brain', 'memories', 'memory', 'skills', 'reload-skills', 'forget', 'tour-brain'],
    routes: ['/memory', '/brain', '/skills'], shortcut: 'open_memory',
    feature: 'memory', privilege: 'can_manage_memory', ui: 'tool-memory',
  }),
  calendar: _tool({
    label: 'Calendar', doors: ['tool-calendar-btn', 'rail-calendar'],
    windows: ['calendar-modal'], slash: ['event'], routes: ['/calendar'],
    shortcut: 'open_calendar', feature: 'calendar', privilege: 'can_use_calendar', ui: 'tool-calendar',
  }),
  compare: _tool({
    label: 'Compare', doors: ['tool-compare-btn', 'rail-compare'],
    windows: ['compare-model-overlay'], slash: ['compare', 'tour-compare'],
    routes: ['/compare'], shortcut: 'open_compare', feature: 'compare', privilege: 'can_use_compare',
    ui: 'tool-compare',
  }),
  research: _tool({
    label: 'Deep Research', doors: ['tool-research-btn', 'rail-research'],
    quiet: ['research-toggle-btn'],
    windows: ['research-overlay'], slash: ['research', 'tour-research'],
    routes: ['/research'], shortcut: 'open_research',
    feature: 'deep_research', privilege: 'can_use_research', ui: 'tool-research',
  }),
  // `SET-M-9`. Every Forge route is `require_admin` (`routes/cookbook_routes.py`),
  // so for anyone else it is a window of 403s with a Retry that cannot work.
  forge: _tool({
    label: 'Forge', doors: ['tool-cookbook-btn', 'rail-cookbook'],
    windows: ['cookbook-modal'], slash: ['forge', 'cookbook', 'cook', 'tour-forge'],
    routes: ['/cookbook', '/forge'], shortcut: 'open_cookbook',
    adminOnly: true, ui: 'tool-cookbook',
  }),
  // `B1195`, `D-2026-10-26-01` §6. The person's switch for Gallery is *Image
  // generation* (`can_generate_images`), and it takes the AI image tools —
  // upscale, inpaint, style transfer and the rest, each refused by its route —
  // never the window: a person's own images stay theirs to see. So Gallery has
  // no person column here; the everyone switch (`gallery`) still hides it.
  gallery: _tool({
    label: 'Gallery', doors: ['tool-gallery-btn', 'rail-gallery'],
    windows: ['gallery-modal'], slash: ['gallery', 'photos', 'tour-gallery'],
    routes: ['/gallery'], shortcut: 'open_gallery',
    feature: 'gallery', ui: 'tool-gallery',
  }),
  // `B1194` — `D-2026-10-07-02` §3, the owner: *"Hiding library should guide
  // archives."* The three switches here (*Document Editor* for everyone,
  // *Document editor* for one person, *Library* in this browser) take the
  // documents and the editor away, never the chat archive. Measured on
  // `fcd559e`: the archive lives in the Library window's tabs and the sidebar's
  // *manage* door is `openLibrary` too, so every one of them took archived
  // chats with it. Now the window's Chats, Research and Archive tabs open
  // whatever these switches say (the window draws without its Documents tab);
  // `/library` and the Library's other doors refuse with the guide line and an
  // *Open archive* button. Research stays because it is not document-bound:
  // its routes answer to Deep Research's switch (`require_feature
  // ("deep_research")`), not to `document_editor`.
  library: _tool({
    label: 'Library', doors: ['tool-library-btn', 'rail-archive'],
    windows: ['doclib-modal'], slash: ['library', 'tour-library'],
    routes: ['/library'], shortcut: 'open_library',
    feature: 'document_editor', privilege: 'can_use_documents', ui: 'tool-library',
    hides: 'documents',
    keeps: Object.freeze({
      tabs: Object.freeze(['chats', 'archive', 'research']),
      label: 'Archived chats',
      where: _ARCHIVE_WHERE,
      say: `Archived chats are under ${_ARCHIVE_WHERE}.`,
      door: 'Open archive',
      open: () => {
        const s = typeof window !== 'undefined' ? window.sessionModule : null;
        if (s && typeof s.openLibrary === 'function') s.openLibrary('archive');
      },
    }),
  }),
  notes: _tool({
    label: 'Notes', doors: ['tool-notes-btn', 'rail-notes'],
    windows: ['notes-panel', 'notes-pane'], slash: ['notes', 'note', 'todo'],
    routes: ['/notes'], shortcut: 'open_notes', feature: 'notes', privilege: 'can_use_notes', ui: 'tool-notes',
  }),
  tasks: _tool({
    label: 'Tasks', doors: ['tool-tasks-btn', 'rail-tasks'],
    windows: ['tasks-modal'], slash: ['tasks', 'tour-task-1', 'tour-task-2'],
    routes: ['/tasks'], shortcut: 'open_tasks', feature: 'tasks', privilege: 'can_use_tasks', ui: 'tool-tasks',
  }),
  theme: _tool({
    label: 'Theme', doors: ['tool-theme-btn', 'rail-theme'],
    windows: ['theme-modal'], slash: ['tour-theme'], routes: ['/theme'],
    shortcut: 'open_theme', feature: 'theme', privilege: 'can_use_theme', ui: 'tool-theme',
  }),
  // `P24-12`. The Agents hall. Everyone may hire any agent
  // (`D-2026-10-22-01` §2), so no feature, privilege or admin column: what a
  // hire's runs may call is each person's own privileges, asked per tool.
  agents: _tool({
    label: 'Agents', doors: ['tool-agents-btn', 'rail-agents'],
    windows: ['agents-modal'], routes: ['/agents'], ui: 'tool-agents',
  }),
  // `code-ide` P12 (`B2332`). Code as its own page (`codePage.js`). No switch
  // of its own: its routes answer only a person with a workstation
  // (`routes/code_routes.py:_place`), and the window says why when not.
  code: _tool({
    label: 'Code', doors: ['tool-code-btn', 'rail-code'],
    windows: ['code-ide-modal'], ui: 'tool-code',
  }),
  // `B2724`. Network, a page (`networkPage.js`). No switch of its own: the map
  // is the person's, as Settings → My infrastructure is, and what Apollo may do
  // with it is asked at each host, login and approval.
  network: _tool({
    label: 'Network', doors: ['tool-network-btn', 'rail-network'], ui: 'tool-network',
  }),
  workbench: _tool({
    label: 'Workbench', doors: ['tool-workbench-btn', 'rail-workbench'],
    windows: ['workbench-modal'], routes: ['/workbench'], feature: 'workbench', privilege: 'can_use_workbench',
    ui: 'tool-workbench',
  }),
  email: _tool({
    label: 'Email', doors: ['email-section', 'rail-email'],
    windows: ['email-lib-modal'], slash: ['email'], routes: ['/email'],
    feature: 'email', privilege: 'can_use_email', ui: 'email-section',
  }),
  // ── Composer chips ──
  web: _tool({
    label: 'Web search', chip: true, composer: ['web-toggle-btn'],
    feature: 'web_search', ui: 'web-toggle-btn',
  }),
  rag: _tool({
    label: 'RAG', chip: true, composer: ['overflow-rag-btn'], quiet: ['rag-indicator-btn'],
    feature: 'rag', ui: 'rag-toggle-btn',
  }),
  doc: _tool({
    label: 'Document editor', chip: true, composer: ['overflow-doc-btn'],
    quiet: ['doc-indicator-btn', 'rail-documents'],
    feature: 'document_editor', privilege: 'can_use_documents', ui: 'doc-toggle-btn',
  }),
  // `B966`: the Shell switch follows where this person's shell runs
  // (`/api/auth/status` → `shell`), and only falls back to `can_use_bash`.
  shell: _tool({
    label: 'Shell', chip: true, composer: ['bash-toggle-btn'], ui: 'bash-toggle-btn',
    privilege: (s) => {
      if (s.shell) return s.shell !== 'none';
      if (!s.privileges) return null;
      return !!s.privileges.can_use_bash;
    },
  }),
  agent: _tool({
    label: 'Agent mode', chip: true, composer: ['mode-agent-btn'], privilege: 'can_use_agent',
  }),
});

// Indicators are never re-shown by the applier (see `quiet` above).
const _quietIds = new Set(Object.values(TOOL_VISIBILITY).flatMap((d) => d.quiet));

// ── state ──────────────────────────────────────────────────────────────────

const _state = { features: null, privileges: null, isAdmin: null, shell: null, ui: null };
const _known = { features: false, auth: false };
// The one set every pass respects: element ids the table hides right now.
const _hidden = new Set();
const _hooks = [];
let _readyResolve = null;
const _ready = new Promise((resolve) => { _readyResolve = resolve; });

function _uiOn(def, ui) {
  if (!def.ui || !ui) return true;
  const key = def.ui;
  let on = key in ui ? ui[key] !== false : !UI_VIS_DEFAULT_OFF.has(key);
  if (key.startsWith('tool-') && ui['tools-section'] === false) on = false;
  return on;
}

function _personOn(def, s) {
  if (!def.privilege) return true;
  if (typeof def.privilege === 'function') return def.privilege(s) !== false;
  if (!s.privileges) return true;
  return s.privileges[def.privilege] !== false;
}

/**
 * Which column took `key` away, or `null` when it is shown. One of
 * `'everyone'` · `'admin'` · `'person'` · `'browser'` — in that order, so the
 * reason a person is told is the one they cannot undo themselves first.
 */
export function toolOff(key, state = _state) {
  const def = TOOL_VISIBILITY[key];
  if (!def) return null;
  const s = state || {};
  if (def.feature && s.features && s.features[def.feature] === false) return 'everyone';
  if (def.adminOnly && s.isAdmin === false) return 'admin';
  if (!_personOn(def, s)) return 'person';
  if (!_uiOn(def, s.ui)) return 'browser';
  return null;
}

/** Is the tool shown? Every door asks this. */
export function toolShown(key) {
  return toolOff(key) === null;
}

/**
 * What a door says when it is refused — the server's sentence for the column
 * that took the tool away (`src/feature_gate.py` speaks the *everyone* one;
 * `test_one_visibility_table_for_the_tools.py` pins the two to one wording).
 */
export function toolRefusal(key, state = _state) {
  const def = TOOL_VISIBILITY[key];
  const off = toolOff(key, state);
  if (!def || !off) return '';
  const name = def.label;
  let said;
  if (off === 'everyone') said = featureOffSentence(name);
  else if (off === 'admin') said = `${name} is for admins.`;
  else if (off === 'person') said = `${name} is switched off for your account. An admin can turn it back on in Settings → Users.`;
  else said = `${name} is hidden in this browser. Turn it back on in Settings → Appearance.`;
  // `B1194`: a tool whose switches leave something standing says where it is.
  return def.keeps ? `${said} ${def.keeps.say}` : said;
}

/** `B1194`. What a tool's switches leave standing (`keeps` in the table), or
 *  `null`. The refused door's toast carries its `door` button. */
export function toolGuide(key) {
  const def = TOOL_VISIBILITY[key];
  return (def && def.keeps) || null;
}

/** `B1194`. Does the tool's window still open on `tab` with the tool switched
 *  off? The Library's Chats, Research and Archive tabs do. */
export function toolKeeps(key, tab) {
  const g = toolGuide(key);
  return !!(g && tab && g.tabs.includes(String(tab).toLowerCase()));
}

/** The *everyone* sentence, as `src/feature_gate.py:require_feature` words it. */
export function featureOffSentence(label) {
  return `${label} is switched off for everyone. An admin can turn it back on in Settings → Agent Tools.`;
}

/** The Tools entries (and chips) a switch hides — for the "Off hides …" lines.
 *  `hides` is what the switch takes (the label, unless the table says less);
 *  `keeps` the line saying what it leaves and where (`B1194`), or `''`. */
export function toolsHiddenBy({ feature = null, privilege = null, ui = null } = {}) {
  return Object.entries(TOOL_VISIBILITY)
    .filter(([, def]) => (feature && def.feature === feature)
      || (privilege && def.privilege === privilege)
      || (ui && def.ui === ui))
    .map(([key, def]) => ({ key, label: def.label, chip: def.chip,
      hides: def.hides || def.label, keeps: def.keeps ? def.keeps.say : '' }));
}

/**
 * The "Off hides …" line for one switch — `{ feature }`, `{ privilege }` or
 * `{ ui }` — read from the table, so a row cannot claim something the applier
 * does not do (`SET-U-1`), and it says what the switch leaves standing
 * (`B1194`: "Off hides documents and the Document editor button. Archived
 * chats are under Chats → manage."). `''` when it hides nothing.
 */
export function hidesLine(which) {
  const hit = toolsHiddenBy(which);
  if (!hit.length) return '';
  const tools = hit.filter((t) => !t.chip).map((t) => t.hides);
  const chips = hit.filter((t) => t.chip).map((t) => `the ${t.label} button`);
  const names = [...tools, ...chips];
  const list = names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : names[0];
  const kept = [...new Set(hit.map((t) => t.keeps).filter(Boolean))];
  return [`Off hides ${list}.`, ...kept].join(' ');
}

/** The tool a door belongs to, by any of its names, or `null`. */
export function toolKeyFor(spec) {
  if (!spec) return null;
  if (typeof spec === 'string') return TOOL_VISIBILITY[spec] ? spec : null;
  for (const [key, def] of Object.entries(TOOL_VISIBILITY)) {
    if (spec.slash && def.slash.includes(String(spec.slash).toLowerCase())) return key;
    if (spec.window && def.windows.includes(spec.window)) return key;
    if (spec.shortcut && def.shortcut === spec.shortcut) return key;
    if (spec.element && !def.chip && def.doors.includes(spec.element)) return key;
    if (spec.route) {
      const path = String(spec.route).replace(/\/+$/, '') || '/';
      if (def.routes.some((r) => path === r || path.startsWith(r + '/'))) return key;
    }
  }
  return null;
}

/**
 * The door check. `spec` is a tool key, a list of them, or a lookup
 * (`{slash}`, `{route}`, `{window}`, `{shortcut}`, `{element}`). A door that
 * belongs to no tool is open. Refused, it says the sentence through `say`
 * (a toast by default) and answers `false`.
 *
 * `tab` is the tab of the tool's window the door opens. A tab the tool's
 * switches leave standing (`toolKeeps`) is open — `B1194`: the Library's
 * Chats, Research and Archive tabs, the chat archive's way in.
 */
export function toolDoor(spec, { say, tab } = {}) {
  const keys = Array.isArray(spec) ? spec.map(toolKeyFor) : [toolKeyFor(spec)];
  for (const key of keys) {
    if (!key || toolShown(key) || toolKeeps(key, tab)) continue;
    _say(toolRefusal(key), say, key);
    return false;
  }
  return true;
}

function _say(sentence, say, key = null) {
  if (!sentence) return;
  try {
    if (typeof say === 'function') { say(sentence); return; }
    const ui = typeof window !== 'undefined' ? window.uiModule : null;
    if (!ui || typeof ui.showToast !== 'function') return;
    // `B1194`: the line that says where the archive is comes with its door.
    const g = key ? toolGuide(key) : null;
    if (g) ui.showToast(sentence, { duration: 8000, action: g.door, onAction: g.open });
    else ui.showToast(sentence, 5000);
  } catch (_) { /* a refusal that cannot be said is still a refusal */ }
}

/** Resolves once the features and the person's status have both been applied
 *  (or after `ms`, on whatever is known — unknown is on). */
export function whenToolVisibilityReady(ms = 4000) {
  if (_known.features && _known.auth) return Promise.resolve();
  return Promise.race([_ready, new Promise((r) => setTimeout(r, ms))]);
}

let _statusAsked = false;
// `B1525`. The status has answered, or could not be had: either way a wait for
// it is over. Its own promise, not `_ready` — that one also waits for the
// features, which this question does not need.
let _statusSettled = false;
let _settleStatus = null;
const _statusDone = new Promise((resolve) => { _settleStatus = resolve; });
function _statusArrived() {
  _statusSettled = true;
  if (_settleStatus) { _settleStatus(); _settleStatus = null; }
}

/** `B1192`. `app.js` says it has asked for the person's status, so a check that
 *  needs the answer waits for it rather than guessing ahead of it. */
export function noteStatusAsked() { _statusAsked = true; }

/** `B1525`. `app.js` says the status could not be had: nothing waits on it
 *  any longer, and unknown asks. */
export function noteStatusFailed() { _statusArrived(); }

/** `B1192`. Whether to ask for something only an admin may have: while the
 *  status the page has asked for is on its way, wait for it, then answer
 *  `false` only for a viewer the server called a non-admin. Unknown asks, as
 *  `SET-M-8`'s gate does, so a status that fails never hides an admin's own
 *  lists. A request the page knows will be refused is a request it should not
 *  send.
 *
 *  `B1525`: the wait is for the status alone, and long enough for a slow one
 *  (`core/database.py` records `GET /api/auth/status` measured at 4,773 ms): at
 *  four seconds, a guest whose status took longer was asked for all of it. A
 *  status that errors ends the wait at once (`noteStatusFailed`); `ms` only
 *  bounds one that never answers. */
export async function viewerMayAdminister(ms = 20000) {
  if (_statusAsked && !_known.auth && !_statusSettled) {
    await Promise.race([_statusDone, new Promise((r) => setTimeout(r, ms))]);
  }
  return _state.isAdmin !== false;
}

/** `B1563`. Whether the person signed in runs this instance: an admin, or a
 *  person an admin let run it (`B683`) — the status's `privileges` resolve
 *  `can_run_instance` to `true`. That map is `AuthManager.get_privileges`,
 *  which resolves user → role → registry by `resolve_privilege`, the rule
 *  `core.middleware.require_operator` reads, so the page offers the operator's
 *  Settings to exactly the people that gate lets through. Unknown is no, as
 *  `viewerIsAdmin` answers it. */
export function viewerRunsInstance() {
  if (viewerIsAdmin()) return true;
  const p = _state.privileges;
  return !!(p && p.can_run_instance === true);
}

/** `B1563`. `viewerMayAdminister`'s question for the operator's loaders: wait
 *  for the status the page has asked for, then answer `false` only for a
 *  viewer the server called a non-admin who does not run the instance. */
export async function viewerMayRunInstance(ms = 20000) {
  if (await viewerMayAdminister(ms)) return true;
  return viewerRunsInstance();
}

// `B1542`. The columns the server enforces too: the switch for everyone
// (`require_feature`), Forge's admin rule, and the person's switch
// (`tool_privilege`). The browser's Appearance switch hides doors and refuses
// nothing, so a tool hidden only there still answers.
const _SERVER_REFUSES = new Set(['everyone', 'admin', 'person']);
let _settleFeatures = null;
const _featuresDone = new Promise((resolve) => { _settleFeatures = resolve; });

/** `B1542`. Whether a page's own background ask of a tool's routes — a poll, a
 *  prewarm, a badge — should go out. `false` when a column the server enforces
 *  has the tool off, since every such ask is a 403: `emailInbox.js` asked
 *  `/api/email/unread-state` every 60 s with Email switched off, and the
 *  Notes and Assistant loads likewise. A door a person presses keeps asking
 *  `toolDoor` and saying why; this is for the asks nobody pressed.
 *
 *  Waits (up to `ms`) for the switches, and for the person's status when the
 *  page has asked for it — a background ask is not in a hurry, and one sent
 *  ahead of the answer is the 403 this is here to stop. A status that failed
 *  ends the wait (`noteStatusFailed`), and unknown asks. */
export async function toolPollMayAsk(key, ms = 20000) {
  const waits = [];
  if (!_known.features) waits.push(_featuresDone);
  if (_statusAsked && !_known.auth && !_statusSettled) waits.push(_statusDone);
  if (waits.length) {
    let timer = null;
    await Promise.race([Promise.all(waits), new Promise((r) => { timer = setTimeout(r, ms); })]);
    clearTimeout(timer);
  }
  return !_SERVER_REFUSES.has(toolOff(key));
}

/**
 * The URL door. Wraps a deep-link opener so a path that names a hidden tool
 * says why instead of opening it — after the switches are known, because a
 * link is followed at load, before `/api/auth/features` has answered.
 */
export function guardRouteOpener(path, opener, { say } = {}) {
  if (typeof opener !== 'function') return opener;
  const key = toolKeyFor({ route: path });
  if (!key) return opener;
  // `/library/archive`: the window's tab is the path's second part (`P23-01`'s
  // URLs), and a tab the switches leave standing opens (`B1194`).
  const tab = String(path || '').split(/[?#]/)[0].split('/').filter(Boolean)[1] || null;
  return async (...args) => {
    await whenToolVisibilityReady();
    if (!toolDoor(key, { say, tab })) return undefined;
    return opener(...args);
  };
}

/** Called after every apply with `{ hidden, restored, state }`. */
export function onToolVisibilityApplied(fn) {
  if (typeof fn === 'function') _hooks.push(fn);
}

function _ids(def) {
  return [...def.doors, ...def.composer];
}

/**
 * The applier. `patch` updates what is known — `features`
 * (`/api/auth/features`), `privileges` / `isAdmin` / `shell`
 * (`/api/auth/status`), `ui` (Appearance, this browser) — and the whole table
 * is applied again: every element of a hidden tool gets `display:none` and is
 * recorded; an element this applier hid before and no longer hides gets its
 * `display` back. Live: the admin's switch, a person's Appearance switch, and
 * the load path all come here (`SET-M-12`).
 */
export function applyToolVisibility(patch = {}, doc = (typeof document !== 'undefined' ? document : null)) {
  const p = patch || {};
  if ('features' in p) {
    _state.features = p.features || null; _known.features = true;
    if (_settleFeatures) { _settleFeatures(); _settleFeatures = null; }   // `B1542`
  }
  if ('privileges' in p) _state.privileges = p.privileges || null;
  if ('isAdmin' in p) _state.isAdmin = p.isAdmin === null || p.isAdmin === undefined ? null : !!p.isAdmin;
  if ('shell' in p) _state.shell = p.shell || null;
  if (p.auth) { _known.auth = true; _statusArrived(); }
  if ('ui' in p) _state.ui = p.ui || {};
  if (_known.features && _known.auth && _readyResolve) { _readyResolve(); _readyResolve = null; }

  const next = new Set();
  for (const [key, def] of Object.entries(TOOL_VISIBILITY)) {
    if (toolShown(key)) continue;
    _ids(def).forEach((id) => next.add(id));
    def.quiet.forEach((id) => next.add(id));
  }
  const restored = [];
  if (doc) {
    for (const id of _hidden) {
      if (next.has(id) || _quietIds.has(id)) continue;
      const e = doc.getElementById(id);
      if (e && e.style && e.style.display === 'none') { e.style.display = ''; restored.push(id); }
    }
  }
  _hidden.clear();
  next.forEach((id) => _hidden.add(id));
  if (doc) {
    for (const id of _hidden) {
      const e = doc.getElementById(id);
      if (e && e.style) e.style.display = 'none';
    }
  }
  for (const fn of _hooks) {
    try { fn({ hidden: _hidden, restored, state: _state }); } catch (_) { /* one hook does not stop the next */ }
  }
  return _hidden;
}

/** The person's column, as `/api/auth/status` answers it — what `app.js`
 *  hands `applyToolVisibility` once the status arrives.
 *
 *  `B1543`. This passed `isAdmin: d.authenticated ? !!d.is_admin : null`, so a
 *  status naming nobody — a session that lapsed before the page asked — read
 *  as auth-off's *unknown*, and unknown is on: the page went on asking for
 *  admin lists and got 401s. There is no auth-off install (`D-2026-10-07-02`
 *  §2), so a status that answered is an answer: nobody signed in is not an
 *  admin. `null` stays what it means — the status has not answered yet. */
export function statusVisibility(d) {
  const s = d || {};
  return {
    privileges: s.privileges || null,
    isAdmin: !!s.is_admin,
    shell: s.shell || null,
    auth: true,
  };
}

/** May the person signed in see the admin's Settings? The status's answer
 *  when someone is signed in; otherwise only a page whose status said
 *  `is_admin` (`window._isAdmin === true`). Not answered yet: not shown, until
 *  it says.
 *
 *  `B1523`. The fallback answered `window._isAdmin !== undefined`, so a status
 *  that said `false` (nobody signed in — a session that lapsed before the page
 *  asked) read as an admin. That was auth-off mode's rule — its one operator
 *  was let in by `require_admin` — and there is no auth-off install any more
 *  (`D-2026-10-07-02` §2, `core/middleware.py:require_admin`): a viewer the
 *  server called a non-admin is one. `B1271` reached the same line from the
 *  anonymous branches' side. */
export function viewerIsAdmin() {
  if (_state.isAdmin !== null) return _state.isAdmin;
  const said = typeof window !== 'undefined' ? window._isAdmin : undefined;
  return said === true;
}

/** A read-only view of what is known, for the Settings rows that explain a
 *  switch they cannot undo. */
export function toolVisibilityState() {
  return { ..._state };
}

/** Every door a person can press is a button the applier hides; a module that
 *  presses one programmatically (`el.click()` — the `open_*` shortcuts, the
 *  rail delegating to the sidebar, a deep link, `/open`) is refused here, in
 *  the capture phase on `window`, before any handler of the button runs. */
export function installToolDoorGuard(win = (typeof window !== 'undefined' ? window : null)) {
  if (!win || win.__pantheonToolDoorGuard) return;
  win.__pantheonToolDoorGuard = true;
  const doorOf = new Map();
  for (const [key, def] of Object.entries(TOOL_VISIBILITY)) {
    if (def.chip) continue;
    def.doors.forEach((id) => doorOf.set(id, key));
  }
  win.addEventListener('click', (e) => {
    let node = e.target;
    for (let hops = 0; node && hops < 8; hops += 1, node = node.parentNode) {
      const key = node.id ? doorOf.get(node.id) : null;
      if (!key) continue;
      if (toolShown(key)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      _say(toolRefusal(key), null, key);
      return;
    }
  }, true);
}

if (typeof window !== 'undefined') {
  window.__pantheonFeatureHiddenIds = _hidden;
  // `SET-M-12`: the admin's own page applies a feature switch at once; others
  // see it after their next reload.
  window.applyFeatureFlags = (features) => applyToolVisibility(features ? { features } : {});
  // The cross-window doors in other modules call these (one line each).
  window.pantheonToolDoor = toolDoor;
  window.pantheonToolShown = toolShown;
}
