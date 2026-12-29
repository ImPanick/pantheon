# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal runs on the model picked for it, every agent on it, and nothing else.

The owner's test on Cybertooth (2026-12-04): a goal started with GLM 4.6v Flash
stalled; he stopped it and started it again with Gemma 4 E4B picked. LM Studio
loaded GLM again, then qwen3.8-27b, and Qwen did the work while Gemma sat idle.

Two causes. The goal kept no model: its lead's run read the model off Apollo's
own chat, which the pick in the deck never reached. And a lead's run took the
scheduled-work fallback chain behind its model, so when GLM failed to load the
run moved to the Background Tasks model without a word.

A goal now keeps the model it was started (or started again) with. Its lead,
any lead written for it and every teammate it hands work to run on that model.
A run of a goal has no fallback: when the picked model fails, the goal says so.
In the goal suite's world (`tests/helpers/apollo_world.py`).
"""
from __future__ import annotations

import pytest

from tests.helpers.apollo_world import APOLLO_MODEL, APOLLO_URL, bash, fleet, goal_world, plan, report  # noqa: F401
from tests.helpers.apollo_world import down


PICKED = "m"            # the second model the scripted endpoint lists
VM = "Workspace's Workstation (VM) prep-checks"
OPERATOR = {"name": "Workstation operator", "role": "Runs shell commands on the workstation",
            "steps": ["Run each command", "Report the output"], "tools": ["bash"]}


def _spy(w, monkeypatch):
    """Record the candidates every model call is given, then answer as the world does."""
    import src.agent_loop as agent_loop
    scripted = agent_loop.stream_llm_with_fallback
    w.routes = []

    async def spying(candidates, messages, **kwargs):
        system = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
        w.routes.append((system, [(c[0], c[1]) for c in candidates]))
        async for event in scripted(candidates, messages, **kwargs):
            yield event

    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", spying)


def _models_for(w, name):
    """Each call's candidates, as the models they name (the endpoint is the world's one)."""
    calls = [route for system, route in w.routes if f"You are {name}, leading a goal" in system]
    assert all(url.startswith(APOLLO_URL) for route in calls for url, _m in route), calls
    return [[m for _url, m in route] for route in calls]


@pytest.mark.asyncio
async def test_a_goal_started_with_a_model_runs_its_lead_on_it_alone(goal_world, monkeypatch):
    w = goal_world
    _spy(w, monkeypatch)
    w.says("Ops lead", [plan("Check the VM"), bash("uname -a"), plan("Check the VM", done=1), report("The VM is ready.")])
    tid = await w.go(VM, model=PICKED, endpoint_url=APOLLO_URL)

    calls = _models_for(w, "Ops lead")
    assert calls, "the lead never ran"
    assert all(route == [PICKED] for route in calls), calls
    goal = await w.task(tid)
    assert (goal["model"], goal["endpoint_url"]) == (PICKED, APOLLO_URL)
    assert goal["state"] == "done", goal


@pytest.mark.asyncio
async def test_starting_it_again_with_another_model_moves_the_goal_to_that_model(goal_world, monkeypatch):
    w = goal_world
    _spy(w, monkeypatch)
    w.says("Ops lead", [plan("Check the VM"), report("Half way.")], [report("The VM is ready.")])
    tid = await w.go(VM, model=APOLLO_MODEL, endpoint_url=APOLLO_URL)
    assert {r[0] for r in _models_for(w, "Ops lead")} == {APOLLO_MODEL}

    w.routes.clear()
    await w.post(f"/api/apollo/tasks/{tid}/start", {"model": PICKED, "endpoint_url": APOLLO_URL})
    await w.quiet()
    calls = _models_for(w, "Ops lead")
    assert calls and all(route == [PICKED] for route in calls), calls
    assert (await w.task(tid))["model"] == PICKED


@pytest.mark.asyncio
async def test_a_teammate_it_hands_work_to_runs_on_the_goals_model(goal_world, monkeypatch):
    w = goal_world
    _spy(w, monkeypatch)
    w.says("Ops lead",
           [plan("Hand the checks off"), fleet("delegate", lead=OPERATOR, brief="Run uname -a and report it."),
            report("Handed the checks to the Workstation operator.")],
           [plan("Hand the checks off", done=1), report("The VM checks passed.")])
    w.says("Workstation operator", [report("uname -a: Linux vm 6.8")])
    await w.go(VM, model=PICKED, endpoint_url=APOLLO_URL)

    teammate = _models_for(w, "Workstation operator")
    assert teammate, "the teammate never ran"
    assert all(route == [PICKED] for route in teammate), teammate


@pytest.mark.asyncio
async def test_a_goal_with_no_pick_still_runs_on_apollos_model(goal_world, monkeypatch):
    w = goal_world
    _spy(w, monkeypatch)
    w.says("Ops lead", [report("The VM is ready.")])
    tid = await w.go(VM)
    assert {r[0] for r in _models_for(w, "Ops lead")} == {APOLLO_MODEL}
    goal = await w.task(tid)
    assert goal["model"] is None, "a goal keeps only a model the person picked"


@pytest.mark.asyncio
async def test_when_the_picked_model_fails_nothing_else_takes_over_and_the_goal_says_so(goal_world, monkeypatch):
    """GLM was force-stopped while loading, and Qwen (the Background Tasks
    model) did the goal instead. Now the run has the picked model and no other."""
    w = goal_world
    import src.task_endpoint as task_endpoint

    def chain(**kw):
        pinned = task_endpoint._TASK_MODEL_PIN.get()
        if pinned is not None:
            return [pinned]
        return [(kw.get("fallback_url"), kw.get("fallback_model"), {}), (APOLLO_URL, APOLLO_MODEL, {})]

    monkeypatch.setattr(task_endpoint, "resolve_task_candidates", chain)
    _spy(w, monkeypatch)
    w.says("Ops lead", [down("Model failed to load")])
    tid = await w.go(VM, model=PICKED, endpoint_url=APOLLO_URL)

    calls = _models_for(w, "Ops lead")
    assert calls and all(route == [PICKED] for route in calls), calls
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert "Model failed to load" in goal["question"], goal["question"]


@pytest.mark.asyncio
async def test_a_model_no_endpoint_lists_is_refused_with_its_sentence(goal_world):
    w = goal_world
    out = await w.post("/api/apollo/tasks", {"title": VM, "start": True, "model": "gone-model",
                                             "endpoint_url": APOLLO_URL}, expect=409)
    assert "gone-model" in str(out), out


def test_a_goals_pick_moves_every_agent_on_it_and_no_pick_keeps_the_old_rule():
    from types import SimpleNamespace as NS
    from src.apollo import goal_lead as G, runs as R
    saved = NS(endpoint_url="http://gpu:8000/v1", model="their-pick")
    R._run_on(saved, NS(lead_agent="researcher"), APOLLO_URL, PICKED, picked=True)
    assert (saved.endpoint_url, saved.model) == (APOLLO_URL, PICKED)
    kept = NS(endpoint_url="http://gpu:8000/v1", model="their-pick")
    R._run_on(kept, NS(lead_agent="researcher"), APOLLO_URL, APOLLO_MODEL)
    assert (kept.endpoint_url, kept.model) == ("http://gpu:8000/v1", "their-pick")
    written = NS(endpoint_url="http://old:1/v1", model="old")
    R._run_on(written, NS(lead_agent=G.lead_id("0" * 20)), APOLLO_URL, APOLLO_MODEL)
    assert (written.endpoint_url, written.model) == (APOLLO_URL, APOLLO_MODEL)
