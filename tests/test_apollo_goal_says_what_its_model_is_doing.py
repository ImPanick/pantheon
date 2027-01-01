# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal's board says what its model is doing, and a model that stops is cut.

The owner's test on Cybertooth (2026-12-04): GLM 4.6v Flash wrote 170 tokens
and nothing after; qwen3.8-27b spent about two and a half minutes reading its
prompt. The board said "Thinking…" through both, and the run's time limit is
lifted on a local machine, so a stalled model held the goal with no end.

The run's phase is read from its own events, never by asking a model:
reading the prompt (with its size), writing (with the tokens so far), or a
tool. A model that sends nothing for too long while reading, or goes quiet
while writing, is cut, and the goal says which and what to try. A tool that
runs long is not the model's time. In the goal suite's world
(`tests/helpers/apollo_world.py`).
"""
from __future__ import annotations

import asyncio
import json

import pytest

import src.agent_loop as agent_loop
from src.apollo import watch
from tests.helpers.apollo_world import (APOLLO_URL, bash, goal_world, hold, plan,  # noqa: F401
                                        primary_request, report)

GARDEN = "Plan the garden"


def _frame(data):
    return f"data: {json.dumps(data)}\n\n"


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(watch, "FIRST_WORD_SECONDS", 0.3)
    monkeypatch.setattr(watch, "QUIET_SECONDS", 0.3)


@pytest.mark.asyncio
async def test_a_model_that_stops_writing_is_cut_and_the_goal_says_so(goal_world, quick, monkeypatch):
    w = goal_world

    async def stops_partway(candidates, messages, **kwargs):
        await primary_request(candidates, kwargs)
        yield _frame({"delta": "I will start with the beds and then " * 20})
        await asyncio.Event().wait()            # 170 tokens, then nothing

    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", stops_partway)
    tid = await w.go(GARDEN, model="m", endpoint_url=APOLLO_URL)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    q = goal["question"]
    assert q.startswith("The lead's run stopped: m stopped writing: nothing new for "), q
    assert "after 180 tokens." in q, q
    assert watch.STOPPED_PARTWAY in q and q.endswith("Run it again?"), q
    assert "ModelStalled" not in q
    assert any("m stopped writing" in line for _, line, _ in w.posted), w.posted


@pytest.mark.asyncio
async def test_a_model_that_never_starts_answering_is_cut_with_its_prompt_size(goal_world, quick):
    w = goal_world
    w.says("Planning lead", [hold(report("never comes"))])
    tid = await w.go(GARDEN, model="m", endpoint_url=APOLLO_URL)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    q = goal["question"]
    assert q.startswith("The lead's run stopped: m never started answering: it spent "), q
    assert "reading a prompt of about " in q and " tokens and sent nothing back." in q, q
    assert watch.READ_SLOW in q, q
    w.release()
    await w.quiet()


@pytest.mark.asyncio
async def test_the_board_says_reading_then_writing_from_the_runs_own_events(goal_world, monkeypatch):
    w = goal_world
    gate = asyncio.Event()
    wrote = asyncio.Event()
    calls = {"n": 0}

    async def slow_reader(candidates, messages, **kwargs):
        request = await primary_request(candidates, kwargs)
        calls["n"] += 1
        if calls["n"] == 1:
            calls["prompt_tokens"] = (agent_loop.estimate_tokens(request["messages"])
                                      + len(json.dumps(request["kwargs"]["tools"] or [])) // 4)
            await gate.wait()                   # reading the prompt
            yield _frame({"delta": "Looking at the beds. " * 8})
            wrote.set()
            await gate2.wait()                  # writing, then quiet for a moment
            yield _frame({"delta": plan("Look at the beds", done=1)})
        else:
            yield _frame({"delta": report("The garden plan is ready.")})
        yield "data: [DONE]\n\n"

    gate2 = asyncio.Event()
    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", slow_reader)
    out = await w.post("/api/apollo/tasks", {"title": GARDEN, "start": True, "model": "m",
                                             "endpoint_url": APOLLO_URL})
    tid = out["id"]

    async def phase():
        return (await w.get(f"/api/apollo/tasks/{tid}/run")).get("phase") or {}

    for _ in range(500):
        if (await phase()).get("kind") == "reading":
            break
        await asyncio.sleep(0.01)
    seen = await phase()
    assert seen["kind"] == "reading", seen
    assert seen["prompt_tokens"] > 0 and seen["round"] == 1, seen
    assert seen["prompt_tokens"] == calls["prompt_tokens"]
    assert seen["seconds"] >= 0

    gate.set()
    await asyncio.wait_for(wrote.wait(), 5)
    for _ in range(500):
        if (await phase()).get("kind") == "writing":
            break
        await asyncio.sleep(0.01)
    seen = await phase()
    assert seen["kind"] == "writing", seen
    assert seen["tokens"] == 42, seen
    assert seen["quiet_seconds"] >= 0 and "read_seconds" in seen, seen

    gate2.set()
    await w.quiet()
    assert (await w.task(tid))["state"] in ("done", "needs_you")


@pytest.mark.asyncio
async def test_a_tool_that_runs_long_is_not_the_models_time(goal_world, quick, monkeypatch):
    w = goal_world
    import src.tool_execution as tool_execution
    quick_end = tool_execution._execute_tool_block_impl

    async def slow_tool(block, **kwargs):
        if block.tool_type == "bash":
            await asyncio.sleep(1.0)            # well past both limits
        return await quick_end(block, **kwargs)

    monkeypatch.setattr(tool_execution, "_execute_tool_block_impl", slow_tool)
    w.says("Planning lead", [plan("Measure the beds"), bash("measure-beds"),
                             plan("Measure the beds", done=1), report("The beds are 4 by 8.")])
    tid = await w.go(GARDEN, model="m", endpoint_url=APOLLO_URL)
    goal = await w.task(tid)
    assert goal["state"] == "done", goal
    assert "measure-beds" in w.commands()


def test_a_run_that_is_not_a_goals_has_no_watch_and_no_phase():
    from src.task_scheduler import TaskScheduler
    s = TaskScheduler(None)
    s._runs()["r1"] = {"saying": "hi", "live_chars": 8}
    assert "phase" not in s.run_live("r1")


def test_the_sentences_round_their_numbers_for_a_person():
    clock = {"t": 0.0}
    slot = {}
    wt = watch.RunWatch(slot, "GLM 4.6v Flash", clock=lambda: clock["t"])
    wt.sent(1, 5_700)
    wt.saw({"delta": "x" * 680})                 # 170 tokens
    clock["t"] = 10_000.0
    assert wt.overdue().startswith("GLM 4.6v Flash stopped writing: nothing new for 167 min, after 170 tokens.")
    wt.sent(2, 5_700)
    clock["t"] += 150
    assert wt.overdue() is None
    clock["t"] += 900
    assert wt.overdue().startswith(
        "GLM 4.6v Flash never started answering: it spent 18 min reading a prompt of about 5.7k tokens")
