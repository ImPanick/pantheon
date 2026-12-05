# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outside agents in the Code window (`code-ide` P9, `B2329`).

The plan: "ACP host in agentd: run OpenCode, Claude Code, Codex, Goose or
OpenHands inside the person's workstation as selectable agents, with their
permission requests shown as Pantheon approval cards ... Tests: an ACP agent's
file write needs the same approval as Pantheon's".

A real Agent Client Protocol agent process (`tests/helpers/fake_acp_agent.py`,
newline JSON-RPC on its pipes) is driven through `src/code_acp.py` over a
stand-in workstation that runs it as the workstation's pipe processes do. Each
of its steps is held against the same step by Pantheon's own agent, through
the real gate (`ToolRunSecurityContext`) and the real rule store.
"""
import asyncio
import base64
import json
import os
import sys
from pathlib import Path

import pytest

from tests.helpers.import_state import clear_fake_database_modules
from tests.helpers.sqlite_db import make_temp_sqlite

clear_fake_database_modules()

import core.database as cdb
from core.database import ToolAllowRule

from src import code_acp as A
from src import tool_allow_rules
from src.tool_allow_rules import create_rule
from src.tool_capabilities import (TOOL_CLASSIFICATION_UNAVAILABLE, ToolRunSecurityContext,
                                   TrustRung)

_TS, _ENGINE, _TMPDB = make_temp_sqlite(cdb.Base.metadata)
AGENT = Path(__file__).with_name("helpers") / "fake_acp_agent.py"
ADA, BEA = "ada-acp", "bea-acp"


class Station:
    """The workstation's pipe processes, files and `exec`, for one account."""

    def __init__(self, *, has=("opencode",), agent_args=()):
        self.has = has
        self.agent_args = list(agent_args)
        self.procs = {}
        self.opened = []

    async def exec(self, account, command, **kw):
        return {"stdout": "".join(f"{c}\t/usr/bin/{c}\n" for c in self.has), "exit_code": 0}

    async def read(self, account, path, **kw):
        from src.workstation_client import WorkstationError
        try:
            return {"data": Path(path).read_bytes()}
        except FileNotFoundError:
            raise WorkstationError("not_found", "No such file.")

    async def write(self, account, path, data, **kw):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(data)
        return {"path": path}

    async def proc(self, name, account, body=None):
        body = body or {}
        if name == "proc_open":
            self.opened.append(body)
            p = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(AGENT), *self.agent_args,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=body.get("cwd"))
            pid = f"p{len(self.procs)}"
            state = {"p": p, "out": bytearray(), "more": asyncio.Event()}

            async def pump():
                while True:
                    chunk = await p.stdout.read(65536)
                    if not chunk:
                        break
                    state["out"].extend(chunk)
                    state["more"].set()
                state["more"].set()
            state["pump"] = asyncio.create_task(pump())
            self.procs[pid] = state
            return {"id": pid}
        state = self.procs[body["id"]]
        p = state["p"]
        if name == "proc_write":
            p.stdin.write(base64.b64decode(body["data_b64"]))
            await p.stdin.drain()
            return {"written": True}
        if name == "proc_read":
            if body.get("stream") == "err":
                return {"data_b64": "", "next": 0}
            since = int(body.get("since") or 0)
            if len(state["out"]) <= since and not state["pump"].done():
                state["more"].clear()
                try:
                    await asyncio.wait_for(state["more"].wait(), (body.get("wait_ms") or 0) / 1000)
                except asyncio.TimeoutError:
                    pass
            data = bytes(state["out"][since:])
            return {"data_b64": base64.b64encode(data).decode(), "next": since + len(data),
                    "running": not (state["pump"].done() and len(state["out"]) <= since + len(data))}
        if name == "proc_close":
            if p.returncode is None:
                p.kill()
                await p.wait()
            return {"closed": True}
        raise AssertionError(name)


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    monkeypatch.setitem(sys.modules, "core.database", cdb)
    parent = sys.modules.get("core")
    if parent is not None:
        monkeypatch.setattr(parent, "database", cdb, raising=False)
    monkeypatch.setattr(cdb, "SessionLocal", _TS)
    monkeypatch.setattr(tool_allow_rules, "SNAPSHOT_TTL_SECONDS", 0.0)
    monkeypatch.setattr("src.agent_loop.resolve_trust_rung", lambda: TrustRung.GATE_ON_UNTRUSTED)
    monkeypatch.setattr("src.agent_loop.role_trust_rung_floor", lambda owner: None, raising=False)
    monkeypatch.setattr("src.approval_mode.workstation_lift_for", lambda owner, **k: False)
    A._SESSIONS.clear()
    A._FOUND.clear()
    yield
    db = _TS()
    try:
        db.query(ToolAllowRule).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _pantheons(owner, root, **extra):
    """The gate Pantheon's own agent answers with, after outside content."""
    from src.tool_allow_rules import rule_stop_lookup_for
    return ToolRunSecurityContext(external_untrusted_context_seen=True,
                                  rule_stop_lookup=rule_stop_lookup_for(owner=owner, workspace=root),
                                  **extra)


async def _until(s, test, since=0, timeout=10.0):
    """The events from `since` until one passes `test`."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    pos = since
    while True:
        got = await A.poll(s.account, s.id, since=pos, wait_s=0.2)
        for ev in got["events"]:
            if test(ev):
                return ev
        pos = got["next"]
        if loop.time() > end:
            raise AssertionError(f"not seen; events: {[e for e in s.events]}")


def _said(s):
    return [e["text"] for e in s.events if e.get("type") == "text" and e.get("role") == "agent"]


async def _turn(s, text):
    since = s.seq
    await s.prompt(text)
    return since


def run(coro):
    return asyncio.run(coro)


# ── finding and starting ───────────────────────────────────────────────────

def test_the_picker_lists_every_agent_and_which_the_workstation_has(tmp_path):
    got = run(A.agents(Station(has=("opencode", "codex-acp")), ADA, str(tmp_path)))
    by = {a["id"]: a for a in got}
    assert set(by) == {"opencode", "claude", "codex", "goose", "gemini", "openhands"}
    assert by["opencode"]["found"] and by["codex"]["found"] and not by["claude"]["found"]
    assert "claude-agent-acp" in by["claude"]["install"]


def test_an_agent_the_workstation_lacks_says_how_to_add_it(tmp_path):
    with pytest.raises(A.AcpError) as e:
        run(A.start(Station(has=()), ADA, str(tmp_path), "goose", owner=ADA))
    assert e.value.status == 404 and "goose" in e.value.message.lower()


def test_it_starts_in_the_project_asking_before_it_acts(tmp_path):
    async def go():
        st = Station()
        s = await A.start(st, ADA, str(tmp_path), "opencode", owner=ADA)
        assert s.status == "idle" and s.acp_session == "s-1"
        opened = st.opened[0]
        assert opened["kind"] == "pipe" and opened["cwd"] == str(tmp_path)
        assert opened["command"].endswith("exec opencode acp")
        perm = json.loads(opened["env"]["OPENCODE_CONFIG_CONTENT"])["permission"]
        assert perm == {"edit": "ask", "bash": "ask", "webfetch": "ask"}
        await A.stop(ADA, s.id)
        assert s.status == "ended"
    run(go())


def test_an_agent_that_needs_signing_in_says_how(tmp_path):
    with pytest.raises(A.AcpError) as e:
        run(A.start(Station(agent_args=["needs-login"]), ADA, str(tmp_path), "opencode", owner=ADA))
    assert e.value.status == 401 and "opencode auth login" in e.value.message


# ── the same approval as Pantheon's ────────────────────────────────────────

def test_an_acp_agents_file_write_needs_the_same_approval_as_pantheons(tmp_path):
    async def go():
        s = await A.start(Station(), ADA, str(tmp_path), "opencode", owner=ADA)
        target = tmp_path / "app.py"
        args = A.content_of("write_file", {"path": str(target), "content": "print(1)"})
        mine = _pantheons(ADA, str(tmp_path)).decision_for("write_file", args)
        assert not mine.allowed                                     # Pantheon's own asks
        since = await _turn(s, f"write {target} print(1)")
        ask = (await _until(s, lambda e: e["type"] == "ask", since))["ask"]
        assert ask["kind"] == "write" and ask["detail"] == "app.py"
        assert ask["sentence"] == mine.reason                       # the same card, word for word
        assert not target.exists()                                  # nothing until the yes
        s.answer(ask["id"], "reject")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert not target.exists() and _said(s)[-1].startswith("refused: You said no")
        since = await _turn(s, f"write {target} print(2)")
        ask = (await _until(s, lambda e: e["type"] == "ask", since))["ask"]
        s.answer(ask["id"], "allow")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert target.read_text() == "print(2)" and _said(s)[-1] == "wrote"
        assert any(e["type"] == "wrote" and e["path"] == "app.py" for e in s.events)
        await A.stop(ADA, s.id)
    run(go())


def test_a_never_rule_refuses_its_write_as_it_refuses_pantheons(tmp_path):
    create_rule(ADA, "write_file", "glob", "*/.env", effect="deny")

    async def go():
        s = await A.start(Station(), ADA, str(tmp_path), "opencode", owner=ADA)
        target = tmp_path / ".env"
        mine = _pantheons(ADA, str(tmp_path), approval_gate_bypassed=True).decision_for(
            "write_file", A.content_of("write_file", {"path": str(target), "content": "KEY=1"}))
        assert mine.classification == TOOL_CLASSIFICATION_UNAVAILABLE
        since = await _turn(s, f"write {target} KEY=1")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert not target.exists()
        assert not any(e["type"] == "ask" for e in s.events)       # no card lifts it
        assert any(e["type"] == "refused" for e in s.events)
        await A.stop(ADA, s.id)
    run(go())


def test_computer_use_lets_its_write_run_as_it_lets_pantheons(tmp_path, monkeypatch):
    monkeypatch.setattr("src.approval_mode.workstation_lift_for", lambda owner, **k: True)

    async def go():
        s = await A.start(Station(), ADA, str(tmp_path), "opencode", owner=ADA)
        target = tmp_path / "lib" / "a.py"
        mine = _pantheons(ADA, str(tmp_path), workstation_lift=True,
                          workstation_lookup=lambda t, c: True).decision_for(
            "write_file", A.content_of("write_file", {"path": str(target), "content": "x"}))
        assert mine.allowed
        since = await _turn(s, f"write {target} x")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert target.read_text() == "x" and not any(e["type"] == "ask" for e in s.events)
        await A.stop(ADA, s.id)
    run(go())


def test_its_permission_request_is_a_card_and_a_yes_covers_that_one_write(tmp_path):
    async def go():
        s = await A.start(Station(), ADA, str(tmp_path), "opencode", owner=ADA)
        target = tmp_path / "b.py"
        since = await _turn(s, f"edit {target} y = 2")
        ask = (await _until(s, lambda e: e["type"] == "ask", since))["ask"]
        assert ask["kind"] == "permission" and ask["title"] == f"Edit {target}"
        s.answer(ask["id"], "allow")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        # The agent was told "once", never "always", so it asks again next time.
        assert 'permission: {"outcome": "selected", "optionId": "once"}' in _said(s)
        assert target.read_text() == "y = 2"
        assert sum(1 for e in s.events if e["type"] == "ask") == 1   # not asked twice
        since = await _turn(s, f"write {target} y = 3")
        await _until(s, lambda e: e["type"] == "ask", since)          # the yes was for one write
        await A.stop(ADA, s.id)
    run(go())


def test_its_command_is_judged_as_pantheons_bash_and_a_session_yes_holds(tmp_path):
    create_rule(ADA, "bash", "glob", "git push *", effect="deny")

    async def go():
        s = await A.start(Station(), ADA, str(tmp_path), "opencode", owner=ADA)
        since = await _turn(s, "run rm -rf build")
        ask = (await _until(s, lambda e: e["type"] == "ask", since))["ask"]
        assert ask["detail"] == "rm -rf build"
        s.answer(ask["id"], "allow_session")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        since = await _turn(s, "run make test")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert not any(e["type"] == "ask" and e["seq"] >= since for e in s.events)
        assert _said(s)[-1] == 'permission: {"outcome": "selected", "optionId": "once"}'
        since = await _turn(s, "run git push origin main")
        await _until(s, lambda e: e["type"] == "turn_end", since)     # a Never still holds
        assert _said(s)[-1] == 'permission: {"outcome": "selected", "optionId": "no"}'
        await A.stop(ADA, s.id)
    run(go())


def test_it_reads_inside_the_project_and_nothing_outside(tmp_path):
    async def go():
        (tmp_path / "r.txt").write_text("one\ntwo\n")
        s = await A.start(Station(), ADA, str(tmp_path), "opencode", owner=ADA)
        since = await _turn(s, f"read {tmp_path / 'r.txt'}")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert _said(s)[-1] == "read: one\ntwo\n"
        since = await _turn(s, "read /etc/passwd")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert "outside the project" in _said(s)[-1]
        since = await _turn(s, f"write {tmp_path}/../escape.txt x")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert not (tmp_path.parent / "escape.txt").exists()
        await A.stop(ADA, s.id)
    run(go())


# ── whose, and how many ────────────────────────────────────────────────────

def test_another_persons_session_is_not_found_and_three_at_once_is_the_most(tmp_path):
    async def go():
        st = Station()
        started = [await A.start(st, ADA, str(tmp_path), "opencode", owner=ADA)
                   for _ in range(A.MAX_PER_ACCOUNT)]
        with pytest.raises(A.AcpError) as e:
            await A.start(st, ADA, str(tmp_path), "opencode", owner=ADA)
        assert e.value.status == 409
        with pytest.raises(A.AcpError) as e:
            A.session(BEA, started[0].id)
        assert e.value.status == 404
        assert A.sessions(BEA) == [] and len(A.sessions(ADA, str(tmp_path))) == 3
        for s in started:
            await A.stop(ADA, s.id)
    run(go())


# ── reading its requests ───────────────────────────────────────────────────

def test_each_kind_of_request_is_read_as_the_step_pantheon_would_take():
    root = "/home/ada/shop"
    assert A.step_of({"kind": "edit", "locations": [{"path": "/home/ada/shop/a.py"}]}, root) == \
        ("write_file", {"path": "/home/ada/shop/a.py", "content": ""})
    assert A.step_of({"kind": "execute", "rawInput": {"command": ["git", "push", "-f"]}}, root) == \
        ("bash", {"command": "git push -f"})
    assert A.step_of({"kind": "execute", "title": "npm test"}, root) == ("bash", {"command": "npm test"})
    assert A.step_of({"kind": "fetch", "rawInput": {"url": "https://e.org"}}, root) == \
        ("web_fetch", {"url": "https://e.org"})
    assert A.step_of({"kind": "delete", "locations": [{"path": "/home/ada/shop/x"}]}, root)[0] == "bash"
    assert A.step_of({"kind": "think"}, root) == (None, {})


def test_a_yes_is_only_ever_once_for_the_agent():
    opts = [{"optionId": "a", "kind": "allow_always"}, {"optionId": "o", "kind": "allow_once"},
            {"optionId": "r", "kind": "reject_once"}]
    assert A._outcome(opts, "allow_session") == {"outcome": {"outcome": "selected", "optionId": "o"}}
    assert A._outcome(opts, "reject")["outcome"]["optionId"] == "r"
    assert A._outcome(opts[:1], "allow") == {"outcome": {"outcome": "cancelled"}}
    assert A._outcome(opts, "cancelled") == {"outcome": {"outcome": "cancelled"}}


def test_something_pantheon_cannot_read_always_asks():
    ctx = ToolRunSecurityContext(approval_gate_bypassed=True)
    assert A.judge(ctx, None, {})[0] == "ask"




# ── Pantheon's own three answers ───────────────────────────────────────────

def test_allow_for_this_task_holds_to_the_end_of_the_message_and_no_further(tmp_path):
    async def go():
        s = await A.start(Station(), ADA, str(tmp_path), "opencode", owner=ADA)
        since = await _turn(s, "run rm -rf build")
        ask = (await _until(s, lambda e: e["type"] == "ask", since))["ask"]
        # The card carries the step as Pantheon's gate read it, so its allow
        # rule chooser offers the same rule Pantheon's own card would.
        assert ask["tool"] == "bash" and ask["content"] == "rm -rf build"
        assert ask["workspace"] == str(tmp_path)
        s.answer(ask["id"], "allow_turn")
        assert s.security.approval_gate_bypassed is True             # for the rest of this message
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert s.security.approval_gate_bypassed is False            # and asked again after it
        since = await _turn(s, "run make test")
        ask = (await _until(s, lambda e: e["type"] == "ask", since))["ask"]
        s.answer(ask["id"], "reject")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert _said(s)[-1] == 'permission: {"outcome": "selected", "optionId": "no"}'
        await A.stop(ADA, s.id)
    run(go())


def test_allow_for_this_task_does_not_undo_allow_for_this_chat(tmp_path):
    async def go():
        s = await A.start(Station(), ADA, str(tmp_path), "opencode", owner=ADA)
        since = await _turn(s, "run rm -rf build")
        ask = (await _until(s, lambda e: e["type"] == "ask", since))["ask"]
        s.answer(ask["id"], "allow_session")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        assert s.security.approval_gate_bypassed is True
        assert s._turn_lift is False
        await A.stop(ADA, s.id)
    run(go())


def test_an_answer_pantheon_does_not_have_is_refused(tmp_path):
    async def go():
        s = await A.start(Station(), ADA, str(tmp_path), "opencode", owner=ADA)
        since = await _turn(s, "run rm -rf build")
        ask = (await _until(s, lambda e: e["type"] == "ask", since))["ask"]
        with pytest.raises(A.AcpError) as e:
            s.answer(ask["id"], "allow_always")
        assert e.value.status == 400
        s.answer(ask["id"], "reject")
        await _until(s, lambda e: e["type"] == "turn_end", since)
        await A.stop(ADA, s.id)
    run(go())


def test_only_a_person_answers_an_outside_agents_card(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.code_routes as code_routes

    async def station(request):
        return Station(), ADA
    monkeypatch.setattr(code_routes, "require_user", lambda request: ADA)
    monkeypatch.setattr(code_routes, "_station", station)
    app = FastAPI()
    app.include_router(code_routes.setup_code_routes())
    c = TestClient(app)
    body = {"session": "abc123", "ask": "x", "answer": "allow"}
    from core.middleware import INTERNAL_TOOL_HEADER
    refused = c.post("/api/code/acp/answer", json=body, headers={INTERNAL_TOOL_HEADER: "t"})
    assert refused.status_code == 403 and "Only you can answer" in refused.json()["detail"]
    assert c.post("/api/code/acp/answer", json=body).status_code == 404   # a person, no such session


# ── the Code window's side ─────────────────────────────────────────────────

def test_the_window_draws_its_questions_on_pantheons_own_card():
    import subprocess
    script = r"""
import { acpOptions, foldEvents, answerWords, answerOf, askPayload, isAcpValue } from './static/js/codeAcp.js';
const folded = foldEvents([
  {type: 'ready', name: 'OpenCode'},
  {type: 'text', role: 'user', text: 'fix it'},
  {type: 'text', role: 'agent', text: 'On '}, {type: 'text', role: 'agent', text: 'it.'},
  {type: 'tool', id: 't1', title: 'Edit app.py', kind: 'edit', status: 'pending', paths: ['app.py']},
  {type: 'plan', entries: [{content: 'a', status: 'pending'}]},
  {type: 'tool', id: 't1', status: 'completed'},
  {type: 'plan', entries: [{content: 'a', status: 'completed'}]},
  {type: 'ask', ask: {id: 'q1', title: 'Run make'}},
  {type: 'answered', id: 'q1', answer: 'allow_turn'},
  {type: 'refused', title: 'Write .env', text: 'Your rules say no.'},
]);
const card = askPayload({id: 'q1', title: 'Run rm -rf build', sentence: 'Why it asks.', tool: 'bash', content: 'rm -rf build', workspace: '/w'}, 'OpenCode');
const out = {
  kinds: folded.items.map((i) => i.kind),
  agent: folded.items[2].text,
  tool: folded.items[3].status,
  plans: folded.items.filter((i) => i.kind === 'plan').length,
  answered: folded.items.find((i) => i.kind === 'ask').answer,
  note: folded.items[folded.items.length - 1].text,
  options: acpOptions([{id: 'goose', name: 'Goose', found: false, install: 'x'}, {id: 'opencode', name: 'OpenCode', found: true}]),
  words: ['allow', 'allow_turn', 'allow_session', 'reject', 'cancelled', 'nope'].map(answerWords),
  answers: ['approve_task', 'approve', 'deny', 'APPROVE', 'other'].map(answerOf),
  card, acp: isAcpValue('acp:opencode'), notacp: isAcpValue('build'),
};
console.log(JSON.stringify(out));
"""
    got = json.loads(subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True,
                                    text=True, check=True, cwd=".").stdout)
    assert got["kinds"] == ["note", "user", "agent", "tool", "plan", "ask", "note"]
    assert got["agent"] == "On it." and got["tool"] == "completed" and got["plans"] == 1
    assert got["answered"] == "allow_turn" and got["note"] == "Not allowed: Write .env. Your rules say no."
    assert [o["value"] for o in got["options"]] == ["acp:opencode", "acp:goose"]
    assert got["options"][1]["disabled"] is True and got["options"][1]["label"] == "Goose (not installed)"
    assert got["words"] == ["Allowed once", "Allowed for this task", "Allowed for this chat",
                            "Not allowed", "Withdrawn", ""]
    assert got["answers"] == ["allow_turn", "allow_session", "reject", "allow_session", ""]
    card = got["card"]
    assert card["kind"] == "tool_approval" and card["approval_id"] == "q1"
    assert card["question"] == "OpenCode: Run rm -rf build" and card["description"] == "Why it asks."
    assert [o["value"] for o in card["options"]] == ["approve_task", "approve", "deny"]
    assert card["action"] == {"tool": "bash", "content": "rm -rf build", "workspace": "/w"}
    assert got["acp"] is True and got["notacp"] is False
