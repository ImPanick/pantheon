# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal never reads Done with nothing in it, and an empty run says why.

The owner's test on Cybertooth (2026-12-04): an earlier goal, "Update and Prep
the VM", sat in the rail as Done with "(no output)" for its outcome, and a run
on a light local model that gave nothing said only "Its model answered
nothing."

An empty run is a failure that names the model and the likely cause, read off
the run itself with no model asked (`failure_explain`'s way): a model that only
reasoned, one that answered nothing, one that stopped with an error. Mark done
on a goal whose lead left only "(no output)" keeps a sentence saying so, not
the placeholder. In the goal suite's world (`tests/helpers/apollo_world.py`).
"""
from __future__ import annotations

import pytest

from tests.helpers.apollo_world import APOLLO_URL, down, goal_world  # noqa: F401

GARDEN = "Plan the garden"
SMALL = ("A small local model often stops like this when the prompt fills its context; a larger "
         "model, or a larger context, usually gets through.")


@pytest.mark.asyncio
async def test_a_model_that_only_reasoned_leaves_the_goal_asking_and_named(goal_world):
    w = goal_world
    w.says("Planning lead", ["<think>I should look at the beds first, then the seeds.</think>"])
    tid = await w.go(GARDEN, model="m", endpoint_url=APOLLO_URL)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and goal["outcome"] is None, goal
    assert goal["question"] == (f"The lead's run stopped: m only reasoned, with no answer or tool call. "
                                f"{SMALL} Run it again?")


@pytest.mark.asyncio
async def test_a_model_that_answered_nothing_is_named_with_its_likely_cause(goal_world):
    w = goal_world
    w.says("Planning lead", [""])
    tid = await w.go(GARDEN, model="m", endpoint_url=APOLLO_URL)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you"
    assert goal["question"] == f"The lead's run stopped: m answered nothing. {SMALL} Run it again?"


@pytest.mark.asyncio
async def test_a_model_that_failed_to_load_says_what_to_do(goal_world):
    w = goal_world
    w.says("Planning lead", [down("Model failed to load: insufficient VRAM")])
    tid = await w.go(GARDEN, model="m", endpoint_url=APOLLO_URL)
    goal = await w.task(tid)
    assert goal["question"] == (
        "The lead's run stopped: m stopped with an error: Model failed to load: insufficient VRAM. "
        "The model server couldn't load it, often because other loaded models hold the memory it "
        "needs. Unload them in your model server, then run it again. Run it again?")


@pytest.mark.asyncio
async def test_mark_done_over_no_output_keeps_a_sentence_not_the_placeholder(goal_world):
    w = goal_world
    w.says("Planning lead", [""])
    tid = await w.go(GARDEN)
    # What the board's Mark done sends: the lead's last words, here Pantheon's placeholder.
    goal = await w.patch(f"/api/apollo/tasks/{tid}", {"state": "done", "outcome": "(no output)"})
    assert goal["state"] == "done"
    assert goal["outcome"] == "Marked done. Its lead left no report."
    goal = await w.patch(f"/api/apollo/tasks/{tid}", {"state": "done", "outcome": "The beds are planned."})
    assert goal["outcome"] == "The beds are planned."


@pytest.mark.parametrize("error,starts", [
    ("Cannot connect to host 127.0.0.1:1234", "The model server didn't answer."),
    ("HTTP 400: the context is too long", "The prompt is longer than the context"),
    ("No models loaded. Please load a model in the developer page", "The model server couldn't load it"),
    ("Something odd", ""),
])
def test_the_cause_is_read_off_the_error(error, starts):
    from src.apollo.runs import stop_cause
    assert stop_cause(error, "m").startswith(starts) and (starts or stop_cause(error, "m") == "")


def test_an_answer_with_words_past_its_reasoning_is_an_answer():
    from src.apollo.runs import model_gave_nothing
    assert model_gave_nothing("<think>hmm</think>\n## Report\n- The beds are planned.", "m") is None
    assert model_gave_nothing("<think>hmm</think>", "google/gemma-4-e4b").startswith("gemma-4-e4b only reasoned")
