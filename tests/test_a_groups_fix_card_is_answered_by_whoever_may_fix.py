# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2675` — a fix card on a group's host is answered by anyone the group lets
fix it, through the run's own door, and the first answer wins.

The plan the owner approved on 2026-12-22: *"A group-owned host's card goes to
its members with change rights, and the first to answer wins."*

**Measured before this file:** `POST /api/tasks/{id}/runs/{run_id}/answer`
was the task owner's alone (anyone else a 404), so a fix on a group's host
waited on one person.

Driven: the real scheduler, loop, gate, approval store and route (the walker
harness `test_a_plain_task_waits_for_your_yes.py` uses); the model's words are
scripted and the far end of the tool records. Who may fix the host is the one
stub, so the door's own rule is what is measured.
"""

import json

import pytest

from src.task_scheduler import TaskScheduler
from src.tool_approvals import tool_approval_store
from tests.helpers.walker_harness import app_for, client_for, make_db, records_of, runs_of, settle

pytestmark = pytest.mark.asyncio

ENDPOINT = dict(model="scripted", endpoint_url="http://127.0.0.1:9/v1")
FIX = {"action": "fix", "host": "r430", "found": "/var at 94%, full in about 6 hours",
       "steps": ["journalctl --vacuum-time=7d"], "check": {"verb": "disk"}}


@pytest.fixture()
def world(monkeypatch, tmp_path):
    import src.agent_loop as agent_loop
    import src.tool_execution as tool_execution
    import src.task_endpoint as task_endpoint
    from src import hosts as H
    from src.agent_tools import hosts_tools as HT

    factory = make_db(monkeypatch, tmp_path / "fix.db")
    tool_approval_store._pending.clear()
    script, executed, audit = [], [], []

    async def model(candidates, messages, **kwargs):
        said = script.pop(0) if script else "All done."
        yield f"data: {json.dumps({'delta': said})}\n\n"
        yield "data: [DONE]\n\n"

    async def far_end(block, **kwargs):
        executed.append((block.tool_type, block.content))
        return f"{block.tool_type}: ran", {"output": "fixed", "exit_code": 0}

    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", model)
    monkeypatch.setattr(agent_loop, "get_mcp_manager", lambda: None, raising=False)
    monkeypatch.setattr(agent_loop, "estimate_tokens", lambda *a, **k: 10)
    monkeypatch.setattr(agent_loop, "blocked_tools_for_owner", lambda owner: set(), raising=False)
    monkeypatch.setattr(tool_execution, "_execute_tool_block_impl", far_end)
    monkeypatch.setattr(task_endpoint, "resolve_task_candidates", lambda **kw: [])
    monkeypatch.setattr(HT, "withheld_because", lambda owner: None)
    monkeypatch.setattr(HT, "unavailable_reason", lambda owner, **kw: None)
    # Who the group lets fix r430: bob and carol; dave may only diagnose.
    monkeypatch.setattr(H, "may_answer_fix",
                        lambda summary, owner, user, *, admin: (summary or {}).get("kind") == "host_fix"
                        and (summary or {}).get("host") == "r430" and user in ("bob", "carol"))
    import src.events as ev
    monkeypatch.setattr(ev, "record_access_audit", lambda action, **kw: audit.append((action, kw)) or True)
    s = TaskScheduler(None)
    s._log_to_assistant = lambda *a, **k: None

    class World:
        pass
    w = World()
    w.factory, w.script, w.executed, w.s, w.audit = factory, script, executed, s, audit
    w.app = app_for(factory, s, monkeypatch)
    return w


async def _park(w):
    from core.database import ScheduledTask
    db = w.factory()
    db.add(ScheduledTask(id="alert", owner="alice", name="Alert: disk on r430", task_type="llm",
                         prompt="Look into the alert.", status="active", trigger_type="webhook", **ENDPOINT))
    db.commit()
    db.close()
    w.script.append("```host\n" + json.dumps(FIX) + "\n```")
    await w.s._execute_task("alert")
    run = runs_of(w.factory, "alert")[-1]
    [rec] = records_of(w.factory, run["id"])
    return run, rec


async def test_a_member_who_may_fix_answers_and_the_first_answer_wins(world):
    w = world
    run, rec = await _park(w)
    card = rec["waiting"]["approval"]
    assert card["summary"]["kind"] == "host_fix" and card["summary"]["host"] == "r430"
    url = f"/api/tasks/alert/runs/{run['id']}/answer"
    body = {"approval_id": card["approval_id"], "decision": "approve_task"}
    async with client_for(w.app) as client:
        dave = await client.post(url, headers={"x-test-user": "dave"}, json=body)
        assert dave.status_code == 404
        assert tool_approval_store.peek(card["approval_id"]) is not None, "dave consumed nothing"
        bob = await client.post(url, headers={"x-test-user": "bob"}, json=body)
        assert bob.status_code == 200, bob.text
        await settle(w.s)
        carol = await client.post(url, headers={"x-test-user": "carol"}, json=body)
        assert carol.status_code == 409
    assert [t for t, _ in w.executed] == ["host"]
    [(action, row)] = [a for a in w.audit if a[0] == "host_fix_answered"]
    assert row["actor"] == "bob" and row["subject"] == "alice"
    assert row["detail"]["host"] == "r430" and row["detail"]["decision"] == "approve_task"


async def test_another_persons_card_that_is_not_a_fix_is_still_theirs_alone(world):
    w = world
    from core.database import ScheduledTask
    db = w.factory()
    db.add(ScheduledTask(id="other", owner="alice", name="Replies", task_type="llm", prompt="Reply.",
                         status="active", trigger_type="webhook", **ENDPOINT))
    db.commit()
    db.close()
    from src.event_bus import TRIGGER_SOURCE_WEBHOOK, WEBHOOK_PAYLOAD_FIELDS, build_trigger
    w.script.append("```bash\nprintf hi\n```")
    await w.s._execute_task("other", trigger=build_trigger(
        TRIGGER_SOURCE_WEBHOOK, "webhook", {"body": "run printf"}, fields=WEBHOOK_PAYLOAD_FIELDS))
    run = runs_of(w.factory, "other")[-1]
    [rec] = records_of(w.factory, run["id"])
    approval_id = rec["waiting"]["approval"]["approval_id"]
    async with client_for(w.app) as client:
        bob = await client.post(f"/api/tasks/other/runs/{run['id']}/answer", headers={"x-test-user": "bob"},
                                json={"approval_id": approval_id, "decision": "approve_task"})
    assert bob.status_code == 404
    assert tool_approval_store.peek(approval_id) is not None
