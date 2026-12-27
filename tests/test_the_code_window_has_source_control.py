# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2324` (`code-ide` P5) — the Code window's Source Control view, and the
agent's own `git` actions beside it.

The real routes through `TestClient`, against a real workstation daemon and
real git. Pinned:

  * the changed files come back as the project names them, staged and not,
    untracked and renamed, with the branch;
  * the gutter's base is the file as the index has it, and none for a file
    git does not track;
  * a hunk is staged, unstaged and discarded by the id the view was given,
    the diff read again on the server, and a hunk that changed since is
    refused rather than half-applied; no patch text from the browser is used;
  * whole files are staged, unstaged and discarded; an untracked file is not
    discarded;
  * blame names each line's commit and author;
  * a commit takes what is staged, and only that, under the person's own
    name from Settings → Git, and says so without one;
  * a worktree is added beside the repository on a new branch, listed, and
    removed — never forced, and never outside the person's folders;
  * the agent's `git` tool: blame, stage, unstage, commit with `staged`, and
    worktree, each one quoted word per argument and classified.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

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


class _Db:
    def close(self):
        pass


@pytest.fixture
def code(tmp_path, monkeypatch):
    import core.auth
    import core.database
    import routes.code_routes as code_routes
    import src.git_accounts as G
    import src.settings as S
    from workstation import protocol as P

    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    monkeypatch.setattr(core.database, "SessionLocal", lambda: _Db())
    names = {"ann": {"name": "Ann Example", "email": "ann@example.com"}}
    monkeypatch.setattr(G, "identity", lambda db, owner: names.get(owner))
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
        yield type("Code", (), {"client": TestClient(app), "ws": ws, "names": names})
    code_routes._vetted.clear()


def _home(who: str) -> str:
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())

    async def go():
        await client.ensure(account)
        return await _home_path(client, account)
    return asyncio.run(go())


def _git(cwd, *argv):
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "Old Hand",
           "GIT_AUTHOR_EMAIL": "old@example.com", "GIT_COMMITTER_NAME": "Old Hand",
           "GIT_COMMITTER_EMAIL": "old@example.com"}
    return subprocess.run(["git", *argv], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout


@pytest.fixture
def repo(code):
    home = Path(_home("ann"))
    root = home / "projects" / "demo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("".join(f"line {i}\n" for i in range(1, 31)))
    (root / "README.md").write_text("demo\n")
    (root / "old.txt").write_text("to be renamed\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "first")
    return root


def _get(code, route, who="ann", **params):
    return code.client.get(f"/api/code/git/{route}", params=params, headers={"x-test-user": who})


def _post(code, route, body, who="ann"):
    return code.client.post(f"/api/code/git/{route}", json=body, headers={"x-test-user": who})


def _two_far_edits(root: Path) -> None:
    lines = [f"line {i}\n" for i in range(1, 31)]
    lines[1] = "line 2 CHANGED\n"
    lines[25] = "line 26 CHANGED\n"
    (root / "src" / "app.py").write_text("".join(lines))


def test_the_changed_files_and_the_branch(code, repo):
    _two_far_edits(repo)
    (repo / "new.md").write_text("new\n")
    _git(repo, "mv", "old.txt", "renamed.txt")
    r = _get(code, "status", project=str(repo))
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["repo"] is True and got["branch"] == "main"
    by = {f["path"]: f for f in got["files"]}
    assert by["src/app.py"]["unstaged"] == "M" and by["src/app.py"]["staged"] is None
    assert by["new.md"].get("untracked") is True
    assert by["renamed.txt"]["staged"] == "R" and by["renamed.txt"]["from"] == "old.txt"


def test_a_folder_in_no_repository_says_so(code):
    home = Path(_home("ann"))
    (home / "plain").mkdir()
    r = _get(code, "status", project=str(home / "plain"))
    assert r.status_code == 200 and r.json() == {"repo": False, "files": []}
    assert _get(code, "hunks", project=str(home / "plain"), path="x").status_code == 409


def test_the_gutters_base_is_the_index(code, repo):
    _two_far_edits(repo)
    base = _get(code, "base", project=str(repo), path="src/app.py").json()["base"]
    assert base.startswith("line 1\nline 2\n")
    (repo / "new.md").write_text("new\n")
    assert _get(code, "base", project=str(repo), path="new.md").json()["base"] is None
    # A staged change is the base from then on: the gutter shows what is not staged.
    _git(repo, "add", "src/app.py")
    assert "CHANGED" in _get(code, "base", project=str(repo), path="src/app.py").json()["base"]


def test_a_hunk_is_staged_unstaged_and_discarded_by_its_id(code, repo):
    _two_far_edits(repo)
    h = _get(code, "hunks", project=str(repo), path="src/app.py").json()
    assert len(h["unstaged"]) == 2 and h["staged"] == []
    first, second = h["unstaged"]
    assert "+line 2 CHANGED" in first["lines"] and "+line 26 CHANGED" in second["lines"]

    h = _post(code, "hunk", {"project": str(repo), "path": "src/app.py", "id": first["id"], "op": "stage"}).json()
    assert len(h["staged"]) == 1 and len(h["unstaged"]) == 1
    assert "line 2 CHANGED" in _git(repo, "diff", "--cached")
    assert "line 26" not in _git(repo, "diff", "--cached")

    staged = h["staged"][0]
    h = _post(code, "hunk", {"project": str(repo), "path": "src/app.py", "id": staged["id"], "op": "unstage"}).json()
    assert h["staged"] == [] and len(h["unstaged"]) == 2

    target = next(x for x in h["unstaged"] if "+line 26 CHANGED" in x["lines"])
    _post(code, "hunk", {"project": str(repo), "path": "src/app.py", "id": target["id"], "op": "discard"})
    text = (repo / "src" / "app.py").read_text()
    assert "line 2 CHANGED" in text and "line 26 CHANGED" not in text and "line 26\n" in text


def test_a_hunk_that_changed_since_is_refused(code, repo):
    _two_far_edits(repo)
    first = _get(code, "hunks", project=str(repo), path="src/app.py").json()["unstaged"][0]
    text = (repo / "src" / "app.py").read_text().replace("line 2 CHANGED", "line 2 CHANGED AGAIN")
    (repo / "src" / "app.py").write_text(text)
    r = _post(code, "hunk", {"project": str(repo), "path": "src/app.py", "id": first["id"], "op": "stage"})
    assert r.status_code == 409 and "changed since you looked" in r.json()["detail"]
    assert _git(repo, "diff", "--cached") == ""
    # The id is all the browser sends: a patch in the body is never read.
    r = _post(code, "hunk", {"project": str(repo), "path": "src/app.py", "id": "../../x", "op": "stage"})
    assert r.status_code == 400


def test_whole_files_and_an_untracked_file_is_not_discarded(code, repo):
    _two_far_edits(repo)
    (repo / "new.md").write_text("new\n")
    got = _post(code, "files", {"project": str(repo), "paths": ["src/app.py", "new.md"], "op": "stage"}).json()
    by = {f["path"]: f for f in got["files"]}
    assert by["src/app.py"]["staged"] == "M" and by["new.md"]["staged"] == "A"
    got = _post(code, "files", {"project": str(repo), "paths": ["new.md"], "op": "unstage"}).json()
    assert {f["path"]: f for f in got["files"]}["new.md"].get("untracked") is True
    _post(code, "files", {"project": str(repo), "paths": ["src/app.py"], "op": "unstage"})
    got = _post(code, "files", {"project": str(repo), "paths": ["src/app.py"], "op": "discard"}).json()
    assert "CHANGED" not in (repo / "src" / "app.py").read_text()
    r = _post(code, "files", {"project": str(repo), "paths": ["new.md"], "op": "discard"})
    assert r.status_code == 409 and (repo / "new.md").exists()
    assert _post(code, "files", {"project": str(repo), "paths": ["../../etc/passwd"], "op": "stage"}).status_code == 400


def test_blame_names_each_lines_commit(code, repo):
    got = _get(code, "blame", project=str(repo), path="README.md").json()
    assert len(got["lines"]) == 1
    c = got["commits"][got["lines"][0]]
    assert c["author"] == "Old Hand" and c["summary"] == "first" and not c["uncommitted"]


def test_a_commit_is_what_is_staged_as_the_person(code, repo):
    _two_far_edits(repo)
    (repo / "new.md").write_text("new\n")
    r = _post(code, "commit", {"project": str(repo), "message": "Nothing staged yet"})
    assert r.status_code == 409 and "Nothing is staged" in r.json()["detail"]
    _post(code, "files", {"project": str(repo), "paths": ["new.md"], "op": "stage"})
    got = _post(code, "commit", {"project": str(repo), "message": "Add the new note"}).json()
    assert got["committed"].endswith("Add the new note")
    assert _git(repo, "log", "-1", "--pretty=%an <%ae>").strip() == "Ann Example <ann@example.com>"
    assert _git(repo, "show", "--stat", "--pretty=", "HEAD").strip().startswith("new.md")
    assert {f["path"] for f in got["files"]} == {"src/app.py"}   # left unstaged, uncommitted
    code.names.pop("ann")
    _post(code, "files", {"project": str(repo), "paths": ["src/app.py"], "op": "stage"})
    r = _post(code, "commit", {"project": str(repo), "message": "No name"})
    assert r.status_code == 409 and "Settings → Git" in r.json()["detail"]


def test_a_worktree_is_added_listed_and_removed(code, repo):
    home = repo.parent
    folder = str(home / "demo-fix")
    got = _post(code, "worktree", {"project": str(repo), "op": "add", "folder": folder,
                                   "branch": "fix/footer", "create": True}).json()
    assert any(w.get("branch") == "fix/footer" and w["path"].endswith("demo-fix") for w in got["worktrees"])
    assert (home / "demo-fix" / "README.md").exists()
    listed = _get(code, "worktrees", project=str(repo)).json()["worktrees"]
    assert len(listed) == 2
    (home / "demo-fix" / "README.md").write_text("dirty\n")
    r = _post(code, "worktree", {"project": str(repo), "op": "remove", "folder": folder})
    assert r.status_code == 409 and (home / "demo-fix").exists()   # never forced
    (home / "demo-fix" / "README.md").write_text("demo\n")
    got = _post(code, "worktree", {"project": str(repo), "op": "remove", "folder": folder}).json()
    assert len(got["worktrees"]) == 1 and not (home / "demo-fix").exists()
    r = _post(code, "worktree", {"project": str(repo), "op": "add", "folder": "/etc/elsewhere", "branch": "x",
                                 "create": True})
    assert r.status_code == 404
    r = _post(code, "worktree", {"project": str(repo), "op": "add", "folder": str(home / ".ssh-x"),
                                 "branch": "y", "create": True})
    assert r.status_code == 404


def test_another_persons_project_is_not_theirs(code, repo):
    _home("cal")
    assert _get(code, "status", who="cal", project=str(repo)).status_code == 404


# ── the agent's `git` tool ──────────────────────────────────────────────────

def test_the_agents_new_git_actions_plan_quoted_and_classified():
    from src.agent_tools import git_tools as GT
    from src.tool_capabilities import ToolEffect, capabilities_for_action

    args, problem = GT.parse_args({"action": "blame", "path": "src/a b.py", "start": 3, "end": 9})
    assert problem is None
    assert GT.plan(args, None)[0].endswith("blame --no-textconv --date=short -L 3,9 -- 'src/a b.py')")
    assert GT.parse_args({"action": "blame", "path": "-x"})[1]
    assert GT.parse_args({"action": "blame", "path": "a", "start": 5, "end": 2})[1]

    args, _ = GT.parse_args({"action": "add", "files": ["a.py", "b c.py"]})
    assert args["action"] == "stage"
    assert "add -- a.py 'b c.py'" in GT.plan(args, None)[0]
    args, _ = GT.parse_args({"action": "unstage", "files": "a.py"})
    assert "restore --staged -- a.py" in GT.plan(args, None)[0]
    assert GT.parse_args({"action": "stage"})[1]

    me = {"name": "Ann", "email": "ann@example.com"}
    args, _ = GT.parse_args({"action": "commit", "message": "Only staged", "staged": True})
    lines = GT.plan(args, me)
    assert " add " not in lines[0] and "commit --message 'Only staged'" in lines[0]

    args, _ = GT.parse_args({"action": "worktree", "op": "add", "path": "../app-fix", "branch": "fix", "create": True})
    assert "worktree add -b fix -- ../app-fix" in GT.plan(args, None)[0]
    args, _ = GT.parse_args({"action": "worktree", "op": "remove", "path": "../app-fix"})
    assert "--force" not in GT.plan(args, None)[0]
    assert GT.parse_args({"action": "worktree", "op": "prune"})[1]
    assert GT.parse_args({"action": "worktree", "op": "add"})[1]

    def effects(action):
        return capabilities_for_action("git", {"action": action}).effects
    assert effects("blame") == frozenset({ToolEffect.READ_WORKSPACE})
    for a in ("stage", "unstage", "worktree"):
        assert ToolEffect.WRITE_WORKSPACE in effects(a) and ToolEffect.NETWORK_EGRESS not in effects(a)


def test_the_schema_offers_every_action_the_tool_runs():
    from src.agent_tools.git_tools import ACTIONS
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS as TOOL_SCHEMAS
    schema = next(t for t in TOOL_SCHEMAS if t["function"]["name"] == "git")
    assert schema["function"]["parameters"]["properties"]["action"]["enum"] == list(ACTIONS)
