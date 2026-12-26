# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal's budget counts every token its team spent, also when two of them
end at the same moment. Each is counted in a thread of its own, onto what the
goal says at the write, not onto what that thread had read."""
import threading

import pytest
from sqlalchemy import event

from src.apollo import runs, tasks as T
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)

PAID = "https://api.openai.com/v1"


@pytest.fixture
def goal_id(apollo_db):  # noqa: F811
    db = apollo_db()
    goal = T.create(db, "ada", title="Redesign the dashboard", brief="Make it modern", kind="design")
    goal.hire_id = "hire-1"
    db.commit()
    gid = goal.id
    db.close()
    return gid


def test_two_stretches_counted_at_once_are_both_charged(apollo_db, goal_id, monkeypatch):  # noqa: F811
    from core.database import ApolloProgress, ApolloTask
    monkeypatch.setattr(runs, "apollo_task_for_hire", lambda db, hire: db.get(ApolloTask, goal_id))
    runs.note_tokens("hire-1", 1, 1, PAID)              # its counters are made
    main, other = threading.get_ident(), []
    s = apollo_db()
    engine = s.get_bind()
    s.close()

    @event.listens_for(engine, "before_cursor_execute")
    def _a_teammate_ends_first(conn, cursor, statement, *_):
        if statement.startswith("UPDATE apollo_") and threading.get_ident() == main and not other:
            other.append(threading.Thread(
                target=runs.note_tokens, args=("hire-1", 100, 100, PAID)))
            other[0].start()
            other[0].join(10)
    try:
        runs.note_tokens("hire-1", 1000, 1000, PAID)
    finally:
        event.remove(engine, "before_cursor_execute", _a_teammate_ends_first)

    assert other
    db = apollo_db()
    try:
        assert db.get(ApolloTask, goal_id).spent_tokens == 2202
        kept = db.query(ApolloProgress).filter(ApolloProgress.task_id == goal_id).one()
        assert (kept.tokens_in, kept.tokens_out) == (1101, 1101)
    finally:
        db.close()
