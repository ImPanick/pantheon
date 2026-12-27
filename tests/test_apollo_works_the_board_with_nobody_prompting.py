# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon Boards phase two (`B2465`): Apollo on the board with nobody prompting.

The owner's ask, 2026-12-08: the Kanban is "Primarily though for/with apollo."
Phase one let a person hand a card to Apollo; this is Apollo doing its part
unasked, inside the board's own rules (`src/boards/pulse.py`):
  * triage: a new Inbox card is linked to its duplicate, or gets a proposed
    lead, and on an Auto board moves to Ready, once;
  * the pulse: Ready cards start as goals on Auto boards only, as far as the
    WIP limit, the install's run limit and the paid-model budget allow, and a
    card that couldn't start says why and isn't retried on its own;
  * stalls: a working card quiet for `STALL_AFTER`, its run not in line or
    waiting for room, is flagged Stuck, which
    counts in Needs you, and progress takes the flag off;
  * a filed or moved card nudges the pulse, and a nudge before it starts is
    a no-op.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from src.boards import goals as G
from src.boards import pulse as P
from src.boards import service as S
from src.utc_clock import utcnow_naive
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN

ADA = S.Actor(ADMIN)


def _no_writer(owner, text):
    return None


def _ops(owner, text):
    return {"id": "ops", "name": "Ops", "why": "Ops rotates keys.", "fit": 3}


def _board(db, **kw):
    b = S.create_board(db, ADA, name=kw.pop("name", "Pantheon"), **kw)
    db.commit()
    return b


def _set(db, board, **fields):
    S.update_board(db, ADA, board.id, fields)
    db.commit()
    db.refresh(board)


def _kind(db, card):
    db.refresh(card)
    return S._column_kind(db, card)


def _kinds(db, board):
    return [e["kind"] for e in S.events_since(db, ADA, board.id, 0)["events"]]


@pytest.fixture(autouse=True)
def an_ops_agent(monkeypatch):
    """A roster with one saved agent, `ops`, for triage to propose."""
    from types import SimpleNamespace
    import src.agents.catalogue as catalogue
    monkeypatch.setattr(catalogue, "get_agent", lambda owner, agent_id: SimpleNamespace(
        id="ops", name="Ops", memory="none", runbook="Check, then act.", tools=["bash"],
        effects={}) if agent_id == "ops" else None)


@pytest.fixture
def room_for(monkeypatch):
    """Pretend the install runs `running` of at most `cap` agents at once."""
    import src.agents.runtime as runtime

    def set_room(cap=4, running=0):
        monkeypatch.setattr(runtime, "max_concurrent", lambda: cap)
        monkeypatch.setattr(runtime, "agent_runs_running", lambda db: running)
    set_room()
    return set_room


@pytest.fixture
def no_runs(monkeypatch):
    """Delegate for real, but never start a run: each start hands back a run id."""
    real = G.delegate
    calls = []

    def delegate(db, actor, card_id, *, start=False, auth_manager=None, **kw):
        calls.append(card_id)
        got = real(db, actor, card_id, start=False, pick=_no_writer, **kw)
        G._pull_to_work(db, got["board"], got["card"])      # as a real start does
        return {**got, "run": f"run-{len(calls)}"}
    monkeypatch.setattr(G, "delegate", delegate)
    return calls


# ── triage ───────────────────────────────────────────────────────────────────

def test_triage_proposes_a_lead_once_and_leaves_the_card_on_suggest(apollo_db):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="suggest")
    card = S.add_card(db, S.Actor(ADMIN, agent="chat"), b.id, title="Rotate the API keys")
    db.commit()
    out = P.pass_board(db, b, pick=_ops)
    db.commit()
    assert [t["lead"] for t in out["triaged"]] == ["ops"]
    view = S.card_view(db, ADA, card.id)
    assert view["proposal"]["lead_agent"] == "ops" and view["proposal"]["why"] == "Ops rotates keys."
    assert _kind(db, card) == "inbox"
    assert P.untriaged(db, b) == []
    again = P.pass_board(db, b, pick=_ops)
    assert again["triaged"] == [] and _kinds(db, b).count("triaged") == 1


def test_triage_with_no_fit_says_a_lead_is_written_when_it_starts(apollo_db):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="suggest")
    card = S.add_card(db, ADA, b.id, title="Something odd", column="inbox")
    db.commit()
    P.pass_board(db, b, pick=_no_writer)
    db.commit()
    proposal = S.card_view(db, ADA, card.id)["proposal"]
    assert not proposal.get("lead_agent") and "writes a lead" in proposal["why"]


def test_triage_on_auto_moves_the_card_to_ready(apollo_db, room_for, no_runs):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="auto", budget_tokens=0)
    col = S.column_for(db, b, "in_progress")
    S.update_column(db, ADA, b.id, col.id, {"wip_limit": 0})
    card = S.add_card(db, ADA, b.id, title="Rotate the API keys", column="inbox")
    db.commit()
    out = P.pass_board(db, b, pick=_ops)
    db.commit()
    assert out["triaged"][0]["moved"] == "ready"
    assert _kind(db, card) in ("ready", "in_progress")


def test_triage_links_a_duplicate_and_proposes_nothing(apollo_db):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="suggest")
    first = S.add_card(db, ADA, b.id, title="Login fails on Safari")
    again = S.add_card(db, ADA, b.id, title="Login fails on Safari", column="inbox")
    db.commit()
    out = P.pass_board(db, b, pick=_ops)
    db.commit()
    assert out["triaged"] == [{"card": again.id, "duplicate": first.id, "lead": None, "moved": None}]
    assert not S.card_view(db, ADA, again.id).get("proposal")
    assert _kind(db, again) == "inbox"


def test_a_manual_board_is_not_triaged_or_started(apollo_db, room_for, no_runs):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="off")
    S.add_card(db, ADA, b.id, title="Left alone", column="inbox")
    S.add_card(db, ADA, b.id, title="Ready but manual", column="ready")
    db.commit()
    out = P.pass_board(db, b, pick=_ops)
    assert out["triaged"] == [] and out["started"] == [] and no_runs == []


# ── the pulse ────────────────────────────────────────────────────────────────

def test_the_pulse_starts_ready_cards_in_rank_order_as_far_as_wip_allows(apollo_db, room_for, no_runs):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="auto")
    col = S.column_for(db, b, "in_progress")
    S.update_column(db, ADA, b.id, col.id, {"wip_limit": 2})
    for title in ("One", "Two", "Three"):
        S.add_card(db, ADA, b.id, title=title, column="ready")
    db.commit()
    out = P.pass_board(db, b)
    db.commit()
    assert len(out["started"]) == 2 and no_runs == out["started"]
    assert out["runs"] == ["run-1", "run-2"]
    left = P.pass_board(db, b)
    assert left["started"] == [] and "limit of 2" in left["held"]


def test_the_pulse_waits_for_the_installs_run_limit(apollo_db, room_for, no_runs):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="auto")
    S.add_card(db, ADA, b.id, title="One", column="ready")
    db.commit()
    room_for(cap=2, running=2)
    out = P.pass_board(db, b)
    assert out["started"] == [] and "as many agents at once" in out["held"]


def test_the_budget_counts_paid_tokens_and_stops_new_starts(apollo_db, room_for, no_runs):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="auto", budget_tokens=1000)
    S.add_card(db, ADA, b.id, title="One", column="ready")
    db.commit()
    first = P.pass_board(db, b)
    db.commit()
    assert len(first["started"]) == 1
    from core.database import ApolloTask
    goal = db.query(ApolloTask).first()
    goal.spent_tokens = 1000
    S.add_card(db, ADA, b.id, title="Two", column="ready")
    db.commit()
    assert P.spent(db, b) == 1000
    out = P.pass_board(db, b)
    assert out["started"] == [] and "1,000 tokens" in out["held"]


def test_a_card_that_cannot_start_says_why_once_and_the_rest_still_start(apollo_db, room_for, monkeypatch):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="auto")
    bad = S.add_card(db, ADA, b.id, title="Bad", column="ready")
    good = S.add_card(db, ADA, b.id, title="Good", column="ready")
    db.commit()
    real = G.delegate

    def delegate(db, actor, card_id, *, start=False, auth_manager=None, **kw):
        if card_id == bad.id:
            real(db, actor, card_id, start=False, pick=_no_writer)
            raise RuntimeError("No model is set up to lead it.")
        return {**real(db, actor, card_id, start=False, pick=_no_writer), "run": "run-good"}
    monkeypatch.setattr(G, "delegate", delegate)
    out = P.pass_board(db, b)
    db.commit()
    assert out["started"] == [good.id] and out["runs"] == ["run-good"]
    db.refresh(bad)
    assert bad.goal_id is None and _kind(db, bad) == "ready"
    events = S.events_since(db, ADA, b.id, 0)["events"]
    said = [e for e in events if e["kind"] == "not_started"]
    assert len(said) == 1 and "No model" in str(said[0])
    assert P.pass_board(db, b)["started"] == []


def test_a_blocked_ready_card_waits(apollo_db, room_for, no_runs):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="auto")
    first = S.add_card(db, ADA, b.id, title="First", column="backlog")
    then = S.add_card(db, ADA, b.id, title="Then", column="ready")
    db.commit()
    S.link(db, ADA, first.id, then.id, "blocks")
    db.commit()
    assert P.startable(db, b) == []


# ── stalls ───────────────────────────────────────────────────────────────────

def test_a_quiet_working_card_is_flagged_stuck_and_moving_takes_it_off(apollo_db):
    from src.apollo import tasks as T
    db = apollo_db()
    b = _board(db)
    S.add_card(db, ADA, b.id, title="Renew the cert", column="ready")
    db.commit()
    got = G.delegate(db, ADA, "PAN-1", start=False, pick=_no_writer)
    db.commit()
    T.set_state(got["goal"], "working")
    db.commit()
    card = got["card"]
    db.refresh(card)
    assert card.flag == "working"
    later = utcnow_naive() + P.STALL_AFTER + timedelta(minutes=1)
    assert P.stalls(db, b, now=later)["stuck"] == [card.id]
    db.commit()
    db.refresh(card)
    assert card.flag == "stuck"
    view = S.view(db, ADA, b.id)
    assert any(c["id"] == card.id and c["flag"] == "stuck" for c in view["cards"])
    assert P.stalls(db, b, now=later)["stuck"] == []
    assert P.stalls(db, b, now=utcnow_naive())["moving"] == [card.id]
    db.commit()
    db.refresh(card)
    assert card.flag == "working"


def test_a_goal_waiting_for_room_is_not_stuck(apollo_db, monkeypatch):
    from src.apollo import runs, tasks as T
    db = apollo_db()
    b = _board(db)
    S.add_card(db, ADA, b.id, title="Renew the cert", column="ready")
    db.commit()
    got = G.delegate(db, ADA, "PAN-1", start=False, pick=_no_writer)
    db.commit()
    T.set_state(got["goal"], "working")
    db.commit()
    monkeypatch.setattr(runs, "run_now", lambda db, task: {"status": "deferred"})
    later = utcnow_naive() + P.STALL_AFTER + timedelta(minutes=1)
    assert P.stalls(db, b, now=later)["stuck"] == []


def test_a_stuck_card_counts_in_needs_you(apollo_db):
    from routes.board_routes import needs_you
    from src.apollo import tasks as T
    db = apollo_db()
    b = _board(db)
    S.add_card(db, ADA, b.id, title="Renew the cert", column="ready")
    S.add_card(db, ADA, b.id, title="Proposed", column="inbox")
    db.commit()
    got = G.delegate(db, ADA, "PAN-1", start=False, pick=_no_writer)
    db.commit()
    T.set_state(got["goal"], "working")
    db.commit()
    assert needs_you(db, b) == 0
    G.propose(db, P.apollo(b), "PAN-2", why="it fits")
    P.stalls(db, b, now=utcnow_naive() + P.STALL_AFTER + timedelta(minutes=1))
    db.commit()
    assert needs_you(db, b) == 2


# ── the nudge ────────────────────────────────────────────────────────────────

def test_a_nudge_before_the_pulse_starts_is_a_no_op(monkeypatch):
    monkeypatch.setattr(P, "_loop", None)
    monkeypatch.setattr(P, "_wake", None)
    P.nudge()


def test_a_filed_or_moved_card_nudges_the_pulse_and_the_duties_copy_runs_it():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    routes = (root / "routes" / "board_routes.py").read_text(encoding="utf-8")
    assert routes.count("_nudged(await _call(write))") == 2      # filing and moving a card
    assert 'return _nudged(out) if {"autopilot", "method"} & set(fields) else out' in routes
    assert "nudge()" in (root / "src" / "boards" / "tool.py").read_text(encoding="utf-8")
    app = (root / "app.py").read_text(encoding="utf-8")
    assert "_as_leader(lambda: _board_pulse_loop(auth_manager))" in app


def test_triage_holds_readys_wip_limit_across_cards_in_one_pass(apollo_db, room_for, no_runs):
    db = apollo_db()
    b = _board(db)
    _set(db, b, autopilot="auto")
    ready = S.column_for(db, b, "ready")
    S.update_column(db, ADA, b.id, ready.id, {"wip_limit": 1})
    S.add_card(db, ADA, b.id, title="Rotate the API keys", column="inbox")
    S.add_card(db, ADA, b.id, title="Renew the cert", column="inbox")
    db.commit()
    room_for(cap=0)
    out = P.pass_board(db, b, pick=_ops)
    assert [t["moved"] for t in out["triaged"]] == ["ready", None]
