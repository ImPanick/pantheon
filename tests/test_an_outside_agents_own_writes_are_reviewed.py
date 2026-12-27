# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2943`. What an outside agent changes waits for Accept or Deny however it
changed it.

Claude Agent and Codex write files with their own tools. The pending list was
filled from the one call that asks the client to write (`fs/write_text_file`),
which they never make, so their work landed in the project with nothing to
accept or deny. Driven here through the real routes and a real workstation,
with a stand-in agent that works as they do (`helpers/fake_acp_own_tools.py`).
"""
import json
import pathlib
import time

import pytest

from tests.test_accept_or_deny_what_an_agent_wrote import (  # noqa: F401  (code, _fresh: fixtures)
    APP, _agent_edit, _as, _pending, _project, _read, _fresh, code)

HELPER = pathlib.Path(__file__).with_name("helpers") / "fake_acp_own_tools.py"
COMMAND = {"claude": "claude-agent-acp", "codex": "codex-acp", "gemini": "gemini"}


class Agent:
    def __init__(self, code, root, agent="claude", modes=None):   # noqa: F811
        self.c, self.root = code.client, root
        self.bin = pathlib.Path(root).parents[1] / ".local" / "bin"
        self.bin.mkdir(parents=True, exist_ok=True)
        exe = self.bin / COMMAND[agent]
        exe.write_text(HELPER.read_text())
        exe.chmod(0o755)
        if modes is not None:
            (self.bin / "acp-modes.json").write_text(json.dumps(modes))
        from src import code_acp
        code_acp._FOUND.clear()
        got = self.c.post("/api/code/acp/start", headers=_as("ann"), json={"project": root, "agent": agent})
        assert got.status_code == 200, got.text
        self.sid, self.seen = got.json()["session"]["id"], 0

    def say(self, *steps):
        got = self.c.post("/api/code/acp/prompt", headers=_as("ann"),
                          json={"session": self.sid, "text": json.dumps(steps)})
        assert got.status_code == 200, got.text

    def until(self, kind, timeout=30.0):
        end, all_seen = time.monotonic() + timeout, []
        while time.monotonic() < end:
            got = self.c.get("/api/code/acp/poll", headers=_as("ann"),
                             params={"session": self.sid, "since": self.seen, "wait_ms": 500})
            assert got.status_code == 200, got.text
            got = got.json()
            self.seen = got["next"]
            all_seen += got["events"]
            if any(e["type"] == kind for e in got["events"]):
                return all_seen
        raise AssertionError(f"no {kind}: {all_seen}")

    def turn(self, *steps):
        self.say(*steps)
        return self.until("turn_end")

    def modes_set(self):
        f = self.bin / "acp-mode-set"
        return f.read_text().split() if f.exists() else []


@pytest.fixture(autouse=True)
def _nobody_running():
    from src import code_acp
    code_acp._SESSIONS.clear()
    yield
    code_acp._SESSIONS.clear()


def _listed(code, root):   # noqa: F811
    return {f["path"]: f for f in _pending(code.client, "ann", root)["files"]}


def test_a_file_it_writes_itself_waits_for_accept_or_deny(code):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a = Agent(code, root)
    events = a.turn(["write", "app.py", APP.replace("return 1", "return 2")],
                    ["write", "new/one.py", "x = 1\n"], ["quiet", "said_nothing.py", "y = 1\n"])
    got = _listed(code, root)
    assert sorted(got) == ["app.py", "new/one.py", "said_nothing.py"]
    assert got["app.py"]["base"] == APP and got["app.py"]["agents"] == ["acp:claude"]
    assert got["new/one.py"]["new"] and got["new/one.py"]["base"] == ""
    assert {e["path"] for e in events if e["type"] == "wrote"} == set(got), "the window reads them again"


def test_the_list_fills_while_it_is_still_working(code):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a = Agent(code, root)
    a.say(["write", "app.py", "one = 1\n"], ["wait", "go"])
    a.until("wrote")
    assert sorted(_listed(code, root)) == ["app.py"]
    (pathlib.Path(root) / "go").write_text("")
    a.until("turn_end")


def test_its_two_ways_of_writing_do_not_hide_each_other(code, monkeypatch):   # noqa: F811
    """Its own write, then one it asks the client for: the second takes a
    checkpoint first, which used to take the first in as already there."""
    monkeypatch.setattr("src.code_acp.judge", lambda *_a: ("allow", ""))
    root = _project("ann", {"app.py": APP})
    Agent(code, root).turn(["quiet", "app.py", "one = 1\n"], ["client", "b.py", "b = 1\n"])
    assert sorted(_listed(code, root)) == ["app.py", "b.py"]


def test_pantheons_own_agent_beside_it_does_not_hide_its_work(code):   # noqa: F811
    root = _project("ann", {"app.py": APP, "b.py": "b = 1\n"})
    a = Agent(code, root)
    a.say(["quiet", "app.py", "one = 1\n"], ["quiet", "ready", "x"], ["wait", "go"])
    while not (pathlib.Path(root) / "ready").exists():
        time.sleep(0.02)

    # In the server's own loop, as its tools run there.
    async def edit():
        from src.agent_tools.workstation_tools import run_in_workstation
        return await run_in_workstation("edit_file", json.dumps(
            {"path": "b.py", "old_string": "b = 1", "new_string": "b = 2"}),
            owner="ann", session_id="chat-1", workspace=root)
    _d, result = code.client.portal.call(edit)
    assert not result.get("error"), result
    (pathlib.Path(root) / "go").write_text("")
    a.until("turn_end")
    got = _listed(code, root)
    assert got["app.py"]["agents"] == ["acp:claude"] and got["app.py"]["base"] == APP
    assert got["b.py"]["agents"] == ["chat"]


def test_what_the_person_saves_meanwhile_is_not_its_work(code):   # noqa: F811
    root = _project("ann", {"app.py": APP, "mine.py": "m = 1\n"})
    a = Agent(code, root)
    a.say(["quiet", "app.py", "one = 1\n"], ["quiet", "ready", "x"], ["wait", "go"])
    while not (pathlib.Path(root) / "ready").exists():
        time.sleep(0.02)
    got = code.client.post("/api/code/file", headers=_as("ann"),
                           json={"project": root, "path": "mine.py", "text": "m = 2\n"})
    assert got.status_code == 200, got.text
    (pathlib.Path(root) / "go").write_text("")
    a.until("turn_end")
    listed = _listed(code, root)
    assert "app.py" in listed and "mine.py" not in listed
    # And what they changed between two messages is theirs too.
    code.client.post("/api/code/file", headers=_as("ann"),
                     json={"project": root, "path": "mine.py", "text": "m = 3\n"})
    a.turn(["write", "app.py", "one = 2\n"])
    assert "mine.py" not in _listed(code, root)


def test_an_accepted_file_comes_back_with_only_the_new_change(code):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a = Agent(code, root)
    a.turn(["write", "app.py", "one = 1\n"])
    code.client.post("/api/code/pending/accept", headers=_as("ann"), json={"project": root, "paths": ["app.py"]})
    assert _listed(code, root) == {}
    a.turn(["write", "app.py", "one = 1\ntwo = 2\n"])
    assert _listed(code, root)["app.py"]["base"] == "one = 1\n"


def test_a_second_change_to_a_listed_file_tells_the_window(code):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a = Agent(code, root)
    a.turn(["write", "app.py", "one = 1\n"])
    assert "changed" in {e["type"] for e in a.turn(["write", "app.py", "one = 2\n"])}
    assert _listed(code, root)["app.py"]["base"] == APP


def test_what_a_command_generates_is_not_a_change_to_review(code):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    Agent(code, root).turn(["quiet", "__pycache__/app.pyc", "x"], ["quiet", "node_modules/a/i.js", "x"])
    assert _listed(code, root) == {}


@pytest.mark.parametrize("how", ["crash", "stop"])
def test_work_it_left_halfway_is_reviewed_too(code, how):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a = Agent(code, root)
    if how == "crash":
        a.say(["quiet", "app.py", "one = 1\n"], ["die"])
        a.until("ended")
    else:
        a.say(["quiet", "app.py", "one = 1\n"], ["quiet", "ready", "x"], ["wait", "never"])
        while not (pathlib.Path(root) / "ready").exists():
            time.sleep(0.02)
        got = code.client.post("/api/code/acp/stop", headers=_as("ann"), json={"session": a.sid})
        assert got.status_code == 200, got.text
    assert "app.py" in _listed(code, root)


def _modes(current, *ids, **more):
    return {"modes": {"currentModeId": current, "availableModes": [{"id": i, "name": i} for i in ids]}, **more}


@pytest.mark.parametrize("agent,modes,put_in", [
    # Codex's four and Claude Agent's five, as their ACP adapters list them.
    ("codex", _modes("agent", "read-only", "workspace-write", "agent", "agent-full-access"), ["read-only"]),
    ("claude", _modes("auto", "auto", "default", "acceptEdits", "plan", "bypassPermissions"), ["default"]),
    ("claude", _modes("default", "default", "acceptEdits"), []),
    ("gemini", _modes("yolo", "default", "autoEdit", "yolo"), ["default"]),
    ("gemini", {}, []),
    ("codex", _modes("agent", "read-only", "agent", refuses=True), ["read-only"]),
])
def test_it_is_put_in_the_mode_that_asks_first(code, agent, modes, put_in):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a = Agent(code, root, agent, modes)
    assert a.modes_set() == put_in
    a.turn(["write", "app.py", "one = 1\n"])
    assert "app.py" in _listed(code, root)


# ── with others at work in the project ──────────────────────────────────────


def _busy(root, a):
    """In the middle of a message, with a write of its own nobody was told of."""
    a.say(["quiet", "app.py", "one = 1\n"], ["quiet", "ready", "x"], ["wait", "go"])
    while not (pathlib.Path(root) / "ready").exists():
        time.sleep(0.02)


def _finish(root, a):
    (pathlib.Path(root) / "go").write_text("")
    a.until("turn_end")


def _post(code, route, **body):   # noqa: F811
    got = code.client.post(f"/api/code/{route}", headers=_as("ann"), json=body)
    assert got.status_code == 200, got.text
    return got.json()


def test_a_mark_anyone_else_makes_does_not_take_its_work_in(code):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a = Agent(code, root)
    _busy(root, a)
    _post(code, "checkpoints", project=root, session="chat-9", message=1, label="hi")
    _finish(root, a)
    assert _listed(code, root)["app.py"]["agents"] == ["acp:claude"]


def test_a_second_outside_agent_does_not_take_its_work_in(code):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a, b = Agent(code, root), Agent(code, root, agent="gemini")
    _busy(root, a)
    b.turn(["write", "other.py", "z = 1\n"])
    _finish(root, a)
    got = _listed(code, root)
    assert got["app.py"]["agents"] == ["acp:claude"] and got["other.py"]["agents"] == ["acp:gemini"]


def test_two_at_work_at_once_do_not_wait_for_each_other_forever(code):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a, b = Agent(code, root), Agent(code, root, agent="gemini")
    a.say(*[["write", f"a{n}.py", "x = 1\n"] for n in range(6)])
    b.say(*[["write", f"b{n}.py", "x = 1\n"] for n in range(6)])
    _post(code, "checkpoints", project=root, label="mine")
    a.until("turn_end")
    b.until("turn_end")
    assert set(_listed(code, root)) == {f"{w}{n}.py" for w in "ab" for n in range(6)}


@pytest.mark.parametrize("what", ["symbol", "new", "rename", "delete", "restore"])
def test_whatever_the_person_does_in_the_window_is_theirs(code, what):   # noqa: F811
    root = _project("ann", {"app.py": APP, "mine.py": "m = 1\n"})
    a = Agent(code, root)
    first = _post(code, "checkpoints", project=root, label="first")["checkpoint"]
    if what == "restore":
        _post(code, "file", project=root, path="mine.py", text="m = 2\n")
    _busy(root, a)
    if what == "symbol":
        _post(code, "lsp/apply", project=root, label="rename", files={"mine.py": [
            {"range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}}, "newText": "k"}]})
    elif what == "new":
        _post(code, "entry", project=root, action="new_file", path="fresh.py")
    elif what == "rename":
        _post(code, "entry", project=root, action="rename", path="mine.py", to="yours.py")
    elif what == "delete":
        _post(code, "entry", project=root, action="delete", path="mine.py")
    else:
        _post(code, "checkpoints/restore", project=root, to=first["id"], paths=["mine.py"])
        assert (pathlib.Path(root) / "mine.py").read_text() == "m = 1\n"
    _finish(root, a)
    assert set(_listed(code, root)) - {"ready", "go"} == {"app.py"}


def test_what_it_writes_as_the_person_saves_is_still_its_own(code):   # noqa: F811
    root = _project("ann", {"app.py": APP, "mine.py": "m = 1\n"})
    a = Agent(code, root)
    _busy(root, a)
    from src import code_acp
    account = next(iter(code_acp._SESSIONS))[0]

    async def save():
        async with code_acp.person_write(account, root, root + "/mine.py"):
            (pathlib.Path(root) / "mine.py").write_text("m = 2\n")
            (pathlib.Path(root) / "same_moment.py").write_text("a = 1\n")
    code.client.portal.call(save)
    _finish(root, a)
    got = _listed(code, root)
    assert "same_moment.py" in got and "mine.py" not in got


@pytest.mark.parametrize("who", ["its review", "the person's mark", "its write through the client"])
def test_a_file_written_while_the_project_is_marked_is_listed(code, who):   # noqa: F811
    """What a mark finds is listed, then recorded. A file written between the two
    was recorded and never listed: it stayed, with nothing to accept or deny."""
    root = _project("ann", {"app.py": APP})
    a = Agent(code, root)
    _busy(root, a)
    from src import code_acp, code_pending
    s = next(iter(code_acp._SESSIONS.values()))
    real, n = code_pending.note_agent_writes, []

    async def and_meanwhile(*args, **kw):
        got = await real(*args, **kw)
        n.append(1)
        (pathlib.Path(root) / f"meanwhile{len(n)}.py").write_text("x = 1\n")
        return got
    code_pending.note_agent_writes = and_meanwhile
    try:
        if who == "its review":
            code.client.portal.call(s.review)
        elif who == "the person's mark":
            _post(code, "checkpoints", project=root, label="mine")
        else:
            code.client.portal.call(lambda: s._checkpoint("before", its=True))
    finally:
        code_pending.note_agent_writes = real
    _finish(root, a)
    assert n and set(_listed(code, root)) >= {"app.py"} | {f"meanwhile{k + 1}.py" for k in range(len(n))}


def test_what_cannot_be_listed_is_not_recorded_and_is_listed_later(code):   # noqa: F811
    root = _project("ann", {"app.py": APP})
    a = Agent(code, root)
    _busy(root, a)
    from src import code_acp, code_pending
    s = next(iter(code_acp._SESSIONS.values()))
    real = code_pending.note_agent_writes

    async def full(*_a, **_k):
        raise OSError("disk full")
    code_pending.note_agent_writes = full
    try:
        code.client.portal.call(s.review)
    finally:
        code_pending.note_agent_writes = real
    _finish(root, a)
    assert "app.py" in _listed(code, root)


def test_two_first_marks_of_a_project_wait_for_each_other(tmp_path):
    """Two agents started together on a new project: the second found the shadow
    repository half set up, its first mark failed, and nothing it wrote in that
    message was reviewed."""
    import asyncio
    import subprocess

    from src import code_checkpoints as C
    root, home = tmp_path / "p", tmp_path / "home"
    root.mkdir(), home.mkdir()
    (root / "app.py").write_text(APP)
    busy = []

    class Client:
        async def exec(self, account, command, *, cwd=None, stdin=None, **_):
            busy.append(1)
            assert len(busy) == 1, "one command at a time in a project's shadow repository"
            await asyncio.sleep(0.02)
            got = await asyncio.to_thread(subprocess.run, ["bash", "-c", command], cwd=cwd, text=True,
                                          input=stdin, capture_output=True)
            busy.pop()
            return {"stdout": got.stdout, "stderr": got.stderr, "exit_code": got.returncode}

    async def go():
        return await asyncio.gather(*[C.checkpoint(Client(), "ann", str(home), str(root), when="before", force=True)
                                      for _ in range(3)])
    assert len({row["id"] for row in asyncio.run(go())}) == 3
