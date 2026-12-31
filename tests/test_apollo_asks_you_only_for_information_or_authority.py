# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal waits on you only for information or your authority, and says which.

The owner's Keystone test (2026-12-05), on gemma-4-e4b: a goal stopped at 2 of
6 plan steps and read Needs you with "Ops lead reported with 4 of 6 steps of
its plan still open ... Run it again, or mark it done?", a statement put to
him as a chore. Its lead had written "I am proceeding with setting up the
initial build configuration" and ended its turn. The prep-checks goal sat on
Needs you after its 20 minutes ran out. His ask: "Waiting on you" should only
ever be an agent or the orchestrator needing more information, or his
authority over a decision marked potentially destructive or design-shifting;
otherwise it checks its own process and decides the next step itself.

So a lead that reports with its plan open, or runs out of its own time, is
sent back to its plan (`runs.keep_going`, tested in the goal suite too), and
an escalation is a question that names why (`fleet.escalate`). In the goal
suite's world (`tests/helpers/apollo_world.py`).
"""
from __future__ import annotations

import pytest

from src.apollo import fleet as F
from src.apollo import tasks as T
from src.apollo.errors import ApolloRefused
from tests.helpers.apollo_world import bash, fleet, goal_world, hold, plan, report  # noqa: F401

pytestmark = pytest.mark.asyncio

KEYSTONE = "Build the Keystone Incorporated site"
STEPS = ("Define the scope", "Create the site", "Set up the build", "Deploy to a preview")


async def test_an_escalation_with_no_reason_or_no_question_is_turned_back_to_the_lead(goal_world):
    w = goal_world
    w.says("Build lead",
           [plan(*STEPS, done=2),
            fleet("escalate", question="I will now set up the build."),
            fleet("escalate", question="Set up the build now?", kind="whatever"),
            fleet("escalate", question="I'll use npm for the build.", kind="design_shift"),
            fleet("escalate", question="The site has no host yet. Netlify or GitHub Pages for the preview?",
                  kind="needs_info"),
            "Waiting on the host."])
    tid = await w.go(KEYSTONE)

    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == "The site has no host yet. Netlify or GitHub Pages for the preview?"
    assert (goal["ask_kind"], goal["ask_words"]) == ("needs_info", "Needs more to go on")
    tool_said = "\n".join(str(m.get("content") or "") for h in w.heard if h["who"] == "Build lead"
                          for m in h["messages"])
    assert "say why with kind: needs_info" in tool_said, "the lead is told how to escalate"
    assert "ending in a question mark" in tool_said, "a statement is turned back"


async def test_each_reason_reads_plainly_and_leaves_when_the_goal_moves_on(goal_world):
    db = goal_world.factory()
    goal = T.create(db, "alice", title=KEYSTONE)
    for kind, words in (("destructive", "Potentially destructive"), ("design_shift", "Design shift"),
                        ("needs_info", "Needs more to go on")):
        F.escalate(db, "alice", goal, from_agent="lead", question="Go ahead?", kind=kind)
        assert (T.to_dict(goal)["ask_kind"], T.to_dict(goal)["ask_words"]) == (kind, words)
    with pytest.raises(ApolloRefused):
        F.escalate(db, "alice", goal, from_agent="lead", question="Go ahead?", kind="run_stopped")
    T.set_state(goal, "working")
    assert (goal.question, goal.ask_kind) == (None, None)
    T.set_state(goal, "needs_you", question="Run it again?")
    assert goal.ask_kind is None, "a question the person set has no reason on it"
    db.close()


async def test_a_lead_that_runs_out_of_its_own_time_carries_on_from_its_plan(goal_world, monkeypatch):
    """The prep-checks goal: its 20 minutes ran out with its plan open. The
    lead goes back to its plan instead of the goal asking you."""
    import src.task_scheduler as task_scheduler
    # The run has to record its plan before its time runs out, or there is no
    # open plan to go back to and the goal rightly asks you. One second lost
    # that race on a loaded CI runner (PR 273, 2026-12-12); five leaves room.
    monkeypatch.setattr(task_scheduler, "task_timeout_seconds", lambda task: 5)
    w = goal_world
    w.says("Ops lead",
           [plan("Check the disk", "Check the packages", done=1), hold("Still reading the packages.")],
           [bash("dpkg -l"), plan("Check the disk", "Check the packages", done=2), report("The workstation is ready.")])
    tid = await w.go("Run the server prep-checks")
    await w.until(lambda: len({h["run"] for h in w.heard if h["who"] == "Ops lead"}) > 1)
    w.release()
    await w.quiet()

    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The workstation is ready.", goal
    assert not any("needs you" in line for _who, line, _meta in w.posted), w.posted
    assert "Pantheon's note on why this run started" in w.told("Ops lead", run=1)


async def test_a_run_that_stops_for_any_other_reason_still_asks_and_says_it_stopped(goal_world):
    from src.apollo import runs
    db = goal_world.factory()
    goal = T.create(db, "alice", title=KEYSTONE)
    goal.hire_id = None
    db.commit()
    T.set_state(goal, "needs_you", question="The lead's run stopped: the model was unloaded. Run it again?",
                ask="run_stopped")
    assert T.to_dict(goal)["ask_words"] == "Run stopped"
    assert runs.OUT_OF_TIME.match("Timed out after 20 minutes — this task's own timeout.")
    assert not runs.OUT_OF_TIME.match("The model stopped answering for 3 minutes.")
    db.close()


def test_an_install_from_before_this_gets_the_new_columns(tmp_path):
    """`apollo_tasks.ask_kind` and `apollo_progress.kept_going*` on a database
    made before them; running it twice changes nothing."""
    from sqlalchemy import create_engine, inspect, text
    from core.database import _migrate_add_apollo_keep_going_columns
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE apollo_tasks (id VARCHAR PRIMARY KEY, question TEXT)"))
        conn.execute(text("INSERT INTO apollo_tasks (id, question) VALUES ('t1', 'Continue?')"))
        conn.execute(text("CREATE TABLE apollo_progress (task_id VARCHAR PRIMARY KEY, runs INTEGER)"))
        conn.execute(text("INSERT INTO apollo_progress (task_id, runs) VALUES ('t1', 2)"))
    _migrate_add_apollo_keep_going_columns(eng)
    _migrate_add_apollo_keep_going_columns(eng)
    cols = lambda t: {c["name"] for c in inspect(eng).get_columns(t)}   # noqa: E731
    assert {"ask_kind", "restart_after_run", "restart_id"} <= cols("apollo_tasks")
    assert {"kept_going", "kept_going_idle", "kept_going_done"} <= cols("apollo_progress")
    with eng.begin() as conn:
        assert conn.execute(text("SELECT kept_going FROM apollo_progress")).scalar() == 0
        before = conn.execute(text("SELECT question, restart_after_run, restart_id FROM apollo_tasks")).one()
        assert before == ("Continue?", None, None)
