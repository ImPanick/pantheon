# SPDX-License-Identifier: AGPL-3.0-or-later
"""With more than one copy of Pantheon, one leads, and only while it may.

A copy that was suspended, or cut off from the database, for longer than its
lease may have been replaced meanwhile. Until its next renewal says otherwise
it starts no scheduled task: the copy that took over is running them. And a
hand-over whose last note (when it changed hands) could not be written is
still a hand-over: the new leader does the work and keeps renewing.
"""
import asyncio
import sys
import time
from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb  # noqa: E402
from src import leader  # noqa: E402


@pytest.fixture
def two_copies(tmp_path, monkeypatch):
    """A shared database, as each copy's `leader` module sees it."""
    monkeypatch.setitem(sys.modules, "core.database", cdb)
    engine = create_engine(f"sqlite:///{tmp_path / 'shared.db'}", poolclass=NullPool,
                           connect_args={"check_same_thread": False})
    cdb.Base.metadata.create_all(engine)
    monkeypatch.setattr(cdb, "SessionLocal",
                        sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(leader, "alone", lambda: False)
    monkeypatch.setattr(leader, "RENEW_EVERY", 0.02)
    monkeypatch.setattr(leader, "_state", {"leader": False})
    monkeypatch.setattr(leader, "_renewer", None)
    monkeypatch.setattr(leader, "_became_leader", None)
    yield cdb.SessionLocal
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("clock", ["time", "monotonic"])
async def test_a_copy_past_its_lease_starts_no_task_before_it_has_renewed(
        two_copies, monkeypatch, clock):
    from src.task_scheduler import TaskScheduler, _utcnow
    with two_copies() as db:
        db.add(cdb.ScheduledTask(id="t", owner="alice", name="Digest", prompt="p", task_type="llm",
                                 trigger_type="schedule", schedule="daily", scheduled_time="08:00",
                                 status="active", next_run=_utcnow() - timedelta(seconds=5)))
        db.commit()
    s = TaskScheduler(None)
    started = []

    async def _dispatch(task_id, hold):
        started.append(task_id)
    s._dispatch_after = _dispatch

    monkeypatch.setattr(leader, "RENEW_EVERY", 3600)     # one renewal, then none
    duty = asyncio.create_task(leader.run_as_leader(lambda: asyncio.sleep(0)))
    await asyncio.wait_for(duty, 5)
    assert leader.is_leader()

    real = getattr(time, clock)                          # the machine was suspended for a minute
    monkeypatch.setattr(time, clock, lambda: real() + 60)
    assert not leader.is_leader()
    await s._check_due_tasks()
    await asyncio.sleep(0)
    assert started == [], "it ran a task the copy that took over is running"

    monkeypatch.setattr(time, clock, real)
    await s._check_due_tasks()
    await asyncio.sleep(0)
    assert started == ["t"]
    await leader.stop()


@pytest.mark.asyncio
async def test_a_hand_over_whose_note_fails_is_still_a_hand_over(two_copies, monkeypatch):
    def _away(*_a):
        raise OSError("the database went away for a moment")
    monkeypatch.setattr(leader, "_mark_taken", _away)
    ran = []

    async def duty():
        ran.append(True)
    waiting = asyncio.create_task(leader.run_as_leader(duty))
    await asyncio.wait({waiting}, timeout=2)
    assert ran == [True], "it holds the lease and never does the work"
    assert not leader._renewer.done(), "it stopped renewing, so another copy leads beside it"
    await leader.stop()
