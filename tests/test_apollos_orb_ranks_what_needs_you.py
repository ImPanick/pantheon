# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the orb's attention tour walks the person through (`src/apollo/attention.py`).

The owner, 2026-12-11: asked "What's demanding my attention the most right
now", the orb shows where to look, a stop at a time, with a very quick summary
of each, and never a label in front of it ("do not say 'BLUF: {message}'").

Driven over a temp database and through the real router behind the real
sign-in stamp: the stops are ranked most pressing first (a run parked on the
person's OK, then a question that guards something that can't be undone, ...
an open loop last), each carries a plain sentence of what it is and one of what
to expect, each anchors to the row the pane or the deck draws, a tour stops at
five and counts the rest, a source that fails leaves the rest standing, and one
person never sees another's.
"""
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.apollo import attention as A, knows, notebook, spaces as S, tasks as T
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN, MEMBER, as_person, signed_in

NO_FIT = lambda owner, text: None  # noqa: E731
LABEL = re.compile(r"^\s*[A-Z][A-Za-z;/ ]{0,24}:\s")


@pytest.fixture
def db(apollo_db, tmp_path, monkeypatch):
    from src.memory import MemoryManager
    (tmp_path / "brain").mkdir()
    monkeypatch.setattr(knows, "_manager", MemoryManager(str(tmp_path / "brain")))
    monkeypatch.setattr(knows, "_sealed", {})
    monkeypatch.setattr("src.apollo.goal_lead.write", lambda *a, **k: None)
    d = apollo_db()
    yield d
    d.close()


def _ask(db, owner, title, question, ask=None, space_id=None):
    t = T.create(db, owner, title=title, pick=NO_FIT, space_id=space_id)
    T.set_state(t, "needs_you", question=question, ask=ask)
    db.commit()
    return t


def _offer(db, owner, kind="the repo", tool="git_push"):
    import uuid

    from core.database import ApolloTrust
    r = ApolloTrust(id=str(uuid.uuid4()), owner=owner, kind=kind, tool=tool, state="offered",
                    streak=5, allowed=5, denied=0)
    db.add(r)
    db.commit()
    return r


def _approval(monkeypatch, *rows):
    from src.apollo import chat
    monkeypatch.setattr(chat, "waiting_approvals", lambda db, owner, space="all": list(rows))


def _plain(stop):
    for words in (stop["what"], stop["expect"]):
        assert words and words == " ".join(words.split()), words
        assert not LABEL.match(words), f"a label leads it: {words!r}"
        for bad in ("BLUF", "TL;DR", "Summary", "TLDR"):
            assert bad not in words, words
        assert len(stop["what"]) <= A.WHAT_MAX


def test_the_most_pressing_comes_first_and_each_says_what_it_is_and_what_to_expect(db, monkeypatch):
    from src.boards import service as BS
    owner = "ada"
    info = _ask(db, owner, "Pick a hosting plan", "Which region should it run in?", ask="needs_info")
    risky = _ask(db, owner, "Clean the old branches", "Delete the 70 merged branches?", ask="destructive")
    loop = notebook.add(db, owner, "Ask Sam about the invoice", kind="open_loop")
    offer = _offer(db, owner)
    board = BS.create_board(db, BS.Actor(owner), name="Pantheon")
    card = BS.add_card(db, BS.Actor(owner), board.id, title="Login fails on Safari", column="ready")
    card.flag = "stuck"
    db.commit()
    _approval(monkeypatch, {"task_id": info.id, "title": "Pick a hosting plan", "approval_id": "ap1",
                            "tool": "bash", "lead": "the scout", "question": "run it?"})

    out = A.tour(db, owner, S.ALL)

    kinds = [s["kind"] for s in out["stops"]]
    assert kinds == ["approval", "ask", "ask", "board", "offer"]
    assert out["total"] == 6 and out["more"] == 1
    first, second, third, fourth, fifth = out["stops"]
    assert first["anchor"] == {"place": "approval", "id": "ap1", "task": info.id}
    assert first["what"] == "The scout is waiting on your OK to run bash for “Pick a hosting plan”."
    assert first["expect"] == "The run is paused until you allow or deny it."
    assert second["anchor"] == {"place": "task", "id": risky.id}
    assert second["what"] == "“Clean the old branches” asks: Delete the 70 merged branches?"
    assert "can't be undone" in second["expect"]
    assert third["anchor"] == {"place": "task", "id": info.id}
    assert fourth["anchor"] == {"place": "board", "id": board.id}
    assert fourth["what"] == "1 card on Pantheon waits on you, 1 stalled."
    assert fifth["anchor"] == {"place": "offer", "id": offer.id}
    for stop in out["stops"]:
        _plain(stop)
    # The open loop is the sixth: counted, not shown.
    assert [s["anchor"] for s in A.gather(db, owner, S.ALL)][-1] == {"place": "loop", "id": loop.id}


def test_a_long_question_is_cut_at_a_word(db):
    owner = "ada"
    _ask(db, owner, "Write the launch post", "Should the post lead with the Android emulation, the CPU-ARC "
         "harness or the Brain retrieval numbers, given that the audience is mostly self-hosters?")
    stop = A.tour(db, owner, S.ALL)["stops"][0]
    assert stop["what"].endswith("…") and len(stop["what"]) <= A.WHAT_MAX
    assert not stop["what"][:-1].endswith(" ")
    _plain(stop)


def test_nothing_waiting_says_so_and_what_apollo_is_doing(db):
    owner = "ada"
    assert A.tour(db, owner, S.ALL)["empty"] == {"what": "Nothing needs you right now.",
                                                 "expect": "The orb turns amber when something does."}
    T.create(db, owner, title="Draft the changelog", pick=NO_FIT)
    db.commit()
    out = A.tour(db, owner, S.ALL)
    assert out["stops"] == [] and out["total"] == 0
    assert out["empty"]["expect"].startswith("Apollo is working on 1 goal, and the orb turns amber")


def test_a_source_that_fails_leaves_the_rest(db, monkeypatch):
    owner = "ada"
    _ask(db, owner, "Pick a hosting plan", "Which region?")
    from src.apollo import chat

    def boom(*a, **k):
        raise RuntimeError("the gate's store is down")
    monkeypatch.setattr(chat, "waiting_approvals", boom)
    assert [s["kind"] for s in A.tour(db, owner, S.ALL)["stops"]] == ["ask"]


def test_a_locked_space_is_a_stop_only_from_outside_it(db):
    owner = "ada"
    vault = S.create(db, owner, "Vault", airgapped=True)
    _ask(db, owner, "Rotate the keys", "Now or after the release?", space_id=vault.id)
    db.commit()
    top = A.tour(db, owner, S.TOP, here=S.TOP)["stops"]
    assert [s["anchor"] for s in top] == [{"place": "locked_space", "id": vault.id}]
    assert top[0]["what"] == "Something in Vault needs you."
    _plain(top[0])
    # Inside the vault, the question itself is the stop.
    inside = A.tour(db, owner, vault.id, here=vault.id)["stops"]
    assert [s["kind"] for s in inside] == ["ask"]


def test_a_board_question_already_in_needs_you_isnt_counted_twice(db):
    from src.boards import service as BS
    owner = "ada"
    goal = _ask(db, owner, "Fix Safari login", "Which Safari versions matter?")
    board = BS.create_board(db, BS.Actor(owner), name="Pantheon")
    card = BS.add_card(db, BS.Actor(owner), board.id, title="Login fails on Safari", column="ready")
    card.goal_id = goal.id
    card.flag = "needs_you"
    db.commit()
    assert [s["kind"] for s in A.tour(db, owner, S.ALL)["stops"]] == ["ask"]


@pytest.fixture
def client_as(apollo_db, tmp_path, monkeypatch):
    from src.memory import MemoryManager
    (tmp_path / "brain").mkdir()
    monkeypatch.setattr(knows, "_manager", MemoryManager(str(tmp_path / "brain")))
    monkeypatch.setattr(knows, "_sealed", {})
    monkeypatch.setattr("src.apollo.goal_lead.write", lambda *a, **k: None)
    manager = signed_in(monkeypatch, tmp_path / "auth")
    import routes.apollo_routes as apollo_routes

    def client(who):
        app = as_person(FastAPI(), who, auth_manager=manager)
        app.include_router(apollo_routes.setup_apollo_routes())
        return TestClient(app)
    return client


def test_the_route_reads_where_the_person_is_and_only_their_own(client_as, apollo_db):
    ada, bob = client_as(ADMIN), client_as(MEMBER)
    sid = ada.post("/api/apollo/spaces", json={"name": "CyberKnox"}).json()["id"]
    from core.database import ApolloSpace
    db = apollo_db()
    owner = db.get(ApolloSpace, sid).owner
    _ask(db, owner, "Ship the scanner", "Which scanner profile?", space_id=sid)
    _ask(db, owner, "Book the venue", "Friday or Saturday?")
    db.close()

    here = ada.get(f"/api/apollo/attention?space={sid}")
    assert here.status_code == 200, here.text
    assert [s["title"] for s in here.json()["stops"]] == ["Ship the scanner"]
    top = ada.get("/api/apollo/attention").json()
    assert [s["title"] for s in top["stops"]] == ["Book the venue"]
    every = ada.get("/api/apollo/attention?reach=all").json()
    assert sorted(s["title"] for s in every["stops"]) == ["Book the venue", "Ship the scanner"]
    theirs = bob.get("/api/apollo/attention?reach=all").json()
    assert theirs["stops"] == [] and theirs["empty"]["what"] == "Nothing needs you right now."
    assert bob.get(f"/api/apollo/attention?space={sid}").status_code == 404


def test_apollo_can_start_the_tour_and_is_told_when_to():
    from src.apollo import frame, orb
    out = orb.show(["show", "attention"])
    assert out["ui_event"] == "orb_show" and out["place"] == "attention" and "target" not in out
    assert orb.show(["show", "tour"])["place"] == "attention"
    assert orb.show_content({"name": "attention"}) == "show attention"
    assert "show attention" in frame.CHARACTER and "don't list it again" in frame.CHARACTER
