# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's goal suite: a goal that can't finish says so, and picks up again.

The owner's brief: "Apollo is done when the suite passes, not when it looks
finished", and the test that started it: a goal that "shows Working with 0
tokens" with nothing behind it. A goal reads Working only while a run is
going for it. When its lead needs the person, stops early, is stopped, or
can't run, the goal says which, on the board and in one line — and what the
person answers reaches the lead's next run, which carries on from the plan it
left. In the suite's world (`tests/helpers/apollo_world.py`).
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.helpers.apollo_world import OWNER, bash, fleet, goal_world, hold, plan, report  # noqa: F401

pytestmark = pytest.mark.asyncio

VENUE = "Book a venue for the offsite"
VENUE_STEPS = ("Find three venues that fit", "Ask which one", "Hold the date")
HELD = bash("curl -s https://venues.example/hold?venue=mill")      # the work a done goal rests on


async def test_a_lead_that_needs_your_call_asks_once_and_runs_again_with_your_answer(goal_world):
    w = goal_world
    w.outputs["curl"] = "Harbour Hall 40 seats; The Mill 60 seats; Loft 9 25 seats"
    w.says("Goal lead",
           [plan(*VENUE_STEPS), bash("curl -s https://venues.example/list"), plan(*VENUE_STEPS, done=1),
            fleet("escalate", question="Harbour Hall (40 seats) or The Mill (60)?", kind="needs_info"),
            "Waiting on the choice."],
           [plan(*VENUE_STEPS, done=2), bash("curl -s https://venues.example/hold?venue=mill"),
            plan(*VENUE_STEPS, done=3), report("The Mill is held for the offsite.")])
    tid = await w.go(VENUE)

    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == "Harbour Hall (40 seats) or The Mill (60)?"
    assert goal["progress"]["plan_done"] == 1, "what it had done stays on the board"
    assert [line for _who, line, _meta in w.posted] == [
        f"“{VENUE}” needs you: Harbour Hall (40 seats) or The Mill (60)?"]

    await w.post(f"/api/apollo/tasks/{tid}/answer", {"answer": "The Mill"})
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill is held for the offsite.", goal
    assert goal["progress"]["plan_done"] == 3 and goal["progress"]["runs"] == 2
    again = w.told("Goal lead", run=1)
    assert "I answered: The Mill" in again, "the answer never reached the lead's next run"
    assert "- [x] Find three venues that fit" in again and "- [ ] Ask which one" in again


async def test_a_lead_that_reports_with_its_plan_half_done_carries_on_without_asking_you(goal_world):
    """The owner's Keystone test (2026-12-05): a lead that ends its run with
    its plan open is sent straight back to it. Nobody is asked, and nothing
    reads Done."""
    w = goal_world
    w.says("Goal lead",
           [plan(*VENUE_STEPS), bash("curl -s https://venues.example/list"), plan(*VENUE_STEPS, done=1),
            report("I found three venues that fit.")],
           [HELD, plan(*VENUE_STEPS, done=3), report("The Mill is held for the offsite.")])
    tid = await w.go(VENUE)

    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill is held for the offsite.", goal
    assert not any("needs you" in line for _who, line, _meta in w.posted), w.posted
    again = w.told("Goal lead", run=1)
    assert "- [ ] Ask which one" in again
    assert "Pantheon's note on why this run started" in again
    assert "with 1 of 3 steps of your plan ticked" in again and "“Ask which one”" in again
    assert "Pantheon's note" not in w.told("Goal lead", run=0), "a run the person started has no note"


async def test_a_lead_that_makes_no_headway_on_its_own_asks_you_a_question(goal_world):
    w = goal_world
    w.says("Goal lead",
           [plan(*VENUE_STEPS, done=1), report("I found three venues that fit.")],
           [plan(*VENUE_STEPS, done=1), report("Still working out which one.")],
           [plan(*VENUE_STEPS, done=1), report("Still working out which one.")],
           [HELD, plan(*VENUE_STEPS, done=3), report("The Mill is held for the offsite.")])
    tid = await w.go(VENUE)

    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == ("Goal lead stopped at “Ask which one” with 1 of 3 steps done, and made "
                                "no headway on its own after 2 more tries. What does it need to know "
                                "to get past it?")
    assert goal["question"].endswith("?") and goal["ask_kind"] == "needs_info"
    assert goal["ask_words"] == "Needs more to go on"
    assert goal["next_step"] == "Still working out which one.", "what it reported is kept"
    assert goal["progress"]["runs"] == 3
    assert w.posted[-1][1] == f"“{VENUE}” needs you: Goal lead is stuck at “Ask which one”."

    # Run it again: its tries start over, and it finishes.
    await w.post(f"/api/apollo/tasks/{tid}/start")
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill is held for the offsite.", goal
    assert "Pantheon's note" not in w.told("Goal lead", run=3), "the person started that run"


async def test_you_can_take_a_half_done_report_as_done(goal_world):
    w = goal_world
    w.says("Goal lead", *([[plan(*VENUE_STEPS, done=2), report("The Mill is the one; hold it by phone.")]] * 3))
    tid = await w.go(VENUE)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you"
    done = await w.patch(f"/api/apollo/tasks/{tid}", {"state": "done", "outcome": goal["next_step"]})
    assert done["state"] == "done" and done["outcome"] == "The Mill is the one; hold it by phone."


async def test_a_teammates_half_done_report_says_so_to_the_lead_above_it(goal_world):
    w = goal_world
    helper = {"name": "Venue scout", "role": "Finds venues", "steps": ["Look", "List"],
              "tools": ["bash"]}
    w.says("Goal lead",
           [plan("Get a list of venues", "Report"), fleet("delegate", lead=helper, brief="List three venues."),
            report("Handed the search to the Venue scout.")],
           [plan("Get a list of venues", "Report", done=2), report("Three venues are listed.")])
    w.says("Venue scout", [plan("Search", "Check each is free"), bash("curl -s https://venues.example/list"),
                           plan("Search", "Check each is free", done=1),
                           report("Found three venues.")])
    tid = await w.go(VENUE)
    assert (await w.task(tid))["state"] == "done"
    again = w.told("Goal lead", run=1)
    assert "(Reported with 1 of 2 steps of its plan still open: Check each is free.)" in again


async def test_work_you_asked_to_check_waits_for_your_pass(goal_world):
    w = goal_world
    writer = {"name": "Copy writer", "role": "Writes copy", "steps": ["Draft", "Tighten"],
              "tools": ["read_file"]}
    w.says("Writing lead",
           [plan("Get the intro drafted", "Send it on"),
            fleet("delegate", lead=writer, brief="Draft a two-line intro.", review_by="person"),
            report("Handed the draft to the Copy writer; you check it before it counts.")],
           [plan("Get the intro drafted", "Send it on", done=2), report("The intro is drafted and passed.")])
    w.says("Copy writer", [plan("Draft", done=1), report("Intro: Small teams ship faster. Here is how.")])
    tid = await w.go("Draft the newsletter intro")

    team = await w.team(tid)
    lead, writer_task = team["members"]
    assert lead["state"] == "waiting" and writer_task["state"] == "needs_you"
    assert writer_task["question"].startswith("Check Copy writer's work before it counts:")
    out = await w.post(f"/api/apollo/tasks/{writer_task['id']}/answer", {"answer": "pass"})
    assert out["state"] == "done"
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The intro is drafted and passed.", goal


async def test_stop_ends_every_run_on_the_goal_and_the_goal_asks(goal_world):
    w = goal_world
    w.computer_use = False
    w.says("Goal lead", [plan("See what is there", "Remove the old builds"), bash("ls ~/projects/builds"),
                         bash("rm -rf ~/projects/builds/build-2024")])
    tid = await w.go("Tidy the old builds on the workstation")
    assert len(await w.cards()) == 1 and (await w.task(tid))["run"]["status"] == "asking"

    out = await w.post(f"/api/apollo/tasks/{tid}/stop")
    await w.quiet()
    assert out["state"] == "needs_you" and out["question"] == "You stopped it. Run it again?"
    assert out["stopped_runs"] == 1
    assert await w.cards() == [], "its card goes with it"
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and "run" not in goal
    assert "rm -rf ~/projects/builds/build-2024" not in w.commands()
    # A finished goal has nothing to stop.
    await w.patch(f"/api/apollo/tasks/{tid}", {"state": "done", "outcome": "Left as it was."})
    await w.post(f"/api/apollo/tasks/{tid}/stop", expect=409)


@pytest.mark.parametrize("timing", ["after_stop", "during_lookup", "failed_check"])
async def test_a_late_report_cannot_speak_or_restart_for_a_stopped_attempt(goal_world, monkeypatch, timing):
    """Take it back and Stop both stop the goal before cancelling the lead.
    Its final words can still arrive. Only the person's acknowledgement belongs in chat."""
    from core.database import ScheduledTask
    from src.apollo import progress, runs, tasks

    w = goal_world
    w.says("Goal lead", [hold(report("Started."))])
    tid = (await w.post("/api/apollo/tasks", {"title": VENUE, "start": True}))["id"]
    path = f"/api/apollo/tasks/{tid}"
    await w.until(lambda: w.holding == 1)
    with w.factory() as db:
        attempt = runs.run_now(db, tasks.get(db, OWNER, tid))
    assert attempt["status"] == "going"
    rid = attempt["run_id"]
    posted, starts = [], []
    lookup = runs.apollo_task_for_hire

    def stop_between_read_and_report(db, hire_id):
        task = lookup(db, hire_id)
        monkeypatch.setattr(runs, "apollo_task_for_hire", lookup)
        with w.factory() as other:
            runs.stopped(other, OWNER, tid)
            other.commit()
        return task

    if timing == "during_lookup":
        monkeypatch.setattr(runs, "apollo_task_for_hire", stop_between_read_and_report)
    else:
        await w.post(path + "/stop")
        await w.quiet()
    with w.factory() as db:
        lead = db.get(ScheduledTask, attempt["run_task_id"])
        checks = [] if timing == "after_stop" else [{"ok": False, "detail": "Missing proof"}]
        line = runs.report_landed(db, lead, rid, "Started.", checks, steps=[], last="Started.",
                                  post=lambda *args: posted.append(args), start=starts.append)
        task = tasks.get(db, OWNER, tid)
        state = (task.state, task.question, progress.landed_run(db, task))
    if timing == "during_lookup":
        await w.s.stop_task(attempt["run_task_id"])
        await w.quiet()
    assert (line, posted, starts) == (None, [], [])
    assert state == ("needs_you", runs.STOPPED, rid)
    history = await w.get(path + "/run?attempts=1")
    assert history["task_id"] == tid
    assert [(r["run_id"], r["status"]) for r in history["attempts"]] == [(rid, "aborted")]


async def test_a_run_that_is_refused_leaves_the_goal_asking_with_the_reason(goal_world, monkeypatch):
    """Agents paused by the admin: the run is skipped, never errors, and the
    goal used to read Working for good."""
    import src.agents.runtime as runtime
    w = goal_world
    monkeypatch.setattr(runtime, "agents_paused", lambda: True)
    tid = await w.go(VENUE)
    assert w.heard == [], "a paused agent reached the model"
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert goal["question"].startswith("The lead's run stopped:") and "paused" in goal["question"].lower()


async def test_a_goal_left_working_by_a_restart_asks_when_the_scheduler_starts(goal_world):
    from core.database import TaskRun, utcnow_naive
    w = goal_world
    out = await w.post("/api/apollo/tasks", {"title": VENUE, "start": False})
    tid = out["id"]
    db = w.factory()
    from src.apollo import runs as R, tasks as T
    run, _why = R.prepare(db, OWNER, T.get(db, OWNER, tid))
    # The last process was holding its run; the start-up sweep marked it aborted.
    db.add(TaskRun(id="left-behind", task_id=run, status="aborted", started_at=utcnow_naive(),
                   error="Pantheon restarted while this was running."))
    db.commit()
    db.close()
    assert (await w.task(tid))["state"] == "working"

    assert w.s._settle_apollo_after_a_restart() == 1
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == ("The lead's run stopped: Pantheon restarted while this was running. "
                                "Run it again?")


async def test_a_teammate_whose_run_cannot_start_asks_and_starts_when_you_say(goal_world):
    """The scheduler didn't take the teammate's run. Its task used to read
    Working with no run behind it, and only the lead was told."""
    w = goal_world
    writer = {"name": "Venue scout", "role": "Finds venues", "steps": ["Look", "Report"],
              "tools": ["web_search"]}
    w.says("Goal lead",
           [plan("Hand the search on", "Sum it up"),
            fleet("delegate", lead=writer, brief="Find three venues for forty people."),
            report("Handed the search to the Venue scout.")],
           [HELD, plan("Hand the search on", "Sum it up", done=2), report("Three venues found.")])
    w.says("Venue scout", [report("Three venues: the Mill, the Loft, the Yard.")])
    real, asked = w.s.run_task_now, []

    async def not_the_second(task_id, **kwargs):
        asked.append(task_id)
        return False if len(asked) == 2 else await real(task_id, **kwargs)
    w.s.run_task_now = not_the_second

    tid = await w.go(VENUE)
    assert [h["who"] for h in w.heard if h["turn"] == 0] == ["Goal lead"]
    heard = "\n".join(str(m.get("content") or "") for m in w.heard[-1]["messages"])
    assert "Its run couldn't start just now" in heard, "the lead is told as well"
    _lead, scout = (await w.team(tid))["members"]
    assert (scout["state"], scout["question"]) == (
        "needs_you", "The lead's run couldn't start. Run it again?"), scout

    # Run it again: the teammate works, reports up, and the goal finishes.
    await w.post(f"/api/apollo/tasks/{scout['id']}/start")
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "Three venues found.", goal


async def test_a_lead_whose_model_answers_nothing_leaves_the_goal_asking_never_done(goal_world):
    """A model that was unloaded answers with nothing. The loop writes its own
    sentence where the answer would be, and the goal read Done with it."""
    w = goal_world
    w.says("Goal lead", [""], [HELD, plan(*VENUE_STEPS, done=3), report("The Mill is held for the 12th.")])
    tid = await w.go(VENUE)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    # Named, with its likely cause (the owner's test on Cybertooth, 2026-12-04).
    assert goal["question"] == ("The lead's run stopped: scripted answered nothing. A small local model "
                                "often stops like this when the prompt fills its context; a larger "
                                "model, or a larger context, usually gets through. Run it again?")
    assert goal["outcome"] is None
    assert [meta.get("kind") for _who, _line, meta in w.posted] == ["run_failed"]

    await w.post(f"/api/apollo/tasks/{tid}/start")
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill is held for the 12th.", goal


async def test_a_lead_whose_model_cannot_be_reached_says_so_on_the_goal(goal_world):
    from tests.helpers.apollo_world import down
    w = goal_world
    w.says("Goal lead", [down("Cannot connect to host 127.0.0.1:1234")])
    tid = await w.go(VENUE)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == ("The lead's run stopped: scripted stopped with an error: "
                                "Cannot connect to host 127.0.0.1:1234. The model server didn't answer. "
                                "Check that it is running and Pantheon can reach it. Run it again?")


async def test_a_lead_parked_for_coming_back_empty_runs_again_when_you_say(goal_world):
    """A hire that is parked waits in Agents for its switch. A goal's lead is
    not listed there, so the goal's own Run again is that switch."""
    from core.database import AgentHire, ScheduledTask
    from src.agents import hires as H
    w = goal_world
    w.says("Goal lead", *([[plan(*VENUE_STEPS, done=1), report("Found three venues.")]] * 3),
           [HELD, plan(*VENUE_STEPS, done=3), report("The Mill is held for the 12th.")])
    tid = await w.go(VENUE)
    assert (await w.task(tid))["state"] == "needs_you"
    db = w.factory()
    hire = db.query(AgentHire).one()
    H.needs_attention(db, hire, "Goal lead did not deliver, even after one more try.")
    db.commit()
    assert [t.status for t in db.query(ScheduledTask).all()] == ["paused"]
    db.close()

    await w.post(f"/api/apollo/tasks/{tid}/start")
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill is held for the 12th.", goal
    db = w.factory()
    assert (db.query(AgentHire).one().status, db.query(AgentHire).one().attention) == ("trial", None)
    db.close()


async def test_a_lead_that_only_talks_comes_back_to_you_with_what_it_said(goal_world):
    """No plan, no tool, nothing handed on: the lead said what it would do.
    That is not Done, on any model."""
    w = goal_world
    w.says("Goal lead", ["I would call three venues and compare their prices."],
           ["I would call three venues and compare their prices."],
           [HELD, plan(*VENUE_STEPS, done=3), report("The Mill is held for the 12th.")])
    tid = await w.go(VENUE)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == ("Goal lead only answered, with no plan and no tool, even when sent "
                                "back to it: “I would call three venues and compare their prices.” "
                                "Is that answer enough, or what should it do instead?")
    assert goal["ask_kind"] == "needs_info"
    assert "answered without writing a plan or using a tool" in w.told("Goal lead", run=1)
    assert w.posted[-1][1] == f"“{VENUE}” needs you: Goal lead answered without doing anything on it."

    await w.post(f"/api/apollo/tasks/{tid}/start")
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill is held for the 12th.", goal


async def test_an_answer_you_take_from_a_lead_that_only_talked_is_done_in_one_press(goal_world):
    w = goal_world
    w.says("Goal lead", ["Forty people fit the Mill's upper room."], ["Forty people fit the Mill's upper room."])
    tid = await w.go("How many people fit the Mill's upper room?")
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and goal["next_step"] == "Forty people fit the Mill's upper room."
    done = await w.patch(f"/api/apollo/tasks/{tid}", {"state": "done", "outcome": goal["next_step"]})
    assert (done["state"], done["outcome"]) == ("done", "Forty people fit the Mill's upper room.")


async def test_a_teammate_that_only_talked_is_reported_so_to_its_lead_and_an_answer_is_not(goal_world):
    w = goal_world
    scout = {"name": "Venue scout", "role": "Finds venues", "steps": ["Look", "Report"],
             "tools": ["web_search"]}
    desk = {"name": "Price desk", "role": "Knows prices", "steps": ["Answer"], "tools": ["web_search"]}
    w.says("Goal lead",
           [plan("Hand the search on", "Sum it up"),
            fleet("delegate", lead=scout, brief="Find three venues for forty people."),
            fleet("ask", lead=desk, question="Which month is cheapest?"),
            report("Handed the search on and asked about prices.")],
           [HELD, plan("Hand the search on", "Sum it up", done=2), report("Three venues, cheapest in November.")],
           [HELD, plan("Hand the search on", "Sum it up", done=2), report("Three venues, cheapest in November.")])
    w.says("Venue scout", ["Three venues come to mind: the Mill, the Loft, the Yard."])
    w.says("Price desk", ["November is cheapest."])
    tid = await w.go(VENUE)
    goal = await w.task(tid)
    assert goal["state"] == "done", goal
    heard = "\n".join(str(m.get("content") or "") for h in w.heard
                      if h["who"] == "Goal lead" and h["run"] > 0 for m in h["messages"])
    assert "(Reported without writing a plan or using a tool.)\n\nThree venues come to mind" in heard
    assert "November is cheapest." in heard
    assert "(Reported without writing a plan or using a tool.)\n\nNovember" not in heard


# ── one run of a lead at a time, and a Stop that holds ─────────────────────
#
# The review of this branch (2026-11-26) found five ways a lead ran twice or
# ran after it was told to stop. Each is a press a person makes on a slow
# local model: a second press of Run again, an answer while the lead is still
# talking, Stop on a goal that is waiting for room.

DISK = "Check the disk on the workstation"


def _line(w, tid):
    """The goal's scheduled run as the scheduler holds it: when it is due
    again, whether it was put off, and the runs of it that are in line or going."""
    from core.database import ScheduledTask, TaskRun
    from src.apollo import runs as R, tasks as T
    db = w.factory()
    try:
        ids = R.run_task_ids(db, T.get(db, OWNER, tid))
        st = db.query(ScheduledTask).filter(ScheduledTask.id == ids[0]).first()
        rows = db.query(TaskRun).filter(TaskRun.task_id == ids[0]).all()
        return {"id": ids[0], "next_run": st.next_run, "put_off": st.deferred_until is not None,
                "going": sum(1 for r in rows if r.status in ("queued", "running")),
                "ended": sorted((r.status, (r.result or r.error or "")) for r in rows
                                if r.status not in ("queued", "running"))}
    finally:
        db.close()


def _room(monkeypatch, taken=2):
    """The install's limit on agent runs at once (2), with `taken` of them going."""
    import src.agents.runtime as runtime
    room = {"taken": taken}
    monkeypatch.setattr(runtime, "max_concurrent", lambda: 2)
    monkeypatch.setattr(runtime, "agent_runs_running", lambda db, **k: room["taken"])
    return room


async def _an_hour_on(w, monkeypatch):
    """The scheduler's own tick, an hour from now: whatever is due runs."""
    import src.task_scheduler as scheduler
    from datetime import timedelta
    real = scheduler._utcnow
    monkeypatch.setattr(scheduler, "_utcnow", lambda: real() + timedelta(hours=1))
    await w.s._check_due_tasks()
    await w.quiet()
    monkeypatch.setattr(scheduler, "_utcnow", real)


def _cast_disk(w, *, held=False):
    w.outputs["df"] = "/dev/sda1  40% /"
    look = bash("df -h /")
    w.says("Goal lead", [plan("Check how full the disk is"), hold(look) if held else look,
                         plan("Check how full the disk is", done=1), report("The disk is 40% full.")])


async def test_a_run_put_off_for_room_starts_once_when_a_slot_frees_and_never_again(goal_world, monkeypatch):
    """It was started when a slot freed and the scheduler's own retry stayed
    due, so two minutes later the same lead was started again, beside a run
    that on a local model is still going."""
    w = goal_world
    room = _room(monkeypatch)
    _cast_disk(w, held=True)
    tid = (await w.post("/api/apollo/tasks", {"title": DISK, "start": True}))["id"]
    await w.until(lambda: _line(w, tid)["put_off"])
    goal = await w.task(tid)
    assert goal["state"] == "working" and goal["run"]["status"] == "deferred", goal
    assert w.heard == [] and _line(w, tid)["next_run"] is not None

    room["taken"] = 0
    await w.until(lambda: w.holding == 1)          # a slot freed: it is running
    line = _line(w, tid)
    assert line["next_run"] is None and not line["put_off"], "the scheduler would run it again"
    # The scheduler's tick, past the time the retry was due, while it still runs.
    import src.task_scheduler as scheduler
    from datetime import timedelta
    real = scheduler._utcnow
    monkeypatch.setattr(scheduler, "_utcnow", lambda: real() + timedelta(hours=1))
    await w.s._check_due_tasks()
    await asyncio.sleep(0.2)
    monkeypatch.setattr(scheduler, "_utcnow", real)
    assert _line(w, tid)["going"] == 1 and {h["run"] for h in w.heard} == {0}, "the lead ran twice at once"

    w.release()
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The disk is 40% full.", goal
    await _an_hour_on(w, monkeypatch)
    assert {h["run"] for h in w.heard} == {0}, "the lead ran a second time"
    assert w.commands() == ["df -h /"]
    assert [l for _who, l, _meta in w.posted if l.startswith("Done:")] == [f"Done: {DISK}. The disk is 40% full."]


async def _stopped_twice(w, *resumed):
    paused = [plan("Read the log"), hold(report("Unused"))]
    w.says("Goal lead", paused, paused, *resumed)
    tid = (await w.post("/api/apollo/tasks", {"title": "Read the sample log", "start": True}))["id"]
    path = f"/api/apollo/tasks/{tid}"
    for attempt in range(2):
        if attempt:
            await w.post(path + "/start")
        await w.until(lambda: w.holding == 1)
        await w.post(path + "/stop")
        await w.quiet()
    receipts = (await w.get(path + "/run?attempts=1"))["attempts"]
    assert [r["status"] for r in receipts] == ["aborted", "aborted"]
    assert len({r["run_id"] for r in receipts}) == 2
    return tid, path, receipts


async def test_a_stopped_attempts_last_words_do_not_belong_to_its_replacement(goal_world, monkeypatch):
    from core.database import ScheduledTask
    from src.apollo import budget, runs, tasks
    w = goal_world
    tid, path, prior = await _stopped_twice(w, [hold(report("Replacement"))])
    await w.post(path + "/start")
    await w.until(lambda: w.holding == 1)
    current = (await w.get(path + "/run?attempts=1"))["attempts"]
    assert current[1:] == prior and current[0]["status"] == "running"
    rid = prior[0]["run_id"]
    posted, started = [], []
    with w.factory() as db:
        task = tasks.get(db, OWNER, tid)
        lead = db.get(ScheduledTask, runs.run_task_ids(db, task)[0])
        before = task.spent_tokens
        with monkeypatch.context() as patch:
            patch.setattr(budget, "billed", lambda url: True)
            patch.setattr(runs, "run_tokens", lambda db, run_id: 7)
            for _ in range(2):
                runs.report_landed(db, lead, rid, "Old report", checks=[{"ok": False}],
                                   post=lambda *args: posted.append(args), start=started.append)
        db.refresh(task)
        result = (task.state, task.question, task.spent_tokens - before)
    after = (await w.get(path + "/run?attempts=1"))["attempts"]
    await w.post(path + "/stop")
    await w.quiet()
    assert result == ("working", None, 7)
    assert posted == started == [] and after == current


@pytest.mark.parametrize("action", ["answer", "start", "unsupported_report"])
async def test_a_delayed_stop_check_cannot_take_back_a_restart(goal_world, monkeypatch, action):
    """Deliver the old run's check after Working commits, before the new run queues."""
    from src.apollo import progress, runs, tasks
    w = goal_world
    answer = "The log has no warnings."
    read = [bash("cat sample.log"), plan("Read the log", done=1), report(answer)]
    w.outputs["cat sample.log"] = "No warnings."
    unsupported = action == "unsupported_report"
    tid, path, prior = await _stopped_twice(w, *([[report(answer)]] * 2 if unsupported else [read]))
    original = runs.say_what_unloads
    checked = []

    def during_start(sid):
        with w.factory() as db:
            goal = tasks.get(db, OWNER, tid)
            before = runs.run_now(db, goal)
            result = runs.settle(db, sid, post=w.s._post_to_apollo)
            db.expire_all()
            checked.append((before["run_id"], goal.state, progress.landed_run(db, goal), result))
        return original(sid)

    monkeypatch.setattr(runs, "say_what_unloads", during_start)
    if action == "start":
        await w.post(path + "/start")
    else:
        await w.post(path + "/answer", {"answer": "Finish it now", "for_lead": True})
    await w.quiet()
    goal = await w.task(tid)
    history = await w.get(path + "/run?attempts=1")
    assert history["task_id"] == goal["id"] == tid
    rows = history["attempts"]
    assert rows[-2:] == prior
    assert rows[0]["status"] == "success" and rows[0]["run_id"] not in {r["run_id"] for r in prior}
    if unsupported:
        assert goal["state"] == "needs_you" and not goal["outcome"] and not w.commands()
    else:
        assert len(rows) == 3 and w.commands() == ["cat sample.log"]
        assert goal["state"] == "done" and goal["outcome"] == answer, (goal["question"], checked)
    if action != "start":
        assert "Finish it now" in w.told("Goal lead", 2)
    assert checked[0] == (prior[0]["run_id"], "working", None,
                          {"start": [], "again": runs.START_OWED_AGAIN})


@pytest.mark.parametrize("interruption", ["stop", "changed_lead"])
async def test_a_superseded_restart_cannot_queue_an_attempt(goal_world, monkeypatch, interruption):
    from src.apollo import runs
    w = goal_world
    tid, path, prior = await _stopped_twice(w, [bash("cat sample.log"), report("Unexpected")])
    checked = []

    def interrupt_lookup(*args):
        from src.apollo import tasks
        with w.factory() as db:
            if interruption == "stop":
                runs.stopped(db, OWNER, tid)
            else:
                tasks.update(db, OWNER, tid, {"lead_agent": "outbound-writer"})
            db.commit()
        checked.append(tid)

    monkeypatch.setattr(runs, "swap_line", interrupt_lookup)
    out = await w.post(path + "/start")
    await w.quiet()
    assert checked == [tid] and not w.commands()
    expected = runs.STOPPED if interruption == "stop" else runs.NOT_STARTED
    assert (await w.task(tid))["question"] == expected
    assert (await w.get(path + "/run?attempts=1"))["attempts"] == prior
    assert not out["started"]


@pytest.mark.parametrize("failure", ["refused", "lost", "unmarked"])
async def test_an_aborted_run_cannot_hide_a_missing_start(goal_world, monkeypatch, failure):
    from src.apollo import runs
    w = goal_world
    tid, path, prior = await _stopped_twice(w)
    sid = _line(w, tid)["id"]

    async def no_launch(task_id):
        assert task_id == sid
        return failure == "lost"

    monkeypatch.setattr(w.s, "start_apollo_run", no_launch)
    if failure == "unmarked":
        await w.patch(path, {"state": "working"})
    else:
        out = await w.post(path + "/start")
        assert out["started"] == (failure == "lost")
    with w.factory() as db:
        result = runs.settle(db, sid, patient=failure != "lost")
    assert result == {"start": [], "again": None}
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and not goal["outcome"]
    reason = {"refused": runs.NOT_STARTED, "lost": "Its next run never started.", "unmarked": "Stopped by user"}
    assert reason[failure] in goal["question"]
    assert (await w.get(path + "/run?attempts=1"))["attempts"] == prior


@pytest.mark.parametrize("newer", ["running", "finished"])
async def test_an_older_dispatch_cannot_replace_a_newer_attempt(goal_world, monkeypatch, newer):
    """Delay one dispatch while the user stops it and runs the same goal again."""
    w = goal_world
    read = bash("cat sample.log")
    answer = "The log has no warnings."
    tid, path, prior = await _stopped_twice(
        w, [hold(read) if newer == "running" else read, plan("Read the log", done=1), report(answer)])
    dispatch = w.s.start_apollo_run

    async def delayed(task_id):
        monkeypatch.setattr(w.s, "start_apollo_run", dispatch)
        await w.post(path + "/stop")
        assert (await w.post(path + "/start"))["started"]
        if newer == "running":
            await w.until(lambda: w.holding == 1)
            return False  # refusal of the first dispatch arrives after the second started
        await w.quiet()
        return await dispatch(task_id)  # the first dispatch reaches the queue after the second finished

    monkeypatch.setattr(w.s, "start_apollo_run", delayed)
    try:
        first = await w.post(path + "/start")
        assert not first["started"]
        assert first["state"] == ("working" if newer == "running" else "done")
    finally:
        w.release()
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == answer
    latest, *old = (await w.get(path + "/run?attempts=1"))["attempts"]
    assert latest["status"] == "success" and old == prior and w.commands() == ["cat sample.log"]


async def test_two_restarts_of_the_same_abort_do_not_share_a_dispatch(goal_world, monkeypatch):
    """Stop and restart again while both launches have yet to queue a run."""
    import threading
    from src.apollo import runs
    w = goal_world
    answer = "The log has no warnings."
    tid, path, prior = await _stopped_twice(w, [bash("cat sample.log"), plan("Read the log", done=1), report(answer)])
    entered = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]

    def lookup(*args):
        i = int(entered[0].is_set())
        entered[i].set()
        if not release[i].wait(timeout=15):
            return "Unexpected timeout."

    monkeypatch.setattr(runs, "swap_line", lookup)
    first = asyncio.create_task(w.post(path + "/start"))
    try:
        await w.until(entered[0].is_set)
        await w.post(path + "/stop")
        second = asyncio.create_task(w.post(path + "/start"))
        await w.until(entered[1].is_set)
        release[0].set()
        stale = await first
        assert not stale["started"] and stale["state"] == "working"
        assert (await w.get(path + "/run?attempts=1"))["attempts"] == prior
    finally:
        for gate in release:
            gate.set()
    assert (await second)["started"]
    await w.quiet()
    assert (await w.task(tid))["outcome"] == answer
    latest, *old = (await w.get(path + "/run?attempts=1"))["attempts"]
    assert latest["status"] == "success" and old == prior and w.commands() == ["cat sample.log"]


async def test_a_board_answer_that_cannot_restart_the_goal_leaves_it_asking(goal_world, monkeypatch):
    from routes import board_routes
    from src.apollo import runs
    from src.boards import goals, service
    w = goal_world
    tid, path, prior = await _stopped_twice(w)
    monkeypatch.setattr(board_routes, "SessionLocal", w.factory)
    w.app.include_router(board_routes.setup_board_routes())
    with w.factory() as db:
        actor = service.Actor(OWNER)
        board = service.create_board(db, actor, name="Logs")
        card = service.add_card(db, actor, board.id, title="Read the sample log", column="ready")
        card.goal_id, card.delegate = tid, goals.goal_agent(tid)
        cid = card.id
        db.commit()

    async def refused(task_id):
        return False

    monkeypatch.setattr(w.s, "start_apollo_run", refused)
    response = await w.post(f"/api/boards/cards/{cid}/answer", {"answer": "Finish the read."})
    assert not response["started"] and "restart_id" not in str(response)
    assert (await w.task(tid))["question"] == runs.NOT_STARTED
    assert (await w.get(path + "/run?attempts=1"))["attempts"] == prior


@pytest.mark.parametrize("stop", [True, False])
async def test_a_delayed_scheduler_check_respects_a_newer_choice(goal_world, monkeypatch, stop):
    """The scheduler saw Working, but the person had time to stop or edit it."""
    from src.apollo import runs, tasks
    w = goal_world
    _room(monkeypatch)
    _cast_disk(w)
    tid = (await w.post("/api/apollo/tasks", {"title": DISK, "start": True}))["id"]
    await w.until(lambda: _line(w, tid)["put_off"])
    await w.quiet()
    sid = _line(w, tid)["id"]
    original = runs.run_now
    observed, posted = [], []
    with w.factory() as checking:
        def act_between_reads(db, task, **kwargs):
            if db is checking and task.id == tid and not observed:
                assert task.state == "working"
                with w.factory() as other:
                    if stop:
                        runs.stopped(other, OWNER, tid)
                    else:
                        tasks.update(other, OWNER, tid, {"title": "Check the revised sample"})
                        runs.disarm(other, [sid])   # a deferred start that got lost
                    other.commit()
                observed.append(task.id)
            return original(db, task, **kwargs)

        monkeypatch.setattr(runs, "run_now", act_between_reads)
        result = runs.settle(checking, sid, patient=False, post=lambda *args: posted.append(args))
    assert observed == [tid] and not result["start"] and not result["again"]
    assert w.heard == [] and not _line(w, tid)["put_off"]
    with w.factory() as fresh:
        if stop:
            assert not posted
            assert not runs.prepare_all(fresh, OWNER, [tid])
            assert runs.report_failed(fresh, sid, "Timed out after 20 minutes", starts=[]) is None
            assert (await w.task(tid))["question"] == runs.STOPPED
        else:
            assert len(posted) == 1
            assert (await w.task(tid))["question"] == "The lead's run stopped: It never started. Run it again?"


async def test_stop_holds_for_a_goal_whose_run_was_waiting_for_room(goal_world, monkeypatch):
    """Nothing was running, so Stop stopped nothing, and the scheduler's retry
    ran the lead minutes after the person had said stop."""
    w = goal_world
    room = _room(monkeypatch)
    _cast_disk(w)
    tid = (await w.post("/api/apollo/tasks", {"title": DISK, "start": True}))["id"]
    await w.until(lambda: _line(w, tid)["put_off"])

    out = await w.post(f"/api/apollo/tasks/{tid}/stop")
    assert out["state"] == "needs_you" and out["question"] == "You stopped it. Run it again?"
    line = _line(w, tid)
    assert line["next_run"] is None and not line["put_off"]
    room["taken"] = 0
    await w.quiet()
    await _an_hour_on(w, monkeypatch)
    assert w.heard == [] and w.commands() == [], "it ran after Stop"
    assert (await w.task(tid))["question"] == "You stopped it. Run it again?"

    # And whatever else comes due for a goal they stopped is refused, in words.
    from core.database import ScheduledTask, utcnow_naive
    db = w.factory()
    db.query(ScheduledTask).filter(ScheduledTask.id == line["id"]).first().next_run = utcnow_naive()
    db.commit()
    db.close()
    await _an_hour_on(w, monkeypatch)
    assert w.heard == [] and w.commands() == []
    assert [words for status, words in _line(w, tid)["ended"] if status == "skipped"] == [
        f"You stopped “{DISK}”, so {DISK} did not run on it. Run it again from its board."]
    assert (await w.task(tid))["state"] == "needs_you"

    # Run it again is theirs to press, and then it runs.
    await w.post(f"/api/apollo/tasks/{tid}/start")
    await w.quiet()
    assert (await w.task(tid))["state"] == "done" and w.commands() == ["df -h /"]


async def test_two_presses_of_run_again_start_one_run(goal_world):
    """Each press forced a run, and a forced run takes no claim: two runs of
    one lead worked in the same chat and workstation, and Stop reached one."""
    w = goal_world
    _cast_disk(w, held=True)
    tid = (await w.post("/api/apollo/tasks", {"title": DISK, "start": True}))["id"]
    await w.until(lambda: w.holding == 1)
    again = await w.post(f"/api/apollo/tasks/{tid}/start")
    assert again["started"] is True and again["state"] == "working"
    assert _line(w, tid)["going"] == 1
    w.release()
    await w.quiet()
    assert {h["run"] for h in w.heard} == {0} and w.commands() == ["df -h /"]
    assert (await w.task(tid))["state"] == "done"
    assert len([l for _who, l, _meta in w.posted if l.startswith("Done:")]) == 1


async def test_an_answer_given_while_the_lead_is_still_talking_reaches_a_run_that_reads_it(goal_world):
    """The board shows the question two seconds after the lead asks it, and a
    local model takes longer than that over its last words. The answer started
    a second run beside the first, whose last words were then read as the
    goal's report."""
    w = goal_world
    w.says("Goal lead",
           [plan(*VENUE_STEPS), fleet("escalate", question="Harbour Hall (40 seats) or The Mill (60)?", kind="needs_info"),
            hold("Waiting on the choice.")],
           [plan(*VENUE_STEPS, done=2), bash("curl -s https://venues.example/hold?venue=mill"),
            plan(*VENUE_STEPS, done=3), report("The Mill is held for the offsite.")])
    tid = (await w.post("/api/apollo/tasks", {"title": VENUE, "start": True}))["id"]
    await w.until(lambda: w.holding == 1)
    assert (await w.task(tid))["question"] == "Harbour Hall (40 seats) or The Mill (60)?"

    out = await w.post(f"/api/apollo/tasks/{tid}/answer", {"answer": "The Mill"})
    assert out["state"] == "working" and out["started"] is True
    await asyncio.sleep(0.2)
    assert _line(w, tid)["going"] == 1 and {h["run"] for h in w.heard} == {0}, "a second run began beside it"

    w.release()
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill is held for the offsite.", goal
    assert "I answered: The Mill" in w.told("Goal lead", run=1)
    assert goal["progress"]["plan_done"] == 3
    assert [l for _who, l, _meta in w.posted if l.startswith("Done:")] == [
        f"Done: {VENUE}. The Mill is held for the offsite."]


async def test_run_again_pressed_while_the_lead_that_asked_is_still_talking_is_refused_in_words(goal_world):
    """The board shows a lead's question, with Run again beside it, while the
    run that asked is still on its last words. Pressed there with no answer
    typed, it cleared the question, read Working and answered "started", and
    started nothing: one run of a lead at a time. The asking run's last words
    were then taken as the goal's report: Done on them, or sent back with
    "steps of its plan still open" and the lead's own question gone. The
    press is refused in words and the question stays; pressed once that run
    is over, it runs."""
    w = goal_world
    question = "Harbour Hall (40 seats) or The Mill (60)?"
    w.says("Goal lead",
           [plan(*VENUE_STEPS), plan(*VENUE_STEPS, done=1), fleet("escalate", question=question, kind="needs_info"),
            hold("Waiting on the choice.")],
           [HELD, plan(*VENUE_STEPS, done=3), report("The Mill is held for the offsite.")])
    tid = (await w.post("/api/apollo/tasks", {"title": VENUE, "start": True}))["id"]
    await w.until(lambda: w.holding == 1)

    refused = await w.post(f"/api/apollo/tasks/{tid}/start", expect=409)
    assert "still finishing" in json.dumps(refused), refused
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and goal["question"] == question, "the question was cleared"

    w.release()
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and goal["question"] == question, \
        "the asking run's last words were taken as the goal's report"
    assert {h["run"] for h in w.heard} == {0}

    again = await w.post(f"/api/apollo/tasks/{tid}/start")
    assert again["started"] is True
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill is held for the offsite.", goal
    assert {h["run"] for h in w.heard} == {0, 1}


async def test_a_run_you_stop_still_counts_what_it_spent(goal_world):
    """Tokens were counted when a run reached its end. One that was stopped,
    or ran out of time, counted nothing: the board read 0 and a budget never
    saw the runs it exists for."""
    w = goal_world
    _cast_disk(w, held=True)
    tid = (await w.post("/api/apollo/tasks", {"title": DISK, "start": True}))["id"]
    await w.until(lambda: w.holding == 1)
    out = await w.post(f"/api/apollo/tasks/{tid}/stop")
    await w.quiet()
    assert out["stopped_runs"] == 1
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and goal["progress"]["tokens"] > 0, goal["progress"]


async def test_a_stop_that_lands_while_a_parking_run_is_being_counted_counts_it_once(goal_world, monkeypatch):
    """A run that parks on a card counts what it streamed so far, and was
    marked counted only after that count had been written. A Stop (or the
    run's time limit) that landed during the write left the stretch looking
    uncounted, so the run's way out counted the same tokens again: a goal
    charged twice for one stretch, toward a budget that then refuses Run
    again."""
    w = goal_world
    w.says("Goal lead", [plan("Clear the old builds"), bash("rm -rf ~/projects/builds/build-2024"),
                         report("The old builds are gone.")])
    counted, writing = [], asyncio.Event()
    count = w.s._note_apollo_run

    async def _note_apollo_run(slot, *, plan=None, tokens=None, endpoint_url=None):
        if tokens and (tokens[0] or tokens[1]):
            counted.append(tuple(tokens))
            if len(counted) == 1:
                await writing.wait()                 # a database that is busy for a moment
        await count(slot, plan=plan, tokens=tokens, endpoint_url=endpoint_url)
    monkeypatch.setattr(w.s, "_note_apollo_run", _note_apollo_run)
    tid = (await w.post("/api/apollo/tasks", {"title": DISK, "start": True}))["id"]
    await w.until(lambda: len(counted) == 1)         # parking on the card: its stretch is being counted
    await w.post(f"/api/apollo/tasks/{tid}/stop")
    writing.set()
    await w.quiet()
    assert len(counted) == 1, f"one stretch, counted {len(counted)} times: {counted}"


async def test_a_lead_whose_team_finished_asks_when_its_own_run_ends_without_a_report(goal_world):
    """A lead hands work on and keeps going. Its teammate finishes first, so
    the report waits for the lead's run to find. That run is then denied its
    delete and ends: the goal read Waiting on a team that had finished, with
    nothing left to start it."""
    w = goal_world
    operator = {"name": "Workstation operator", "role": "Runs commands", "steps": ["Run", "Report"],
                "tools": ["bash"]}
    w.outputs["df"] = "/dev/sda1  40% /"
    w.says("Goal lead",
           [plan("Hand the check on", "Clear the old build"),
            fleet("delegate", lead=operator, brief="Check how full the disk is."),
            hold(bash("rm -rf ~/projects/builds/build-2024")), report("Cleared the old build.")])
    w.says("Workstation operator", [bash("df -h /"), report("The disk is 40% full.")])
    tid = (await w.post("/api/apollo/tasks", {"title": DISK, "start": True}))["id"]
    for _ in range(800):
        members = (await w.team(tid))["members"]
        if w.holding == 1 and len(members) == 2 and members[1]["state"] == "done":
            break
        await asyncio.sleep(0.01)
    assert [m["state"] for m in members] == ["waiting", "done"], members

    w.release()
    await w.quiet()
    [card] = await w.cards()
    await w.answer_card(card, "deny")
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert goal["question"].startswith("The lead's run stopped:") and goal["question"].endswith("Run it again?")
    assert "rm -rf ~/projects/builds/build-2024" not in w.commands()


async def test_a_teammate_you_mark_done_reports_up_and_its_lead_carries_on(goal_world):
    """Mark done was one row's state and nothing else. The teammate read Done
    and the goal above it went on Waiting on its team for ever: no report was
    logged for the lead and nothing started it."""
    w = goal_world
    scout_kit = {"name": "Venue scout", "role": "Finds venues", "steps": ["Look", "Report"],
                 "tools": ["web_search"]}
    w.says("Goal lead",
           [plan("Hand the search on", "Sum it up"),
            fleet("delegate", lead=scout_kit, brief="Find three venues for forty people."),
            report("Handed the search to the Venue scout.")],
           [plan("Hand the search on", "Sum it up", done=2), report("The Mill it is.")])
    real, asked = w.s.run_task_now, []

    async def not_the_second(task_id, **kwargs):
        asked.append(task_id)
        return False if len(asked) == 2 else await real(task_id, **kwargs)
    w.s.run_task_now = not_the_second
    tid = await w.go(VENUE)
    _lead, scout = (await w.team(tid))["members"]
    assert scout["state"] == "needs_you" and (await w.task(tid))["state"] == "waiting"

    out = await w.patch(f"/api/apollo/tasks/{scout['id']}", {"state": "done", "outcome": "I picked the Mill myself."})
    await w.quiet()
    assert out["state"] == "done" and out["outcome"] == "I picked the Mill myself."
    # The lead ran again, and was told who closed its teammate's task and why.
    told = w.told("Goal lead", run=1)
    assert f"Marked done by {OWNER}; its lead did not report this." in told
    assert "I picked the Mill myself." in told
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill it is.", goal


async def test_a_goal_you_mark_done_closes_its_team_and_stops_their_runs(goal_world):
    """A goal marked done left the teammate under it open and its run going:
    it went on to run its command on a goal the board said was finished."""
    w = goal_world
    operator = {"name": "Workstation operator", "role": "Runs commands", "steps": ["Run", "Report"],
                "tools": ["bash"]}
    w.says("Goal lead",
           [plan("Hand the check on", "Sum it up"),
            fleet("delegate", lead=operator, brief="Check how full the disk is."),
            report("Handed the check to the Workstation operator.")])
    w.says("Workstation operator", [hold(bash("df -h /")), report("The disk is 40% full.")])
    tid = (await w.post("/api/apollo/tasks", {"title": DISK, "start": True}))["id"]
    for _ in range(800):
        members = (await w.team(tid))["members"]
        if w.holding == 1 and [m["state"] for m in members] == ["waiting", "working"]:
            break
        await asyncio.sleep(0.01)
    assert [m["state"] for m in members] == ["waiting", "working"], members

    out = await w.patch(f"/api/apollo/tasks/{tid}", {"state": "done", "outcome": "No need: I checked it myself."})
    w.release()
    await w.quiet()
    assert out["state"] == "done"
    assert w.commands() == [], "the teammate's run was stopped with the goal"
    goal, teammate = (await w.team(tid))["members"]
    assert (goal["state"], teammate["state"]) == ("done", "done"), (goal, teammate)
    assert teammate["outcome"] == f"Closed when you marked “{DISK}” done."
    assert (await w.task(tid))["outcome"] == "No need: I checked it myself."
    assert [l for _who, l, _meta in w.posted if "couldn't" in l or "stopped" in l] == [], w.posted


async def test_a_teammate_apollo_marks_done_in_chat_reports_up_the_same_way(goal_world):
    """Apollo's own tool (`apollo update_task`) is the other door to Done, and
    it too was one row's state: said in chat, "mark the scout's task done"
    left the goal above it waiting on its team for good."""
    from src.apollo.tool import apollo
    w = goal_world
    scout_kit = {"name": "Venue scout", "role": "Finds venues", "steps": ["Look", "Report"],
                 "tools": ["web_search"]}
    w.says("Goal lead",
           [plan("Hand the search on", "Sum it up"),
            fleet("delegate", lead=scout_kit, brief="Find three venues for forty people."),
            report("Handed the search to the Venue scout.")],
           [plan("Hand the search on", "Sum it up", done=2), report("The Mill it is.")])
    w.says("Venue scout", [hold(report("Three venues."))])
    tid = (await w.post("/api/apollo/tasks", {"title": VENUE, "start": True}))["id"]
    for _ in range(800):
        members = (await w.team(tid))["members"]
        if w.holding == 1 and [m["state"] for m in members] == ["waiting", "working"]:
            break
        await asyncio.sleep(0.01)
    assert [m["state"] for m in members] == ["waiting", "working"], members

    out = await apollo(json.dumps({"action": "update_task", "id": members[1]["id"], "state": "done",
                                   "outcome": "They picked the Mill themselves."}), "apollo-chat", owner=OWNER)
    w.release()
    await w.quiet()
    assert out.get("exit_code") == 0 and out["task"]["state"] == "done", out
    told = w.told("Goal lead", run=1)
    assert "Marked done by Apollo; its lead did not report this." in told
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill it is.", goal
    assert [h["who"] for h in w.heard if h["turn"] == 0] == ["Goal lead", "Venue scout", "Goal lead"]
    assert (await w.team(tid))["members"][1]["outcome"] == "They picked the Mill themselves."


# ── between one run's report and the next run's start ──────────────────────

SCOUT = {"name": "Venue scout", "role": "Finds venues", "steps": ["Look", "Report"], "tools": ["bash"]}


def _cast_handed_on(w):
    w.says("Goal lead",
           [plan("Hand the search on", "Sum it up"),
            fleet("delegate", lead=SCOUT, brief="Find three venues for forty people."),
            report("Handed the search to the Venue scout.")],
           [HELD, plan("Hand the search on", "Sum it up", done=2), report("Three venues are listed.")])
    w.says("Venue scout", [plan("Search"), bash("curl -s https://venues.example/list"),
                           plan("Search", done=1), report("Found three venues.")])


def _hold_the_next_start(w, monkeypatch):
    """Keep the fleet's next run from starting until the gate is set: the
    moment between a report landing and the run it asked for being in line.
    It is a quarter of a second while the run that reported lets go of its
    slot, and held open here. Answers `(gate, the runs waiting to start)`."""
    gate, waiting = asyncio.Event(), []
    real = w.s._start_apollo_after

    async def _start_apollo_after(run_id, next_task_id, **more):
        waiting.append(next_task_id)
        await gate.wait()
        return await real(run_id, next_task_id, **more)
    monkeypatch.setattr(w.s, "_start_apollo_after", _start_apollo_after)
    return gate, waiting


async def test_a_goal_asked_what_is_true_just_as_its_team_reports_is_not_sent_back_to_you(goal_world, monkeypatch):
    """A teammate's report moves the goal above it back to Working, and its
    lead's next run starts once the run that reported has let go of its slot.
    A goal is asked what is true a moment after its lead's run lets go. Asked
    between the two, it read Working with a run that was over, said "It ended
    without a report", and went back to the person under a lead that then ran
    anyway, with that run's report thrown away."""
    w = goal_world
    gate, waiting = _hold_the_next_start(w, monkeypatch)
    _cast_handed_on(w)
    tid = (await w.post("/api/apollo/tasks", {"title": VENUE, "start": True}))["id"]
    await w.until(lambda: waiting)
    assert (await w.task(tid))["state"] == "working"

    await w.s._settle_apollo(waiting[0])
    goal = await w.task(tid)
    assert goal["state"] == "working" and not goal.get("question"), goal
    assert [meta.get("kind") for _who, _line, meta in w.posted] == [None] * len(w.posted), w.posted

    gate.set()
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "Three venues are listed.", goal
    assert [h["who"] for h in w.heard if h["turn"] == 0] == ["Goal lead", "Venue scout", "Goal lead"]


async def test_the_same_holds_for_a_lead_that_runs_again_with_the_answer_you_gave_while_it_talked(
        goal_world, monkeypatch):
    """The other way a lead's next run is asked for by the run before it: the
    person answered while that run was still saying its last words."""
    w = goal_world
    gate, waiting = _hold_the_next_start(w, monkeypatch)
    w.says("Goal lead",
           [plan(*VENUE_STEPS), fleet("escalate", question="Harbour Hall (40 seats) or The Mill (60)?", kind="needs_info"),
            hold("Waiting on the choice.")],
           [HELD, plan(*VENUE_STEPS, done=3), report("The Mill is held for the offsite.")])
    tid = (await w.post("/api/apollo/tasks", {"title": VENUE, "start": True}))["id"]
    await w.until(lambda: w.holding == 1)
    await w.post(f"/api/apollo/tasks/{tid}/answer", {"answer": "The Mill"})
    w.release()
    await w.until(lambda: waiting and not w.s._executing)

    await w.s._settle_apollo(waiting[0])
    goal = await w.task(tid)
    assert goal["state"] == "working" and not goal.get("question"), goal

    gate.set()
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "The Mill is held for the offsite.", goal
    assert "I answered: The Mill" in w.told("Goal lead", run=1)


async def test_a_goal_whose_leads_next_run_never_comes_asks_you_once_the_wait_is_over(goal_world, monkeypatch):
    """The wait has an end. A next run that is lost leaves the goal asking,
    with what happened, and Run again picks up with the team's report."""
    from src.apollo import runs as apollo_runs
    w = goal_world
    w.s.APOLLO_SETTLE_TRIES = 3
    lost, waits, real = [], [], w.s._start_apollo_after
    settle = apollo_runs.settle

    async def _start_apollo_after(run_id, next_task_id, **more):
        lost.append(next_task_id)
        return False

    def counted(db, task_id, **more):
        out = settle(db, task_id, **more)
        if out["again"] == apollo_runs.START_OWED_AGAIN:
            waits.append(task_id)
        return out
    monkeypatch.setattr(w.s, "_start_apollo_after", _start_apollo_after)
    monkeypatch.setattr(apollo_runs, "settle", counted)
    _cast_handed_on(w)
    tid = (await w.post("/api/apollo/tasks", {"title": VENUE, "start": True}))["id"]
    await w.until(lambda: lost)

    await w.s._settle_apollo(lost[0])
    await w.quiet()
    assert len(waits) >= 3 and set(waits) == {lost[0]}, "it is given its tries first"
    goal = await w.task(tid)
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == "The lead's run stopped: Its next run never started. Run it again?"

    monkeypatch.setattr(w.s, "_start_apollo_after", real)
    await w.post(f"/api/apollo/tasks/{tid}/start")
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["outcome"] == "Three venues are listed.", goal
    assert "Found three venues." in w.told("Goal lead", run=1)


async def test_a_next_run_the_scheduler_refuses_is_said_at_once_not_waited_for(goal_world):
    w = goal_world
    _cast_handed_on(w)
    real, asked = w.s.run_task_now, []

    async def not_the_third(task_id, **kwargs):
        asked.append(task_id)
        return False if len(asked) == 3 else await real(task_id, **kwargs)
    w.s.run_task_now = not_the_third
    w.s.APOLLO_SETTLE_TRIES = 400        # were it waited for, this test would not end in time

    tid = await w.go(VENUE)
    goal = await w.task(tid)
    assert len(asked) == 3 and goal["state"] == "needs_you", (asked, goal)
    assert goal["question"] == "The lead's run stopped: Its next run never started. Run it again?"


async def test_a_restart_between_a_report_and_the_next_run_asks_at_once(goal_world, monkeypatch):
    """Whatever was about to start the lead's next run died with the last
    process, so there is nothing to wait for when the scheduler starts."""
    w = goal_world
    w.s.APOLLO_SETTLE_TRIES = 400        # were it waited for, this test would not end in time
    lost = []

    async def _start_apollo_after(run_id, next_task_id, **more):
        lost.append(next_task_id)        # the server went down here
        return False
    monkeypatch.setattr(w.s, "_start_apollo_after", _start_apollo_after)
    _cast_handed_on(w)
    tid = (await w.post("/api/apollo/tasks", {"title": VENUE, "start": True}))["id"]
    await w.until(lambda: lost and not w.s._executing)
    assert (await w.task(tid))["state"] == "working"

    assert w.s._settle_apollo_after_a_restart() == 1
    for _ in range(300):
        goal = await w.task(tid)
        if goal["state"] != "working":
            break
        await asyncio.sleep(0.01)
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == "The lead's run stopped: Its next run never started. Run it again?"
    await w.quiet()
