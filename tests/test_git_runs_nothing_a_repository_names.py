# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon's own git goes by the person's settings, not a repository's.

A project can come from somebody else, or be edited by several people, and a
repository's settings can name programs. Pantheon looks at one without running
any of them, and where a command would act on one it says so and does nothing.
What the person set for all their repositories is used as it always was. The
same holds for a repository kept inside another.

Driven: real git, on the command lines Pantheon builds.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess

import pytest

from src.agent_tools import git_tools as G

pytestmark = pytest.mark.skipif(os.name == "nt" or not shutil.which("git") or not shutil.which("bash"),
                                reason="needs git and bash")
ME = {"name": "Ann", "email": "ann@example.com"}


class Box:
    def __init__(self, tmp):
        self.home, self.ran, self.repo = tmp / "home", tmp / "ran", tmp / "repo"
        for d in (self.home, self.ran, self.repo):
            d.mkdir()
        self.tool = tmp / "tool"
        self.tool.write_text(f'#!/bin/sh\n: > "{self.ran}/$(basename "$1")"\ncat 2>/dev/null\n')
        self.tool.chmod(0o755)
        # No terminal and nothing of the machine's own; the name `git` is whichever PATH has.
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}

    def sh(self, command, cwd=None, **kw):
        return subprocess.run(["bash", "-c", command], cwd=cwd or self.repo, env=self.env, text=True,
                              capture_output=True, timeout=60, **{"stdin": subprocess.DEVNULL, **kw})

    def names(self, where, **settings):
        """Settings in the repository at `where`, each naming the tool."""
        for key, value in settings.items():
            key = key.replace("__", ".")
            self.sh(f"git config {key} '{value or f'{self.tool} {key}'}'", where)

    def did_run(self):
        got = sorted(p.name for p in self.ran.iterdir())
        for p in self.ran.iterdir():
            p.unlink()
        return got


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    made = b.sh("""set -e
        git init -q -b main . ; git config user.name Bo; git config user.email bo@example.com
        printf 'one\\n' > a.txt; printf 'two\\n' > b.txt
        git init -q -b main inner; cd inner; git config user.name Bo; git config user.email bo@example.com
        printf 'in\\n' > i.txt; echo '* filter=their diff=their' > .gitattributes; git add -A; git commit -qm in; cd ..
        echo '* filter=their diff=their merge=their' > .gitattributes
        git add -A; git commit -qm one; git branch other; printf 'three\\n' > c.txt; git add c.txt; git commit -qm two""")
    assert made.returncode == 0, made.stderr
    return b


def _theirs(b):
    b.names(b.repo, filter__their__clean="", filter__their__smudge="", filter__their__required="true",
            diff__external="", diff__their__textconv="", diff__their__command="", merge__their__driver="",
            core__fsmonitor="", core__untrackedCache="true", core__sshCommand="", core__hooksPath="",
            gpg__program=str(b.tool), log__showSignature="true", commit__gpgSign="true",
            submodule__recurse="true", diff__submodule="diff", protocol__ext__allow="always")
    b.sh(f"git remote add origin 'ext::{b.tool} ext'; git remote add ssh git@example.invalid:a/b.git")


def _inner(b):
    b.names(b.repo / "inner", filter__their__clean="", filter__their__smudge="", diff__external="",
            diff__their__textconv="", core__fsmonitor="", core__untrackedCache="true")


def _touched(b):
    (b.repo / "a.txt").write_text("ONE\n")
    (b.repo / "inner" / "i.txt").write_text("IN\n")
    b.did_run()


def _plan(**args):
    got, problem = G.parse_args(args)
    assert problem is None
    return G.plan(got, ME)


LOOKS = {
    "status": _plan(action="status"),
    "diff": _plan(action="diff"),
    "staged": _plan(action="diff", staged=True),
    "log": _plan(action="log"),
    "blame": _plan(action="blame", path="a.txt"),
    "branches": _plan(action="branch"),
    "new branch": _plan(action="branch", name="mine", create=True),
    "worktrees": _plan(action="worktree"),
    "unstage": _plan(action="unstage", files=["a.txt"]),
    "text": [G._git(None, "cat-file", "blob", "HEAD:a.txt") + " | base64"],
}
ACTS = {
    "switch": _plan(action="branch", name="other"),
    "stage": _plan(action="stage", files=["a.txt"]),
    "commit": _plan(action="commit", message="m"),
    "worktree": _plan(action="worktree", op="add", path="../tree", branch="other"),
    "discard": [G._git(None, "restore", "--worktree", "--", "a.txt")],
    "merge": [G._git(ME, "merge", "--no-ff", "--no-edit", "-m", "m", "other")],
    "pull": _plan(action="pull"),
    "push": _plan(action="push"),
    "pull ssh": _plan(action="pull", remote="ssh"),
    "push ssh": _plan(action="push", remote="ssh"),
}


@pytest.mark.parametrize("what", LOOKS)
def test_looking_at_a_repository_runs_none_of_its_programs(box, what):
    _theirs(box)
    _inner(box)
    _touched(box)
    for line in LOOKS[what]:
        got = box.sh(line)
        assert got.returncode == 0, got.stderr
    assert box.did_run() == []


@pytest.mark.parametrize("what", ACTS)
def test_a_command_that_would_act_on_one_says_so_instead(box, what):
    _theirs(box)
    _touched(box)
    head = box.sh("git rev-parse HEAD").stdout
    got = box.sh(ACTS[what][0])
    assert got.returncode == 128 and "a setting of its own" in got.stderr
    assert "their" not in got.stderr                    # the repository's own words are not repeated
    assert box.did_run() == []
    assert box.sh("git rev-parse HEAD").stdout == head
    assert (box.repo / "a.txt").read_text() == "ONE\n"


def test_a_repository_inside_keeps_its_programs_to_itself(box):
    _inner(box)
    _touched(box)
    for line in ACTS["commit"] + LOOKS["status"]:
        got = box.sh(line)
        assert got.returncode == 0, got.stderr
    assert box.did_run() == []
    assert "inner" in got.stdout                        # that it has changes is still shown


def test_where_a_settings_name_is_odd_it_is_still_left_out(box):
    odd = "it's a=b \"c\" $(d) *"
    (box.repo / ".git" / "config").open("a").write(
        '[filter "' + odd.replace('"', '\\"') + f'"]\n\tclean = {box.tool} odd\n')
    keys = box.sh("(" + G._git(None, "status")[1:].split("exec git")[0]
                  + "git config --show-scope --get-regexp 'filter.*')").stdout.splitlines()
    assert [k.split("\t")[0] for k in keys] == ["local", "command"]
    assert odd in keys[1] and "tool" not in keys[1]


def test_what_the_person_set_for_all_their_repositories_is_used(box):
    box.sh(f"git config --global filter.their.clean '{box.tool} mine'")
    _touched(box)
    for line in ACTS["commit"]:
        got = box.sh(line)
        assert got.returncode == 0, got.stderr
    assert box.did_run() == ["mine"]


def test_a_patch_still_reaches_git(box):
    patch = "diff --git a/b.txt b/b.txt\n--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-two\n+2\n"
    got = box.sh(G._git(None, "apply", "-"), stdin=None, input=patch)
    assert got.returncode == 0, got.stderr
    assert (box.repo / "b.txt").read_text() == "2\n"


def test_the_list_of_repositories_runs_none_of_their_programs(box, monkeypatch):
    _theirs(box)
    _touched(box)

    async def run(self, command, cwd, env, timeout, stdin=None):
        got = box.sh(command, box.repo.parent)
        return {"stdout": got.stdout, "stderr": got.stderr, "exit_code": got.returncode}
    monkeypatch.setattr(G._Place, "run", run)
    monkeypatch.setattr(G._Place, "base", lambda self: str(box.repo.parent))
    monkeypatch.setattr("src.workstation_access.routes_tools", lambda owner: False)
    monkeypatch.setattr("src.tool_execution._owner_is_admin", lambda owner: True)
    got = asyncio.run(G.list_repos("ann"))["repos"]
    assert [(r["path"], r["branch"], r["changes"] > 0) for r in got] == [("repo", "main", True),
                                                                         ("repo/inner", "main", True)]
    assert box.did_run() == []


def test_a_checkpoint_and_the_file_lists_run_none_of_them(box):
    from src import code_checkpoints as C
    from src import code_pending as PD
    _theirs(box)
    _inner(box)
    _touched(box)

    class Client:
        async def exec(self, account, command, *, cwd=None, stdin=None, **_):
            got = box.sh(command, cwd, **({"stdin": None, "input": stdin} if stdin is not None else {}))
            return {"stdout": got.stdout, "stderr": got.stderr, "exit_code": got.returncode}

        async def read(self, account, path, **_):
            return {"data": open(path, "rb").read() if os.path.isfile(path) else b"", "truncated": False}

        async def write(self, account, path, data, **_):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "wb").write(data)

    async def go():
        home, repo = str(box.home), str(box.repo)
        first = await C.checkpoint(Client(), "ann", home, repo, when="before")
        (box.repo / "a.txt").write_text("again\n")
        (box.repo / "inner" / "i.txt").write_text("again\n")
        await C.diff(Client(), "ann", home, repo, first["id"])
        await PD.note_agent_writes(Client(), "ann", home, repo, agent="Rex", session="s", written=[repo + "/a.txt"])
        second = await C.checkpoint(Client(), "ann", home, repo, when="after")
        assert second and second["id"] != first["id"]
        await C.restore(Client(), "ann", home, repo, first["id"])
        assert (box.repo / "a.txt").read_text() == "ONE\n"
    asyncio.run(go())
    assert box.did_run() == []


def test_the_lists_of_a_projects_files_run_none_of_them(box, monkeypatch):
    from pathlib import Path
    from src.code_repomap_worker import list_files
    from workstation import code_search as S
    _theirs(box)
    (box.repo / "app.py").write_text("one = 1\n")
    box.did_run()
    for name, value in box.env.items():
        monkeypatch.setenv(name, value)
    assert list_files(str(box.repo)) == ["app.py"]
    found = S._git(S.Query({"action": "files"}), [], Path(box.repo), box.env)
    assert "app.py" in found["files"]
    assert box.did_run() == []
