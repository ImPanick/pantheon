# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P12 (`B2332`) — Code as its own page, from the left sidebar.

The plan's tests, each driven rather than read where it can be:

  * the sidebar entry and the route open the Code page: `#/code` and
    `#/code/<project>/<file>` parse to the project and the file, the page seats
    the Code window, and the sidebar's Code and the rail's open it;
  * switching between page and dock keeps open tabs and unsaved text: the page
    moves the one window node between hosts and never builds a second window
    or closes the first, so its editors (and what is typed in them) are the
    same objects after the move;
  * the tree shows dotfiles and what `.gitignore` hides only when asked, each
    then marked `hidden` (against a real workstation daemon and real git);
  * another person's projects never appear in the switcher.
"""
from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import shutil
import subprocess
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

ROOT = pathlib.Path(__file__).resolve().parents[1]

_USERS = {
    "ann": {"admin": False, "privs": {"can_use_workstation": True}},
    "cal": {"admin": False, "privs": {"can_use_workstation": True}},
}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return bool(_USERS.get(username, {}).get("admin"))

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}).get("privs", {}))


@pytest.fixture
def code(tmp_path, monkeypatch):
    import core.auth
    import routes.code_routes as code_routes
    import src.settings as S
    from workstation import protocol as P

    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    code_routes._vetted.clear()
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        app = FastAPI()
        app.state.auth_manager = _Auth()

        @app.middleware("http")
        async def _who(request, call_next):
            request.state.current_user = request.headers.get("x-test-user")
            return await call_next(request)

        app.include_router(code_routes.setup_code_routes())
        yield type("Code", (), {"client": TestClient(app), "ws": ws})
    code_routes._vetted.clear()


def _project(who: str, name: str, files: Dict[str, str], *, git: bool = False) -> str:
    """A project in `who`'s workstation, `~/projects/<name>`, holding `files`."""
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for

    client, account = workstation_for(who, auth_manager=_Auth())

    async def make():
        home = await _home_path(client, account)
        root = f"{home}/projects/{name}"
        await client.write(account, f"{root}/.keep", b"", make_dirs=True)
        for rel, text in files.items():
            await client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True)
        if git:
            done = await client.exec(account, "git init -q .", cwd=root, timeout_s=60)
            assert done.get("exit_code") == 0, done
        return root
    return asyncio.run(make())


def _as(who):
    return {"x-test-user": who}


# ── the tree: dotfiles and ignored files only when asked ────────────────────

def test_parse_ignored_takes_only_what_is_directly_here():
    from src.code_git import parse_ignored
    raw = "node_modules/\0build.log\0sub/deep.log\0.env\0\0"
    assert parse_ignored(raw) == {"node_modules", "build.log", ".env"}
    assert parse_ignored("") == set()


@pytest.mark.skipif(not shutil.which("git"), reason="git not on PATH")
def test_the_tree_hides_ignored_files_and_dotfiles_until_asked(code):
    root = _project("ann", "site", {
        ".gitignore": "node_modules/\n*.log\n",
        ".env": "KEY=1\n",
        "app.py": "print(1)\n",
        "debug.log": "noise\n",
        "node_modules/left-pad/index.js": "x\n",
        "src/main.py": "x = 1\n",
        "src/trace.log": "noise\n",
    }, git=True)
    c = code.client
    plain = c.get("/api/code/tree", params={"project": root}, headers=_as("ann"))
    assert plain.status_code == 200, plain.text
    got = plain.json()
    names = [e["name"] for e in got["entries"]]
    assert names == ["src", "app.py"], names       # no dotfiles, nothing .gitignore hides
    assert got["hidden_count"] == 6 and got["all"] is False   # .git .gitignore .env .keep debug.log node_modules
    assert all("hidden" not in e for e in got["entries"])

    every = c.get("/api/code/tree", params={"project": root, "all": "1"}, headers=_as("ann")).json()
    by = {e["name"]: e for e in every["entries"]}
    assert {"node_modules", "debug.log", ".env", ".gitignore", ".git", "app.py", "src"} <= set(by)
    assert by["node_modules"]["hidden"] and by["node_modules"]["ignored"]
    assert by["debug.log"]["ignored"] and by[".env"]["hidden"] and not by[".env"]["ignored"]
    assert "hidden" not in by["app.py"] and "hidden" not in by["src"]

    # A folder that is not ignored but holds an ignored file shows; the file inside it does not.
    sub = c.get("/api/code/tree", params={"project": root, "path": "src"}, headers=_as("ann")).json()
    assert [e["name"] for e in sub["entries"]] == ["main.py"] and sub["hidden_count"] == 1


def test_outside_a_repository_only_dotfiles_are_hidden(code):
    root = _project("ann", "notes", {".secret-ish": "x\n", "a.md": "# a\n", "b.log": "kept\n"})
    got = code.client.get("/api/code/tree", params={"project": root}, headers=_as("ann")).json()
    assert [e["name"] for e in got["entries"]] == ["a.md", "b.log"]
    assert got["hidden_count"] == 2   # .keep and .secret-ish


# ── the switcher: the person's own projects only ─────────────────────────────

def test_the_switcher_lists_only_the_persons_own_projects(code):
    anns = _project("ann", "shop", {"a.py": "1\n"})
    _project("ann", "blog", {"b.py": "1\n"})
    cals = _project("cal", "private-thing", {"c.py": "1\n"})
    _project("ann", ".hidden-dir", {"x": "1\n"})
    c = code.client
    got = c.get("/api/code/projects", headers=_as("ann"))
    assert got.status_code == 200, got.text
    paths = [p["path"] for p in got.json()["projects"]]
    assert anns in paths and any(p.endswith("/projects/blog") for p in paths)
    assert cals not in paths and not any("private-thing" in p for p in paths)
    assert not any(p.rsplit("/", 1)[-1].startswith(".") for p in paths)
    theirs = [p["path"] for p in c.get("/api/code/projects", headers=_as("cal")).json()["projects"]]
    assert cals in theirs and anns not in theirs
    # Nobody signed in gets nothing.
    assert c.get("/api/code/projects").status_code in (401, 403)


def test_workstation_projects_skips_a_folder_that_is_not_there():
    from routes.code_routes import workstation_projects
    from src.workstation_client import WorkstationError

    class _Client:
        async def list(self, account, path):
            if path == "/home/ann/projects":
                return {"path": path, "entries": [
                    {"path": "zeta", "type": "dir"}, {"path": "Alpha", "type": "dir"},
                    {"path": "notes.txt", "type": "file"}, {"path": ".cache", "type": "dir"}]}
            raise WorkstationError("not_found", "no such folder")

    got = asyncio.run(workstation_projects(_Client(), "ann", ["/srv/missing", "/home/ann/projects"]))
    assert [p["name"] for p in got] == ["Alpha", "zeta"]
    assert got[0] == {"name": "Alpha", "path": "/home/ann/projects/Alpha", "root": "/home/ann/projects"}


# ── the page: one window, two places ────────────────────────────────────────

_FAKE_DOM = r"""
class ClassList { constructor() { this.s = new Set(); } add(...c) { c.forEach((x) => this.s.add(x)); }
  remove(...c) { c.forEach((x) => this.s.delete(x)); } contains(c) { return this.s.has(c); }
  toggle(c, on) { const want = on === undefined ? !this.s.has(c) : on; want ? this.s.add(c) : this.s.delete(c); return want; } }
class Node { constructor(tag) { this.tag = tag; this.id = ''; this.children = []; this.parentNode = null;
    this.classList = new ClassList(); this.dataset = {}; this.hidden = false; this.attrs = {}; this.className = ''; }
  setAttribute(k, v) { this.attrs[k] = v; }
  appendChild(n) { if (n.parentNode) n.parentNode.children = n.parentNode.children.filter((x) => x !== n);
    n.parentNode = this; this.children.push(n); return n; }
  insertBefore(n, ref) { if (n.parentNode) n.parentNode.children = n.parentNode.children.filter((x) => x !== n);
    n.parentNode = this; const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(n); else this.children.splice(i, 0, n); return n; }
  get nextSibling() { const p = this.parentNode; if (!p) return null; return p.children[p.children.indexOf(this) + 1] || null; } }
function makeDoc() {
  const html = new Node('html'); const body = new Node('body'); html.appendChild(body);
  const chat = new Node('main'); chat.id = 'chat-container'; body.appendChild(chat);
  const find = (n, id) => { if (n.id === id) return n; for (const c of n.children) { const f = find(c, id); if (f) return f; } return null; };
  return { documentElement: html, body, createElement: (t) => new Node(t), getElementById: (id) => find(html, id) };
}
function makeWin() {
  const w = { location: { hash: '', pathname: '/', search: '' }, events: [], replaced: [],
    history: { state: null, replaceState(_s, _t, url) { w.replaced.push(url); w.location.hash = url.startsWith('#') ? url : ''; } },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    dispatchEvent(e) { w.events.push([e.type, e.detail]); } };
  return w;
}
"""


def _node(script: str) -> Dict[str, Any]:
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    out = subprocess.run(["node", "--input-type=module", "-e", _FAKE_DOM + script],
                         capture_output=True, text=True, cwd=str(ROOT), timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_the_route_names_a_project_and_a_file():
    got = _node(r"""
const P = await import('./static/js/codePage.js');
const r = P.routeFor('/home/ann/projects/my shop', 'src/app #1.py');
console.log(JSON.stringify({
  r, back: P.parseRoute(r), bare: P.parseRoute('#/code'), slash: P.parseRoute('#/code/'),
  project: P.parseRoute(P.routeFor('/home/ann/projects/shop')),
  chat: P.parseRoute('#3f2a'), other: P.parseRoute('#/codex'), climb: P.parseRoute('#/code/%2Fhome%2Fann/../etc/passwd'),
  relative: P.parseRoute('#/code/projects%2Fshop/a.py'), mangled: P.parseRoute('#/code/%E0%A4%A'),
  isRoute: [P.isCodeRoute('#/code'), P.isCodeRoute('#/code/x'), P.isCodeRoute('#/coder'), P.isCodeRoute('#abc')],
}));
""")
    assert got["r"].startswith("#/code/%2Fhome%2Fann%2Fprojects%2Fmy%20shop/src/")
    assert got["back"] == {"project": "/home/ann/projects/my shop", "path": "src/app #1.py"}
    assert got["bare"] == {"project": "", "path": ""} and got["slash"] == {"project": "", "path": ""}
    assert got["project"] == {"project": "/home/ann/projects/shop", "path": ""}
    assert got["chat"] is None and got["other"] is None
    assert got["climb"] == {"project": "/home/ann", "path": ""}        # a path that climbs opens no file
    assert got["relative"] == {"project": "", "path": ""}             # a project is absolute in the workstation
    assert got["mangled"] == {"project": "", "path": ""}
    assert got["isRoute"] == [True, True, False, False]


def test_page_and_dock_move_the_one_window_and_keep_its_tabs():
    got = _node(r"""
const P = await import('./static/js/codePage.js');
const doc = makeDoc(); const win = makeWin();
// The Code window as the page sees it: one node, built once, holding the open
// tabs and their unsaved text, which a rebuild or a close would lose.
const calls = [];
let node = null;
const editors = { tabs: ['src/app.py', 'README.md'], unsaved: { 'src/app.py': 'x = 2  # typed, not saved' } };
const codeWindow = {
  MODAL_ID: 'code-ide-modal',
  async openCode(opts) { calls.push(['openCode', opts]);
    if (!node) { node = doc.createElement('div'); node.id = 'code-ide-modal'; node.classList.add('ck-docked');
      node.editors = editors; const pane = doc.createElement('article'); doc.body.appendChild(pane); pane.appendChild(node); }
    return true; },
  windowNode: () => node,
  placed: (w) => calls.push(['placed', w]),
  async open(o) { calls.push(['open', o.path]); return true; },
  async closeCode() { calls.push(['closeCode']); },
};
const page = P.createCodePage({ doc, win, load: async () => codeWindow });
win.location.hash = '#/code/' + encodeURIComponent('/home/ann/projects/shop') + '/src/app.py';
await page.route();
const before = node;
const host = doc.getElementById('code-page');
const onPage = { parent: node.parentNode === host, paged: node.classList.contains('cde-paged'), docked: node.classList.contains('ck-docked'),
  html: doc.documentElement.classList.contains('code-paged'), hostAfterChat: doc.body.children.indexOf(host) === doc.body.children.indexOf(doc.getElementById('chat-container')) + 1,
  shown: page.isShown(), flag: node.dataset.paged };
await page.dock();
const docked = { parent: node.parentNode === doc.body, paged: node.classList.contains('cde-paged'), flag: node.dataset.paged || null,
  html: doc.documentElement.classList.contains('code-paged'), hostHidden: host.hidden, hash: win.location.hash };
// Open the page again, then leave it by its route (Back, or a chat picked): it docks on its own.
await page.go({});
await page.route();
const again = node.parentNode === host;
win.location.hash = '#chat-123';
await page.route();
console.log(JSON.stringify({ onPage, docked, again, after: node.parentNode === doc.body,
  same: node === before, editors: node.editors === editors && node.editors.unsaved['src/app.py'],
  opens: calls.filter((c) => c[0] === 'openCode').map((c) => c[1]), closed: calls.some((c) => c[0] === 'closeCode'),
  files: calls.filter((c) => c[0] === 'open').map((c) => c[1]), placed: calls.filter((c) => c[0] === 'placed').map((c) => c[1]),
  events: win.events }));
""")
    assert got["onPage"] == {"parent": True, "paged": True, "docked": False, "html": True,
                             "hostAfterChat": True, "shown": True, "flag": "1"}
    assert got["docked"] == {"parent": True, "paged": False, "flag": None, "html": False,
                             "hostHidden": True, "hash": ""}
    assert got["again"] is True and got["after"] is True
    # One window throughout: never rebuilt, never closed, its tabs and typed text the same objects.
    assert got["same"] is True and got["editors"] == "x = 2  # typed, not saved"
    assert got["closed"] is False
    assert got["opens"][0] == {"project": "/home/ann/projects/shop"} and got["files"] == ["src/app.py"]
    assert got["placed"] == ["page", "dock", "page", "dock"]
    assert [e[1]["on"] for e in got["events"]] == [True, False, True, False]


def test_the_address_follows_the_open_file_only_on_the_page():
    got = _node(r"""
const P = await import('./static/js/codePage.js');
const doc = makeDoc(); const win = makeWin();
let node = null;
const codeWindow = { async openCode() { if (!node) { node = doc.createElement('div'); doc.body.appendChild(node); } return true; },
  windowNode: () => node, async open() { return true; } };
const page = P.createCodePage({ doc, win, load: async () => codeWindow });
page.follow({ project: '/p', path: 'a.py' });          // docked: the chat's address is left alone
const docked = win.replaced.length;
win.location.hash = '#/code';
await page.route();
page.follow({ project: '/home/ann/projects/shop', path: 'src/b.py' });
console.log(JSON.stringify({ docked, hash: win.location.hash }));
""")
    assert got["docked"] == 0
    assert got["hash"] == "#/code/%2Fhome%2Fann%2Fprojects%2Fshop/src/b.py"


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_the_sidebar_and_the_rail_open_the_page():
    html = _read("static/index.html")
    assert 'id="tool-code-btn"' in html and 'id="rail-code"' in html
    app = _read("static/app.js")
    assert "'rail-code':      'tool-code-btn'" in app                  # the rail presses the sidebar's
    assert "el('tool-code-btn')" in app and "p.go()" in app            # which opens the page
    assert "addEventListener('pantheon:address', (e) => { if (_onCodeRoute() || _codePaged() ||" in app
    vis = _read("static/js/ui_visibility.js")
    assert "'tool-code':           '#tool-code-btn, #rail-code'" in vis and "doors: ['tool-code-btn', 'rail-code']" in vis
    assert "['rail-code', 'code', 'Code']" in _read("static/js/cockpit.js")


def test_the_column_and_the_chat_leave_the_page_alone():
    ws = _read("static/js/cockpitWorkspace.js")
    assert "if (n.dataset.paged) return false;" in ws       # never re-docks a paged window
    sessions = _read("static/js/sessions.js")
    # One list of the full pages since `B3000` (`backStack.isPageHash`), and none of them is a chat id.
    assert r"/^#\/(code|network|boards)(\/|$)/" in _read("static/js/backStack.js")
    assert sessions.count("backStack.isPageHash('#' + hashId)") == 2   # at boot, and on a hash change
    assert "backStack.isPageHash(window.location.hash) && (replace || fromHistory || !byHand())" in sessions
    assert "isPageHash(hash)" in _read("static/js/init.js")


def test_the_window_offers_the_page_reveal_switch_and_everything():
    w = _read("static/js/codeWindow.js")
    for needle in ("export function windowNode()", "export function placed(where)", "export async function revealInTree(",
                   "async function _switchProject()", "'/api/code/projects'", "&all=1", "row.classList.add('is-hidden')",
                   "['Reveal in tree', 'Ctrl+Alt+R'", "['Switch project…', 'Ctrl+Alt+O'",
                   "if (modal.classList.contains('cde-paged')) codePage().dock();", "codePage().follow("):
        assert needle in w, needle
    css = _read("static/style.css")
    assert "html.code-paged #chat-container" in css and "#code-page > .modal.cde-paged" in css


def test_status_following_keeps_incoming_links_and_settled_split_saves():
    got = _node(r"""
const P = await import('./static/js/codePage.js');
const doc = makeDoc(); const win = makeWin();
const project = '/home/ann/projects/shop';
let node = null, release = null, hold = false, fail = false, failFile = false;
const codeWindow = {
  async openCode() {
    if (fail) { fail = false; throw new Error('fixture load failed'); }
    if (hold) await new Promise(resolve => { release = resolve; });
    if (!node) { node = doc.createElement('div'); doc.body.appendChild(node); }
    return true;
  },
  windowNode: () => node,
  async open({path}) {
    if (failFile) { failFile = false; return false; }
    page.follow({project, path}); return true;
  },
};
const page = P.createCodePage({doc, win, load: async () => codeWindow});
win.location.hash = '#/code';
await page.route();
page.follow({project, path:'page.html'});
// Settled Save from a different focused split retains its existing following.
page.follow({project, path:'other.py', statusOnly:true});
const settled = win.location.hash === P.routeFor(project, 'other.py');
// Incoming address precedes the import microtask that calls route().
win.location.hash = P.routeFor(project, 'src/App.jsx');
page.follow({project, path:'page.html', statusOnly:true});
const beforeRoute = win.location.hash.endsWith('/src/App.jsx');
// The rejected status must not acknowledge the new address on a second call.
page.follow({project, path:'page.html', statusOnly:true});
const stillIncoming = win.location.hash.endsWith('/src/App.jsx');
await page.route();
// Reopening the same hash still has a pending route, despite no hash change.
hold = true;
const reopening = page.route();
while (!release) await new Promise(resolve => setImmediate(resolve));
page.follow({project, path:'page.html', statusOnly:true});
const pendingSameHash = win.location.hash.endsWith('/src/App.jsx');
hold = false; release();
await reopening;
page.follow({project, path:'page.html', statusOnly:true});
const afterRoute = win.location.hash.endsWith('/page.html');
// A settled project-only address has no new tab to acknowledge it.
win.location.hash = P.routeFor(project);
await page.route();
page.follow({project, path:'project-save.py', statusOnly:true});
const projectOnly = win.location.hash.endsWith('/project-save.py');
// File reads report failure as false; opening the page can still succeed.
failFile = true;
win.location.hash = P.routeFor(project, 'unreadable.py');
await page.route();
page.follow({project, path:'page.html', statusOnly:true});
const fileFailureProtected = win.location.hash.endsWith('/unreadable.py');
// A failed route must release its pending state for a subsequent selection.
fail = true;
win.location.hash = P.routeFor(project, 'missing.py');
const failed = await page.route().then(() => false, () => true);
page.follow({project, path:'page.html', statusOnly:true});
const failedProtected = win.location.hash.endsWith('/missing.py');
page.follow({project, path:'recovered.py'});
page.follow({project, path:'saved.py', statusOnly:true});
const recovered = win.location.hash.endsWith('/saved.py');
console.log(JSON.stringify({settled,beforeRoute,stillIncoming,pendingSameHash,afterRoute,projectOnly,fileFailureProtected,failed,failedProtected,recovered}));
""")
    assert got == {"settled": True, "beforeRoute": True, "stillIncoming": True,
                   "pendingSameHash": True, "afterRoute": True, "projectOnly": True,
                   "fileFailureProtected": True,
                   "failed": True, "failedProtected": True, "recovered": True}


def test_browser_readiness_diagnostics_keep_the_original_failure():
    tree = ast.parse((ROOT / "tests/test_the_code_page_in_a_browser.py").read_text())
    script = next(ast.literal_eval(node.value) for node in tree.body
                  if isinstance(node, ast.Assign)
                  and any(isinstance(target, ast.Name) and target.id == "_SCRIPT"
                          for target in node.targets))
    helper = script[script.index("  const editorWith ="):script.index("\n\n  // Times the keys")]
    start = script.index("  if (!out.mediumOpened) {")
    failure = script[start:script.index("  if (out.mediumOpened) {", start)]
    got = _node("""
const runDiagnostic = async (mode) => {
  const out = {};
  const calls = [];
  globalThis.document = {querySelectorAll(selector) {
    calls.push({selector});
    return [{textContent: mode === 'success' ? 'class Shape0' : 'not ready'}];
  }};
  const page = {
    url: () => 'http://fixture/#/code/project/medium.py',
    waitForFunction: async (predicate, needle, options) => {
      calls.push({needle, timeout:options.timeout, predicate:predicate(needle)});
      if (mode === 'success') return {};
      const error = new Error(mode === 'context-loss' ? 'Execution context was destroyed' : 'original readiness timed out');
      error.name = mode === 'context-loss' ? 'Error' : 'TimeoutError';
      throw error;
    },
    evaluate: () => mode === 'snapshot-error' ? Promise.reject(new Error('snapshot context lost'))
      : mode === 'snapshot-stall' ? new Promise(() => {}) : Promise.resolve({state:'snapshot'}),
  };
""" + helper + """
  out.mediumOpened = await editorWith('class Shape0', 60000);
""" + failure + """
  return {out, calls};
};
const results = {};
for (const mode of ['success','timeout','context-loss','snapshot-error','snapshot-stall']) results[mode] = await runDiagnostic(mode);
console.log(JSON.stringify(results));
""")
    for mode, result in got.items():
        assert result["calls"][0] == {"selector": ".cm-content"}
        assert result["calls"][1] == {"needle": "class Shape0", "timeout": 60000,
                                      "predicate": mode == "success"}
        out = result["out"]
        assert out["mediumOpened"] is (mode == "success"), result
        if mode == "success":
            assert "readinessFailures" not in out and "mediumMiss" not in out
            continue
        failure = out["mediumMiss"]["waitFailure"]
        assert failure == out["readinessFailures"][-1]
        assert failure["needle"] == "class Shape0" and failure["timeout"] == 60000
        assert failure["name"] == ("Error" if mode == "context-loss" else "TimeoutError")
        assert failure["message"] == ("Execution context was destroyed" if mode == "context-loss"
                                      else "original readiness timed out")
        if mode == "snapshot-error":
            assert out["mediumMiss"]["diagnosticError"]["message"] == "snapshot context lost"
        elif mode == "snapshot-stall":
            assert out["mediumMiss"]["snapshot"] == {"diagnosticTimedOutMs": 3000}
        else:
            assert out["mediumMiss"]["snapshot"] == {"state": "snapshot"}
