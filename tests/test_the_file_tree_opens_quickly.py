# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P25 (`B2439`) — opening folders in the Code page's file tree is
quick, and moving between projects is one press.

Measured before (dev at 33e423ab, the real daemon, one event loop as uvicorn
runs it): a folder took 78–98 ms to open, the first after a while 181 ms, the
list of projects 111 ms. After: 12–19 ms, 19 ms and 10 ms. The cause was that
every call to the workstation built a new `httpx.AsyncClient` (a TLS context
loaded from the CA store, ~29 ms, on the event loop) and a new connection, and
the tree asked its two questions one after the other.

Driven, not read where it can be (`Law 20`): the real client against a real
workstation daemon, the real route through `TestClient`. What is pinned, and
why each is a defect if it breaks:

  * calls to one workstation on one event loop share one kept client, so the
    ~29 ms build is paid once, not on every folder; another loop gets its own
    (a client cannot cross loops), a loop that has closed loses its entry, and
    the app's shutdown closes them;
  * a call's own timeout still reaches the request, since the kept client is
    shared by calls that wait for different lengths of time, and a caller that
    brings its own client without one is left as it was (`auth_routes`);
  * a streamed command uses the kept client too;
  * the tree asks for the listing and git's ignored names at once: a folder
    opens in the time of the slower, not the sum;
  * the page: a folder seen before opens at once and is read again behind it,
    one never seen shows "Loading…", refreshes asked for while one runs fold
    into one more, open folders come back when a project is opened again, the
    header's project button is the switcher (Ctrl+Alt+O) with a chevron, the
    switcher shows the projects it last read at once, and opening a project
    starts the agent, source control and the review list without waiting for
    the language servers.
"""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "static/js/codeWindow.js").read_text(encoding="utf-8")
CSS = (ROOT / "static/style.css").read_text(encoding="utf-8")
APP = (ROOT / "app.py").read_text(encoding="utf-8")


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return {"can_use_workstation": True}


@pytest.fixture
def ws(tmp_path, monkeypatch):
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
    with running_workstation(tmp_path) as w:
        values.update({"workstation_enabled": True, "workstation_url": w.url,
                       "workstation_token": w.token, "workstation_sudo": False})
        yield w
    code_routes._vetted.clear()


def _client():
    from src.workstation_access import workstation_for
    return workstation_for("ann", auth_manager=_Auth())


def _counting(monkeypatch):
    """Count the `httpx.AsyncClient`s built from here on."""
    import httpx
    built = []
    real = httpx.AsyncClient

    class Counted(real):
        def __init__(self, *a, **k):
            built.append(1)
            super().__init__(*a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", Counted)
    return built


# ── the kept client ──────────────────────────────────────────────────────────

def test_calls_on_one_loop_share_one_client(ws, monkeypatch):
    from src import workstation_client as W
    from src.agent_tools.workstation_tools import _home_path

    built = _counting(monkeypatch)

    async def go():
        # A new WorkstationClient a request, as the routes make one.
        client, account = _client()
        home = await _home_path(client, account)
        for _ in range(6):
            again, _acct = _client()
            await again.list(account, home)
        mine = [c for (ref, c) in W._SHARED.values() if ref() is asyncio.get_running_loop()]
        await W.close_shared()
        return mine

    mine = asyncio.run(go())
    assert len(mine) == 1, "every call on one loop to one workstation shares a client"
    assert len(built) == 1, f"built {len(built)} clients for seven calls; one is kept"
    assert mine[0].is_closed, "close_shared closes the clients of the running loop"


def test_another_loop_gets_its_own_and_a_closed_loop_is_dropped(ws):
    from src import workstation_client as W

    from src.agent_tools.workstation_tools import _home_path

    async def one():
        client, account = _client()
        await client.list(account, await _home_path(client, account))
        here = asyncio.get_running_loop()
        mine = [c for (ref, c) in W._SHARED.values() if ref() is here][0]
        stale = [ref() for (ref, _c) in W._SHARED.values()
                 if ref() is None or ref().is_closed()]
        return mine, stale

    first, _ = asyncio.run(one())
    second, stale = asyncio.run(one())   # a fresh loop; the first has closed
    assert first is not second, "a client is bound to its loop and is not handed to another"
    assert not stale, "an entry whose loop has closed is dropped when the next client is made"


def test_a_streamed_command_uses_the_kept_client(ws, monkeypatch):
    from src import workstation_client as W
    from src.agent_tools.workstation_tools import _home_path

    async def go():
        client, account = _client()
        home = await _home_path(client, account)
        await client.list(account, home)
        built = _counting(monkeypatch)
        seen = []
        got = await client.exec(account, "echo hi", cwd=home, on_output=lambda kind, data: seen.append(data))
        await W.close_shared()
        return built, seen, got

    built, seen, got = asyncio.run(go())
    assert got.get("exit_code") == 0, got
    assert "hi" in "".join(seen)
    assert not built, "the streamed command built a client of its own"


def test_the_shutdown_closes_the_kept_clients():
    shutdown = APP[APP.index("async def _shutdown_event"):]
    shutdown = shutdown[:shutdown.index("\n\n\n")]
    assert "from src.workstation_client import close_shared" in shutdown
    assert "await close_shared()" in shutdown


# ── a call's own timeout ─────────────────────────────────────────────────────

def test_a_request_timeout_reaches_a_kept_client_and_nothing_else_changes():
    from src import paced_http

    class Stub:
        def __init__(self):
            self.kwargs = None

        async def request(self, method, url, **kwargs):
            self.kwargs = kwargs
            return type("R", (), {"status_code": 200, "headers": {}})()

    async def go():
        a, b = Stub(), Stub()
        await paced_http.request("GET", "http://127.0.0.1:1/x", client=a, request_timeout=7.5)
        await paced_http.request("GET", "http://127.0.0.1:1/x", client=b)
        return a.kwargs, b.kwargs

    with_t, without = asyncio.run(go())
    assert with_t.get("timeout") == 7.5
    assert "timeout" not in without, "a caller's own client keeps its own timeout"


# ── the tree asks its two questions at once ──────────────────────────────────

def test_the_listing_and_the_ignored_names_are_asked_together(ws, monkeypatch):
    import routes.code_routes as code_routes
    from src import code_git as GV
    from src import workstation_client as W
    from src.agent_tools.workstation_tools import _home_path

    client, account = _client()

    async def make():
        home = await _home_path(client, account)
        root = f"{home}/projects/quick"
        await client.write(account, f"{root}/src/a.py", b"x", make_dirs=True)
        return root

    root = asyncio.run(make())
    gap = 0.4
    real_list = W.WorkstationClient.list
    real_ignored = GV.ignored_here

    async def slow_list(self, *a, **k):
        await asyncio.sleep(gap)
        return await real_list(self, *a, **k)

    async def slow_ignored(*a, **k):
        await asyncio.sleep(gap)
        return await real_ignored(*a, **k)

    app = FastAPI()
    app.state.auth_manager = _Auth()

    @app.middleware("http")
    async def _who(request, call_next):
        request.state.current_user = "ann"
        return await call_next(request)

    app.include_router(code_routes.setup_code_routes())
    with TestClient(app) as c:
        assert c.get("/api/code/tree", params={"project": root}).status_code == 200   # vetted, warm
        monkeypatch.setattr(W.WorkstationClient, "list", slow_list)
        monkeypatch.setattr(GV, "ignored_here", slow_ignored)
        a = time.perf_counter()
        got = c.get("/api/code/tree", params={"project": root})
        took = time.perf_counter() - a
    assert got.status_code == 200, got.text
    assert [e["name"] for e in got.json()["entries"]] == ["src"]
    assert took < gap * 1.75, f"{took:.2f}s: the two were asked one after the other"


def test_a_folder_that_will_not_list_still_says_why(ws):
    import routes.code_routes as code_routes

    app = FastAPI()
    app.state.auth_manager = _Auth()

    @app.middleware("http")
    async def _who(request, call_next):
        request.state.current_user = "ann"
        return await call_next(request)

    app.include_router(code_routes.setup_code_routes())
    client, account = _client()
    from src.agent_tools.workstation_tools import _home_path

    async def make():
        home = await _home_path(client, account)
        await client.write(account, f"{home}/projects/gone/a.txt", b"x", make_dirs=True)
        return f"{home}/projects/gone"

    root = asyncio.run(make())
    with TestClient(app) as c:
        got = c.get("/api/code/tree", params={"project": root, "path": "no/such/folder"})
    assert got.status_code in (400, 404), got.text


# ── the page ─────────────────────────────────────────────────────────────────

def _fn(name: str) -> str:
    at = JS.index(f"function {name}(")
    end = JS.index("\n}\n", at)
    return JS[at:end]


def test_a_folder_opens_at_once_and_one_never_seen_says_it_is_loading():
    act = _fn("_activate")
    assert "if (node) node.open = true;" in act
    assert "loading: true" in act
    draw = act.index("_renderTree();", act.index("if (node) node.open = true;"))
    assert draw < act.index("await _loadDir(path);"), "the folder is drawn before it is read again"
    assert "'cde-tree-more cde-tree-loading', 'Loading…'" in _fn("_renderTree")
    assert ".cde-tree-loading" in CSS


def test_refreshes_fold_into_one():
    ref = _fn("_refreshTree")
    assert "if (_treeRun) { _treeAgain = true; return _treeRun; }" in ref
    assert "while (_treeAgain && _project)" in ref
    assert "_tree.delete(k)" not in ref, "a closed folder keeps what it held, to open at once"


def test_an_answer_for_a_project_left_is_dropped():
    load = _fn("_loadDir")
    assert "const project = _project;" in load
    assert "if (project !== _project) return got;" in load


def test_open_folders_come_back_with_the_project():
    assert "const DIRS_LS = 'pantheon-code-dirs:';" in JS
    assert "localStorage.setItem(DIRS_LS + _project" in _fn("_saveDirs")
    saved = _fn("_savedDirs")
    assert "!d.split('/').includes('..')" in saved and "!d.startsWith('/')" in saved
    assert "Promise.all(dirs.map(" in _fn("_restoreDirs")
    assert "_restoreDirs(gen);" in _fn("_setProject")
    for name in ("_activate",):
        assert "_saveDirs();" in _fn(name)
    assert "_renderTree(); _saveDirs(); }));" in JS, "Collapse folders forgets them too"


def test_opening_a_project_does_not_wait_for_the_language_servers():
    sp = _fn("_setProject")
    lsp = sp.index("await Promise.race([_loadLsp(gen)")
    for first in ("_restoreDirs(gen);", "_chat.setProject(path);", "_scm.refresh();", "_loadPending();"):
        assert sp.index(first) < lsp, f"{first} waits for the language servers"


def test_the_header_project_button_is_the_switcher():
    head = JS[JS.index("const projectBtn = "):JS.index("acts.appendChild(projectBtn);")]
    assert "_switchProject();" in head and "_pickProject" not in head
    assert "'Switch project (Ctrl+Alt+O)'" in head
    assert "cde-project-chev" in head and "cde-project-label" in head
    # `B2605`: written only when it changes.
    assert "_put(_win.projectBtn.querySelector('.cde-project-label'), " in JS
    assert re.search(r"\.cde-project-chev \{[^}]*rotate\(90deg\)", CSS)


def test_the_switcher_shows_what_it_last_read_at_once():
    sw = _fn("_switchProject")
    assert "let found = _knownProjects;" in sw
    assert "_readProjects()" in sw
    assert "_readProjects().catch(" in JS[JS.index("_win = _build();"):JS.index("placed('dock');")]
