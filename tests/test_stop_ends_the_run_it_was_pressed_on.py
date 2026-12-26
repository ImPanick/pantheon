# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stop ends the run it was pressed on, all of it, and nothing else.

A task's claim (`TaskScheduler._executing`) is what keeps one task from running
twice at once. These hold what a Stop does to it and to the runs around it:

  * a stopped run that is still winding down leaves the claim its successor took;
  * a due run held back a few seconds before it starts can be stopped too, and
    the occurrence is passed over rather than started later;
  * a forced run beside another leaves the first one within reach of Stop;
  * stopping one workflow run by name ends that run and not a newer one.

The real scheduler and the real routes over a real SQLite file; only the
executors are stand-ins.
"""

import asyncio
from datetime import timedelta

import pytest

from core.database import ScheduledTask, TaskRun
from src.interactive_gate import STARTED_BY_PERSON
from src.task_scheduler import _utcnow
from tests.helpers.walker_harness import (
    app_for, arrow, client_for, make_db, node, recording_scheduler, row, runs_of, seed_workflow,
)

pytestmark = pytest.mark.asyncio
ALICE = {"x-test-user": "alice"}
WAITS = ([node("w", "Wait an hour", "wait", mode="for", minutes=60),
          node("x", "Then", "action", action="tidy_sessions")], [arrow("w", "x")])


@pytest.fixture()
def factory(monkeypatch, tmp_path):
    return make_db(monkeypatch, tmp_path / "stop.db")


def _seed_task(factory, **kw):
    db = factory()
    try:
        db.add(ScheduledTask(id="t", owner="alice", name="Digest", prompt="Write it.",
                             task_type="llm", status="active", **{
                                 "trigger_type": "schedule", "schedule": "daily",
                                 "scheduled_time": "08:00", **kw}))
        db.commit()
    finally:
        db.close()


async def _until(check, what, seconds=5.0):
    for _ in range(int(seconds / 0.01)):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"never happened: {what}")


def _scheduler():
    """A scheduler whose model runs go on until stopped, and take a moment to
    wind down once they are. `s.live` is the runs going right now."""
    s = recording_scheduler()
    s.live = set()
    s.ended = []
    s.most = 0

    async def llm(task, db, run_id=None):
        s.live.add(run_id)
        s.most = max(s.most, len(s.live))
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)
            raise
        finally:
            s.live.discard(run_id)
            s.ended.append(run_id)
        return "done"
    s._execute_llm_task = llm
    return s


@pytest.fixture()
async def scheduler():
    s = _scheduler()
    yield s
    left = asyncio.all_tasks() - {asyncio.current_task()}
    for job in left:
        job.cancel()
    await asyncio.gather(*left, return_exceptions=True)


async def test_a_stopped_run_winding_down_keeps_its_hands_off_the_next_runs_claim(factory, scheduler):
    s = scheduler
    _seed_task(factory)
    assert await s.run_task_now("t", started_by=STARTED_BY_PERSON, run_id="one") is True
    await _until(lambda: "one" in s.live, "the first run is going")
    assert await s.stop_task("t") is True

    # Stop lets the task go at once, so it can be started again straight away.
    assert await s.run_task_now("t", started_by=STARTED_BY_PERSON, run_id="two") is True
    await _until(lambda: "one" in s.ended, "the first run has wound down")
    await _until(lambda: "two" in s.live, "the second run is going")
    await asyncio.sleep(0.05)

    assert "t" in s._executing, "the first run let go of the second run's claim"
    assert await s.run_task_now("t", started_by=STARTED_BY_PERSON, run_id="three") is False
    assert s.live == {"two"}

    assert await s.stop_task("t") is True
    await _until(lambda: not s.live, "the second run is over")
    await _until(lambda: "t" not in s._executing, "the claim is let go")
    assert [r["status"] for r in runs_of(factory, "t")] == ["aborted", "aborted"]


async def test_a_due_run_held_back_before_it_starts_can_be_stopped(factory, scheduler, monkeypatch):
    import src.task_scheduler as ts
    s = scheduler
    _seed_task(factory, next_run=_utcnow() - timedelta(seconds=5))
    monkeypatch.setattr(ts, "dispatch_hold", lambda task, **kw: 0.3)

    await s._check_due_tasks()
    await asyncio.sleep(0.05)
    assert "t" in s._executing and not s.live
    assert await s.stop_task("t") is True
    await asyncio.sleep(0.5)

    assert not s.live and runs_of(factory, "t") == [], "it ran although it was stopped"
    assert "t" not in s._executing and "t" not in s._task_handles
    # And it is not due again now, or a few minutes from now: the next is tomorrow's.
    assert row(factory, "t").next_run > _utcnow() + timedelta(minutes=20)


async def test_a_due_run_nobody_stops_still_runs_after_its_hold(factory, scheduler, monkeypatch):
    import src.task_scheduler as ts
    from src import interactive_gate
    s = scheduler
    _seed_task(factory, next_run=_utcnow() - timedelta(seconds=5))
    monkeypatch.setattr(ts, "dispatch_hold", lambda task, **kw: 0.05)

    async def _quiet(*a, **k):
        return False
    monkeypatch.setattr(interactive_gate, "wait_for_interactive_quiet", _quiet)
    monkeypatch.setattr(interactive_gate, "has_foreground_activity", lambda *a, **k: False)
    await s._check_due_tasks()
    await _until(lambda: s.live, "it runs")
    assert "t" in s._executing


async def test_stop_reaches_the_first_run_after_a_forced_one_beside_it(factory, scheduler):
    s = scheduler
    _seed_task(factory)
    assert await s.run_task_now("t", started_by=STARTED_BY_PERSON, run_id="first") is True
    await _until(lambda: "first" in s.live, "the first run is going")
    assert await s.run_task_now("t", force=True, started_by=STARTED_BY_PERSON, run_id="forced")
    await _until(lambda: "forced" in s.live, "the forced run is going beside it")

    assert await s.stop_task("t") is True
    await _until(lambda: not s.live, "both runs are over")
    await _until(lambda: {r["status"] for r in runs_of(factory, "t")} == {"aborted"},
                 "both rows say so")
    assert not s._live_handles("t") and "t" not in s._executing


async def test_a_forced_run_that_ends_leaves_the_first_within_reach_of_stop(factory, scheduler):
    s = scheduler
    _seed_task(factory)
    await s.run_task_now("t", started_by=STARTED_BY_PERSON, run_id="first")
    await _until(lambda: "first" in s.live, "the first run is going")
    slow = s._execute_llm_task

    async def quick(task, db, run_id=None):
        return "done"
    s._execute_llm_task = quick
    await s.run_task_now("t", force=True, started_by=STARTED_BY_PERSON, run_id="forced")
    await _until(lambda: [r["status"] for r in runs_of(factory, "t") if r["id"] == "forced"]
                 == ["success"], "the forced run ends")
    s._execute_llm_task = slow

    assert await s.stop_task("t") is True
    await _until(lambda: not s.live, "the first run is stopped")


async def test_stopping_a_parked_workflow_run_leaves_the_newer_one_in_line(factory, monkeypatch):
    seed_workflow(factory, *WAITS)
    s = recording_scheduler()
    await s._execute_task("wf")
    [parked] = runs_of(factory, "wf")
    assert parked["status"] == "waiting"
    db = factory()
    try:   # a due time's run, in line until Pantheon is idle
        db.add(TaskRun(id="in-line", task_id="wf", status="queued",
                       started_at=_utcnow() + timedelta(seconds=5), result="Queued"))
        db.commit()
    finally:
        db.close()

    async with client_for(app_for(factory, s, monkeypatch)) as client:
        res = await client.post(f"/api/workflows/w-wf/runs/{parked['id']}/stop", headers=ALICE)
        assert res.status_code == 200, res.text
        by_id = {r["id"]: r["status"] for r in runs_of(factory, "wf")}
        assert by_id == {parked["id"]: "aborted", "in-line": "queued"}

        again = await client.post(f"/api/workflows/w-wf/runs/{parked['id']}/stop", headers=ALICE)
        assert again.status_code == 409


async def test_a_run_stopped_before_it_began_does_not_begin(factory, scheduler):
    """The row is written before the run is spawned, so it can be named, and
    stopped, before the run has taken its first step."""
    s = scheduler
    _seed_task(factory)
    s._new_queued_run("t", run_id="early")
    s._mark_run_aborted("t", "early")
    s._executing.add("t")
    await s._execute_task("t", started_by=STARTED_BY_PERSON, queued_run_id="early")
    assert not s.ended and "t" not in s._executing
    assert [r["status"] for r in runs_of(factory, "t")] == ["aborted"]
