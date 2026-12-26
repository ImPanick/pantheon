# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal started twice in one moment gets one lead.

Start pressed twice, or on two devices: each start found no hire on the goal
and made one, so two leads worked on it, each in a run of its own. The one
that finds the goal has been given its lead meanwhile makes nothing and says
so."""
import pytest

from src.apollo.errors import ApolloRefused
from tests.test_a_plain_task_waits_for_your_yes import world  # noqa: F401
from tests.test_pressing_go_on_a_goal_runs_its_lead_on_apollos_model import (  # noqa: F401
    OWNER, _apollo_chat, leads_dir,
)


def test_the_second_start_makes_no_second_lead(world, leads_dir, monkeypatch):  # noqa: F811
    from core.database import AgentHire, AgentHireTask
    from src.agents import hires as H
    from src.apollo import runs as R, tasks as T
    db = world.factory()
    _apollo_chat(db)
    gid = T.create(db, OWNER, title="Plan the garden", started_by="person").id
    db.commit()
    db.close()

    real, first = H.make_hire, []

    def _start():
        session = world.factory()
        try:
            run, _why = R.prepare(session, OWNER, T.get(session, OWNER, gid))
            session.commit()
            return run
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def make_hire(*args, **kwargs):
        if not first:                 # the other start goes through while this one is on its way
            first.append(None)
            first[0] = _start()
        return real(*args, **kwargs)
    monkeypatch.setattr(H, "make_hire", make_hire)
    with pytest.raises(ApolloRefused) as again:
        _start()
    assert again.value.status == 409 and again.value.sentence.endswith(".")

    db = world.factory()
    try:
        [hire] = db.query(AgentHire).all()
        [task] = db.query(AgentHireTask).all()
        assert T.get(db, OWNER, gid).hire_id == hire.id and task.task_id == first[0]
    finally:
        db.close()
