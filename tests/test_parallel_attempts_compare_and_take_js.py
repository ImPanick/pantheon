# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P41: parallel attempts.

The plan: "One task goes to N agents or N models, each in its own git
worktree. Their diffs sit side by side with the tests run on each. The
person picks the winner or takes hunks from several. A background run keeps
going with the window closed and comes back as a branch, a draft PR and a
Board card."

The git half runs for real here: a stand-in workstation runs each command in
a scratch home, so the worktrees, branches, diffs, patches and drops are
git's own. The fleet and the board are stood in for, and the pane's pure
helpers run under node.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from src import code_attempts as AT

ROOT = Path(__file__).resolve().parents[1]
GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(not GIT, reason="git not on PATH")


class Station:
    """The workstation protocol's exec, read, write and list, on this machine."""

    def __init__(self, home: Path):
        self.home = home

    async def exec(self, account, command, shell="bash", cwd=None, timeout_s=60, env=None, stdin=None, **_):
        e = {**os.environ, "HOME": str(self.home), **(env or {}),
             "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.invalid",
             "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        p = subprocess.run(["bash", "-c", command], cwd=cwd, env=e, capture_output=True, text=True,
                           timeout=timeout_s, input=stdin)
        return {"exit_code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}

    async def read(self, account, path, max_bytes=0, **_):
        from src.workstation_client import WorkstationError
        if not Path(path).is_file():
            raise WorkstationError("not_found", "no such file")
        return {"path": path, "data": Path(path).read_bytes()}

    async def write(self, account, path, data, make_dirs=True, **_):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(data.encode() if isinstance(data, str) else bytes(data))
        return {"path": path}

    async def list(self, account, path=None, **_):
        from src.workstation_client import WorkstationError
        if not Path(path).is_dir():
            raise WorkstationError("not_found", "no such folder")
        return {"path": path, "entries": [{"path": str(p)} for p in sorted(Path(path).iterdir())]}


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                   check=True, capture_output=True)


@pytest.fixture
def world(tmp_path):
    home = tmp_path / "home"
    proj = home / "projects" / "demo"
    proj.mkdir(parents=True)
    (proj / "app.py").write_text("def greet():\n    return 'hi'\n\n\n" + "".join(f"# line {i}\n" for i in range(30))
                                 + "\ndef bye():\n    return 'bye'\n")
    _git(proj, "init", "-q", "-b", "main")
    _git(proj, "add", ".")
    _git(proj, "commit", "-q", "-m", "start")
    return Station(home), str(home), str(proj)


def run(c):
    return asyncio.run(c)


def test_a_set_makes_a_worktree_and_a_branch_for_each_attempt(world):
    st, home, proj = world
    data = run(AT.prepare(st, "a", home, "ann", proj, "Make greet louder", ["model-a", "model-b"]))
    assert [a["n"] for a in data["attempts"]] == [1, 2]
    for a in data["attempts"]:
        assert Path(a["folder"]).is_dir() and (Path(a["folder"]) / "app.py").exists()
        assert a["folder"] == f"{home}/projects/.attempts/demo-{data['id']}-{a['n']}"
        assert a["branch"] == f"pantheon/attempt-{data['id']}-{a['n']}"
    branches = subprocess.run(["git", "branch", "--list", "pantheon/*"], cwd=proj, capture_output=True, text=True).stdout
    assert branches.count("pantheon/attempt-") == 2
    assert data["base_branch"] == "main" and data["dirty"] is False
    saved = json.loads(Path(home, AT.STORE, f"{data['id']}.json").read_text())
    assert saved["prompt"] == "Make greet louder"
    assert [s["id"] for s in run(AT.listing(st, "a", home, proj))] == [data["id"]]
    assert run(AT.listing(st, "a", home, proj + "-other")) == []


@pytest.mark.parametrize("models,word", [(["one"], "2 to 4"), (["a"] * 5, "2 to 4"), ("a", "list")])
def test_a_set_has_two_to_four_attempts(world, models, word):
    st, home, proj = world
    with pytest.raises(AT.AttemptError) as e:
        run(AT.prepare(st, "a", home, "ann", proj, "x", models))
    assert word in e.value.message


def test_a_project_with_no_git_or_no_commit_is_told_why(world, tmp_path):
    st, home, _proj = world
    plain = Path(home) / "projects" / "plain"
    plain.mkdir()
    with pytest.raises(AT.AttemptError) as e:
        run(AT.prepare(st, "a", home, "ann", str(plain), "x", ["a", "b"]))
    assert "not a git repository" in e.value.message
    _git(plain, "init", "-q")
    with pytest.raises(AT.AttemptError) as e:
        run(AT.prepare(st, "a", home, "ann", str(plain), "x", ["a", "b"]))
    assert "Commit once first" in e.value.message


def _work(data):
    one, two = (Path(a["folder"]) for a in data["attempts"][:2])
    (one / "app.py").write_text((one / "app.py").read_text().replace("return 'hi'", "return 'HI!'"))
    (one / "notes.md").write_text("Made it louder.\n")
    (two / "app.py").write_text((two / "app.py").read_text().replace("return 'bye'", "return 'Bye now'")
                                .replace("return 'hi'", "return 'hello'"))


def test_an_attempts_change_counts_new_files_and_splits_into_hunks(world):
    st, home, proj = world
    data = run(AT.prepare(st, "a", home, "ann", proj, "x", ["a", "b"]))
    _work(data)
    got = run(AT.changes(st, "a", data, 1, full=True))
    assert {f["path"] for f in got["files"]} == {"app.py", "notes.md"}
    assert got["added"] == 2 and got["removed"] == 1
    two = run(AT.changes(st, "a", data, 2, full=True))
    app = next(f for f in two["diff"] if f["path"] == "app.py")
    assert len(app["hunks"]) == 2                       # greet's and bye's, far apart


def test_taking_a_whole_attempt_and_a_hunk_from_another(world):
    st, home, proj = world
    data = run(AT.prepare(st, "a", home, "ann", proj, "x", ["a", "b"]))
    _work(data)
    marks = []

    async def mark():
        marks.append(1)
        return {"id": "cp1"}
    got = run(AT.take(st, "a", home, data, {1: None}, checkpoint=mark))
    assert got["applied"] and got["undo"] == {"id": "cp1"} and marks == [1]
    text = Path(proj, "app.py").read_text()
    assert "return 'HI!'" in text and Path(proj, "notes.md").read_text() == "Made it louder.\n"
    # bye's hunk from attempt 2 only: greet's would clash with what was just taken.
    two = run(AT.changes(st, "a", data, 2, full=True))
    bye = next(h for f in two["diff"] for h in f["hunks"] if "Bye now" in "\n".join(h["lines"]))
    run(AT.take(st, "a", home, data, {2: [bye["id"]]}))
    text = Path(proj, "app.py").read_text()
    assert "return 'Bye now'" in text and "return 'HI!'" in text and "hello" not in text
    saved = json.loads(Path(home, AT.STORE, f"{data['id']}.json").read_text())
    assert [a["taken"] for a in saved["attempts"]] == [True, True]


def test_a_take_that_clashes_changes_nothing(world):
    st, home, proj = world
    data = run(AT.prepare(st, "a", home, "ann", proj, "x", ["a", "b"]))
    _work(data)
    run(AT.take(st, "a", home, data, {1: None}))
    before = Path(proj, "app.py").read_text()
    with pytest.raises(AT.AttemptError) as e:
        run(AT.take(st, "a", home, data, {2: None}))
    assert e.value.status == 409 and "don't apply" in e.value.message
    assert Path(proj, "app.py").read_text() == before


def test_dropping_an_attempt_takes_its_folder_and_branch(world):
    st, home, proj = world
    data = run(AT.prepare(st, "a", home, "ann", proj, "x", ["a", "b", "c"]))
    _work(data)
    two = data["attempts"][1]
    data["attempts"][2]["published"] = {"url": "https://example.invalid/pr/1"}
    got = run(AT.drop(st, "a", home, data, 2))
    assert not Path(two["folder"]).exists()
    branches = subprocess.run(["git", "branch", "--list", "pantheon/*"], cwd=proj, capture_output=True, text=True).stdout
    assert two["branch"] not in branches
    assert [a["n"] for a in got["set"]["attempts"]] == [1, 3]
    run(AT.drop(st, "a", home, got["set"]))
    branches = subprocess.run(["git", "branch", "--list", "pantheon/*"], cwd=proj, capture_output=True, text=True).stdout
    assert branches.strip().endswith(f"pantheon/attempt-{data['id']}-3")      # a published one keeps its branch
    assert not Path(home, AT.STORE, f"{data['id']}.json").exists()
    with pytest.raises(AT.AttemptError):
        run(AT.load(st, "a", home, data["id"]))


def test_each_agent_is_told_its_folder_is_its_own_and_not_to_commit():
    text = AT.brief("Fix the login", 2, 3, "/h/projects/.attempts/x-1-2")
    assert text.startswith("Fix the login")
    assert "attempt 2 of 3" in text and "/h/projects/.attempts/x-1-2" in text and "Don't commit or push" in text


def test_the_agents_go_to_the_fleet_on_their_models_in_their_folders(world, monkeypatch):
    st, home, proj = world
    data = run(AT.prepare(st, "a", home, "ann", proj, "Make greet louder", ["model-a", "model-b"]))
    from src import code_children as CC
    calls = []

    class Child:
        def __init__(self, i):
            self.id = f"t{i}"

    def hand_off(db, owner, session_id, **kw):
        calls.append((owner, session_id, kw))
        if len(calls) == 2:
            raise CC.ChildRefused("Too many at once.")
        return Child(len(calls)), f"run{len(calls)}", ""
    monkeypatch.setattr(CC, "hand_off", hand_off)
    runs = AT.start_agents(None, "ann", data, "chat-1")
    assert runs == ["run1", None]
    assert [c[2]["model"] for c in calls] == ["model-a", "model-b"]
    assert [c[2]["workspace"] for c in calls] == [a["folder"] for a in data["attempts"]]
    assert all(c[2]["agent"] == "general" and c[1] == "chat-1" for c in calls)
    assert data["attempts"][0]["child"] == "t1" and data["attempts"][1]["why"] == "Too many at once."


def test_the_set_gets_a_card_and_the_card_gets_the_pull_request(monkeypatch):
    from src.boards import plans as BP
    from src.boards import service as S
    seen = {}

    class Board:
        id = "b1"

    class Card:
        id = "c1"
    monkeypatch.setattr(BP, "board_for_project", lambda db, actor, project, make=True: Board())

    def add_card(db, actor, board_id, **kw):
        seen["add"] = (actor.person, board_id, kw)
        return Card()
    monkeypatch.setattr(S, "add_card", add_card)
    monkeypatch.setattr(S, "update_card", lambda db, actor, card_id, fields: seen.setdefault("update", (card_id, fields)))
    data = {"id": "0a1b2c3d", "project": "/h/projects/demo", "prompt": "Make it louder", "base": "abc1234def",
            "attempts": [{"n": 1, "model": "m1", "branch": "pantheon/attempt-0a1b2c3d-1",
                          "published": {"url": "https://github.com/o/r/pull/9"}}, {"n": 2, "model": "m2"}]}
    assert AT.card_for(None, "ann", data) == "c1"
    person, board, kw = seen["add"]
    assert person == "ann" and board == "b1" and kw["source"] == "ide" and kw["source_ref"] == "attempts:0a1b2c3d"
    assert kw["title"] == "Attempts: Make it louder" and "m1, m2" in kw["body"]
    data["card"] = "c1"
    AT.card_published(None, "ann", data, 1)
    assert seen["update"] == ("c1", {"branch": "pantheon/attempt-0a1b2c3d-1", "pr_url": "https://github.com/o/r/pull/9"})


def test_a_pull_request_can_be_opened_as_a_draft(monkeypatch):
    from src import paced_http
    from src.agent_tools import git_tools as GT
    sent = []

    class R:
        status_code = 201

        def json(self):
            return {"html_url": "https://github.com/o/r/pull/9", "number": 9}

    async def post(url, headers=None, json=None, **_):
        sent.append((url, json))
        return R()
    monkeypatch.setattr(paced_http, "post", post)
    args, problem = GT.parse_args({"action": "pull_request", "title": "Louder", "branch": "b", "base": "main", "draft": True})
    assert problem is None and args["draft"] is True
    got = asyncio.run(GT._open_pull_request(args, None, "/x", "https://github.com/o/r.git", "github.com", "tok"))
    assert got["url"] == "https://github.com/o/r/pull/9" and sent[-1][1]["draft"] is True
    asyncio.run(GT._open_pull_request(args, None, "/x", "https://gitlab.com/o/r.git", "gitlab.com", "tok"))
    assert sent[-1][1]["title"] == "Draft: Louder"
    plain, _ = GT.parse_args({"action": "pull_request", "title": "Louder", "branch": "b", "base": "main"})
    asyncio.run(GT._open_pull_request(plain, None, "/x", "https://github.com/o/r.git", "github.com", "tok"))
    assert "draft" not in sent[-1][1]


def test_the_routes_and_the_tab_are_wired():
    text = (ROOT / "routes" / "code_routes.py").read_text()
    for route in ('@router.get("/attempts")', '@router.post("/attempts")', '@router.get("/attempts/diff")',
                  '@router.post("/attempts/test")', '@router.post("/attempts/take")',
                  '@router.post("/attempts/publish")', '@router.post("/attempts/drop")'):
        assert route in text, route
    win = (ROOT / "static" / "js" / "codeWindow.js").read_text()
    assert "import { createAttemptsView } from './codeAttempts.js'" in win
    assert "['Try several ways (parallel attempts)…', '', () => _openAttempts(true)]" in win
    assert "/^(preview|timeline|refactor|design|attempts):/" in win


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_tab_says_each_attempts_size_and_tests_and_builds_its_picks(tmp_path):
    shutil.copy(ROOT / "static" / "js" / "codeAttempts.js", tmp_path / "codeAttempts.js")
    (tmp_path / "run.mjs").write_text(r"""
import { sizeOf, testsOf, picksFrom } from './codeAttempts.js';
console.log(JSON.stringify({
  none: sizeOf({ file_count: 0 }), some: sizeOf({ file_count: 3, added: 12, removed: 4 }), one: sizeOf({ file_count: 1, added: 1, removed: 0 }),
  notRun: testsOf({}), ran: testsOf({ tests: { counts: { passed: 10, failed: 2, skipped: 1 } } }),
  err: testsOf({ tests: { error: 'No tests found.' } }),
  whole: picksFrom(null, 2), hunks: picksFrom({ 1: new Set(['a', 'b']), 2: new Set() }),
}));
""")
    done = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got["none"] == "No change yet" and got["some"] == "+12 −4 in 3 files" and got["one"] == "+1 −0 in 1 file"
    assert got["notRun"] == "Tests not run" and got["ran"] == "10 passed, 2 failed, 1 skipped" and got["err"] == "No tests found."
    assert got["whole"] == {"2": None} and got["hunks"] == {"1": ["a", "b"]}
