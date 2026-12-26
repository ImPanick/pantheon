# SPDX-License-Identifier: AGPL-3.0-or-later
"""A task runs once at a time, also when it is stopped and started again.

Stop lets the task's claim go at once, while the run it cancelled is still
winding down. Started again in that time, the task belongs to the new run: the
first one's end leaves its claim alone, so a third start is still told "already
running". And a Stop that lands while a due task's start is held (its few
seconds of spread) means that start does not happen, nor a second one at the
next tick.

The real `TaskScheduler` on a SQLite file; only the model is absent.
"""
import asyncio
import sys
from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb  # noqa: E402
import src.interactive_gate as ig  # noqa: E402
import src.task_scheduler as ts  # noqa: E402
from core.database import ScheduledTask, TaskRun  # noqa: E402
from src.interactive_gate import STARTED_BY_PERSON  # noqa: E402


@pytest.fixture()
def db(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "core.database", cdb)
    monkeypatch.setattr(ig, "has_foreground_activity", lambda: False)
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}", poolclass=NullPool,
                           connect_args={"check_same_thread": False})
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    return factory


def _seed(factory, **kw):
    fields = dict(id="t", owner="alice", name="Digest", prompt="p", task_type="llm",
                  trigger_type="webhook", status="active", output_target="session")
    fields.update(kw)
    with factory() as s:
        s.add(ScheduledTask(**fields))
        s.commit()


def _scheduler(started, body):
    s = ts.TaskScheduler(None)

    async def _llm(task, db, run_id=None):
        started.append(run_id)
        await body(len(started))
        return "done"

    async def _deliver(*a, **k):
        return None

    s._execute_llm_task = _llm
    s._deliver_task_result = _deliver
    s._log_to_assistant = lambda *a, **k: None
    return s


async def _until(predicate, what):
    for _ in range(3000):
        if predicate():
            return
        await asyncio.sleep(0.001)
    raise AssertionError(f"never happened: {what}")


@pytest.mark.asyncio
async def test_a_stopped_run_winding_down_leaves_the_next_runs_claim_alone(db):
    _seed(db)
    started, wound_down, finish = [], asyncio.Event(), asyncio.Event()

    async def body(nth):
        if nth > 1:
            await finish.wait()
            return
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await wound_down.wait()        # saving what it had, closing a tool
            raise

    s = _scheduler(started, body)
    assert await s.run_task_now("t", started_by=STARTED_BY_PERSON, force=False) is True
    await _until(lambda: len(started) == 1, "the first run")
    assert await s.stop_task("t") is True
    s._run_semaphore = asyncio.Semaphore(4)         # the slot is not the subject
    assert await s.run_task_now("t", started_by=STARTED_BY_PERSON) is True
    await _until(lambda: len(started) == 2, "the second run")
    first_done = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()
                  and t is not s._task_handles.get("t") and "_execute_task" in repr(t)]
    wound_down.set()
    await asyncio.wait(first_done, timeout=5)

    assert "t" in s._executing, "the first run's end let the second's claim go"
    assert await s.run_task_now("t", started_by=STARTED_BY_PERSON) is False
    finish.set()
    await _until(lambda: "t" not in s._executing, "the second run lets its own claim go")
    assert len(started) == 2


@pytest.mark.asyncio
async def test_a_stop_while_a_due_start_is_held_means_it_does_not_start(db, monkeypatch):
    due = ts._utcnow() - timedelta(seconds=1)
    _seed(db, trigger_type="schedule", schedule="daily", scheduled_time="08:00", next_run=due)
    monkeypatch.setattr(ts, "dispatch_hold", lambda *a, **k: 0.05)
    started = []

    async def body(nth):
        return None

    s = _scheduler(started, body)
    await s._check_due_tasks()
    await asyncio.sleep(0)                          # the hold has begun
    assert await s.stop_task("t") is True
    await asyncio.sleep(0.01)
    await s._check_due_tasks()                      # the next tick
    await asyncio.sleep(0.15)
    assert started == []
    assert "t" not in s._executing and "t" not in s._task_handles
    with db() as q:
        assert q.query(ScheduledTask).one().next_run > ts._utcnow()
        assert q.query(TaskRun).count() == 0
