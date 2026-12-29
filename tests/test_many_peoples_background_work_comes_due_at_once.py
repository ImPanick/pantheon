# SPDX-License-Identifier: AGPL-3.0-or-later
"""Everyone's built-in tasks come due in the same second, and Pantheon goes on answering (`B3106`).

The load test found it. Each account is given its own housekeeping, on the same
clock and the same events. A run kept its database connection for as long as
its work took, so once there were more runs than connections, the next question to
the database waited for one on the event loop, and nobody's page answered.

The real scheduler on a real SQLite file, with SQLAlchemy's own pool.
"""
import asyncio
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb  # noqa: E402
import src.builtin_actions as ba  # noqa: E402
from core.database import ScheduledTask, TaskRun  # noqa: E402
from src.task_scheduler import TaskScheduler  # noqa: E402

PEOPLE = 40


@pytest.fixture()
def people(monkeypatch, tmp_path):
    monkeypatch.setenv("BACKGROUND_TASK_FOREGROUND_GATE", "0")
    engine = create_engine(f"sqlite:///{tmp_path / 'many.db'}", connect_args={"check_same_thread": False}, pool_timeout=2)
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    with factory() as db:
        for n in range(PEOPLE):
            db.add(ScheduledTask(id=f"t{n}", owner=f"p{n}", name=f"Tidy {n}", task_type="action", action="tidy_sessions",
                                 trigger_type="webhook", status="active", output_target="session"))
        db.commit()
    yield engine, factory
    engine.dispose()


def test_the_loop_is_free_while_everyones_housekeeping_runs(people, monkeypatch):
    engine, factory = people
    held = []

    async def tidy(owner, **kw):
        await asyncio.sleep(0.5)            # work that waits for something else
        held.append(engine.pool.checkedout())
        with factory() as db:               # and then writes what it found
            assert db.query(ScheduledTask).filter(ScheduledTask.owner == owner).count() == 1
        return f"tidied for {owner}", True
    monkeypatch.setitem(ba.BUILTIN_ACTIONS, "tidy_sessions", tidy)

    async def go():
        scheduler = TaskScheduler(session_manager=None)
        late = [0.0]

        async def somebody():
            while True:
                t0 = time.monotonic()
                await asyncio.sleep(0.05)
                late.append(time.monotonic() - t0 - 0.05)
        page = asyncio.create_task(somebody())
        await asyncio.gather(*(scheduler._execute_task(f"t{n}") for n in range(PEOPLE)))
        page.cancel()
        return max(late)
    late = asyncio.run(go())
    with factory() as db:
        ran = {r.task_id: (r.status, r.result) for r in db.query(TaskRun).all()}
    assert ran == {f"t{n}": ("success", f"tidied for p{n}") for n in range(PEOPLE)}
    assert late < 1.5, f"somebody's page waited {late:.1f} s"
    assert max(held) <= 2, "a run at work keeps no connection"
