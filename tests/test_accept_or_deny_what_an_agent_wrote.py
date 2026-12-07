# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P14 (`B2334`) — accept or deny what an agent wrote, and say why.

The plan's tests, driven against a real workstation and the real editor bundle:

  * an accepted hunk stays in the file and leaves the list;
  * a deny with a reason reaches the agent with the lines and the reason, the
    file is untouched, and the agent's revision is the new pending hunk over
    the same base;
  * "I'll fix it myself" keeps the lines and the agent is told every turn to
    leave them, until the person edits them;
  * no deny removes lines unless "Put the old lines back" is picked;
  * another person's pending changes never show;
  * what the person types is folded into the base, so only the agent's change
    shows as pending.
"""
from __future__ import annotations

import asyncio
import hashlib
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
    "bob": {"admin": False, "privs": {"can_use_workstation": False}},
}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return bool(_USERS.get(username, {}).get("admin"))

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}).get("privs", {}))


@pytest.fixture(autouse=True)
def _fresh():
    from src import code_live, code_pending
    code_live._reset_for_tests()
    code_pending._reset_for_tests()
    yield
    code_live._reset_for_tests()
    code_pending._reset_for_tests()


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
        with TestClient(app) as client:
            yield type("Code", (), {"client": client, "ws": ws})
    code_routes._vetted.clear()


def _station(who: str):
    from src.workstation_access import workstation_for
    return workstation_for(who, auth_manager=_Auth())


def _project(who: str, files: Dict[str, str]) -> str:
    from src.agent_tools.workstation_tools import _home_path
    client, account = _station(who)

    async def make():
        home = await _home_path(client, account)
        root = f"{home}/projects/pend"
        await client.write(account, f"{root}/.keep", b"", make_dirs=True)
        for rel, text in files.items():
            await client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True)
        return root
    return asyncio.run(make())


def _read(who: str, root: str, rel: str) -> str:
    client, account = _station(who)

    async def go():
        return (await client.read(account, f"{root}/{rel}"))["data"].decode()
    return asyncio.run(go())


def _write(who: str, root: str, rel: str, text: str) -> None:
    client, account = _station(who)
    asyncio.run(client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True))


def _as(who):
    return {"x-test-user": who} if who else {}


def _agent_edit(root: str, old: str, new: str, path: str = "app.py", owner: str = "ann"):
    from src.agent_tools.workstation_tools import run_in_workstation
    _desc, result = asyncio.run(run_in_workstation(
        "edit_file", json.dumps({"path": path, "old_string": old, "new_string": new}),
        owner=owner, session_id="chat-1", workspace=root))
    assert not result.get("error"), result
    return result


def _pending(c, who, root):
    got = c.get("/api/code/pending", params={"project": root}, headers=_as(who))
    assert got.status_code == 200, got.text
    return got.json()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


APP = "def f():\n    return 1\n\n\ndef g():\n    return 'g'\n"


# ── the server: the list, accept, deny, mine ─────────────────────────────────

def test_an_agents_edit_waits_for_the_person_over_the_file_as_it_was(code):
    root = _project("ann", {"app.py": APP})
    _agent_edit(root, "return 1", "return 2")
    got = _pending(code.client, "ann", root)
    [f] = got["files"]
    assert f["path"] == "app.py"
    assert f["base"] == APP                       # the file before the agent's write
    assert f["now_sha"] == _sha(APP.replace("return 1", "return 2"))
    assert f["by"] and f["names"] and f["agents"] == ["chat"]
    # The change is in the file: pending is a review, not a hold.
    assert "return 2" in _read("ann", root, "app.py")


def test_an_accepted_hunk_stays_and_leaves_the_list(code):
    root = _project("ann", {"app.py": APP})
    _agent_edit(root, "return 1", "return 2")
    _agent_edit(root, "return 'g'", "return 'G'")
    c = code.client
    [f] = _pending(c, "ann", root)["files"]
    # Accept the first hunk only: the base takes it, the second still waits.
    one = APP.replace("return 1", "return 2")
    got = c.post("/api/code/pending/base", headers=_as("ann"),
                 json={"project": root, "path": "app.py", "base": one, "expect": f["base_sha"]})
    assert got.status_code == 200, got.text
    assert got.json()["pending"] is True
    [f2] = _pending(c, "ann", root)["files"]
    assert f2["base"] == one
    # A base read before that is refused: someone else moved it.
    stale = c.post("/api/code/pending/base", headers=_as("ann"),
                   json={"project": root, "path": "app.py", "base": APP, "expect": f["base_sha"]})
    assert stale.status_code == 409
    # Accept the rest: the base is the file, and the file leaves the list.
    now = _read("ann", root, "app.py")
    got = c.post("/api/code/pending/base", headers=_as("ann"),
                 json={"project": root, "path": "app.py", "base": now, "expect": f2["base_sha"]})
    assert got.json()["pending"] is False
    assert _pending(c, "ann", root)["files"] == []
    assert _read("ann", root, "app.py") == now == APP.replace("return 1", "return 2").replace("'g'", "'G'")


def test_accept_all_takes_whole_files_as_they_are(code):
    root = _project("ann", {"app.py": APP, "b.py": "x = 1\n"})
    _agent_edit(root, "return 1", "return 2")
    _agent_edit(root, "x = 1", "x = 2", path="b.py")
    c = code.client
    assert sorted(f["path"] for f in _pending(c, "ann", root)["files"]) == ["app.py", "b.py"]
    got = c.post("/api/code/pending/accept", headers=_as("ann"), json={"project": root, "paths": ["b.py"]})
    assert got.json()["accepted"] == ["b.py"]
    assert [f["path"] for f in _pending(c, "ann", root)["files"]] == ["app.py"]
    assert _read("ann", root, "b.py") == "x = 2\n"


def test_a_deny_reaches_the_agent_with_the_lines_and_the_reason_and_removes_nothing(code):
    root = _project("ann", {"app.py": APP})
    _agent_edit(root, "return 1", "return 2")
    c = code.client
    before = _read("ann", root, "app.py")
    got = c.post("/api/code/pending/deny", headers=_as("ann"), json={
        "project": root, "path": "app.py", "reason": "It has to stay an int, but 2 breaks the caller",
        "lines": {"from": 2, "to": 2}, "removed": "    return 1\n", "agent": "chat"})
    assert got.status_code == 200, got.text
    msg = got.json()["message"]
    assert "I denied your change in app.py, line 2" in msg
    assert "2 breaks the caller" in msg
    assert "    return 2" in msg and "    return 1" in msg      # the lines now, and what it removed
    assert "Revise those lines in place" in msg
    # Nothing in the file changed, and the change still waits.
    assert _read("ann", root, "app.py") == before
    [f] = _pending(c, "ann", root)["files"]
    ask = got.json()["ask"]
    assert ask["reason"].startswith("It has to stay") and f["last"] < ask["at"]
    # The agent revises those lines: the revision is the pending hunk, over the same base.
    _agent_edit(root, "return 2", "return 1 + 0")
    [f2] = _pending(c, "ann", root)["files"]
    assert f2["base"] == APP and f2["now_sha"] == _sha(APP.replace("return 1", "return 1 + 0"))
    assert f2["last"] > ask["at"]                 # the denial is answered
    # A deny says why, always.
    empty = c.post("/api/code/pending/deny", headers=_as("ann"),
                   json={"project": root, "path": "app.py", "reason": "  ", "lines": {"from": 2, "to": 2}})
    assert empty.status_code == 400


def test_ill_fix_it_myself_keeps_the_lines_and_the_agent_is_told_to_leave_them(code):
    from src import code_rules
    root = _project("ann", {"app.py": APP})
    _agent_edit(root, "return 'g'", "return compute_g()")
    c = code.client
    got = c.post("/api/code/pending/mine", headers=_as("ann"), json={
        "project": root, "path": "app.py", "lines": {"from": 6, "to": 6}, "note": "needs the cache"})
    assert got.status_code == 200, got.text
    assert got.json()["mine"]["text"] == "    return compute_g()"
    assert "compute_g()" in _read("ann", root, "app.py")       # kept as written
    listed = _pending(c, "ann", root)
    assert [m["path"] for m in listed["mine"]] == ["app.py"]
    # Every turn after, the agent is told to leave those lines alone.
    msg = asyncio.run(code_rules.context_message("ann", "chat-1", root))
    assert msg is not None
    text = msg["content"] if isinstance(msg["content"], str) else json.dumps(msg["content"])
    assert "Lines the person is fixing themselves" in text
    assert "app.py, line 6" in text and "Do not change them" in text
    # The person edits those lines: that was the fix, and the entry goes.
    _write("ann", root, "app.py", _read("ann", root, "app.py").replace("compute_g()", "cached_g()"))
    assert _pending(c, "ann", root)["mine"] == []
    assert asyncio.run(code_rules.context_message("ann", "chat-1", root)) is None


def test_clear_takes_the_persons_lines_off_the_list(code):
    root = _project("ann", {"app.py": APP})
    c = code.client
    got = c.post("/api/code/pending/mine", headers=_as("ann"),
                 json={"project": root, "path": "app.py", "lines": {"from": 1, "to": 2}}).json()
    assert len(_pending(c, "ann", root)["mine"]) == 1
    c.post("/api/code/pending/mine/clear", headers=_as("ann"), json={"project": root, "ids": [got["mine"]["id"]]})
    assert _pending(c, "ann", root)["mine"] == []
    blank = c.post("/api/code/pending/mine", headers=_as("ann"),
                   json={"project": root, "path": "app.py", "lines": {"from": 3, "to": 4}})
    assert blank.status_code == 400                           # empty lines: nothing to keep


def test_another_persons_pending_changes_never_show(code):
    root = _project("ann", {"app.py": APP})
    _agent_edit(root, "return 1", "return 2")
    c = code.client
    for who in ("cal", "bob", None):
        got = c.get("/api/code/pending", params={"project": root}, headers=_as(who))
        assert got.status_code in (400, 401, 403, 404), (who, got.text)
        assert "return 1" not in got.text
        denied = c.post("/api/code/pending/base", headers=_as(who),
                        json={"project": root, "path": "app.py", "base": "pwned", "expect": "x"})
        assert denied.status_code in (400, 401, 403, 404), (who, denied.text)
    # Cal's own project has nothing of Ann's.
    mine = _project("cal", {"app.py": APP})
    assert _pending(c, "cal", mine)["files"] == []
    [f] = _pending(c, "ann", root)["files"]
    assert f["base"] == APP


def test_typing_before_the_agent_runs_is_the_persons_not_the_agents(code):
    """A file open live with typing not yet written: the tool's hold writes it
    first, the checkpoint takes it, and only the agent's line is pending."""
    root = _project("ann", {"app.py": APP})
    c = code.client
    c.post("/api/code/live/join", headers=_as("ann"), json={"project": root, "path": "app.py", "client": "t1"})
    got = c.post("/api/code/live/push", headers=_as("ann"), json={
        "project": root, "path": "app.py", "client": "t1", "version": 0,
        "updates": [{"clientID": "t1", "changes": [len(APP), [0, "# typed by ann\n"]]}]})
    assert got.json()["ok"] is True
    _agent_edit(root, "return 1", "return 2")
    [f] = _pending(c, "ann", root)["files"]
    assert "# typed by ann" in f["base"] and "return 1" in f["base"]


def test_a_list_that_cannot_be_written_never_stops_the_tool(code, monkeypatch):
    from src import code_pending

    async def broken(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(code_pending, "note_agent_writes", broken)
    root = _project("ann", {"app.py": APP})
    _agent_edit(root, "return 1", "return 2")
    assert "return 2" in _read("ann", root, "app.py")


def test_the_deny_message_names_every_range_and_fences_safely():
    from src.code_pending import deny_message
    msg = deny_message("a.md", [(1, 1, "```js"), (4, 6, "x\ny\nz")], "wrong fence", "Gemma")
    assert msg.startswith("Gemma: I denied your changes in a.md (line 1, lines 4–6).")
    assert "````\n```js\n````" in msg and "```\nx\ny\nz\n```" in msg


# ── the editor: the real CodeMirror bundle, `codePending.js` as shipped ──────

_EDITOR = r"""
import * as cm from './cm.js';
import * as PD from './codePending.js';
import { writeFileSync } from 'node:fs';

const base = 'a\nb\nc\nd\ne\n';
const agent = 'a\nB2\nc\nd\ne\n';           // the agent changed line 2
let state = cm.state.EditorState.create({
  doc: agent,
  extensions: [cm.commands.history(), PD.kit(cm).comp.of(PD.mergeExtension(cm, base, {
    controls: false, keys: { accept: () => true, deny: () => true } })), PD.kit(cm).mineField],
});
const out = {};
const orig = () => cm.merge.getOriginalDoc(state).toString();
out.start = PD.count(cm, state);

// The person types on line 4, outside the hunk: folded into the base.
state = state.update({ changes: { from: state.doc.line(4).to, insert: '!' }, userEvent: 'input.type' }).state;
out.typed = { count: PD.count(cm, state), base: orig() };

// Someone else, a person, types on line 5 (a remote change, not marked): folded too.
state = state.update({ changes: { from: state.doc.line(5).from, insert: '>' },
  annotations: [cm.state.Transaction.remote.of(true)] }).state;
out.remotePerson = { count: PD.count(cm, state), base: orig() };

// An agent's change arrives marked `notTyped`: it is a new pending hunk.
state = state.update({ changes: { from: state.doc.length, insert: 'tail\n' },
  annotations: [PD.kit(cm).notTyped.of(true), cm.state.Transaction.remote.of(true)] }).state;
out.agentChange = { count: PD.count(cm, state), base: orig() };

// Typing inside the agent's hunk stays part of it.
const two = state.doc.line(2);   // "B2"
state = state.update({ changes: { from: two.to, insert: 'x' }, userEvent: 'input.type' }).state;
out.inside = { count: PD.count(cm, state), base: orig() };

// Deny: the lines and what was removed; the document is untouched.
const before = state.doc.toString();
const ch = PD.chunkAt(cm, state, state.doc.line(2).from);
out.lines = PD.chunkLines(cm, state, ch);
out.untouched = state.doc.toString() === before;

// Accept the hunk on line 3: it goes into the base; the text stays.
state = state.update(PD.acceptSpec(cm, state, ch)).state;
out.accepted = { count: PD.count(cm, state), base: orig(), doc: state.doc.toString() };

// Put the old lines back, the explicit choice, on the remaining hunk.
const top = PD.chunkAt(cm, state, state.doc.length - 5);   // the "tail" line
state = state.update(PD.revertSpec(cm, state, top)).state;
out.reverted = { count: PD.count(cm, state), doc: state.doc.toString() };

// Accept all.
let s2 = cm.state.EditorState.create({ doc: agent, extensions: [PD.mergeExtension(cm, base, { controls: false, keys: {} })] });
s2 = s2.update(PD.acceptAllSpec(cm, s2)).state;
out.acceptAll = PD.count(cm, s2);

// The person's own lines, found where they are now.
out.mine = PD.mineRanges('x\ny\nkeep me\nz\nkeep me\n', [{ id: 'm1', path: 'f', text: 'keep me', from: 5 }], 'f');
const m = state.update({ effects: PD.kit(cm).setMine.of([{ fromLine: 2, toLine: 3 }]) }).state;
out.mineMarks = m.field(PD.kit(cm).mineField).size;

// foldSpecs, alone: a change before a hunk that grew the text by 3 lands 3 earlier.
const chunks = [{ fromA: 2, toA: 4, fromB: 2, toB: 7 }];
out.fold = PD.foldSpecs(chunks, cm.state.ChangeSet.of({ from: 9, insert: 'Q' }, 12));
out.foldInside = PD.foldSpecs(chunks, cm.state.ChangeSet.of({ from: 3, insert: 'Q' }, 12));
writeFileSync('out.json', JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_editor_keeps_typing_out_of_the_agents_hunks_and_deny_removes_nothing(tmp_path):
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    shutil.copy(ROOT / "static" / "js" / "codePending.js", tmp_path / "codePending.js")
    (tmp_path / "run.mjs").write_text(_EDITOR, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert out["start"] == 1
    assert out["typed"] == {"count": 1, "base": "a\nb\nc\nd!\ne\n"}
    assert out["remotePerson"] == {"count": 1, "base": "a\nb\nc\nd!\n>e\n"}
    assert out["agentChange"]["count"] == 2 and "tail" not in out["agentChange"]["base"]
    assert out["inside"]["count"] == 2 and "B2x" not in out["inside"]["base"]
    assert out["lines"]["from"] == 2 and out["lines"]["to"] == 2 and out["lines"]["added"] is True
    assert out["lines"]["removed"] == "b\n"
    assert out["untouched"] is True
    assert out["accepted"]["count"] == 1
    assert "B2x" in out["accepted"]["base"] and "B2x" in out["accepted"]["doc"]
    assert out["reverted"] == {"count": 0, "doc": "a\nB2x\nc\nd!\n>e\n"}
    assert out["acceptAll"] == 0
    assert out["mine"] == [{"id": "m1", "fromLine": 5, "toLine": 5}]
    assert out["mineMarks"] == 2
    assert out["fold"] == [{"from": 6, "to": 6, "insert": "Q"}]
    assert out["foldInside"] == []


# ── wiring: the window, the review pane, the routes, the agent's hook ───────

def test_only_put_the_old_lines_back_reverts_and_a_deny_goes_to_the_agent():
    src = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    assert "import * as PD from './codePending.js';" in src
    assert "PD.kit(_cm).comp.of(_pendingExt(doc))" in src
    # Deny goes back to the lane that wrote it (`B2441`), not the front one.
    assert "_handBack(doc, got.message)" in src and "_handBack(doc, res.message)" in src
    assert "_chat.handOverTo(" in src
    # Every revert is inside a `revert:` choice; send and mine never revert.
    body = src[src.index("function _denyAt("):src.index("/** Accept every hunk in `paths`")]
    for part in body.split("revert: async")[:-1]:
        tail = part.rsplit("send: async", 1)[-1]
        assert "revertSpec" not in tail
    assert src.count("PD.revertSpec(") == 2
    assert body.count("revert: async") == 2
    # What isn't the person's typing is never folded into the base.
    for needle in ("annotations: [_sync.of(true), PD.kit(_cm).notTyped.of(true)]",
                   "if (agents.length) ann.push(PD.kit(_cm).notTyped.of(true));"):
        assert needle in src, needle
    pend = (ROOT / "static" / "js" / "codePending.js").read_text(encoding="utf-8")
    assert "\"I'll fix it myself\"" in pend and "'Put the old lines back'" in pend
    assert "What's wrong with it?" in pend
    review = (ROOT / "static" / "js" / "codeReview.js").read_text(encoding="utf-8")
    for needle in ("Yours to fix", "Accept all", "Sent back: ", "pendingChanged"):
        assert needle in review, needle
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    for needle in (".cde-hunk-accept", ".cde-hunk-deny", ".cde-deny", ".cde-mine-line", ".cde-tab-pending"):
        assert needle in css, needle


def test_every_agent_write_is_noted_while_the_live_documents_are_held():
    src = (ROOT / "src" / "agent_tools" / "workstation_tools.py").read_text(encoding="utf-8")
    run = src[src.index("async def run_in_workstation("):]
    assert run.index("_live_turn(") < run.index('"before", agent)') < run.index("_HANDLERS[tool]")
    assert run.index("_HANDLERS[tool]") < run.index("await _note_pending(") < run.index("await turn.finish(st.written)")
    routes = (ROOT / "routes" / "code_routes.py").read_text(encoding="utf-8")
    for route in ('@router.get("/pending")', '@router.post("/pending/base")', '@router.post("/pending/accept")',
                  '@router.post("/pending/deny")', '@router.post("/pending/mine")', '@router.post("/pending/mine/clear")'):
        assert route in routes, route
