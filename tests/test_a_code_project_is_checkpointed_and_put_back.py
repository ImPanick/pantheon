# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P4 (`B2323`) — checkpoints of a project (`src/code_checkpoints.py`)
and their routes, `/api/code/checkpoints*` (`routes/code_routes.py`).

Driven, not read (`Law 20`): the real routes through `TestClient` and the real
`run_in_workstation`, against a real workstation daemon running real git as the
account. What is pinned, and why each is a defect if it breaks:

  * a write by the agent's tools in a picked workspace is recorded before and
    after, so the Code window can show what it changed and put it back — and a
    tool that changes nothing records nothing new;
  * the diff hands the review pane both texts of each changed file, between
    two checkpoints or from one to the files as they are now;
  * restoring puts every file back as it was — a file made since is removed, a
    file removed since comes back — and records the files as they were first,
    so a restore can itself be undone; restoring only some paths leaves the
    rest alone;
  * the project's own `.git` is never touched: a person's repository is theirs;
  * one person's checkpoints are not another's, and a checkpoint id, a path
    outside the project or a private folder is refused before git is asked;
  * the agent's loopback bridge cannot restore or record (`POST /api/code` is
    refused to it), since a restore writes files as the person.
"""
from __future__ import annotations

import asyncio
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




def _list(c, who, root, **q):
    got = c.get("/api/code/checkpoints", headers=_as(who), params={"project": root, **q})
    assert got.status_code == 200, got.text
    return got.json()["checkpoints"]


def _ws_run(who, tool, content, root, session="chat-1"):
    from src.agent_tools.workstation_tools import run_in_workstation
    return asyncio.run(run_in_workstation(tool, content, owner=who, session_id=session,
                                          workspace=root))


def _cat(who, root, rel):
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())

    async def go():
        got = await client.exec(account, f"cat -- {rel} 2>/dev/null || echo MISSING", cwd=root)
        return got["stdout"]
    return asyncio.run(go())


def test_the_agents_writes_are_checkpointed_before_and_after(code):
    root = _project("ann", {"app.py": "x = 1\n", ".git/HEAD": "ref: refs/heads/main\n"})
    c = code.client
    _desc, result = _ws_run("ann", "write_file", "app.py\nx = 2\n", root)
    assert not result.get("error"), result
    rows = _list(c, "ann", root)
    assert [r["when"] for r in rows] == ["after", "before"]
    assert all(r["tool"] == "write_file" and r["session"] == "chat-1" for r in rows)
    # A tool that changes nothing makes nothing new.
    _ws_run("ann", "bash", "ls >/dev/null", root)
    assert len(_list(c, "ann", root)) == 2
    assert _list(c, "ann", root, session="another-chat") == []
    after, before = rows
    d = c.post("/api/code/checkpoints/diff", headers=_as("ann"),
               json={"project": root, "base": before["id"], "head": after["id"]})
    assert d.status_code == 200, d.text
    files = d.json()["files"]
    assert files == [{"path": "app.py", "status": "M", "before": "x = 1\n", "after": "x = 2\n", "by": ["Code chat"]}]
    # The project's own repository is not in the checkpoint and not changed.
    assert _cat("ann", root, ".git/HEAD").strip() == "ref: refs/heads/main"


def test_restore_puts_every_file_back_and_can_itself_be_undone(code):
    root = _project("ann", {"a.txt": "one\n", "gone.txt": "keep me\n"})
    c = code.client
    made = c.post("/api/code/checkpoints", headers=_as("ann"), json={"project": root, "label": "start"})
    assert made.status_code == 200, made.text
    start = made.json()["checkpoint"]["id"]
    again = c.post("/api/code/checkpoints", headers=_as("ann"), json={"project": root})
    assert again.json() == {"checkpoint": None, "unchanged": True}
    _ws_run("ann", "bash", "echo two > a.txt && echo new > b.txt && rm gone.txt", root)
    now = c.post("/api/code/checkpoints/diff", headers=_as("ann"), json={"project": root, "base": start})
    assert now.status_code == 200, now.text
    assert {(f["path"], f["status"]) for f in now.json()["files"]} == {
        ("a.txt", "M"), ("b.txt", "A"), ("gone.txt", "D")}
    back = c.post("/api/code/checkpoints/restore", headers=_as("ann"), json={"project": root, "to": start})
    assert back.status_code == 200, back.text
    undo = back.json()["undo"]
    assert _cat("ann", root, "a.txt") == "one\n"
    assert _cat("ann", root, "gone.txt") == "keep me\n"
    assert _cat("ann", root, "b.txt").strip() == "MISSING"
    # Only one path back to how it was before the restore.
    part = c.post("/api/code/checkpoints/restore", headers=_as("ann"),
                  json={"project": root, "to": undo, "paths": ["b.txt"]})
    assert part.status_code == 200, part.text
    assert _cat("ann", root, "b.txt") == "new\n"
    assert _cat("ann", root, "a.txt") == "one\n"


def test_another_person_has_their_own_checkpoints_and_bad_asks_are_refused(code):
    root = _project("ann", {"a.txt": "one\n"})
    other = _project("cal", {"a.txt": "cal\n"})
    c = code.client
    mine = c.post("/api/code/checkpoints", headers=_as("ann"), json={"project": root}).json()
    sha = mine["checkpoint"]["id"]
    assert _list(c, "cal", other) == []
    # cal cannot name ann's project, and ann's checkpoint is not in cal's history.
    assert c.get("/api/code/checkpoints", headers=_as("cal"),
                 params={"project": root}).status_code in (403, 404)
    theirs = c.post("/api/code/checkpoints/restore", headers=_as("cal"),
                    json={"project": other, "to": sha})
    assert theirs.status_code == 404, theirs.text
    assert _cat("cal", other, "a.txt") == "cal\n"
    for bad in ({"to": "HEAD"}, {"to": "x" * 40}, {"to": sha, "paths": ["../etc/passwd"]},
                {"to": sha, "paths": []}, {"to": sha, "paths": ".ssh/id_rsa"}):
        got = c.post("/api/code/checkpoints/restore", headers=_as("ann"), json={"project": root, **bad})
        assert got.status_code == 400, (bad, got.text)
    private = c.post("/api/code/checkpoints/restore", headers=_as("ann"),
                     json={"project": root, "to": sha, "paths": [".ssh/id_rsa"]})
    assert private.status_code in (400, 403), private.text
    assert c.post("/api/code/checkpoints/diff", headers=_as("ann"),
                  json={"project": root, "base": "main"}).status_code == 400


def test_the_agents_bridge_cannot_restore_or_record():
    from src.tools import system
    refused = system._APP_API_BLOCKLIST_METHOD_PATH
    assert any(m == "POST" and "/api/code/checkpoints/restore".startswith(p) for m, p in refused), refused


def _bytes(who, root, rel):
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())

    async def go():
        return (await client.read(account, f"{root}/{rel}"))["data"]
    return asyncio.run(go())


def test_undo_puts_back_the_exact_bytes(code):
    from src.workstation_access import workstation_for
    raw = b"\x00\x01binary\xff\r\nline two\r\nno newline at the end"
    text = "café — tab\there\r\n"
    root = _project("ann", {"keep.txt": text})
    client, account = workstation_for("ann", auth_manager=_Auth())
    asyncio.run(client.write(account, f"{root}/blob.bin", raw))
    c = code.client
    start = c.post("/api/code/checkpoints", headers=_as("ann"),
                   json={"project": root, "session": "chat-u", "message": 1}).json()["checkpoint"]["id"]
    _ws_run("ann", "bash", "printf 'x' > blob.bin && printf 'y' > keep.txt && chmod +x keep.txt",
            root, session="chat-u")
    back = c.post("/api/code/checkpoints/restore", headers=_as("ann"),
                  json={"project": root, "to": start, "session": "chat-u", "revert_message": 1})
    assert back.status_code == 200, back.text
    assert _bytes("ann", root, "blob.bin") == raw
    assert _bytes("ann", root, "keep.txt") == text.encode()
    # Redo: the revert's own mark is the files as they were before it.
    redo = c.post("/api/code/checkpoints/restore", headers=_as("ann"),
                  json={"project": root, "to": back.json()["undo"]})
    assert redo.status_code == 200, redo.text
    assert _bytes("ann", root, "blob.bin") == b"x" and _bytes("ann", root, "keep.txt") == b"y"


def test_reverting_to_message_n_drops_that_chats_later_checkpoints(code):
    root = _project("ann", {"a.txt": "0\n"})
    c = code.client

    def mark(n, session="chat-r"):
        got = c.post("/api/code/checkpoints", headers=_as("ann"),
                     json={"project": root, "session": session, "message": n})
        assert got.status_code == 200, got.text
        return got.json()["checkpoint"]["id"]

    m1 = mark(1)
    _ws_run("ann", "bash", "echo 1 > a.txt", root, session="chat-r")
    m2 = mark(2)
    _ws_run("ann", "bash", "echo 2 > a.txt", root, session="chat-r")
    mark(1, session="other-chat")      # another chat, in between
    m3 = mark(3)
    _ws_run("ann", "bash", "echo 3 > a.txt", root, session="chat-r")
    before = _list(c, "ann", root, session="chat-r")
    assert m3 in [r["id"] for r in before]
    back = c.post("/api/code/checkpoints/restore", headers=_as("ann"),
                  json={"project": root, "to": m2, "session": "chat-r", "revert_message": 2})
    assert back.status_code == 200, back.text
    assert _cat("ann", root, "a.txt") == "1\n"
    rows = _list(c, "ann", root, session="chat-r")
    ids = [r["id"] for r in rows]
    assert m3 not in ids and m2 in ids and m1 in ids
    # Nothing between message 2's mark and the revert is left but the revert.
    assert [r["when"] for r in rows[: ids.index(m2)]] == ["revert"]
    assert len(_list(c, "ann", root, session="other-chat")) == 1
    # The chat goes on from message 2 again; a later revert to 1 drops it all.
    m2b = mark(2)
    _ws_run("ann", "bash", "echo 2b > a.txt", root, session="chat-r")
    again = c.post("/api/code/checkpoints/restore", headers=_as("ann"),
                   json={"project": root, "to": m1, "session": "chat-r", "revert_message": 1})
    assert again.status_code == 200, again.text
    assert _cat("ann", root, "a.txt") == "0\n"
    ids = [r["id"] for r in _list(c, "ann", root, session="chat-r")]
    assert m2b not in ids and m2 not in ids and m1 in ids
    for bad in ({"revert_message": 0}, {"revert_message": "2"}, {"revert_message": True}):
        got = c.post("/api/code/checkpoints/restore", headers=_as("ann"),
                     json={"project": root, "to": m1, "session": "chat-r", **bad})
        assert got.status_code == 400, (bad, got.text)
    assert c.post("/api/code/checkpoints", headers=_as("ann"),
                  json={"project": root, "message": 2}).status_code == 400


_REVIEW = r"""
import * as cm from './cm.js';
import { applyDecisions } from './codeChatModel.js';
import { readFileSync } from 'node:fs';
const { before, after, reject } = JSON.parse(readFileSync('in.json', 'utf8'));
const T = (s) => cm.state.Text.of(s.split('\n'));
const chunks = cm.merge.Chunk.build(T(before), T(after));
console.log(JSON.stringify({ n: chunks.length, text: applyDecisions(before, after, chunks, new Set(reject)) }));
"""


@pytest.mark.skipif(not __import__("shutil").which("node"), reason="node binary not on PATH")
def test_a_rejected_hunk_is_gone_from_disk(code, tmp_path):
    """The review pane's path end to end: the diff route's two texts, the real
    `Chunk.build` and `applyDecisions` the pane runs, the save route with the
    fingerprint the pane read — and then the bytes on disk."""
    import hashlib
    import json
    import shutil
    import subprocess
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    before_text = "def f():\n    return 1\n\nx = 1\ny = 2\n"
    root = _project("ann", {"app.py": before_text})
    c = code.client
    after_text = "def f():\n    return 2\n\nx = 1\ny = 3\n"
    _desc, result = _ws_run("ann", "write_file", "app.py\n" + after_text, root)
    assert not result.get("error"), result
    base = [r for r in _list(c, "ann", root) if r["when"] == "before"][0]["id"]
    got = c.post("/api/code/checkpoints/diff", headers=_as("ann"), json={"project": root, "base": base})
    assert got.status_code == 200, got.text
    entry = [f for f in got.json()["files"] if f["path"] == "app.py"][0]
    assert (entry["before"], entry["after"]) == (before_text, after_text)

    shutil.copy(repo / "static" / "js" / "codeChatModel.js", tmp_path / "codeChatModel.js")
    shutil.copy(repo / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    (tmp_path / "run.mjs").write_text(_REVIEW, encoding="utf-8")
    (tmp_path / "in.json").write_text(json.dumps(
        {"before": entry["before"], "after": entry["after"], "reject": [0]}), encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    decided = json.loads(done.stdout.strip().splitlines()[-1])
    assert decided["n"] == 2

    opened = c.get("/api/code/file", headers=_as("ann"), params={"project": root, "path": "app.py"}).json()
    assert opened["sha256"] == hashlib.sha256(after_text.encode()).hexdigest()
    saved = c.post("/api/code/file", headers=_as("ann"), json={
        "project": root, "path": "app.py", "text": decided["text"], "base": opened["sha256"]})
    assert saved.status_code == 200, saved.text
    on_disk = _bytes("ann", root, "app.py")
    assert on_disk == b"def f():\n    return 1\n\nx = 1\ny = 3\n"
    assert b"return 2" not in on_disk
