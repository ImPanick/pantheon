# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2403` / `B2404`. Nothing learns from a chat whose policy keeps nothing.

**`B2403`, measured on the tree before this row:** at the end of every agent
turn the loop recorded the turn's outcome and, with a teacher configured,
handed the teacher the whole conversation and saved a skill if the teacher
succeeded. Neither asked the turn's policy, so a Nobody turn that ended in
"I don't have a tool for that" left a row tied to its chat and sent its words
to the teacher, while the skills index and skill extraction beside it were
already withheld.

**`B2404`, measured on the tree before this row:** `POST /api/memory/extract`
read any chat the caller owned, a Nobody chat included, sent its history to the
task model and returned the facts it found, on their way to the Brain.

Now both ask the policy: the loop's ending runs only where the turn learns
into the shared skill library, and the extract route refuses a chat whose
policy keeps nothing in shared memory, before any model is asked.

Driven (`Law 20`): the real `stream_agent_loop` with a scripted model, and the
real `/api/memory/extract` from `setup_memory_routes`.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import src.agent_tools  # noqa: F401  (break the agent_tools <-> tool_parsing import cycle)
from src import nobody_mode


def _agent_turn(monkeypatch, policy):
    import src.agent_loop as agent_loop
    import src.teacher_escalation as te

    monkeypatch.setattr(agent_loop, "get_setting", lambda key, default=None: default, raising=False)
    monkeypatch.setattr(agent_loop, "get_mcp_manager", lambda: None, raising=False)
    monkeypatch.setattr(agent_loop, "estimate_tokens", lambda *a, **k: 10)
    monkeypatch.setattr(agent_loop, "blocked_tools_for_owner", lambda owner: set(), raising=False)

    async def fake_stream(*args, **kwargs):
        yield f"data: {json.dumps({'delta': 'I don’t have a tool for that.'})}\n\n"
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", fake_stream)
    seen = []
    monkeypatch.setattr(te, "note_turn_outcome", lambda **kw: seen.append("noted"))

    async def fake_teacher(**kw):
        seen.append("taught")
        if False:
            yield ""

    monkeypatch.setattr(te, "run_teacher_inline", fake_teacher)

    async def collect():
        return [c async for c in agent_loop.stream_agent_loop(
            "http://127.0.0.1:1/v1", "m", [{"role": "user", "content": "book my scan"}],
            max_rounds=1, owner="alice", session_id="s1")]

    with nobody_mode.turn_scope(policy):
        asyncio.run(collect())
    return seen


def test_an_ordinary_turn_is_noticed_and_offered_to_the_teacher(monkeypatch):
    assert _agent_turn(monkeypatch, nobody_mode.OPEN) == ["noted", "taught"]


@pytest.mark.parametrize("policy", [nobody_mode.KEEPS_NOTHING, nobody_mode.KEPT_APART])
def test_a_turn_that_learns_nothing_is_neither_noted_nor_taught(monkeypatch, policy):
    assert _agent_turn(monkeypatch, policy) == []


# ── `POST /api/memory/extract` ──────────────────────────────────────────────

def _extract(monkeypatch, name):
    from fastapi import HTTPException
    import routes.memory.memory_routes as mr

    asked = []

    async def fake_call(*args, **kwargs):
        asked.append(args)
        return json.dumps([{"text": "Alice has a scan on Friday"}])

    monkeypatch.setattr(mr, "llm_call_async", fake_call)
    monkeypatch.setattr(mr, "resolve_task_endpoint", lambda *a, **k: ("http://127.0.0.1:1/v1", "m", {}))
    monkeypatch.setattr(mr, "require_user", lambda request: "alice")
    monkeypatch.setattr(mr, "get_current_user", lambda request: "alice")
    sess = SimpleNamespace(name=name, owner="alice", endpoint_url="u", model="m", headers={},
                           history=[], get_context_messages=lambda: [
                               {"role": "user", "content": "I have a scan on Friday"}])
    router = mr.setup_memory_routes(SimpleNamespace(), SimpleNamespace(get_session=lambda sid: sess))
    endpoint = next(r.endpoint for r in router.routes if r.path == "/api/memory/extract")
    try:
        return asyncio.run(endpoint(SimpleNamespace(), session="s1")), asked
    except HTTPException as refused:
        return refused, asked


def test_an_ordinary_chat_is_read_for_memories(monkeypatch):
    result, asked = _extract(monkeypatch, "Trip plans")
    assert result == {"suggestions": ["Alice has a scan on Friday"]} and asked


def test_a_nobody_chat_is_not_read_for_memories(monkeypatch):
    result, asked = _extract(monkeypatch, "Nobody")
    assert getattr(result, "status_code", None) == 403
    assert asked == [], "the chat's words were sent to the task model"
