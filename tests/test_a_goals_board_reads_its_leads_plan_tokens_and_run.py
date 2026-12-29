# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a goal's board is told about the work behind it.

The owner's test (2026-11-25): a goal "shows Working with 0 tokens, the plan
is just the goal". Each was a thing the engine knew and the board was never
told: the lead's `update_plan` was an event the scheduler dropped; tokens were
read from a table a scheduled run never writes; and "Working" was written
before any run existed and only a landed report or an exception ever changed
it. `src/apollo/progress.py` keeps the plan and the tokens, `runs.run_now`
reads where the run is from the run table, and `runs.settle` makes a goal say
what is true once its run lets go. The suite drives all of it through the
scheduler (`tests/test_apollos_goal_suite_*`); these pin the parts on their
own, over a temp database.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.apollo import progress as P
from src.apollo import runs
from src.apollo import tasks as T
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)

ADA = "ada"
PAID = "https://api.example-llm.com/v1/chat/completions"
LOCAL = "http://localhost:1234/v1/chat/completions"


@pytest.fixture
def db(apollo_db):
    d = apollo_db()
    yield d
    d.close()


def _goal(db, title="Update the workstation", *, parent=None, n=1):
    """A goal whose lead is a hire that runs as scheduled task `run-{n}`."""
    from core.database import AgentHire, AgentHireTask, ScheduledTask
    t = T.create(db, ADA, title=title, pick=lambda o, x: {"id": "ops"},
                 parent_id=parent.id if parent is not None else None)
    db.add(AgentHire(id=f"hire-{n}", owner=ADA, agent_id="ops", version="1", name="Ops"))
    db.add(ScheduledTask(id=f"run-{n}", owner=ADA, name="Lead run", prompt="x", task_type="llm",
                         schedule="once"))
    db.flush()
    db.add(AgentHireTask(task_id=f"run-{n}", hire_id=f"hire-{n}", trigger=0))
    t.hire_id = f"hire-{n}"
    T.set_state(t, "working", next_step="Ops is on it.")
    db.commit()
    return t


def _run(db, n=1, status="running", **more):
    from core.database import TaskRun, utcnow_naive
    r = TaskRun(id=f"r-{n}-{status}", task_id=f"run-{n}", status=status, started_at=utcnow_naive(), **more)
    db.add(r)
    db.commit()
    return r


# ── the plan ───────────────────────────────────────────────────────────────

def test_a_checklist_is_read_as_steps_with_their_ticks():
    assert P.steps("- [x] Refresh apt\n- [ ] Install Docker\n* [X] Check it") == [
        {"text": "Refresh apt", "done": True}, {"text": "Install Docker", "done": False},
        {"text": "Check it", "done": True}]


def test_a_list_without_boxes_is_still_a_plan_and_prose_is_not():
    assert P.steps("Here is my plan:\n1. Check the disk\n2) Free some space") == [
        {"text": "Check the disk", "done": False}, {"text": "Free some space", "done": False}]
    assert P.steps("I will look into it and report back.") == []
    # Once any line has a box, only boxed lines are steps: notes under a step are not.
    assert [s["text"] for s in P.steps("- [ ] Install\n  - from the Ubuntu archive")] == ["Install"]
    assert len(P.steps("\n".join(f"- [ ] step {i}" for i in range(90)))) == P.STEPS_MAX


def test_a_leads_plan_is_kept_on_its_task_and_words_that_are_no_plan_leave_it(db):
    t = _goal(db)
    assert runs.note_plan("hire-1", "- [ ] Refresh apt\n- [ ] Install Docker") is True
    assert runs.note_plan("hire-1", "- [x] Refresh apt\n- [ ] Install Docker") is True
    assert runs.note_plan("hire-1", "On it!") is False, "a plan with no step replaced the plan"
    assert runs.note_plan("no-such-hire", "- [ ] x") is False
    db.expire_all()
    shown = P.of(db, t.id)
    assert shown["plan"] == [{"text": "Refresh apt", "done": True},
                             {"text": "Install Docker", "done": False}]
    assert shown["plan_done"] == 1 and shown["plan_at"].endswith("Z")
    assert P.left(db, t) == (["Install Docker"], 2)
    assert P.checklist(db, t) == "- [x] Refresh apt\n- [ ] Install Docker"


def test_a_task_with_nothing_kept_reads_as_empty(db):
    t = _goal(db)
    assert P.of(db, t.id) == {"plan": [], "plan_done": 0, "plan_at": None, "tokens_in": 0,
                              "tokens_out": 0, "tokens": 0, "runs": 0, "note": None}
    assert P.left(db, t) == ([], 0) and P.checklist(db, t) == ""
    assert P.for_tasks(db, [t.id, "nope"]) == {}


# ── the tokens ─────────────────────────────────────────────────────────────

def test_tokens_are_counted_on_any_model_and_charged_only_on_a_paid_one(db):
    t = _goal(db)
    assert runs.note_tokens("hire-1", 900, 100, LOCAL) == 1000
    db.expire_all()
    assert P.of(db, t.id)["tokens"] == 1000 and T.get(db, ADA, t.id).spent_tokens == 0
    assert runs.note_tokens("hire-1", 400, 100, PAID) == 500
    db.expire_all()
    shown = P.of(db, t.id)
    assert (shown["tokens_in"], shown["tokens_out"], shown["tokens"]) == (1300, 200, 1500)
    assert T.get(db, ADA, t.id).spent_tokens == 500
    assert runs.note_tokens("no-such-hire", 5, 5, PAID) == 0


def test_a_teammates_paid_tokens_spend_the_goals_budget_too(db):
    from core.database import ApolloFleetLink
    goal = _goal(db)
    child = _goal(db, "Install Docker", parent=goal, n=2)
    db.add(ApolloFleetLink(task_id=child.id, owner=ADA, goal_id=goal.id, from_agent="ops", via="delegate"))
    db.commit()
    runs.note_tokens("hire-2", 700, 300, PAID)
    db.expire_all()
    assert T.get(db, ADA, child.id).spent_tokens == 1000 and T.get(db, ADA, goal.id).spent_tokens == 1000
    assert P.of(db, goal.id)["tokens"] == 0, "the goal's own count is its own lead's"


def test_a_goals_card_counts_its_whole_teams_tokens_as_its_board_does(db):
    """Seen on the page: a goal's card read 20.4k tokens beside its own board
    reading 42.8k. The card counted the lead's runs, the board the team's."""
    from src.apollo import fleet
    goal = _goal(db)
    child = _goal(db, "Install Docker", parent=goal, n=2)
    grandchild = _goal(db, "Check the version", parent=child, n=3)
    alone = _goal(db, "Read the disk", n=4)
    theirs = T.create(db, "bob", title="Bob's goal", pick=lambda o, x: {"id": "ops"})
    db.commit()
    runs.note_tokens("hire-1", 900, 100, LOCAL)
    runs.note_tokens("hire-2", 3000, 200, LOCAL)
    runs.note_tokens("hire-3", 40, 2, LOCAL)
    runs.note_tokens("hire-4", 7, 0, LOCAL)
    db.expire_all()
    rows = T.list_for(db, ADA)
    kept = P.for_tasks(db, [r.id for r in rows])
    got = fleet.goal_tokens(db, ADA, rows, kept)
    assert got == {goal.id: 1000 + 3200 + 42, alone.id: 7}, "one figure per goal, none for a task under one"
    assert got[goal.id] == fleet.team(db, ADA, T.get(db, ADA, goal.id))["tokens"], "the board's own number"
    # Only the goal is in the list (its teammates fell off the end of it): still its team's.
    assert fleet.goal_tokens(db, ADA, [T.get(db, ADA, goal.id)]) == {goal.id: 4242}
    assert fleet.goal_tokens(db, ADA, [T.get(db, ADA, child.id)]) == {}
    assert fleet.goal_tokens(db, "bob", T.list_for(db, "bob")) == {theirs.id: 0}, "another person's goals, theirs alone"


def test_a_metered_run_is_not_counted_twice_and_an_unmetered_one_is_estimated():
    from src.task_scheduler import TaskScheduler
    assert TaskScheduler._streamed_tokens({"prompt_chars": 4000, "chars": 800}) == (1000, 200)
    assert TaskScheduler._streamed_tokens({}) == (0, 0)


# ── where the run is ───────────────────────────────────────────────────────

def test_where_a_goals_run_is_comes_from_the_run_table(db):
    from core.database import ScheduledTask, utcnow_naive
    t = _goal(db)
    assert runs.run_now(db, t)["status"] == "none"
    _run(db, status="error", error="The model's endpoint did not answer.")
    now = runs.run_now(db, t)
    assert (now["status"], now["ended"], now["words"]) == (
        "ended", "error", "The model's endpoint did not answer.")
    _run(db, status="waiting", result="Waiting for your yes on bash")
    assert runs.run_now(db, t)["status"] == "asking"
    _run(db, status="queued")
    assert runs.run_now(db, t)["status"] == "queued"
    _run(db, status="running")
    going = runs.run_now(db, t)
    assert going["status"] == "going" and going["run_task_id"] == "run-1"
    assert runs.run_now(db, SimpleNamespace(hire_id=None))["status"] == "none"
    # Put off for room: no run row, and the scheduled task says why.
    other = _goal(db, "Another", n=2)
    st = db.query(ScheduledTask).filter(ScheduledTask.id == "run-2").first()
    st.deferred_until, st.defer_reason = utcnow_naive(), "Two agents are already running."
    db.commit()
    assert runs.run_now(db, other) == {"status": "deferred", "run_id": None, "run_task_id": "run-2",
                                       "words": "Two agents are already running."}


def test_a_goal_whose_run_is_over_and_reported_nothing_asks_with_the_reason(db):
    t = _goal(db)
    _run(db, status="error", error="It ran past its 20 minutes.")
    posted = []
    out = runs.settle(db, "run-1", post=lambda o, line, meta: posted.append((line, meta)))
    db.refresh(t)
    assert out["again"] is None
    assert t.state == "needs_you"
    assert t.question == "The lead's run stopped: It ran past its 20 minutes. Run it again?"
    assert posted == [(f"“{t.title}” needs you: the lead's run stopped. It ran past its 20 minutes.",
                       {"apollo_task": t.id, "kind": "run_failed"})]


@pytest.mark.parametrize("rows, why", [
    ((), "It never started."),
    ((("success", {}),), "It ended without a report."),
    ((("skipped", {"result": "Agents are paused by your admin."}),), "Agents are paused by your admin."),
    ((("aborted", {}),), "It stopped before it said why."),
])
def test_every_way_a_run_can_end_without_a_report_is_said(db, rows, why):
    t = _goal(db)
    for status, more in rows:
        _run(db, status=status, **more)
    runs.settle(db, "run-1")
    db.refresh(t)
    assert t.state == "needs_you" and t.question == f"The lead's run stopped: {why} Run it again?"


def test_a_goal_whose_last_run_reported_is_owed_its_next_one_and_is_asked_again(db):
    """Working, and its last run is over. If that run's report was taken, the
    goal was moved to Working since: its next run is on its way, and it is
    asked again rather than sent back to the person. Only while the caller
    is patient, and never for a run that ended without its report taken."""
    t = _goal(db)
    r = _run(db, status="success")
    P.took(db, t, r.id)
    db.commit()
    out = runs.settle(db, "run-1")
    db.refresh(t)
    assert out["again"] == runs.START_OWED_AGAIN and t.state == "working" and t.question is None
    # Its next run in line: nothing more to ask.
    q = _run(db, status="queued")
    assert runs.settle(db, "run-1")["again"] is None
    db.delete(q)
    db.commit()
    # The wait over (or the start known to be refused): it asks, and says which.
    out = runs.settle(db, "run-1", patient=False)
    db.refresh(t)
    assert out["again"] is None and t.state == "needs_you"
    assert t.question == "The lead's run stopped: Its next run never started. Run it again?"


def test_a_run_that_died_after_the_one_that_reported_is_said_at_once(db):
    from datetime import timedelta
    from core.database import utcnow_naive
    t = _goal(db)
    first = _run(db, status="success")
    first.started_at = utcnow_naive() - timedelta(minutes=5)
    P.took(db, t, first.id)
    _run(db, status="error", error="It ran past its 20 minutes.")
    assert runs.settle(db, "run-1")["again"] is None
    db.refresh(t)
    assert t.question == "The lead's run stopped: It ran past its 20 minutes. Run it again?"


def test_a_start_refused_while_the_run_was_parked_does_not_hide_the_run_that_reported(db):
    """The last run was taken to be the one that started last. A run that
    parks on a card keeps its start time when it is resumed, so a start that
    was refused while it was parked (a `skipped` row) sorted after it: the
    run that reported was not the last one, the goal was not owed its next
    run, and it went back to the person with the skipped row's words while
    that next run started anyway. The last run is the one that ended last."""
    from datetime import timedelta
    from core.database import TaskRun, utcnow_naive
    t = _goal(db)
    now = utcnow_naive()
    x = _run(db, status="success")
    x.started_at, x.finished_at = now - timedelta(minutes=5), now
    s = _run(db, status="skipped", result="Did not start: a run of it is waiting for your yes.")
    s.started_at = s.finished_at = now - timedelta(minutes=2)
    P.took(db, t, x.id)
    db.commit()
    assert runs.run_now(db, t)["run_id"] == x.id, "the run that parked, was resumed and reported"
    out = runs.settle(db, "run-1")
    db.refresh(t)
    assert out["again"] == runs.START_OWED_AGAIN and t.state == "working" and t.question is None
    # A start refused after that run ended is the last word, as before.
    after = now + timedelta(seconds=2)
    db.add(TaskRun(id="r-1-late", task_id="run-1", status="skipped", started_at=after, finished_at=after,
                   result="Agents are paused by your admin."))
    db.commit()
    assert runs.settle(db, "run-1")["again"] is None
    db.refresh(t)
    assert t.question == "The lead's run stopped: Agents are paused by your admin. Run it again?"


def test_a_goal_with_a_run_going_or_waiting_on_a_card_is_left_working_and_says_which(db):
    t = _goal(db)
    r = _run(db, status="running")
    assert runs.settle(db, "run-1")["again"] is None
    db.refresh(t)
    assert t.state == "working" and P.of(db, t.id)["note"] is None
    r.status = "waiting"
    db.commit()
    runs.settle(db, "run-1")
    db.refresh(t)
    assert t.state == "working" and P.of(db, t.id)["note"] == "Waiting for your OK."
    # Starting its run again clears the note.
    P.note(db, t, None)
    assert P.of(db, t.id)["note"] is None


def test_a_run_put_off_for_room_says_so_and_is_started_when_there_is_room(db, monkeypatch):
    from core.database import ScheduledTask, utcnow_naive
    import src.agents.runtime as runtime
    t = _goal(db)
    st = db.query(ScheduledTask).filter(ScheduledTask.id == "run-1").first()
    st.deferred_until, st.defer_reason = utcnow_naive(), "Two agents are already running."
    db.commit()
    monkeypatch.setattr(runtime, "max_concurrent", lambda: 2)
    monkeypatch.setattr(runtime, "agent_runs_running", lambda d, **k: 2)
    out = runs.settle(db, "run-1")
    db.refresh(t)
    assert t.state == "working" and P.of(db, t.id)["note"] == "Two agents are already running."
    assert out == {"start": [], "again": runs.SETTLE_AGAIN_SECONDS}
    monkeypatch.setattr(runtime, "agent_runs_running", lambda d, **k: 1)
    assert runs.settle(db, "run-1")["start"] == ["run-1"], "a slot freed and its run was not started"


def test_settling_touches_nothing_that_is_not_an_apollo_goals_run(db):
    t = _goal(db)
    assert runs.settle(db, "some-other-task") == {"start": [], "again": None}
    db.refresh(t)
    assert t.state == "working"
    T.set_state(t, "done", outcome="Done.")
    db.commit()
    runs.settle(db, "run-1")
    db.refresh(t)
    assert t.state == "done"


def test_the_scheduler_is_given_every_working_goal_to_ask_about_when_it_starts(db):
    a = _goal(db)
    b = _goal(db, "Second", n=2)
    c = _goal(db, "Third", n=3)
    T.set_state(c, "done", outcome="x")
    db.commit()
    assert runs.working_run_tasks(db) == ["run-1", "run-2"]
    assert a.state == b.state == "working"


# ── a report landing ───────────────────────────────────────────────────────

def test_a_report_counts_the_run_and_clears_what_the_person_said(db, monkeypatch):
    monkeypatch.setattr("src.agents.hires.hire_for_task",
                        lambda d, task_id: SimpleNamespace(id="hire-1", owner=ADA)
                        if task_id == "run-1" else None)
    t = _goal(db)
    P.say(db, t, "I answered: The Mill", asked="Which one?")
    P.note(db, t, "Waiting for your OK.")
    db.commit()
    assert P.said(db, t) == "I answered: The Mill" and P.asked(db, t) == "Which one?"
    assert P.unheard(db, t), "no run has been handed it yet"
    P.heard(db, t)           # the run that now reports was handed it when it was planned
    assert not P.unheard(db, t)
    runs.report_landed(db, SimpleNamespace(id="run-1", session_id=None), "r-1",
                       "## Report\n- Held The Mill.", endpoint_url=LOCAL)
    db.refresh(t)
    assert t.state == "done" and t.outcome == "Held The Mill."
    assert P.said(db, t) == "" and P.of(db, t.id)["runs"] == 1 and P.of(db, t.id)["note"] is None
    assert P.asked(db, t) == "" and not P.unheard(db, t)
    assert P.landed_run(db, t) == "r-1", "the run whose report was taken is kept"


def test_stopping_a_goal_marks_it_and_every_open_task_under_it(db):
    goal = _goal(db)
    child = _goal(db, "Install Docker", parent=goal, n=2)
    done = _goal(db, "Refresh apt", parent=goal, n=3)
    T.set_state(done, "done", outcome="Refreshed.")
    db.commit()
    out = runs.stopped(db, ADA, goal.id)
    assert out["runs"] == ["run-1", "run-2"]
    assert goal.state == child.state == "needs_you" and goal.question == runs.STOPPED
    assert done.state == "done"


def test_only_pantheons_own_notice_counts_as_a_model_that_gave_nothing():
    """`runs.model_gave_nothing`: what stands where an answer would when the
    model gave none is not a report, and any word of the model's is."""
    import inspect
    import src.agent_loop as loop
    import src.task_scheduler as scheduler
    from src.apollo.runs import EMPTY_ANSWERS, model_gave_nothing

    assert model_gave_nothing("") == "Its model answered nothing."
    assert model_gave_nothing(None) == "Its model answered nothing."
    for notice in EMPTY_ANSWERS:
        assert model_gave_nothing(f"  {notice}\n") == "Its model answered nothing."
    assert model_gave_nothing("\n\n*[Stream error: HTTP 400: the context is too long.]*") == (
        "Its model stopped with an error: HTTP 400: the context is too long.")
    assert model_gave_nothing("Half a report.\n\n*[Stream error: reset]*") is None
    assert model_gave_nothing("## Report\n- Finished.") is None
    assert model_gave_nothing("[bash] Docker version 29.1.3") is None

    # The loop and the scheduler still write them this way. If one changes its
    # words, `EMPTY_ANSWERS` and the pattern beside it change with it.
    assert loop._empty_response_fallback("", "", [])[0] == EMPTY_ANSWERS[0]
    for reason, said in (("content_filter", "Its model declined to answer this."),
                         ("length", "Its model used its whole reply length on reasoning")):
        notice = loop._empty_response_fallback("", "", [], reason)[0]
        assert model_gave_nothing(notice).startswith(said)
        assert model_gave_nothing(f"Half a report.\n\n{notice}") is None
    assert '"*[Stream error: " + str(err_msg) + "]*"' in inspect.getsource(loop)
    assert f'return full_text or "{EMPTY_ANSWERS[1]}"' in inspect.getsource(scheduler.TaskScheduler)
