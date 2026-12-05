# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2327` (`code-ide` P7) — Run and Debug: the program under its debugger,
for the person (`routes/code_routes.py`, `/api/code/dap/*`) and for the agent
(`src/agent_tools/debug_tools.py`), through one set of sessions and one list of
breakpoints (`src/code_dap.py`). Driven, not read (`Law 20`): a real C program
built with gcc, run under gdb's own debug adapter (`gdb -i dap`) in a real
workstation daemon. Pinned:

  * a breakpoint set from the gutter hits, the stack names the function, and
    the variables show that frame's values; stepping and evaluating work there,
    and the program runs on to its exit code;
  * the agent's `debug` tool does the same in words: where it stopped, the
    line's text, the frame's variables; and a breakpoint it sets is the one the
    person's editor shows;
  * a debug session is unreachable from another person, by its id, through
    every route and through the agent's tool;
  * the agent's `debug` tool is asked about exactly as `bash` is, goes with
    the Shell switch, and is told about in both tool channels;
  * a `launch.json` with comments and trailing commas is read, its `${…}`
    variables filled in, and a variable Pantheon cannot fill is refused; the
    project's tasks come from `package.json`, a Makefile and `tasks.json`.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

ROOT = Path(__file__).resolve().parents[1]

_USERS = {
    "ann": {"can_use_workstation": True},
    "cal": {"can_use_workstation": True},
}

C = ("#include <stdio.h>\n"            # 1
     "int add(int a, int b) {\n"       # 2
     "  int s = a + b;\n"              # 3
     "  return s;\n"                   # 4
     "}\n"                             # 5
     "int main(void) {\n"              # 6
     "  int x = 2;\n"                  # 7
     "  printf(\"%d\\n\", add(x, 3));\n"  # 8
     "  return 0;\n"                   # 9
     "}\n")


def _gdb_dap() -> bool:
    if not (shutil.which("gdb") and shutil.which("gcc")):
        return False
    done = subprocess.run(["gdb", "-q", "-nx", "--batch", "-ex", "python import gdb.dap"],
                          capture_output=True, text=True, timeout=60)
    return done.returncode == 0


needs_gdb = pytest.mark.skipif(not _gdb_dap(), reason="gdb with its debug adapter, and gcc, are not here")


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}))


@pytest.fixture
def code(tmp_path, monkeypatch):
    import core.auth
    import routes.code_routes as code_routes
    import src.code_dap as D
    import src.settings as S
    from src.workstation_client import account_for
    from workstation import protocol as P

    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    code_routes._vetted.clear()
    D._BREAKPOINTS.clear()
    D._FOUND.clear()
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
        proj = ws.root / account_for("ann") / "proj"
        proj.mkdir(parents=True)
        (proj / "t.c").write_text(C)
        if shutil.which("gcc"):
            subprocess.run(["gcc", "-g", "-O0", "-o", str(proj / "t"), str(proj / "t.c")], check=True)
        # One client for the whole test: a debug session lives on the server's loop.
        with TestClient(app) as client:
            yield type("Code", (), {"client": client, "ws": ws, "root": str(proj)})
    code_routes._vetted.clear()
    D._BREAKPOINTS.clear()
    D._SESSIONS.clear()


def _as(code, who, method, path, **kw):
    return getattr(code.client, method)(path, headers={"x-test-user": who}, **kw)


def _poll_until(code, who, sid, status, tries=40):
    seq, since = -1, 0
    for _ in range(tries):
        r = _as(code, who, "get", "/api/code/dap/poll",
                params={"session": sid, "since": since, "seq": seq, "wait_ms": 5000})
        assert r.status_code == 200, r.text
        got = r.json()
        since, seq = got["next"], got["session"]["seq"]
        if got["session"]["status"] == status:
            return got
    raise AssertionError(f"never {status}: {got}")


@needs_gdb
def test_a_breakpoint_hits_and_the_variables_pane_shows_the_frame(code):
    r = _as(code, "ann", "post", "/api/code/dap/breakpoints",
            json={"project": code.root, "path": "t.c", "breakpoints": [{"line": 3}]})
    assert r.status_code == 200, r.text
    cfgs = _as(code, "ann", "get", "/api/code/dap/configs", params={"project": code.root}).json()["configs"]
    gdb = next(c for c in cfgs if c["adapter"] == "gdb" and c["request"] == "launch")
    assert gdb["found"] and gdb["source"] == "default"
    r = _as(code, "ann", "post", "/api/code/dap/start",
            json={"project": code.root, "config": {"name": "t", "type": "gdb", "request": "launch",
                                                    "program": "${workspaceFolder}/t"}})
    assert r.status_code == 200, r.text
    sid = r.json()["session"]["id"]
    got = _poll_until(code, "ann", sid, "stopped")
    assert got["session"]["stopped"]["reason"] == "breakpoint"
    # The gutter's breakpoint is placed.
    bps = _as(code, "ann", "get", "/api/code/dap/breakpoints", params={"project": code.root}).json()["files"]
    assert bps["t.c"][0]["line"] == 3 and bps["t.c"][0]["verified"] is True

    def ask(command, arguments):
        r = _as(code, "ann", "post", "/api/code/dap/request",
                json={"session": sid, "command": command, "arguments": arguments})
        assert r.status_code == 200, r.text
        return r.json()["body"]

    frames = ask("stackTrace", {"threadId": got["session"]["stopped"]["thread"]})["stackFrames"]
    assert [f["name"] for f in frames[:2]] == ["add", "main"]
    assert frames[0]["line"] == 3 and frames[0]["pantheon"] == {"path": "t.c", "inside": True}
    scopes = ask("scopes", {"frameId": frames[0]["id"]})["scopes"]
    local = next(s for s in scopes if not s.get("expensive"))
    values = {v["name"]: v["value"] for v in ask("variables", {"variablesReference": local["variablesReference"]})["variables"]}
    assert values["a"] == "2" and values["b"] == "3"
    assert ask("evaluate", {"expression": "a * b", "frameId": frames[0]["id"], "context": "watch"})["result"] == "6"
    # A step moves to the next line.
    ask("next", {})
    _poll_until(code, "ann", sid, "stopped")
    frames = ask("stackTrace", {"threadId": 1})["stackFrames"]
    assert frames[0]["line"] == 4
    ask("continue", {})
    end = _poll_until(code, "ann", sid, "ended")
    assert end["session"]["exit_code"] == 0
    assert "5" in "".join(o["text"] for o in end["output"]) or end["session"]["output_end"] >= 0


@needs_gdb
def test_another_person_cannot_reach_a_debug_session(code):
    r = _as(code, "ann", "post", "/api/code/dap/start",
            json={"project": code.root, "config": {"type": "gdb", "request": "launch",
                                                    "program": "${workspaceFolder}/t",
                                                    "stopAtEntry": True}})
    assert r.status_code == 200, r.text
    sid = r.json()["session"]["id"]
    _poll_until(code, "ann", sid, "stopped")
    for method, path, kw in (
            ("get", "/api/code/dap/poll", {"params": {"session": sid}}),
            ("post", "/api/code/dap/request", {"json": {"session": sid, "command": "stackTrace",
                                                        "arguments": {"threadId": 1}}}),
            ("post", "/api/code/dap/request", {"json": {"session": sid, "command": "evaluate",
                                                        "arguments": {"expression": "1"}}}),
            ("post", "/api/code/dap/run_to", {"json": {"session": sid, "path": "t.c", "line": 4}}),
            ("post", "/api/code/dap/stop", {"json": {"session": sid}})):
        r = _as(code, "cal", method, path, **kw)
        assert r.status_code == 404, (path, r.status_code, r.text)
    assert _as(code, "cal", "get", "/api/code/dap/sessions").json()["sessions"] == []
    # Still Ann's, still paused.
    assert _as(code, "ann", "get", "/api/code/dap/poll", params={"session": sid}).json()["session"]["status"] == "stopped"
    assert _as(code, "ann", "post", "/api/code/dap/stop", json={"session": sid}).status_code == 200


@needs_gdb
def test_the_agents_debug_tool_says_where_it_stopped_and_shares_the_breakpoints(code):
    import src.code_dap as D
    from src.agent_tools.debug_tools import run_debug
    from src.workstation_client import account_for

    async def go():
        call = lambda who, **a: run_debug(json.dumps(a), owner=who, station_workspace=code.root)  # noqa: E731
        got = await call("ann", action="break", path="t.c", line=3)
        assert got["exit_code"] == 0 and "t.c:3" in got["output"], got
        # The person's editor reads the same list.
        assert D.breakpoints(account_for("ann"), code.root)["t.c"] == [{"line": 3}]
        got = await call("ann", action="start", file="t")
        assert got["exit_code"] == 0, got
        out = got["output"]
        assert "stopped (breakpoint" in out and "t.c:3 in add" in out, out
        assert "int s = a + b;" in out and "a = 2" in out and "b = 3" in out, out
        sid = got["session"]
        got = await call("ann", action="evaluate", expression="a + b")
        assert got["output"].startswith("a + b = 5"), got
        # Nobody else's tool reaches it: not in Ann's folder, not by its id
        # from Cal's own, and not as "the newest" there either.
        other = await call("cal", action="stack", session=sid)
        assert other["exit_code"] == 1 and "session" not in other, other
        cal = code.ws.root / account_for("cal") / "proj"
        cal.mkdir(parents=True)
        mine = lambda **a: run_debug(json.dumps(a), owner="cal", station_workspace=str(cal))  # noqa: E731
        other = await mine(action="stack", session=sid)
        assert other["exit_code"] == 1 and "not one of yours" in other["error"], other
        other = await mine(action="variables")
        assert other["exit_code"] == 1 and "No debug session" in other["error"], other
        got = await call("ann", action="step_over")
        assert "t.c:4" in got["output"], got
        got = await call("ann", action="continue")
        assert "ended with exit code 0" in got["output"], got
        await D.stop_all(account_for("ann"))

    asyncio.run(go())


def test_the_debug_tool_is_asked_about_as_bash_is_and_goes_with_the_shell_switch():
    from src.agent_tools import TOOL_HANDLERS, TOOL_TAGS
    from src.tool_capabilities import capabilities_for_action, capabilities_for_tool
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS as TOOL_SCHEMAS

    assert capabilities_for_tool("debug") == capabilities_for_tool("bash")
    for a in ({"action": "start", "file": "app.py"}, {"action": "evaluate", "expression": "x"},
              {"action": "stack"}):
        assert capabilities_for_action("debug", json.dumps(a)) == capabilities_for_tool("bash")
    assert "debug" in TOOL_HANDLERS and "debug" in TOOL_TAGS
    assert any(s["function"]["name"] == "debug" for s in TOOL_SCHEMAS)
    import src.agent_loop as al
    loop = inspect.getsource(al)
    assert '\n    "debug": (' in loop   # the fenced form, for a model without native tools
    chat = (ROOT / "routes" / "chat_routes.py").read_text()
    assert '"shell_with_login", "python",\n                             "debug"}' in chat
    assert '"debug",              # `B2327`' in chat
    assert '"python", "debug"):' in loop
    ex = (ROOT / "src" / "tool_execution.py").read_text()
    assert 'elif tool == "debug":' in ex and "run_debug(content, owner=owner" in ex


def test_the_debug_tools_arguments():
    from src.agent_tools.debug_tools import command_line, parse_args
    assert parse_args('{"action": "bt"}')[0] == {"action": "stack"}
    assert parse_args({"action": "break", "path": "a.py", "line": "12", "condition": "x > 1"})[0] == \
        {"action": "break", "path": "a.py", "line": 12, "condition": "x > 1"}
    assert parse_args({"action": "break", "path": "a.py"})[1]
    assert parse_args({"action": "launch", "config": "Python: file", "args": ["-v"]})[0] == \
        {"action": "start", "config": "Python: file", "args": ["-v"]}
    assert parse_args({"action": "eval"})[1]
    assert parse_args({"action": "status", "wait": 999})[0]["wait"] == 120
    assert parse_args("not json")[1] and parse_args({"action": "rm -rf"})[1]
    assert command_line({"action": "break", "path": "a.py", "line": 3}) == "break a.py:3"


def test_gdb_is_given_its_breakpoints_before_launch_however_slow_it_is():
    """gdb runs the program the moment `launch` arrives. On a loaded machine
    its `initialized` came after the short wait other adapters get, the
    breakpoints were placed after the program had run past them, and the
    session never stopped; it is waited for as long as a start may take."""
    import src.code_dap as D
    by = {a.id: a for a in D.ADAPTERS}
    assert by["gdb"].runs_on_launch and not by["python"].runs_on_launch
    src = inspect.getsource(D.Session.begin)
    assert "START_TIMEOUT_S if self.adapter.runs_on_launch else 1.5" in src


class _Stepping:
    """Just enough of a session for `ask`: its `request` is the adapter, and
    it may stop the program (through the session's own event handler) before
    it answers, as gdb does on a loaded machine."""

    def __init__(self, stop_first: bool = False, refuse: bool = False) -> None:
        self.status, self.stops, self.seq = "stopped", 1, 0
        self.stopped = {"reason": "breakpoint", "thread": 1}
        self.stop_first, self.refuse = stop_first, refuse
        self._changed = asyncio.Condition()
        self.sent: list = []

    async def _bump(self) -> None:
        self.seq += 1

    async def request(self, command, args, timeout=0):
        import src.code_dap as D
        self.sent.append((command, self.status))
        if self.stop_first:
            await D.Session._handle(self, {"type": "event", "event": "stopped",
                                           "body": {"reason": "step", "threadId": 1}})
        if self.refuse:
            raise D.DapError(502, "The gdb debugger said: no.")
        return {}


def test_a_stop_that_comes_before_the_steps_answer_is_kept(monkeypatch):
    """Under load gdb sent `stopped` for a step before it answered the step,
    and the session was then marked running for good: the editor never showed
    the new line and the agent's tool said "running". A resume is marked
    before it is sent, so a stop that overtakes its answer stands; a refused
    one puts the session back where it was."""
    import src.code_dap as D
    fake = _Stepping(stop_first=True)
    monkeypatch.setattr(D, "session", lambda account, sid: fake)
    asyncio.run(D.ask("a", "s", "next", {}))
    assert fake.sent == [("next", "running")]
    assert fake.status == "stopped" and fake.stopped["reason"] == "step" and fake.stops == 2

    plain = _Stepping()
    monkeypatch.setattr(D, "session", lambda account, sid: plain)
    asyncio.run(D.ask("a", "s", "continue", {}))
    assert plain.status == "running" and plain.stopped == {}

    refused = _Stepping(refuse=True)
    monkeypatch.setattr(D, "session", lambda account, sid: refused)
    with pytest.raises(D.DapError):
        asyncio.run(D.ask("a", "s", "stepIn", {}))
    assert refused.status == "stopped" and refused.stopped == {"reason": "breakpoint", "thread": 1}


def test_launch_json_with_comments_is_read_and_its_variables_filled_in():
    import src.code_dap as D
    text = """{
      // The app.
      "version": "0.2.0",
      "configurations": [
        {"name": "App", "type": "debugpy", "request": "launch", "program": "${workspaceFolder}/app.py",
         "args": ["--at", "${file}", "${lineNumber}"], "env": {"HOME_IS": "${userHome}", "P": "${env:PATH}"}, },
        /* a second */ {"name": "Picked", "type": "gdb", "request": "attach", "processId": "${command:pickProcess}"},
      ],
    }"""
    doc = D.parse_jsonc(text)
    assert [c["name"] for c in doc["configurations"]] == ["App", "Picked"]
    scope = D.scope_for("/w/p", "src/x.py", 7, "/home/ann", "4321")
    app = D.substitute(doc["configurations"][0], scope)
    assert app["program"] == "/w/p/app.py" and app["args"] == ["--at", "/w/p/src/x.py", "7"]
    assert app["env"]["HOME_IS"] == "/home/ann"
    assert D.substitute(doc["configurations"][1], scope)["processId"] == "4321"
    with pytest.raises(D.DapError):
        D.substitute({"x": "${input:token}"}, scope)
    # A string that only looks like a comment stays.
    assert D.parse_jsonc('{"u": "http://x//y", "v": "/* no */"}') == {"u": "http://x//y", "v": "/* no */"}


def test_the_projects_tasks_come_from_its_own_files():
    import src.code_dap as D
    files = {
        "/p/package.json": json.dumps({"scripts": {"build": "tsc", "test": "vitest"}}),
        "/p/pnpm-lock.yaml": "x",
        "/p/Makefile": "all: build\n\nbuild:\n\tcc x.c\n.PHONY: all\nclean:\n\trm -f x\n",
        "/p/.vscode/tasks.json": '{"tasks": [{"label": "lint", "type": "shell", "command": "ruff", "args": ["check", "${workspaceFolder}"]}, // x\n]}',
    }

    class Fake:
        async def read(self, account, path, max_bytes=None):
            if path not in files:
                raise FileNotFoundError(path)
            return {"data": files[path].encode()}

    got = asyncio.run(D.tasks(Fake(), "acct", "/p"))
    by = {t["name"]: t for t in got["tasks"]}
    assert by["npm: build"]["command"] == "pnpm run build" and by["npm: test"]["detail"] == "vitest"
    assert by["make: build"]["command"] == "make build" and "make: clean" in by
    assert by["lint"]["command"] == "ruff check /p"
    assert len(by) == len(got["tasks"]), "two tasks share a name"


def test_the_window_has_the_pane_and_the_gutter():
    js = (ROOT / "static" / "js" / "codeWindow.js").read_text()
    for needle in ("createDebugPane(", "E.debugExtensions(_cm", "_debug.key(e)", "'Run task…'",
                   "_chat && _chat.handOver(text)"):
        assert needle in js, needle
    dbg = (ROOT / "static" / "js" / "codeDebug.js").read_text()
    for route in ("/api/code/dap/configs", "/api/code/dap/tasks", "/api/code/dap/breakpoints",
                  "/api/code/dap/start", "/api/code/dap/sessions", "/api/code/dap/request",
                  "/api/code/dap/poll", "/api/code/dap/run_to", "/api/code/dap/stop",
                  "/api/code/dap/processes", "/api/code/tests", "/api/code/tests/run"):
        assert route in dbg, route
    prov = (ROOT / "workstation" / "provision.sh").read_text()
    assert "gdb python3-debugpy\"" in prov
