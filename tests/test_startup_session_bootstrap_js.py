# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exercise sessions.js and startupShell.js together at the bootstrap seam.

The dependency-heavy session module is copied unchanged except for redirecting
its static imports to tiny browser stubs. The real loadSessions implementation
and the real startup-shell coordinator then run together under Node.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import re


_REPO = Path(__file__).resolve().parent.parent
_SESSIONS = _REPO / "static" / "js" / "sessions.js"

# The cache-buster `sessions.js` currently names on its `chatRenderer` import.
# Read, never written: `check-specifiers.py` is what holds every consumer on one
# string, and this fixture only needs to find the line so it can point it at a
# stub (`B651`).
_LIVE_BUSTER = re.search(
    r"chatRenderer\.js\?v=([A-Za-z0-9._-]+)",
    _SESSIONS.read_text(encoding="utf-8")).group(1)
# `B814`: read from `sessions.js`, as the line above reads chatRenderer's.
_MODEL_PICKER_BUSTER = re.search(
    r"modelPicker\.js\?v=([A-Za-z0-9._-]+)",
    _SESSIONS.read_text(encoding="utf-8")).group(1)
_SHELL_URL = (_REPO / "static" / "js" / "startupShell.js").as_uri()
_HAS_NODE = shutil.which("node") is not None

_IMPORT_REWRITES = {
    "import Storage from './storage.js';": "import Storage from './storage.mjs';",
    # `B1530` added the drawn fork (the sidebar row's and the header's mark).
    "import { chevronIcon, forkIcon } from './icons.js';": (
        "import { chevronIcon, forkIcon } from './icons.mjs';"
    ),
    # `B2407`: the tag history sheet opens as a styled dialog.
    "import uiModule, { autoResize, styledConfirm, styledPrompt } from './ui.js';": (
        "import uiModule, { autoResize, styledConfirm, styledPrompt } from './ui.mjs';"
    ),
    # Follows the specifier unification of 2026-08-29: sessions.js was the one
    # consumer still on the pre-approval-control string, which meant it received
    # a SECOND chatRenderer instance and FORBIDDEN.md's six-module approval bump
    # could never reach it. check-specifiers.py now fails CI if that recurs.
    #
    # The version is READ from `sessions.js` rather than written here. It was
    # the literal `20260829trustladder1` until `P5-01`–`P5-08` moved the wave,
    # and a rewrite key that names a cache-buster pins the one value in the
    # product whose purpose is to change — this fixture then errors on a
    # correct bump, which is `B520`'s shape and `B651`'s instance. What the
    # assertion below is for is that the import *line* still exists to be
    # rewritten, and that survives the version moving. `check-specifiers.py`
    # is what holds the version itself in lockstep.
    f"import chatRenderer from './chatRenderer.js?v={_LIVE_BUSTER}';": (
        "import chatRenderer from './chatRenderer.mjs';"
    ),
    "import { providerLogo } from './providers.js';": (
        "import { providerLogo } from './providers.mjs';"
    ),
    f"import {{ initModelPicker, updateModelPicker }} from './modelPicker.js?v={_MODEL_PICKER_BUSTER}';": (
        "import { initModelPicker, updateModelPicker } from './modelPicker.mjs';"
    ),
    # (`P9-14`, `B1276`: `theme.js` and `spinner.js` were imported only by the
    # dead Library window and archive browser, and went with them.)
    # `P3-18` routed the session ⋯ menu's z-index through the shared helper.
    "import { topPortalZ } from './toolWindowZOrder.js';": (
        "import { topPortalZ } from './toolWindowZOrder.mjs';"
    ),
    # `B941` gave sessions.js the step-limit prompt and the offer withdrawal.
    "import { STEP_LIMIT_CONTINUE_PROMPT, withdrawContinueOffers } from './agentStops.js';": (
        "import { STEP_LIMIT_CONTINUE_PROMPT, withdrawContinueOffers } from './agentStops.mjs';"
    ),
    # `P23-01`: a chat switch writes its history entry through the back stack.
    "import backStack from './backStack.js';   // `P23-01`": (
        "import backStack from './backStack.mjs';   // `P23-01`"
    ),
    "import { byHand } from './pages.js';   // `B3000`": (
        "import { byHand } from './pages.mjs';   // `B3000`"
    ),
    # `B1194`: the Chats section asks the one visibility table whether the
    # Library is switched off (its header and *manage* stay while it is).
    "import { onToolVisibilityApplied, toolShown } from './ui_visibility.js';   // `B1194`": (
        "import { onToolVisibilityApplied, toolShown } from './ui_visibility.mjs';   // `B1194`"
    ),
    # `D-2026-10-09-01` §2 — `setCurrentSessionId` reads the chat's approval
    # mode, so `sessions.js` imports the module that owns it. The three cases
    # below ERRORED rather than failed when it arrived (`ERR_MODULE_NOT_FOUND`
    # for `approvalMode.js`), which is the shape `test_the_rewrite_table_covers
    # _every_import_sessions_js_has` now catches with a sentence instead.
    "import approvalModeModule from './approvalMode.js';   // `D-2026-10-09-01` §2": (
        "import approvalModeModule from './approvalMode.mjs';   // `D-2026-10-09-01` §2"
    ),
    # `B1228`: the default chat is the page's one shared read.
    "import { getDefaultChat } from './appConfig.js';   // `B1228`": (
        "import { getDefaultChat } from './appConfig.mjs';   // `B1228`"
    ),
    # `B2405`: a chat's tags — chips on each row, the filter bar, By tag;
    # `B2407`: its tag history.
    "import { addTag, describeTagEvent, fetchTagHistory, filterByTags, groupByTag, pinTag, removeTag, renameTag, tagChips, tagFilterBar, tagVocabulary, tagsOf } from './chatTags.js';   // `B2405`, `B2407`": (
        "import { addTag, describeTagEvent, fetchTagHistory, filterByTags, groupByTag, pinTag, removeTag, renameTag, tagChips, tagFilterBar, tagVocabulary, tagsOf } from './chatTags.mjs';   // `B2405`, `B2407`"
    ),
    # `B2561`: a chat's menu offers *Share a copy…*; stubbed, since the real
    # module draws markdown and the share dialog.
    "import { shareChatCopy } from './chatSnapshots.js';   // `B2561`": (
        "import { shareChatCopy } from './chatSnapshots.mjs';   // `B2561`"
    ),
    # `B2562`: *Share with people…* and *Open with people*; stubbed, since the
    # real module draws markdown, the share dialog and the live pane.
    "import { shareChat, openSharedChat } from './sharedChats.js';   // `B2562`": (
        "import { shareChat, openSharedChat } from './sharedChats.mjs';   // `B2562`"
    ),
    # `B2415`: a labeled chat's badges, banner, picker and browser title;
    # `B2419`: its route check and the cloud notice; `B2421`: taking a label
    # off (with its typed confirmation) and the model's raise undone.
    "import { checkRoute, confirmLowering, editChatLabels, fetchLabelPolicy, fetchLabels, labelBadges, labelInfo, labelPrefix, notifyChatRestriction, openLabelMenu, openLabelPicker, paintBrowserTitle, pendingInfo, renderCloudNotice, renderLabelBanner, sendToProvider } from './chatLabels.js';   // `B2415` / `B2419` / `B2421`": (
        "import { checkRoute, confirmLowering, editChatLabels, fetchLabelPolicy, fetchLabels, labelBadges, labelInfo, labelPrefix, notifyChatRestriction, openLabelMenu, openLabelPicker, paintBrowserTitle, pendingInfo, renderCloudNotice, renderLabelBanner, sendToProvider } from './chatLabels.mjs';   // `B2415` / `B2419` / `B2421`"
    ),
}

# Modules with no dependencies of their own, copied into the sandbox whole
# rather than stubbed: the harness then runs the real arithmetic instead of a
# fiction of it, and there is one less stub to remember when it changes.
# Copied whole, not stubbed. `B230` put the sidebar's session-menu chevron on
# the shared icon table, and `B250` is the standing ruling for exactly this:
# a stub hands the test a glyph nobody ships.
_VERBATIM = {
    "toolWindowZOrder.mjs": _REPO / "static" / "js" / "toolWindowZOrder.js",
    "icons.mjs": _REPO / "static" / "js" / "icons.js",
    # No imports of its own, on purpose (its header says so), so it runs real.
    "agentStops.mjs": _REPO / "static" / "js" / "agentStops.js",
    # `P23-01`. No imports of its own either; the real one.
    "backStack.mjs": _REPO / "static" / "js" / "backStack.js",
    # `B3000`. The full pages; it imports the back stack above.
    "pages.mjs": _REPO / "static" / "js" / "pages.js",
    # `B1194`. No imports of its own; the real table.
    "ui_visibility.mjs": _REPO / "static" / "js" / "ui_visibility.js",
    # `D-2026-10-09-01` §2. Every top-level reference to `window` is guarded,
    # so the real module loads under node. It had no imports of its own until
    # `B1706` gave its menu the Escape stack, the model picker's close and the
    # pickers' keys — the three below, none with imports of their own, whose
    # specifiers `_verbatim_source` points at their `.mjs` copies.
    "approvalMode.mjs": _REPO / "static" / "js" / "approvalMode.js",
    "escMenuStack.mjs": _REPO / "static" / "js" / "escMenuStack.js",
    "motion.mjs": _REPO / "static" / "js" / "motion.js",
    "pickerKeys.mjs": _REPO / "static" / "js" / "pickerKeys.js",
    # `B1228`. No imports of its own; the real shared reads.
    "appConfig.mjs": _REPO / "static" / "js" / "appConfig.js",
    # `B2405`. No imports of its own; the real tag helpers.
    "chatTags.mjs": _REPO / "static" / "js" / "chatTags.js",
    # `B2415`. Its one import, `toolWindowZOrder.js`, is verbatim too.
    "chatLabels.mjs": _REPO / "static" / "js" / "chatLabels.js",
}


def _verbatim_source(real: Path) -> str:
    """`B1706`. A verbatim module as the sandbox holds it: each relative import
    of another verbatim module pointed at that module's `.mjs` copy. An import
    of anything else is left as it is and fails the fixture by name below."""
    source = real.read_text(encoding="utf-8")

    def _local(match):
        spec = match.group(2)
        copy = spec[2:-3] + ".mjs" if spec.startswith("./") and spec.endswith(".js") else None
        return match.group(1) + ("./" + copy if copy in _VERBATIM else spec) + match.group(3)

    return re.sub(r"""(\bfrom\s*['"])(\./[^'"]+)(['"])""", _local, source)

_STUBS = {
    "storage.mjs": r"""
const Storage = {
  get: (key, fallback = null) => localStorage.getItem(key) ?? fallback,
  set: (key, value) => localStorage.setItem(key, value),
  remove: (key) => localStorage.removeItem(key),
  getJSON: (key, fallback) => {
    try { return JSON.parse(localStorage.getItem(key) ?? JSON.stringify(fallback)); }
    catch (_) { return fallback; }
  },
  setJSON: (key, value) => localStorage.setItem(key, JSON.stringify(value)),
};
export default Storage;
""",
    "ui.mjs": r"""
export const autoResize = () => {};
export const styledPrompt = async () => null;
export const styledConfirm = async () => true;
const ui = {
  el: (id) => document.getElementById(id),
  showError: (message) => globalThis.__sessionErrors.push(String(message)),
  showToast: () => {},
  styledConfirm: async () => true,
};
export default ui;
""",
    "chatRenderer.mjs": (
        "export default { addMessage: () => null, hideWelcomeScreen: () => {} };\n"
    ),
    "providers.mjs": "export const providerLogo = () => '';\n",
    # `B2561`.
    "chatSnapshots.mjs": "export const shareChatCopy = async () => {};\n",
    # `B2562`.
    "sharedChats.mjs": (
        "export const shareChat = () => {};\n"
        "export const openSharedChat = async () => {};\n"
    ),
    "modelPicker.mjs": (
        "export const initModelPicker = () => {};\n"
        "export const updateModelPicker = () => {};\n"
    ),
}

_HARNESS = r"""
const SESSIONS_URL = 'SESSIONS_PATH';
const SHELL_URL = 'SHELL_PATH';
const restrictions = [];
globalThis.CustomEvent ??= class {
  constructor(type, init) { this.type = type; this.detail = init?.detail; }
};

function makeStore() {
  const values = new Map();
  return {
    getItem(key) { return values.has(key) ? values.get(key) : null; },
    setItem(key, value) { values.set(key, String(value)); },
    removeItem(key) { values.delete(key); },
  };
}

function makeClassList() {
  const values = new Set();
  return {
    add(...names) { names.forEach(name => values.add(name)); },
    remove(...names) { names.forEach(name => values.delete(name)); },
    contains(name) { return values.has(name); },
    toggle(name, force) {
      const enabled = force === undefined ? !values.has(name) : !!force;
      if (enabled) values.add(name); else values.delete(name);
      return enabled;
    },
  };
}

function makeWorld() {
  const byId = new Map();
  const frames = [];
  const cancelledFrames = new Set();
  const timers = [];
  let nextFrame = 1;
  let historyWrites = 0;

  function makeElement(id = '') {
    let html = '';
    const element = {
      id,
      dataset: {},
      style: {},
      classList: makeClassList(),
      children: [],
      status: null,
      value: '',
      disabled: false,
      removed: false,
      addEventListener() {},
      removeEventListener() {},
      setAttribute(name, value) { this[name] = value; },
      getAttribute(name) { return this[name] ?? null; },
      appendChild(child) { this.children.push(child); return child; },
      insertBefore(child) { this.children.unshift(child); return child; },
      contains() { return false; },
      closest() { return null; },
      querySelector(selector) {
        if (selector === '[data-session-list-status]') return this.status;
        return null;
      },
      querySelectorAll() { return []; },
      focus() { document.activeElement = this; },
      remove() { this.removed = true; if (this.id) byId.delete(this.id); },
    };
    Object.defineProperty(element, 'innerHTML', {
      get() { return html; },
      set(value) {
        html = String(value);
        if (id === 'session-list' && html === '') {
          const row = byId.get('session-list-loading');
          if (row) row.remove();
        }
      },
    });
    return element;
  }

  const document = {
    activeElement: null,
    getElementById: (id) => byId.get(id) || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => makeElement(tag),
    createDocumentFragment: () => makeElement('fragment'),
    addEventListener() {},
  };
  globalThis.document = document;
  globalThis.localStorage = makeStore();
  globalThis.sessionStorage = makeStore();
  Object.defineProperty(globalThis, 'navigator', {
    value: { platform: 'Linux' },
    configurable: true,
  });
  globalThis.history = { replaceState() { historyWrites += 1; } };
  globalThis.window = {
    document,
    innerWidth: 1024,
    innerHeight: 768,
    dispatchEvent(event) {
      if (event.type === 'pantheon:queue-restricted') restrictions.push(event.detail);
      return true;
    },
    location: { origin: 'http://pantheon.test', hash: '', pathname: '/', href: '/' },
    addEventListener() {},
    removeEventListener() {},
    chatModule: {
      detachCurrentStream() {},
      showWelcomeScreen() {},
    },
    __pantheonDefaultChat: {
      endpoint_url: 'http://model.test',
      model: 'test/model',
      endpoint_id: 'endpoint-1',
    },
  };
  globalThis.location = window.location;
  globalThis.requestAnimationFrame = (fn) => {
    const id = nextFrame++;
    frames.push({ id, fn });
    return id;
  };
  globalThis.cancelAnimationFrame = (id) => cancelledFrames.add(id);
  globalThis.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return timers.length; };
  globalThis.clearTimeout = () => {};
  globalThis.__sessionErrors = [];

  return {
    add(id, options = {}) {
      const element = makeElement(id);
      if (options.statusText !== undefined) {
        element.status = { textContent: options.statusText };
      }
      if (options.value !== undefined) element.value = options.value;
      byId.set(id, element);
      return element;
    },
    paint(rounds = 1) {
      for (let i = 0; i < rounds; i += 1) {
        const due = frames.splice(0, frames.length);
        for (const frame of due) {
          if (!cancelledFrames.has(frame.id)) frame.fn();
        }
      }
    },
    runTimers() {
      const due = timers.splice(0, timers.length);
      for (const timer of due) timer.fn();
    },
    byId,
    historyWrites: () => historyWrites,
    resetHistoryWrites: () => { historyWrites = 0; },
  };
}

const world = makeWorld();
world.add('session-list');
world.add('sessions-section');
const message = world.add('message', { value: 'draft before seed' });

const responses = [
  {
    ok: true,
    status: 200,
    json: async () => [{ id: 'existing', name: 'Existing', folder: 'Assistant', archived: false, labels: SEED_LABELS }],
  },
  {
    ok: false,
    status: 503,
    json: async () => ({ detail: 'temporarily unavailable' }),
  },
];
let fetchCount = 0;
globalThis.fetch = async () => {
  fetchCount += 1;
  const response = responses.shift();
  if (!response) throw new Error('unexpected fetch');
  return response;
};

const sessions = await import(SESSIONS_URL + '?bootstrap');
const shell = await import(SHELL_URL + '?bootstrap');

const seeded = await sessions.loadSessions();
const afterSeed = restrictions.slice();
world.paint(1);
localStorage.setItem('lastSessionId', 'existing');
message.value = 'draft must survive';
document.activeElement = null;
world.resetHistoryWrites();
const loader = world.add('app-loader');
const row = world.add('session-list-loading', { statusText: 'Loading chats…' });
let opened = 0;
shell.deferRouteOpener('/email', () => { opened += 1; });

const hydrated = await shell.settleSessionHydration(() => sessions.loadSessions());
const beforePaint = row.status.textContent;
world.paint(2);
world.runTimers();
const staleRouteRan = shell.runDeferredRouteOpener({ sessionsSettled: true });

const errorsBeforeAuth = __sessionErrors.length;
globalThis.fetch = async () => {
  fetchCount += 1;
  const response = { ok: false, status: 401, json: async () => ({ detail: 'expired' }) };
  window.location.href = '/login'; // app.js global fetch-wrapper behaviour
  return response;
};
const authResult = await sessions.loadSessions();

console.log(JSON.stringify({
  seeded,
  afterSeed,
  restrictions,
  hydrated,
  beforePaint,
  afterPaint: row.status.textContent,
  rowStillPresent: world.byId.has('session-list-loading'),
  loaderRemoved: loader.removed,
  opened,
  staleRouteRan,
  fetchCount,
  sessionIds: sessions.getSessions().map(session => session.id),
  pendingChat: sessions.hasPendingChat(),
  draft: message.value,
  lastSessionId: localStorage.getItem('lastSessionId'),
  historyWrites: world.historyWrites(),
  errors: __sessionErrors,
  authResult,
  authRedirect: window.location.href,
  authAddedError: __sessionErrors.length !== errorsBeforeAuth,
}));
"""


@pytest.fixture(scope="module", params=[None, {"labels": [{"key": "sample"}]}], ids=["ordinary", "labeled"])
def results(tmp_path_factory, request):
    if not _HAS_NODE:
        pytest.skip("node is not installed")

    module_dir = tmp_path_factory.mktemp("session-bootstrap-js")
    source = _SESSIONS.read_text(encoding="utf-8")
    for original, replacement in _IMPORT_REWRITES.items():
        assert original in source, f"sessions import changed: {original}"
        source = source.replace(original, replacement, 1)
    sessions_module = module_dir / "sessions.mjs"
    sessions_module.write_text(source, encoding="utf-8")
    for name, stub in _STUBS.items():
        (module_dir / name).write_text(stub, encoding="utf-8")
    for name, real in _VERBATIM.items():
        source_text = _verbatim_source(real)
        unresolved = [s for s in re.findall(r"""\bfrom\s*['"](\.[^'"]+)['"]""", source_text)
                      if s[2:] not in set(_VERBATIM) | set(_STUBS)]
        assert not unresolved, (
            f"{real.name} imports {unresolved}, which this sandbox does not hold: add each "
            "to `_VERBATIM` (no imports of its own) or `_STUBS`")
        (module_dir / name).write_text(source_text, encoding="utf-8")

    harness = _HARNESS.replace("SESSIONS_PATH", sessions_module.as_uri()).replace(
        "SHELL_PATH", _SHELL_URL
    )
    harness = harness.replace("SEED_LABELS", json.dumps(request.param))
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", harness],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"node harness failed:\n{proc.stderr}"
    outcome = json.loads(proc.stdout.strip().splitlines()[-1])
    outcome["labeled"] = request.param is not None
    return outcome


def test_only_a_confirmed_restriction_signals_the_queue(results):
    expected = [{"sessionId": "existing"}] if results["labeled"] else []
    assert results["afterSeed"] == expected
    assert results["restrictions"] == expected, "a failed refresh changed the queue policy"


def test_fulfilled_503_is_not_applied_as_an_empty_session_list(results):
    assert results["seeded"] is True
    assert results["hydrated"] is False
    assert results["sessionIds"] == ["existing"]
    assert results["pendingChat"] is False, "failure created a default direct chat"
    assert results["draft"] == "draft must survive"
    assert results["lastSessionId"] == "existing"
    assert results["historyWrites"] == 0


def test_fulfilled_503_keeps_failure_state_and_route_deferred(results):
    assert results["beforePaint"] == "Loading chats…"
    assert results["afterPaint"] == "Chats unavailable"
    assert results["rowStillPresent"] is True
    assert results["loaderRemoved"] is True
    assert results["opened"] == 0
    assert results["staleRouteRan"] is False
    assert results["errors"] == [
        "Could not load chats: temporarily unavailable",  # P23-05: a chat is a chat
    ]


def test_401_keeps_global_auth_redirect_contract(results):
    assert results["authResult"] is False
    assert results["authRedirect"] == "/login"
    assert results["authAddedError"] is False
    assert results["sessionIds"] == ["existing"]


def test_the_rewrite_table_covers_every_import_sessions_js_has():
    """The reason the three cases above ERRORED rather than failed on
    `8586638`.

    `D-2026-10-09-01` §2 gave `sessions.js` a thirteenth static import
    (`./approvalMode.js`) and this fixture rewrites imports by exact line. An
    import it does not know is copied into the sandbox unchanged, so node
    resolves it against a directory holding only the stubs — `ERR_MODULE_NOT
    _FOUND`, raised at fixture setup, which pytest reports as three *errors*
    with the module's name buried in a node stack trace. Nothing said "the
    rewrite table is short of one line".

    This says it. Every relative import in `sessions.js` is a key of
    `_IMPORT_REWRITES`, and the next one added fails here, by name, before the
    harness runs.
    """
    source = _SESSIONS.read_text(encoding="utf-8")
    lines = [l for l in source.splitlines()
             if re.match(r"\s*import\b", l) and re.search(r"from\s*'\./", l)]
    # Thirteen until `P9-14`/`B1276` deleted the two windows that alone used
    # `theme.js` and `spinner.js`.
    assert len(lines) >= 11, f"only {len(lines)} relative imports found — the scan stopped looking"
    # A key is matched as a PREFIX, because that is how the fixture applies it
    # (`source.replace(original, replacement, 1)`): the `agentStops` line ends
    # in a `// `B941`` comment the key does not carry, and an equality check
    # calls a rewrite that works missing.
    missing = [l for l in lines
               if not any(l.strip().startswith(k) for k in _IMPORT_REWRITES)]
    assert not missing, (
        "sessions.js imports a module this fixture does not rewrite, so the "
        "sandbox cannot resolve it:\n  " + "\n  ".join(missing)
        + "\n\nAdd the line to `_IMPORT_REWRITES` and the module to `_VERBATIM` "
          "(no imports of its own) or `_STUBS`.")


def test_every_rewrite_target_exists_in_the_sandbox():
    """The other half: a rewrite that points at a name nothing writes is the
    same `ERR_MODULE_NOT_FOUND` one step later."""
    written = set(_STUBS) | set(_VERBATIM)
    for original, replacement in _IMPORT_REWRITES.items():
        target = re.search(r"from\s*'\./([A-Za-z0-9_.-]+)'", replacement)
        assert target, replacement
        assert target.group(1) in written, (
            f"{original.strip()} is rewritten to {target.group(1)}, which "
            "neither `_STUBS` nor `_VERBATIM` puts in the sandbox")
