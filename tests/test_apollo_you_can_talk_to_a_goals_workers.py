# SPDX-License-Identifier: AGPL-3.0-or-later
"""The person talks to a goal's workers while they work, directly or through
Apollo.

The owner (2026-12-04): "I want to be able to talk to Gemma or whatever prime
model is there.. then it does what you do (or dispatch) - either forwards the
message to the model, or it responds... I also want to be able to open and
talk to the worker model that was just spawned too."

A lead's task chat sent its words as a steer (`POST /api/chat/steer`), but
the route only takes a steer for a run `agent_runs` holds as steerable, and
an Apollo run is the scheduler's, so it was never held: the steer was
refused and the chat started a second turn in the same session beside the
run, which never heard a word. Now a lead's run is steerable while it
streams, and the words land at its next step.

Apollo's own chat forwards the person's words with `apollo` action `tell`:
to a lead that is working, at its next step; to one waiting on the person,
as their answer, and it runs again; to one that isn't running, nothing, and
Apollo is told so. In the goal suite's world (`tests/helpers/apollo_world.py`).
"""
from __future__ import annotations

import json

import pytest

from src import agent_runs
from src.agent_loop import submit_steer
from src.apollo import tool
from tests.helpers.apollo_world import (APOLLO_URL, OWNER, bash, fleet, goal_world, hold,  # noqa: F401
                                        plan, report)

GARDEN = "Plan the garden"
LEAD = "Planning lead"


async def _held_goal(w):
    """A goal whose lead is mid-turn: its first model call is held open."""
    w.says(LEAD, [hold(plan("Look at the beds", done=1)), bash("cat beds.txt"), report("Beds planned.")])
    out = await w.post("/api/apollo/tasks", {"title": GARDEN, "start": True,
                                             "model": "m", "endpoint_url": APOLLO_URL})
    await w.until(lambda: w.holding)
    chat = await w.get(f"/api/apollo/tasks/{out['id']}/chat")
    return out["id"], chat["session_id"]


def _tell(task_id, text):
    return tool.apollo(json.dumps({"action": "tell", "id": task_id, "text": text}),
                       session_id="apollo-chat", owner=OWNER)


def _heard_after_first(w):
    return "\n".join(str(m.get("content") or "")
                     for h in w.heard if h["who"] == LEAD and h["turn"] >= 1
                     for m in h["messages"])


@pytest.mark.asyncio
async def test_a_working_leads_run_takes_the_persons_words_at_its_next_step(goal_world):
    w = goal_world
    tid, sid = await _held_goal(w)
    assert agent_runs.is_steerable(sid), "the lead's run refused a steer while it worked"
    assert submit_steer(sid, "Leave the roses where they are.")["accepted"]
    w.release()
    await w.quiet()
    assert "Leave the roses where they are." in _heard_after_first(w)
    assert not agent_runs.is_steerable(sid), "a finished run still took steers"
    goal = await w.task(tid)
    assert goal["state"] == "done", goal["question"]


@pytest.mark.asyncio
async def test_apollo_passes_the_persons_words_to_a_working_lead(goal_world):
    w = goal_world
    tid, _sid = await _held_goal(w)
    out = await _tell(tid, "Leave the roses where they are.")
    assert out["exit_code"] == 0, out
    assert out["output"] == f"{LEAD} on “{GARDEN}” takes that at its next step.", out
    w.release()
    await w.quiet()
    told = _heard_after_first(w)
    assert "Leave the roses where they are." in told
    assert "through Apollo" in told, "the lead can't tell the words came from the person via Apollo"


@pytest.mark.asyncio
async def test_apollo_answers_a_lead_that_waits_on_the_person_and_it_runs_again(goal_world):
    w = goal_world
    # Its first two runs only talk: it is sent back once, then asks.
    w.says(LEAD, [report("Beds planned.")], [report("Beds planned.")], [report("Roses kept.")])
    tid = await w.go(GARDEN, model="m", endpoint_url=APOLLO_URL)
    asked = await tool.apollo(json.dumps({"action": "ask", "id": tid, "question": "Keep the roses?"}),
                              session_id="apollo-chat", owner=OWNER)
    assert asked["exit_code"] == 0, asked
    assert (await w.task(tid))["state"] == "needs_you"
    out = await _tell(tid, "Yes, keep them.")
    assert out["exit_code"] == 0, out
    assert out["output"] == f"Answered “{GARDEN}” for you, and {LEAD} is running again.", out
    await w.quiet()
    assert "Yes, keep them." in w.told(LEAD, run=2)


@pytest.mark.asyncio
async def test_apollo_is_told_when_a_lead_isnt_running_and_nothing_is_sent(goal_world):
    w = goal_world
    w.says(LEAD, [bash("cat beds.txt"), plan("Look at the beds", done=1), report("Beds planned.")])
    tid = await w.go(GARDEN, model="m", endpoint_url=APOLLO_URL)
    assert (await w.task(tid))["state"] == "done"
    out = await _tell(tid, "Leave the roses.")
    assert out["exit_code"] == 1, out
    assert out["error"] == (f"{LEAD} on “{GARDEN}” isn't running, so nothing reached it. "
                            "Start it with start_task, or tell the person."), out


VM = "Workspace's Workstation (VM) prep-checks"
OPERATOR = {"name": "Workstation operator", "role": "Runs shell commands on the workstation",
            "steps": ["Run each command", "Report the output"], "tools": ["bash"]}


@pytest.mark.asyncio
async def test_a_spawned_worker_says_what_it_is_doing_on_the_team_and_takes_words(goal_world):
    """The board's team lists each worker with what its model is doing right
    now, read from its run, and the person can talk to the worker itself."""
    w = goal_world
    w.says("Ops lead",
           [plan("Hand the checks off"), fleet("delegate", lead=OPERATOR, brief="Run uname -a and report it."),
            report("Handed the checks to the Workstation operator.")],
           [report("The VM checks passed.")])
    w.says("Workstation operator", [hold(plan("Run uname -a")), report("uname -a: Linux vm 6.8")])
    out = await w.post("/api/apollo/tasks", {"title": VM, "start": True, "model": "m", "endpoint_url": APOLLO_URL})
    await w.until(lambda: w.holding)
    team = await w.team(out["id"])
    by = {m["lead_name"]: m for m in team["members"]}
    worker = by["Workstation operator"]
    assert worker["state"] == "working"
    assert worker["now"]["kind"] == "reading", worker
    assert worker["now"]["prompt_tokens"] > 0, worker
    assert by["Ops lead"].get("now") is None, "a lead waiting on its team isn't running"

    sid = (await w.get(f"/api/apollo/tasks/{worker['id']}/chat"))["session_id"]
    assert agent_runs.is_steerable(sid)
    assert submit_steer(sid, "Run uptime too.")["accepted"]
    w.release()
    await w.quiet()
    later = "\n".join(str(m.get("content") or "") for h in w.heard
                      if h["who"] == "Workstation operator" and h["turn"] >= 1 for m in h["messages"])
    assert "Run uptime too." in later


def test_tell_is_in_the_tools_schema_and_counts_as_a_write():
    from src.tool_capabilities import _PRIVATE_ACTION_WRITES
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    assert "tell" in tool.ACTIONS and "tell" in tool.WRITE_ACTIONS
    assert "tell" in _PRIVATE_ACTION_WRITES["apollo"]
    schema = next(s for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == "apollo")
    assert "tell" in schema["function"]["parameters"]["properties"]["action"]["enum"]
