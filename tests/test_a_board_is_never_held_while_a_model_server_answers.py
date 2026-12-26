# SPDX-License-Identifier: AGPL-3.0-or-later
"""A board is never held while a model server answers.

A change to a board holds it until the change is saved, and on SQLite that is
the whole database. QA, a start and the pulse each ask a model server
something first, and one that is down takes seconds to say so. Every question
is asked before the board is taken, then the card is read again."""
import sqlite3

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.boards import goals as G, pulse, qa as Q, service as S
from src.boards.errors import BoardRefused
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.test_a_builders_limits_are_noted_and_qa_goes_to_a_model_that_can_see import (  # noqa: F401
    ADA, SEER, _built, qa_db,
)

BO = S.Actor("bo")
LEAD = {"name": "Bo", "role": "does it", "steps": ["do it"]}


@pytest.fixture
def asked(qa_db, tmp_path, monkeypatch):  # noqa: F811
    """A database on disk, and every question to a model server recorded with
    whether anyone else could save something while it was out."""
    import core.database as D
    path = tmp_path / "x.db"
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False, "timeout": 1})
    D.Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(D, "SessionLocal", make)
    seen = []

    def ask(what, then=None):
        def call(*a, **kw):
            other = sqlite3.connect(path, timeout=0)
            try:
                other.execute("BEGIN IMMEDIATE")
                free = True
            except sqlite3.OperationalError:
                free = False
            finally:
                other.close()
            seen.append((what, free))
            for hook in hooks:
                hook()
            return then(*a, **kw)
        return call
    hooks = []
    monkeypatch.setattr("src.chat_helpers.vision_answer",
                        ask("sees", lambda model, url="": qa_db["sees"].get(model)))
    monkeypatch.setattr("src.model_swap.plan", ask("room", lambda url, model, **kw: {"say": ""}))
    monkeypatch.setattr("src.endpoint_resolver.ensure_listed", ask("listed", lambda ep: []))
    seen_db = make()
    yield {"db": seen_db, "make": make, "seen": seen, "hooks": hooks, "qa": qa_db}
    seen_db.close()
    engine.dispose()


def _held(asked):
    return [what for what, free in asked["seen"] if not free]


def test_handing_qa_on_asks_before_it_takes_the_board(asked):
    db = asked["db"]
    _b, card, _goal = _built(db)
    got = Q.hand(db, ADA, card.id)
    db.commit()
    assert got["model"] == SEER[1] and got["qa_card"] is not None
    assert {"sees", "room"} <= {what for what, _ in asked["seen"]} and _held(asked) == []


def test_the_pulse_asks_before_it_changes_anything(asked):
    db = asked["db"]
    b, card, _goal = _built(db, autopilot="suggest")
    S.add_card(db, ADA, b.id, title="A second thing to do", column="inbox")
    db.commit()
    out = pulse.pass_board(db, b, pick=lambda owner, text: None)
    db.commit()
    assert out["triaged"] and out["checked"] == [card.id] and out["handed"]
    assert {"sees", "room"} <= {what for what, _ in asked["seen"]} and _held(asked) == []


def _unlisted_endpoint(db, monkeypatch):
    """An endpoint that has listed nothing yet, so a start asks it."""
    from core.database import ModelEndpoint
    from src import endpoint_resolver
    db.add(ModelEndpoint(id="e1", name="Local", base_url="http://127.0.0.1:9/v1", is_enabled=True))
    db.commit()

    def problem(url, model, owner=None, then="", db=None, **kw):
        endpoint_resolver.ensure_listed(None)
        return ""
    monkeypatch.setattr(endpoint_resolver, "usable_model_problem", problem)


@pytest.mark.parametrize("how", ["press", "pulse"])
def test_a_start_has_its_model_listed_before_it_takes_the_board(asked, monkeypatch, how):
    db = asked["db"]
    _unlisted_endpoint(db, monkeypatch)
    b = S.create_board(db, ADA, name="Pantheon", key="PAN", autopilot="auto" if how == "pulse" else "off")
    db.commit()
    card = S.add_card(db, ADA, b.id, title="A job", column="ready")
    G.propose(db, ADA, card.id, lead=LEAD, model=SEER[1], endpoint_url=SEER[0])
    db.commit()
    asked["seen"].clear()
    if how == "press":
        got = G.delegate(db, ADA, card.id)
        db.commit()
        assert got["run"]
    else:
        assert pulse.pass_board(db, b, pick=lambda owner, text: None)["started"] == [card.id]
        db.commit()
    assert "listed" in {what for what, _ in asked["seen"]} and _held(asked) == []


async def test_what_the_goals_model_unloads_is_said_as_its_run_starts(asked, monkeypatch):
    from core.database import ApolloTask
    from src.apollo import runs
    from src.task_scheduler import TaskScheduler
    db = asked["db"]
    b = S.create_board(db, ADA, name="Pantheon", key="PAN")
    db.commit()
    card = S.add_card(db, ADA, b.id, title="A job", column="ready")
    db.commit()
    got = G.delegate(db, ADA, card.id, lead=LEAD)
    db.commit()
    goal, run = got["goal"].id, got["run"]
    line = got["goal"].next_step
    assert line == "Bo is on it."
    monkeypatch.setattr(runs, "swap_line", lambda url, model: "gemma unloads first so qwen has room.")
    scheduler = TaskScheduler.__new__(TaskScheduler)
    scheduler._executing = set()

    async def run_task_now(task_id, **kw):
        return True
    scheduler.run_task_now = run_task_now
    assert await scheduler.start_apollo_run(run)
    db.expire_all()
    assert db.get(ApolloTask, goal).next_step == f"{line} gemma unloads first so qwen has room."


def test_a_person_who_may_not_edit_is_told_so_and_no_server_is_asked(asked):
    db = asked["db"]
    _b, card, _goal = _built(db)
    asked["seen"].clear()
    for call in (Q.hand, G.delegate):
        with pytest.raises(BoardRefused) as no:
            call(db, BO, card.id)
        assert no.value.status == 404
    assert asked["seen"] == []


def test_a_card_someone_handed_on_meanwhile_gets_one_tester(asked):
    db = asked["db"]
    _b, card, _goal = _built(db)

    def other():
        asked["hooks"].clear()
        with asked["make"]() as theirs:
            Q.hand(theirs, ADA, card.id)
            theirs.commit()
    asked["hooks"].append(other)
    with pytest.raises(BoardRefused) as no:
        Q.hand(db, ADA, card.id)
    db.rollback()
    assert no.value.status == 409 and "already testing" in no.value.sentence
