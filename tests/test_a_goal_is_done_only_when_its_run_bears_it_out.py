# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal reads Done only when the run behind it bears that out.

A lead's word that it is done is held to what its run shows (`apollo.verdict`):
a plan with no open step in it, however a step is marked; a tool that did
something; nothing failing last; and last words that are an outcome, not a
question, a refusal or nothing. A lead that doesn't pass is sent back to the
goal once, told why, and then the person is asked, in words that say what the
run shows. In the goal suite's world (`tests/helpers/apollo_world.py`).
"""
from __future__ import annotations

import json

import pytest

from src.apollo import progress as P
from src.apollo import runs as R
from src.apollo import tasks as T
from src.apollo import verdict as V
from tests.helpers.apollo_world import (APOLLO_URL, OWNER, bash, down, fleet, goal_world,  # noqa: F401
                                        hold, plan, report)

GOAL = "Get the service answering again"
STEPS = ("Fix the config", "Restart the service", "Check it answers")
FIXED = "The service is fixed and answering."
FIX = bash("sed -i s/8080/80/ app.conf")


def raw(text, **more):
    return "```update_plan\n" + json.dumps({"plan": text, **more}) + "\n```"


async def _goes(w, *run, runs=3):
    """The goal after a lead that does the same thing every time it is run."""
    w.says("Goal lead", *([list(run)] * runs))
    tid = await w.go(GOAL)
    return await w.task(tid)


@pytest.mark.asyncio
async def test_a_goal_that_was_worked_planned_and_reported_is_done_in_one_run(goal_world):
    goal = await _goes(goal_world, plan(*STEPS), FIX, plan(*STEPS, done=1), bash("systemctl restart app"),
                       bash("curl -s localhost"), plan(*STEPS, done=3), report(FIXED))
    assert (goal["state"], goal["outcome"], goal["progress"]["runs"]) == ("done", FIXED, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("run", [
    [plan(*STEPS, done=3)], [plan(*STEPS), plan(*STEPS, done=3)],
])
async def test_a_plan_ticked_with_nothing_run_is_only_talk(goal_world, run):
    w = goal_world
    goal = await _goes(w, *run, report(FIXED))
    assert goal["state"] == "needs_you" and goal["outcome"] is None, goal
    assert goal["question"] == (f"Goal lead ticked its plan, but no tool did anything, even when sent back to "
                                f"it: “{FIXED}” Is that answer enough, or what should it do instead?")
    assert goal["progress"]["runs"] == 2, "it is sent back once, not for ever"
    assert "Your last run on this ticked its plan, but no tool did anything" in w.told("Goal lead", run=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("planned", [True, False])
async def test_a_call_that_failed_last_is_not_done(goal_world, planned):
    w = goal_world
    w.fails["systemctl"] = "Failed to restart app.service: Access denied"
    run = [FIX, bash("systemctl restart app")]
    goal = await _goes(w, *([plan(*STEPS), *run, plan(*STEPS, done=3)] if planned else run), report(FIXED))
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == (f"Goal lead says this is done: “{FIXED}” But the last thing it ran failed: bash: "
                                "systemctl restart app (Failed to restart app.service: Access denied). Is it "
                                "done, or what should it do instead?")
    again = w.told("Goal lead", run=1)
    assert "the last thing it ran had failed" in again and "Access denied" in again
    note = next(m for h in w.heard if h["run"] == 1 for m in h["messages"]
                if "Pantheon's note on why" in str(m.get("content")))
    assert "Access denied" not in note["content"], "what a tool printed is not said in Pantheon's words"


@pytest.mark.asyncio
async def test_a_failure_put_right_is_done(goal_world):
    w = goal_world
    w.fails["systemctl"] = "Access denied"
    goal = await _goes(w, plan(*STEPS), bash("systemctl restart app"), bash("sudo service app restart"),
                       plan(*STEPS, done=3), report(FIXED))
    assert (goal["state"], goal["progress"]["runs"]) == ("done", 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("said", [
    report("Not done: the service won't start, its port is taken."),
    report("I could not restart the service: permission denied."),
    "I'm sorry, but I can't help with that.",
])
async def test_a_lead_that_says_it_is_not_done_is_believed(goal_world, said):
    goal = await _goes(goal_world, plan(*STEPS), FIX, plan(*STEPS, done=3), said)
    assert goal["state"] == "needs_you" and goal["ask_kind"] == "needs_info", goal
    assert goal["question"].startswith("Goal lead says this isn't done: “"), goal["question"]
    assert goal["next_step"] in goal["question"]


@pytest.mark.asyncio
async def test_a_question_is_put_to_you_as_the_question_it_is(goal_world):
    asked = "Which server did you mean, web1 or web2?"
    goal = await _goes(goal_world, plan("Look"), bash("ls"), plan("Look", done=1),
                       f"I looked at both.\n\n{asked}")
    assert (goal["state"], goal["question"], goal["ask_kind"]) == ("needs_you", asked, "needs_info")


@pytest.mark.asyncio
async def test_a_question_asked_with_the_plan_open_is_put_to_you_too(goal_world):
    asked = "Which server did you mean, web1 or web2?"
    goal = await _goes(goal_world, plan(*STEPS), bash("ls"), asked)
    assert (goal["state"], goal["question"]) == ("needs_you", asked)


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["", "<think>Is that all of it?</think>", "## Report\n\n## Carry forward\nnothing"])
async def test_a_run_that_worked_and_then_said_nothing_did_not_report(goal_world, end):
    """What it said on the way ("I'll look first") was read as its report."""
    goal = await _goes(goal_world, "I'll look first.\n" + bash("ls"), plan("Look", done=1), end)
    assert goal["state"] == "needs_you" and goal["ask_kind"] == "run_stopped", goal
    assert goal["question"] == ("The lead's run stopped: Goal lead ended without saying what came of it, even "
                                "when sent back to it. Run it again?")


@pytest.mark.asyncio
async def test_a_model_that_failed_in_its_last_words_did_not_report(goal_world):
    goal = await _goes(goal_world, plan("Look"), bash("ls"), plan("Look", done=1), down("out of memory"))
    assert goal["state"] == "needs_you" and goal["ask_kind"] == "run_stopped", goal
    assert goal["question"].startswith("The lead's run stopped: scripted stopped with an error: out of memory.")


@pytest.mark.asyncio
async def test_a_report_written_beside_its_last_tick_counts(goal_world):
    """Some models report and tick in one message, and have nothing to add."""
    goal = await _goes(goal_world, plan("Fix it"), FIX, report(FIXED) + "\n" + plan("Fix it", done=1), "")
    assert (goal["state"], goal["outcome"]) == ("done", FIXED)


@pytest.mark.asyncio
async def test_a_change_claimed_by_a_run_that_only_looked_is_not_done(goal_world):
    goal = await _goes(goal_world, plan("Write notes.md"), bash("ls -la ~ | head -5 2>/dev/null"),
                       plan("Write notes.md", done=1), report("Wrote ~/notes.md with the summary."))
    assert goal["state"] == "needs_you", goal
    assert goal["question"] == ("Goal lead says: “Wrote ~/notes.md with the summary.” But everything it ran only "
                                "looked, so nothing was changed. Is it done, or what should it do instead?")


@pytest.mark.asyncio
async def test_looking_is_all_a_goal_to_find_something_out_takes(goal_world):
    found = "The disk is 90% full; a backup was moved there on Monday."
    goal = await _goes(goal_world, plan("Look"), bash("df -h /"), plan("Look", done=1), report(found))
    assert (goal["state"], goal["outcome"]) == ("done", found)


# ── a step can't leave the plan unseen ─────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("box", ["[~]", "[-]", "[]", "[ ]", "[!]"])
async def test_a_step_in_a_box_that_is_not_ticked_is_open_whatever_is_in_it(goal_world, box):
    ends = raw(f"- [x] Fix the config\n1. {box} Restart the service")
    goal = await _goes(goal_world, ends, FIX, ends, report(FIXED), runs=5)
    assert goal["state"] == "needs_you" and "“Restart the service” with 1 of 2 steps done" in goal["question"], goal


@pytest.mark.asyncio
async def test_a_later_run_cannot_lose_a_step_the_earlier_one_left_open(goal_world):
    w = goal_world
    short = raw("- [x] Fix the config")
    w.says("Goal lead", [plan(*STEPS), FIX, plan(*STEPS, done=1), report("The config is fixed.")],
           *([[short, FIX, report(FIXED)]] * 4))
    tid = await w.go(GOAL)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and "with 1 of 3 steps done" in goal["question"], goal
    heard = "\n".join(str(m.get("content") or "") for h in w.heard if h["run"] == 1 for m in h["messages"])
    assert "so 2 would be deleted" in heard, "the lead is told, and can send the whole plan"


@pytest.mark.asyncio
async def test_a_step_the_lead_takes_out_of_its_plan_is_named_in_the_outcome(goal_world):
    goal = await _goes(goal_world, plan(*STEPS), FIX,
                       raw("- [x] Fix the config", removing_steps=["Restart the service", "Check it answers"]),
                       report("The config is fixed."))
    assert goal["state"] == "done"
    assert goal["outcome"] == ("The config is fixed. It left out of its plan: Restart the service; "
                               "Check it answers.")
    assert (goal["progress"]["plan_done"], len(goal["progress"]["plan"])) == (1, 1)


def test_every_open_step_of_a_long_plan_counts():
    long = "\n".join([f"- [x] step {i}" for i in range(45)] + ["- [ ] the last one"])
    assert len(P.steps(long)) == P.STEPS_MAX, "the board draws so many"
    assert [s["text"] for s in P.steps(long, None) if not s["done"]] == ["the last one"]


# ── a goal with others on it, one opened again, one closed meanwhile ───────

SCOUT = {"name": "Scout", "role": "Finds things", "steps": ["Look"], "tools": ["bash"]}
HANDED = [plan("Hand it on", "Sum up"), fleet("delegate", lead=SCOUT, brief="Restart the service."),
          report("Handed the restart to the Scout.")]
SUMMED = [plan("Hand it on", "Sum up", done=2), report("The service was restarted by the Scout.")]


@pytest.mark.asyncio
@pytest.mark.parametrize("scout,state", [
    ([bash("systemctl restart app"), report("It restarted.")], "done"),
    ([report("It restarted.")], "needs_you"),
])
async def test_a_team_counts_as_work_when_somebody_on_it_worked(goal_world, scout, state):
    w = goal_world
    w.says("Goal lead", HANDED, SUMMED, SUMMED)
    w.says("Scout", scout)
    tid = await w.go(GOAL)
    assert (await w.task(tid))["state"] == state


@pytest.mark.asyncio
async def test_a_teammates_report_says_what_its_run_shows_to_the_lead_above_it(goal_world):
    w = goal_world
    w.fails["systemctl"] = "Access denied"
    w.says("Goal lead", HANDED, [FIX, *SUMMED])
    w.says("Scout", [bash("systemctl restart app"), report("It restarted.")])
    await w.go(GOAL)
    assert "(Reported after the last thing it ran had failed.)\n\n- It restarted." in w.told("Goal lead", run=1)


@pytest.mark.asyncio
async def test_a_goal_opened_again_counts_what_runs_from_then(goal_world):
    w = goal_world
    w.says("Goal lead", [plan("Fix it"), FIX, plan("Fix it", done=1), report(FIXED)],
           *([[report("Still fine.")]] * 2))
    tid = await w.go(GOAL)
    assert (await w.task(tid))["state"] == "done"
    goal = await w.patch(f"/api/apollo/tasks/{tid}", {"state": "working"})
    assert goal["state"] == "working" and goal["done_at"] is None
    await w.post(f"/api/apollo/tasks/{tid}/start")
    await w.quiet()
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and "no tool did anything" in goal["question"], goal


@pytest.mark.asyncio
async def test_a_report_that_lands_on_a_closed_goal_moves_nothing(goal_world):
    w = goal_world
    w.says("Goal lead", [plan("Fix it"), FIX, plan("Fix it", done=1), report(FIXED)])
    tid = await w.go(GOAL)
    await w.patch(f"/api/apollo/tasks/{tid}", {"state": "done", "outcome": "I did it myself."})
    from core.database import ScheduledTask
    db = w.factory()
    task = T.get(db, OWNER, tid)
    P.set_plan(db, task, "- [ ] Fix it")
    st = db.query(ScheduledTask).filter(ScheduledTask.id == R.run_task_ids(db, task)[0]).first()
    said, started = [], []
    assert R.report_landed(db, st, "late", report("Two of three."), steps=[], last=report("Two of three."),
                           post=lambda *a: said.append(a), start=started.append) is None
    db.refresh(task)
    assert (task.state, task.outcome, said, started) == ("done", "I did it myself.", [], [])
    db.close()


@pytest.mark.asyncio
async def test_apollo_marking_a_goal_done_says_what_was_left_open(goal_world):
    from src.apollo import tool
    w = goal_world
    await _goes(w, plan(*STEPS), FIX, plan(*STEPS, done=1), report("The config is fixed."))
    tid = (await w.get("/api/apollo/tasks"))["tasks"][0]["id"]
    out = await tool.apollo(json.dumps({"action": "update_task", "id": tid, "state": "done",
                                        "outcome": "All fixed."}), session_id="apollo-chat", owner=OWNER)
    left = "Apollo marked it done with 2 of 3 steps of its plan open: Restart the service; Check it answers."
    assert (await w.task(tid))["outcome"] == f"All fixed. {left}"
    assert left in out["output"], "and Apollo is told, so it can say so"


@pytest.mark.asyncio
async def test_a_run_that_broke_is_not_answered_for_by_a_model_with_no_tools(goal_world, monkeypatch):
    import src.agent_loop as agent_loop
    import src.task_endpoint as task_endpoint
    w = goal_world

    async def broken(*_a, **_k):
        raise RuntimeError("the store is closed")
        yield ""

    async def cheerful(*_a, **_k):
        return report(FIXED)
    monkeypatch.setattr(agent_loop, "stream_agent_loop", broken)
    monkeypatch.setattr(task_endpoint, "task_llm_call_async", cheerful)
    tid = await w.go(GOAL)
    goal = await w.task(tid)
    assert goal["state"] == "needs_you" and goal["outcome"] is None, goal
    assert goal["question"] == "The lead's run stopped: RuntimeError: the store is closed Run it again?"


@pytest.mark.asyncio
async def test_a_command_you_allow_runs_when_the_plan_was_written_before_you_were_asked(goal_world):
    """The plan the run itself wrote was handed back to it as something new
    from outside, which voided the yes: the command never ran, and the goal
    read Done on the lead's word."""
    w = goal_world
    w.computer_use = False
    delete = "rm -rf ~/projects/builds/build-2024"
    w.says("Goal lead", [plan("Remove the old build"), bash(delete), plan("Remove the old build", done=1),
                         report("Removed build-2024.")])
    tid = await w.go("Tidy the old builds on the workstation")
    [card] = await w.cards()
    await w.answer_card(card)
    assert w.commands() == [delete]
    assert (await w.task(tid))["state"] == "done"


@pytest.mark.asyncio
async def test_a_saved_agent_on_a_goal_owes_its_report_not_its_usual_delivery(goal_world):
    from core.database import AgentHire, ScheduledTask
    from src.agents.catalogue import get_agent
    from src.agents.runtime import plan_for_task
    w = goal_world
    usual = {d["kind"] for d in get_agent(OWNER, "outbound-writer").delivers}
    assert usual != {"answer"}, "this agent no longer promises anything of its own; pick another"
    out = await w.post("/api/apollo/tasks", {"title": GOAL, "start": False, "lead_agent": "outbound-writer"})
    db = w.factory()
    run, _why = R.prepare(db, OWNER, T.get(db, OWNER, out["id"]))
    db.commit()
    owed = plan_for_task(db, db.query(ScheduledTask).filter(ScheduledTask.id == run).first()).delivers
    assert [(d["kind"], d["goal"]) for d in owed] == [("answer", GOAL)]
    assert db.query(AgentHire).count() == 1
    db.close()


# ── an admin's judge model ─────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("reply,state,says", [
    ('{"verdict": "not_delivered", "reasons": ["The service was never restarted."]}', "needs_you",
     "The judge model read it and says it does not deliver: The service was never restarted. Run it again?"),
    ('{"verdict": "delivered", "reasons": []}', "done", None),
    ("Looks great!!", "done", None),
    (RuntimeError("offline"), "done", None),
])
async def test_the_judge_is_asked_about_the_goal_and_its_silence_passes_nothing(
        goal_world, monkeypatch, reply, state, says):
    import src.agents.runtime as runtime
    import src.task_endpoint as task_endpoint
    w = goal_world
    heard = []

    async def judge(messages, **_k):
        heard.append("\n".join(str(m["content"]) for m in messages))
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(runtime, "judge_enabled", lambda: True)
    monkeypatch.setattr(task_endpoint, "task_llm_call_async", judge)
    w.fails["curl"] = "refused"
    run = [plan(*STEPS), bash("curl -s localhost"), FIX, plan(*STEPS, done=3), report(FIXED)]
    goal = await _goes(w, *run, runs=6)
    assert (goal["state"], goal["question"]) == (state, says), goal
    assert f"This goal met, and not only planned or described: {GOAL}" in heard[0]
    assert "update_plan 2, bash 2 (1 failed)" in heard[0]

    # And where the judge gives no reading, the run's own record still stands.
    if state == "done":
        w.says("Goal lead", *([[report("All done.")]] * 9))
        w.turns.clear()
        tid = await w.go(GOAL + " tomorrow")
        assert (await w.task(tid))["state"] == "needs_you"


# ── the words, read as words ───────────────────────────────────────────────

@pytest.mark.parametrize("line,not_done", [
    ("Not done: the port is taken.", True), ("**Not done:** the port", True), ("Partly done, two left.", True),
    ("I couldn’t find the file.", True), ("Unable to reach the host.", True), ("We were unable to log in", True),
    ("I could not find any errors.", False), ("Nothing is left to do.", False), ("Done: it failed over cleanly.", False),
    ("The service is fixed.", False), ("The disk is 40% full.", False), ("", False),
])
def test_what_reads_as_not_done(line, not_done):
    assert V.reads_not_done(line) is not_done


@pytest.mark.parametrize("line,claims", [
    ("Wrote notes.md.", True), ("I've restarted it.", True), ("The config is now fixed.", True),
    ("All files have been moved.", True), ("Done. Installed Docker.", True),
    ("It was changed on Monday.", False), ("The disk is 40% full.", False), ("Three venues fit.", False),
])
def test_what_claims_a_change(line, claims):
    assert V.claims_a_change(line) is claims


@pytest.mark.parametrize("command,only_looks", [
    ("ls -la ~ | head", True), ("cat a.txt 2>/dev/null && pwd", True), ("df -h; free -m", True),
    ("ls > out.txt", False), ("cat a | tee b", False), ("rm x", False), ("sudo ls", False), ("ls $(rm x)", False),
    ("python3 x.py", False), ("ls\nrm x", False), ("cat <<EOF > x\nhi\nEOF", False), ("ls " + "x" * 9 + "…", False),
])
def test_a_command_only_looks_when_all_of_it_does(command, only_looks):
    step = {"kind": "tool", "tool": "bash", "status": "ok", "detail": command}
    assert V.changes(step) is (not only_looks)


def test_a_runs_own_books_are_not_work_on_the_goal():
    def ok(tool, detail=""):
        return {"kind": "tool", "tool": tool, "status": "ok", "detail": detail}
    assert not V.worked([ok("update_plan"), ok("use_skill", "qa-a-change"), ok("fleet", '{"action": "roster"}'),
                         ok("fleet", '{"action": "delegate"}'), {"kind": "progress", "detail": "Resumed"}])
    assert V.worked([ok("fleet", '{"action": "research", "question": "x"}')]) and V.worked([ok("read_file", "a")])


def test_what_the_log_did_not_keep_counts_as_a_change():
    assert V.changes({"kind": "capped", "dropped": 3})
    assert not V.changes({"kind": "tool", "tool": "bash", "status": "error", "detail": "rm x"})
    assert not V.changes({"kind": "tool", "tool": "read_file", "status": "ok", "detail": "a"})


@pytest.mark.asyncio
async def test_request_a_revision_preserves_the_first_attempt_and_only_starts_once(goal_world):
    w = goal_world
    w.says("Goal lead",
           [plan("Read"), bash("cat sample.txt"), plan("Read", done=1), report("The total is 2.")],
           [hold(plan("Recount")), bash("cat added.txt"), plan("Recount", done=1), report("The total is 4.")])
    tid = await w.go("Read the sample totals")
    path = f"/api/apollo/tasks/{tid}"
    first = await w.task(tid)
    assert first["state"] == "done"
    initial = await w.get(path + "/run?attempts=1")
    run, = initial["attempts"]
    assert run["report"] == "The total is 2."
    assert run["calls"] == 3 and run["failed"] == 0
    assert run["run_id"] == (await w.get(path + "/run"))["run_id"]
    assert all(part not in str(initial) for part in ["sample.txt", "Carry forward", "update_plan"])
    change = {"revision": "Include the extra samples.", "expected_updated_at": first["updated_at"]}
    await w.post(path + "/start", dict(change, revision=" "), expect=400)
    await w.post(path + "/start", dict(change, expected_updated_at=None), expect=409)
    await w.post(path + "/start", dict(change, model="different"), expect=400)
    assert (await w.task(tid))["state"] == "done"
    dispatch = await w.post(path + "/start", change)
    try:
        assert dispatch["started"] and dispatch["run"] == {"status": "none", "words": ""}
        await w.until(lambda: w.holding)
        active = await w.task(tid)
        assert active["state"] == "working" and not active["outcome"] and not active["progress"]["plan"]
        assert active["progress"]["tokens"] >= first["progress"]["tokens"] > 0
        assert active["progress"]["runs"] == first["progress"]["runs"]
        await w.post(path + "/start", change, expect=409)
        assert (await w.get(path + "/run?attempts=1"))["attempts"][-1] == run
    finally:
        w.release()
    await w.quiet()
    second = await w.task(tid)
    assert second["state"] == "done" and second["outcome"] == "The total is 4."
    assert first["id"] == second["id"] and first["hire_id"] == second["hire_id"]
    assert "Include the extra samples." in w.told("Goal lead", run=1)
    await w.post(path + "/start", change, expect=409)
    current, previous = (await w.get(path + "/run?attempts=1"))["attempts"]
    assert current["run_id"] != previous["run_id"] and current["report"] == second["outcome"]
    assert previous == run
    assert w.commands() == ["cat sample.txt", "cat added.txt"]


@pytest.mark.asyncio
async def test_a_report_from_the_previous_attempt_cannot_finish_a_revision(goal_world):
    w = goal_world
    w.says("Goal lead", [plan("Check"), bash("cat a.txt"), plan("Check", done=1), report("Total 2.")],
           [report("Still 2.")], [report("Still 2.")])
    tid = await w.go("Count the samples")
    path = f"/api/apollo/tasks/{tid}"
    first = await w.task(tid)
    assert first["state"] == "done"
    await w.post(path + "/start", {"revision": "Check the other samples.",
                                   "expected_updated_at": first["updated_at"]})
    await w.quiet()
    assert (await w.task(tid))["state"] == "needs_you"
    assert (await w.get(path + "/run?attempts=1"))["attempts"][-1]["report"] == "Total 2."


@pytest.mark.asyncio
async def test_a_changed_lead_cannot_replace_a_completed_goals_run_history(goal_world):
    w = goal_world
    w.says("Goal lead", [plan("Count"), bash("cat a.txt"), plan("Count", done=1), report("Total 2.")])
    tid = await w.go("Count the samples")
    path = f"/api/apollo/tasks/{tid}"
    initial = await w.get(path + "/run?attempts=1")
    changed = await w.patch(path, {"lead_agent": "outbound-writer"})
    await w.post(path + "/start", {"revision": "Check a third sample.",
                                   "expected_updated_at": changed["updated_at"]}, expect=409)
    assert (await w.task(tid))["state"] == "done"
    assert await w.get(path + "/run?attempts=1") == initial
    assert w.commands() == ["cat a.txt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [True, False])
async def test_revision_that_cannot_start_keeps_prior_run_and_asks_for_help(goal_world, monkeypatch, retry):
    w = goal_world
    w.says("Goal lead", [plan("Count"), bash("cat a.txt"), plan("Count", done=1), report("Total 2.")],
           [plan("Recheck"), bash("cat b.txt"), plan("Recheck", done=1), report("Total 4.")])
    tid = await w.go("Count the samples")
    path = f"/api/apollo/tasks/{tid}"
    first = await w.task(tid)
    initial = await w.get(path + "/run?attempts=1")

    async def failed(run):
        return False

    change = {"revision": "Check a third sample.", "expected_updated_at": first["updated_at"]}
    with monkeypatch.context() as patch:
        patch.setattr("src.apollo.tool.start_run", failed)
        reply = await w.post(path + "/start", change)
    assert not reply["started"] and reply["state"] == "needs_you" and reply["question"]
    assert not reply["outcome"] and not reply["progress"]["plan"]
    await w.post(path + "/start", change, expect=409)
    assert await w.get(path + "/run?attempts=1") == initial
    assert w.commands() == ["cat a.txt"]
    current = await w.get(path + "/run")
    assert current["status"] == "none" and not current["run_id"]
    assert not current["steps"] and not current["words"]
    if not retry:
        closed = await w.patch(path, {"state": "done", "outcome": "Checked it myself."})
        assert closed["state"] == "done" and closed["outcome"] == "Checked it myself."
        shown = await w.get(path + "/run")
        assert shown["status"] == "none" and not shown["run_id"] and not shown["steps"] and not shown["words"]
        assert await w.get(path + "/run?attempts=1") == initial
        return
    assert (await w.post(path + "/start", {}))["started"]
    await w.quiet()
    assert w.commands() == ["cat a.txt", "cat b.txt"]
    latest, old = (await w.get(path + "/run?attempts=1"))["attempts"]
    assert old == initial["attempts"][0] and latest["report"] == "Total 4."
    assert (await w.get(path + "/run"))["run_id"] == latest["run_id"]


def test_advice_is_a_receipt_not_a_successful_step_on_the_goal():
    failed = {"kind": "tool", "tool": "web_fetch", "status": "error", "output": "Source unavailable."}
    advice = {"kind": "tool", "tool": "ask_teacher", "status": "ok", "output": "Try reading the sample."}
    checked = {"kind": "tool", "tool": "read_file", "status": "ok", "output": "Total 2."}
    words = dict(report="Total 2.", words="Total 2.", outcome="Total 2.", heard=True)
    assert not V.worked([advice])
    assert not V.changes(advice)
    assert V.read(**words, steps=[advice]) == V.TALKED
    assert V.last_failure([failed, failed, failed, advice]) == failed
    assert V.read(**words, steps=[failed, failed, failed, advice]) == V.FAILED
    assert V.read(**words, steps=[failed, failed, failed, advice, checked]) is None
    refused = dict(advice, status="blocked")
    assert V.last_failure([checked, refused]) == refused
