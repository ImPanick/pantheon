# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P3 (`B2322`) — the Code window's terminals, `/api/code/term/*`
(`routes/code_routes.py`), relaying the workstation's own processes.

Driven, not read (`Law 20`): the real routes through `TestClient`, against a
real workstation daemon with a real pseudo-terminal and the account's real
login shell. What is pinned, and why each is a defect if it breaks:

  * a terminal starts in the project folder, at the size the panel asked for,
    and what is typed into it runs there — the panel's whole purpose;
  * a resize reaches the program (`stty size`), or full-screen programs draw
    at the wrong width;
  * a reloaded page lists the terminal again and reads everything it printed
    from offset 0, so closing the window or the page loses nothing;
  * closing the tab kills the process group — a shell left running after its
    tab is gone is a process nobody can see or stop;
  * another person can neither list, read, type into, resize nor close the
    terminal, even with its id — users are separate (`Law 4`);
  * a terminal cannot start outside the project or in a private folder, and
    a write or a title past its bound is refused before the workstation is
    asked;
  * the agent's loopback bridge cannot reach these routes: a terminal types
    as the person, and the agent has its own shell behind its own approvals.
"""
from __future__ import annotations

import asyncio
import base64
import re
import time
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

_USERS = {
    "ann": {"admin": False, "privs": {"can_use_workstation": True}},
    "cal": {"admin": False, "privs": {"can_use_workstation": True}},
    "bob": {"admin": False, "privs": {"can_use_workstation": False}},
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
        client = TestClient(app)
        yield type("Code", (), {"client": client, "ws": ws})
    code_routes._vetted.clear()


def _project(who: str, files: Dict[str, str]) -> str:
    """A project in `who`'s workstation, `projects/demo`, holding `files`."""
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for

    client, account = workstation_for(who, auth_manager=_Auth())

    async def make():
        home = await _home_path(client, account)
        root = f"{home}/projects/demo"
        await client.write(account, f"{root}/.keep", b"", make_dirs=True)
        for rel, text in files.items():
            await client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True)
        return home, root
    home, root = asyncio.run(make())
    return root


def _as(who):
    return {"x-test-user": who}



def _type(c, who, pid, text):
    got = c.post("/api/code/term/write", headers=_as(who),
                 json={"id": pid, "data_b64": base64.b64encode(text.encode()).decode()})
    assert got.status_code == 200, got.text
    return got.json()


def _read_until(c, who, pid, needle: bytes, since=0, limit_s=20.0):
    seen = b""
    offset = since
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        got = c.post("/api/code/term/read", headers=_as(who),
                     json={"id": pid, "since": offset, "wait_ms": 2000})
        assert got.status_code == 200, got.text
        body = got.json()
        seen += base64.b64decode(body["data_b64"])
        offset = body["next"]
        if needle in seen:
            return seen, offset
        if not body["running"] and not body["data_b64"]:
            break
    raise AssertionError(f"{needle!r} never came; saw {seen[-400:]!r}")


def _open(c, who, root, **extra):
    got = c.post("/api/code/term/open", headers=_as(who),
                 json={"project": root, "cols": 90, "rows": 25, **extra})
    assert got.status_code == 200, got.text
    return got.json()


def test_a_terminal_starts_in_the_project_at_the_panels_size_and_runs_what_is_typed(code):
    root = _project("ann", {"src/app.py": "x = 1\n"})
    c = code.client
    proc = _open(c, "ann", root, path="src", title="Build")
    assert proc["kind"] == "pty" and proc["running"] and proc["title"] == "Build"
    assert proc["cwd"].rstrip("/") == f"{root}/src"
    pid = proc["id"]
    _type(c, "ann", pid, "echo at:$(pwd) sum:$((40+2))\n")
    _read_until(c, "ann", pid, f"at:{root}/src".encode())
    seen, offset = _read_until(c, "ann", pid, b"sum:42")
    _type(c, "ann", pid, "stty size\n")
    _read_until(c, "ann", pid, b"25 90", since=offset)
    resized = c.post("/api/code/term/resize", headers=_as("ann"), json={"id": pid, "cols": 120, "rows": 33})
    assert resized.status_code == 200, resized.text
    assert (resized.json()["cols"], resized.json()["rows"]) == (120, 33)
    _type(c, "ann", pid, "stty size\n")
    _read_until(c, "ann", pid, b"33 120", since=offset)
    c.post("/api/code/term/close", headers=_as("ann"), json={"id": pid})


def test_a_reloaded_page_finds_the_terminal_and_reads_all_it_printed(code):
    root = _project("ann", {})
    c = code.client
    pid = _open(c, "ann", root)["id"]
    _type(c, "ann", pid, "echo before-$((3*3))-reload\n")
    _read_until(c, "ann", pid, b"before-9-reload")
    # The page is gone; a new one asks what is running, and reads from 0.
    listed = c.get("/api/code/term/list", headers=_as("ann"))
    assert listed.status_code == 200, listed.text
    mine = [p for p in listed.json()["procs"] if p["id"] == pid]
    assert mine and mine[0]["running"] and mine[0]["kind"] == "pty"
    seen, _ = _read_until(c, "ann", pid, b"before-9-reload", since=0)
    assert seen.count(b"before-9-reload") >= 1
    c.post("/api/code/term/close", headers=_as("ann"), json={"id": pid})


def test_closing_the_tab_kills_the_shell_and_what_it_started(code):
    root = _project("ann", {})
    c = code.client
    proc = _open(c, "ann", root)
    pid = proc["id"]
    # The quotes keep the typed line (echoed back) from matching the answer.
    _type(c, "ann", pid, "sleep 300 & echo ch''ild:$! end\n")
    seen, offset = _read_until(c, "ann", pid, b"child:")
    while not re.search(rb"child:(\d+) end", seen):
        more, offset = _read_until(c, "ann", pid, b"end", since=offset)
        seen += more
    child = int(re.search(rb"child:(\d+) end", seen).group(1))
    shell = int(proc["pid"])
    closed = c.post("/api/code/term/close", headers=_as("ann"), json={"id": pid})
    assert closed.status_code == 200 and closed.json()["closed"] is True
    deadline = time.monotonic() + 10
    def alive(n):
        try:
            with open(f"/proc/{n}/stat") as f:
                return f.read().split(") ")[1][0] != "Z"
        except FileNotFoundError:
            return False
    while time.monotonic() < deadline and (alive(shell) or alive(child)):
        time.sleep(0.1)
    assert not alive(shell) and not alive(child)
    assert pid not in [p["id"] for p in c.get("/api/code/term/list", headers=_as("ann")).json()["procs"]]
    gone = c.post("/api/code/term/read", headers=_as("ann"), json={"id": pid, "since": 0})
    assert gone.status_code == 404


def test_another_person_cannot_see_or_touch_the_terminal(code):
    root = _project("ann", {})
    _project("cal", {})
    c = code.client
    pid = _open(c, "ann", root)["id"]
    assert pid not in [p["id"] for p in c.get("/api/code/term/list", headers=_as("cal")).json()["procs"]]
    for route, extra in (("read", {"since": 0}), ("write", {"data_b64": base64.b64encode(b"id\n").decode()}),
                         ("resize", {"cols": 50, "rows": 10}), ("close", {})):
        got = c.post(f"/api/code/term/{route}", headers=_as("cal"), json={"id": pid, **extra})
        assert got.status_code == 404, (route, got.status_code, got.text)
    # Cal naming Ann's project outright is refused as a folder that is not hers.
    assert c.post("/api/code/term/open", headers=_as("cal"), json={"project": root}).status_code == 404
    # Bob has no workstation at all.
    assert c.get("/api/code/term/list", headers=_as("bob")).status_code in (403, 404)
    # And Ann's terminal is still hers and still running.
    still = [p for p in c.get("/api/code/term/list", headers=_as("ann")).json()["procs"] if p["id"] == pid]
    assert still and still[0]["running"]
    c.post("/api/code/term/close", headers=_as("ann"), json={"id": pid})


def test_a_terminal_stays_inside_the_project_and_its_bounds(code):
    import routes.code_routes as R
    root = _project("ann", {})
    c = code.client
    for path in ("../..", "/etc"):
        got = c.post("/api/code/term/open", headers=_as("ann"), json={"project": root, "path": path})
        assert got.status_code == 400, (path, got.text)
    home = root.rsplit("/projects/", 1)[0]
    assert c.post("/api/code/term/open", headers=_as("ann"),
                  json={"project": f"{home}/.ssh"}).status_code in (403, 404)
    assert c.post("/api/code/term/open", headers=_as("ann"),
                  json={"project": root, "title": "x" * (R.TERM_TITLE_MAX + 1)}).status_code == 400
    assert c.post("/api/code/term/write", headers=_as("ann"),
                  json={"id": "p1", "data_b64": "A" * (R.TERM_WRITE_MAX_B64 + 4)}).status_code == 400
    for bad in ({}, {"id": 5}, {"id": ""}):
        assert c.post("/api/code/term/read", headers=_as("ann"), json=bad).status_code == 400
    assert c.post("/api/code/term/read", headers=_as("ann"), json=[1]).status_code == 400


def test_the_agents_bridge_cannot_reach_the_terminal_routes():
    from src.tools import system
    for path in ("/api/code/term/open", "/api/code/term/write", "/api/code/term/resize",
                 "/api/code/term/close"):
        assert any(m == "POST" and path.startswith(p)
                   for m, p in system._APP_API_BLOCKLIST_METHOD_PATH), path
