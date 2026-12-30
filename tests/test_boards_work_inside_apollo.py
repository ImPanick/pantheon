# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon Boards (`B2465`): the Kanban inside Apollo, and on its own.

The owner's ask, 2026-12-08: "Incorporate this into Apollo directly as a
product inside apollo.. but also give it standalone access/view as well...
Primarily though for/with apollo." These pin the board's rules, which live
on the server and never in a prompt: whose a board is, where an agent's card
lands, how far an agent moves a card, a card bound to an Apollo goal moving
with it, and the routes and the `board` tool that every model reaches.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from src.boards import goals as G
from src.boards import service as S
from src.boards import tool as BT
from src.boards.errors import BoardRefused
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN, MEMBER, as_person, signed_in

ADA = S.Actor(ADMIN)
APOLLO = S.Actor(ADMIN, agent="apollo")
CHAT = S.Actor(ADMIN, agent="chat")


def _no_writer(owner, text):
    return None


@pytest.fixture
def boards_db(apollo_db, monkeypatch):  # noqa: F811
    import routes.board_routes as board_routes
    monkeypatch.setattr(board_routes, "SessionLocal", apollo_db)
    return apollo_db


def _board(db, actor=ADA, **kw):
    b = S.create_board(db, actor, name=kw.pop("name", "Pantheon"), **kw)
    db.commit()
    return b


def _kind(db, card):
    db.refresh(card)
    return S._column_kind(db, card)


# ── the board itself ────────────────────────────────────────────────────────

def test_a_board_has_the_six_columns_and_a_short_key(boards_db):
    db = boards_db()
    b = _board(db)
    assert b.key == "PAN"
    assert [c.kind for c in S.columns_of(db, b)] == list(S.COLUMN_KINDS)
    again = _board(db, name="Pantheon two")
    assert again.key != b.key


def test_a_board_is_its_owners_and_shared_only_with_its_members(boards_db, monkeypatch, tmp_path):
    signed_in(monkeypatch, tmp_path / "auth")  # `B2554`: a member is an account
    db = boards_db()
    b = _board(db)
    bob = S.Actor(MEMBER)
    with pytest.raises(BoardRefused) as e:
        S.view(db, bob, b.id)
    assert e.value.status == 404
    S.update_board(db, ADA, b.id, {"members": [{"name": MEMBER, "role": "viewer"}]})
    db.commit()
    assert S.view(db, bob, b.id)["role"] == "viewer"
    with pytest.raises(BoardRefused) as e:
        S.add_card(db, bob, b.id, title="Sneak a card in")
    assert e.value.status == 403


# ── guardrails for agents ───────────────────────────────────────────────────

def test_a_persons_card_lands_in_backlog_and_an_agents_in_the_inbox(boards_db):
    db = boards_db()
    b = _board(db)
    mine = S.add_card(db, ADA, b.id, title="Fix the login page")
    theirs = S.add_card(db, CHAT, b.id, title="Flaky upload test")
    db.commit()
    assert _kind(db, mine) == "backlog"
    assert _kind(db, theirs) == "inbox"
    assert theirs.created_by == "agent:chat"


def test_an_agents_duplicate_card_is_refused_and_a_persons_is_flagged(boards_db):
    db = boards_db()
    b = _board(db)
    S.add_card(db, ADA, b.id, title="Login fails on Safari")
    db.commit()
    with pytest.raises(BoardRefused):
        S.add_card(db, CHAT, b.id, title="Login fails on Safari")
    again = S.add_card(db, ADA, b.id, title="Login fails on Safari")
    assert getattr(again, "_possible_duplicate", None) is not None


def test_an_agent_moves_only_a_card_it_holds_and_never_to_done(boards_db):
    db = boards_db()
    b = _board(db)
    card = S.add_card(db, ADA, b.id, title="Write the migration", column="ready")
    other = S.add_card(db, ADA, b.id, title="Someone else's", column="ready")
    db.commit()
    with pytest.raises(BoardRefused):
        S.move_card(db, CHAT, card.id, "in_progress")
    S.claim(db, CHAT, card.id)
    S.move_card(db, CHAT, card.id, "in_progress")
    S.move_card(db, CHAT, card.id, "review")
    db.commit()
    assert _kind(db, card) == "review"
    with pytest.raises(BoardRefused):
        S.move_card(db, CHAT, card.id, "done")
    with pytest.raises(BoardRefused):
        S.move_card(db, CHAT, other.id, "in_progress")
    S.move_card(db, ADA, card.id, "done")
    db.commit()
    assert _kind(db, card) == "done"


def test_an_agent_writes_only_its_working_record_on_a_card_it_holds(boards_db):
    db = boards_db()
    b = _board(db)
    card = S.add_card(db, ADA, b.id, title="Ship it", column="ready")
    db.commit()
    S.claim(db, CHAT, card.id)
    S.update_card(db, CHAT, card.id, {"plan": "1. do it", "notes": "started"})
    with pytest.raises(BoardRefused):
        S.update_card(db, CHAT, card.id, {"title": "Ship something else"})


def test_a_wip_limit_holds_on_every_move(boards_db):
    db = boards_db()
    b = _board(db)
    col = S.column_for(db, b, "in_progress")
    S.update_column(db, ADA, b.id, col.id, {"wip_limit": 1})
    one = S.add_card(db, ADA, b.id, title="One", column="ready")
    two = S.add_card(db, ADA, b.id, title="Two", column="ready")
    db.commit()
    S.move_card(db, ADA, one.id, "in_progress")
    db.commit()
    with pytest.raises(BoardRefused):
        S.move_card(db, ADA, two.id, "in_progress")


def test_apollo_sorts_an_inbox_card_but_works_none(boards_db):
    db = boards_db()
    b = _board(db)
    card = S.add_card(db, CHAT, b.id, title="Broken export")
    db.commit()
    S.update_card(db, APOLLO, card.id, {"labels": ["bug"], "priority": "high", "kind": "bug"})
    S.move_card(db, APOLLO, card.id, "backlog")
    db.commit()
    assert _kind(db, card) == "backlog"
    with pytest.raises(BoardRefused):
        S.update_card(db, APOLLO, card.id, {"title": "Something else"})


# ── a card bound to an Apollo goal ──────────────────────────────────────────

def test_a_delegated_card_follows_its_goal(boards_db):
    from src.apollo import tasks as T
    db = boards_db()
    b = _board(db)
    S.add_card(db, ADA, b.id, title="Renew the cert", acceptance=["cert renewed", "site loads"])
    db.commit()
    got = G.delegate(db, ADA, "PAN-1", start=False, pick=_no_writer)
    db.commit()
    card, goal = got["card"], got["goal"]
    assert goal.title.startswith("PAN-1 ")
    assert "cert renewed" in (goal.brief or "")
    assert card.delegate == G.goal_agent(goal.id)
    T.set_state(goal, "working")
    db.commit()
    assert _kind(db, card) == "in_progress" and card.flag == "working"
    T.set_state(goal, "needs_you", question="Which registrar?")
    db.commit()
    assert card.flag == "needs_you"
    assert S.card_view(db, ADA, card.id)["goal"]["question"] == "Which registrar?"
    T.set_state(goal, "done", outcome="Renewed")
    db.commit()
    assert _kind(db, card) == "review" and card.flag is None
    kinds = [e["kind"] for e in S.events_since(db, ADA, b.id, 0)["events"]]
    assert "delegated" in kinds and kinds.count("goal_moved") >= 3


def test_apollo_proposes_on_suggest_and_hands_cards_on_only_on_auto(boards_db):
    db = boards_db()
    b = _board(db)
    S.add_card(db, ADA, b.id, title="Audit the SEO")
    db.commit()
    with pytest.raises(BoardRefused):
        G.delegate(db, APOLLO, "PAN-1", start=False, pick=_no_writer)
    G.propose(db, APOLLO, "PAN-1", lead={"name": "SEO auditor", "role": "audits"}, why="it fits")
    db.commit()
    assert S.card_view(db, ADA, "PAN-1")["proposal"]["why"] == "it fits"
    S.update_board(db, ADA, b.id, {"autopilot": "auto"})
    db.commit()
    got = G.delegate(db, APOLLO, "PAN-1", start=False, pick=_no_writer)
    assert got["goal"].started_by == "apollo"
    with pytest.raises(BoardRefused):
        G.delegate(db, CHAT, "PAN-1", start=False, pick=_no_writer)


def test_a_goals_run_holds_its_own_card_only(boards_db):
    db = boards_db()
    b = _board(db)
    S.add_card(db, ADA, b.id, title="One", column="ready")
    S.add_card(db, ADA, b.id, title="Two", column="ready")
    db.commit()
    one = G.delegate(db, ADA, "PAN-1", start=False, pick=_no_writer)
    two = G.delegate(db, ADA, "PAN-2", start=False, pick=_no_writer)
    db.commit()
    lead = S.Actor(ADMIN, agent=G.goal_agent(one["goal"].id))
    S.update_card(db, lead, "PAN-1", {"notes": "on it"})
    with pytest.raises(BoardRefused):
        S.update_card(db, lead, "PAN-2", {"notes": "not mine"})
    assert two["card"].delegate != lead.agent


# ── the `board` tool ────────────────────────────────────────────────────────

def test_the_tool_acts_as_the_chat_and_apollos_chat_as_apollo(boards_db, monkeypatch):
    db = boards_db()
    _board(db)
    import src.apollo.frame as frame
    monkeypatch.setattr(frame, "apollo_session_for",
                        lambda db, owner, sid: {"name": "Apollo"} if sid == "s-apollo" else None)
    assert BT.actor_for(db, ADMIN, "s-apollo", None).agent == "apollo"
    assert BT.actor_for(db, ADMIN, "s-other", None).agent == "chat"
    assert BT.actor_for(db, ADMIN, None, "seo-auditor").agent == "seo-auditor"
    db.close()

    out = asyncio.run(BT.board(json.dumps({"action": "add", "title": "From a chat"}),
                               owner=ADMIN, session_id="s-other"))
    assert out["exit_code"] == 0 and "PAN-1 in inbox" in out["output"]
    out = asyncio.run(BT.board('{"action": "list", "board": "PAN"}', owner=ADMIN))
    assert "From a chat" in out["output"]
    out = asyncio.run(BT.board('{"action": "move", "card": "PAN-1", "column": "done"}', owner=ADMIN))
    assert out["exit_code"] == 1 and out["error"].startswith("board: ")
    out = asyncio.run(BT.board("get PAN-1", owner=ADMIN))
    assert "From a chat" in out["output"]
    assert asyncio.run(BT.board("boards", owner=None))["exit_code"] == 1


def test_the_tool_ticks_a_cards_checklist(boards_db):
    db = boards_db()
    b = _board(db)
    S.add_card(db, ADA, b.id, title="Ship", column="ready", acceptance=["tests pass", "docs"])
    db.commit()
    db.close()
    asyncio.run(BT.board('{"action": "claim", "card": "PAN-1"}', owner=ADMIN))
    out = asyncio.run(BT.board('{"action": "tick", "card": "PAN-1", "item": "1"}', owner=ADMIN))
    assert out["output"] == "1 of 2 acceptance lines done."


def test_the_tool_is_in_every_register_and_in_apollos_chat():
    from src.agent_loop import _DOMAIN_TOOL_MAP
    from src.agent_tools import TOOL_HANDLERS, TOOL_TAGS
    from src.apollo.frame import CHARACTER, TOOLS
    from src.tool_capabilities import capabilities_for_action
    from src.tool_index import BUILTIN_TOOL_DESCRIPTIONS
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    assert "board" in TOOL_HANDLERS and "board" in TOOL_TAGS
    assert "board" in {s["function"]["name"] for s in FUNCTION_TOOL_SCHEMAS}
    assert "board" in BUILTIN_TOOL_DESCRIPTIONS and "board" in _DOMAIN_TOOL_MAP["sessions"]
    assert "board" in TOOLS and "`board`" in CHARACTER
    assert capabilities_for_action("board", '{"action": "list"}') != \
        capabilities_for_action("board", '{"action": "move"}')


# ── the routes ──────────────────────────────────────────────────────────────

def _client(manager, name=ADMIN):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.board_routes as board_routes
    app = as_person(FastAPI(), name, auth_manager=manager)
    app.include_router(board_routes.setup_board_routes())
    return TestClient(app)


def test_the_routes_make_a_board_file_and_move_a_card(boards_db, tmp_path, monkeypatch):
    manager = signed_in(monkeypatch, tmp_path / "auth")
    c = _client(manager)
    b = c.post("/api/boards", json={"name": "Keystone"}).json()
    assert b["key"] == "KEY" and len(b["columns"]) == 6
    card = c.post(f"/api/boards/{b['id']}/cards", json={"title": "Hero section"}).json()
    assert card["ref"] == "KEY-1" and card["column"] == "backlog"
    moved = c.post("/api/boards/cards/KEY-1/move", json={"column": "ready"}).json()
    assert moved["column"] == "ready"
    listed = c.get("/api/boards").json()["boards"]
    assert listed[0]["key"] == "KEY"
    feed = c.get(f"/api/boards/{b['id']}/watch", params={"since": 0, "wait_ms": 0}).json()
    assert [e["kind"] for e in feed["events"]][:2] == ["board_created", "created"]
    quiet = c.get(f"/api/boards/{b['id']}/watch",
                  params={"since": feed["seq"], "wait_ms": 0}).json()
    assert quiet["events"] == []


def test_another_person_gets_404_and_sharing_needs_a_real_account(boards_db, tmp_path, monkeypatch):
    manager = signed_in(monkeypatch, tmp_path / "auth")
    b = _client(manager).post("/api/boards", json={"name": "Private"}).json()
    assert _client(manager, MEMBER).get(f"/api/boards/{b['id']}").status_code == 404
    bad = _client(manager).patch(f"/api/boards/{b['id']}", json={"members": [{"name": "nobody"}]})
    assert bad.status_code == 400
    ok = _client(manager).patch(f"/api/boards/{b['id']}",
                                json={"members": [{"name": MEMBER, "role": "editor"}]})
    assert ok.status_code == 200
    assert _client(manager, MEMBER).get(f"/api/boards/{b['id']}").json()["role"] == "editor"


def test_delegating_from_the_board_starts_the_goals_run(boards_db, tmp_path, monkeypatch):
    manager = signed_in(monkeypatch, tmp_path / "auth")
    from src.apollo import runs, tasks as T
    import src.apollo.tool as apollo_tool
    started = []

    async def start_run(run):
        started.append(run)
        return True
    monkeypatch.setattr(apollo_tool, "start_run", start_run)
    monkeypatch.setattr(runs, "prepare", lambda db, owner, t, **k: ("sched-1", ""))
    real_create = T.create
    monkeypatch.setattr(T, "create", lambda *a, **k: real_create(*a, **{**k, "pick": _no_writer,
                                                                          "lead_agent": "ops"}))
    from types import SimpleNamespace
    import src.agents.catalogue as catalogue
    monkeypatch.setattr(catalogue, "get_agent", lambda owner, agent_id: SimpleNamespace(
        id="ops", name="Ops", memory="none", runbook="Check, then act.", tools=["bash"], effects={}))
    c = _client(manager)
    b = c.post("/api/boards", json={"name": "Ops"}).json()
    c.post(f"/api/boards/{b['id']}/cards", json={"title": "Rotate keys", "column": "ready"})
    out = c.post("/api/boards/cards/OPS-1/delegate", json={}).json()
    assert out["goal"]["id"] and out["column"] == "in_progress"
    assert started == ["sched-1"] and out["started"] is True


def test_shared_boards_with_the_same_key_keep_their_card_identities_and_access(boards_db, monkeypatch, tmp_path):
    signed_in(monkeypatch, tmp_path / "auth")
    db = boards_db()
    bob = S.Actor(MEMBER)
    mine = _board(db, ADA, name="My plan", key="PLAN")
    theirs = _board(db, bob, name="Shared plan", key="PLAN")
    assert mine.key == theirs.key == "PLAN"
    first = S.add_card(db, ADA, mine.id, title="My dated card", starts="2027-01-01", due="2027-01-02")
    second = S.add_card(db, bob, theirs.id, title="Their dated card", starts="2027-01-01", due="2027-01-02")
    db.commit()
    with pytest.raises(BoardRefused) as refused:
        S.card_for(db, ADA, second.id)
    assert refused.value.status == 404
    S.update_board(db, bob, theirs.id, {"members": [{"name": ADMIN, "role": "viewer"}]})
    db.commit()
    from src.boards.planning import dates_for
    dates = dates_for(db, ADMIN, "2027-01-01", "2027-01-03")
    assert {(d["id"], d["board_id"], d["ref"]) for d in dates} == {
        (first.id, mine.id, "PLAN-1"), (second.id, theirs.id, "PLAN-1")}
    for card, board in [(first, mine), (second, theirs)]:
        got, got_board = S.card_for(db, ADA, card.id)
        assert got.id == card.id and got_board.id == board.id
    with pytest.raises(BoardRefused) as refused:
        S.add_card(db, ADA, theirs.id, title="Still only a viewer")
    assert refused.value.status == 403
    S.update_board(db, bob, theirs.id, {"members": []})
    db.commit()
    with pytest.raises(BoardRefused) as refused:
        S.card_for(db, ADA, second.id)
    assert refused.value.status == 404
    db.close()
