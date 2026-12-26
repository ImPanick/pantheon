# SPDX-License-Identifier: AGPL-3.0-or-later
"""A task set to run on every second event counts two that arrive together.

Events are counted off the event loop, so two can be counted at the same
moment. Each moves the count by one, whatever the other does in between.
"""
import sys
import threading

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb  # noqa: E402
from src import event_bus  # noqa: E402


@pytest.fixture()
def engine(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "core.database", cdb)
    engine = create_engine(f"sqlite:///{tmp_path / 'e.db'}", poolclass=NullPool,
                           connect_args={"check_same_thread": False})
    cdb.Base.metadata.create_all(engine)
    monkeypatch.setattr(cdb, "SessionLocal",
                        sessionmaker(bind=engine, autoflush=False, autocommit=False))
    with cdb.SessionLocal() as db:
        db.add(cdb.ScheduledTask(id="t", owner="alice", name="Every second", prompt="p",
                                 task_type="llm", trigger_type="event", status="active",
                                 trigger_event="document_created", trigger_count=2))
        db.commit()
    return engine


def _count(n):
    trigger = event_bus.build_trigger(event_bus.TRIGGER_SOURCE_EVENT, "document_created",
                                      {"document_id": f"d{n}", "title": f"Doc {n}"})
    return event_bus._count_event("document_created", "alice", trigger, None)


def test_the_second_of_two_events_counted_at_once_runs_the_task(engine):
    answers = {}
    main = threading.get_ident()

    @event.listens_for(engine, "before_cursor_execute")
    def _another_lands_first(conn, cursor, statement, *_):
        if (threading.get_ident() == main and statement.startswith("UPDATE scheduled_tasks")
                and "second" not in answers):
            answers["second"] = None
            other = threading.Thread(target=lambda: answers.__setitem__("second", _count(2)))
            other.start()
            other.join(10)

    answers["first"] = _count(1)
    due = (answers["first"] or []) + (answers["second"] or [])
    assert [t[0] for t in due] == ["t"], answers
    with cdb.SessionLocal() as db:
        task = db.get(cdb.ScheduledTask, "t")
        assert task.trigger_counter == 0 and task.next_run is not None
        assert len(event_bus.pending_triggers_of(task.pending_trigger)) == 1


def test_one_event_after_another_is_counted_as_before(engine):
    assert _count(1) == []
    assert [t[0] for t in _count(2)] == ["t"]
    assert _count(3) == []
