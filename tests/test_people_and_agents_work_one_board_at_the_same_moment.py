# SPDX-License-Identifier: AGPL-3.0-or-later
"""Several people and agents change one board at the same moment, and every
change lands.

A board numbers its cards and its events, one after the other. Two changes
that come together each get a number of their own: neither is refused, and a
watcher that asks for what came after its last number misses nothing.

A checklist is one field and several lines. Someone who ticks a line on the
list as they last saw it changes that line, and a line another person or the
card's agent ticked meanwhile stays ticked.

Driven: the real routes, over a real SQLite file, from several threads.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from src.boards import service as S
from tests.helpers.signed_in import signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

PEOPLE = ("ada", "bob", "carol", "dave")
ROUNDS = 5


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    import routes.board_routes as BR
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src import web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    monkeypatch.setattr(BR, "SessionLocal", SessionLocal, raising=False)
    signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=PEOPLE[1:])
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    monkeypatch.setattr(BR, "get_current_user", lambda request: request.headers.get("x-user"))
    app = FastAPI()
    router = BR.setup_board_routes()
    router.dependencies.clear()
    for route in router.routes:
        route.dependencies.clear()
        route.dependant.dependencies.clear()
    app.include_router(router)
    db = SessionLocal()
    board = S.create_board(db, S.Actor("ada"), name="Pantheon")
    S.update_board(db, S.Actor("ada"), board.id, {"members": [{"name": n, "role": "editor"} for n in PEOPLE[1:]]})
    card = S.add_card(db, S.Actor("ada"), board.id, title="Renew the cert", column="ready")
    out = SimpleNamespace(client=TestClient(app, raise_server_exceptions=False), db=SessionLocal, board=board.id, card=card.id)
    db.commit()
    db.close()
    yield out
    engine.dispose()


def _all_at_once(w, make):
    """`make(who, n)` for each person at the same moment, `ROUNDS` times."""
    gate = threading.Barrier(len(PEOPLE))

    def person(who):
        said = []
        for n in range(ROUNDS):
            gate.wait(30)
            path, body = make(who, n)
            said.append(w.client.post(path, headers={"x-user": who}, json=body).status_code)
        return said
    with ThreadPoolExecutor(len(PEOPLE)) as pool:
        return [code for said in pool.map(person, PEOPLE) for code in said]


def test_cards_filed_together_are_all_filed(world):
    codes = _all_at_once(world, lambda who, n: (f"/api/boards/{world.board}/cards", {"title": f"{who} {n}"}))
    assert set(codes) == {200}, codes
    from core.database import Card
    db = world.db()
    numbers = sorted(c.number for c in db.query(Card).filter(Card.board_id == world.board))
    db.close()
    assert numbers == list(range(1, len(PEOPLE) * ROUNDS + 2))


def test_comments_made_together_are_all_kept_and_all_on_the_feed(world):
    db = world.db()
    before = S.events_since(db, S.Actor("ada"), world.board)["seq"]
    db.close()
    codes = _all_at_once(world, lambda who, n: (f"/api/boards/cards/{world.card}/comments", {"body": f"{who} {n}"}))
    assert set(codes) == {200}, codes
    db = world.db()
    feed = S.events_since(db, S.Actor("ada"), world.board, before)
    db.close()
    assert [e["seq"] for e in feed["events"]] == list(range(before + 1, before + len(PEOPLE) * ROUNDS + 1))
    assert feed["seq"] == before + len(PEOPLE) * ROUNDS


def test_a_card_handed_on_twice_at_once_becomes_one_goal(world, monkeypatch):
    from core.database import ApolloTask
    from src.apollo import runs
    monkeypatch.setattr(runs, "prepare", lambda *a, **k: (None, "no model here"))
    codes = _all_at_once(world, lambda who, n: (f"/api/boards/cards/{world.card}/delegate", {"start": False}))
    assert sorted(set(codes)) == [200, 409] and codes.count(200) == 1, codes
    db = world.db()
    assert db.query(ApolloTask).count() == 1
    db.close()


def test_a_columns_limit_holds_for_cards_that_come_together(world):
    db = world.db()
    ada = S.Actor("ada")
    S.update_column(db, ada, world.board, "in_progress", {"wip_limit": 3})
    ids = iter([S.add_card(db, ada, world.board, title=f"Card {n}").id for n in range(len(PEOPLE) * ROUNDS)])
    db.commit()
    db.close()
    lock = threading.Lock()

    def one(who, n):
        with lock:
            return f"/api/boards/cards/{next(ids)}/move", {"column": "in_progress"}
    codes = _all_at_once(world, one)
    assert codes.count(200) == 3 and set(codes) == {200, 409}, codes


def _ticks(w):
    card = w.client.get(f"/api/boards/cards/{w.card}", headers={"x-user": "ada"}).json()
    return {a["text"]: a["done"] for a in card["acceptance"]}


def test_a_line_ticked_by_someone_else_stays_ticked(world):
    seen = [{"text": t, "done": False} for t in ("Builds", "Signs in", "Is written down")]

    def save(who, **fields):
        got = world.client.patch(f"/api/boards/cards/{world.card}", headers={"x-user": who}, json=fields)
        assert got.status_code == 200, got.text
    save("ada", acceptance=seen)

    def ticked(*words):
        return [{**a, "done": a["done"] or a["text"] in words} for a in seen]
    save("bob", acceptance=ticked("Builds"), acceptance_was=seen)
    save("carol", acceptance=ticked("Signs in"), acceptance_was=seen)
    assert _ticks(world) == {"Builds": True, "Signs in": True, "Is written down": False}
    save("dave", acceptance=[*seen, {"text": "Is fast", "done": False}], acceptance_was=seen)
    save("ada", acceptance=[a for a in seen if a["text"] != "Is written down"], acceptance_was=seen)
    assert _ticks(world) == {"Builds": True, "Signs in": True, "Is fast": False}
    save("ada", acceptance=[{"text": "Only this", "done": False}])         # a list with nothing said of the last one replaces it
    assert _ticks(world) == {"Only this": False}


def test_the_drawer_says_which_checklist_it_was_editing():
    from pathlib import Path
    view = (Path(__file__).resolve().parents[1] / "static/js/boardsView.js").read_text(encoding="utf-8")
    sends = [line for line in view.splitlines() if "patch({ acceptance:" in line]
    assert sends and all("acceptance_was: items" in line for line in sends)
