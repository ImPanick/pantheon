# SPDX-License-Identifier: AGPL-3.0-or-later
"""A task's schedule changed while it runs is the one it keeps.

A run works out the task's next time as it ends. It read the schedule when it
started, so a person who moved a task from 08:00 to 20:00 while it ran found
it at 08:00 the next day once more; and one who made a one-off of it, or
gave it another date, had that undone.
"""
from datetime import timedelta

import pytest

from core.database import ScheduledTask
from src import task_scheduler as ts
from tests.test_a_stopped_task_starts_again_as_one_run import (  # noqa: F401
    _scheduler, _seed, _until, db,
)


async def _run_once(factory, during, outcome=None):
    started = []

    async def body(nth):
        with factory() as s:
            during(s.get(ScheduledTask, "t"))
            s.commit()
        if outcome:
            raise outcome
    s = _scheduler(started, body)
    assert await s.run_task_now("t", force=True) is True
    await _until(lambda: started and not s._task_handles, "the run ends")
    with factory() as q:
        row = q.get(ScheduledTask, "t")
        q.expunge(row)
        return row


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [None, RuntimeError("the model is away")])
async def test_the_next_time_is_the_new_schedules(db, outcome):  # noqa: F811
    _seed(db, trigger_type="schedule", schedule="daily", scheduled_time="08:00",
          next_run=ts._utcnow() - timedelta(seconds=1))

    def move(task):
        task.scheduled_time = "20:00"
        task.next_run = ts.compute_next_run("daily", "20:00")
    row = await _run_once(db, move, outcome)
    assert row.scheduled_time == "20:00"
    assert row.next_run.strftime("%H:%M") == "20:00"


@pytest.mark.asyncio
async def test_a_one_off_given_a_new_date_while_it_runs_is_not_done(db):  # noqa: F811
    _seed(db, trigger_type="schedule", schedule="once", scheduled_date=ts._utcnow(),
          next_run=ts._utcnow() - timedelta(seconds=1))
    later = ts._utcnow() + timedelta(days=2)

    def move(task):
        task.scheduled_date = task.next_run = later
    row = await _run_once(db, move)
    assert (row.status, row.next_run) == ("active", later)
